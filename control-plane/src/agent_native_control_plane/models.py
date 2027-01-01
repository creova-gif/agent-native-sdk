"""Wire + read models for the ``agent-sdk-egress/1`` ingestion contract."""

from __future__ import annotations

from typing import Any

from agent_native_sdk.egress import (
    EGRESS_SCHEMA_VERSION,
    STATE_ABORTED,
    STATE_COMMIT_CONFIRMED,
    STATE_PENDING,
)
from pydantic import BaseModel, Field

SUPPORTED_SCHEMA_PREFIX = "agent-sdk-egress"
SUPPORTED_SCHEMA_MAJOR = 1
MAX_BATCH_EVENTS = 500
_TERMINAL_STATES = (STATE_COMMIT_CONFIRMED, STATE_ABORTED)
_EVENT_STATES = (STATE_PENDING, STATE_COMMIT_CONFIRMED, STATE_ABORTED)


def supported_schema(version: str) -> bool:
    """``agent-sdk-egress/<major>[.<minor>]`` — same major is accepted.

    Minor revisions add optional fields only (spec §6.4 forward-compat);
    unknown majors are rejected typed by the caller.
    """
    try:
        prefix, _, rev = version.rpartition("/")
        major = int(rev.split(".", 1)[0])
    except ValueError:
        return False
    return prefix == SUPPORTED_SCHEMA_PREFIX and major == SUPPORTED_SCHEMA_MAJOR


class IngestEvent(BaseModel):
    """One event row of a flush batch — mirrors ``EgressEvent.to_wire()``."""

    event_uuid: str
    schema_version: str = EGRESS_SCHEMA_VERSION
    kind: str
    state: str
    org_id: str
    cluster_instance_id: str
    cluster_id: str
    occurred_at: str
    idempotency_key: str | None = None
    record_seq: int | None = None
    payload: dict[str, Any] = Field(default_factory=dict)


class IngestBatch(BaseModel):
    """``POST /v1/ingest/events`` request body — mirrors the sidecar flush."""

    schema_version: str
    cluster_instance_id: str
    batch_id: str
    events: list[IngestEvent]


class IngestResult(BaseModel):
    """Per-batch ack stats — always 200-class so the sidecar stops retrying;

    rejected transitions are reported, never silently dropped (§6.1)."""

    batch_id: str
    received: int
    inserted: int
    transitioned: int
    deduped: int
    rejected: int


class OrgKeyMintResult(BaseModel):
    """Mint response — ``secret`` is copy-once, never retrievable again."""

    key_id: str
    org_id: str
    scopes: list[str]
    secret: str
    created_at: str


class OrgKeyInfo(BaseModel):
    """Listable key metadata — the hash is never exposed."""

    key_id: str
    org_id: str
    scopes: list[str]
    created_at: str
    last_used_at: str | None = None
    revoked_at: str | None = None


class ClusterSummary(BaseModel):
    cluster_id: str
    cluster_instance_id: str
    events_total: int
    committed_records: int
    pending_quarantined: int
    gap_markers: int
    last_event_at: str | None = None
    # §5.2 — committed-record counts by reversibility class; "unknown"
    # covers events that predate the payload field. Never a flat %.
    reversibility_coverage: dict[str, int] = Field(default_factory=dict)
    # §5.1/D30 — True when last ingest exceeds PLANE_FRESH_SECONDS; the
    # console gates mutation affordances on it (or re-fetches on actuate).
    stale: bool = False
    ingest_lag_seconds: float | None = None


class OrgContactBody(BaseModel):
    contact_email: str | None = Field(default=None, max_length=320)


