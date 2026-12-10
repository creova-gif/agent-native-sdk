"""Tenant-scoped diagnostics counters, Prometheus exporter, W3C traceparent extraction, and JSON telemetry."""

from __future__ import annotations

import json
import logging
import re
import threading
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Final

from agent_native_sdk.models import MCPDiagnosticsResponse, normalize_org_id

logger = logging.getLogger("agent_native_sdk")

_TRACEPARENT_RE = re.compile(r"^00-([0-9a-fA-F]{32})-[0-9a-fA-F]{16}-[0-9a-fA-F]{2}$")
_VALIDATION_ERROR_CODES = frozenset({"INVALID_JSON_BODY", "SCHEMA_VALIDATION_FAILED"})

_PROMETHEUS_SPECS: Final[tuple[tuple[str, str, str], ...]] = (
    ("agent_sdk_requests_total", "total_requests", "Total agent gateway requests processed."),
    ("agent_sdk_dry_runs_total", "dry_runs", "Total X-Dry-Run preview requests processed."),
    ("agent_sdk_idempotent_replays_total", "idempotent_replays", "Total cached idempotent responses replayed."),
    ("agent_sdk_validation_errors_total", "validation_errors", "Total schema and JSON validation errors returned."),
    ("agent_sdk_self_healed_total", "self_healed_count", "Total 4xx agent errors followed by a 2xx retry."),
    ("agent_sdk_rollbacks_total", "rollbacks", "Total compensating action rollbacks executed."),
)


@dataclass(slots=True)
class _OrgCounters:
    total_requests: int = 0
    dry_runs: int = 0
    idempotent_replays: int = 0
    validation_errors: int = 0
    self_healed_count: int = 0
    rollbacks: int = 0
    first_seen_at: str = ""


