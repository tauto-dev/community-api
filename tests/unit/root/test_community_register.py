"""Community registration: first user is admin, later ones need an invitation."""

from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest
from test_auth_routes import _build_auth_client

from root.models.Invitation import Invitation
from shared.models.Namespace import Namespace
from shared.models.NamespaceUser import NamespaceUser
from shared.models.Role import Role
from shared.models.User import User

pytestmark = pytest.mark.unit

FORM = {"email": "alice@example.com", "password": "strongpassword123", "name": "alice"}


@pytest.fixture
def ns(root_db):
    row = Namespace(name="community", createdBy="system")
    root_db.add(row)
    root_db.commit()
    return row


@pytest.fixture
def client(community, root_db, secret_key, ns, tenant_db):
    @contextmanager
    def fake_scope(_name):
        yield tenant_db

    @contextmanager
    def lock(_db, _key):
        yield lock.won

    lock.won = True
    with (
        patch("root.routes.v1.auth.NamespaceCache.invalidate_user"),
        patch("root.services.invitation_claim.NamespaceCache.invalidate_user"),
        patch("root.services.invitation_claim.session_scope", side_effect=fake_scope),
        patch("root.services.community_registration.try_advisory_lock", side_effect=lock),
        patch("root.services.community_registration.TenantProvisioner") as prov,
        patch(
            "root.routes.v1.auth.email_verification.send_code",
            side_effect=lambda *_: pytest.fail("send_code"),
        ),
        _build_auth_client(root_db, secret_key) as c,
    ):
        c.lock = lock
        c.prov = prov
        yield c


def _post(client, **extra):
    return client.post("/api/v1/auth/register", data={**FORM, **extra})


def _invite(root_db, ns, tenant_db, **kw):
    # The first user (alice) sent it, and is still a member.
    alice = root_db.query(User).filter_by(name="alice").one()
    tenant_db.add(NamespaceUser(name="alice", user_id=alice.id))
    tenant_db.commit()
    root_db.add(
        Invitation(
            token=kw.pop("token", "tok"),
            invited_name=kw.pop("invited_name", "bob"),
            namespace_name=ns.name,
            expires_at=kw.pop("expires_at", datetime.now(UTC) + timedelta(days=1)),
            roles=["user"],
            invited_by_id=alice.id,
            **kw,
        )
    )
    root_db.commit()


def test_first_user_becomes_admin_and_is_signed_in(client, root_db, ns):
    r = _post(client)

    assert r.status_code == 201
    assert r.json()["data"]
    user = root_db.query(User).one()
    assert user.email_verified
    client.prov.return_value.create_initial_admin.assert_called_once_with(
        "community", "alice", user.id
    )
    assert ns in user.namespaces


def test_second_user_without_invite_403(client, root_db):
    assert _post(client).status_code == 201

    r = _post(client, email="b@example.com", name="bob")

    assert r.status_code == 403
    assert r.json()["detail"] == "registration_closed"


def test_register_with_invite_joins_with_roles(client, root_db, ns, tenant_db):
    _post(client)
    tenant_db.add(Role(name="user", description="d", endpoints=[], createdBy="system"))
    tenant_db.commit()
    _invite(root_db, ns, tenant_db)

    r = _post(client, email="b@example.com", name="bob", invitation_token="tok")

    assert r.status_code == 201 and r.json()["data"]
    assert root_db.query(Invitation).one().used is True
    member = tenant_db.query(NamespaceUser).filter_by(name="bob").one()
    assert [x.name for x in member.roles] == ["user"]
    assert ns in root_db.query(User).filter_by(name="bob").one().namespaces


@pytest.mark.parametrize(
    ("kw", "code"),
    [
        ({"expires_at": datetime.now(UTC) - timedelta(days=1)}, 400),
        ({"used": True}, 400),
        ({"invited_name": "someone-else"}, 403),
    ],
)
def test_register_with_bad_invite_creates_no_user(client, root_db, ns, tenant_db, kw, code):
    _post(client)
    _invite(root_db, ns, tenant_db, **kw)

    r = _post(client, email="b@example.com", name="bob", invitation_token="tok")

    assert r.status_code == code
    assert r.json()["detail"] == "invitation_invalid"
    assert root_db.query(User).count() == 1


