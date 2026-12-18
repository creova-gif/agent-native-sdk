"""Control-actuate — the plane triggers compensating rollbacks inside the
customer VPC (spec §6.3, boundary §7.4).

A grant binds a pull-registered cluster to an encrypted customer API key
(the bearer the SDK's ``/mcp/*`` endpoints authenticate) plus a per-action
allowlist. Grants are **default-OFF** — none exist until an operator mints
one — suspend/resume is the plane-side kill switch (checked per invoke,
propagates instantly), and every invocation writes a complete
``operator_audit`` row (actor, grant, credential id, action, target, result).
In-flight calls complete or fail cleanly — one upstream request, never a
compound transaction. §7.4 rotation: ``rotate`` mints a successor grant and
leaves the old one invocable for an ``overlap_seconds`` window (derived at
read — no scheduler); ``revoke-all`` is the rotate-on-leave workflow.
"""

from __future__ import annotations

import json
import re
import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from agent_native_control_plane.billing import dunning_state
from agent_native_control_plane.errors import typed_error
from agent_native_control_plane.models import ActuateGrantInfo, ActuateInvokeResult
from agent_native_control_plane.pull import (
    PullSecretsUnavailable,
    decrypt_secret,
    encrypt_secret,
    require_admin,
)
from agent_native_control_plane.store import ActuateGrantRow, PlaneStore

# action -> (method, path on the customer SDK endpoint).
# Paths mirror the SDK's own route table (sdk.py) — preview actions are
# GET, actuation POSTs. rollback.all exists but is off the default
# allowlist recommendation; it can only be granted explicitly.
ACTUATE_ACTIONS: dict[str, tuple[str, str]] = {
    "rollback.preview": ("GET", "/mcp/rollback/{target}/preview"),
    "rollback.record": ("POST", "/mcp/rollback/{target}"),
    "rollback.transaction.preview": (
        "GET",
        "/mcp/transactions/{target}/preview-rollback",
    ),
    "rollback.transaction": ("POST", "/mcp/transactions/{target}/rollback"),
    "rollback.all": ("POST", "/mcp/rollback-all"),
    # read-side diagnostics (§4.5 manifests pane) — target is the
    # manifest name; diff takes base/target via the invoke body's query
    "manifest.get": ("GET", "/mcp/manifests/{target}"),
    "manifest.diff": ("GET", "/mcp/manifests/{target}/diff"),
    # read-side cluster diagnostics (§6.6) — target-less GETs on the
    # embedded SDK; diagnostics carries actions_by_reversibility (§5.2)
    "cluster.health": ("GET", "/mcp/health"),
    "cluster.diagnostics": ("GET", "/mcp/diagnostics"),
}
_MANIFEST_ACTIONS = frozenset(
    a for a in ACTUATE_ACTIONS if a.startswith("manifest.")
)
# single safe path segment — the SDK's own manifest-name rule
_SAFE_TARGET_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
READ_ONLY_ACTIONS = frozenset(
    a for a, (m, _p) in ACTUATE_ACTIONS.items() if m == "GET"
)
_AUDIT_BODY_CAP = 4096


def _utcnow() -> str:
    return datetime.now(UTC).isoformat()


def _overlap_expired(row: ActuateGrantRow) -> bool:
    """A grant in rotation past its overlap window is inert — derived at
    read, never scheduled (same derivation posture as approvals/dunning)."""
    return row.overlap_until is not None and row.overlap_until <= _utcnow()


def _info(row: ActuateGrantRow) -> ActuateGrantInfo:
    return ActuateGrantInfo(
        grant_id=row.grant_id,
        cluster_id=row.cluster_id,
        org_id=row.org_id,
        cred_id=row.cred_id,
        allowed_actions=row.allowed_actions,
        status=(
            "expired"
            if row.status == "active" and _overlap_expired(row)
            else row.status
        ),
        created_at=row.created_at,
        revoked_at=row.revoked_at,
        overlap_until=row.overlap_until,
    )


