"""Fleet -> Cluster -> Org -> Records read path (spec §1, §4).

Scoped to the presenting key's org binding — a key minted for ``org-a``
can never read ``org-b`` data. Quarantine is derived at read time:
``state='PENDING'`` events older than ``PLANE_QUARANTINE_SECONDS`` are
reported as ``pending_quarantined`` — the plane never infers their
absence and never surfaces them as records.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import StreamingResponse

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
    OrgContactBody,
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
EXPORT_MAX_RANGE = 10_000
EXPORT_SCHEMA_VERSION = "agent-sdk-audit-export/1"


def _export_line(row: Any) -> bytes:
    """Canonical JSONL bytes for one exported wire record — sorted keys,
    compact separators, same contract as the SDK's export stream."""
    entry = {
        "event_uuid": row.event_uuid,
        "kind": row.kind,
        "state": row.state,
        "org_id": row.org_id,
        "cluster_id": row.cluster_id,
        "cluster_instance_id": row.cluster_instance_id,
        "idempotency_key": row.idempotency_key,
        "record_seq": row.record_seq,
        "occurred_at": row.occurred_at,
        "payload": row.payload,
    }
    return (
        json.dumps(entry, sort_keys=True, separators=(",", ":"), default=str)
        .encode("utf-8")
    )


def _sign_manifest(manifest: dict[str, Any], signing_key: str) -> None:
    """Attach the HMAC-SHA256 ``signature`` block — same wire shape as the
    SDK's ``sign_export_manifest`` (canonical JSON sans signature)."""
    canonical = json.dumps(
        manifest, sort_keys=True, separators=(",", ":"), default=str
    ).encode("utf-8")
    manifest["signature"] = {
        "algorithm": "hmac-sha256",
        "key_id": hashlib.sha256(signing_key.encode("utf-8")).hexdigest()[:12],
        "value": hmac.new(
            signing_key.encode("utf-8"), canonical, hashlib.sha256
        ).hexdigest(),
        "note": (
            "verify over the canonical manifest (sans signature) for "
            "authenticity; recompute entry hashes for integrity"
        ),
    }


def _iter_export(
    store: PlaneStore, *, org_id: str, cluster_id: str | None,
    seq_lo: int, seq_hi: int, export_id: str, actor: str,
    signing_key: str | None = None,
) -> Iterator[bytes]:
    """Single-pass export: hash each line as it yields; the manifest is
    recorded only when the stream completes, so it can never describe
    bytes the client did not receive (same contract as the SDK side)."""
    entry_hashes: list[str] = []
    cursor = seq_lo
    while cursor <= seq_hi:
        page = store.iter_export_events(
            org_id=org_id, cluster_id=cluster_id,
            seq_lo=cursor, seq_hi=seq_hi, limit=500,
        )
        if not page:
            break
        top = cursor
        for row in page:
            if row.record_seq is not None:
                top = max(top, row.record_seq + 1)
            line = _export_line(row)
            entry_hashes.append(hashlib.sha256(line + b"\n").hexdigest())
            yield line + b"\n"
        if top <= cursor:
            break
        cursor = top
    manifest = {
        "schema_version": EXPORT_SCHEMA_VERSION,
        "export_id": export_id,
        "org_id": org_id,
        "cluster_id": cluster_id,
        "seq_lo": seq_lo,
        "seq_hi": seq_hi,
        "count": len(entry_hashes),
        "entry_sha256": entry_hashes,
        "chain_sha256": hashlib.sha256(
            "".join(entry_hashes).encode("ascii")).hexdigest(),
        "algorithm": "sha256",
        "integrity_note": "unsigned export per D11; recompute verifies "
                          "integrity, not authenticity",
        "exported_by": actor,
        "exported_at": datetime.now(UTC).isoformat(),
    }
    if signing_key:
        _sign_manifest(manifest, signing_key)
    store.audit_actuate(
        actor=actor, action="export.records", cluster_id=export_id,
        org_id=org_id, detail=manifest,
    )


_CONTACT_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _actor_of(key: OrgKeyRow | OperatorRow) -> str:
    return key.email if isinstance(key, OperatorRow) else f"key:{key.key_id}"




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


