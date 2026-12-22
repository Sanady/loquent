"""Encrypted storage for MCP secrets (OAuth tokens, client registrations, OAuth state).

AES-256-GCM, key = HKDF-SHA256(secret_key, info=b"loquent-mcp-secrets-v1"). A stored value is
``base64(nonce12 || ciphertext)``. Errors and reprs never carry plaintext, keys or ciphertext.
``cryptography`` is imported lazily so the base install does not need it.

Every value is bound to its row (owner, server, kind) as GCM associated data, so a row copied
to another slot fails to open. HKDF uses ``salt=None``: acceptable for a high-entropy input
key, ``info`` separates uses, and HKDF does not strengthen a weak ``secret_key``.
A value that cannot be opened (rotated ``secret_key``, tampering) reads as missing.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from loquent.store.base import Store

log = logging.getLogger(__name__)
_INFO = b"loquent-mcp-secrets-v1"
_NONCE = 12
_MAX_WARNED = 1000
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

    def seal(self, obj: dict, *, aad: bytes) -> str:
        try:
            nonce = os.urandom(_NONCE)
            ct = self._aead.encrypt(nonce, json.dumps(obj).encode(), aad)
            return base64.b64encode(nonce + ct).decode("ascii")
        except Exception as e:  # noqa: BLE001
            raise SecretError(f"could not seal secret ({type(e).__name__})") from None

    def open(self, blob: str, *, aad: bytes) -> dict:
        try:
            raw = base64.b64decode(blob.encode("ascii"), validate=True)
            if len(raw) <= _NONCE:
                raise TypeError
            out = json.loads(self._aead.decrypt(raw[:_NONCE], raw[_NONCE:], aad))
            if not isinstance(out, dict):
                raise TypeError
            return out
        except Exception:  # noqa: BLE001
            raise SecretError("could not open secret (corrupt or wrong key)") from None


def _aad(owner: str, server: str, kind: str) -> bytes:
    """Each field prefixed with its length, so no two rows ever share associated data."""
    fields = (f.encode() for f in (owner, server, kind))
    return b"".join(len(f).to_bytes(4, "big") + f for f in fields)


def _state_kind(state: str) -> str:
    """The row is keyed by a digest, so neither the database nor its logs hold a usable state."""
    return f"state:{hashlib.sha256(state.encode()).hexdigest()}"


class MCPSecrets:
    """Typed helpers over the store's opaque secret rows."""

    def __init__(self, store: Store, box: SecretBox) -> None:
        self._store = store
        self._box = box
        self._warned: set[tuple[str, str, str]] = set()

    def __repr__(self) -> str:
        return "MCPSecrets(***)"

    def _open(self, blob: str, owner: str, server: str, kind: str) -> dict | None:
        try:
            return self._box.open(blob, aad=_aad(owner, server, kind))
        except SecretError:
            category = kind.split(":")[0]  # never the state value itself
            key = (owner, server, category)
            if key not in self._warned:
                if len(self._warned) >= _MAX_WARNED:
                    self._warned.clear()
                self._warned.add(key)
                log.warning(
                    "MCP secret unreadable (rotated secret_key or tampered); treating as missing:"
                    " owner=%s server=%s kind=%s",
                    owner, server, category,
                )  # fmt: skip
            return None

    async def _get(self, owner: str, server: str, kind: str) -> dict | None:
        blob = await self._store.get_mcp_secret(owner, server, kind)
        return None if blob is None else self._open(blob, owner, server, kind)

    async def _set(self, owner: str, server: str, kind: str, obj: dict) -> None:
        await self._store.set_mcp_secret(
            owner, server, kind, self._box.seal(obj, aad=_aad(owner, server, kind))
        )

    async def get_tokens(self, owner: str, server: str) -> dict | None:
        return await self._get(owner, server, "tokens")

    async def set_tokens(self, owner: str, server: str, tokens: dict) -> None:
        await self._set(owner, server, "tokens", tokens)

    async def delete_tokens(self, owner: str, server: str) -> None:
        await self._store.delete_mcp_secret(owner, server, "tokens")

    # Kept apart from the tokens row, naming the token generation it refers to, so a replica
    # marking an old generation can never overwrite tokens another replica just stored.
    async def get_broken(self, owner: str, server: str) -> str | None:
        """The token generation marked unusable for this connection, if any."""
        row = await self._get(owner, server, "broken")
        return None if row is None else row.get("gen")

    async def set_broken(self, owner: str, server: str, gen: str) -> None:
        await self._set(owner, server, "broken", {"gen": gen})

    async def delete_broken(self, owner: str, server: str) -> None:
        await self._store.delete_mcp_secret(owner, server, "broken")

    async def get_client(self, owner: str, server: str) -> dict | None:
        return await self._get(owner, server, "client")

    async def set_client(self, owner: str, server: str, client: dict) -> None:
        await self._set(owner, server, "client", client)

    async def delete_client(self, owner: str, server: str) -> None:
        await self._store.delete_mcp_secret(owner, server, "client")

    async def put_state(self, state: str, record: dict, ttl_s: int = 600) -> None:
        kind = _state_kind(state)
        await self._store.set_mcp_secret(
            STATE_OWNER, "", kind, self._box.seal(record, aad=_aad(STATE_OWNER, "", kind)),
            expires_at=datetime.now(UTC) + timedelta(seconds=ttl_s),
        )  # fmt: skip

    async def take_state(self, state: str) -> dict | None:
        """Return the record once and delete it; concurrent callers never both get it."""
        kind = _state_kind(state)
        blob = await self._store.pop_mcp_secret(STATE_OWNER, "", kind)
        return None if blob is None else self._open(blob, STATE_OWNER, "", kind)


__all__ = ["MCPSecrets", "SecretBox", "SecretError"]
