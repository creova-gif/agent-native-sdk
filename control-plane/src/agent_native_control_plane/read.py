"""Fleet -> Cluster -> Org -> Records read path (spec §1, §4).

Scoped to the presenting key's org binding — a key minted for ``org-a``
can never read ``org-b`` data. Quarantine is derived at read time:
``state='PENDING'`` events older than ``PLANE_QUARANTINE_SECONDS`` are
reported as ``pending_quarantined`` — the plane never infers their
absence and never surfaces them as records.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request

from agent_native_control_plane.auth import (
    RotationRequired,
    operator_from_request,
)
from agent_native_control_plane.errors import typed_error
from agent_native_control_plane.ingest import _bearer
from agent_native_control_plane.keys import resolve_secret, usable_for_read
from agent_native_control_plane.models import (
    ApprovalInfo,
    ClusterSummary,
    OrgSummary,
    PlaneRecord,
    RecordsPage,
)
from agent_native_control_plane.store import (
    OperatorRow,
    OrgKeyRow,
    PlaneStore,
)

MAX_PAGE_LIMIT = 1000


async def require_read_key(request: Request) -> OrgKeyRow | OperatorRow | None:
    """Read-principal auth — an explicit ``Bearer`` org key wins over an
    ambient session cookie (fail-closed: a presented credential governs;
    a bad one is never rescued by the session). No header → session."""
    secret = _bearer(request)
    if secret is not None:
        store: PlaneStore = request.app.state.store
        row = resolve_secret(store, secret)
        if row is not None and usable_for_read(row):
            store.touch_key(row.key_id, datetime.now(UTC).isoformat())
            return row
        return None
    resolved = operator_from_request(request)
    if resolved is not None:
        if resolved[1].must_rotate:
            raise RotationRequired
        return resolved[1]
    return None


def _quarantine_before(request: Request) -> str:
    seconds = float(request.app.state.quarantine_seconds)
    return (datetime.now(UTC) - timedelta(seconds=seconds)).isoformat()


def _unauthorized(request: Request) -> object:
    auth = request.headers.get("authorization", "")
    if not auth:
        return typed_error(
            401, "MISSING_INGEST_KEY",
            "An operator session or Authorization: Bearer <org key> is "
            "required.",
            retryable=False,
        )
    return typed_error(
        401, "INVALID_INGEST_KEY",
        "The presented key is unknown, revoked, or lacks a read scope.",
        retryable=False,
    )


def _org_guard(key: OrgKeyRow | OperatorRow, org_id: str) -> object | None:
    if isinstance(key, OperatorRow):
        return None  # sessions read tenant-wide (T-18 single-tenant MVP)
    if org_id != key.org_id:
        return typed_error(
            403, "ORG_SCOPE_MISMATCH",
            f"requested org '{org_id}' is outside key scope '{key.org_id}'.",
            retryable=False,
        )
    return None


def _read_org(key: OrgKeyRow | OperatorRow, org_id: str | None) -> str | None:
    """Effective org filter — keys pin to their binding; sessions may
    view all orgs or narrow via ``?org_id=``."""
    if isinstance(key, OperatorRow):
        return org_id
    return org_id or key.org_id


def create_read_router() -> APIRouter:
    router = APIRouter()

    @router.get("/v1/clusters")
    async def list_clusters(
        request: Request,
        key: Annotated[OrgKeyRow | OperatorRow | None, Depends(require_read_key)],
        org_id: str | None = Query(default=None),
    ) -> dict[str, list[ClusterSummary]] | object:
        if key is None:
            return _unauthorized(request)
        org = _read_org(key, org_id)
        guard = _org_guard(key, org) if org is not None else None
        if guard is not None:
            return guard
        store: PlaneStore = request.app.state.store
        rows = store.list_clusters(
            org_id=org, quarantine_before=_quarantine_before(request)
        )
        return {
            "clusters": [
                ClusterSummary(
                    cluster_id=c.cluster_id,
                    cluster_instance_id=c.cluster_instance_id,
                    events_total=c.events_total,
                    committed_records=c.committed_records,
                    pending_quarantined=c.pending_quarantined,
                    gap_markers=c.gap_markers,
                    last_event_at=c.last_event_at,
                )
                for c in rows
            ]
        }

    @router.get("/v1/orgs")
    async def list_orgs(
        request: Request,
        key: Annotated[OrgKeyRow | OperatorRow | None, Depends(require_read_key)],
    ) -> dict[str, list[OrgSummary]] | object:
        if key is None:
            return _unauthorized(request)
        store: PlaneStore = request.app.state.store
        orgs = store.list_orgs(org_id=_read_org(key, None))
        return {
            "orgs": [
                OrgSummary(
                    org_id=o.org_id,
                    events_total=o.events_total,
                    committed_records=o.committed_records,
                    clusters=o.clusters,
                )
                for o in orgs
            ]
        }

    @router.get("/v1/records")
    async def list_records(
        request: Request,
        key: Annotated[OrgKeyRow | OperatorRow | None, Depends(require_read_key)],
        org_id: str | None = Query(default=None),
        cluster_id: str | None = Query(default=None),
        since_seq: int = Query(default=0, ge=0),
        limit: int = Query(default=200, ge=1, le=MAX_PAGE_LIMIT),
    ) -> RecordsPage | object:
        if key is None:
            return _unauthorized(request)
        org = _read_org(key, org_id)
        if org is None:
            return typed_error(
                400, "ORG_REQUIRED",
                "Session-authed reads must pass ?org_id= — records are "
                "org-scoped.",
                retryable=False,
            )
        guard = _org_guard(key, org)
        if guard is not None:
            return guard
        store: PlaneStore = request.app.state.store
        rows = store.iter_records(
            org_id=org, since_seq=since_seq, limit=limit, cluster_id=cluster_id
        )
        quarantined = store.count_quarantined(
            org_id=org, quarantine_before=_quarantine_before(request)
        )
        gaps = store.count_gap_markers(org_id=org)
        seqs = [r.record_seq for r in rows if r.record_seq is not None]
        return RecordsPage(
            records=[
                PlaneRecord(
                    event_uuid=r.event_uuid,
                    org_id=r.org_id,
                    cluster_id=r.cluster_id,
                    cluster_instance_id=r.cluster_instance_id,
                    kind=r.kind,
                    state=r.state,
                    idempotency_key=r.idempotency_key,
                    record_seq=r.record_seq,
                    occurred_at=r.occurred_at,
                    payload=r.payload,
                )
                for r in rows
            ],
            next_since_seq=max(seqs) if seqs else None,
            quarantined_pending=quarantined,
            gap_markers=gaps,
        )

    @router.get("/v1/quarantine")
    async def list_quarantined(
        request: Request,
        key: Annotated[OrgKeyRow | OperatorRow | None, Depends(require_read_key)],
        org_id: str | None = Query(default=None),
        limit: int = Query(default=200, ge=1, le=MAX_PAGE_LIMIT),
    ) -> dict[str, list[PlaneRecord]] | object:
        if key is None:
            return _unauthorized(request)
        org = _read_org(key, org_id)
        if org is None:
            return typed_error(
                400, "ORG_REQUIRED",
                "Session-authed reads must pass ?org_id= — quarantine is "
                "org-scoped.",
                retryable=False,
            )
        guard = _org_guard(key, org)
        if guard is not None:
            return guard
        store: PlaneStore = request.app.state.store
        rows = store.list_quarantined(
            org_id=org,
            quarantine_before=_quarantine_before(request),
            limit=limit,
        )
        return {
            "quarantined": [
                PlaneRecord(
                    event_uuid=r.event_uuid,
                    org_id=r.org_id,
                    cluster_id=r.cluster_id,
                    cluster_instance_id=r.cluster_instance_id,
                    kind=r.kind,
                    state=r.state,
                    idempotency_key=r.idempotency_key,
                    record_seq=r.record_seq,
                    occurred_at=r.occurred_at,
                    payload=r.payload,
                )
                for r in rows
            ]
        }

    @router.get("/v1/events")
    async def list_events(
        request: Request,
        key: Annotated[OrgKeyRow | OperatorRow | None, Depends(require_read_key)],
        org_id: str | None = Query(default=None),
        cluster_id: str | None = Query(default=None),
        kind: str | None = Query(default=None),
        limit: int = Query(default=200, ge=1, le=MAX_PAGE_LIMIT),
    ) -> dict[str, object] | object:
        """Raw egress stream per org (spec §4.8) — every kind and state,
        newest first. The console's egress view renders gap-marker
        reconciliation + the wire as the plane provably saw it."""
        if key is None:
            return _unauthorized(request)
        org = _read_org(key, org_id)
        if org is None:
            return typed_error(
                400, "ORG_REQUIRED",
                "Session-authed reads must pass ?org_id= — events are "
                "org-scoped.",
                retryable=False,
            )
        guard = _org_guard(key, org)
        if guard is not None:
            return guard
        store: PlaneStore = request.app.state.store
        rows = store.iter_events(
            org_id=org, limit=limit, cluster_id=cluster_id, kind=kind
        )
        return {
            "events": [
                PlaneRecord(
                    event_uuid=r.event_uuid,
                    org_id=r.org_id,
                    cluster_id=r.cluster_id,
                    cluster_instance_id=r.cluster_instance_id,
                    kind=r.kind,
                    state=r.state,
                    idempotency_key=r.idempotency_key,
                    record_seq=r.record_seq,
                    occurred_at=r.occurred_at,
                    payload=r.payload,
                )
                for r in rows
            ],
            "gap_markers": store.count_gap_markers(org_id=org),
            "quarantined_pending": store.count_quarantined(
                org_id=org, quarantine_before=_quarantine_before(request)
            ),
        }

    @router.get("/v1/approvals")
    async def list_approvals(
        request: Request,
        key: Annotated[OrgKeyRow | OperatorRow | None, Depends(require_read_key)],
        org_id: str | None = Query(default=None),
        state: str | None = Query(default=None, pattern="^(pending|consumed|expired)$"),
    ) -> dict[str, list[ApprovalInfo]] | object:
        """Dry-run approval queue (spec §4.4) — expiry-ordered, org is a
        *filter* not a boundary: sessions see the tenant-wide queue,
        org keys pin to their binding."""
        if key is None:
            return _unauthorized(request)
        org = _read_org(key, org_id)
        guard = _org_guard(key, org) if org is not None else None
        if guard is not None:
            return guard
        store: PlaneStore = request.app.state.store
        now = datetime.now(UTC).timestamp()
        rows = store.list_approvals(org_id=org, now=now)
        if state is not None:
            rows = [r for r in rows if r.state == state]
        return {
            "approvals": [
                ApprovalInfo(
                    request_fingerprint=r.request_fingerprint,
                    org_id=r.org_id,
                    cluster_id=r.cluster_id,
                    cluster_instance_id=r.cluster_instance_id,
                    action_name=r.action_name,
                    method=r.method,
                    path=r.path,
                    actor_sub=r.actor_sub,
                    expires_at=r.expires_at,
                    ttl_remaining_seconds=round(
                        max(0.0, r.expires_at - now), 1
                    ),
                    granted_at=r.granted_at,
                    consumed_at=r.consumed_at,
                    state=r.state,
                )
                for r in rows
            ]
        }

    @router.get("/v1/audit")
    async def list_audit(
        request: Request,
        key: Annotated[OrgKeyRow | OperatorRow | None, Depends(require_read_key)],
        org_id: str | None = Query(default=None),
        limit: int = Query(default=200, ge=1, le=MAX_PAGE_LIMIT),
    ) -> dict[str, list[dict[str, object]]] | object:
        if key is None:
            return _unauthorized(request)
        org = _read_org(key, org_id)
        guard = _org_guard(key, org) if org is not None else None
        if guard is not None:
            return guard
        store: PlaneStore = request.app.state.store
        return {"audit": store.audit_log(org_id=org, limit=limit)}

    return router



__all__ = ["create_read_router", "require_read_key"]
