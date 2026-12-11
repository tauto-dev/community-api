"""
UserTOTP model — stores per-user TOTP state in the root database.

One row per user; exists only while 2FA is configured (setup or enabled).
The TOTP secret and backup codes are Fernet-encrypted at rest.
"""

from __future__ import annotations

import json
from datetime import datetime

from cryptography.fernet import MultiFernet
from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, Text, false
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import func

from shared.crypto.fernet import fernet_cipher
from shared.models.bases import RootBase


def _get_fernet() -> MultiFernet:
    return fernet_cipher()  # FERNET_SECRET_KEY; RuntimeError when unset


class UserTOTP(RootBase):
    """Per-user TOTP configuration stored in the root database."""

    __tablename__ = "user_totp"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, init=False)
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), unique=True, nullable=False
    )
    # Fernet-encrypted pyotp base-32 secret
    _secret_encrypted: Mapped[str] = mapped_column("secret_encrypted", Text, nullable=False)
    # False until the user confirms the first TOTP code.
    # `server_default` mirrors the migration chain (h5c6d7e8f9a0); see the note
    # on User.email_verified.
    enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    # Fernet-encrypted JSON list of bcrypt-hashed backup codes (removed as used)
    _backup_codes_json: Mapped[str | None] = mapped_column(
        "backup_codes_json", Text, nullable=True, default=None
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), init=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        init=False,
    )

    # ── Encrypted field accessors ──────────────────────────────────────────

    @property
    def secret(self) -> str:
        """Decrypt and return the TOTP secret."""
        return _get_fernet().decrypt(self._secret_encrypted.encode()).decode()

    @secret.setter
    def secret(self, plaintext: str) -> None:
        self._secret_encrypted = _get_fernet().encrypt(plaintext.encode()).decode()

    @property
    def backup_codes(self) -> list[str]:
        """Decrypt and return the list of hashed backup codes."""
        if not self._backup_codes_json:
            return []
        raw = _get_fernet().decrypt(self._backup_codes_json.encode()).decode()
        return json.loads(raw)

    @backup_codes.setter
    def backup_codes(self, codes: list[str]) -> None:
        encrypted = _get_fernet().encrypt(json.dumps(codes).encode()).decode()
        self._backup_codes_json = encrypted

    @property
    def backup_codes_remaining(self) -> int:
        return len(self.backup_codes)
