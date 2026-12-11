"""Ansible runner image registry parsed from the ANSIBLE_IMAGES env var.

Format: comma-separated ``label=image`` pairs, first entry is the default:

    ANSIBLE_IMAGES=12=ghcr.io/acme/runner:ansible-12,13=ghcr.io/acme/runner:ansible-13

Plays store only the label; the image reference is resolved server-side at
launch so clients can never inject an arbitrary container image.
"""

import os

import httpx

from shared.env import is_community
from shared.observability.logging import get_logger

logger = get_logger(__name__)

# Accept every common manifest flavour so single-arch and multi-arch images both match
_MANIFEST_ACCEPT = ", ".join(
    [
        "application/vnd.docker.distribution.manifest.v2+json",
        "application/vnd.docker.distribution.manifest.list.v2+json",
        "application/vnd.oci.image.manifest.v1+json",
        "application/vnd.oci.image.index.v1+json",
    ]
)


def get_ansible_images() -> dict[str, str]:
    """Parse ANSIBLE_IMAGES into an ordered label -> image mapping.

    Falls back to the legacy single-image ANSIBLE_IMAGE var (label
    "default") so existing deployments keep working until migrated.
    """
    images: dict[str, str] = {}
    for entry in os.getenv("ANSIBLE_IMAGES", "").split(","):
        entry = entry.strip()
        if not entry:
            continue
        label, sep, image = entry.partition("=")
        label, image = label.strip(), image.strip()
        if not sep or not label or not image:
            logger.warning("ansible_images.ignoring_malformed_ansible_images_entry", entry=entry)
            continue
        images[label] = image

    if not images:
        legacy = os.getenv("ANSIBLE_IMAGE")
        if legacy:
            images["default"] = legacy
    return images


def resolve_ansible_image(version: str | None) -> str | None:
    """Resolve a play's ansible_version label to an image reference.

    Empty or unknown labels resolve to the default (first configured) image;
    unknown labels log a warning. Returns None when nothing is configured.
    """
    images = get_ansible_images()
    if not images:
        return None
    if version:
        if version in images:
            return images[version]
        logger.warning("ansible_images.ansible_version_not_configured_ansible", version=version)
    return next(iter(images.values()))


def resolve_cloud_image() -> str | None:
    """The image inventory syncs run in (ANSIBLE_CLOUD_IMAGE), or None if unset.

    It is the runner image plus the cloud SDKs (target ``cloud`` of
    docker/ansible-runner.Dockerfile). There is no fallback to the play image:
    a sync there would only fail later with "boto3 is required".
    """
    return os.getenv("ANSIBLE_CLOUD_IMAGE", "").strip() or None


def split_image_ref(image: str) -> tuple[str, str, str]:
    """Split an image reference into (registry, repository, tag-or-digest)."""
    first, slash, rest = image.partition("/")
    if slash and ("." in first or ":" in first or first == "localhost"):
        registry, repo_ref = first, rest
    else:
        registry, repo_ref = "registry-1.docker.io", image

    repo, at, digest = repo_ref.partition("@")
    if at:
        ref = digest
    elif ":" in repo_ref.rsplit("/", 1)[-1]:
        repo, _, ref = repo_ref.rpartition(":")
    else:
        repo, ref = repo_ref, "latest"

    if registry == "registry-1.docker.io" and "/" not in repo:
        repo = f"library/{repo}"
    return registry, repo, ref


def _fetch_bearer_token(client: httpx.Client, www_authenticate: str) -> str | None:
    """Fetch an anonymous pull token per the Bearer challenge (Docker Hub et al.)."""
    scheme, _, params_raw = www_authenticate.partition(" ")
    if scheme.lower() != "bearer":
        return None
    params = dict(p.split("=", 1) for p in params_raw.replace('"', "").split(",") if "=" in p)
    realm = params.pop("realm", None)
    if not realm:
        return None
    resp = client.get(realm, params=params)
    if resp.status_code != 200:
        return None
    return resp.json().get("token")


