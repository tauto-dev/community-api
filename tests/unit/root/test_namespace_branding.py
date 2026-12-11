"""Workspace display name and logo: validation, RBAC, headers, public community route."""

import hashlib
import struct
import zlib
from contextlib import contextmanager
from unittest.mock import MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from root.dependencies import get_root_db
from root.models.AdminAuditEvent import AdminAuditEvent
from root.routes.v1.config import router as config_router
from root.routes.v1.namespaces import instance_router, router
from shared.models.Namespace import Namespace
from shared.security.auth import configure_auth, get_root_db_session

pytestmark = pytest.mark.unit


def chunk(t, d):
    return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))


def png(w=8, h=8, pad=0, extra=b""):
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + extra
        + chunk(b"IDAT", b"x" * pad)
        + chunk(b"IEND", b"")
    )


def jpeg(w=8, h=8, extra=b""):
    sof = b"\xff\xc0" + struct.pack(">HBHHB", 11, 8, h, w, 1) + b"\x01\x11\x00"
    sos = b"\xff\xda\x00\x02" + b"\x12\x34"
    return b"\xff\xd8\xff\xe0\x00\x04ab" + extra + sof + sos + b"\xff\xd9"


def seg(marker, payload):
    return b"\xff" + bytes([marker]) + struct.pack(">H", len(payload) + 2) + payload


@pytest.fixture
def client(root_db, sample_user, secret_key):
    configure_auth(secret_key, "test-internal-secret")
    app = FastAPI()
    app.include_router(router)
    app.include_router(instance_router)
    app.include_router(config_router)
    app.dependency_overrides[get_root_db] = lambda: root_db
    app.dependency_overrides[get_root_db_session] = lambda: root_db
    with TestClient(app) as c:
        yield c


@pytest.fixture
def ns(root_db, sample_user):
    n = Namespace(name="teamone", createdBy=sample_user.name)
    root_db.add(n)
    sample_user.namespaces.append(n)
    root_db.commit()
    root_db.refresh(sample_user)
    return n


@pytest.fixture
def admin():
    @contextmanager
    def scope(_name):
        yield MagicMock()

    with (
        patch("shared.database.session.session_scope", scope),
        patch("root.routes.v1.namespaces._can_manage_security", return_value=True),
    ):
        yield


@pytest.fixture
def not_admin():
    @contextmanager
    def scope(_name):
        yield MagicMock()

    with (
        patch("shared.database.session.session_scope", scope),
        patch("root.routes.v1.namespaces._can_manage_security", return_value=False),
    ):
        yield


def put(client, headers, data, name="teamone", ctype="image/png"):
    return client.put(
        f"/api/v1/namespaces/{name}/logo", headers=headers, files={"file": ("l", data, ctype)}
    )


def test_upload_png_and_jpeg(client, ns, admin, auth_headers, root_db):
    r = put(client, auth_headers, png())
    assert r.status_code == 200 and r.json()["has_logo"] and r.json()["logo_version"]
    r = put(client, auth_headers, jpeg(), ctype="image/jpeg")
    assert r.status_code == 200
    root_db.refresh(ns)
    assert ns.logo_content_type == "image/jpeg"
    actions = [e.action for e in root_db.query(AdminAuditEvent)]
    assert actions.count("namespace.logo_changed") == 2


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"<svg xmlns='http://www.w3.org/2000/svg'/>",
        b"GIF89a" + b"\0" * 20,
        b"\x89PNG\r\n\x1a\n" + b"\0" * 30,  # magic ok, header unparseable
        png()[:-4],  # truncated
        png(1025, 8),
        png(8, 2000),
        png(0, 8),
        b"\xff\xd8\xff\xd9",  # jpeg, no frame header
        jpeg(2000, 8),
        png(pad=513 * 1024),
    ],
)
def test_rejects_bad_logos(client, ns, admin, auth_headers, data):
    # Content-Type claims PNG: the bytes are what count.
    assert put(client, auth_headers, data).status_code == 422


def test_png_content_type_lie_is_ignored(client, ns, admin, auth_headers):
    r = put(client, auth_headers, jpeg(), ctype="image/png")
    assert r.status_code == 200
    got = client.get("/api/v1/namespaces/teamone/logo", headers=auth_headers)
    assert got.headers["content-type"] == "image/jpeg"