class PilotRequestBody(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    email: str = Field(min_length=3, max_length=320)
    company: str | None = Field(default=None, max_length=200)
    use_case: str | None = Field(default=None, max_length=2000)
    source: str | None = Field(default=None, max_length=100)


class PilotRequestInfo(BaseModel):
    request_id: str
    name: str
    email: str
    company: str | None
    use_case: str | None
    source: str | None
    status: str
    created_at: str


class OrgSummary(BaseModel):
    org_id: str
    events_total: int
    committed_records: int
    clusters: list[str]
    contact_email: str | None = None


class PlaneRecord(BaseModel):
    """One COMMIT_CONFIRMED record event in the audit stream."""

    event_uuid: str
    org_id: str
    cluster_id: str
    cluster_instance_id: str
    kind: str
    state: str
    idempotency_key: str | None
    record_seq: int | None
    occurred_at: str
    payload: dict[str, Any]


class RecordsPage(BaseModel):
    records: list[PlaneRecord]
    next_since_seq: int | None = None
    quarantined_pending: int = 0
    gap_markers: int = 0


class PullClusterInfo(BaseModel):
    """Pull-topology registration state — the credential is never exposed."""

    cluster_id: str
    org_id: str
    endpoint_url: str
    status: str
    since_seq: int
    last_polled_at: str | None = None
    last_error: str | None = None
    created_at: str


class PollStats(BaseModel):
    """One poll cycle's outcome — also the response of the manual
    ``POST /v1/pull/clusters/{id}/poll`` endpoint."""

    cluster_id: str
    pages: int
    events_ingested: int
    events_deduped: int
    watermark: int
    status: str
    error: str | None = None


class ActuateGrantInfo(BaseModel):
    """A control-actuate grant — the credential is never exposed."""

    grant_id: str
    cluster_id: str
    org_id: str
    cred_id: str
    allowed_actions: list[str]
    status: str
    created_at: str
    revoked_at: str | None = None
    overlap_until: str | None = None


class ActuateInvokeResult(BaseModel):
    """Outcome of one actuate call — upstream status + result envelope."""

    ok: bool
    status_code: int | None
    result: dict[str, Any] | None = None
    error: str | None = None


class LicenseInfo(BaseModel):
    """Installed flat-license state + entitlement usage (spec §4.9).

    ``state`` is derived: ``none`` | ``active`` | ``grace`` | ``expired``."""

    state: str
    license_id: str | None = None
    org_scope: str | None = None
    seats: int | None = None
    clusters: int | None = None
    expires_at: str | None = None
    installed_at: str | None = None
    installed_by: str | None = None
    seats_used: int = 0
    clusters_used: int = 0


class UsageLine(BaseModel):
    org_id: str
    events_total: int
    committed_records: int


class UsagePeriod(BaseModel):
    """Metered usage for one calendar month (spec §4.10/§7.7)."""

    month: str
    rows: list[UsageLine]


class ReconciliationLine(BaseModel):
    """§7.7 reconciliation line item — ingest-vs-expected for one org.

    ``under_count`` = gap markers (events the SDK reported lost) +
    pending-quarantined events (held, not yet billable); the
    discrepancy ratio is ``under_count / (events_total + gap_markers)``.
    ``flagged`` at >0.5% — surfaced as a customer-visible line item,
    never silently corrected (§4.8/DD-4a)."""

    org_id: str
    events_total: int
    committed_records: int
    gap_markers: int
    pending_quarantined: int
    discrepancy_ratio: float
    flagged: bool


class ReconciliationReport(BaseModel):
    """Monthly reconciliation report (spec §7.7)."""

    month: str
    threshold: float
    rows: list[ReconciliationLine]


class BillingEventInfo(BaseModel):
    """A deduped billing-provider webhook event — payload stays server-
    side; only the envelope is listed."""

    event_id: str
    provider: str
    event_type: str
    livemode: bool
    received_at: str


class BillingTier(BaseModel):
    """One priced option in a track — ``price_cents=None`` means the
    band is intentionally unpriced (contact for current pricing)."""

    name: str
    price_cents: int | None = None
    period: str = "month"  # "month" | "year"


class BillingTracks(BaseModel):
    """PERSUADE track options (spec §5.7) — prices are billing-config
    values, never hardcoded in the UI."""

    metered_tiers: list[BillingTier]
    flat_bands: list[BillingTier]
    trial_days: int
    refund_window_days: int
    benchmark_url: str | None = None
    eval_report_url: str | None = None


class DunningInfo(BaseModel):
    """An org's derived dunning state (spec §5.8) — derived at read from
    retained billing webhook payloads, never stored."""

    org_id: str
    state: str  # "grace" | "suspended"
    since: str
    grace_until: str | None = None
    retention_until: str | None = None


class ApprovalInfo(BaseModel):
    """One dry-run approval grant derived from ``approval.granted``
    egress events (spec §4.4) — expiry-ordered by the endpoint.
    ``state``: ``pending`` (live, unconsumed), ``consumed`` (a committed
    record carries the same request fingerprint), ``expired`` (TTL
    lapsed unused)."""

    request_fingerprint: str
    org_id: str
    cluster_id: str
    cluster_instance_id: str
    action_name: str
    method: str
    path: str
    actor_sub: str | None
    expires_at: float
    ttl_remaining_seconds: float
    granted_at: str
    consumed_at: str | None
    state: str


__all__ = [
    "EGRESS_SCHEMA_VERSION",
    "MAX_BATCH_EVENTS",
    "STATE_ABORTED",
    "STATE_COMMIT_CONFIRMED",
    "STATE_PENDING",
    "_EVENT_STATES",
    "_TERMINAL_STATES",
    "supported_schema",
    "IngestEvent",
    "IngestBatch",
    "IngestResult",
    "OrgKeyMintResult",
    "OrgKeyInfo",
    "ActuateGrantInfo",
    "ActuateInvokeResult",
    "ApprovalInfo",
    "BillingEventInfo",
    "LicenseInfo",
    "UsageLine",
    "UsagePeriod",
    "PollStats",
    "PullClusterInfo",
    "ClusterSummary",
    "OrgSummary",
    "PlaneRecord",
    "RecordsPage",
]
