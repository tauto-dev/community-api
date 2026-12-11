"""Pinned SSH host keys for an inventory, in OpenSSH ``known_hosts`` format.

Set on an inventory, they switch its runs to strict host key checking: a host
whose key is not listed, or has changed, fails the connection instead of
being trusted on first use (the default, ``ANSIBLE_HOST_KEY_CHECKING=False``).
"""

from __future__ import annotations

import base64
import binascii

from fastapi import HTTPException, status

KNOWN_HOSTS_FILE = "known_hosts"
_KEY_TYPE_PREFIXES = ("ssh-", "ecdsa-", "sk-")


def normalize_known_hosts(text: str) -> str:
    """The entries, one per line, newline-terminated; raise ValueError on a bad line.

    Line format: ``[@marker] hostnames keytype base64-key [comment]``.
    Blank lines and ``#`` comments are dropped.
    """
    entries = []
    for number, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        fields = line.split()
        if fields[0].startswith("@"):
            fields = fields[1:]
        if len(fields) < 3 or not fields[1].startswith(_KEY_TYPE_PREFIXES):
            raise ValueError(f"line {number}: expected 'host keytype key', e.g. from ssh-keyscan")
        try:
            base64.b64decode(fields[2], validate=True)
        except (binascii.Error, ValueError):
            raise ValueError(f"line {number}: the key is not valid base64") from None
        entries.append(line)
    return "".join(f"{entry}\n" for entry in entries)


def require_known_hosts(text: str) -> str:
    """``normalize_known_hosts`` for request input: 422 with the reason."""
    try:
        return normalize_known_hosts(text)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=f"Known hosts {exc}"
        ) from exc
