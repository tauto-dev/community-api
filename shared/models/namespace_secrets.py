"""Encrypted columns of tenant models, under the owning namespace's data key.

A model learns its namespace from the session that loaded it (its tenant
database is named after the namespace; ``EngineCache.create_session`` records
it in ``session.info``), so it still decrypts after that session closed. A new
object has no session until added: its secret waits in memory and is
encrypted at flush, with that session's namespace key.
"""

from __future__ import annotations

from sqlalchemy import event
from sqlalchemy.orm import Session, object_session

from shared.crypto.fernet import cipher_for_database, cipher_for_session


class NamespaceSecrets:
    """Mixin: call ``_read_secret`` / ``_write_secret`` from the column's property."""

    def _database(self) -> str | None:
        session = object_session(self)
        if session is not None:
            return session.info.get("database")
        return self.__dict__.get("_secrets_database")

    def _read_secret(self, column: str) -> str:
        pending = self.__dict__.get("_pending_secrets", {})
        if column in pending:
            return pending[column]
        token = getattr(self, column)
        if not token:
            return ""
        return cipher_for_database(self._database()).decrypt(token.encode()).decode()

    def _write_secret(self, column: str, value: str | None) -> None:
        pending = self.__dict__.setdefault("_pending_secrets", {})
        pending.pop(column, None)
        session = object_session(self)
        if not value:
            setattr(self, column, None)
        elif session is not None:
            setattr(self, column, cipher_for_session(session).encrypt(value.encode()).decode())
        else:
            pending[column] = value


@event.listens_for(NamespaceSecrets, "load", propagate=True)
def _remember_database(target, context) -> None:
    target.__dict__["_secrets_database"] = context.session.info.get("database")


@event.listens_for(Session, "before_flush")
def _encrypt_pending(session, _flush_context, _instances) -> None:
    for obj in [*session.new, *session.dirty]:
        if not isinstance(obj, NamespaceSecrets):
            continue
        for column, value in (obj.__dict__.pop("_pending_secrets", None) or {}).items():
            setattr(obj, column, cipher_for_session(session).encrypt(value.encode()).decode())
