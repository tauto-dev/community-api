"""``root.cli fernet rotate`` moves stored secrets to the newest key, all or nothing."""

from contextlib import contextmanager

import pytest
from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from root import cli_fernet

pytestmark = pytest.mark.unit

OLD, NEW = Fernet.generate_key().decode(), Fernet.generate_key().decode()


@pytest.fixture
def db(monkeypatch):
    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        conn.execute(text('CREATE TABLE credentials (id INTEGER, "token" TEXT)'))
    session = Session(engine)

    @contextmanager
    def scope(_name):
        yield session

    monkeypatch.setattr(cli_fernet, "session_scope", scope)
    monkeypatch.setenv("FERNET_SECRET_KEY", f"{NEW},{OLD}")
    return session


def _tokens(db):
    return [t for (t,) in db.execute(text('SELECT "token" FROM credentials')).all()]


def test_old_key_data_is_readable_with_the_new_key_alone_afterwards(db):
    secret = Fernet(OLD).encrypt(b"ghp_example").decode()
    db.execute(text("INSERT INTO credentials VALUES (1, :t), (2, '')"), {"t": secret})
    db.commit()

    assert cli_fernet.rotate_database("acme", {"credentials": ("token",)}) == 1

    rotated = next(t for t in _tokens(db) if t)
    assert Fernet(NEW).decrypt(rotated.encode()) == b"ghp_example"


def test_a_value_no_key_can_read_aborts_the_database(db):
    good = Fernet(OLD).encrypt(b"a").decode()
    db.execute(text("INSERT INTO credentials VALUES (1, :g), (2, 'not-a-token')"), {"g": good})
    db.commit()

    with pytest.raises(InvalidToken):
        cli_fernet.rotate_database("acme", {"credentials": ("token",)})
    db.rollback()

    assert good in _tokens(db)  # nothing was rewritten