def test_concurrent_first_registration_one_admin(client, root_db):
    client.lock.won = False

    r = _post(client)

    assert r.status_code == 403
    assert r.json()["detail"] == "registration_closed"
    assert root_db.query(User).count() == 0


def test_first_user_rolled_back_when_admin_seed_fails(client, root_db):
    client.prov.return_value.create_initial_admin.side_effect = RuntimeError("tenant down")

    with pytest.raises(RuntimeError):
        _post(client)

    assert root_db.query(User).count() == 0


def test_cloud_register_unchanged(monkeypatch, root_db, secret_key):
    monkeypatch.delenv("TAUTO_EDITION", raising=False)
    with (
        patch("root.routes.v1.auth.email_verification.send_code") as send,
        _build_auth_client(root_db, secret_key) as c,
    ):
        r = c.post("/api/v1/auth/register", data=FORM)

    assert r.status_code == 201
    assert r.json() == {"message": "User created successfully", "verification_required": True}
    send.assert_called_once()


def test_register_with_legacy_mixed_case_invited_email(client, root_db, ns, tenant_db):
    _post(client)
    tenant_db.add(Role(name="user", description="d", endpoints=[], createdBy="system"))
    tenant_db.commit()
    _invite(root_db, ns, tenant_db, invited_name="Bob@Example.COM")

    r = _post(client, email="bob@example.com", name="bob", invitation_token="tok")

    assert r.status_code == 201
    assert root_db.query(Invitation).one().used is True


@pytest.mark.parametrize("invited", [False, True])
def test_duplicate_raced_past_the_precheck_is_409_not_500(
    client, root_db, ns, tenant_db, invited, monkeypatch
):
    from sqlalchemy.exc import IntegrityError

    if invited:
        _post(client)
        _invite(root_db, ns, tenant_db)
    real_flush = type(root_db).flush

    def flush(self, *a, **k):
        if any(isinstance(o, User) for o in self.new):  # the racing INSERT
            raise IntegrityError("x", {}, Exception())
        return real_flush(self, *a, **k)

    monkeypatch.setattr(type(root_db), "flush", flush)

    r = _post(
        client,
        email="b@example.com",
        name="bob",
        **({"invitation_token": "tok"} if invited else {}),
    )

    assert r.status_code == 409


def test_registration_is_logged_and_counted(client):
    with (
        patch("root.routes.v1.auth._record_auth_event") as counted,
        patch("root.routes.v1.auth.logger") as log,
    ):
        assert _post(client).status_code == 201
    counted.assert_called_once_with("register")
    assert "auth.user_registered" in [c.args[0] for c in log.info.call_args_list]


def test_first_user_tenant_seed_is_dropped_when_root_commit_fails(client, root_db, monkeypatch):
    def boom(*_a, **_k):
        raise RuntimeError("commit failed")

    monkeypatch.setattr(type(root_db), "commit", boom)
    with patch("root.services.community_registration.drop_tenant_member") as drop:
        with pytest.raises(RuntimeError):
            _post(client)
    drop.assert_called_once()


def test_first_user_partial_seed_is_cleaned_up(client):
    client.prov.return_value.create_initial_admin.side_effect = RuntimeError("half way")
    with patch("root.services.community_registration.drop_tenant_member") as drop:
        with pytest.raises(RuntimeError):
            _post(client)
    drop.assert_called_once()


def test_first_user_recheck_under_the_lock_closes_registration(client, root_db):
    """Someone else registered between the unlocked check and winning the lock."""
    real = client.lock

    @contextmanager
    def winner_commits_first(db, key):
        root_db.add(User(name="winner", email="w@example.com", password="x"))
        root_db.commit()
        with real(db, key) as won:
            yield won

    with patch(
        "root.services.community_registration.try_advisory_lock", side_effect=winner_commits_first
    ):
        r = _post(client)

    assert r.status_code == 403 and r.json()["detail"] == "registration_closed"
    assert root_db.query(User).count() == 1
    client.prov.return_value.create_initial_admin.assert_not_called()


def test_invite_register_requires_both_email_and_name(client):
    assert (
        client.post(
            "/api/v1/auth/register",
            data={"password": "strongpassword123", "name": "bob", "invitation_token": "tok"},
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/v1/auth/register",
            data={
                "password": "strongpassword123",
                "email": "b@example.com",
                "invitation_token": "tok",
            },
        ).status_code
        == 422
    )
