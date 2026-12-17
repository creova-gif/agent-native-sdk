"""EXP-A / T8: durable egress outbox sidecar (``sdk_egress_queue.db``).

Write-ahead queue that decouples gateway record commits from plane
delivery. Contract (autoplan eng CRITICAL 2):

- **Envelope** — every event carries a durable ``event_uuid`` generated
  independently of ``idempotency_key`` (nullable — never a phantom-key
  collision), ``schema_version``, immutable ``cluster_instance_id`` (NOT
  the display ``cluster_id``), ``org_id``, backend-issued ``record_seq``
  (nullable until commit confirmation), ``occurred_at``, ``kind``,
  ``state``, and a metadata-only ``payload``.
- **State machine** — ``PENDING -> COMMIT_CONFIRMED -> FLUSHED`` plus the
  ``ABORTED`` tombstone. A ``PENDING`` row is appended *before* the store
  commit; ``COMMIT_CONFIRMED`` is written only after the store reports
  success; ``ABORTED`` marks a failed/rolled-back commit. The plane
  quarantines ``PENDING`` events until the marker arrives or a bounded
  timeout elapses — it never infers absence. ``reconcile_pending``
  resolves crash-orphaned ``PENDING`` rows against the record store on
  startup.
- **Failure isolation** — every public append is best-effort: a sidecar
  failure returns ``None`` and increments ``append_lost_total``; the
  record commit proceeds regardless (no request-path SPOF). Capacity is
  bounded (``max_pending``): when full, new record events are dropped
  (``dropped_total``) and a coalesced ``gap.marker`` event is emitted so
  the plane can reconcile billing — stop-new, never silent loss.
- **Multi-worker** — ``claim_batch(worker_id, fencing_token, ...)``
  atomically leases unflushed rows; ``ack_batch``/``release_batch`` only
  apply while the caller still holds the fencing token, so a stalled
  worker cannot ack or release rows a newer claim owns. The plane dedupes
  on ``event_uuid``, making duplicate delivery safe.

The sidecar is plain SQLite in WAL mode — the same durability tier as the
embedded record store — and works identically regardless of the record
backend (SQLite/Postgres/Redis/InMemory). Same-transaction enqueue inside
the record store's own commit is the ideal; this module implements the
documented best-effort-degrade equivalent: PENDING-first ordering plus
the reconcile pass closes the commit/enqueue gap window.
"""

from __future__ import annotations

import contextlib
import itertools
import json
import os
import socket
import sqlite3
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

import httpx

EGRESS_SCHEMA_VERSION = "agent-sdk-egress/1"
EGRESS_DB_FILENAME = "sdk_egress_queue.db"
EGRESS_MAX_PENDING_DEFAULT = 50_000

STATE_PENDING = "PENDING"
STATE_COMMIT_CONFIRMED = "COMMIT_CONFIRMED"
STATE_FLUSHED = "FLUSHED"
STATE_ABORTED = "ABORTED"
_DELIVERABLE_STATES = (STATE_PENDING, STATE_COMMIT_CONFIRMED, STATE_ABORTED)
_TRANSITIONABLE_STATES = (STATE_PENDING, STATE_COMMIT_CONFIRMED, STATE_ABORTED, STATE_FLUSHED)

_KIND_RECORD_COMMITTED = "record.committed"
_KIND_GAP_MARKER = "gap.marker"
_KIND_APPROVAL_GRANTED = "approval.granted"


def _utcnow() -> str:
    return datetime.now(UTC).isoformat()