def test_upload_needs_settings_permission(client, ns, not_admin, auth_headers):
    assert put(client, auth_headers, png()).status_code == 403
    assert client.delete("/api/v1/namespaces/teamone/logo", headers=auth_headers).status_code == 403


def test_upload_requires_auth(client, ns):
    assert put(client, {}, png()).status_code == 401


def test_get_logo_headers_and_304(client, ns, admin, auth_headers):
    put(client, auth_headers, png())
    r = client.get("/api/v1/namespaces/teamone/logo", headers=auth_headers)
    assert r.status_code == 200 and r.headers["content-type"] == "image/png"
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["content-security-policy"] == "default-src 'none'; sandbox"
    assert r.headers["cache-control"] == "private, max-age=300"
    again = client.get(
        "/api/v1/namespaces/teamone/logo",
        headers={**auth_headers, "If-None-Match": r.headers["etag"]},
    )
    assert again.status_code == 304 and not again.content


def test_get_logo_members_only(client, root_db, sample_user, auth_headers):
    other = Namespace(name="other", createdBy="x")
    root_db.add(other)
    root_db.commit()
    assert client.get("/api/v1/namespaces/other/logo", headers=auth_headers).status_code == 404
    assert client.get("/api/v1/namespaces/other/logo").status_code == 401


def test_delete_logo(client, ns, admin, auth_headers):
    put(client, auth_headers, png())
    r = client.delete("/api/v1/namespaces/teamone/logo", headers=auth_headers)
    assert r.status_code == 200 and not r.json()["has_logo"]
    assert client.get("/api/v1/namespaces/teamone/logo", headers=auth_headers).status_code == 404


def test_display_name_rules_and_audit(client, ns, admin, auth_headers, root_db):
    url = "/api/v1/namespaces/teamone/settings"
    r = client.patch(url, headers=auth_headers, json={"display_name": "  Acme Corp "})
    assert r.json()["display_name"] == "Acme Corp"
    assert client.get(url, headers=auth_headers).json()["display_name"] == "Acme Corp"
    for bad in ("x" * 65, "a\x00b", "a\nb"):
        assert (
            client.patch(url, headers=auth_headers, json={"display_name": bad}).status_code == 422
        )
    assert (
        client.patch(url, headers=auth_headers, json={"require_2fa": True}).json()["display_name"]
        == "Acme Corp"
    )
    assert (
        client.patch(url, headers=auth_headers, json={"display_name": "  "}).json()["display_name"]
        is None
    )
    assert [e.action for e in root_db.query(AdminAuditEvent)].count(
        "namespace.display_name_changed"
    ) == 2


def test_community_public_logo_and_config(
    client, ns, admin, auth_headers, community, root_db, monkeypatch
):
    monkeypatch.setenv("COMMUNITY_NAMESPACE", "teamone")

    def cfg():
        return client.get(
            "/api/v1/config", headers={"X-Internal-Secret": "test-internal-secret"}
        ).json()

    assert cfg()["instance_name"] == "teamone" and not cfg()["has_logo"]
    client.patch(
        "/api/v1/namespaces/teamone/settings", headers=auth_headers, json={"display_name": "Acme"}
    )
    put(client, auth_headers, png())
    c = cfg()
    assert c["instance_name"] == "Acme" and c["has_logo"] and c["logo_version"]
    r = client.get("/api/v1/instance/logo")  # no credentials
    assert r.status_code == 200 and r.headers["content-type"] == "image/png"
    assert r.headers["content-security-policy"] == "default-src 'none'; sandbox"
    assert (
        client.get(
            "/api/v1/instance/logo", headers={"If-None-Match": r.headers["etag"]}
        ).status_code
        == 304
    )


def test_cloud_config_hides_branding(client, ns, admin, auth_headers, monkeypatch):
    monkeypatch.delenv("TAUTO_EDITION", raising=False)
    put(client, auth_headers, png())
    c = client.get("/api/v1/config", headers={"X-Internal-Secret": "test-internal-secret"}).json()
    assert c["instance_name"] is None and c["has_logo"] is False


def test_instance_route_only_registered_in_community(community):
    from tests.unit.root.test_edition_routes import _pairs

    assert ("GET", "/api/v1/instance/logo") in _pairs()


