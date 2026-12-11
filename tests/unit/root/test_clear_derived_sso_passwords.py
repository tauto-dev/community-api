"""Migration c9e1f3a5b7d2 clears only the derived SSO passwords."""

import importlib.util
from pathlib import Path

import bcrypt
import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations

from shared.models.User import User

pytestmark = pytest.mark.unit

MIGRATION = (
    Path(__file__).resolve().parents[3]
    / "migrations/root/versions/c9e1f3a5b7d2_clear_derived_sso_passwords.py"
)


def _hash(value: str) -> str:
    return bcrypt.hashpw(value.encode(), bcrypt.gensalt(rounds=4)).decode()


def test_only_the_derived_password_is_cleared(root_engine, root_db):
    root_db.add_all(
        [
            User(
                name="a", email="a@x.io", oauth_provider="oidc", password=_hash("sso_oidc_a@x.io")
            ),
            User(name="b", email="b@x.io", oauth_provider="oidc", password=_hash("a real one")),
            User(name="c", email="c@x.io", password=_hash("sso_oidc_c@x.io")),  # not SSO
        ]
    )
    root_db.commit()
    spec = importlib.util.spec_from_file_location("_mig_clear_sso", MIGRATION)
    assert spec is not None and spec.loader is not None
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)

    with root_engine.begin() as connection:
        with Operations.context(MigrationContext.configure(connection)):
            migration.upgrade()

    root_db.expire_all()
    passwords = {u.name: u.password for u in root_db.query(User).all()}
    assert passwords["a"] is None
    assert passwords["b"] is not None
    assert passwords["c"] is not None
