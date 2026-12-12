"""Org ingestion keys — mint (copy-once), salted-hash verify, revoke.

``PLANE_BOOTSTRAP_TOKEN`` guards mint/revoke until the D36 operator-session
surface lands — it is deliberately not the full authn contract, just a
bootstrap admin credential for the MVP slice.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets

from agent_native_control_plane.store import OrgKeyRow, PlaneStore, new_key_material

INGEST_WRITE_SCOPE = "ingest-write"
INGEST_READ_SCOPE = "ingest-read"
KEY_PREFIX_LEN = 20  # chars of the secret used as the indexed lookup prefix


def mint_secret_parts() -> tuple[str, str, str, str]:
    """``(key_id, secret, prefix, salt)`` — salt is per-key, hash is sha256(salt+secret)."""
    key_id, secret = new_key_material()
    return key_id, secret, secret[:KEY_PREFIX_LEN], secrets.token_hex(16)


def hash_secret(secret: str, salt: str) -> str:
    return hashlib.sha256(salt.encode() + secret.encode()).hexdigest()


def resolve_secret(store: PlaneStore, secret: str) -> OrgKeyRow | None:
    """Resolve a presented Bearer secret to its key row, or None.

    Lookup is by the indexed prefix, then constant-time hash compare —
    the full secret is never stored.
    """
    if not secret.startswith("ans_ing_") or len(secret) <= KEY_PREFIX_LEN:
        return None
    row = store.find_key_by_prefix(secret[:KEY_PREFIX_LEN])
    if row is None:
        return None
    if not hmac.compare_digest(row.key_hash, hash_secret(secret, row.salt)):
        return None
    return row


def usable_for_ingest(row: OrgKeyRow | None) -> bool:
    return (
        row is not None
        and row.revoked_at is None
        and INGEST_WRITE_SCOPE in row.scopes
    )


def usable_for_read(row: OrgKeyRow | None) -> bool:
    return (
        row is not None
        and row.revoked_at is None
        and (INGEST_READ_SCOPE in row.scopes or INGEST_WRITE_SCOPE in row.scopes)
    )


__all__ = [
    "INGEST_READ_SCOPE",
    "INGEST_WRITE_SCOPE",
    "KEY_PREFIX_LEN",
    "hash_secret",
    "mint_secret_parts",
    "resolve_secret",
    "usable_for_ingest",
    "usable_for_read",
]
