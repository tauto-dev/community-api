import httpx
import pytest

import tenant.services.ansible_images as ansible_images
from tenant.services.ansible_images import (
    _manifest_exists,
    get_ansible_images,
    resolve_ansible_image,
    split_image_ref,
    verify_ansible_images,
)

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _clean_unverified():
    ansible_images._unverified.clear()
    yield
    ansible_images._unverified.clear()


def test_parses_label_image_pairs_in_order(monkeypatch):
    monkeypatch.setenv("ANSIBLE_IMAGES", "12=reg/runner:12, 13=reg/runner:13 ,,bad-entry")
    assert get_ansible_images() == {"12": "reg/runner:12", "13": "reg/runner:13"}


def test_falls_back_to_legacy_ansible_image(monkeypatch):
    monkeypatch.delenv("ANSIBLE_IMAGES", raising=False)
    monkeypatch.setenv("ANSIBLE_IMAGE", "reg/runner:legacy")
    assert get_ansible_images() == {"default": "reg/runner:legacy"}


def test_resolve_known_unknown_and_empty_labels(monkeypatch):
    monkeypatch.setenv("ANSIBLE_IMAGES", "12=reg/runner:12,13=reg/runner:13")
    assert resolve_ansible_image("13") == "reg/runner:13"
    assert resolve_ansible_image("99") == "reg/runner:12"  # unknown -> default
    assert resolve_ansible_image("") == "reg/runner:12"
    assert resolve_ansible_image(None) == "reg/runner:12"


def test_resolve_returns_none_when_unconfigured(monkeypatch):
    monkeypatch.delenv("ANSIBLE_IMAGES", raising=False)
    monkeypatch.delenv("ANSIBLE_IMAGE", raising=False)
    assert resolve_ansible_image("12") is None


@pytest.mark.parametrize(
    ("image", "expected"),
    [
        ("alpine", ("registry-1.docker.io", "library/alpine", "latest")),
        ("alpine:3.22", ("registry-1.docker.io", "library/alpine", "3.22")),
        ("acme/runner:12", ("registry-1.docker.io", "acme/runner", "12")),
        ("ghcr.io/acme/runner:12", ("ghcr.io", "acme/runner", "12")),
        ("172.18.0.1:6000/runner:latest", ("172.18.0.1:6000", "runner", "latest")),
        ("reg.io/r@sha256:abc", ("reg.io", "r", "sha256:abc")),
    ],
)
def test_split_image_ref(image, expected):
    assert split_image_ref(image) == expected


def _mock_client(status_code: int) -> httpx.Client:
    transport = httpx.MockTransport(lambda request: httpx.Response(status_code))
    return httpx.Client(transport=transport)


def test_manifest_exists_true_on_200_false_on_404():
    assert _manifest_exists(_mock_client(200), "reg.io/runner:12") is True
    assert _manifest_exists(_mock_client(404), "reg.io/runner:12") is False


def test_verify_raises_listing_missing_images(monkeypatch):
    monkeypatch.setenv("RUNNER_IMAGE_CHECK", "strict")
    monkeypatch.setenv("ANSIBLE_IMAGES", "12=reg.io/runner:12,13=reg.io/runner:13")
    monkeypatch.setattr(
        ansible_images, "_manifest_exists", lambda client, image: image.endswith(":12")
    )
    with pytest.raises(RuntimeError, match=r"13=reg\.io/runner:13"):
        verify_ansible_images()


def test_verify_passes_when_all_images_exist(monkeypatch):
    monkeypatch.setenv("ANSIBLE_IMAGES", "12=reg.io/runner:12")
    monkeypatch.setattr(ansible_images, "_manifest_exists", lambda client, image: True)
    verify_ansible_images()


def test_verify_raises_when_unconfigured(monkeypatch):
    monkeypatch.setenv("RUNNER_IMAGE_CHECK", "strict")
    monkeypatch.delenv("ANSIBLE_IMAGES", raising=False)
    monkeypatch.delenv("ANSIBLE_IMAGE", raising=False)
    with pytest.raises(RuntimeError, match="no Ansible runner image configured"):
        verify_ansible_images()


def test_cloud_image_has_no_fallback_to_the_play_image(monkeypatch):
    from tenant.services.ansible_images import resolve_cloud_image

    monkeypatch.setenv("ANSIBLE_IMAGES", "13=reg/ansible:13")
    monkeypatch.delenv("ANSIBLE_CLOUD_IMAGE", raising=False)
    assert resolve_cloud_image() is None
    monkeypatch.setenv("ANSIBLE_CLOUD_IMAGE", " reg/ansible-cloud:main ")
    assert resolve_cloud_image() == "reg/ansible-cloud:main"


def test_check_defaults_strict_in_cloud_and_warn_in_community(monkeypatch):
    monkeypatch.delenv("RUNNER_IMAGE_CHECK", raising=False)
    monkeypatch.setenv("TAUTO_EDITION", "cloud")
    assert ansible_images.strict_image_check() is True
    monkeypatch.setenv("TAUTO_EDITION", "community")
    assert ansible_images.strict_image_check() is False
    monkeypatch.setenv("RUNNER_IMAGE_CHECK", "strict")
    assert ansible_images.strict_image_check() is True
    monkeypatch.setenv("RUNNER_IMAGE_CHECK", "bogus")
    with pytest.raises(RuntimeError, match="RUNNER_IMAGE_CHECK"):
        ansible_images.strict_image_check()


def test_warn_mode_boots_and_fails_runs_using_the_unverified_image(monkeypatch):
    monkeypatch.setenv("RUNNER_IMAGE_CHECK", "warn")
    monkeypatch.setenv("ANSIBLE_IMAGES", "12=reg.io/runner:12,13=reg.io/runner:13")
    monkeypatch.setattr(
        ansible_images, "_manifest_exists", lambda client, image: image.endswith(":12")
    )
    verify_ansible_images()  # does not raise
    assert ansible_images.runner_image_problem("12") is None
    problem = ansible_images.runner_image_problem("13")
    assert problem and "reg.io/runner:13" in problem and "manifest not found" in problem


def test_warn_mode_unconfigured_boots_and_runs_fail(monkeypatch):
    monkeypatch.setenv("RUNNER_IMAGE_CHECK", "warn")
    monkeypatch.delenv("ANSIBLE_IMAGES", raising=False)
    monkeypatch.delenv("ANSIBLE_IMAGE", raising=False)
    verify_ansible_images()
    assert "ANSIBLE_IMAGES" in ansible_images.runner_image_problem("")
