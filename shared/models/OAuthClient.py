"""
OAuth client model for root database.

One row per client registered through Dynamic Client Registration (RFC 7591)
on the MCP authorization server (``root/services/mcp_oauth_provider.py``).
The full client information — including any issued client secret — is stored
as Fernet-encrypted JSON.
"""

from __future__ import annotations

import json
from datetime import datetime

from cryptography.fernet import MultiFernet
from sqlalchemy import DateTime, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import func

from shared.crypto.fernet import fernet_cipher
from shared.models.bases import RootBase


def _get_fernet() -> MultiFernet:
    return fernet_cipher()  # FERNET_SECRET_KEY; RuntimeError when unset


class OAuthClient(RootBase):
    __tablename__ = "oauth_clients"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, init=False)
    client_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    client_name: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    # Fernet-encrypted JSON of the registered client information
    _info_encrypted: Mapped[str] = mapped_column("info_encrypted", Text, nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), init=False
    )

    @property
    def info(self) -> dict:
        """Decrypt and return the registered client information."""
        return json.loads(_get_fernet().decrypt(self._info_encrypted.encode()).decode())

    @info.setter
    def info(self, value: dict) -> None:
        self._info_encrypted = _get_fernet().encrypt(json.dumps(value).encode()).decode()
