from contextlib import contextmanager
from unittest.mock import MagicMock, patch

from root.services import community as svc
from root.services.tenant_provisioner import NamespaceTaken
from shared.models.Namespace import Namespace


@contextmanager
def _lock(_db, _key):
    yield True


def _ensure(root_db, **provision):
    with (
        patch("root.services.community.try_advisory_lock", _lock),
        patch("root.services.community.TenantProvisioner") as prov,
    ):
        prov.return_value.provision_tenant.configure_mock(**provision)
        ns = svc.ensure_namespace(root_db)
    return ns, prov


def test_ensure_namespace_creates_once(root_db, community):
    ns, prov = _ensure(root_db)
    ns2, prov2 = _ensure(root_db)
    assert ns.id == ns2.id
    assert prov.return_value.provision_tenant.call_count == 1
    assert prov2.return_value.provision_tenant.call_count == 0
    assert root_db.query(Namespace).filter_by(name="community").count() == 1
    assert ns.createdBy == "system" and ns.created_by_id is None
    assert svc.get_namespace(root_db).id == ns.id


def test_ensure_namespace_tolerates_namespace_taken(root_db, community):
    ns, _ = _ensure(root_db, side_effect=NamespaceTaken())
    assert ns.name == "community"


def _fake_scope(rowcount):
    @contextmanager
    def scope(_db):
        s = MagicMock()
        s.execute.return_value.rowcount = rowcount
        yield s

    return scope


def test_orphan_if_empty_noop_in_community(community):
    with patch("shared.models.Namespace.session_scope") as scope:
        assert Namespace.orphan_if_empty("community") is False
    scope.assert_not_called()


def test_orphan_if_empty_unchanged_in_cloud(monkeypatch):
    monkeypatch.delenv("TAUTO_EDITION", raising=False)
    with patch("shared.models.Namespace.session_scope", _fake_scope(1)):
        assert Namespace.orphan_if_empty("acme") is True


def _seq_lock(results, on_call=None):
    it = iter(results)

    @contextmanager
    def lock(_db, _key):
        if on_call:
            on_call()
        yield next(it)

    return lock


def _run(root_db, lock):
    with (
        patch("root.services.community.try_advisory_lock", lock),
        patch("root.services.community.TenantProvisioner") as prov,
        patch("root.services.community.time.sleep"),
    ):
        try:
            return svc.ensure_namespace(root_db), prov
        except RuntimeError as e:
            return e, prov


def test_loser_finds_row_on_later_poll(root_db, community):
    def create():
        if not root_db.query(Namespace).filter_by(name="community").first():
            root_db.add(Namespace(name="community", createdBy="system"))
            root_db.commit()

    # first poll: lock lost, nobody created yet; second lock call creates the row
    calls = []
    lock = _seq_lock(
        [False, False], on_call=lambda: (calls.append(1), len(calls) == 2 and create())
    )
    ns, prov = _run(root_db, lock)
    assert ns.name == "community"
    prov.return_value.provision_tenant.assert_not_called()


def test_loser_times_out(root_db, community):
    with patch.object(svc, "_WAIT_S", 0):
        err, _ = _run(root_db, _seq_lock([False] * 5))
    assert isinstance(err, RuntimeError)


def test_loser_takes_over_on_retry(root_db, community):
    ns, prov = _run(root_db, _seq_lock([False, True]))
    assert ns.name == "community"
    prov.return_value.provision_tenant.assert_called_once()


def test_winner_recheck_skips_provision(root_db, community):
    calls = []

    def create():
        calls.append(1)
        root_db.add(Namespace(name="community", createdBy="system"))
        root_db.commit()

    # row appears after the first _find, before the under-lock re-check
    real_find = svc._find
    seen = []

    def find(db):
        seen.append(1)
        if len(seen) == 2:
            create()
        return real_find(db)

    with patch.object(svc, "_find", find):
        ns, prov = _run(root_db, _seq_lock([True]))
    assert ns.name == "community"
    prov.return_value.provision_tenant.assert_not_called()