def _escape_prom_label(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def _format_metric_family(
    metric_name: str,
    attr_name: str,
    help_text: str,
    snapshots: list[MCPDiagnosticsResponse],
) -> list[str]:
    lines = [
        f"# HELP {metric_name} {help_text}",
        f"# TYPE {metric_name} counter",
    ]
    for diag in snapshots:
        escaped_org = _escape_prom_label(diag.org_id)
        val = int(getattr(diag, attr_name))
        lines.append(f'{metric_name}{{org_id="{escaped_org}"}} {val}')
    return lines


def extract_trace_id(traceparent: str | None) -> str:
    """Extract the 32-hex trace_id from a W3C traceparent header or generate a fresh UUIDv4 hex."""
    if traceparent:
        match = _TRACEPARENT_RE.match(traceparent.strip())
        if match is not None and match.group(1).lower() != "0" * 32:
            return match.group(1).lower()
    return uuid.uuid4().hex


def _set_bounded_fifo(mapping: dict[Any, Any], key: Any, value: Any, limit: int) -> None:
    if limit <= 0:
        return
    mapping.pop(key, None)
    while len(mapping) >= limit:
        mapping.pop(next(iter(mapping)))
    mapping[key] = value


def _resolve_mode(is_dry_run: bool, replayed: bool) -> str:
    if is_dry_run:
        return "dry_run"
    if replayed:
        return "replay"
    return "live"


def _increment_request_counters(
    counters: _OrgCounters,
    *,
    is_dry_run: bool,
    replayed: bool,
    error_code: str | None,
) -> None:
    counters.total_requests += 1
    if is_dry_run:
        counters.dry_runs += 1
    if replayed:
        counters.idempotent_replays += 1
    if error_code in _VALIDATION_ERROR_CODES:
        counters.validation_errors += 1


def _snapshot_from_counters(org: str, counters: _OrgCounters | None) -> MCPDiagnosticsResponse:
    if counters is None:
        return MCPDiagnosticsResponse(org_id=org, known_org=False)
    return MCPDiagnosticsResponse(
        org_id=org,
        total_requests=counters.total_requests,
        dry_runs=counters.dry_runs,
        idempotent_replays=counters.idempotent_replays,
        validation_errors=counters.validation_errors,
        self_healed_count=counters.self_healed_count,
        rollbacks=counters.rollbacks,
        known_org=True,
        first_seen_at=counters.first_seen_at or None,
    )


class AgentTelemetry:
    """Thread-safe bounded FIFO telemetry collector and structured JSON event logger."""

    def __init__(
        self,
        *,
        max_orgs: int = 1000,
        max_pending_correlations: int = 4096,
    ) -> None:
        self._max_orgs = max_orgs
        self._max_pending_correlations = max_pending_correlations
        self._lock = threading.RLock()
        self._org_metrics: dict[str, _OrgCounters] = {}
        self._pending_correlations: dict[tuple[str, str, str], bool] = {}

    def _touch_org_counters(self, org: str) -> _OrgCounters:
        counters = self._org_metrics.get(org)
        if counters is None:
            counters = _OrgCounters(first_seen_at=datetime.now(UTC).isoformat())
        _set_bounded_fifo(self._org_metrics, org, counters, self._max_orgs)
        return counters

    def _update_self_healed(
        self,
        corr_key: tuple[str, str, str],
        counters: _OrgCounters,
        *,
        status_code: int,
        is_agent_error: bool,
    ) -> None:
        if 400 <= status_code < 500 and is_agent_error:
            _set_bounded_fifo(
                self._pending_correlations,
                corr_key,
                True,
                self._max_pending_correlations,
            )
        elif 200 <= status_code < 300 and self._pending_correlations.pop(corr_key, False):
            counters.self_healed_count += 1

    def record_action(
        self,
        *,
        trace_id: str,
        org_id: str,
        transaction_id: str | None,
        action_name: str,
        status_code: int,
        error_code: str | None = None,
        is_dry_run: bool = False,
        replayed: bool = False,
        is_agent_error: bool = False,
        latency_ms: float = 0.0,
    ) -> None:
        """Record action counters, evaluate 4xx->2xx self-healing, and emit structured JSON telemetry."""
        org = normalize_org_id(org_id)
        # Self-heal correlation requires evidence the retry is the same logical
        # operation: a declared transaction id wins; absent one, fall back to the
        # W3C trace_id (only matches when the caller propagates traceparent — a
        # fresh generated id never collides, so untagged traffic cannot
        # false-positive a heal between unrelated traces).
        corr_key = (org, transaction_id or trace_id, action_name)
        effective_agent_error = is_agent_error or error_code is not None
        with self._lock:
            counters = self._touch_org_counters(org)
            _increment_request_counters(
                counters,
                is_dry_run=is_dry_run,
                replayed=replayed,
                error_code=error_code,
            )
            self._update_self_healed(
                corr_key,
                counters,
                status_code=status_code,
                is_agent_error=effective_agent_error,
            )
        log_event = {
            "action_name": action_name,
            "error_code": error_code,
            "latency_ms": round(latency_ms, 3),
            "mode": _resolve_mode(is_dry_run, replayed),
            "org_id": org,
            "status_code": status_code,
            "trace_id": trace_id,
            "transaction_id": transaction_id,
        }
        logger.info(json.dumps(log_event, sort_keys=True))

    def record_rollbacks(self, org_id: str, count: int) -> None:
        """Increment rolled-back action count for the normalized tenant."""
        if count <= 0:
            return
        org = normalize_org_id(org_id)
        with self._lock:
            counters = self._touch_org_counters(org)
            counters.rollbacks += count

    def get_diagnostics(self, org_id: str = "default") -> MCPDiagnosticsResponse:
        """Return a read-only diagnostics snapshot without mutating or evicting the org FIFO map."""
        org = normalize_org_id(org_id)
        with self._lock:
            return _snapshot_from_counters(org, self._org_metrics.get(org))

    def _collect_prometheus_snapshots(self, org_id: str | None) -> list[MCPDiagnosticsResponse]:
        if org_id is not None:
            return [self.get_diagnostics(org_id)]
        with self._lock:
            if not self._org_metrics:
                return [MCPDiagnosticsResponse(org_id="default")]
            return [_snapshot_from_counters(org, c) for org, c in sorted(self._org_metrics.items())]

    def render_prometheus_metrics(self, org_id: str | None = None) -> str:
        """Render Prometheus 0.0.4 text exposition format for one or all tracked tenants."""
        snapshots = self._collect_prometheus_snapshots(org_id)
        lines: list[str] = []
        for metric_name, attr_name, help_text in _PROMETHEUS_SPECS:
            lines.extend(_format_metric_family(metric_name, attr_name, help_text, snapshots))
        return "\n".join(lines) + "\n"
