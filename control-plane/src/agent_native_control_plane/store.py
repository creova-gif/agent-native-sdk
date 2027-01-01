"""Plane datastore — ``PlaneStore`` protocol with SQLite + Postgres backends.

Single-writer semantics for ingest batches mirror ADR-008: the SQLite lane
serializes the batch inside ``BEGIN IMMEDIATE``; Postgres uses a single
conditional upsert — both make ``event_uuid`` dedupe + the forward-only
PENDING -> terminal state transition atomic. PENDING-quarantine is a
derived read-time view (state='PENDING' older than the quarantine bound),
never a stored flag.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol, runtime_checkable

from agent_native_control_plane.models import (
    STATE_ABORTED,
    STATE_COMMIT_CONFIRMED,
    STATE_PENDING,
    IngestEvent,
)

_TERMINAL = (STATE_COMMIT_CONFIRMED, STATE_ABORTED)


def _utcnow() -> str:
    return datetime.now(UTC).isoformat()


@dataclass(slots=True)
class EventStats:
    """Per-batch classification returned by ``insert_event_batch``."""

    inserted: int = 0
    transitioned: int = 0
    deduped: int = 0
    rejected: int = 0


@dataclass(slots=True)
class OrgKeyRow:
    key_id: str
    prefix: str
    org_id: str
    scopes: list[str]
    key_hash: str
    salt: str
    created_at: str
    last_used_at: str | None = None
    revoked_at: str | None = None


@dataclass(slots=True)
class EventRow:
    event_uuid: str
    kind: str
    state: str
    org_id: str
    cluster_id: str
    cluster_instance_id: str
    idempotency_key: str | None
    record_seq: int | None
    occurred_at: str
    payload: dict[str, Any]


@dataclass(slots=True)
class ClusterRow:
    cluster_id: str
    cluster_instance_id: str
    events_total: int
    committed_records: int
    pending_quarantined: int
    gap_markers: int
    last_event_at: str | None
    # §5.2 — committed-record counts keyed by reversibility class
    # ("reversible" | "compensatable" | "irreversible" | "unknown").
    reversibility_coverage: dict[str, int] = field(default_factory=dict)


def _coverage(r: Any) -> dict[str, int]:
    """Reversibility-class counts from a cluster rollup row (§5.2 — the
    remainder of committed_records beyond the three classes is 'unknown':
    events emitted before the payload carried the field)."""
    if isinstance(r, tuple):  # PostgresPlaneStore rows
        return {"reversible": int(r[7] or 0),
                "compensatable": int(r[8] or 0),
                "irreversible": int(r[9] or 0)}
    return {"reversible": int(r["cov_reversible"] or 0),
            "compensatable": int(r["cov_compensatable"] or 0),
            "irreversible": int(r["cov_irreversible"] or 0)}


@dataclass(slots=True)
class OrgRow:
    org_id: str
    events_total: int
    committed_records: int
    clusters: list[str] = field(default_factory=list)
    contact_email: str | None = None


@dataclass(slots=True)
class PilotRequestRow:
    request_id: str
    name: str
    email: str
    company: str | None
    use_case: str | None
    source: str | None
    status: str
    created_at: str


@dataclass(slots=True)
class PullCredentialRow:
    """AES-GCM-encrypted pull credential — decryptable because the plane
    must *present* it (spec §7.4 permits KMS-encrypted storage)."""

    cred_id: str
    org_id: str
    secret_enc: str
    nonce: str
    created_at: str
    revoked_at: str | None = None


@dataclass(slots=True)
class ActuateGrantRow:
    """A ``control-actuate`` grant — an encrypted customer API key plus a
    per-action allowlist, bound to a pull-registered cluster (spec §6.3)."""

    grant_id: str
    cluster_id: str
    org_id: str
    cred_id: str
    allowed_actions: list[str]
    status: str
    created_at: str
    revoked_at: str | None = None
    overlap_until: str | None = None


@dataclass(slots=True)
class PullClusterRow:
    """Pull-topology registration — the hosted plane polls the customer
    endpoint's ``/v1/records`` and re-ingests through the dedupe path."""

    cluster_id: str
    org_id: str
    endpoint_url: str
    cred_id: str
    since_seq: int
    status: str
    last_polled_at: str | None
    last_error: str | None
    created_at: str


@dataclass(slots=True)
class OperatorRow:
    """A plane operator (D36) — the secret is copy-once, hashed at rest.

    ``role`` is one of ``owner`` | ``operator`` | ``auditor``; the first
    operator ever created is forced to ``owner`` (bootstrap)."""

    operator_id: str
    email: str
    role: str
    secret_hash: str
    salt: str
    created_at: str
    last_login_at: str | None = None
    disabled_at: str | None = None
    failed_attempts: int = 0
    locked_until: str | None = None
    must_rotate: int = 0


@dataclass(slots=True)
class SessionRow:
    """A server-side operator session — token hashed at rest, idle +
    absolute expiry enforced at resolve time (spec §3)."""

    session_id: str
    prefix: str
    operator_id: str
    token_hash: str
    salt: str
    created_at: str
    last_active_at: str
    expires_at: str
    revoked_at: str | None = None


@dataclass(slots=True)
class LicenseRow:
    """An installed flat-track license (spec §4.9/D16) — Ed25519-signed
    entitlement verified offline at install time; state (active/grace/
    expired) is derived from ``expires_at`` at read time."""

    license_id: str
    org_scope: str
    seats: int
    clusters: int
    expires_at: str
    payload_json: str
    signature: str
    installed_at: str
    installed_by: str
    revoked_at: str | None = None


@dataclass(slots=True)
class BillingEventRow:
    """A deduped billing-provider webhook event (spec §7.7) — raw payload
    retained for reconciliation; ``event_id`` is the dedupe key."""

    event_id: str
    provider: str
    event_type: str
    livemode: int
    payload_json: str
    received_at: str


@dataclass(slots=True)
class UsageRow:
    """Metered usage derived from ingest events (spec §7.7) — dedupe by
    ``event_uuid`` upstream means counts are honest by construction."""

    org_id: str
    events_total: int
    committed_records: int


@dataclass(slots=True)
class ReconRow:
    """§7.7 reconciliation line item — ingest-vs-expected per org over a
    window. ``gap_markers`` are SDK-reported delivery gaps (events that
    never landed); ``pending_quarantined`` are held events not yet
    billable. Both are honest under-counts, surfaced — never corrected."""

    org_id: str
    events_total: int
    committed_records: int
    gap_markers: int
    pending_quarantined: int


@dataclass(slots=True)
class AlertDestinationRow:
    """A webhook alert destination (spec §7.3) — https-only, SSRF-checked
    at registration and again at send time."""

    dest_id: str
    url: str
    enabled: int
    created_by: str
    created_at: str


@dataclass(slots=True)
class AlertRow:
    """A derived alert (spec §5.3) — conditions evaluated over plane data;
    ``dedup_key`` suppresses repeats while open or within the 5-min window;
    ``deep_link`` names the console surface the alert resolves to."""

    alert_id: str
    condition: str
    dedup_key: str
    org_id: str | None
    cluster_id: str | None
    detail: str
    state: str
    deep_link: str
    fired_at: str
    acked_at: str | None = None
    acked_by: str | None = None
    delivered_at: str | None = None


@dataclass(slots=True)
class ApprovalRow:
    """A dry-run approval grant derived from ``approval.granted`` egress
    events, correlated to consumption via ``record.committed`` payloads
    carrying the same ``request_fingerprint`` (spec §4.4).

    ``expires_at`` is a unix timestamp emitted by the SDK; ``state`` is
    derived — ``consumed`` is a historical fact and wins over ``expired``
    (a grant used inside its TTL reports consumed even when viewed after
    expiry; an unused lapsed grant reports expired)."""

    request_fingerprint: str
    org_id: str
    cluster_id: str
    cluster_instance_id: str
    action_name: str
    method: str
    path: str
    actor_sub: str | None
    expires_at: float
    granted_at: str
    consumed_at: str | None
    state: str


@runtime_checkable
class PlaneStore(Protocol):
    """Persistence contract the ingestion + read routers depend on."""

    def open(self) -> None: ...

    def close(self) -> None: ...

    def insert_event_batch(
        self, *, batch_id: str, cluster_instance_id: str, events: list[IngestEvent]
    ) -> EventStats: ...

    def mint_key(
        self,
        *,
        key_id: str,
        prefix: str,
        org_id: str,
        scopes: list[str],
        key_hash: str,
        salt: str,
        actor: str,
    ) -> OrgKeyRow: ...

    def find_key_by_prefix(self, prefix: str) -> OrgKeyRow | None: ...

    def touch_key(self, key_id: str, used_at: str) -> None: ...

    def revoke_key(self, key_id: str, *, actor: str) -> bool: ...

    def list_keys(self, org_id: str | None = None) -> list[OrgKeyRow]: ...

    def list_clusters(
        self, *, org_id: str | None, quarantine_before: str
    ) -> list[ClusterRow]: ...

    def list_orgs(self, *, org_id: str | None = None) -> list[OrgRow]: ...
    def set_org_contact(self, *, org_id: str, contact_email: str | None, actor: str) -> None: ...
    def create_pilot_request(
        self, *, request_id: str, name: str, email: str,
        company: str | None, use_case: str | None, source: str | None,
        created_at: str,
    ) -> PilotRequestRow: ...
    def list_pilot_requests(self, *, limit: int) -> list[PilotRequestRow]: ...

    def iter_records(
        self, *, org_id: str, since_seq: int, limit: int,
        cluster_id: str | None = None,
    ) -> list[EventRow]: ...

    def iter_events(
        self, *, org_id: str, limit: int,
        cluster_id: str | None = None, kind: str | None = None,
    ) -> list[EventRow]: ...

    def iter_export_events(
        self, *, org_id: str, cluster_id: str | None,
        seq_lo: int, seq_hi: int, limit: int,
    ) -> list[EventRow]:
        """Committed ``record.committed`` rows in ``[seq_lo, seq_hi]``,
        ``record_seq``-ascending — the export sweep's pages (spec §4.6
        third tier). Bounded by ``EXPORT_MAX_RANGE`` callers."""
        ...

    def count_quarantined(self, *, org_id: str, quarantine_before: str) -> int: ...

    def list_quarantined(
        self, *, org_id: str, quarantine_before: str, limit: int
    ) -> list[EventRow]: ...

    def count_gap_markers(self, *, org_id: str) -> int: ...

    def audit_log(self, *, org_id: str | None, limit: int) -> list[dict[str, Any]]: ...

    def put_pull_credential(
        self, *, cred_id: str, org_id: str, secret_enc: str, nonce: str, actor: str
    ) -> None: ...

    def get_pull_credential(self, cred_id: str) -> PullCredentialRow | None: ...

    def revoke_pull_credential(self, cred_id: str, *, actor: str) -> bool: ...

    def register_pull_cluster(
        self, *, cluster_id: str, org_id: str, endpoint_url: str,
        cred_id: str, actor: str,
    ) -> PullClusterRow | None: ...

    def get_pull_cluster(self, cluster_id: str) -> PullClusterRow | None: ...

    def list_pull_clusters(self) -> list[PullClusterRow]: ...

    def set_pull_status(self, cluster_id: str, *, status: str, actor: str) -> bool: ...

    def report_pull(
        self, *, cluster_id: str, watermark: int | None, polled_at: str,
        last_error: str | None,
    ) -> None: ...

    def delete_pull_cluster(self, cluster_id: str, *, actor: str) -> bool: ...

    def put_actuate_grant(
        self, *, grant_id: str, cluster_id: str, org_id: str, cred_id: str,
        allowed_actions: list[str], actor: str,
    ) -> None: ...

    def get_actuate_grant(self, grant_id: str) -> ActuateGrantRow | None: ...

    def list_actuate_grants(
        self, cluster_id: str, *, status: str | None = None
    ) -> list[ActuateGrantRow]: ...

    def set_actuate_status(self, grant_id: str, *, status: str, actor: str) -> bool: ...
    def set_actuate_overlap(
        self, grant_id: str, *, overlap_until: str, actor: str
    ) -> bool: ...

    def audit_actuate(
        self, *, actor: str, action: str, cluster_id: str, org_id: str,
        detail: dict[str, Any],
    ) -> None: ...

    def create_destination(
        self, *, dest_id: str, url: str, actor: str,
    ) -> AlertDestinationRow: ...

    def list_destinations(self) -> list[AlertDestinationRow]: ...

    def set_destination_enabled(
        self, dest_id: str, *, enabled: int, actor: str
    ) -> bool: ...

    def delete_destination(self, dest_id: str, *, actor: str) -> bool: ...

    def upsert_alert(
        self, *, alert_id: str, condition: str, dedup_key: str,
        org_id: str | None, cluster_id: str | None, detail: str,
        deep_link: str, fired_at: str, now_ts: float,
    ) -> AlertRow | None:
        """Insert the alert when no open alert shares ``dedup_key`` and the
        last firing for it is outside the 5-minute dedup window (§7.3).
        Returns the new row when fired, else ``None``."""
        ...

    def list_alerts(
        self, *, state: str | None = None, limit: int = 100
    ) -> list[AlertRow]: ...

    def ack_alert(self, alert_id: str, *, actor: str) -> bool: ...

    def mark_alert_delivered(self, alert_id: str) -> None: ...

    def delete_org_data(self, *, org_id: str, actor: str) -> dict[str, int]:
        """Danger-zone tenant deletion (spec §4.11/§7.2) — erases an org's
        ingest events, keys, pull registrations + credentials, actuate
        grants, and alerts (both org-scoped and cluster-scoped NULL-org
        rows for the org's clusters), and writes a deletion receipt to
        ``operator_audit``. Returns per-table row counts."""
        ...

    def count_operators(self) -> int: ...

    def bootstrap_owner(
        self, *, operator_id: str, email: str, secret_hash: str,
        salt: str, actor: str,
    ) -> OperatorRow | None: ...

    def create_operator(
        self, *, operator_id: str, email: str, role: str, secret_hash: str,
        salt: str, actor: str, must_rotate: int = 0,
    ) -> OperatorRow: ...

    def get_operator(self, operator_id: str) -> OperatorRow | None: ...

    def get_operator_by_email(self, email: str) -> OperatorRow | None: ...

    def list_operators(self) -> list[OperatorRow]: ...

    def set_operator_disabled(
        self, operator_id: str, *, disabled_at: str | None, actor: str
    ) -> bool: ...

    def record_login_result(
        self, operator_id: str, *, at: str, ok: bool, failed_attempts: int,
        locked_until: str | None,
    ) -> None: ...

    def create_session(
        self, *, session_id: str, prefix: str, operator_id: str,
        token_hash: str, salt: str, expires_at: str,
    ) -> SessionRow: ...

    def find_session_by_prefix(self, prefix: str) -> SessionRow | None: ...

    def touch_session(self, session_id: str, *, last_active_at: str) -> None: ...

    def revoke_session(self, session_id: str, *, revoked_at: str, actor: str) -> bool: ...

    def revoke_sessions_for_operator(
        self, operator_id: str, *, revoked_at: str, actor: str,
        except_session_id: str | None = None,
    ) -> int: ...

    def prune_sessions(self, *, before: str) -> int:
        """Drop expired + revoked session rows — they can never resolve
        again, and an unbounded sessions table is operational debt.
        Called lazily on login. Returns the rowcount."""
        ...

    def prune_events(self, *, before: str) -> int:
        """Governance-metadata retention (spec §7.2) — drop ingest
        events older than the retention window (default 13 months).
        Billing/audit exports issued from those rows are immutable
        artifacts and unaffected. Returns the rowcount."""
        ...

    def prune_operator_audit(self, *, before: str) -> int:
        """Operator-audit retention (spec §7.2) — the operator audit
        log keeps a separate 24-month window. Returns the rowcount."""
        ...

    def set_operator_role(
        self, operator_id: str, *, role: str, actor: str
    ) -> bool: ...

    def set_operator_secret(
        self, operator_id: str, *, secret_hash: str, salt: str,
        must_rotate: int, actor: str,
    ) -> bool: ...

    def install_license(
        self, *, license_id: str, org_scope: str, seats: int, clusters: int,
        expires_at: str, payload_json: str, signature: str, actor: str,
    ) -> LicenseRow | None: ...

    def get_license(self) -> LicenseRow | None: ...

    def revoke_license(self, license_id: str, *, actor: str) -> bool: ...

    def put_billing_event(
        self, *, event_id: str, provider: str, event_type: str,
        livemode: int, payload_json: str,
    ) -> bool: ...

    def list_billing_events(
        self, *, provider: str | None = None, limit: int = 100
    ) -> list[BillingEventRow]: ...

    def billing_usage(self, *, start: str, end: str) -> list[UsageRow]: ...
    def billing_reconciliation(
        self, *, start: str, end: str, quarantine_before: str
    ) -> list[ReconRow]: ...

    def list_approvals(
        self, *, org_id: str | None = None, now: float
    ) -> list[ApprovalRow]: ...