def _freshness(
    last_event_at: str | None, fresh_seconds: float
) -> tuple[bool, float | None]:
    """§5.1/D30 — (stale, ingest_lag_seconds). A cluster with no events is
    stale by definition (nothing has ever landed)."""
    if not last_event_at:
        return True, None
    try:
        lag = (
            datetime.now(UTC) - datetime.fromisoformat(last_event_at)
        ).total_seconds()
    except ValueError:
        return True, None
    return lag > fresh_seconds, lag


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
        fresh: float = request.app.state.fresh_seconds
        clusters: list[ClusterSummary] = []
        for c in rows:
            stale, lag = _freshness(c.last_event_at, fresh)
            clusters.append(
                ClusterSummary(
                    cluster_id=c.cluster_id,
                    cluster_instance_id=c.cluster_instance_id,
                    events_total=c.events_total,
                    committed_records=c.committed_records,
                    pending_quarantined=c.pending_quarantined,
                    gap_markers=c.gap_markers,
                    last_event_at=c.last_event_at,
                    reversibility_coverage=c.reversibility_coverage,
                    stale=stale,
                    ingest_lag_seconds=lag,
                )
            )
        return {"clusters": clusters}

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
                    contact_email=o.contact_email,
                )
                for o in orgs
            ]
        }

    @router.put("/v1/orgs/{org_id}/contact")
    async def set_org_contact(
        org_id: str,
        request: Request,
        body: OrgContactBody,
        key: Annotated[OrgKeyRow | OperatorRow | None, Depends(require_read_key)],
    ) -> dict[str, str | None] | object:
        """Org-scoped self-service contact registration (spec §7.8 — the
        plane needs a reachable address to notify orgs of incidents)."""
        if key is None:
            return _unauthorized(request)
        guard = _org_guard(key, org_id)
        if guard is not None:
            return guard
        email = body.contact_email
        if email is not None:
            email = email.strip()
            if not _CONTACT_EMAIL_RE.match(email):
                return typed_error(
                    422, "VALIDATION_FAILED",
                    "contact_email must look like an email address.",
                    retryable=False,
                )
        store: PlaneStore = request.app.state.store
        store.set_org_contact(org_id=org_id, contact_email=email, actor=_actor_of(key))
        return {"org_id": org_id, "contact_email": email}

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
                "Session-authed reads must pass ?org_id=; records are "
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

    @router.get("/v1/records/export")
    async def export_records(
        request: Request,
        key: Annotated[OrgKeyRow | OperatorRow | None, Depends(require_read_key)],
        org_id: str | None = Query(default=None),
        cluster_id: str | None = Query(default=None),
        from_seq: int = Query(default=1, ge=0),
        to_seq: int = Query(default=EXPORT_MAX_RANGE, ge=1),
    ) -> object:
        """JSONL records export + SHA-256 checksum manifest (spec §4.6
        third tier — the `agent-sdk-audit-export/1` contract the SDK's
        own audit exporter emits). Streams single-pass; the manifest is
        recorded to ``operator_audit`` only on stream completion."""
        if key is None:
            return _unauthorized(request)
        org = _read_org(key, org_id)
        if org is None:
            return typed_error(
                400, "ORG_REQUIRED",
                "Session-authed exports must pass ?org_id=.",
                retryable=False,
            )
        guard = _org_guard(key, org)
        if guard is not None:
            return guard
        if to_seq - from_seq + 1 > EXPORT_MAX_RANGE:
            return typed_error(
                400, "EXPORT_RANGE_INVALID",
                f"export range exceeds {EXPORT_MAX_RANGE} records. "
                "narrow from_seq/to_seq.",
                retryable=False,
            )
        store: PlaneStore = request.app.state.store
        export_id = f"exp_{uuid.uuid4().hex}"
        lines = _iter_export(
            store, org_id=org, cluster_id=cluster_id,
            seq_lo=from_seq, seq_hi=to_seq,
            export_id=export_id, actor=_actor_of(key),
            signing_key=getattr(request.app.state, "audit_signing_key", None),
        )
        return StreamingResponse(
            lines,
            media_type="application/x-ndjson",
            headers={
                "X-Export-Id": export_id,
                "X-Export-Schema": EXPORT_SCHEMA_VERSION,
                "Content-Disposition":
                    f'attachment; filename="audit-export-{export_id[:12]}.jsonl"',
            },
        )

    @router.get("/v1/exports")
    async def list_exports(
        request: Request,
        key: Annotated[OrgKeyRow | OperatorRow | None, Depends(require_read_key)],
        org_id: str | None = Query(default=None),
        limit: int = Query(default=50, ge=1, le=200),
    ) -> dict[str, object] | object:
        """Export manifest registry — rows from the export audit trail so
        auditors can recompute integrity offline (§4.6/D11)."""
        if key is None:
            return _unauthorized(request)
        org = _read_org(key, org_id)
        store: PlaneStore = request.app.state.store
        rows = [
            r for r in store.audit_log(org_id=org, limit=limit * 4)
            if r.get("action") == "export.records"
        ][:limit]
        manifests = []
        for r in rows:
            try:
                detail = json.loads(r.get("detail_json") or "{}")
            except (json.JSONDecodeError, TypeError):
                detail = {}
            manifests.append({
                "export_id": detail.get("export_id"),
                "org_id": detail.get("org_id"),
                "cluster_id": detail.get("cluster_id"),
                "seq_lo": detail.get("seq_lo"),
                "seq_hi": detail.get("seq_hi"),
                "count": detail.get("count"),
                "chain_sha256": detail.get("chain_sha256"),
                "exported_by": detail.get("exported_by"),
                "exported_at": detail.get("exported_at"),
            })
        return {"exports": manifests}

    @router.get("/v1/exports/{export_id}")
    async def get_export_manifest(
        export_id: str,
        request: Request,
        key: Annotated[OrgKeyRow | OperatorRow | None, Depends(require_read_key)],
    ) -> dict[str, object] | object:
        if key is None:
            return _unauthorized(request)
        store: PlaneStore = request.app.state.store
        org = _read_org(key, None)
        for r in store.audit_log(org_id=org, limit=500):
            if r.get("action") != "export.records":
                continue
            try:
                detail = json.loads(r.get("detail_json") or "{}")
            except (json.JSONDecodeError, TypeError):
                continue
            if detail.get("export_id") == export_id:
                guard = _org_guard(key, str(detail.get("org_id") or ""))
                if guard is not None:
                    return guard
                return {"manifest": detail}
        return typed_error(
            404, "EXPORT_NOT_FOUND",
            f"no export {export_id!r} recorded.", retryable=False)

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
                "Session-authed reads must pass ?org_id=; quarantine is "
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
                "Session-authed reads must pass ?org_id=; events are "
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