class Actuator:
    """Executes allowlist-checked actuate calls against customer endpoints.

    ``http`` is injectable so tests can bind an ``ASGITransport`` client
    to a real SDK app.
    """

    def __init__(self, store: PlaneStore, *, http: httpx.AsyncClient | None = None) -> None:
        self._store = store
        self._http = http

    async def _client(self) -> httpx.AsyncClient:
        if self._http is None:
            self._http = httpx.AsyncClient(timeout=15.0)
        return self._http

    async def aclose(self) -> None:
        if self._http is not None:
            await self._http.aclose()

    async def invoke(
        self,
        *,
        cluster_id: str,
        action: str,
        target: str | None,
        query: dict[str, str] | None = None,
        actor: str,
    ) -> ActuateInvokeResult:
        if target is not None and (
            ".." in target or "?" in target or "#" in target
            or action in _MANIFEST_ACTIONS
            and not _SAFE_TARGET_RE.match(target)
        ):
            return ActuateInvokeResult(
                ok=False, status_code=None,
                error="actuate denied: target must not contain '..', '?', "
                "or '#' — path injection is refused (manifest actions take "
                "a single manifest-name segment)",
            )
        reg = self._store.get_pull_cluster(cluster_id)
        if reg is None:
            return ActuateInvokeResult(
                ok=False, status_code=None,
                error="cluster is not pull-registered — actuate requires a "
                "reachable customer endpoint",
            )
        # §5.8 — dunning suspension downgrades the org to read-only
        # ingest: control-actuate is suspended entirely; ingest/export
        # continue and data is retained (90d post-cancellation).
        dun = dunning_state(self._store, reg.org_id)
        if dun is not None and dun.state == "suspended":
            return ActuateInvokeResult(
                ok=False, status_code=None,
                error="control-actuate suspended — org is in dunning "
                "suspension (§5.8); ingest and export continue "
                f"(retained until {dun.retention_until or 'deletion'}).",
            )
        grants = [
            g
            for g in self._store.list_actuate_grants(
                cluster_id, status="active"
            )
            if not _overlap_expired(g)
        ]
        # §7.4 overlap: a rotating-out grant still works until its
        # deadline, but a successor grant wins selection when both cover.
        grant = next(
            (g for g in grants
             if action in g.allowed_actions and g.overlap_until is None),
            None,
        ) or next(
            (g for g in grants if action in g.allowed_actions), None
        )
        if grant is None:
            covering = self._store.list_actuate_grants(cluster_id)
            why = (
                "no active grant covers this action"
                if any(action in g.allowed_actions for g in covering)
                else "no actuate grant covers this action"
            )
            self._audit(
                actor=actor, action=action, cluster_id=cluster_id,
                org_id=reg.org_id, grant_id=None,
                result={"denied": why, "target": target},
            )
            return ActuateInvokeResult(
                ok=False, status_code=None,
                error=f"actuate denied: {why} ({action})",
            )
        cred = self._store.get_pull_credential(grant.cred_id)
        if cred is None:
            return ActuateInvokeResult(
                ok=False, status_code=None,
                error="actuate credential revoked",
            )
        method, template = ACTUATE_ACTIONS[action]
        path = template.format(target=target or "")
        if query:
            path += "?" + urlencode(query)
        secret = decrypt_secret(cred.secret_enc, cred.nonce)
        http = await self._client()
        status_code: int | None = None
        body: Any = None
        error: str | None = None
        try:
            resp = await http.request(
                method,
                f"{reg.endpoint_url}{path}",
                headers={"authorization": f"Bearer {secret}"},
            )
            status_code = resp.status_code
            try:
                body = resp.json()
            except ValueError:
                body = resp.text[:_AUDIT_BODY_CAP]
            if status_code >= 400:
                error = f"upstream returned {status_code}"
        except httpx.HTTPError as exc:
            error = f"transport: {exc.__class__.__name__}"
        self._audit(
            actor=actor, action=action, cluster_id=cluster_id,
            org_id=reg.org_id, grant_id=grant.grant_id,
            result={
                "cred_id": grant.cred_id,
                "target": target,
                "upstream_status": status_code,
                "result": _truncate(body),
                "error": error,
            },
        )
        return ActuateInvokeResult(
            ok=error is None,
            status_code=status_code,
            result=body if isinstance(body, dict) else None,
            error=error,
        )

    def _audit(
        self, *, actor: str, action: str, cluster_id: str, org_id: str,
        grant_id: str | None, result: dict[str, Any],
    ) -> None:
        self._store.audit_actuate(
            actor=actor, action=f"actuate.invoke.{action}",
            cluster_id=cluster_id, org_id=org_id,
            detail={"grant_id": grant_id, **result},
        )


