"""Encrypted storage for MCP secrets (OAuth tokens, client registrations, OAuth state).

AES-256-GCM, key = HKDF-SHA256(secret_key, info=b"loquent-mcp-secrets-v1"). A stored value is
``base64(nonce12 || ciphertext)``. Errors and reprs never carry plaintext, keys or ciphertext.
``cryptography`` is imported lazily so the base install does not need it.
"""

from __future__ import annotations

import base64
import json
import os
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from loquent.store.base import Store

_INFO = b"loquent-mcp-secrets-v1"
_NONCE = 12
STATE_OWNER = "state"


class SecretError(Exception):
    """Sealing or opening a secret failed. The message is deliberately generic."""


class SecretBox:
    def __init__(self, secret_key: str) -> None:
        try:
            from cryptography.hazmat.primitives import hashes
            from cryptography.hazmat.primitives.ciphers.aead import AESGCM
            from cryptography.hazmat.primitives.kdf.hkdf import HKDF
        except ImportError as e:  # pragma: no cover
            raise SecretError('MCP secrets need the mcp extra: pip install "loquent[mcp]"') from e
        key = HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=_INFO).derive(
            secret_key.encode()
        )
        self._aead = AESGCM(key)

    def __repr__(self) -> str:
        return "SecretBox(***)"

    def seal(self, obj: dict) -> str:
        try:
            nonce = os.urandom(_NONCE)
            ct = self._aead.encrypt(nonce, json.dumps(obj).encode(), None)
            return base64.b64encode(nonce + ct).decode("ascii")
        except Exception:  # noqa: BLE001
            raise SecretError("could not seal secret") from None

    def open(self, blob: str) -> dict:
        try:
            raw = base64.b64decode(blob.encode("ascii"), validate=True)
            if len(raw) <= _NONCE:
                raise TypeError
            out = json.loads(self._aead.decrypt(raw[:_NONCE], raw[_NONCE:], None))
            if not isinstance(out, dict):
                raise TypeError
            return out
        except Exception:  # noqa: BLE001
            raise SecretError("could not open secret (corrupt or wrong key)") from None


class MCPSecrets:
    """Typed helpers over the store's opaque secret rows."""

    def __init__(self, store: Store, box: SecretBox) -> None:
        self._store = store
        self._box = box

    def __repr__(self) -> str:
        return "MCPSecrets(***)"

    async def _get(self, owner: str, server: str, kind: str) -> dict | None:
        blob = await self._store.get_mcp_secret(owner, server, kind)
        return None if blob is None else self._box.open(blob)

    async def _set(self, owner: str, server: str, kind: str, obj: dict) -> None:
        await self._store.set_mcp_secret(owner, server, kind, self._box.seal(obj))

    async def get_tokens(self, owner: str, server: str) -> dict | None:
        return await self._get(owner, server, "tokens")

    async def set_tokens(self, owner: str, server: str, tokens: dict) -> None:
        await self._set(owner, server, "tokens", tokens)

    async def delete_tokens(self, owner: str, server: str) -> None:
        await self._store.delete_mcp_secret(owner, server, "tokens")

    async def get_client(self, owner: str, server: str) -> dict | None:
        return await self._get(owner, server, "client")

    async def set_client(self, owner: str, server: str, client: dict) -> None:
        await self._set(owner, server, "client", client)

    async def put_state(self, state: str, record: dict, ttl_s: int = 600) -> None:
        await self._store.set_mcp_secret(
            STATE_OWNER, "", f"state:{state}", self._box.seal(record),
            expires_at=datetime.now(UTC) + timedelta(seconds=ttl_s),
        )  # fmt: skip

    async def take_state(self, state: str) -> dict | None:
        """Return the record once and delete it; concurrent callers never both get it."""
        blob = await self._store.pop_mcp_secret(STATE_OWNER, "", f"state:{state}")
        return None if blob is None else self._box.open(blob)


__all__ = ["MCPSecrets", "SecretBox", "SecretError"]