def _stored(root_db, ns):
    root_db.refresh(ns)
    return ns.logo_data


def test_jpeg_metadata_is_stripped(client, ns, admin, auth_headers, root_db):
    dirty = jpeg(
        extra=seg(0xE1, b"Exif\0\0GPS-SECRET")
        + seg(0xFE, b"comment-SECRET")
        + seg(0xE2, b"ICC_PROFILE")
        + seg(0xED, b"Photoshop")
    )
    assert put(client, auth_headers, dirty, ctype="image/jpeg").status_code == 200
    out = _stored(root_db, ns)
    assert b"SECRET" not in out and b"Photoshop" not in out
    assert (
        b"ICC_PROFILE" in out and out.startswith(b"\xff\xd8") and out.endswith(b"\x12\x34\xff\xd9")
    )
    assert ns.logo_etag == hashlib.sha256(out).hexdigest()[:32]
    # the stripped copy is itself a valid logo
    assert put(client, auth_headers, out, ctype="image/jpeg").status_code == 200


def test_png_metadata_is_stripped(client, ns, admin, auth_headers, root_db):
    dirty = png(
        extra=chunk(b"tEXt", b"Comment\0SECRET")
        + chunk(b"eXIf", b"SECRET")
        + chunk(b"tIME", b"\0" * 7)
        + chunk(b"gAMA", b"\0\0\xb1\x8f")
    )
    assert put(client, auth_headers, dirty).status_code == 200
    out = _stored(root_db, ns)
    assert b"SECRET" not in out and b"tIME" not in out and b"gAMA" in out
    assert out.endswith(b"IEND\xaeB`\x82")
    assert put(client, auth_headers, out).status_code == 200


def test_oversized_upload_is_refused_from_content_length(client, ns, admin, auth_headers):
    r = client.put(
        "/api/v1/namespaces/teamone/logo",
        headers={**auth_headers, "Content-Length": str(10 * 1024 * 1024)},
        files={"file": ("l", png(), "image/png")},
    )
    assert r.status_code == 413


@pytest.fixture
def real_rbac(tenant_db):
    """Real resolve_namespace_member against the tenant test DB (no _can_manage_security patch)."""
    from shared.models.NamespaceUser import NamespaceUser
    from shared.models.Role import Role

    role = Role(name="admin", endpoints={"namespace": "rwd"})
    tenant_db.add(role)
    member = NamespaceUser(name="testuser", user_id=1)
    member.roles.append(role)
    tenant_db.add(member)
    tenant_db.commit()

    def patches(sso_enforced=False):
        return (
            patch(
                "shared.security.namespace_rbac.DatabaseManager.database_exists", return_value=True
            ),
            patch("shared.security.namespace_rbac.get_db_session", lambda _n: iter([tenant_db])),
            patch("shared.security.namespace_rbac.is_sso_enforced", return_value=sso_enforced),
            patch("shared.security.namespace_rbac.is_sso_verified", return_value=False),
        )

    return member, patches


def _enter(patches):
    from contextlib import ExitStack

    stack = ExitStack()
    for p in patches:
        stack.enter_context(p)
    return stack


def test_active_admin_can_upload_via_real_rbac(client, ns, auth_headers, real_rbac, sample_user):
    _, patches = real_rbac
    with _enter(patches()):
        assert put(client, auth_headers, png()).status_code == 200


def test_deactivated_admin_is_refused(client, ns, auth_headers, real_rbac, tenant_db):
    member, patches = real_rbac
    member.is_active = False
    tenant_db.commit()
    with _enter(patches()):
        assert put(client, auth_headers, png()).status_code == 403
        r = client.patch(
            "/api/v1/namespaces/teamone/settings", headers=auth_headers, json={"display_name": "X"}
        )
        assert r.status_code == 403


def test_sso_gated_namespace_refuses_without_sso_session(client, ns, auth_headers, real_rbac):
    _, patches = real_rbac
    with _enter(patches(sso_enforced=True)):
        r = put(client, auth_headers, png())
        assert r.status_code == 403 and r.headers["x-sso-required"] == "teamone"
        r = client.patch(
            "/api/v1/namespaces/teamone/settings", headers=auth_headers, json={"require_2fa": True}
        )
        assert r.status_code == 403