@dataclass(slots=True)
class EgressEvent:
    """One row of the egress outbox."""

    seq: int
    event_uuid: str
    schema_version: str
    kind: str
    state: str
    org_id: str
    cluster_instance_id: str
    cluster_id: str
    occurred_at: str
    idempotency_key: str | None = None
    record_seq: int | None = None
    payload: dict[str, Any] = field(default_factory=dict)
    claim_owner: str | None = None
    fencing_token: int = 0
    claim_expires_at: float | None = None
    attempts: int = 0
    flushed_at: str | None = None
    created_at: str = ""

    def to_wire(self) -> dict[str, Any]:
        """Plane-facing envelope (metadata only — never request/response bodies)."""
        return {
            "event_uuid": self.event_uuid,
            "schema_version": self.schema_version,
            "kind": self.kind,
            "state": self.state,
            "org_id": self.org_id,
            "cluster_instance_id": self.cluster_instance_id,
            "cluster_id": self.cluster_id,
            "idempotency_key": self.idempotency_key,
            "record_seq": self.record_seq,
            "occurred_at": self.occurred_at,
            "payload": self.payload,
        }


class _RecordLookup(Protocol):
    """Sync callable resolving an egress row's record commit status."""

    def __call__(self, org_id: str, idempotency_key: str) -> Any: ...