_SQLITE_SCHEMA = """
CREATE TABLE IF NOT EXISTS ingest_events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    event_uuid TEXT NOT NULL UNIQUE,
    batch_id TEXT NOT NULL,
    schema_version TEXT NOT NULL,
    kind TEXT NOT NULL,
    state TEXT NOT NULL,
    org_id TEXT NOT NULL,
    cluster_instance_id TEXT NOT NULL,
    cluster_id TEXT NOT NULL,
    idempotency_key TEXT,
    record_seq INTEGER,
    occurred_at TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    ingested_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_org_seq ON ingest_events (org_id, record_seq);
CREATE INDEX IF NOT EXISTS idx_events_cluster ON ingest_events (cluster_instance_id);
CREATE INDEX IF NOT EXISTS idx_events_state ON ingest_events (state, occurred_at);

CREATE TABLE IF NOT EXISTS org_keys (
    key_id TEXT PRIMARY KEY,
    prefix TEXT NOT NULL UNIQUE,
    org_id TEXT NOT NULL,
    scopes_json TEXT NOT NULL,
    key_hash TEXT NOT NULL,
    salt TEXT NOT NULL,
    created_at TEXT NOT NULL,
    last_used_at TEXT,
    revoked_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_keys_org ON org_keys (org_id);

CREATE TABLE IF NOT EXISTS org_contacts (
    org_id TEXT PRIMARY KEY,
    contact_email TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS pilot_requests (
    request_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    email TEXT NOT NULL,
    company TEXT,
    use_case TEXT,
    source TEXT,
    status TEXT NOT NULL DEFAULT 'new',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_pilot_created ON pilot_requests (created_at);

CREATE TABLE IF NOT EXISTS operator_audit (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    target TEXT NOT NULL,
    org_id TEXT,
    occurred_at TEXT NOT NULL,
    detail_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS alert_destinations (
    dest_id TEXT PRIMARY KEY,
    url TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS alerts (
    alert_id TEXT PRIMARY KEY,
    condition TEXT NOT NULL,
    dedup_key TEXT NOT NULL,
    org_id TEXT,
    cluster_id TEXT,
    detail TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'open',
    deep_link TEXT NOT NULL,
    fired_at TEXT NOT NULL,
    acked_at TEXT,
    acked_by TEXT,
    delivered_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_alerts_dedup ON alerts (dedup_key);
CREATE INDEX IF NOT EXISTS idx_alerts_state ON alerts (state);

CREATE TABLE IF NOT EXISTS pull_credentials (
    cred_id TEXT PRIMARY KEY,
    org_id TEXT NOT NULL,
    secret_enc TEXT NOT NULL,
    nonce TEXT NOT NULL,
    created_at TEXT NOT NULL,
    revoked_at TEXT
);

CREATE TABLE IF NOT EXISTS pull_clusters (
    cluster_id TEXT PRIMARY KEY,
    org_id TEXT NOT NULL,
    endpoint_url TEXT NOT NULL,
    cred_id TEXT NOT NULL,
    since_seq INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'active',
    last_polled_at TEXT,
    last_error TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS actuate_grants (
    grant_id TEXT PRIMARY KEY,
    cluster_id TEXT NOT NULL,
    org_id TEXT NOT NULL,
    cred_id TEXT NOT NULL,
    allowed_actions_json TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active',
    created_at TEXT NOT NULL,
    revoked_at TEXT,
    overlap_until TEXT
);

CREATE TABLE IF NOT EXISTS operators (
    operator_id TEXT PRIMARY KEY,
    email TEXT NOT NULL UNIQUE,
    role TEXT NOT NULL,
    secret_hash TEXT NOT NULL,
    salt TEXT NOT NULL,
    created_at TEXT NOT NULL,
    last_login_at TEXT,
    disabled_at TEXT,
    failed_attempts INTEGER NOT NULL DEFAULT 0,
    locked_until TEXT,
    must_rotate INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS sessions (
    session_id TEXT PRIMARY KEY,
    prefix TEXT NOT NULL UNIQUE,
    operator_id TEXT NOT NULL,
    token_hash TEXT NOT NULL,
    salt TEXT NOT NULL,
    created_at TEXT NOT NULL,
    last_active_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    revoked_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_sessions_operator ON sessions (operator_id);

CREATE TABLE IF NOT EXISTS licenses (
    license_id TEXT PRIMARY KEY,
    org_scope TEXT NOT NULL,
    seats INTEGER NOT NULL,
    clusters INTEGER NOT NULL,
    expires_at TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    signature TEXT NOT NULL,
    installed_at TEXT NOT NULL,
    installed_by TEXT NOT NULL,
    revoked_at TEXT
);

CREATE TABLE IF NOT EXISTS billing_events (
    event_id TEXT PRIMARY KEY,
    provider TEXT NOT NULL,
    event_type TEXT NOT NULL,
    livemode INTEGER NOT NULL DEFAULT 0,
    payload_json TEXT NOT NULL,
    received_at TEXT NOT NULL
);
"""

_EVENT_COLS = (
    "event_uuid, batch_id, schema_version, kind, state, org_id, "
    "cluster_instance_id, cluster_id, idempotency_key, record_seq, "
    "occurred_at, payload_json, ingested_at"
)


def _event_params(
    e: IngestEvent, batch_id: str, cluster_instance_id: str, ingested_at: str
) -> tuple[Any, ...]:
    return (
        e.event_uuid,
        batch_id,
        e.schema_version,
        e.kind,
        e.state,
        e.org_id,
        cluster_instance_id,
        e.cluster_id,
        e.idempotency_key,
        e.record_seq,
        e.occurred_at,
        json.dumps(e.payload, sort_keys=True, separators=(",", ":")),
        ingested_at,
    )


def _key_row(r: Any) -> OrgKeyRow:
    cols = (
        "key_id, prefix, org_id, scopes_json, key_hash, salt, created_at, "
        "last_used_at, revoked_at"
    )
    row = dict(zip(cols.split(", "), r, strict=True)) if not isinstance(r, dict) else r
    return OrgKeyRow(
        key_id=row["key_id"],
        prefix=row["prefix"],
        org_id=row["org_id"],
        scopes=json.loads(row["scopes_json"]),
        key_hash=row["key_hash"],
        salt=row["salt"],
        created_at=row["created_at"],
        last_used_at=row["last_used_at"],
        revoked_at=row["revoked_at"],
    )


def _event_row(r: Any) -> EventRow:
    cols = (
        "event_uuid, kind, state, org_id, cluster_id, cluster_instance_id, "
        "idempotency_key, record_seq, occurred_at, payload_json"
    )
    row = dict(zip(cols.split(", "), r, strict=True)) if not isinstance(r, dict) else r
    return EventRow(
        event_uuid=row["event_uuid"],
        kind=row["kind"],
        state=row["state"],
        org_id=row["org_id"],
        cluster_id=row["cluster_id"],
        cluster_instance_id=row["cluster_instance_id"],
        idempotency_key=row["idempotency_key"],
        record_seq=row["record_seq"],
        occurred_at=row["occurred_at"],
        payload=json.loads(row["payload_json"]),
    )


def _pull_cred_row(r: Any) -> PullCredentialRow:
    cols = "cred_id, org_id, secret_enc, nonce, created_at, revoked_at"
    row = dict(zip(cols.split(", "), r, strict=True)) if not isinstance(r, dict) else r
    return PullCredentialRow(
        cred_id=row["cred_id"], org_id=row["org_id"],
        secret_enc=row["secret_enc"], nonce=row["nonce"],
        created_at=row["created_at"], revoked_at=row["revoked_at"],
    )


def _pull_cluster_row(r: Any) -> PullClusterRow:
    cols = (
        "cluster_id, org_id, endpoint_url, cred_id, since_seq, status, "
        "last_polled_at, last_error, created_at"
    )
    row = dict(zip(cols.split(", "), r, strict=True)) if not isinstance(r, dict) else r
    return PullClusterRow(
        cluster_id=row["cluster_id"], org_id=row["org_id"],
        endpoint_url=row["endpoint_url"], cred_id=row["cred_id"],
        since_seq=int(row["since_seq"]), status=row["status"],
        last_polled_at=row["last_polled_at"], last_error=row["last_error"],
        created_at=row["created_at"],
    )


def _actuate_grant_row(r: Any) -> ActuateGrantRow:
    cols = (
        "grant_id, cluster_id, org_id, cred_id, allowed_actions_json, "
        "status, created_at, revoked_at, overlap_until"
    )
    row = dict(zip(cols.split(", "), r, strict=True)) if not isinstance(r, dict) else r
    return ActuateGrantRow(
        grant_id=row["grant_id"], cluster_id=row["cluster_id"],
        org_id=row["org_id"], cred_id=row["cred_id"],
        allowed_actions=json.loads(row["allowed_actions_json"]),
        status=row["status"], created_at=row["created_at"],
        revoked_at=row["revoked_at"], overlap_until=row["overlap_until"],
    )


_OPERATOR_COLS = (
    "operator_id", "email", "role", "secret_hash", "salt", "created_at",
    "last_login_at", "disabled_at", "failed_attempts", "locked_until",
    "must_rotate",
)
_SESSION_COLS = (
    "session_id", "prefix", "operator_id", "token_hash", "salt",
    "created_at", "last_active_at", "expires_at", "revoked_at",
)


def _operator_row(r: Any) -> OperatorRow:
    row = dict(zip(_OPERATOR_COLS, r, strict=True)) if not isinstance(r, dict) else r
    return OperatorRow(
        operator_id=row["operator_id"], email=row["email"], role=row["role"],
        secret_hash=row["secret_hash"], salt=row["salt"],
        created_at=row["created_at"], last_login_at=row["last_login_at"],
        disabled_at=row["disabled_at"], failed_attempts=row["failed_attempts"],
        locked_until=row["locked_until"], must_rotate=row["must_rotate"],
    )


def _session_row(r: Any) -> SessionRow:
    row = dict(zip(_SESSION_COLS, r, strict=True)) if not isinstance(r, dict) else r
    return SessionRow(
        session_id=row["session_id"], prefix=row["prefix"],
        operator_id=row["operator_id"], token_hash=row["token_hash"],
        salt=row["salt"], created_at=row["created_at"],
        last_active_at=row["last_active_at"], expires_at=row["expires_at"],
        revoked_at=row["revoked_at"],
    )


_PULL_CRED_COLS = "cred_id, org_id, secret_enc, nonce, created_at, revoked_at"
_ACTUATE_GRANT_COLS = (
    "grant_id, cluster_id, org_id, cred_id, allowed_actions_json, "
    "status, created_at, revoked_at, overlap_until"
)
_PULL_CLUSTER_COLS = (
    "cluster_id, org_id, endpoint_url, cred_id, since_seq, status, "
    "last_polled_at, last_error, created_at"
)




_LICENSE_COLS = (
    "license_id, org_scope, seats, clusters, expires_at, payload_json, "
    "signature, installed_at, installed_by, revoked_at"
)

_DEST_COLS = "dest_id, url, enabled, created_by, created_at"
_ALERT_COLS = (
    "alert_id, condition, dedup_key, org_id, cluster_id, detail, state, "
    "deep_link, fired_at, acked_at, acked_by, delivered_at"
)
_BILLING_EVENT_COLS = (
    "event_id, provider, event_type, livemode, payload_json, received_at"
)


def _license_row(r: Any) -> LicenseRow:
    row = (
        dict(zip(_LICENSE_COLS.split(", "), r, strict=True))
        if not isinstance(r, dict) else r
    )
    return LicenseRow(
        license_id=row["license_id"],
        org_scope=row["org_scope"],
        seats=row["seats"],
        clusters=row["clusters"],
        expires_at=row["expires_at"],
        payload_json=row["payload_json"],
        signature=row["signature"],
        installed_at=row["installed_at"],
        installed_by=row["installed_by"],
        revoked_at=row["revoked_at"],
    )


def _billing_event_row(r: Any) -> BillingEventRow:
    row = (
        dict(zip(_BILLING_EVENT_COLS.split(", "), r, strict=True))
        if not isinstance(r, dict) else r
    )
    return BillingEventRow(
        event_id=row["event_id"],
        provider=row["provider"],
        event_type=row["event_type"],
        livemode=row["livemode"],
        payload_json=row["payload_json"],
        received_at=row["received_at"],
    )


def _dest_row(r: Any) -> AlertDestinationRow:
    row = (
        dict(zip(_DEST_COLS.split(", "), r, strict=True))
        if not isinstance(r, dict) else r
    )
    return AlertDestinationRow(
        dest_id=row["dest_id"], url=row["url"], enabled=int(row["enabled"]),
        created_by=row["created_by"], created_at=row["created_at"],
    )


def _alert_row(r: Any) -> AlertRow:
    row = (
        dict(zip(_ALERT_COLS.split(", "), r, strict=True))
        if not isinstance(r, dict) else r
    )
    return AlertRow(
        alert_id=row["alert_id"], condition=row["condition"],
        dedup_key=row["dedup_key"], org_id=row["org_id"],
        cluster_id=row["cluster_id"], detail=row["detail"],
        state=row["state"], deep_link=row["deep_link"],
        fired_at=row["fired_at"], acked_at=row["acked_at"],
        acked_by=row["acked_by"], delivered_at=row["delivered_at"],
    )