def _truncate(body: Any) -> Any:
    if body is None:
        return None
    raw = json.dumps(body) if not isinstance(body, str) else body
    if len(raw) <= _AUDIT_BODY_CAP:
        return body
    return raw[:_AUDIT_BODY_CAP] + "…[truncated]"


class GrantBody(BaseModel):
    secret: str = Field(min_length=8, max_length=256)
    allowed_actions: list[str] = Field(min_length=1)
    actor: str = "bootstrap"


class InvokeBody(BaseModel):
    action: str
    target: str | None = None
    query: dict[str, str] | None = None
    actor: str = "bootstrap"


class RotateBody(BaseModel):
    """§7.4 scheduled rotation — the successor grant activates
    immediately; the old grant stays invocable for ``overlap_seconds``
    so in-flight/SDK-side cutover never strands a call."""

    secret: str
    overlap_seconds: int = Field(default=60, ge=0, le=86400)


def _grant_impl(
    store: PlaneStore, cluster_id: str, body: GrantBody, actor: str
) -> object:
    reg = store.get_pull_cluster(cluster_id)
    if reg is None:
        return typed_error(
            404, "PULL_CLUSTER_NOT_FOUND",
            f"pull cluster '{cluster_id}' is not registered — actuate "
            "requires a reachable customer endpoint (pull topology).",
            retryable=False,
        )
    unknown = sorted(set(body.allowed_actions) - set(ACTUATE_ACTIONS))
    if unknown:
        return typed_error(
            400, "ACTUATE_ACTION_UNKNOWN",
            f"unknown actions: {', '.join(unknown)}; "
            f"known: {', '.join(sorted(ACTUATE_ACTIONS))}.",
            retryable=False,
        )
    try:
        secret_enc, nonce = encrypt_secret(body.secret)
    except PullSecretsUnavailable as exc:
        return typed_error(503, "PULL_SECRETS_UNAVAILABLE", str(exc), retryable=True)
    cred_id = f"ac_{uuid.uuid4().hex[:12]}"
    grant_id = f"ag_{uuid.uuid4().hex[:12]}"
    store.put_pull_credential(
        cred_id=cred_id, org_id=reg.org_id, secret_enc=secret_enc,
        nonce=nonce, actor=actor,
    )
    store.put_actuate_grant(
        grant_id=grant_id, cluster_id=cluster_id, org_id=reg.org_id,
        cred_id=cred_id, allowed_actions=body.allowed_actions, actor=actor,
    )
    grant = store.get_actuate_grant(grant_id)
    assert grant is not None
    return {"grant": _info(grant)}


def _status_impl(
    store: PlaneStore, grant_id: str, status: str, actor: str
) -> object:
    ok = store.set_actuate_status(grant_id, status=status, actor=actor)
    if not ok:
        return typed_error(
            404, "ACTUATE_GRANT_NOT_FOUND",
            f"actuate grant '{grant_id}' is not registered.",
            retryable=False,
        )
    if status == "revoked":
        # revoked rows are filtered out of get_actuate_grant
        return {"revoked": grant_id}
    grant = store.get_actuate_grant(grant_id)
    assert grant is not None
    return {"grant": _info(grant)}