_SCHEMA = """
CREATE TABLE IF NOT EXISTS egress_events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    event_uuid TEXT NOT NULL UNIQUE,
    schema_version TEXT NOT NULL,
    kind TEXT NOT NULL,
    state TEXT NOT NULL,
    org_id TEXT NOT NULL,
    cluster_instance_id TEXT NOT NULL,
    cluster_id TEXT NOT NULL DEFAULT 'default',
    idempotency_key TEXT,
    record_seq INTEGER,
    occurred_at TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    claim_owner TEXT,
    fencing_token INTEGER NOT NULL DEFAULT 0,
    claim_expires_at REAL,
    attempts INTEGER NOT NULL DEFAULT 0,
    flushed_at TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_egress_deliverable
    ON egress_events(state, claim_expires_at, seq);
CREATE TABLE IF NOT EXISTS egress_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

class EgressQueue:
    """SQLite WAL sidecar implementing the egress outbox contract.

    Thread-safe via a single guarded connection; safe to share across
    worker threads in one process and across processes via the WAL file.
    """

    def __init__(
        self,
        db_path: str | Path = EGRESS_DB_FILENAME,
        *,
        max_pending: int = EGRESS_MAX_PENDING_DEFAULT,
        busy_timeout_ms: int = 250,
        cluster_id: str = "default",
    ) -> None:
        self._path = str(db_path)
        self._max_pending = max(1, int(max_pending))
        self._cluster_id = cluster_id or "default"
        self._lock = threading.Lock()
        if self._path != ":memory:":
            Path(self._path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self._path, check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.execute(f"PRAGMA busy_timeout={int(busy_timeout_ms)}")
        self._conn.executescript(_SCHEMA)
        self._ensure_cluster_id_column()
        instance_id = self._meta_get("instance_id")
        if instance_id is None:
            instance_id = uuid.uuid4().hex
            self._meta_set("instance_id", instance_id)
        self._instance_id: str = instance_id
        for key in ("dropped_total", "append_lost_total", "flushed_total", "gap_drops_pending"):
            self._meta_set_default(key, "0")
        self._closed = False

    def _ensure_cluster_id_column(self) -> None:
        """Add ``cluster_id`` to pre-D25 sidecar files (expand-only migration)."""
        cols = {str(r[1]) for r in self._conn.execute("PRAGMA table_info(egress_events)").fetchall()}
        if "cluster_id" not in cols:
            self._conn.execute(
                "ALTER TABLE egress_events ADD COLUMN cluster_id TEXT NOT NULL DEFAULT 'default'"
            )

    # -- lifecycle ---------------------------------------------------------

    @property
    def instance_id(self) -> str:
        """Immutable per-queue identity sent as ``cluster_instance_id``."""
        return self._instance_id

    def ping(self) -> bool:
        try:
            self._conn.execute("SELECT 1").fetchone()
            return True
        except sqlite3.Error:
            return False

    def close(self) -> None:
        with self._lock:
            if not self._closed:
                self._closed = True
                self._conn.close()

    def __enter__(self) -> EgressQueue:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # -- meta helpers ------------------------------------------------------

    def _meta_get(self, key: str) -> str | None:
        row = self._conn.execute("SELECT value FROM egress_meta WHERE key = ?", (key,)).fetchone()
        return str(row["value"]) if row is not None else None

    def _meta_set(self, key: str, value: str) -> None:
        self._conn.execute(
            "INSERT INTO egress_meta(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )

    def _meta_set_default(self, key: str, value: str) -> None:
        self._conn.execute("INSERT OR IGNORE INTO egress_meta(key, value) VALUES(?, ?)", (key, value))

    def _meta_incr(self, key: str, delta: int = 1) -> int:
        cur = int(self._meta_get(key) or "0") + delta
        self._meta_set(key, str(cur))
        return cur

    # -- append / state transitions (all best-effort) -----------------------

    def _unflushed_depth(self) -> int:
        row = self._conn.execute(
            f"SELECT COUNT(*) AS n FROM egress_events WHERE state != '{STATE_FLUSHED}'"
        ).fetchone()
        return int(row["n"]) if row is not None else 0

    def append(
        self,
        kind: str,
        *,
        org_id: str,
        payload: dict[str, Any] | None = None,
        idempotency_key: str | None = None,
        record_seq: int | None = None,
        occurred_at: str | None = None,
        state: str = STATE_PENDING,
    ) -> str | None:
        """Append an event row. Returns ``event_uuid`` or ``None`` on
        capacity-full / store failure (both counted — never raises into the
        request path)."""
        if self._closed:
            return None
        if kind != _KIND_GAP_MARKER and self._unflushed_depth() >= self._max_pending:
            self._meta_incr("dropped_total")
            self._meta_incr("gap_drops_pending")
            return None
        event_uuid = uuid.uuid4().hex
        now = _utcnow()
        try:
            with self._lock:
                self._conn.execute(
                    """
                    INSERT INTO egress_events(
                        event_uuid, schema_version, kind, state, org_id,
                        cluster_instance_id, cluster_id, idempotency_key, record_seq,
                        occurred_at, payload_json, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        event_uuid,
                        EGRESS_SCHEMA_VERSION,
                        kind,
                        state,
                        org_id,
                        self._instance_id,
                        self._cluster_id,
                        idempotency_key,
                        record_seq,
                        occurred_at or now,
                        json.dumps(payload or {}, sort_keys=True, default=str),
                        now,
                    ),
                )
            return event_uuid
        except sqlite3.Error:
            self._meta_incr("append_lost_total")
            return None

    def append_record_pending(
        self,
        *,
        org_id: str,
        idempotency_key: str,
        payload: dict[str, Any],
        occurred_at: str | None = None,
    ) -> str | None:
        """Convenience: PENDING ``record.committed`` event for a keyed mutation."""
        return self.append(
            _KIND_RECORD_COMMITTED,
            org_id=org_id,
            payload=payload,
            idempotency_key=idempotency_key,
            occurred_at=occurred_at,
            state=STATE_PENDING,
        )

    def append_approval_granted(
        self,
        *,
        org_id: str,
        payload: dict[str, Any],
        occurred_at: str | None = None,
    ) -> str | None:
        """Settled ``approval.granted`` event for a recorded dry-run approval —
        emitted COMMIT_CONFIRMED: the grant is a fact the moment it lands in the
        approval store, with no pending/commit lifecycle to guard."""
        return self.append(
            _KIND_APPROVAL_GRANTED,
            org_id=org_id,
            payload=payload,
            occurred_at=occurred_at,
            state=STATE_COMMIT_CONFIRMED,
        )

    def _transition(self, event_uuid: str, new_state: str, *, record_seq: int | None = None) -> bool:
        """Move a transitionable row to ``new_state``; re-arm delivery if it was
        already FLUSHED so the plane sees the corrected marker state."""
        if self._closed:
            return False
        placeholders = ", ".join("?" for _ in _TRANSITIONABLE_STATES)
        try:
            with self._lock:
                cur = self._conn.execute(
                    f"""
                    UPDATE egress_events
                    SET state = ?,
                        record_seq = COALESCE(?, record_seq),
                        flushed_at = NULL,
                        claim_owner = NULL,
                        claim_expires_at = NULL
                    WHERE event_uuid = ? AND state IN ({placeholders})
                    """,
                    (new_state, record_seq, event_uuid, *_TRANSITIONABLE_STATES),
                )
                return cur.rowcount > 0
        except sqlite3.Error:
            self._meta_incr("append_lost_total")
            return False

    def confirm_commit(self, event_uuid: str, *, record_seq: int | None = None) -> bool:
        """PENDING/FLUSHED -> COMMIT_CONFIRMED after the store commit succeeds."""
        return self._transition(event_uuid, STATE_COMMIT_CONFIRMED, record_seq=record_seq)

    def abort_event(self, event_uuid: str) -> bool:
        """PENDING/COMMIT_CONFIRMED/FLUSHED -> ABORTED tombstone for a failed commit."""
        return self._transition(event_uuid, STATE_ABORTED)

    # -- gap markers ---------------------------------------------------------

    def _read_gap_drop_counts(self) -> tuple[int, int] | None:
        """``(pending_drops, dropped_total)`` or ``None`` when nothing is pending."""
        try:
            with self._lock:
                pending = int(self._meta_get("gap_drops_pending") or "0")
                if pending <= 0:
                    return None
                return pending, int(self._meta_get("dropped_total") or "0")
        except sqlite3.Error:
            return None

    def flush_pending_gap_marker(self, *, org_id: str = "") -> str | None:
        """Materialize one coalesced ``gap.marker`` event for capacity drops.

        Bypasses the capacity bound — the marker IS the reconciliation
        signal and must get through. Returns ``event_uuid`` or ``None`` when
        no drops are pending / the write fails.
        """
        if self._closed:
            return None
        counts = self._read_gap_drop_counts()
        if counts is None:
            return None
        pending, dropped_total = counts
        event_uuid = self.append(
            _KIND_GAP_MARKER,
            org_id=org_id,
            payload={
                "reason": "egress_buffer_full",
                "dropped_since_last_marker": pending,
                "dropped_total": dropped_total,
            },
            occurred_at=_utcnow(),
            state=STATE_COMMIT_CONFIRMED,
        )
        if event_uuid is None:
            # Marker write failed — restore the pending count so a later
            # flush attempt can still reconcile the drops.
            with contextlib.suppress(sqlite3.Error), self._lock:
                self._meta_incr("gap_drops_pending", pending)
            return None
        with contextlib.suppress(sqlite3.Error), self._lock:
            self._meta_set("gap_drops_pending", "0")
        return event_uuid

    # -- flusher claim / ack (fencing) --------------------------------------

    def claim_batch(
        self,
        worker_id: str,
        fencing_token: int,
        *,
        limit: int = 500,
        lease_seconds: float = 60.0,
    ) -> list[EgressEvent]:
        """Atomically lease up to ``limit`` deliverable rows for ``worker_id``.

        Rows are claimable when unflushed and their prior claim lease has
        expired (or was never claimed). ``fencing_token`` must be unique per
        claim epoch; ``ack_batch``/``release_batch`` reject stale tokens.
        """
        if self._closed:
            return []
        now = time.time()
        lease_until = now + max(0.0, float(lease_seconds))
        try:
            with self._lock:
                self._conn.execute("BEGIN IMMEDIATE")
                try:
                    rows = self._conn.execute(
                        f"""
                        SELECT * FROM egress_events
                        WHERE state IN ('{STATE_PENDING}', '{STATE_COMMIT_CONFIRMED}', '{STATE_ABORTED}')
                          AND (claim_expires_at IS NULL OR claim_expires_at < ?)
                        ORDER BY seq ASC
                        LIMIT ?
                        """,
                        (now, int(limit)),
                    ).fetchall()
                    for row in rows:
                        self._conn.execute(
                            """
                            UPDATE egress_events
                            SET claim_owner = ?, fencing_token = ?,
                                claim_expires_at = ?, attempts = attempts + 1
                            WHERE seq = ?
                            """,
                            (worker_id, int(fencing_token), lease_until, int(row["seq"])),
                        )
                    self._conn.execute("COMMIT")
                except Exception:
                    self._conn.execute("ROLLBACK")
                    raise
            return [self._row_to_event(r) for r in rows]
        except sqlite3.Error:
            return []

    def ack_batch(self, worker_id: str, fencing_token: int, event_uuids: list[str]) -> int:
        """Mark claimed rows FLUSHED — only while the fencing token is current."""
        if self._closed or not event_uuids:
            return 0
        acked = self._claim_scoped_update(
            worker_id,
            fencing_token,
            event_uuids,
            "UPDATE egress_events SET state = ?, flushed_at = ?, claim_owner = NULL, "
            "claim_expires_at = NULL WHERE event_uuid = ?",
            (STATE_FLUSHED, _utcnow()),
        )
        if acked:
            with contextlib.suppress(sqlite3.Error):
                self._meta_incr("flushed_total", acked)
        return acked

    def release_batch(self, worker_id: str, fencing_token: int, event_uuids: list[str]) -> int:
        """Release claimed rows back to the pool after a failed flush attempt."""
        if self._closed or not event_uuids:
            return 0
        return self._claim_scoped_update(
            worker_id,
            fencing_token,
            event_uuids,
            "UPDATE egress_events SET claim_owner = NULL, claim_expires_at = NULL WHERE event_uuid = ?",
            (),
        )

    def _claim_scoped_update(
        self,
        worker_id: str,
        fencing_token: int,
        event_uuids: list[str],
        update_sql: str,
        update_params: tuple[Any, ...],
    ) -> int:
        """Apply ``update_sql`` only to rows still claimed by this fencing token."""
        total = 0
        try:
            with self._lock:
                for uuid_ in event_uuids:
                    cur = self._conn.execute(
                        f"{update_sql} AND claim_owner = ? AND fencing_token = ? "
                        "AND state != 'FLUSHED'",
                        (*update_params, uuid_, worker_id, int(fencing_token)),
                    )
                    total += cur.rowcount
            return total
        except sqlite3.Error:
            return 0

    # -- reconcile -----------------------------------------------------------

    def reconcile_pending(
        self,
        record_lookup: _RecordLookup,
        *,
        min_age_seconds: float = 0.0,
        limit: int = 1000,
    ) -> dict[str, int]:
        """Resolve crash-orphaned PENDING rows against the record store.

        ``record_lookup(org_id, idempotency_key)`` returns the stored record
        (or ``None``). A ``COMMITTED`` record means the commit landed →
        promote to COMMIT_CONFIRMED with its ``record_seq``; a missing or
        still-``IN_FLIGHT`` record means the commit never completed →
        ABORTED tombstone. Rows without an ``idempotency_key`` or younger
        than ``min_age_seconds`` are left for the plane's bounded-timeout
        quarantine.
        """
        counts = {"confirmed": 0, "aborted": 0, "skipped": 0}
        if self._closed:
            return counts
        cutoff = time.time() - max(0.0, float(min_age_seconds))
        try:
            with self._lock:
                rows = self._conn.execute(
                    """
                    SELECT event_uuid, org_id, idempotency_key, created_at
                    FROM egress_events
                    WHERE state = ? AND idempotency_key IS NOT NULL
                    ORDER BY seq ASC LIMIT ?
                    """,
                    (STATE_PENDING, int(limit)),
                ).fetchall()
        except sqlite3.Error:
            return counts
        for row in rows:
            if self._row_too_fresh(row["created_at"], cutoff):
                counts["skipped"] += 1
                continue
            counts[self._resolve_pending_row(row, record_lookup)] += 1
        return counts

    def _resolve_pending_row(self, row: sqlite3.Row, record_lookup: _RecordLookup) -> str:
        """Classify one orphaned PENDING row: confirmed | aborted | skipped."""
        try:
            record = record_lookup(str(row["org_id"]), str(row["idempotency_key"]))
        except Exception:
            return "skipped"
        if record is not None and getattr(record, "status", None) == "COMMITTED":
            seq = getattr(record, "record_seq", None)
            return "confirmed" if self.confirm_commit(str(row["event_uuid"]), record_seq=seq) else "skipped"
        return "aborted" if self.abort_event(str(row["event_uuid"])) else "skipped"

    @staticmethod
    def _row_too_fresh(created_at: str, cutoff_epoch: float) -> bool:
        try:
            ts = datetime.fromisoformat(created_at).timestamp()
        except ValueError:
            return False
        return ts > cutoff_epoch

    # -- inspection ----------------------------------------------------------

    def depth(self) -> int:
        """Unflushed (deliverable) row count — the buffer-depth metric."""
        try:
            return self._unflushed_depth()
        except sqlite3.Error:
            return 0

    def stats(self) -> dict[str, int]:
        """Counters for metrics/diagnostics surfaces."""
        out = {
            "depth": self.depth(),
            "max_pending": self._max_pending,
            "dropped_total": 0,
            "append_lost_total": 0,
            "flushed_total": 0,
            "gap_drops_pending": 0,
        }
        for key in ("dropped_total", "append_lost_total", "flushed_total", "gap_drops_pending"):
            with contextlib.suppress(sqlite3.Error):
                out[key] = int(self._meta_get(key) or "0")
        return out

    @staticmethod
    def _row_to_event(row: sqlite3.Row) -> EgressEvent:
        try:
            payload = json.loads(str(row["payload_json"]))
        except (ValueError, TypeError):
            payload = {}
        return EgressEvent(
            seq=int(row["seq"]),
            event_uuid=str(row["event_uuid"]),
            schema_version=str(row["schema_version"]),
            kind=str(row["kind"]),
            state=str(row["state"]),
            org_id=str(row["org_id"]),
            cluster_instance_id=str(row["cluster_instance_id"]),
            cluster_id=str(row["cluster_id"]) if row["cluster_id"] is not None else "default",
            idempotency_key=(str(row["idempotency_key"]) if row["idempotency_key"] is not None else None),
            record_seq=(int(row["record_seq"]) if row["record_seq"] is not None else None),
            occurred_at=str(row["occurred_at"]),
            payload=payload if isinstance(payload, dict) else {},
            claim_owner=(str(row["claim_owner"]) if row["claim_owner"] is not None else None),
            fencing_token=int(row["fencing_token"] or 0),
            claim_expires_at=(float(row["claim_expires_at"]) if row["claim_expires_at"] is not None else None),
            attempts=int(row["attempts"] or 0),
            flushed_at=(str(row["flushed_at"]) if row["flushed_at"] is not None else None),
            created_at=str(row["created_at"]),
        )