class SQLitePlaneStore:
    """SQLite plane store — deterministic dev/test lane + self-host-lite.

    Batches run inside ``BEGIN IMMEDIATE`` so check-then-act per event is
    serialized (single-writer invariant, same as the SDK's SQLiteStore).
    """

    def __init__(self, path: str = "control_plane.db") -> None:
        self._path = path
        self._lock = threading.Lock()
        self._conn: sqlite3.Connection | None = None

    def open(self) -> None:
        if self._conn is None:
            self._conn = sqlite3.connect(self._path, check_same_thread=False)
            self._conn.row_factory = sqlite3.Row
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA busy_timeout=5000")
            self._conn.executescript(_SQLITE_SCHEMA)
            # pre-release drift: actuate_grants pre-dates overlap_until
            cols = {
                r[1] for r in self._conn.execute(
                    "PRAGMA table_info(actuate_grants)"
                )
            }
            if "overlap_until" not in cols:
                self._conn.execute(
                    "ALTER TABLE actuate_grants ADD COLUMN overlap_until TEXT"
                )
            self._conn.commit()

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    def _require(self) -> sqlite3.Connection:
        if self._conn is None:
            raise RuntimeError("SQLitePlaneStore not open")
        return self._conn

    def insert_event_batch(
        self, *, batch_id: str, cluster_instance_id: str, events: list[IngestEvent]
    ) -> EventStats:
        stats = EventStats()
        ingested_at = _utcnow()
        with self._lock:
            conn = self._require()
            conn.execute("BEGIN IMMEDIATE")
            try:
                for e in events:
                    existing = conn.execute(
                        "SELECT state FROM ingest_events WHERE event_uuid = ?",
                        (e.event_uuid,),
                    ).fetchone()
                    if existing is None:
                        conn.execute(
                            f"INSERT INTO ingest_events ({_EVENT_COLS}) "
                            f"VALUES ({', '.join(['?'] * 13)})",
                            _event_params(e, batch_id, cluster_instance_id, ingested_at),
                        )
                        stats.inserted += 1
                    elif existing["state"] == e.state:
                        stats.deduped += 1
                    elif existing["state"] == STATE_PENDING and e.state in _TERMINAL:
                        conn.execute(
                            "UPDATE ingest_events SET state = ?, "
                            "record_seq = COALESCE(?, record_seq), "
                            "payload_json = ?, ingested_at = ? "
                            "WHERE event_uuid = ?",
                            (
                                e.state,
                                e.record_seq,
                                json.dumps(e.payload, sort_keys=True, separators=(",", ":")),
                                ingested_at,
                                e.event_uuid,
                            ),
                        )
                        stats.transitioned += 1
                    else:
                        stats.rejected += 1
                conn.commit()
            except Exception:
                conn.rollback()
                raise
        return stats

    def mint_key(
        self,
        *,
        key_id: str,
        prefix: str,
        org_id: str,
        scopes: list[str],
        key_hash: str,
        salt: str,
        actor: str,
    ) -> OrgKeyRow:
        created_at = _utcnow()
        with self._lock:
            conn = self._require()
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute(
                    "INSERT INTO org_keys (key_id, prefix, org_id, scopes_json, "
                    "key_hash, salt, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (key_id, prefix, org_id, json.dumps(scopes), key_hash, salt, created_at),
                )
                conn.execute(
                    "INSERT INTO operator_audit (actor, action, target, org_id, "
                    "occurred_at, detail_json) VALUES (?, ?, ?, ?, ?, ?)",
                    (actor, "key.mint", key_id, org_id, created_at, json.dumps({"scopes": scopes})),
                )
                conn.commit()
            except Exception:
                conn.rollback()
                raise
        return OrgKeyRow(
            key_id=key_id, prefix=prefix, org_id=org_id, scopes=list(scopes),
            key_hash=key_hash, salt=salt, created_at=created_at,
        )

    def find_key_by_prefix(self, prefix: str) -> OrgKeyRow | None:
        row = self._require().execute(
            "SELECT key_id, prefix, org_id, scopes_json, key_hash, salt, "
            "created_at, last_used_at, revoked_at FROM org_keys WHERE prefix = ?",
            (prefix,),
        ).fetchone()
        return _key_row(dict(row)) if row else None

    def touch_key(self, key_id: str, used_at: str) -> None:
        with self._lock:
            self._require().execute(
                "UPDATE org_keys SET last_used_at = ? WHERE key_id = ?", (used_at, key_id)
            )
            self._require().commit()

    def revoke_key(self, key_id: str, *, actor: str) -> bool:
        revoked_at = _utcnow()
        with self._lock:
            conn = self._require()
            conn.execute("BEGIN IMMEDIATE")
            try:
                cur = conn.execute(
                    "UPDATE org_keys SET revoked_at = ? WHERE key_id = ? AND revoked_at IS NULL",
                    (revoked_at, key_id),
                )
                if cur.rowcount:
                    conn.execute(
                        "INSERT INTO operator_audit (actor, action, target, org_id, "
                        "occurred_at, detail_json) VALUES (?, ?, ?, ?, ?, ?)",
                        (actor, "key.revoke", key_id, None, revoked_at, "{}"),
                    )
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            return cur.rowcount > 0

    def list_keys(self, org_id: str | None = None) -> list[OrgKeyRow]:
        if org_id is None:
            rows = self._require().execute(
                "SELECT key_id, prefix, org_id, scopes_json, key_hash, salt, "
                "created_at, last_used_at, revoked_at FROM org_keys ORDER BY created_at"
            ).fetchall()
        else:
            rows = self._require().execute(
                "SELECT key_id, prefix, org_id, scopes_json, key_hash, salt, "
                "created_at, last_used_at, revoked_at FROM org_keys "
                "WHERE org_id = ? ORDER BY created_at",
                (org_id,),
            ).fetchall()
        return [_key_row(dict(r)) for r in rows]

    def list_clusters(
        self, *, org_id: str | None, quarantine_before: str
    ) -> list[ClusterRow]:
        where = "WHERE org_id = ?" if org_id is not None else ""
        rows = self._require().execute(
            f"""
            SELECT cluster_id, cluster_instance_id, COUNT(*) AS events_total,
                SUM(CASE WHEN kind = 'record.committed' AND state = 'COMMIT_CONFIRMED'
                         THEN 1 ELSE 0 END) AS committed_records,
                SUM(CASE WHEN state = 'PENDING' AND occurred_at < ?
                         THEN 1 ELSE 0 END) AS pending_quarantined,
                SUM(CASE WHEN kind = 'gap.marker' THEN 1 ELSE 0 END) AS gap_markers,
                MAX(occurred_at) AS last_event_at,
                SUM(CASE WHEN kind = 'record.committed' AND state = 'COMMIT_CONFIRMED'
                         AND json_extract(payload_json, '$.reversibility') = 'reversible'
                         THEN 1 ELSE 0 END) AS cov_reversible,
                SUM(CASE WHEN kind = 'record.committed' AND state = 'COMMIT_CONFIRMED'
                         AND json_extract(payload_json, '$.reversibility') = 'compensatable'
                         THEN 1 ELSE 0 END) AS cov_compensatable,
                SUM(CASE WHEN kind = 'record.committed' AND state = 'COMMIT_CONFIRMED'
                         AND json_extract(payload_json, '$.reversibility') = 'irreversible'
                         THEN 1 ELSE 0 END) AS cov_irreversible
            FROM ingest_events {where}
            GROUP BY cluster_id, cluster_instance_id
            ORDER BY last_event_at DESC
            """,
            (quarantine_before, org_id) if org_id is not None else (quarantine_before,),
        ).fetchall()
        return [
            ClusterRow(
                cluster_id=r["cluster_id"],
                cluster_instance_id=r["cluster_instance_id"],
                events_total=r["events_total"],
                committed_records=r["committed_records"],
                pending_quarantined=r["pending_quarantined"],
                gap_markers=r["gap_markers"],
                last_event_at=r["last_event_at"],
                reversibility_coverage=_coverage(r),
            )
            for r in rows
        ]

    def list_orgs(self, *, org_id: str | None = None) -> list[OrgRow]:
        where = "WHERE org_id = ?" if org_id is not None else ""
        params = (org_id,) if org_id is not None else ()
        rows = self._require().execute(
            f"""
            SELECT org_id, COUNT(*) AS events_total,
                SUM(CASE WHEN kind = 'record.committed' AND state = 'COMMIT_CONFIRMED'
                         THEN 1 ELSE 0 END) AS committed_records
            FROM ingest_events {where}
            GROUP BY org_id ORDER BY org_id
            """,
            params,
        ).fetchall()
        contacts = {
            r["org_id"]: r["contact_email"]
            for r in self._require()
            .execute("SELECT org_id, contact_email FROM org_contacts")
            .fetchall()
        }
        result = []
        for r in rows:
            clusters = self._require().execute(
                "SELECT DISTINCT cluster_id FROM ingest_events WHERE org_id = ? ORDER BY cluster_id",
                (r["org_id"],),
            ).fetchall()
            result.append(
                OrgRow(
                    org_id=r["org_id"],
                    events_total=r["events_total"],
                    committed_records=r["committed_records"],
                    clusters=[c["cluster_id"] for c in clusters],
                    contact_email=contacts.get(r["org_id"]),
                )
            )
        return result

    def set_org_contact(self, *, org_id: str, contact_email: str | None, actor: str) -> None:
        now = _utcnow()
        with self._lock:
            conn = self._require()
            conn.execute("BEGIN IMMEDIATE")
            try:
                if contact_email is None:
                    conn.execute("DELETE FROM org_contacts WHERE org_id = ?", (org_id,))
                else:
                    conn.execute(
                        "INSERT INTO org_contacts (org_id, contact_email, updated_at) "
                        "VALUES (?,?,?) ON CONFLICT(org_id) DO UPDATE SET "
                        "contact_email=excluded.contact_email, updated_at=excluded.updated_at",
                        (org_id, contact_email, now),
                    )
                conn.execute(
                    "INSERT INTO operator_audit (actor, action, target, org_id, "
                    "occurred_at, detail_json) VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        actor,
                        "org.contact_set" if contact_email is not None else "org.contact_cleared",
                        org_id,
                        org_id,
                        now,
                        json.dumps({"contact_email": contact_email}),
                    ),
                )
                conn.commit()
            except Exception:
                conn.rollback()
                raise

    def create_pilot_request(
        self, *, request_id: str, name: str, email: str,
        company: str | None, use_case: str | None, source: str | None,
        created_at: str,
    ) -> PilotRequestRow:
        with self._lock:
            self._require().execute(
                "INSERT INTO pilot_requests (request_id, name, email, company, "
                "use_case, source, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (request_id, name, email, company, use_case, source, created_at),
            )
            self._require().commit()
        return PilotRequestRow(
            request_id=request_id, name=name, email=email, company=company,
            use_case=use_case, source=source, status="new", created_at=created_at,
        )

    def list_pilot_requests(self, *, limit: int) -> list[PilotRequestRow]:
        rows = self._require().execute(
            "SELECT request_id, name, email, company, use_case, source, "
            "status, created_at FROM pilot_requests "
            "ORDER BY created_at DESC LIMIT ?",
            (max(1, min(limit, 500)),),
        ).fetchall()
        return [
            PilotRequestRow(
                request_id=r["request_id"], name=r["name"], email=r["email"],
                company=r["company"], use_case=r["use_case"], source=r["source"],
                status=r["status"], created_at=r["created_at"],
            )
            for r in rows
        ]

    def iter_records(
        self, *, org_id: str, since_seq: int, limit: int,
        cluster_id: str | None = None,
    ) -> list[EventRow]:
        sql = """
            SELECT event_uuid, kind, state, org_id, cluster_id,
                cluster_instance_id, idempotency_key, record_seq,
                occurred_at, payload_json
            FROM ingest_events
            WHERE org_id = ? AND state = 'COMMIT_CONFIRMED'
                AND record_seq IS NOT NULL AND record_seq > ?
            """
        params: list[object] = [org_id, since_seq]
        if cluster_id is not None:
            sql += " AND cluster_id = ?"
            params.append(cluster_id)
        sql += " ORDER BY record_seq LIMIT ?"
        params.append(limit)
        rows = self._require().execute(sql, params).fetchall()
        return [_event_row(dict(r)) for r in rows]

    def iter_events(
        self, *, org_id: str, limit: int,
        cluster_id: str | None = None, kind: str | None = None,
    ) -> list[EventRow]:
        """Raw egress stream per org — every kind and state, newest first;
        the console's egress/buffer view renders the honest wire as seen."""
        sql = """
            SELECT event_uuid, kind, state, org_id, cluster_id,
                cluster_instance_id, idempotency_key, record_seq,
                occurred_at, payload_json
            FROM ingest_events WHERE org_id = ?
            """
        params: list[object] = [org_id]
        if cluster_id is not None:
            sql += " AND cluster_id = ?"
            params.append(cluster_id)
        if kind is not None:
            sql += " AND kind = ?"
            params.append(kind)
        sql += " ORDER BY occurred_at DESC, seq DESC LIMIT ?"
        params.append(limit)
        rows = self._require().execute(sql, params).fetchall()
        return [_event_row(dict(r)) for r in rows]

    def iter_export_events(
        self, *, org_id: str, cluster_id: str | None,
        seq_lo: int, seq_hi: int, limit: int,
    ) -> list[EventRow]:
        sql = """
            SELECT event_uuid, kind, state, org_id, cluster_id,
                cluster_instance_id, idempotency_key, record_seq,
                occurred_at, payload_json
            FROM ingest_events
            WHERE org_id = ? AND kind = 'record.committed'
                AND state = 'COMMIT_CONFIRMED'
                AND record_seq >= ? AND record_seq <= ?
            """
        params: list[object] = [org_id, seq_lo, seq_hi]
        if cluster_id is not None:
            sql += " AND cluster_id = ?"
            params.append(cluster_id)
        sql += " ORDER BY record_seq ASC LIMIT ?"
        params.append(limit)
        rows = self._require().execute(sql, params).fetchall()
        return [_event_row(dict(r)) for r in rows]

    def count_quarantined(self, *, org_id: str, quarantine_before: str) -> int:
        row = self._require().execute(
            "SELECT COUNT(*) AS n FROM ingest_events "
            "WHERE org_id = ? AND state = 'PENDING' AND occurred_at < ?",
            (org_id, quarantine_before),
        ).fetchone()
        return int(row["n"])

    def list_quarantined(
        self, *, org_id: str, quarantine_before: str, limit: int
    ) -> list[EventRow]:
        rows = self._require().execute(
            "SELECT event_uuid, kind, state, org_id, cluster_id, "
            "cluster_instance_id, idempotency_key, record_seq, occurred_at, "
            "payload_json FROM ingest_events "
            "WHERE org_id = ? AND state = 'PENDING' AND occurred_at < ? "
            "ORDER BY occurred_at LIMIT ?",
            (org_id, quarantine_before, limit),
        ).fetchall()
        return [_event_row(dict(r)) for r in rows]

    def count_gap_markers(self, *, org_id: str) -> int:
        row = self._require().execute(
            "SELECT COUNT(*) AS n FROM ingest_events "
            "WHERE org_id = ? AND kind = 'gap.marker'",
            (org_id,),
        ).fetchone()
        return int(row["n"])

    def audit_log(self, *, org_id: str | None, limit: int) -> list[dict[str, Any]]:
        if org_id is None:
            rows = self._require().execute(
                "SELECT * FROM operator_audit ORDER BY seq DESC LIMIT ?", (limit,)
            ).fetchall()
        else:
            rows = self._require().execute(
                "SELECT * FROM operator_audit WHERE org_id = ? OR org_id IS NULL "
                "ORDER BY seq DESC LIMIT ?",
                (org_id, limit),
            ).fetchall()
        return [dict(r) for r in rows]

    def put_pull_credential(
        self, *, cred_id: str, org_id: str, secret_enc: str, nonce: str, actor: str
    ) -> None:
        created_at = _utcnow()
        with self._lock:
            conn = self._require()
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute(
                    f"INSERT INTO pull_credentials ({_PULL_CRED_COLS}) "
                    "VALUES (?, ?, ?, ?, ?, NULL)",
                    (cred_id, org_id, secret_enc, nonce, created_at),
                )
                conn.execute(
                    "INSERT INTO operator_audit (actor, action, target, org_id, "
                    "occurred_at, detail_json) VALUES (?, ?, ?, ?, ?, ?)",
                    (actor, "pull.credential.grant", cred_id, org_id, created_at, "{}"),
                )
                conn.commit()
            except Exception:
                conn.rollback()
                raise

    def get_pull_credential(self, cred_id: str) -> PullCredentialRow | None:
        row = self._require().execute(
            f"SELECT {_PULL_CRED_COLS} FROM pull_credentials "
            "WHERE cred_id = ? AND revoked_at IS NULL",
            (cred_id,),
        ).fetchone()
        return _pull_cred_row(dict(row)) if row else None

    def revoke_pull_credential(self, cred_id: str, *, actor: str) -> bool:
        revoked_at = _utcnow()
        with self._lock:
            conn = self._require()
            conn.execute("BEGIN IMMEDIATE")
            try:
                cur = conn.execute(
                    "UPDATE pull_credentials SET revoked_at = ? "
                    "WHERE cred_id = ? AND revoked_at IS NULL",
                    (revoked_at, cred_id),
                )
                if cur.rowcount:
                    conn.execute(
                        "INSERT INTO operator_audit (actor, action, target, org_id, "
                        "occurred_at, detail_json) VALUES (?, ?, ?, ?, ?, ?)",
                        (actor, "pull.credential.revoke", cred_id, None, revoked_at, "{}"),
                    )
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            return cur.rowcount > 0

    def register_pull_cluster(
        self, *, cluster_id: str, org_id: str, endpoint_url: str,
        cred_id: str, actor: str,
    ) -> PullClusterRow | None:
        created_at = _utcnow()
        with self._lock:
            conn = self._require()
            conn.execute("BEGIN IMMEDIATE")
            try:
                dup = conn.execute(
                    "SELECT 1 FROM pull_clusters WHERE cluster_id = ?",
                    (cluster_id,),
                ).fetchone()
                if dup is not None:
                    conn.rollback()
                    return None
                conn.execute(
                    f"INSERT INTO pull_clusters ({_PULL_CLUSTER_COLS}) "
                    "VALUES (?, ?, ?, ?, 0, 'active', NULL, NULL, ?)",
                    (cluster_id, org_id, endpoint_url, cred_id, created_at),
                )
                conn.execute(
                    "INSERT INTO operator_audit (actor, action, target, org_id, "
                    "occurred_at, detail_json) VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        actor, "pull.register", cluster_id, org_id, created_at,
                        json.dumps({"endpoint_url": endpoint_url}),
                    ),
                )
                conn.commit()
            except Exception:
                conn.rollback()
                raise
        return self.get_pull_cluster(cluster_id)

    def get_pull_cluster(self, cluster_id: str) -> PullClusterRow | None:
        row = self._require().execute(
            f"SELECT {_PULL_CLUSTER_COLS} FROM pull_clusters WHERE cluster_id = ?",
            (cluster_id,),
        ).fetchone()
        return _pull_cluster_row(dict(row)) if row else None

    def list_pull_clusters(self) -> list[PullClusterRow]:
        rows = self._require().execute(
            f"SELECT {_PULL_CLUSTER_COLS} FROM pull_clusters ORDER BY created_at"
        ).fetchall()
        return [_pull_cluster_row(dict(r)) for r in rows]

    def set_pull_status(self, cluster_id: str, *, status: str, actor: str) -> bool:
        at = _utcnow()
        with self._lock:
            conn = self._require()
            conn.execute("BEGIN IMMEDIATE")
            try:
                cur = conn.execute(
                    "UPDATE pull_clusters SET status = ?, "
                    "last_error = CASE WHEN ? = 'active' THEN NULL ELSE last_error END "
                    "WHERE cluster_id = ?",
                    (status, status, cluster_id),
                )
                if cur.rowcount:
                    conn.execute(
                        "INSERT INTO operator_audit (actor, action, target, org_id, "
                        "occurred_at, detail_json) VALUES (?, ?, ?, ?, ?, ?)",
                        (
                            actor, f"pull.{status}", cluster_id, None, at,
                            "{}",
                        ),
                    )
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            return cur.rowcount > 0

    def report_pull(
        self, *, cluster_id: str, watermark: int | None, polled_at: str,
        last_error: str | None,
    ) -> None:
        with self._lock:
            conn = self._require()
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute(
                    "UPDATE pull_clusters SET "
                    "since_seq = CASE WHEN ? IS NOT NULL AND ? > since_seq "
                    "THEN ? ELSE since_seq END, "
                    "last_polled_at = ?, last_error = ? WHERE cluster_id = ?",
                    (watermark, watermark, watermark, polled_at, last_error,
                     cluster_id),
                )
                conn.commit()
            except Exception:
                conn.rollback()
                raise

    def delete_pull_cluster(self, cluster_id: str, *, actor: str) -> bool:
        at = _utcnow()
        with self._lock:
            conn = self._require()
            conn.execute("BEGIN IMMEDIATE")
            try:
                cur = conn.execute(
                    "DELETE FROM pull_clusters WHERE cluster_id = ?",
                    (cluster_id,),
                )
                if cur.rowcount:
                    conn.execute(
                        "INSERT INTO operator_audit (actor, action, target, org_id, "
                        "occurred_at, detail_json) VALUES (?, ?, ?, ?, ?, ?)",
                        (actor, "pull.deregister", cluster_id, None, at, "{}"),
                    )
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            return cur.rowcount > 0

    def put_actuate_grant(
        self, *, grant_id: str, cluster_id: str, org_id: str, cred_id: str,
        allowed_actions: list[str], actor: str,
    ) -> None:
        created_at = _utcnow()
        with self._lock:
            conn = self._require()
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute(
                    f"INSERT INTO actuate_grants ({_ACTUATE_GRANT_COLS}) "
                    "VALUES (?, ?, ?, ?, ?, 'active', ?, NULL, NULL)",
                    (
                        grant_id, cluster_id, org_id, cred_id,
                        json.dumps(sorted(allowed_actions)), created_at,
                    ),
                )
                conn.execute(
                    "INSERT INTO operator_audit (actor, action, target, org_id, "
                    "occurred_at, detail_json) VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        actor, "actuate.grant", cluster_id, org_id, created_at,
                        json.dumps({"grant_id": grant_id,
                                    "allowed_actions": sorted(allowed_actions)}),
                    ),
                )
                conn.commit()
            except Exception:
                conn.rollback()
                raise

    def get_actuate_grant(self, grant_id: str) -> ActuateGrantRow | None:
        row = self._require().execute(
            f"SELECT {_ACTUATE_GRANT_COLS} FROM actuate_grants "
            "WHERE grant_id = ? AND revoked_at IS NULL",
            (grant_id,),
        ).fetchone()
        return _actuate_grant_row(dict(row)) if row else None

    def list_actuate_grants(
        self, cluster_id: str, *, status: str | None = None
    ) -> list[ActuateGrantRow]:
        if status is None:
            rows = self._require().execute(
                f"SELECT {_ACTUATE_GRANT_COLS} FROM actuate_grants "
                "WHERE cluster_id = ? AND revoked_at IS NULL ORDER BY created_at",
                (cluster_id,),
            ).fetchall()
        else:
            rows = self._require().execute(
                f"SELECT {_ACTUATE_GRANT_COLS} FROM actuate_grants "
                "WHERE cluster_id = ? AND revoked_at IS NULL AND status = ? "
                "ORDER BY created_at",
                (cluster_id, status),
            ).fetchall()
        return [_actuate_grant_row(dict(r)) for r in rows]

    def set_actuate_status(self, grant_id: str, *, status: str, actor: str) -> bool:
        at = _utcnow()
        with self._lock:
            conn = self._require()
            conn.execute("BEGIN IMMEDIATE")
            try:
                if status == "revoked":
                    cur = conn.execute(
                        "UPDATE actuate_grants SET status = 'suspended', "
                        "revoked_at = ? WHERE grant_id = ? AND revoked_at IS NULL",
                        (at, grant_id),
                    )
                else:
                    cur = conn.execute(
                        "UPDATE actuate_grants SET status = ? "
                        "WHERE grant_id = ? AND revoked_at IS NULL",
                        (status, grant_id),
                    )
                if cur.rowcount:
                    conn.execute(
                        "INSERT INTO operator_audit (actor, action, target, org_id, "
                        "occurred_at, detail_json) VALUES (?, ?, ?, ?, ?, ?)",
                        (actor, f"actuate.{status}", grant_id, None, at, "{}"),
                    )
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            return cur.rowcount > 0

    def set_actuate_overlap(
        self, grant_id: str, *, overlap_until: str, actor: str
    ) -> bool:
        at = _utcnow()
        with self._lock:
            conn = self._require()
            conn.execute("BEGIN IMMEDIATE")
            try:
                cur = conn.execute(
                    "UPDATE actuate_grants SET overlap_until = ? "
                    "WHERE grant_id = ? AND revoked_at IS NULL",
                    (overlap_until, grant_id),
                )
                if cur.rowcount:
                    conn.execute(
                        "INSERT INTO operator_audit (actor, action, target, "
                        "org_id, occurred_at, detail_json) "
                        "VALUES (?, ?, ?, ?, ?, ?)",
                        (actor, "actuate.rotate", grant_id, None, at,
                         json.dumps({"overlap_until": overlap_until})),
                    )
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            return cur.rowcount > 0

    def audit_actuate(
        self, *, actor: str, action: str, cluster_id: str, org_id: str,
        detail: dict[str, Any],
    ) -> None:
        with self._lock:
            conn = self._require()
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute(
                    "INSERT INTO operator_audit (actor, action, target, org_id, "
                    "occurred_at, detail_json) VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        actor, action, cluster_id, org_id, _utcnow(),
                        json.dumps(detail, sort_keys=True),
                    ),
                )
                conn.commit()
            except Exception:
                conn.rollback()
                raise

    def create_destination(
        self, *, dest_id: str, url: str, actor: str,
    ) -> AlertDestinationRow:
        with self._lock:
            conn = self._require()
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute(
                    "INSERT INTO alert_destinations (dest_id, url, enabled, "
                    "created_by, created_at) VALUES (?, ?, 1, ?, ?)",
                    (dest_id, url, actor, _utcnow()),
                )
                conn.commit()
            except Exception:
                conn.rollback()
                raise
        return AlertDestinationRow(
            dest_id=dest_id, url=url, enabled=1,
            created_by=actor, created_at=_utcnow(),
        )

    def list_destinations(self) -> list[AlertDestinationRow]:
        rows = self._require().execute(
            f"SELECT {_DEST_COLS} FROM alert_destinations ORDER BY created_at"
        ).fetchall()
        return [_dest_row(dict(r)) for r in rows]

    def set_destination_enabled(
        self, dest_id: str, *, enabled: int, actor: str
    ) -> bool:
        with self._lock:
            conn = self._require()
            cur = conn.execute(
                "UPDATE alert_destinations SET enabled = ? WHERE dest_id = ?",
                (enabled, dest_id),
            )
            conn.commit()
        return cur.rowcount > 0

    def delete_destination(self, dest_id: str, *, actor: str) -> bool:
        with self._lock:
            conn = self._require()
            cur = conn.execute(
                "DELETE FROM alert_destinations WHERE dest_id = ?", (dest_id,)
            )
            conn.commit()
        return cur.rowcount > 0

    def upsert_alert(
        self, *, alert_id: str, condition: str, dedup_key: str,
        org_id: str | None, cluster_id: str | None, detail: str,
        deep_link: str, fired_at: str, now_ts: float,
    ) -> AlertRow | None:
        with self._lock:
            conn = self._require()
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute(
                    "SELECT alert_id, state, fired_at FROM alerts "
                    "WHERE dedup_key = ? ORDER BY fired_at DESC LIMIT 1",
                    (dedup_key,),
                ).fetchone()
                if row is not None:
                    if row["state"] == "open":
                        conn.rollback()
                        return None
                    try:
                        last = datetime.fromisoformat(
                            row["fired_at"].replace("Z", "+00:00")
                        ).timestamp()
                    except ValueError:
                        last = 0.0
                    if now_ts - last < 300:
                        conn.rollback()
                        return None
                conn.execute(
                    f"INSERT INTO alerts ({_ALERT_COLS}) VALUES "
                    "(?, ?, ?, ?, ?, ?, 'open', ?, ?, NULL, NULL, NULL)",
                    (alert_id, condition, dedup_key, org_id, cluster_id,
                     detail, deep_link, fired_at),
                )
                conn.commit()
            except Exception:
                conn.rollback()
                raise
        return AlertRow(
            alert_id=alert_id, condition=condition, dedup_key=dedup_key,
            org_id=org_id, cluster_id=cluster_id, detail=detail,
            state="open", deep_link=deep_link, fired_at=fired_at,
        )

    def list_alerts(
        self, *, state: str | None = None, limit: int = 100
    ) -> list[AlertRow]:
        if state is None:
            rows = self._require().execute(
                f"SELECT {_ALERT_COLS} FROM alerts "
                "ORDER BY fired_at DESC LIMIT ?", (limit,)
            ).fetchall()
        else:
            rows = self._require().execute(
                f"SELECT {_ALERT_COLS} FROM alerts WHERE state = ? "
                "ORDER BY fired_at DESC LIMIT ?", (state, limit)
            ).fetchall()
        return [_alert_row(dict(r)) for r in rows]

    def ack_alert(self, alert_id: str, *, actor: str) -> bool:
        with self._lock:
            conn = self._require()
            cur = conn.execute(
                "UPDATE alerts SET state = 'acked', acked_at = ?, "
                "acked_by = ? WHERE alert_id = ? AND state = 'open'",
                (_utcnow(), actor, alert_id),
            )
            conn.commit()
        return cur.rowcount > 0

    def mark_alert_delivered(self, alert_id: str) -> None:
        with self._lock:
            conn = self._require()
            conn.execute(
                "UPDATE alerts SET delivered_at = ? WHERE alert_id = ?",
                (_utcnow(), alert_id),
            )
            conn.commit()

    def delete_org_data(self, *, org_id: str, actor: str) -> dict[str, int]:
        counts: dict[str, int] = {}
        with self._lock:
            conn = self._require()
            conn.execute("BEGIN IMMEDIATE")
            try:
                cred_ids = [
                    r["cred_id"] for r in conn.execute(
                        "SELECT cred_id FROM pull_clusters WHERE org_id = ?",
                        (org_id,),
                    ).fetchall()
                ] + [
                    r["cred_id"] for r in conn.execute(
                        "SELECT cred_id FROM actuate_grants WHERE org_id = ?",
                        (org_id,),
                    ).fetchall()
                ]
                for cid in cred_ids:
                    cur = conn.execute(
                        "DELETE FROM pull_credentials WHERE cred_id = ?",
                        (cid,),
                    )
                    counts["pull_credentials"] = (
                        counts.get("pull_credentials", 0) + cur.rowcount
                    )
                # cluster-scoped alerts carry org_id NULL — collect the
                # org's cluster ids before ingest_events is erased
                cluster_ids = [
                    r["cluster_id"] for r in conn.execute(
                        "SELECT DISTINCT cluster_id FROM ingest_events "
                        "WHERE org_id = ?", (org_id,),
                    ).fetchall()
                ]
                for table in (
                    "ingest_events", "org_keys", "pull_clusters",
                    "actuate_grants",
                ):
                    cur = conn.execute(
                        f"DELETE FROM {table} WHERE org_id = ?", (org_id,)
                    )
                    counts[table] = cur.rowcount
                cur = conn.execute(
                    "DELETE FROM alerts WHERE org_id = ?", (org_id,)
                )
                counts["alerts"] = cur.rowcount
                for cid2 in cluster_ids:
                    cur = conn.execute(
                        "DELETE FROM alerts WHERE org_id IS NULL "
                        "AND cluster_id = ?", (cid2,),
                    )
                    counts["alerts"] += cur.rowcount
                conn.execute(
                    "INSERT INTO operator_audit (actor, action, target, org_id, "
                    "occurred_at, detail_json) VALUES (?, ?, ?, ?, ?, ?)",
                    (actor, "tenant.delete", org_id, org_id, _utcnow(),
                     json.dumps({"deleted": counts}, sort_keys=True)),
                )
                conn.commit()
            except Exception:
                conn.rollback()
                raise
        return counts

    def count_operators(self) -> int:
        row = self._require().execute(
            "SELECT COUNT(*) AS n FROM operators"
        ).fetchone()
        return int(row["n"])

    def bootstrap_owner(
        self, *, operator_id: str, email: str, secret_hash: str,
        salt: str, actor: str,
    ) -> OperatorRow | None:
        created_at = _utcnow()
        with self._lock:
            conn = self._require()
            conn.execute("BEGIN IMMEDIATE")
            try:
                if conn.execute(
                    "SELECT 1 FROM operators LIMIT 1"
                ).fetchone() is not None:
                    conn.rollback()
                    return None
                conn.execute(
                    "INSERT INTO operators (operator_id, email, role, "
                    "secret_hash, salt, created_at, must_rotate) "
                    "VALUES (?, ?, 'owner', ?, ?, ?, 1)",
                    (operator_id, email, secret_hash, salt, created_at),
                )
                conn.execute(
                    "INSERT INTO operator_audit (actor, action, target, org_id, "
                    "occurred_at, detail_json) VALUES (?, ?, ?, ?, ?, ?)",
                    (actor, "operator.bootstrap", operator_id, None, created_at,
                     json.dumps({"email": email})),
                )
                conn.commit()
            except Exception:
                conn.rollback()
                raise
        return OperatorRow(
            operator_id=operator_id, email=email, role="owner",
            secret_hash=secret_hash, salt=salt, created_at=created_at,
            must_rotate=1,
        )

    def create_operator(
        self, *, operator_id: str, email: str, role: str, secret_hash: str,
        salt: str, actor: str, must_rotate: int = 0,
    ) -> OperatorRow:
        created_at = _utcnow()
        with self._lock:
            conn = self._require()
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute(
                    "INSERT INTO operators (operator_id, email, role, "
                    "secret_hash, salt, created_at, must_rotate) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (operator_id, email, role, secret_hash, salt, created_at,
                     must_rotate),
                )
                conn.execute(
                    "INSERT INTO operator_audit (actor, action, target, org_id, "
                    "occurred_at, detail_json) VALUES (?, ?, ?, ?, ?, ?)",
                    (actor, "operator.create", operator_id, None, created_at,
                     json.dumps({"email": email, "role": role})),
                )
                conn.commit()
            except Exception:
                conn.rollback()
                raise
        return OperatorRow(
            operator_id=operator_id, email=email, role=role,
            secret_hash=secret_hash, salt=salt, created_at=created_at,
            must_rotate=must_rotate,
        )

    def get_operator(self, operator_id: str) -> OperatorRow | None:
        row = self._require().execute(
            "SELECT * FROM operators WHERE operator_id = ?", (operator_id,)
        ).fetchone()
        return _operator_row(dict(row)) if row else None

    def get_operator_by_email(self, email: str) -> OperatorRow | None:
        row = self._require().execute(
            "SELECT * FROM operators WHERE email = ?", (email,)
        ).fetchone()
        return _operator_row(dict(row)) if row else None

    def list_operators(self) -> list[OperatorRow]:
        rows = self._require().execute(
            "SELECT * FROM operators ORDER BY created_at, operator_id"
        ).fetchall()
        return [_operator_row(dict(r)) for r in rows]

    def set_operator_disabled(
        self, operator_id: str, *, disabled_at: str | None, actor: str
    ) -> bool:
        with self._lock:
            conn = self._require()
            conn.execute("BEGIN IMMEDIATE")
            try:
                cur = conn.execute(
                    "UPDATE operators SET disabled_at = ? WHERE operator_id = ?",
                    (disabled_at, operator_id),
                )
                if cur.rowcount:
                    conn.execute(
                        "INSERT INTO operator_audit (actor, action, target, "
                        "org_id, occurred_at, detail_json) "
                        "VALUES (?, ?, ?, ?, ?, ?)",
                        (
                            actor,
                            "operator.disable" if disabled_at else "operator.enable",
                            operator_id, None, _utcnow(), "{}",
                        ),
                    )
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            return cur.rowcount > 0

    def record_login_result(
        self, operator_id: str, *, at: str, ok: bool, failed_attempts: int,
        locked_until: str | None,
    ) -> None:
        with self._lock:
            conn = self._require()
            conn.execute(
                "UPDATE operators SET failed_attempts = ?, locked_until = ?, "
                "last_login_at = CASE WHEN ? THEN ? ELSE last_login_at END "
                "WHERE operator_id = ?",
                (failed_attempts, locked_until, ok, at, operator_id),
            )
            conn.commit()

    def create_session(
        self, *, session_id: str, prefix: str, operator_id: str,
        token_hash: str, salt: str, expires_at: str,
    ) -> SessionRow:
        created_at = _utcnow()
        with self._lock:
            conn = self._require()
            conn.execute(
                "INSERT INTO sessions (session_id, prefix, operator_id, "
                "token_hash, salt, created_at, last_active_at, expires_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (session_id, prefix, operator_id, token_hash, salt,
                 created_at, created_at, expires_at),
            )
            conn.commit()
        return SessionRow(
            session_id=session_id, prefix=prefix, operator_id=operator_id,
            token_hash=token_hash, salt=salt, created_at=created_at,
            last_active_at=created_at, expires_at=expires_at,
        )

    def find_session_by_prefix(self, prefix: str) -> SessionRow | None:
        row = self._require().execute(
            "SELECT * FROM sessions WHERE prefix = ?", (prefix,)
        ).fetchone()
        return _session_row(dict(row)) if row else None

    def touch_session(self, session_id: str, *, last_active_at: str) -> None:
        with self._lock:
            self._require().execute(
                "UPDATE sessions SET last_active_at = ? WHERE session_id = ?",
                (last_active_at, session_id),
            )
            self._require().commit()

    def revoke_session(
        self, session_id: str, *, revoked_at: str, actor: str
    ) -> bool:
        with self._lock:
            conn = self._require()
            conn.execute("BEGIN IMMEDIATE")
            try:
                cur = conn.execute(
                    "UPDATE sessions SET revoked_at = ? WHERE session_id = ? "
                    "AND revoked_at IS NULL",
                    (revoked_at, session_id),
                )
                if cur.rowcount:
                    conn.execute(
                        "INSERT INTO operator_audit (actor, action, target, "
                        "org_id, occurred_at, detail_json) "
                        "VALUES (?, ?, ?, ?, ?, ?)",
                        (actor, "session.revoke", session_id, None, revoked_at, "{}"),
                    )
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            return cur.rowcount > 0

    def revoke_sessions_for_operator(
        self, operator_id: str, *, revoked_at: str, actor: str,
        except_session_id: str | None = None,
    ) -> int:
        with self._lock:
            conn = self._require()
            conn.execute("BEGIN IMMEDIATE")
            try:
                if except_session_id is None:
                    cur = conn.execute(
                        "UPDATE sessions SET revoked_at = ? WHERE operator_id = ? "
                        "AND revoked_at IS NULL",
                        (revoked_at, operator_id),
                    )
                else:
                    cur = conn.execute(
                        "UPDATE sessions SET revoked_at = ? WHERE operator_id = ? "
                        "AND revoked_at IS NULL AND session_id != ?",
                        (revoked_at, operator_id, except_session_id),
                    )
                if cur.rowcount:
                    conn.execute(
                        "INSERT INTO operator_audit (actor, action, target, "
                        "org_id, occurred_at, detail_json) "
                        "VALUES (?, ?, ?, ?, ?, ?)",
                        (actor, "session.revoke_all", operator_id, None,
                         revoked_at,
                         json.dumps({"revoked": cur.rowcount})),
                    )
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            return cur.rowcount

    def prune_sessions(self, *, before: str) -> int:
        with self._lock:
            conn = self._require()
            cur = conn.execute(
                "DELETE FROM sessions WHERE expires_at < ? OR "
                "(revoked_at IS NOT NULL AND revoked_at < ?)",
                (before, before),
            )
            conn.commit()
            return cur.rowcount

    def prune_events(self, *, before: str) -> int:
        with self._lock:
            conn = self._require()
            cur = conn.execute(
                "DELETE FROM ingest_events WHERE occurred_at < ?", (before,)
            )
            conn.commit()
            return cur.rowcount

    def prune_operator_audit(self, *, before: str) -> int:
        with self._lock:
            conn = self._require()
            cur = conn.execute(
                "DELETE FROM operator_audit WHERE occurred_at < ?", (before,)
            )
            conn.commit()
            return cur.rowcount

    def set_operator_role(
        self, operator_id: str, *, role: str, actor: str
    ) -> bool:
        with self._lock:
            conn = self._require()
            conn.execute("BEGIN IMMEDIATE")
            try:
                cur = conn.execute(
                    "UPDATE operators SET role = ? WHERE operator_id = ?",
                    (role, operator_id),
                )
                if cur.rowcount:
                    conn.execute(
                        "INSERT INTO operator_audit (actor, action, target, "
                        "org_id, occurred_at, detail_json) "
                        "VALUES (?, ?, ?, ?, ?, ?)",
                        (actor, "operator.role", operator_id, None, _utcnow(),
                         json.dumps({"role": role})),
                    )
                    conn.execute(
                        "UPDATE sessions SET revoked_at = ? WHERE operator_id = ? "
                        "AND revoked_at IS NULL",
                        (_utcnow(), operator_id),
                    )
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            return cur.rowcount > 0

    def set_operator_secret(
        self, operator_id: str, *, secret_hash: str, salt: str,
        must_rotate: int, actor: str,
    ) -> bool:
        with self._lock:
            conn = self._require()
            conn.execute("BEGIN IMMEDIATE")
            try:
                cur = conn.execute(
                    "UPDATE operators SET secret_hash = ?, salt = ?, "
                    "must_rotate = ? WHERE operator_id = ?",
                    (secret_hash, salt, must_rotate, operator_id),
                )
                if cur.rowcount:
                    conn.execute(
                        "INSERT INTO operator_audit (actor, action, target, "
                        "org_id, occurred_at, detail_json) "
                        "VALUES (?, ?, ?, ?, ?, ?)",
                        (actor, "operator.rotate_secret", operator_id, None,
                         _utcnow(), "{}"),
                    )
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            return cur.rowcount > 0


    def install_license(
        self, *, license_id: str, org_scope: str, seats: int, clusters: int,
        expires_at: str, payload_json: str, signature: str, actor: str,
    ) -> LicenseRow | None:
        at = _utcnow()
        with self._lock:
            conn = self._require()
            conn.execute("BEGIN IMMEDIATE")
            try:
                dup = conn.execute(
                    "SELECT 1 FROM licenses WHERE license_id = ?", (license_id,)
                ).fetchone()
                if dup is not None:
                    conn.rollback()
                    return None
                conn.execute(
                    f"INSERT INTO licenses ({_LICENSE_COLS}) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)",
                    (
                        license_id, org_scope, seats, clusters, expires_at,
                        payload_json, signature, at, actor,
                    ),
                )
                conn.execute(
                    "INSERT INTO operator_audit (actor, action, target, org_id, "
                    "occurred_at, detail_json) VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        actor, "license.install", license_id, None, at,
                        json.dumps({"expires_at": expires_at, "org_scope": org_scope}),
                    ),
                )
                conn.commit()
            except Exception:
                conn.rollback()
                raise
        return self.get_license()

    def get_license(self) -> LicenseRow | None:
        row = self._require().execute(
            f"SELECT {_LICENSE_COLS} FROM licenses WHERE revoked_at IS NULL "
            "ORDER BY installed_at DESC LIMIT 1"
        ).fetchone()
        return _license_row(dict(row)) if row else None

    def revoke_license(self, license_id: str, *, actor: str) -> bool:
        at = _utcnow()
        with self._lock:
            conn = self._require()
            conn.execute("BEGIN IMMEDIATE")
            try:
                cur = conn.execute(
                    "UPDATE licenses SET revoked_at = ? "
                    "WHERE license_id = ? AND revoked_at IS NULL",
                    (at, license_id),
                )
                if cur.rowcount:
                    conn.execute(
                        "INSERT INTO operator_audit (actor, action, target, org_id, "
                        "occurred_at, detail_json) VALUES (?, ?, ?, ?, ?, ?)",
                        (actor, "license.revoke", license_id, None, at, "{}"),
                    )
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            return cur.rowcount > 0

    def put_billing_event(
        self, *, event_id: str, provider: str, event_type: str,
        livemode: int, payload_json: str,
    ) -> bool:
        cur = self._require().execute(
            f"INSERT OR IGNORE INTO billing_events ({_BILLING_EVENT_COLS}) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (event_id, provider, event_type, livemode, payload_json, _utcnow()),
        )
        return cur.rowcount > 0

    def list_billing_events(
        self, *, provider: str | None = None, limit: int = 100
    ) -> list[BillingEventRow]:
        if provider is None:
            rows = self._require().execute(
                f"SELECT {_BILLING_EVENT_COLS} FROM billing_events "
                "ORDER BY received_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        else:
            rows = self._require().execute(
                f"SELECT {_BILLING_EVENT_COLS} FROM billing_events "
                "WHERE provider = ? ORDER BY received_at DESC LIMIT ?",
                (provider, limit),
            ).fetchall()
        return [_billing_event_row(dict(r)) for r in rows]

    def billing_usage(self, *, start: str, end: str) -> list[UsageRow]:
        rows = self._require().execute(
            "SELECT org_id, COUNT(*) AS events_total, "
            "SUM(CASE WHEN state = ? THEN 1 ELSE 0 END) AS committed "
            "FROM ingest_events WHERE ingested_at >= ? AND ingested_at < ? "
            "GROUP BY org_id ORDER BY org_id",
            (STATE_COMMIT_CONFIRMED, start, end),
        ).fetchall()
        return [
            UsageRow(
                org_id=r["org_id"],
                events_total=r["events_total"],
                committed_records=r["committed"],
            )
            for r in rows
        ]

    def billing_reconciliation(
        self, *, start: str, end: str, quarantine_before: str
    ) -> list[ReconRow]:
        rows = self._require().execute(
            "SELECT org_id, COUNT(*) AS events_total, "
            "SUM(CASE WHEN kind = 'record.committed' "
            "AND state = ? THEN 1 ELSE 0 END) AS committed, "
            "SUM(CASE WHEN kind = 'gap.marker' THEN 1 ELSE 0 END) AS gaps, "
            "SUM(CASE WHEN state = 'PENDING' AND occurred_at < ? "
            "THEN 1 ELSE 0 END) AS pending "
            "FROM ingest_events WHERE ingested_at >= ? AND ingested_at < ? "
            "GROUP BY org_id ORDER BY org_id",
            (STATE_COMMIT_CONFIRMED, quarantine_before, start, end),
        ).fetchall()
        return [
            ReconRow(
                org_id=r["org_id"],
                events_total=r["events_total"],
                committed_records=r["committed"],
                gap_markers=r["gaps"],
                pending_quarantined=r["pending"],
            )
            for r in rows
        ]

    def list_approvals(
        self, *, org_id: str | None = None, now: float
    ) -> list[ApprovalRow]:
        org_sql = "AND org_id = ?" if org_id is not None else ""
        org_params: tuple[Any, ...] = (org_id,) if org_id is not None else ()
        rows = self._require().execute(
            "SELECT org_id, cluster_id, cluster_instance_id, occurred_at, "
            "payload_json FROM ingest_events WHERE kind = 'approval.granted' "
            + org_sql + " ORDER BY occurred_at",
            org_params,
        ).fetchall()
        grants = [
            (r["org_id"], r["cluster_id"], r["cluster_instance_id"],
             r["occurred_at"], json.loads(r["payload_json"]))
            for r in rows
        ]
        consumed_rows = self._require().execute(
            "SELECT org_id, "
            "json_extract(payload_json, '$.request_fingerprint') AS fp, "
            "MIN(occurred_at) AS consumed_at FROM ingest_events "
            "WHERE kind = 'record.committed' AND state = ? "
            "AND json_extract(payload_json, '$.request_fingerprint') "
            "IS NOT NULL " + org_sql + " GROUP BY org_id, fp",
            (STATE_COMMIT_CONFIRMED,) + org_params,
        ).fetchall()
        consumed = {
            (r["org_id"], r["fp"]): r["consumed_at"] for r in consumed_rows
        }
        return _derive_approvals(grants, consumed, now)


def _derive_approvals(
    grants: list[tuple[str, str, str, str, dict[str, Any]]],
    consumed: dict[tuple[str, str], str],
    now: float,
) -> list[ApprovalRow]:
    """Fold ``approval.granted`` event rows + the consumed-fingerprint map
    into expiry-ordered ApprovalRows — latest grant per (org, fingerprint)
    wins; identical across backends so the SQL only differs in JSON syntax."""
    latest: dict[tuple[str, str], ApprovalRow] = {}
    for org_id, cluster_id, inst_id, occurred_at, payload in grants:
        fp = payload.get("request_fingerprint")
        exp = payload.get("expires_at")
        if not isinstance(fp, str) or not isinstance(exp, (int, float)):
            continue
        key = (org_id, fp)
        consumed_at = consumed.get(key)
        exp_f = float(exp)
        state = "consumed" if consumed_at else (
            "expired" if exp_f <= now else "pending"
        )
        latest[key] = ApprovalRow(
            request_fingerprint=fp,
            org_id=org_id,
            cluster_id=cluster_id,
            cluster_instance_id=inst_id,
            action_name=str(payload.get("action_name") or ""),
            method=str(payload.get("method") or ""),
            path=str(payload.get("path") or ""),
            actor_sub=payload.get("actor_sub"),
            expires_at=exp_f,
            granted_at=occurred_at,
            consumed_at=consumed_at,
            state=state,
        )
    return sorted(latest.values(), key=lambda r: r.expires_at)


class PostgresPlaneStore:
    """Postgres plane store — production lane (``[pg]`` extra).

    Ingest uses a single conditional upsert per event (ADR-008 lesson):
    the ``ON CONFLICT ... WHERE`` clause makes dedupe + the forward-only
    transition one atomic statement; ``xmax = 0`` distinguishes insert
    from transition without a second round trip.
    """

    def __init__(self, dsn: str) -> None:
        self._dsn = dsn
        self._pool: list[Any] = []
        self._lock = threading.Lock()

    def open(self) -> None:
        psycopg = _psycopg()
        with self._lock:
            if not self._pool:
                self._pool = [psycopg.connect(self._dsn, autocommit=True)]
                with self._pool[0].cursor() as cur:
                    cur.execute(_PG_SCHEMA)

    def close(self) -> None:
        with self._lock:
            for c in self._pool:
                c.close()
            self._pool = []

    def _conn(self) -> Any:
        with self._lock:
            if not self._pool:
                raise RuntimeError("PostgresPlaneStore not open")
            return self._pool[0]

    def insert_event_batch(
        self, *, batch_id: str, cluster_instance_id: str, events: list[IngestEvent]
    ) -> EventStats:
        stats = EventStats()
        ingested_at = _utcnow()
        conn = self._conn()
        with conn.cursor() as cur, conn.transaction():
            for e in events:
                cur.execute(
                    f"""
                    INSERT INTO ingest_events ({_EVENT_COLS})
                    VALUES ({', '.join(['%s'] * 13)})
                    ON CONFLICT (event_uuid) DO UPDATE SET
                        state = EXCLUDED.state,
                        record_seq = COALESCE(EXCLUDED.record_seq, ingest_events.record_seq),
                        payload_json = EXCLUDED.payload_json,
                        ingested_at = EXCLUDED.ingested_at
                    WHERE ingest_events.state = 'PENDING'
                        AND EXCLUDED.state != 'PENDING'
                    RETURNING (xmax = 0) AS was_insert
                    """,
                    _event_params(e, batch_id, cluster_instance_id, ingested_at),
                )
                wrote = cur.fetchone()
                if wrote is not None:
                    if wrote[0]:
                        stats.inserted += 1
                    else:
                        stats.transitioned += 1
                    continue
                cur.execute(
                    "SELECT state FROM ingest_events WHERE event_uuid = %s",
                    (e.event_uuid,),
                )
                existing = cur.fetchone()
                if existing and existing[0] == e.state:
                    stats.deduped += 1
                else:
                    stats.rejected += 1
        return stats

    def mint_key(
        self,
        *,
        key_id: str,
        prefix: str,
        org_id: str,
        scopes: list[str],
        key_hash: str,
        salt: str,
        actor: str,
    ) -> OrgKeyRow:
        created_at = _utcnow()
        conn = self._conn()
        with conn.cursor() as cur, conn.transaction():
            cur.execute(
                "INSERT INTO org_keys (key_id, prefix, org_id, scopes_json, "
                "key_hash, salt, created_at) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                (key_id, prefix, org_id, json.dumps(scopes), key_hash, salt, created_at),
            )
            cur.execute(
                "INSERT INTO operator_audit (actor, action, target, org_id, "
                "occurred_at, detail_json) VALUES (%s, %s, %s, %s, %s, %s)",
                (actor, "key.mint", key_id, org_id, created_at, json.dumps({"scopes": scopes})),
            )
        return OrgKeyRow(
            key_id=key_id, prefix=prefix, org_id=org_id, scopes=list(scopes),
            key_hash=key_hash, salt=salt, created_at=created_at,
        )

    def find_key_by_prefix(self, prefix: str) -> OrgKeyRow | None:
        with self._conn().cursor() as cur:
            cur.execute(
                "SELECT key_id, prefix, org_id, scopes_json, key_hash, salt, "
                "created_at, last_used_at, revoked_at FROM org_keys WHERE prefix = %s",
                (prefix,),
            )
            row = cur.fetchone()
        return _key_row(row) if row else None

    def touch_key(self, key_id: str, used_at: str) -> None:
        with self._conn().cursor() as cur, self._conn().transaction():
            cur.execute(
                "UPDATE org_keys SET last_used_at = %s WHERE key_id = %s",
                (used_at, key_id),
            )

    def revoke_key(self, key_id: str, *, actor: str) -> bool:
        revoked_at = _utcnow()
        conn = self._conn()
        with conn.cursor() as cur, conn.transaction():
            cur.execute(
                "UPDATE org_keys SET revoked_at = %s "
                "WHERE key_id = %s AND revoked_at IS NULL",
                (revoked_at, key_id),
            )
            ok = bool(cur.rowcount > 0)
            if ok:
                cur.execute(
                    "INSERT INTO operator_audit (actor, action, target, org_id, "
                    "occurred_at, detail_json) VALUES (%s, %s, %s, %s, %s, %s)",
                    (actor, "key.revoke", key_id, None, revoked_at, "{}"),
                )
        return ok

    def list_keys(self, org_id: str | None = None) -> list[OrgKeyRow]:
        sql = (
            "SELECT key_id, prefix, org_id, scopes_json, key_hash, salt, "
            "created_at, last_used_at, revoked_at FROM org_keys "
        )
        with self._conn().cursor() as cur:
            if org_id is None:
                cur.execute(sql + "ORDER BY created_at")
            else:
                cur.execute(sql + "WHERE org_id = %s ORDER BY created_at", (org_id,))
            rows = cur.fetchall()
        return [_key_row(r) for r in rows]

    def list_clusters(
        self, *, org_id: str | None, quarantine_before: str
    ) -> list[ClusterRow]:
        where = "WHERE org_id = %s" if org_id is not None else ""
        with self._conn().cursor() as cur:
            cur.execute(
                f"""
                SELECT cluster_id, cluster_instance_id, COUNT(*) AS events_total,
                    COUNT(*) FILTER (WHERE kind = 'record.committed'
                        AND state = 'COMMIT_CONFIRMED') AS committed_records,
                    COUNT(*) FILTER (WHERE state = 'PENDING'
                        AND occurred_at < %s) AS pending_quarantined,
                    COUNT(*) FILTER (WHERE kind = 'gap.marker') AS gap_markers,
                    MAX(occurred_at) AS last_event_at,
                    COUNT(*) FILTER (WHERE kind = 'record.committed'
                        AND state = 'COMMIT_CONFIRMED'
                        AND payload_json::jsonb->>'reversibility' = 'reversible')
                        AS cov_reversible,
                    COUNT(*) FILTER (WHERE kind = 'record.committed'
                        AND state = 'COMMIT_CONFIRMED'
                        AND payload_json::jsonb->>'reversibility' = 'compensatable')
                        AS cov_compensatable,
                    COUNT(*) FILTER (WHERE kind = 'record.committed'
                        AND state = 'COMMIT_CONFIRMED'
                        AND payload_json::jsonb->>'reversibility' = 'irreversible')
                        AS cov_irreversible
                FROM ingest_events {where}
                GROUP BY cluster_id, cluster_instance_id
                ORDER BY last_event_at DESC
                """,
                (quarantine_before, org_id) if org_id is not None else (quarantine_before,),
            )
            rows = cur.fetchall()
        return [
            ClusterRow(
                cluster_id=r[0], cluster_instance_id=r[1], events_total=r[2],
                committed_records=r[3], pending_quarantined=r[4],
                gap_markers=r[5], last_event_at=r[6],
                reversibility_coverage=_coverage(r),
            )
            for r in rows
        ]

    def list_orgs(self, *, org_id: str | None = None) -> list[OrgRow]:
        where = "WHERE org_id = %s" if org_id is not None else ""
        params = (org_id,) if org_id is not None else ()
        with self._conn().cursor() as cur:
            cur.execute(
                f"""
                SELECT org_id, COUNT(*) AS events_total,
                    COUNT(*) FILTER (WHERE kind = 'record.committed'
                        AND state = 'COMMIT_CONFIRMED') AS committed_records
                FROM ingest_events {where}
                GROUP BY org_id ORDER BY org_id
                """,
                params,
            )
            rows = cur.fetchall()
            cur.execute("SELECT org_id, contact_email FROM org_contacts")
            contacts = {c[0]: c[1] for c in cur.fetchall()}
            result = []
            for r in rows:
                cur.execute(
                    "SELECT DISTINCT cluster_id FROM ingest_events "
                    "WHERE org_id = %s ORDER BY cluster_id",
                    (r[0],),
                )
                result.append(
                    OrgRow(
                        org_id=r[0], events_total=r[1], committed_records=r[2],
                        clusters=[c[0] for c in cur.fetchall()],
                        contact_email=contacts.get(r[0]),
                    )
                )
        return result

    def set_org_contact(self, *, org_id: str, contact_email: str | None, actor: str) -> None:
        now = _utcnow()
        with self._conn().cursor() as cur, self._conn().transaction():
            if contact_email is None:
                cur.execute("DELETE FROM org_contacts WHERE org_id = %s", (org_id,))
            else:
                cur.execute(
                    "INSERT INTO org_contacts (org_id, contact_email, updated_at) "
                    "VALUES (%s,%s,%s) ON CONFLICT (org_id) DO UPDATE SET "
                    "contact_email=EXCLUDED.contact_email, updated_at=EXCLUDED.updated_at",
                    (org_id, contact_email, now),
                )
            cur.execute(
                "INSERT INTO operator_audit (actor, action, target, org_id, "
                "occurred_at, detail_json) VALUES (%s, %s, %s, %s, %s, %s)",
                (
                    actor,
                    "org.contact_set" if contact_email is not None else "org.contact_cleared",
                    org_id,
                    org_id,
                    now,
                    json.dumps({"contact_email": contact_email}),
                ),
            )

    def create_pilot_request(
        self, *, request_id: str, name: str, email: str,
        company: str | None, use_case: str | None, source: str | None,
        created_at: str,
    ) -> PilotRequestRow:
        with self._conn().cursor() as cur, self._conn().transaction():
            cur.execute(
                "INSERT INTO pilot_requests (request_id, name, email, company, "
                "use_case, source, created_at) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                (request_id, name, email, company, use_case, source, created_at),
            )
        return PilotRequestRow(
            request_id=request_id, name=name, email=email, company=company,
            use_case=use_case, source=source, status="new", created_at=created_at,
        )

    def list_pilot_requests(self, *, limit: int) -> list[PilotRequestRow]:
        with self._conn().cursor() as cur:
            cur.execute(
                "SELECT request_id, name, email, company, use_case, source, "
                "status, created_at FROM pilot_requests "
                "ORDER BY created_at DESC LIMIT %s",
                (max(1, min(limit, 500)),),
            )
            return [
                PilotRequestRow(
                    request_id=r[0], name=r[1], email=r[2], company=r[3],
                    use_case=r[4], source=r[5], status=r[6], created_at=r[7],
                )
                for r in cur.fetchall()
            ]

    def iter_records(
        self, *, org_id: str, since_seq: int, limit: int,
        cluster_id: str | None = None,
    ) -> list[EventRow]:
        sql = """
                SELECT event_uuid, kind, state, org_id, cluster_id,
                    cluster_instance_id, idempotency_key, record_seq,
                    occurred_at, payload_json
                FROM ingest_events
                WHERE org_id = %s AND state = 'COMMIT_CONFIRMED'
                    AND record_seq IS NOT NULL AND record_seq > %s
                """
        params: list[object] = [org_id, since_seq]
        if cluster_id is not None:
            sql += " AND cluster_id = %s"
            params.append(cluster_id)
        sql += " ORDER BY record_seq LIMIT %s"
        params.append(limit)
        with self._conn().cursor() as cur:
            cur.execute(sql, params)
            rows = cur.fetchall()
        return [_event_row(r) for r in rows]

    def iter_events(
        self, *, org_id: str, limit: int,
        cluster_id: str | None = None, kind: str | None = None,
    ) -> list[EventRow]:
        sql = """
                SELECT event_uuid, kind, state, org_id, cluster_id,
                    cluster_instance_id, idempotency_key, record_seq,
                    occurred_at, payload_json
                FROM ingest_events WHERE org_id = %s
                """
        params: list[object] = [org_id]
        if cluster_id is not None:
            sql += " AND cluster_id = %s"
            params.append(cluster_id)
        if kind is not None:
            sql += " AND kind = %s"
            params.append(kind)
        sql += " ORDER BY occurred_at DESC, seq DESC LIMIT %s"
        params.append(limit)
        with self._conn().cursor() as cur:
            cur.execute(sql, params)
            return [_event_row(r) for r in cur.fetchall()]

    def iter_export_events(
        self, *, org_id: str, cluster_id: str | None,
        seq_lo: int, seq_hi: int, limit: int,
    ) -> list[EventRow]:
        sql = """
            SELECT event_uuid, kind, state, org_id, cluster_id,
                cluster_instance_id, idempotency_key, record_seq,
                occurred_at, payload_json
            FROM ingest_events
            WHERE org_id = %s AND kind = 'record.committed'
                AND state = 'COMMIT_CONFIRMED'
                AND record_seq >= %s AND record_seq <= %s
            """
        params: list[object] = [org_id, seq_lo, seq_hi]
        if cluster_id is not None:
            sql += " AND cluster_id = %s"
            params.append(cluster_id)
        sql += " ORDER BY record_seq ASC LIMIT %s"
        params.append(limit)
        with self._conn().cursor() as cur:
            cur.execute(sql, params)
            return [_event_row(r) for r in cur.fetchall()]

    def count_quarantined(self, *, org_id: str, quarantine_before: str) -> int:
        with self._conn().cursor() as cur:
            cur.execute(
                "SELECT COUNT(*) FROM ingest_events "
                "WHERE org_id = %s AND state = 'PENDING' AND occurred_at < %s",
                (org_id, quarantine_before),
            )
            return int(cur.fetchone()[0])

    def list_quarantined(
        self, *, org_id: str, quarantine_before: str, limit: int
    ) -> list[EventRow]:
        with self._conn().cursor() as cur:
            cur.execute(
                "SELECT event_uuid, kind, state, org_id, cluster_id, "
                "cluster_instance_id, idempotency_key, record_seq, "
                "occurred_at, payload_json FROM ingest_events "
                "WHERE org_id = %s AND state = 'PENDING' AND occurred_at < %s "
                "ORDER BY occurred_at LIMIT %s",
                (org_id, quarantine_before, limit),
            )
            return [_event_row(r) for r in cur.fetchall()]

    def count_gap_markers(self, *, org_id: str) -> int:
        with self._conn().cursor() as cur:
            cur.execute(
                "SELECT COUNT(*) FROM ingest_events "
                "WHERE org_id = %s AND kind = 'gap.marker'",
                (org_id,),
            )
            return int(cur.fetchone()[0])

    def audit_log(self, *, org_id: str | None, limit: int) -> list[dict[str, Any]]:
        cols = "seq, actor, action, target, org_id, occurred_at, detail_json"
        with self._conn().cursor() as cur:
            if org_id is None:
                cur.execute(
                    f"SELECT {cols} FROM operator_audit ORDER BY seq DESC LIMIT %s",
                    (limit,),
                )
            else:
                cur.execute(
                    f"SELECT {cols} FROM operator_audit "
                    "WHERE org_id = %s OR org_id IS NULL ORDER BY seq DESC LIMIT %s",
                    (org_id, limit),
                )
            rows = cur.fetchall()
        keys = cols.split(", ")
        return [dict(zip(keys, r, strict=True)) for r in rows]

    def put_pull_credential(
        self, *, cred_id: str, org_id: str, secret_enc: str, nonce: str, actor: str
    ) -> None:
        created_at = _utcnow()
        conn = self._conn()
        with conn.cursor() as cur, conn.transaction():
            cur.execute(
                f"INSERT INTO pull_credentials ({_PULL_CRED_COLS}) "
                "VALUES (%s, %s, %s, %s, %s, NULL)",
                (cred_id, org_id, secret_enc, nonce, created_at),
            )
            cur.execute(
                "INSERT INTO operator_audit (actor, action, target, org_id, "
                "occurred_at, detail_json) VALUES (%s, %s, %s, %s, %s, %s)",
                (actor, "pull.credential.grant", cred_id, org_id, created_at, "{}"),
            )

    def get_pull_credential(self, cred_id: str) -> PullCredentialRow | None:
        with self._conn().cursor() as cur:
            cur.execute(
                f"SELECT {_PULL_CRED_COLS} FROM pull_credentials "
                "WHERE cred_id = %s AND revoked_at IS NULL",
                (cred_id,),
            )
            row = cur.fetchone()
        return _pull_cred_row(row) if row else None

    def revoke_pull_credential(self, cred_id: str, *, actor: str) -> bool:
        revoked_at = _utcnow()
        conn = self._conn()
        with conn.cursor() as cur, conn.transaction():
            cur.execute(
                "UPDATE pull_credentials SET revoked_at = %s "
                "WHERE cred_id = %s AND revoked_at IS NULL",
                (revoked_at, cred_id),
            )
            ok = bool(cur.rowcount > 0)
            if ok:
                cur.execute(
                    "INSERT INTO operator_audit (actor, action, target, org_id, "
                    "occurred_at, detail_json) VALUES (%s, %s, %s, %s, %s, %s)",
                    (actor, "pull.credential.revoke", cred_id, None, revoked_at, "{}"),
                )
        return ok

    def register_pull_cluster(
        self, *, cluster_id: str, org_id: str, endpoint_url: str,
        cred_id: str, actor: str,
    ) -> PullClusterRow | None:
        created_at = _utcnow()
        conn = self._conn()
        with conn.cursor() as cur, conn.transaction():
            cur.execute(
                f"INSERT INTO pull_clusters ({_PULL_CLUSTER_COLS}) "
                "VALUES (%s, %s, %s, %s, 0, 'active', NULL, NULL, %s) "
                "ON CONFLICT (cluster_id) DO NOTHING",
                (cluster_id, org_id, endpoint_url, cred_id, created_at),
            )
            if cur.rowcount == 0:
                return None
            cur.execute(
                "INSERT INTO operator_audit (actor, action, target, org_id, "
                "occurred_at, detail_json) VALUES (%s, %s, %s, %s, %s, %s)",
                (
                    actor, "pull.register", cluster_id, org_id, created_at,
                    json.dumps({"endpoint_url": endpoint_url}),
                ),
            )
        return self.get_pull_cluster(cluster_id)

    def get_pull_cluster(self, cluster_id: str) -> PullClusterRow | None:
        with self._conn().cursor() as cur:
            cur.execute(
                f"SELECT {_PULL_CLUSTER_COLS} FROM pull_clusters "
                "WHERE cluster_id = %s",
                (cluster_id,),
            )
            row = cur.fetchone()
        return _pull_cluster_row(row) if row else None

    def list_pull_clusters(self) -> list[PullClusterRow]:
        with self._conn().cursor() as cur:
            cur.execute(
                f"SELECT {_PULL_CLUSTER_COLS} FROM pull_clusters "
                "ORDER BY created_at"
            )
            rows = cur.fetchall()
        return [_pull_cluster_row(r) for r in rows]

    def set_pull_status(self, cluster_id: str, *, status: str, actor: str) -> bool:
        at = _utcnow()
        conn = self._conn()
        with conn.cursor() as cur, conn.transaction():
            cur.execute(
                "UPDATE pull_clusters SET status = %s, "
                "last_error = CASE WHEN %s = 'active' THEN NULL ELSE last_error END "
                "WHERE cluster_id = %s",
                (status, status, cluster_id),
            )
            ok = bool(cur.rowcount > 0)
            if ok:
                cur.execute(
                    "INSERT INTO operator_audit (actor, action, target, org_id, "
                    "occurred_at, detail_json) VALUES (%s, %s, %s, %s, %s, %s)",
                    (actor, f"pull.{status}", cluster_id, None, at, "{}"),
                )
        return ok

    def report_pull(
        self, *, cluster_id: str, watermark: int | None, polled_at: str,
        last_error: str | None,
    ) -> None:
        conn = self._conn()
        with conn.cursor() as cur, conn.transaction():
            cur.execute(
                "UPDATE pull_clusters SET "
                "since_seq = CASE WHEN %s IS NOT NULL AND %s > since_seq "
                "THEN %s ELSE since_seq END, "
                "last_polled_at = %s, last_error = %s WHERE cluster_id = %s",
                (watermark, watermark, watermark, polled_at, last_error,
                 cluster_id),
            )

    def delete_pull_cluster(self, cluster_id: str, *, actor: str) -> bool:
        at = _utcnow()
        conn = self._conn()
        with conn.cursor() as cur, conn.transaction():
            cur.execute(
                "DELETE FROM pull_clusters WHERE cluster_id = %s",
                (cluster_id,),
            )
            ok = bool(cur.rowcount > 0)
            if ok:
                cur.execute(
                    "INSERT INTO operator_audit (actor, action, target, org_id, "
                    "occurred_at, detail_json) VALUES (%s, %s, %s, %s, %s, %s)",
                    (actor, "pull.deregister", cluster_id, None, at, "{}"),
                )
        return ok

    def put_actuate_grant(
        self, *, grant_id: str, cluster_id: str, org_id: str, cred_id: str,
        allowed_actions: list[str], actor: str,
    ) -> None:
        created_at = _utcnow()
        conn = self._conn()
        with conn.cursor() as cur, conn.transaction():
            cur.execute(
                f"INSERT INTO actuate_grants ({_ACTUATE_GRANT_COLS}) "
                "VALUES (%s, %s, %s, %s, %s, 'active', %s, NULL, NULL)",
                (
                    grant_id, cluster_id, org_id, cred_id,
                    json.dumps(sorted(allowed_actions)), created_at,
                ),
            )
            cur.execute(
                "INSERT INTO operator_audit (actor, action, target, org_id, "
                "occurred_at, detail_json) VALUES (%s, %s, %s, %s, %s, %s)",
                (
                    actor, "actuate.grant", cluster_id, org_id, created_at,
                    json.dumps({"grant_id": grant_id,
                                "allowed_actions": sorted(allowed_actions)}),
                ),
            )

    def get_actuate_grant(self, grant_id: str) -> ActuateGrantRow | None:
        with self._conn().cursor() as cur:
            cur.execute(
                f"SELECT {_ACTUATE_GRANT_COLS} FROM actuate_grants "
                "WHERE grant_id = %s AND revoked_at IS NULL",
                (grant_id,),
            )
            row = cur.fetchone()
        return _actuate_grant_row(row) if row else None

    def list_actuate_grants(
        self, cluster_id: str, *, status: str | None = None
    ) -> list[ActuateGrantRow]:
        sql = (
            f"SELECT {_ACTUATE_GRANT_COLS} FROM actuate_grants "
            "WHERE cluster_id = %s AND revoked_at IS NULL"
        )
        with self._conn().cursor() as cur:
            if status is None:
                cur.execute(sql + " ORDER BY created_at", (cluster_id,))
            else:
                cur.execute(
                    sql + " AND status = %s ORDER BY created_at",
                    (cluster_id, status),
                )
            rows = cur.fetchall()
        return [_actuate_grant_row(r) for r in rows]

    def set_actuate_status(self, grant_id: str, *, status: str, actor: str) -> bool:
        at = _utcnow()
        conn = self._conn()
        with conn.cursor() as cur, conn.transaction():
            if status == "revoked":
                cur.execute(
                    "UPDATE actuate_grants SET status = 'suspended', "
                    "revoked_at = %s WHERE grant_id = %s AND revoked_at IS NULL",
                    (at, grant_id),
                )
            else:
                cur.execute(
                    "UPDATE actuate_grants SET status = %s "
                    "WHERE grant_id = %s AND revoked_at IS NULL",
                    (status, grant_id),
                )
            ok = bool(cur.rowcount > 0)
            if ok:
                cur.execute(
                    "INSERT INTO operator_audit (actor, action, target, org_id, "
                    "occurred_at, detail_json) VALUES (%s, %s, %s, %s, %s, %s)",
                    (actor, f"actuate.{status}", grant_id, None, at, "{}"),
                )
        return ok

    def set_actuate_overlap(
        self, grant_id: str, *, overlap_until: str, actor: str
    ) -> bool:
        at = _utcnow()
        conn = self._conn()
        with conn.cursor() as cur, conn.transaction():
            cur.execute(
                "UPDATE actuate_grants SET overlap_until = %s "
                "WHERE grant_id = %s AND revoked_at IS NULL",
                (overlap_until, grant_id),
            )
            ok = bool(cur.rowcount > 0)
            if ok:
                cur.execute(
                    "INSERT INTO operator_audit (actor, action, target, org_id, "
                    "occurred_at, detail_json) VALUES (%s, %s, %s, %s, %s, %s)",
                    (actor, "actuate.rotate", grant_id, None, at,
                     json.dumps({"overlap_until": overlap_until})),
                )
        return ok

    def audit_actuate(
        self, *, actor: str, action: str, cluster_id: str, org_id: str,
        detail: dict[str, Any],
    ) -> None:
        conn = self._conn()
        with conn.cursor() as cur, conn.transaction():
            cur.execute(
                "INSERT INTO operator_audit (actor, action, target, org_id, "
                "occurred_at, detail_json) VALUES (%s, %s, %s, %s, %s, %s)",
                (
                    actor, action, cluster_id, org_id, _utcnow(),
                    json.dumps(detail, sort_keys=True),
                ),
            )


    def create_destination(
        self, *, dest_id: str, url: str, actor: str,
    ) -> AlertDestinationRow:
        conn = self._conn()
        with conn.cursor() as cur, conn.transaction():
            cur.execute(
                "INSERT INTO alert_destinations (dest_id, url, enabled, "
                "created_by, created_at) VALUES (%s, %s, 1, %s, %s)",
                (dest_id, url, actor, _utcnow()),
            )
        return AlertDestinationRow(
            dest_id=dest_id, url=url, enabled=1,
            created_by=actor, created_at=_utcnow(),
        )

    def list_destinations(self) -> list[AlertDestinationRow]:
        with self._conn().cursor() as cur:
            cur.execute(
                f"SELECT {_DEST_COLS} FROM alert_destinations ORDER BY created_at"
            )
            rows = cur.fetchall()
        return [_dest_row(r) for r in rows]

    def set_destination_enabled(
        self, dest_id: str, *, enabled: int, actor: str
    ) -> bool:
        conn = self._conn()
        with conn.cursor() as cur, conn.transaction():
            cur.execute(
                "UPDATE alert_destinations SET enabled = %s WHERE dest_id = %s",
                (enabled, dest_id),
            )
            return bool(cur.rowcount and cur.rowcount > 0)

    def delete_destination(self, dest_id: str, *, actor: str) -> bool:
        conn = self._conn()
        with conn.cursor() as cur, conn.transaction():
            cur.execute(
                "DELETE FROM alert_destinations WHERE dest_id = %s", (dest_id,)
            )
            return bool(cur.rowcount and cur.rowcount > 0)

    def upsert_alert(
        self, *, alert_id: str, condition: str, dedup_key: str,
        org_id: str | None, cluster_id: str | None, detail: str,
        deep_link: str, fired_at: str, now_ts: float,
    ) -> AlertRow | None:
        conn = self._conn()
        with conn.cursor() as cur, conn.transaction():
            cur.execute(
                "SELECT alert_id, state, fired_at FROM alerts "
                "WHERE dedup_key = %s ORDER BY fired_at DESC LIMIT 1",
                (dedup_key,),
            )
            row = cur.fetchone()
            if row is not None:
                if row[1] == "open":
                    return None
                try:
                    last = datetime.fromisoformat(
                        str(row[2]).replace("Z", "+00:00")
                    ).timestamp()
                except ValueError:
                    last = 0.0
                if now_ts - last < 300:
                    return None
            cur.execute(
                f"INSERT INTO alerts ({_ALERT_COLS}) VALUES "
                "(%s, %s, %s, %s, %s, %s, 'open', %s, %s, NULL, NULL, NULL)",
                (alert_id, condition, dedup_key, org_id, cluster_id,
                 detail, deep_link, fired_at),
            )
        return AlertRow(
            alert_id=alert_id, condition=condition, dedup_key=dedup_key,
            org_id=org_id, cluster_id=cluster_id, detail=detail,
            state="open", deep_link=deep_link, fired_at=fired_at,
        )

    def list_alerts(
        self, *, state: str | None = None, limit: int = 100
    ) -> list[AlertRow]:
        with self._conn().cursor() as cur:
            if state is None:
                cur.execute(
                    f"SELECT {_ALERT_COLS} FROM alerts "
                    "ORDER BY fired_at DESC LIMIT %s", (limit,)
                )
            else:
                cur.execute(
                    f"SELECT {_ALERT_COLS} FROM alerts WHERE state = %s "
                    "ORDER BY fired_at DESC LIMIT %s", (state, limit)
                )
            rows = cur.fetchall()
        return [_alert_row(r) for r in rows]

    def ack_alert(self, alert_id: str, *, actor: str) -> bool:
        conn = self._conn()
        with conn.cursor() as cur, conn.transaction():
            cur.execute(
                "UPDATE alerts SET state = 'acked', acked_at = %s, "
                "acked_by = %s WHERE alert_id = %s AND state = 'open'",
                (_utcnow(), actor, alert_id),
            )
            return bool(cur.rowcount and cur.rowcount > 0)

    def mark_alert_delivered(self, alert_id: str) -> None:
        conn = self._conn()
        with conn.cursor() as cur, conn.transaction():
            cur.execute(
                "UPDATE alerts SET delivered_at = %s WHERE alert_id = %s",
                (_utcnow(), alert_id),
            )

    def delete_org_data(self, *, org_id: str, actor: str) -> dict[str, int]:
        counts: dict[str, int] = {}
        conn = self._conn()
        with conn.cursor() as cur, conn.transaction():
            cur.execute(
                "SELECT cred_id FROM pull_clusters WHERE org_id = %s",
                (org_id,),
            )
            cred_ids = [r[0] for r in cur.fetchall()]
            cur.execute(
                "SELECT cred_id FROM actuate_grants WHERE org_id = %s",
                (org_id,),
            )
            cred_ids += [r[0] for r in cur.fetchall()]
            for cid in cred_ids:
                cur.execute(
                    "DELETE FROM pull_credentials WHERE cred_id = %s", (cid,)
                )
                counts["pull_credentials"] = (
                    counts.get("pull_credentials", 0) + cur.rowcount
                )
            # cluster-scoped alerts carry org_id NULL — collect the
            # org's cluster ids before ingest_events is erased
            cur.execute(
                "SELECT DISTINCT cluster_id FROM ingest_events "
                "WHERE org_id = %s", (org_id,),
            )
            cluster_ids = [r[0] for r in cur.fetchall()]
            for table in (
                "ingest_events", "org_keys", "pull_clusters",
                "actuate_grants",
            ):
                cur.execute(
                    f"DELETE FROM {table} WHERE org_id = %s", (org_id,)
                )
                counts[table] = cur.rowcount
            cur.execute(
                "DELETE FROM alerts WHERE org_id = %s", (org_id,)
            )
            counts["alerts"] = cur.rowcount
            for cid2 in cluster_ids:
                cur.execute(
                    "DELETE FROM alerts WHERE org_id IS NULL "
                    "AND cluster_id = %s", (cid2,),
                )
                counts["alerts"] += cur.rowcount
            cur.execute(
                "INSERT INTO operator_audit (actor, action, target, org_id, "
                "occurred_at, detail_json) VALUES (%s, %s, %s, %s, %s, %s)",
                (actor, "tenant.delete", org_id, org_id, _utcnow(),
                 json.dumps({"deleted": counts}, sort_keys=True)),
            )
        return counts
    def count_operators(self) -> int:
        with self._conn().cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM operators")
            row = cur.fetchone()
        return int(row[0])

    def bootstrap_owner(
        self, *, operator_id: str, email: str, secret_hash: str,
        salt: str, actor: str,
    ) -> OperatorRow | None:
        created_at = _utcnow()
        conn = self._conn()
        with conn.cursor() as cur, conn.transaction():
            cur.execute(
                "INSERT INTO operators (operator_id, email, role, "
                "secret_hash, salt, created_at, must_rotate) "
                "SELECT %s, %s, 'owner', %s, %s, %s, 1 "
                "WHERE NOT EXISTS (SELECT 1 FROM operators) RETURNING operator_id",
                (operator_id, email, secret_hash, salt, created_at),
            )
            if cur.fetchone() is None:
                return None
            cur.execute(
                "INSERT INTO operator_audit (actor, action, target, org_id, "
                "occurred_at, detail_json) VALUES (%s, %s, %s, %s, %s, %s)",
                (actor, "operator.bootstrap", operator_id, None, created_at,
                 json.dumps({"email": email})),
            )
        return OperatorRow(
            operator_id=operator_id, email=email, role="owner",
            secret_hash=secret_hash, salt=salt, created_at=created_at,
            must_rotate=1,
        )

    def create_operator(
        self, *, operator_id: str, email: str, role: str, secret_hash: str,
        salt: str, actor: str, must_rotate: int = 0,
    ) -> OperatorRow:
        created_at = _utcnow()
        conn = self._conn()
        with conn.cursor() as cur, conn.transaction():
            cur.execute(
                "INSERT INTO operators (operator_id, email, role, "
                "secret_hash, salt, created_at, must_rotate) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s)",
                (operator_id, email, role, secret_hash, salt, created_at,
                 must_rotate),
            )
            cur.execute(
                "INSERT INTO operator_audit (actor, action, target, org_id, "
                "occurred_at, detail_json) VALUES (%s, %s, %s, %s, %s, %s)",
                (actor, "operator.create", operator_id, None, created_at,
                 json.dumps({"email": email, "role": role})),
            )
        return OperatorRow(
            operator_id=operator_id, email=email, role=role,
            secret_hash=secret_hash, salt=salt, created_at=created_at,
            must_rotate=must_rotate,
        )

    def get_operator(self, operator_id: str) -> OperatorRow | None:
        with self._conn().cursor() as cur:
            cur.execute(
                "SELECT * FROM operators WHERE operator_id = %s", (operator_id,)
            )
            row = cur.fetchone()
        return _operator_row(row) if row else None

    def get_operator_by_email(self, email: str) -> OperatorRow | None:
        with self._conn().cursor() as cur:
            cur.execute("SELECT * FROM operators WHERE email = %s", (email,))
            row = cur.fetchone()
        return _operator_row(row) if row else None

    def list_operators(self) -> list[OperatorRow]:
        with self._conn().cursor() as cur:
            cur.execute(
                "SELECT * FROM operators ORDER BY created_at, operator_id"
            )
            rows = cur.fetchall()
        return [_operator_row(r) for r in rows]

    def set_operator_disabled(
        self, operator_id: str, *, disabled_at: str | None, actor: str
    ) -> bool:
        conn = self._conn()
        with conn.cursor() as cur, conn.transaction():
            cur.execute(
                "UPDATE operators SET disabled_at = %s WHERE operator_id = %s",
                (disabled_at, operator_id),
            )
            if cur.rowcount:
                cur.execute(
                    "INSERT INTO operator_audit (actor, action, target, org_id, "
                    "occurred_at, detail_json) VALUES (%s, %s, %s, %s, %s, %s)",
                    (
                        actor,
                        "operator.disable" if disabled_at else "operator.enable",
                        operator_id, None, _utcnow(), "{}",
                    ),
                )
        return bool(cur.rowcount > 0)

    def record_login_result(
        self, operator_id: str, *, at: str, ok: bool, failed_attempts: int,
        locked_until: str | None,
    ) -> None:
        conn = self._conn()
        with conn.cursor() as cur, conn.transaction():
            cur.execute(
                "UPDATE operators SET failed_attempts = %s, locked_until = %s, "
                "last_login_at = CASE WHEN %s THEN %s ELSE last_login_at END "
                "WHERE operator_id = %s",
                (failed_attempts, locked_until, ok, at, operator_id),
            )

    def create_session(
        self, *, session_id: str, prefix: str, operator_id: str,
        token_hash: str, salt: str, expires_at: str,
    ) -> SessionRow:
        created_at = _utcnow()
        conn = self._conn()
        with conn.cursor() as cur, conn.transaction():
            cur.execute(
                "INSERT INTO sessions (session_id, prefix, operator_id, "
                "token_hash, salt, created_at, last_active_at, expires_at) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                (session_id, prefix, operator_id, token_hash, salt,
                 created_at, created_at, expires_at),
            )
        return SessionRow(
            session_id=session_id, prefix=prefix, operator_id=operator_id,
            token_hash=token_hash, salt=salt, created_at=created_at,
            last_active_at=created_at, expires_at=expires_at,
        )

    def find_session_by_prefix(self, prefix: str) -> SessionRow | None:
        with self._conn().cursor() as cur:
            cur.execute("SELECT * FROM sessions WHERE prefix = %s", (prefix,))
            row = cur.fetchone()
        return _session_row(row) if row else None

    def touch_session(self, session_id: str, *, last_active_at: str) -> None:
        with self._conn().cursor() as cur, self._conn().transaction():
            cur.execute(
                "UPDATE sessions SET last_active_at = %s WHERE session_id = %s",
                (last_active_at, session_id),
            )

    def revoke_session(
        self, session_id: str, *, revoked_at: str, actor: str
    ) -> bool:
        conn = self._conn()
        with conn.cursor() as cur, conn.transaction():
            cur.execute(
                "UPDATE sessions SET revoked_at = %s WHERE session_id = %s "
                "AND revoked_at IS NULL",
                (revoked_at, session_id),
            )
            if cur.rowcount:
                cur.execute(
                    "INSERT INTO operator_audit (actor, action, target, org_id, "
                    "occurred_at, detail_json) VALUES (%s, %s, %s, %s, %s, %s)",
                    (actor, "session.revoke", session_id, None, revoked_at, "{}"),
                )
        return bool(cur.rowcount > 0)

    def revoke_sessions_for_operator(
        self, operator_id: str, *, revoked_at: str, actor: str,
        except_session_id: str | None = None,
    ) -> int:
        conn = self._conn()
        with conn.cursor() as cur, conn.transaction():
            if except_session_id is None:
                cur.execute(
                    "UPDATE sessions SET revoked_at = %s WHERE operator_id = %s "
                    "AND revoked_at IS NULL",
                    (revoked_at, operator_id),
                )
            else:
                cur.execute(
                    "UPDATE sessions SET revoked_at = %s WHERE operator_id = %s "
                    "AND revoked_at IS NULL AND session_id != %s",
                    (revoked_at, operator_id, except_session_id),
                )
            if cur.rowcount:
                cur.execute(
                    "INSERT INTO operator_audit (actor, action, target, org_id, "
                    "occurred_at, detail_json) VALUES (%s, %s, %s, %s, %s, %s)",
                    (actor, "session.revoke_all", operator_id, None, revoked_at,
                     json.dumps({"revoked": cur.rowcount})),
                )
            return int(cur.rowcount)

    def prune_sessions(self, *, before: str) -> int:
        conn = self._conn()
        with conn.cursor() as cur, conn.transaction():
            cur.execute(
                "DELETE FROM sessions WHERE expires_at < %s OR "
                "(revoked_at IS NOT NULL AND revoked_at < %s)",
                (before, before),
            )
            return int(cur.rowcount)

    def prune_events(self, *, before: str) -> int:
        conn = self._conn()
        with conn.cursor() as cur, conn.transaction():
            cur.execute(
                "DELETE FROM ingest_events WHERE occurred_at < %s", (before,)
            )
            return int(cur.rowcount)

    def prune_operator_audit(self, *, before: str) -> int:
        conn = self._conn()
        with conn.cursor() as cur, conn.transaction():
            cur.execute(
                "DELETE FROM operator_audit WHERE occurred_at < %s", (before,)
            )
            return int(cur.rowcount)

    def set_operator_role(
        self, operator_id: str, *, role: str, actor: str
    ) -> bool:
        conn = self._conn()
        with conn.cursor() as cur, conn.transaction():
            cur.execute(
                "UPDATE operators SET role = %s WHERE operator_id = %s",
                (role, operator_id),
            )
            if cur.rowcount:
                cur.execute(
                    "INSERT INTO operator_audit (actor, action, target, org_id, "
                    "occurred_at, detail_json) VALUES (%s, %s, %s, %s, %s, %s)",
                    (actor, "operator.role", operator_id, None, _utcnow(),
                     json.dumps({"role": role})),
                )
                cur.execute(
                    "UPDATE sessions SET revoked_at = %s WHERE operator_id = %s "
                    "AND revoked_at IS NULL",
                    (_utcnow(), operator_id),
                )
        return bool(cur.rowcount > 0)

    def set_operator_secret(
        self, operator_id: str, *, secret_hash: str, salt: str,
        must_rotate: int, actor: str,
    ) -> bool:
        conn = self._conn()
        with conn.cursor() as cur, conn.transaction():
            cur.execute(
                "UPDATE operators SET secret_hash = %s, salt = %s, "
                "must_rotate = %s WHERE operator_id = %s",
                (secret_hash, salt, must_rotate, operator_id),
            )
            if cur.rowcount:
                cur.execute(
                    "INSERT INTO operator_audit (actor, action, target, org_id, "
                    "occurred_at, detail_json) VALUES (%s, %s, %s, %s, %s, %s)",
                    (actor, "operator.rotate_secret", operator_id, None,
                     _utcnow(), "{}"),
                )
        return bool(cur.rowcount > 0)


    def install_license(
        self, *, license_id: str, org_scope: str, seats: int, clusters: int,
        expires_at: str, payload_json: str, signature: str, actor: str,
    ) -> LicenseRow | None:
        at = _utcnow()
        conn = self._conn()
        with conn.cursor() as cur:
            cur.execute("BEGIN")
            try:
                cur.execute(
                    "SELECT 1 FROM licenses WHERE license_id = %s", (license_id,)
                )
                if cur.fetchone() is not None:
                    cur.execute("ROLLBACK")
                    return None
                cur.execute(
                    f"INSERT INTO licenses ({_LICENSE_COLS}) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, NULL)",
                    (
                        license_id, org_scope, seats, clusters, expires_at,
                        payload_json, signature, at, actor,
                    ),
                )
                cur.execute(
                    "INSERT INTO operator_audit (actor, action, target, org_id, "
                    "occurred_at, detail_json) VALUES (%s, %s, %s, %s, %s, %s)",
                    (
                        actor, "license.install", license_id, None, at,
                        json.dumps({"expires_at": expires_at, "org_scope": org_scope}),
                    ),
                )
                cur.execute("COMMIT")
            except Exception:
                cur.execute("ROLLBACK")
                raise
        return self.get_license()

    def get_license(self) -> LicenseRow | None:
        with self._conn().cursor() as cur:
            cur.execute(
                f"SELECT {_LICENSE_COLS} FROM licenses WHERE revoked_at IS NULL "
                "ORDER BY installed_at DESC LIMIT 1"
            )
            row = cur.fetchone()
        return _license_row(row) if row else None

    def revoke_license(self, license_id: str, *, actor: str) -> bool:
        at = _utcnow()
        conn = self._conn()
        with conn.cursor() as cur:
            cur.execute("BEGIN")
            try:
                cur.execute(
                    "UPDATE licenses SET revoked_at = %s "
                    "WHERE license_id = %s AND revoked_at IS NULL",
                    (at, license_id),
                )
                ok = bool(cur.rowcount > 0)
                if ok:
                    cur.execute(
                        "INSERT INTO operator_audit (actor, action, target, org_id, "
                        "occurred_at, detail_json) VALUES (%s, %s, %s, %s, %s, %s)",
                        (actor, "license.revoke", license_id, None, at, "{}"),
                    )
                cur.execute("COMMIT")
            except Exception:
                cur.execute("ROLLBACK")
                raise
        return ok

    def put_billing_event(
        self, *, event_id: str, provider: str, event_type: str,
        livemode: int, payload_json: str,
    ) -> bool:
        with self._conn().cursor() as cur:
            cur.execute(
                f"INSERT INTO billing_events ({_BILLING_EVENT_COLS}) "
                "VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
                (event_id, provider, event_type, livemode, payload_json, _utcnow()),
            )
            return bool(cur.rowcount > 0)

    def list_billing_events(
        self, *, provider: str | None = None, limit: int = 100
    ) -> list[BillingEventRow]:
        with self._conn().cursor() as cur:
            if provider is None:
                cur.execute(
                    f"SELECT {_BILLING_EVENT_COLS} FROM billing_events "
                    "ORDER BY received_at DESC LIMIT %s",
                    (limit,),
                )
            else:
                cur.execute(
                    f"SELECT {_BILLING_EVENT_COLS} FROM billing_events "
                    "WHERE provider = %s ORDER BY received_at DESC LIMIT %s",
                    (provider, limit),
                )
            rows = cur.fetchall()
        return [_billing_event_row(r) for r in rows]

    def billing_usage(self, *, start: str, end: str) -> list[UsageRow]:
        with self._conn().cursor() as cur:
            cur.execute(
                "SELECT org_id, COUNT(*) AS events_total, "
                "SUM(CASE WHEN state = %s THEN 1 ELSE 0 END) AS committed "
                "FROM ingest_events WHERE ingested_at >= %s AND ingested_at < %s "
                "GROUP BY org_id ORDER BY org_id",
                (STATE_COMMIT_CONFIRMED, start, end),
            )
            rows = cur.fetchall()
        return [
            UsageRow(org_id=r[0], events_total=r[1], committed_records=r[2])
            for r in rows
        ]

    def billing_reconciliation(
        self, *, start: str, end: str, quarantine_before: str
    ) -> list[ReconRow]:
        with self._conn().cursor() as cur:
            cur.execute(
                "SELECT org_id, COUNT(*) AS events_total, "
                "COUNT(*) FILTER (WHERE kind = 'record.committed' "
                "AND state = %s) AS committed, "
                "COUNT(*) FILTER (WHERE kind = 'gap.marker') AS gaps, "
                "COUNT(*) FILTER (WHERE state = 'PENDING' "
                "AND occurred_at < %s) AS pending "
                "FROM ingest_events WHERE ingested_at >= %s "
                "AND ingested_at < %s GROUP BY org_id ORDER BY org_id",
                (STATE_COMMIT_CONFIRMED, quarantine_before, start, end),
            )
            rows = cur.fetchall()
        return [
            ReconRow(
                org_id=r[0], events_total=r[1], committed_records=r[2],
                gap_markers=r[3], pending_quarantined=r[4],
            )
            for r in rows
        ]

    def list_approvals(
        self, *, org_id: str | None = None, now: float
    ) -> list[ApprovalRow]:
        org_sql = "AND org_id = %s" if org_id is not None else ""
        org_params: tuple[Any, ...] = (org_id,) if org_id is not None else ()
        with self._conn().cursor() as cur:
            cur.execute(
                "SELECT org_id, cluster_id, cluster_instance_id, occurred_at, "
                "payload_json FROM ingest_events WHERE kind = 'approval.granted' "
                + org_sql + " ORDER BY occurred_at",
                org_params,
            )
            rows = cur.fetchall()
        grants = [
            (r[0], r[1], r[2], r[3], json.loads(r[4])) for r in rows
        ]
        with self._conn().cursor() as cur:
            cur.execute(
                "SELECT org_id, "
                "payload_json::jsonb->>'request_fingerprint' AS fp, "
                "MIN(occurred_at) AS consumed_at FROM ingest_events "
                "WHERE kind = 'record.committed' AND state = %s "
                "AND payload_json::jsonb->>'request_fingerprint' "
                "IS NOT NULL " + org_sql + " GROUP BY org_id, fp",
                (STATE_COMMIT_CONFIRMED,) + org_params,
            )
            consumed_rows = cur.fetchall()
        consumed = {(r[0], r[1]): r[2] for r in consumed_rows}
        return _derive_approvals(grants, consumed, now)