def _rotate_impl(
    store: PlaneStore, grant_id: str, body: RotateBody, actor: str
) -> object:
    old = store.get_actuate_grant(grant_id)
    if old is None or _overlap_expired(old):
        return typed_error(
            404, "ACTUATE_GRANT_NOT_FOUND",
            f"actuate grant '{grant_id}' is not registered.",
            retryable=False,
        )
    if old.status != "active" or old.overlap_until is not None:
        return typed_error(
            409, "ACTUATE_GRANT_NOT_ROTATABLE",
            f"grant '{grant_id}' is {old.status}"
            + (" (already rotating out)" if old.overlap_until else "")
            + " — only a plain active grant rotates.",
            retryable=False,
        )
    try:
        secret_enc, nonce = encrypt_secret(body.secret)
    except PullSecretsUnavailable as exc:
        return typed_error(
            503, "PULL_SECRETS_UNAVAILABLE", str(exc), retryable=True
        )
    cred_id = f"ac_{uuid.uuid4().hex[:12]}"
    new_id = f"ag_{uuid.uuid4().hex[:12]}"
    store.put_pull_credential(
        cred_id=cred_id, org_id=old.org_id, secret_enc=secret_enc,
        nonce=nonce, actor=actor,
    )
    store.put_actuate_grant(
        grant_id=new_id, cluster_id=old.cluster_id, org_id=old.org_id,
        cred_id=cred_id, allowed_actions=old.allowed_actions, actor=actor,
    )
    overlap_until: str | None = None
    if body.overlap_seconds <= 0:
        store.revoke_pull_credential(old.cred_id, actor=actor)
        store.set_actuate_status(grant_id, status="revoked", actor=actor)
    else:
        overlap_until = (
            datetime.now(UTC) + timedelta(seconds=body.overlap_seconds)
        ).isoformat()
        store.set_actuate_overlap(
            grant_id, overlap_until=overlap_until, actor=actor
        )
    grant = store.get_actuate_grant(new_id)
    assert grant is not None
    return {
        "grant": _info(grant),
        "rotated_from": grant_id,
        "overlap_until": overlap_until,
    }


def _revoke_all_impl(
    store: PlaneStore, cluster_id: str, actor: str
) -> object:
    """Rotate-on-leave (§7.4): revoke every grant on the cluster —
    departing operators' access ends here; customers rotate the SDK-side
    secret and re-mint under new grants."""
    if store.get_pull_cluster(cluster_id) is None:
        return typed_error(
            404, "PULL_CLUSTER_NOT_FOUND",
            f"pull cluster '{cluster_id}' is not registered.",
            retryable=False,
        )
    revoked = 0
    for g in store.list_actuate_grants(cluster_id):
        store.revoke_pull_credential(g.cred_id, actor=actor)
        if store.set_actuate_status(g.grant_id, status="revoked", actor=actor):
            revoked += 1
    return {"revoked": revoked}



def _grant_lifecycle_routes(router: APIRouter) -> None:
    """Grant suspend/resume/revoke/rotate/revoke-all — split out of
    ``create_actuate_router`` to keep route complexity within limits."""

    @router.post("/v1/actuate/grants/{grant_id}/suspend")
    async def suspend(
        request: Request,
        grant_id: str,
        actor: Annotated[str, Depends(require_admin)],
    ) -> object:
        return _status_impl(
            request.app.state.store, grant_id, "suspended", actor
        )

    @router.post("/v1/actuate/grants/{grant_id}/resume")
    async def resume(
        request: Request,
        grant_id: str,
        actor: Annotated[str, Depends(require_admin)],
    ) -> object:
        return _status_impl(
            request.app.state.store, grant_id, "active", actor
        )

    @router.delete("/v1/actuate/grants/{grant_id}")
    async def revoke(
        request: Request,
        grant_id: str,
        actor: Annotated[str, Depends(require_admin)],
    ) -> object:
        store: PlaneStore = request.app.state.store
        grant = store.get_actuate_grant(grant_id)
        if grant is not None:
            store.revoke_pull_credential(grant.cred_id, actor=actor)
        out = _status_impl(store, grant_id, "revoked", actor)
        return out

    @router.post("/v1/actuate/grants/{grant_id}/rotate")
    async def rotate(
        request: Request,
        grant_id: str,
        body: RotateBody,
        actor: Annotated[str, Depends(require_admin)],
    ) -> object:
        return _rotate_impl(request.app.state.store, grant_id, body, actor)

    @router.post("/v1/actuate/clusters/{cluster_id}/grants/revoke-all")
    async def revoke_all(
        request: Request,
        cluster_id: str,
        actor: Annotated[str, Depends(require_admin)],
    ) -> object:
        return _revoke_all_impl(request.app.state.store, cluster_id, actor)