@dataclass(slots=True)
class FlushResult:
    """Outcome of one ``EgressClient.flush_once`` attempt."""

    claimed: int = 0
    acked: int = 0
    released: int = 0
    status_code: int | None = None
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.error is None and self.released == 0 and self.claimed == self.acked


# Transport: (endpoint_url, payload_dict) -> (http_status, body_text)
EgressTransport = Callable[[str, dict[str, Any]], "tuple[int, str]"]


def _default_transport(
    client: Any = None, *, headers: dict[str, str] | None = None
) -> EgressTransport:
    """httpx-backed POST transport; ``client`` may inject a shared session.

    ``headers`` are sent on every POST — this is how the client's configured
    credentials (e.g. a plane ingestion key) reach the wire. Custom
    transports own their wire and must apply auth themselves.
    """

    def _post(url: str, payload: dict[str, Any]) -> tuple[int, str]:
        owns = client is None
        http = client if client is not None else httpx.Client(timeout=10.0)
        try:
            resp = http.post(url, json=payload, headers=headers or {})
            return int(resp.status_code), resp.text[:512]
        finally:
            if owns:
                http.close()

    return _post


class EgressClient:
    """Background flusher: claims batches from an :class:`EgressQueue` and
    POSTs them to a plane ingestion endpoint.

    Never raises into the request path — callers run ``flush_once`` from a
    background worker/timer. Delivery is at-least-once; the plane dedupes on
    ``event_uuid``.
    """

    def __init__(
        self,
        queue: EgressQueue,
        endpoint: str,
        *,
        headers: dict[str, str] | None = None,
        batch_size: int = 500,
        worker_id: str | None = None,
        lease_seconds: float = 60.0,
        transport: EgressTransport | None = None,
    ) -> None:
        self.queue = queue
        self.endpoint = endpoint
        self.headers = dict(headers or {})
        self.batch_size = max(1, int(batch_size))
        self.worker_id = worker_id or f"egress-{socket.gethostname()}-{os.getpid()}-{uuid.uuid4().hex[:6]}"
        self.lease_seconds = float(lease_seconds)
        self._transport = transport or _default_transport(headers=self.headers)
        # Fencing tokens are monotonic per process; wall-clock seed keeps them
        # unique across restarts sharing the same sidecar file.
        self._fence_counter = itertools.count(int(time.time() * 1000) + (os.getpid() << 20))

    def _next_fence(self) -> int:
        return next(self._fence_counter)

    def flush_once(self) -> FlushResult:
        """Claim one batch, POST it, ack on 2xx / release otherwise."""
        # Materialize coalesced gap markers first so reconciliation signals
        # flow even while the record-event buffer is saturated.
        self.queue.flush_pending_gap_marker(org_id="")
        fence = self._next_fence()
        events = self.queue.claim_batch(
            self.worker_id, fence, limit=self.batch_size, lease_seconds=self.lease_seconds
        )
        if not events:
            return FlushResult()
        payload = {
            "schema_version": EGRESS_SCHEMA_VERSION,
            "cluster_instance_id": self.queue.instance_id,
            "batch_id": uuid.uuid4().hex,
            "events": [e.to_wire() for e in events],
        }
        uuids = [e.event_uuid for e in events]
        try:
            status, _body = self._transport(self.endpoint, payload)
        except Exception as exc:  # transport failure — release for retry
            released = self.queue.release_batch(self.worker_id, fence, uuids)
            return FlushResult(claimed=len(events), released=released, error=str(exc)[:256])
        if 200 <= status < 300:
            acked = self.queue.ack_batch(self.worker_id, fence, uuids)
            return FlushResult(claimed=len(events), acked=acked, status_code=status)
        released = self.queue.release_batch(self.worker_id, fence, uuids)
        return FlushResult(claimed=len(events), released=released, status_code=status)

    def flush_all(self, *, max_rounds: int = 100) -> FlushResult:
        """Drain the queue in batches; aggregates per-round results.

        Stops on transport error, on an empty claim, and on a zero-progress
        round (rows claimed but none acked — e.g. a persistent non-2xx like a
        rejected ingestion key, where retrying the remaining rounds could
        never make progress).
        """
        total = FlushResult()
        for _ in range(max_rounds):
            res = self.flush_once()
            total.claimed += res.claimed
            total.acked += res.acked
            total.released += res.released
            total.status_code = res.status_code
            if res.error is not None:
                total.error = res.error
                break
            if res.claimed == 0 or (res.claimed > 0 and res.acked == 0):
                break
        return total


__all__ = [
    "EGRESS_DB_FILENAME",
    "EGRESS_MAX_PENDING_DEFAULT",
    "EGRESS_SCHEMA_VERSION",
    "STATE_ABORTED",
    "STATE_COMMIT_CONFIRMED",
    "STATE_FLUSHED",
    "STATE_PENDING",
    "EgressClient",
    "EgressEvent",
    "EgressQueue",
    "EgressTransport",
    "FlushResult",
]