_PG_SCHEMA = """
CREATE TABLE IF NOT EXISTS ingest_events (
    seq BIGSERIAL PRIMARY KEY,
    event_uuid TEXT NOT NULL UNIQUE,
    batch_id TEXT NOT NULL,
    schema_version TEXT NOT NULL,
    kind TEXT NOT NULL,
    state TEXT NOT NULL,
    org_id TEXT NOT NULL,
    cluster_instance_id TEXT NOT NULL,
    cluster_id TEXT NOT NULL,
    idempotency_key TEXT,
    record_seq BIGINT,
    occurred_at TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    ingested_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_org_seq ON ingest_events (org_id, record_seq);
CREATE INDEX IF NOT EXISTS idx_events_cluster ON ingest_events (cluster_instance_id);
CREATE INDEX IF NOT EXISTS idx_events_state ON ingest_events (state, occurred_at);

CREATE TABLE IF NOT EXISTS org_keys (
    key_id TEXT PRIMARY KEY,
    prefix TEXT NOT NULL UNIQUE,
    org_id TEXT NOT NULL,
    scopes_json TEXT NOT NULL,
    key_hash TEXT NOT NULL,
    salt TEXT NOT NULL,
    created_at TEXT NOT NULL,
    last_used_at TEXT,
    revoked_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_keys_org ON org_keys (org_id);

CREATE TABLE IF NOT EXISTS org_contacts (
    org_id TEXT PRIMARY KEY,
    contact_email TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS pilot_requests (
    request_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    email TEXT NOT NULL,
    company TEXT,
    use_case TEXT,
    source TEXT,
    status TEXT NOT NULL DEFAULT 'new',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_pilot_created ON pilot_requests (created_at);

CREATE TABLE IF NOT EXISTS operator_audit (
    seq BIGSERIAL PRIMARY KEY,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    target TEXT NOT NULL,
    org_id TEXT,
    occurred_at TEXT NOT NULL,
    detail_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS pull_credentials (
    cred_id TEXT PRIMARY KEY,
    org_id TEXT NOT NULL,
    secret_enc TEXT NOT NULL,
    nonce TEXT NOT NULL,
    created_at TEXT NOT NULL,
    revoked_at TEXT
);

CREATE TABLE IF NOT EXISTS pull_clusters (
    cluster_id TEXT PRIMARY KEY,
    org_id TEXT NOT NULL,
    endpoint_url TEXT NOT NULL,
    cred_id TEXT NOT NULL,
    since_seq BIGINT NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'active',
    last_polled_at TEXT,
    last_error TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS actuate_grants (
    grant_id TEXT PRIMARY KEY,
    cluster_id TEXT NOT NULL,
    org_id TEXT NOT NULL,
    cred_id TEXT NOT NULL,
    allowed_actions_json TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active',
    created_at TEXT NOT NULL,
    revoked_at TEXT,
    overlap_until TEXT
);

CREATE TABLE IF NOT EXISTS operators (
    operator_id TEXT PRIMARY KEY,
    email TEXT NOT NULL UNIQUE,
    role TEXT NOT NULL,
    secret_hash TEXT NOT NULL,
    salt TEXT NOT NULL,
    created_at TEXT NOT NULL,
    last_login_at TEXT,
    disabled_at TEXT,
    failed_attempts INTEGER NOT NULL DEFAULT 0,
    locked_until TEXT,
    must_rotate INTEGER NOT NULL DEFAULT 1
);
-- pre-release drift: operators pre-dates must_rotate
ALTER TABLE operators ADD COLUMN IF NOT EXISTS must_rotate INTEGER NOT NULL DEFAULT 1;
-- pre-release drift: actuate_grants pre-dates overlap_until (7.4 rotation)
ALTER TABLE actuate_grants ADD COLUMN IF NOT EXISTS overlap_until TEXT;

CREATE TABLE IF NOT EXISTS sessions (
    session_id TEXT PRIMARY KEY,
    prefix TEXT NOT NULL UNIQUE,
    operator_id TEXT NOT NULL,
    token_hash TEXT NOT NULL,
    salt TEXT NOT NULL,
    created_at TEXT NOT NULL,
    last_active_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    revoked_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_sessions_operator ON sessions (operator_id);

CREATE TABLE IF NOT EXISTS licenses (
    license_id TEXT PRIMARY KEY,
    org_scope TEXT NOT NULL,
    seats BIGINT NOT NULL,
    clusters BIGINT NOT NULL,
    expires_at TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    signature TEXT NOT NULL,
    installed_at TEXT NOT NULL,
    installed_by TEXT NOT NULL,
    revoked_at TEXT
);

CREATE TABLE IF NOT EXISTS alert_destinations (
    dest_id TEXT PRIMARY KEY,
    url TEXT NOT NULL,
    enabled BIGINT NOT NULL DEFAULT 1,
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS alerts (
    alert_id TEXT PRIMARY KEY,
    condition TEXT NOT NULL,
    dedup_key TEXT NOT NULL,
    org_id TEXT,
    cluster_id TEXT,
    detail TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'open',
    deep_link TEXT NOT NULL,
    fired_at TEXT NOT NULL,
    acked_at TEXT,
    acked_by TEXT,
    delivered_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_alerts_dedup ON alerts (dedup_key);
CREATE INDEX IF NOT EXISTS idx_alerts_state ON alerts (state);

CREATE TABLE IF NOT EXISTS billing_events (
    event_id TEXT PRIMARY KEY,
    provider TEXT NOT NULL,
    event_type TEXT NOT NULL,
    livemode BIGINT NOT NULL DEFAULT 0,
    payload_json TEXT NOT NULL,
    received_at TEXT NOT NULL
);
"""


def _psycopg() -> Any:
    import importlib.util

    if importlib.util.find_spec("psycopg") is None:
        raise RuntimeError(
            "PostgresPlaneStore requires psycopg; install "
            "agent-native-control-plane[pg]"
        )
    import psycopg

    return psycopg


def new_key_material() -> tuple[str, str]:
    """Fresh ``(key_id, secret)`` — secret shown copy-once at mint."""
    return f"ak_{uuid.uuid4().hex[:12]}", f"ans_ing_{uuid.uuid4().hex}{uuid.uuid4().hex[:8]}"


__all__ = [
    "AlertDestinationRow",
    "AlertRow",
    "BillingEventRow",
    "ClusterRow",
    "EventRow",
    "EventStats",
    "LicenseRow",
    "UsageRow",
    "OrgKeyRow",
    "OrgRow",
    "ActuateGrantRow",
    "PullClusterRow",
    "PullCredentialRow",
    "PlaneStore",
    "PostgresPlaneStore",
    "SQLitePlaneStore",
    "new_key_material",
]