def _manifest_exists(client: httpx.Client, image: str) -> bool:
    """Check the registry v2 API for the image manifest.

    Tries https then falls back to http (plain-HTTP local registries).
    Raises RuntimeError when no registry endpoint is reachable at all.
    """
    registry, repo, ref = split_image_ref(image)
    headers = {"Accept": _MANIFEST_ACCEPT}
    errors: list[str] = []
    for scheme in ("https", "http"):
        url = f"{scheme}://{registry}/v2/{repo}/manifests/{ref}"
        try:
            resp = client.head(url, headers=headers)
            if resp.status_code == 401 and (
                token := _fetch_bearer_token(client, resp.headers.get("www-authenticate", ""))
            ):
                resp = client.head(url, headers={**headers, "Authorization": f"Bearer {token}"})
            return resp.status_code == 200
        except httpx.TransportError as exc:
            errors.append(f"{scheme}: {exc}")
    raise RuntimeError(f"registry {registry} unreachable ({'; '.join(errors)})")


# image -> why verification failed; filled at startup when the check is non-fatal.
_unverified: dict[str, str] = {}


def strict_image_check() -> bool:
    """``RUNNER_IMAGE_CHECK``: "strict" (boot fails) or "warn" (boot, fail runs instead).

    Default: strict in cloud, warn in community, where the runner image may be
    pre-pulled on the nodes rather than served by a registry.
    """
    default = "warn" if is_community() else "strict"
    value = os.getenv("RUNNER_IMAGE_CHECK", "").strip().lower() or default
    if value not in ("strict", "warn"):
        raise RuntimeError(f"RUNNER_IMAGE_CHECK must be 'strict' or 'warn', got {value!r}")
    return value == "strict"


def runner_image_problem(version: str | None) -> str | None:
    """Why a run cannot launch its runner image (warn mode only), else None."""
    image = resolve_ansible_image(version)
    if image is None and _unverified.get(""):
        return "No Ansible runner image is configured (ANSIBLE_IMAGES); ask your administrator."
    if image is not None and image in _unverified:
        return (
            f"Runner image {image} was not verified at startup ({_unverified[image]}). "
            "Make it available in a reachable registry, or pre-pull it on the cluster nodes "
            "and restart the tenant API."
        )
    return None


def verify_ansible_images() -> None:
    """Check every configured runner image exists in its registry.

    Called at tenant API startup. With ``RUNNER_IMAGE_CHECK=strict`` (cloud
    default) raises RuntimeError listing every image that could not be found or
    verified, and an empty configuration also aborts boot. In ``warn`` mode
    (community default) the problems are logged and remembered, and runs that
    would use such an image fail with a clear message (``runner_image_problem``).
    """
    strict = strict_image_check()
    _unverified.clear()
    images = get_ansible_images()
    if not images:
        if strict:
            raise RuntimeError(
                "Cannot start API: no Ansible runner image configured — "
                "set ANSIBLE_IMAGES (comma-separated label=image pairs)"
            )
        logger.warning("ansible_images.no_runner_image_configured_runs_will_fail")
        _unverified[""] = "not configured"
        return

    problems: list[str] = []
    with httpx.Client(timeout=10, follow_redirects=True) as client:
        for label, image in images.items():
            try:
                if _manifest_exists(client, image):
                    logger.info(
                        "ansible_images.ansible_runner_image_verified", label=label, image=image
                    )
                    continue
                reason = "manifest not found"
            except RuntimeError as exc:
                reason = str(exc)
            problems.append(f"{label}={image} ({reason})")
            _unverified[image] = reason

    if problems and strict:
        raise RuntimeError(
            "Cannot start API: unavailable Ansible runner image(s): " + ", ".join(problems)
        )
    if problems:
        logger.warning(
            "ansible_images.runner_image_unverified_runs_using_it_will_fail",
            problems=problems,
        )