def create_actuate_router() -> APIRouter:
    router = APIRouter()

    @router.get("/v1/actuate/actions")
    async def list_actions(
        request: Request,
        _actor: Annotated[str, Depends(require_admin)],
    ) -> object:
        return {
            "actions": [
                {"action": a, "method": m, "read_only": m == "GET"}
                for a, (m, _p) in sorted(ACTUATE_ACTIONS.items())
            ]
        }

    @router.post("/v1/actuate/clusters/{cluster_id}/grants")
    async def grant(
        request: Request,
        cluster_id: str,
        body: GrantBody,
        actor: Annotated[str, Depends(require_admin)],
    ) -> object:
        return _grant_impl(request.app.state.store, cluster_id, body, actor)

    @router.get("/v1/actuate/clusters/{cluster_id}/grants")
    async def list_grants(
        request: Request,
        cluster_id: str,
        _actor: Annotated[str, Depends(require_admin)],
    ) -> object:
        store: PlaneStore = request.app.state.store
        return {
            "grants": [_info(g) for g in store.list_actuate_grants(cluster_id)]
        }

    @router.post("/v1/actuate/clusters/{cluster_id}/invoke")
    async def invoke(
        request: Request,
        cluster_id: str,
        body: InvokeBody,
        actor: Annotated[str, Depends(require_admin)],
    ) -> object:
        actuator: Actuator = request.app.state.actuator
        return await _invoke_endpoint(
            actuator, cluster_id, body, actor
        )

    _grant_lifecycle_routes(router)
    return router


async def _invoke_endpoint(
    actuator: Actuator, cluster_id: str, body: InvokeBody, actor: str
) -> object:
    if body.action not in ACTUATE_ACTIONS:
        return typed_error(
            400, "ACTUATE_ACTION_UNKNOWN",
            f"unknown action '{body.action}'.",
            retryable=False,
        )
    needs_target = "{target}" in ACTUATE_ACTIONS[body.action][1]
    if needs_target and not body.target:
        return typed_error(
            400, "VALIDATION_FAILED",
            f"action '{body.action}' requires a target "
            "(idempotency_key or transaction_id).",
            retryable=False,
        )
    result = await actuator.invoke(
        cluster_id=cluster_id, action=body.action,
        target=body.target, query=body.query, actor=actor,
    )
    if result.ok:
        return result
    err = result.error or "actuate failed"
    if err.startswith("actuate denied"):
        return typed_error(
            403, "ACTUATE_ACTION_NOT_ALLOWED", err, retryable=False
        )
    if "dunning suspension" in err:
        # §5.8 — not retryable: resolves via payment, not a retry.
        return typed_error(403, "ORG_SUSPENDED", err, retryable=False)
    code = 409 if "not pull-registered" in err else 502
    return typed_error(code, "ACTUATE_UPSTREAM_ERROR", err, retryable=True)


__all__ = [
    "ACTUATE_ACTIONS",
    "READ_ONLY_ACTIONS",
    "Actuator",
    "create_actuate_router",
]
