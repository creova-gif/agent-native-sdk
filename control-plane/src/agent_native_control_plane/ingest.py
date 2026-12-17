"""``POST /v1/ingest/events`` — the push-path counterparty to the T8 sidecar.

Contract (spec §6.1): per-org ``ingest-write`` Bearer key; every event's
``org_id`` must equal the key's org binding; ``schema_version`` majors the
plane doesn't support are rejected typed (never silent drop); batch cap
500 events (§7.6); dedupe + forward-only transitions are atomic in the
store layer. Always 200-class on well-formed input — the sidecar's
at-least-once contract means a rejected transition is reported in the
stats, not retried forever.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Request

from agent_native_control_plane.errors import typed_error
from agent_native_control_plane.keys import (
    resolve_secret,
    usable_for_ingest,
)
from agent_native_control_plane.models import (
    MAX_BATCH_EVENTS,
    IngestBatch,
    IngestResult,
    supported_schema,
)
from agent_native_control_plane.store import OrgKeyRow, PlaneStore


def _bearer(request: Request) -> str | None:
    auth = request.headers.get("authorization", "")
    if not auth.lower().startswith("bearer "):
        return None
    return auth.split(None, 1)[1].strip() or None


async def require_ingest_key(request: Request) -> OrgKeyRow | None:
    """Resolve the Bearer secret to a live, ingest-scoped key row."""
    store: PlaneStore = request.app.state.store
    secret = _bearer(request)
    if secret is None:
        return None
    row = resolve_secret(store, secret)
    if row is not None and usable_for_ingest(row):
        store.touch_key(row.key_id, datetime.now(UTC).isoformat())
        return row
    return None


def create_ingest_router() -> APIRouter:
    router = APIRouter()

    @router.post("/v1/ingest/events")
    async def ingest_events(
        batch: IngestBatch,
        request: Request,
        key: Annotated[OrgKeyRow | None, Depends(require_ingest_key)],
    ) -> IngestResult | object:
        store: PlaneStore = request.app.state.store
        if key is None:
            auth = request.headers.get("authorization", "")
            if not auth:
                return typed_error(
                    401, "MISSING_INGEST_KEY",
                    "Authorization: Bearer <org ingestion key> is required.",
                    retryable=False,
                    hint="Mint a key via POST /v1/keys (bootstrap token).",
                )
            return typed_error(
                401, "INVALID_INGEST_KEY",
                "The presented ingestion key is unknown, revoked, or lacks "
                "the ingest-write scope.",
                retryable=False,
                hint="Rotate or re-mint the key; revoked keys are unrecoverable.",
            )
        if not supported_schema(batch.schema_version):
            return typed_error(
                415, "SCHEMA_VERSION_UNSUPPORTED",
                f"schema_version '{batch.schema_version}' is not supported by "
                f"this plane; supported major: agent-sdk-egress/1.",
                retryable=False,
                hint="Upgrade the SDK's egress schema or the plane.",
            )
        if len(batch.events) > MAX_BATCH_EVENTS:
            return typed_error(
                422, "BATCH_TOO_LARGE",
                f"batch carries {len(batch.events)} events; max {MAX_BATCH_EVENTS}.",
                retryable=True,
                hint="The sidecar flushes at its configured batch_size — lower it.",
            )
        for e in batch.events:
            if e.org_id != key.org_id:
                return typed_error(
                    403, "ORG_SCOPE_MISMATCH",
                    f"event org_id '{e.org_id}' is outside key scope "
                    f"'{key.org_id}'.",
                    retryable=False,
                    hint="Use an ingestion key minted for the event's org.",
                )
            if not supported_schema(e.schema_version):
                return typed_error(
                    415, "SCHEMA_VERSION_UNSUPPORTED",
                    f"event schema_version '{e.schema_version}' unsupported.",
                    retryable=False,
                )
        stats = store.insert_event_batch(
            batch_id=batch.batch_id,
            cluster_instance_id=batch.cluster_instance_id,
            events=batch.events,
        )
        # spec §5.3 — evaluate alert conditions on new data; delivery is
        # fire-and-forget (bounded retry inside Alerter.deliver). Inline
        # import: alerts → read → ingest is a genuine cycle.
        from agent_native_control_plane.alerts import evaluate_alerts

        evaluate_alerts(store, now_ts=datetime.now(UTC).timestamp())
        alerter = getattr(request.app.state, "alerter", None)
        if alerter is not None:
            asyncio.create_task(alerter.deliver())
        return IngestResult(
            batch_id=batch.batch_id,
            received=len(batch.events),
            inserted=stats.inserted,
            transitioned=stats.transitioned,
            deduped=stats.deduped,
            rejected=stats.rejected,
        )

    return router


__all__ = ["create_ingest_router", "require_ingest_key"]
