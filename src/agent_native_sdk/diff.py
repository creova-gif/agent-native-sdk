"""Redacted payload diff computation and non-destructive LIFO rollback preview builder."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from agent_native_sdk.models import ActionSpec, RollbackPreview, RollbackPreviewStep, normalize_org_id
from agent_native_sdk.security import redact_sensitive_data
from agent_native_sdk.store import StoredIdempotencyRecord


def compute_payload_diff(original: Mapping[str, Any], incoming: Mapping[str, Any]) -> dict[str, Any]:
    """Compute redacted added, removed, and changed top-level fields between two payloads."""
    orig_raw = dict(original)
    inc_raw = dict(incoming)
    orig_red: dict[str, Any] = redact_sensitive_data(orig_raw)
    inc_red: dict[str, Any] = redact_sensitive_data(inc_raw)
    added = {k: inc_red[k] for k in sorted(inc_red.keys() - orig_red.keys())}
    removed = {k: orig_red[k] for k in sorted(orig_red.keys() - inc_red.keys())}
    common_keys = sorted(orig_red.keys() & inc_red.keys())
    changed = {
        k: {"previous": orig_red[k], "current": inc_red[k]}
        for k in common_keys
        if orig_raw[k] != inc_raw[k]
    }
    changed_fields = sorted(added.keys() | removed.keys() | changed.keys())
    return {
        "added": added,
        "removed": removed,
        "changed": changed,
        "changed_fields": changed_fields,
    }


def _build_preview_step(
    rec: StoredIdempotencyRecord,
    actions: Mapping[str, ActionSpec],
) -> tuple[RollbackPreviewStep, str | None]:
    spec = actions.get(rec.action_name)
    reversible = spec is not None and spec.rollback_fn is not None
    step = RollbackPreviewStep(
        idempotency_key=rec.idempotency_key,
        action_name=rec.action_name,
        method=rec.method,
        path=rec.path,
        reversible=reversible,
        pre_state_snapshot=redact_sensitive_data(rec.pre_state_snapshot),
    )
    if reversible:
        return step, None
    return step, f"Action '{rec.action_name}' has no registered rollback_fn; rollback will record snapshot only."


def _resolve_preview_tx_id(
    records: Sequence[StoredIdempotencyRecord],
    idempotency_key: str | None,
    transaction_id: str | None,
) -> str | None:
    if transaction_id is not None:
        return transaction_id
    if idempotency_key is not None and records:
        return records[0].transaction_id
    return None


def build_rollback_preview(
    org_id: str,
    records: Sequence[StoredIdempotencyRecord],
    actions: Mapping[str, ActionSpec],
    *,
    idempotency_key: str | None = None,
    transaction_id: str | None = None,
) -> RollbackPreview:
    """Build a non-destructive LIFO rollback preview with redacted pre-state snapshots."""
    org = normalize_org_id(org_id)
    eff_tx = _resolve_preview_tx_id(records, idempotency_key, transaction_id)
    if not records:
        return RollbackPreview(
            org_id=org,
            idempotency_key=idempotency_key,
            transaction_id=eff_tx,
            would_rollback_count=0,
            reversible=True,
            warnings=["No active committed records matched for rollback."],
        )
    steps: list[RollbackPreviewStep] = []
    warnings: list[str] = []
    for rec in records:
        step, warn = _build_preview_step(rec, actions)
        steps.append(step)
        if warn is not None and warn not in warnings:
            warnings.append(warn)
    return RollbackPreview(
        org_id=org,
        idempotency_key=idempotency_key,
        transaction_id=eff_tx,
        would_rollback_count=len(steps),
        reversible=all(s.reversible for s in steps),
        lifo_actions=[s.action_name for s in steps],
        steps=steps,
        warnings=warnings,
    )
