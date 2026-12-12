"""Org-key administration — mint (copy-once), list, revoke.

Guarded by ``PLANE_BOOTSTRAP_TOKEN`` (``X-Admin-Token`` header) until the
D36 operator-session surface lands — documented as a bootstrap admin
credential, not the operator authn contract. Every mutation writes an
``operator_audit`` row (spec §6.5) with actor=``bootstrap``.
"""

from __future__ import annotations

import hmac
from datetime import UTC, datetime

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, Field

from agent_native_control_plane.errors import typed_error
from agent_native_control_plane.keys import (
    INGEST_READ_SCOPE,
    INGEST_WRITE_SCOPE,
    hash_secret,
    mint_secret_parts,
)
from agent_native_control_plane.models import OrgKeyInfo, OrgKeyMintResult
from agent_native_control_plane.store import OrgKeyRow, PlaneStore

_ALLOWED_SCOPES = (INGEST_WRITE_SCOPE, INGEST_READ_SCOPE, "control-actuate")


class MintKeyBody(BaseModel):
    org_id: str = Field(min_length=1, max_length=128)
    scopes: list[str] = Field(default_factory=lambda: [INGEST_WRITE_SCOPE])
    actor: str = "bootstrap"


def _admin_token(request: Request) -> str | None:
    token = request.app.state.bootstrap_token
    if not token:
        return None
    presented = request.headers.get("x-admin-token", "")
    if presented and hmac.compare_digest(token, presented):
        return "bootstrap"
    return None


def _info(row: OrgKeyRow) -> OrgKeyInfo:
    return OrgKeyInfo(
        key_id=row.key_id,
        org_id=row.org_id,
        scopes=row.scopes,
        created_at=row.created_at,
        last_used_at=row.last_used_at,
        revoked_at=row.revoked_at,
    )


def create_admin_router() -> APIRouter:
    router = APIRouter()

    @router.post("/v1/keys")
    async def mint_key(body: MintKeyBody, request: Request) -> OrgKeyMintResult | object:
        actor = _admin_token(request)
        if actor is None:
            return typed_error(
                401, "BOOTSTRAP_REQUIRED",
                "PLANE_BOOTSTRAP_TOKEN is unset or the X-Admin-Token header "
                "does not match.",
                retryable=False,
                hint="Set PLANE_BOOTSTRAP_TOKEN and pass it as X-Admin-Token.",
            )
        bad = [s for s in body.scopes if s not in _ALLOWED_SCOPES]
        if bad:
            return typed_error(
                422, "VALIDATION_FAILED",
                f"unknown scopes: {bad}; allowed: {list(_ALLOWED_SCOPES)}.",
                retryable=False,
            )
        store: PlaneStore = request.app.state.store
        key_id, secret, prefix, salt = mint_secret_parts()
        row = store.mint_key(
            key_id=key_id,
            prefix=prefix,
            org_id=body.org_id,
            scopes=body.scopes,
            key_hash=hash_secret(secret, salt),
            salt=salt,
            actor=body.actor,
        )
        return OrgKeyMintResult(
            key_id=row.key_id,
            org_id=row.org_id,
            scopes=row.scopes,
            secret=secret,
            created_at=row.created_at,
        )

    @router.get("/v1/keys")
    async def list_keys(
        request: Request,
        org_id: str | None = Query(default=None),
    ) -> dict[str, list[OrgKeyInfo]] | object:
        if _admin_token(request) is None:
            return typed_error(
                401, "BOOTSTRAP_REQUIRED",
                "PLANE_BOOTSTRAP_TOKEN is unset or X-Admin-Token mismatches.",
                retryable=False,
            )
        store: PlaneStore = request.app.state.store
        return {"keys": [_info(r) for r in store.list_keys(org_id)]}

    @router.delete("/v1/keys/{key_id}")
    async def revoke_key(key_id: str, request: Request) -> dict[str, object] | object:
        if _admin_token(request) is None:
            return typed_error(
                401, "BOOTSTRAP_REQUIRED",
                "PLANE_BOOTSTRAP_TOKEN is unset or X-Admin-Token mismatches.",
                retryable=False,
            )
        store: PlaneStore = request.app.state.store
        if not store.revoke_key(key_id, actor="bootstrap"):
            return typed_error(
                404, "KEY_NOT_FOUND",
                f"key '{key_id}' does not exist or is already revoked.",
                retryable=False,
            )
        return {"key_id": key_id, "revoked_at": datetime.now(UTC).isoformat()}

    return router


__all__ = ["create_admin_router"]
