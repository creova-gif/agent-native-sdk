from __future__ import annotations

import base64
import hashlib
import json
import sqlite3
import threading
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, Final, Literal, ParamSpec, TypeVar

from agent_native_sdk.models import normalize_org_id

_P = ParamSpec("_P")
_R = TypeVar("_R")

RecordStatus = Literal["IN_FLIGHT", "COMMITTED"]
ReservationState = Literal[
    "RESERVED",
    "REPLAY",
    "CONFLICT_PAYLOAD",
    "CONFLICT_ROLLED_BACK",
    "CONFLICT_IN_FLIGHT",
    "DRY_RUN_MISSING",
]

_CREATE_RECORDS_SQL_TEMPLATE: Final[str] = """
CREATE TABLE {clause} {table_name} (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    org_id TEXT NOT NULL DEFAULT 'default',
    idempotency_key TEXT NOT NULL,
    transaction_id TEXT,
    action_name TEXT NOT NULL,
    method TEXT NOT NULL,
    path TEXT NOT NULL,
    request_fingerprint TEXT NOT NULL,
    request_payload_json TEXT NOT NULL,
    pre_state_snapshot_json TEXT NOT NULL,
    status_code INTEGER NOT NULL,
    response_body_json TEXT NOT NULL,
    response_media_type TEXT NOT NULL DEFAULT 'application/json',
    response_headers_json TEXT NOT NULL DEFAULT '[]',
    response_raw_b64 TEXT,
    rolled_back INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'COMMITTED',
    expires_at REAL,
    lease_token TEXT,
    created_at REAL NOT NULL,
    UNIQUE(org_id, idempotency_key)
)
"""

_RECORD_SELECT_SQL: Final[str] = """
SELECT
    org_id,
    idempotency_key,
    transaction_id,
    action_name,
    method,
    path,
    request_fingerprint,
    request_payload_json,
    pre_state_snapshot_json,
    status_code,
    response_body_json,
    response_media_type,
    response_headers_json,
    response_raw_b64,
    rolled_back,
    status,
    expires_at,
    lease_token,
    created_at
FROM agent_idempotency_records
"""


@dataclass(slots=True)
class StoredIdempotencyRecord:
    """Persisted record for an idempotent agent mutation and its rollback state."""

    idempotency_key: str
    transaction_id: str | None
    action_name: str
    method: str
    path: str
    request_fingerprint: str
    request_payload: dict[str, Any]
    pre_state_snapshot: dict[str, Any]
    status_code: int
    response_body: Any
    rolled_back: bool
    created_at: float
    org_id: str = "default"
    status: RecordStatus = "COMMITTED"
    expires_at: float | None = None
    lease_token: str | None = None
    response_media_type: str = "application/json"
    response_headers: list[tuple[str, str]] = field(default_factory=list)
    response_raw_bytes: bytes | None = None


@dataclass(slots=True)
class ReservationOutcome:
    """Atomic execution reservation result for idempotency and dry-run gating."""

    state: ReservationState
    lease_token: str | None = None
    record: StoredIdempotencyRecord | None = None
    claimed_dry_run_expiry: float | None = None


def compute_request_fingerprint(
    method: str,
    path: str,
    payload: dict[str, Any],
    org_id: str = "default",
) -> str:
    org = normalize_org_id(org_id)
    canonical = json.dumps(
        {
            "org_id": org,
            "method": method.upper(),
            "path": path,
            "payload": payload,
        },
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _opt_str(value: Any) -> str | None:
    return None if value is None else str(value)


def _opt_float(value: Any) -> float | None:
    return None if value is None else float(value)


def _parse_status(value: Any) -> RecordStatus:
    return "IN_FLIGHT" if str(value) == "IN_FLIGHT" else "COMMITTED"


def _encode_headers(headers: list[tuple[str, str]] | None) -> str:
    if not headers:
        return "[]"
    return json.dumps([[k, v] for k, v in headers], separators=(",", ":"))


def _decode_headers(raw_json: str) -> list[tuple[str, str]]:
    parsed: list[list[str]] = json.loads(raw_json)
    return [(str(pair[0]), str(pair[1])) for pair in parsed]


def _encode_raw_bytes(raw: bytes | None) -> str | None:
    return None if raw is None else base64.b64encode(raw).decode("ascii")


def _decode_raw_bytes(raw_b64: Any) -> bytes | None:
    return None if raw_b64 is None else base64.b64decode(str(raw_b64))


def _is_active_in_flight(record: StoredIdempotencyRecord, now: float) -> bool:
    if record.expires_at is None:
        return False
    return record.expires_at > now


def _evaluate_existing_record(
    existing: StoredIdempotencyRecord,
    request_fingerprint: str,
    now: float,
) -> ReservationOutcome | None:
    if existing.rolled_back:
        return ReservationOutcome(state="CONFLICT_ROLLED_BACK", record=existing)
    if existing.status == "IN_FLIGHT":
        return ReservationOutcome(state="CONFLICT_IN_FLIGHT", record=existing) if _is_active_in_flight(existing, now) else None
    if existing.request_fingerprint != request_fingerprint:
        return ReservationOutcome(state="CONFLICT_PAYLOAD", record=existing)
    return ReservationOutcome(state="REPLAY", record=existing)


class SQLiteIdempotencyStore:
    """Thread-safe SQLite store for tenant-scoped idempotency, dry-run approvals, and LIFO rollbacks."""

    def __init__(
        self,
        db_path: str = ":memory:",
        *,
        dry_run_ttl_seconds: float = 900.0,
        in_flight_ttl_seconds: float = 60.0,
    ) -> None:
        self._db_path = db_path
        self._dry_run_ttl = dry_run_ttl_seconds
        self._in_flight_ttl = in_flight_ttl_seconds
        self._last_prune_mono: float = 0.0
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(db_path, check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._configure_pragmas()
        self._init_schema()

    def _configure_pragmas(self) -> None:
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.execute("PRAGMA busy_timeout=1000")

    def _run_write_tx(self, fn: Callable[_P, _R], *args: _P.args, **kwargs: _P.kwargs) -> _R:
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                result = fn(*args, **kwargs)
                self._conn.execute("COMMIT")
                return result
            except Exception:
                if self._conn.in_transaction:
                    self._conn.execute("ROLLBACK")
                raise

    def _init_schema(self) -> None:
        self._run_write_tx(self._init_schema_tx)

    def _init_schema_tx(self) -> None:
        version_row = self._conn.execute("PRAGMA user_version").fetchone()
        user_version = int(version_row[0]) if version_row is not None else 0
        if self._needs_v2_rebuild(user_version):
            self._rebuild_legacy_records_table()
        else:
            ddl = _CREATE_RECORDS_SQL_TEMPLATE.format(clause="IF NOT EXISTS", table_name="agent_idempotency_records")
            self._conn.execute(ddl)
        self._create_supporting_schema()
        self._conn.execute("PRAGMA user_version = 2")

    def _needs_v2_rebuild(self, user_version: int) -> bool:
        if user_version >= 2:
            return False
        row = self._conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'agent_idempotency_records'"
        ).fetchone()
        return row is not None

    def _rebuild_legacy_records_table(self) -> None:
        self._conn.execute("DROP TABLE IF EXISTS agent_idempotency_records_v2")
        ddl = _CREATE_RECORDS_SQL_TEMPLATE.format(clause="", table_name="agent_idempotency_records_v2")
        self._conn.execute(ddl)
        cols = {str(r["name"]) for r in self._conn.execute("PRAGMA table_info(agent_idempotency_records)").fetchall()}
        org_expr = "org_id" if "org_id" in cols else "'default'"
        self._conn.execute(
            f"""
            INSERT INTO agent_idempotency_records_v2 (
                seq, org_id, idempotency_key, transaction_id, action_name, method, path,
                request_fingerprint, request_payload_json, pre_state_snapshot_json,
                status_code, response_body_json, rolled_back, status, created_at
            )
            SELECT
                seq, {org_expr}, idempotency_key, transaction_id, action_name, method, path,
                request_fingerprint, request_payload_json, pre_state_snapshot_json,
                status_code, response_body_json, rolled_back, 'COMMITTED', created_at
            FROM agent_idempotency_records
            """
        )
        self._conn.execute("DROP TABLE agent_idempotency_records")
        self._conn.execute("ALTER TABLE agent_idempotency_records_v2 RENAME TO agent_idempotency_records")

    def _create_supporting_schema(self) -> None:
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS agent_dry_run_approvals (
                org_id TEXT NOT NULL,
                request_fingerprint TEXT NOT NULL,
                expires_at REAL NOT NULL,
                created_at REAL NOT NULL,
                PRIMARY KEY (org_id, request_fingerprint)
            )
            """
        )
        self._conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_agent_org_tx_seq
            ON agent_idempotency_records(org_id, status, rolled_back, transaction_id, seq DESC)
            """
        )
        self._conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_dry_run_expires
            ON agent_dry_run_approvals(expires_at)
            """
        )

    def _maybe_prune_expired(self, now: float) -> None:
        mono = time.monotonic()
        if mono - self._last_prune_mono < 60.0:
            return
        self._last_prune_mono = mono
        self._conn.execute("DELETE FROM agent_dry_run_approvals WHERE expires_at <= ?", (now,))
        self._conn.execute(
            "DELETE FROM agent_idempotency_records WHERE status = 'IN_FLIGHT' AND expires_at IS NOT NULL AND expires_at <= ?",
            (now,),
        )

    def _fetch_records(self, where_sql: str, params: tuple[Any, ...]) -> list[StoredIdempotencyRecord]:
        cursor = self._conn.execute(f"{_RECORD_SELECT_SQL} {where_sql}", params)
        return [self._row_to_record(row) for row in cursor.fetchall()]

    def _get_unlocked(self, org: str, idempotency_key: str) -> StoredIdempotencyRecord | None:
        records = self._fetch_records("WHERE org_id = ? AND idempotency_key = ?", (org, idempotency_key))
        return records[0] if records else None

    def save_dry_run_approval(self, request_fingerprint: str, org_id: str = "default") -> float:
        org = normalize_org_id(org_id)
        return self._run_write_tx(self._save_dry_run_approval_tx, org, request_fingerprint)

    def _save_dry_run_approval_tx(self, org: str, request_fingerprint: str) -> float:
        now = time.time()
        expires_at = now + self._dry_run_ttl
        self._conn.execute(
            """
            INSERT INTO agent_dry_run_approvals (org_id, request_fingerprint, expires_at, created_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(org_id, request_fingerprint) DO UPDATE SET
                expires_at = excluded.expires_at,
                created_at = excluded.created_at
            """,
            (org, request_fingerprint, expires_at, now),
        )
        self._maybe_prune_expired(now)
        return expires_at

    def has_dry_run_approval(self, request_fingerprint: str, org_id: str = "default") -> bool:
        org = normalize_org_id(org_id)
        now = time.time()
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM agent_dry_run_approvals WHERE org_id = ? AND request_fingerprint = ? AND expires_at > ?",
                (org, request_fingerprint, now),
            ).fetchone()
            return row is not None

    def consume_dry_run_approval(self, request_fingerprint: str, org_id: str = "default") -> float | None:
        org = normalize_org_id(org_id)
        return self._run_write_tx(self._consume_dry_run_unlocked, org, request_fingerprint, time.time())

    def _consume_dry_run_unlocked(self, org: str, request_fingerprint: str, now: float) -> float | None:
        row = self._conn.execute(
            "SELECT expires_at FROM agent_dry_run_approvals WHERE org_id = ? AND request_fingerprint = ?",
            (org, request_fingerprint),
        ).fetchone()
        if row is None:
            return None
        self._conn.execute(
            "DELETE FROM agent_dry_run_approvals WHERE org_id = ? AND request_fingerprint = ?",
            (org, request_fingerprint),
        )
        expires_at = float(row["expires_at"])
        return expires_at if expires_at > now else None

    def restore_dry_run_approval(
        self,
        request_fingerprint: str,
        expires_at: float,
        org_id: str = "default",
    ) -> None:
        org = normalize_org_id(org_id)
        self._run_write_tx(self._restore_dry_run_unlocked, org, request_fingerprint, expires_at, time.time())

    def _restore_dry_run_unlocked(
        self,
        org: str,
        request_fingerprint: str,
        expires_at: float,
        now: float,
    ) -> None:
        if expires_at <= now:
            return
        self._conn.execute(
            """
            INSERT OR IGNORE INTO agent_dry_run_approvals (org_id, request_fingerprint, expires_at, created_at)
            VALUES (?, ?, ?, ?)
            """,
            (org, request_fingerprint, expires_at, now),
        )

    def reserve_execution(
        self,
        *,
        org_id: str = "default",
        idempotency_key: str | None,
        transaction_id: str | None,
        action_name: str,
        method: str,
        path: str,
        request_fingerprint: str,
        request_payload: dict[str, Any],
        require_dry_run: bool,
    ) -> ReservationOutcome:
        org = normalize_org_id(org_id)
        return self._run_write_tx(
            self._reserve_execution_tx,
            org,
            idempotency_key,
            transaction_id,
            action_name,
            method,
            path,
            request_fingerprint,
            request_payload,
            require_dry_run,
        )

    def _reserve_execution_tx(
        self,
        org: str,
        idempotency_key: str | None,
        transaction_id: str | None,
        action_name: str,
        method: str,
        path: str,
        request_fingerprint: str,
        request_payload: dict[str, Any],
        require_dry_run: bool,
    ) -> ReservationOutcome:
        now = time.time()
        existing_outcome = self._check_existing_for_reserve(org, idempotency_key, request_fingerprint, now)
        if existing_outcome is not None:
            return existing_outcome
        claimed_exp, missing_dry_run = self._claim_dry_run_for_reserve(org, request_fingerprint, now, require_dry_run)
        if missing_dry_run:
            return ReservationOutcome(state="DRY_RUN_MISSING")
        if idempotency_key is None:
            return ReservationOutcome(state="RESERVED", lease_token=None, claimed_dry_run_expiry=claimed_exp)
        token = self._upsert_in_flight_unlocked(
            org, idempotency_key, transaction_id, action_name, method, path, request_fingerprint, request_payload, now
        )
        return ReservationOutcome(state="RESERVED", lease_token=token, claimed_dry_run_expiry=claimed_exp)

    def _check_existing_for_reserve(
        self,
        org: str,
        idempotency_key: str | None,
        request_fingerprint: str,
        now: float,
    ) -> ReservationOutcome | None:
        if not idempotency_key:
            return None
        existing = self._get_unlocked(org, idempotency_key)
        if existing is None:
            return None
        return _evaluate_existing_record(existing, request_fingerprint, now)

    def _claim_dry_run_for_reserve(
        self,
        org: str,
        request_fingerprint: str,
        now: float,
        require_dry_run: bool,
    ) -> tuple[float | None, bool]:
        if not require_dry_run:
            return None, False
        claimed_exp = self._consume_dry_run_unlocked(org, request_fingerprint, now)
        return claimed_exp, claimed_exp is None

    def _upsert_in_flight_unlocked(
        self,
        org: str,
        idempotency_key: str,
        transaction_id: str | None,
        action_name: str,
        method: str,
        path: str,
        request_fingerprint: str,
        request_payload: dict[str, Any],
        now: float,
    ) -> str:
        token = uuid.uuid4().hex
        expires_at = now + self._in_flight_ttl
        payload_json = json.dumps(request_payload, sort_keys=True, default=str)
        self._conn.execute(
            """
            INSERT INTO agent_idempotency_records (
                org_id, idempotency_key, transaction_id, action_name, method, path,
                request_fingerprint, request_payload_json, pre_state_snapshot_json,
                status_code, response_body_json, response_media_type, response_headers_json,
                response_raw_b64, rolled_back, status, expires_at, lease_token, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, '{}', 0, '{}', 'application/json', '[]', NULL, 0, 'IN_FLIGHT', ?, ?, ?)
            ON CONFLICT(org_id, idempotency_key) DO UPDATE SET
                transaction_id = excluded.transaction_id,
                action_name = excluded.action_name,
                method = excluded.method,
                path = excluded.path,
                request_fingerprint = excluded.request_fingerprint,
                request_payload_json = excluded.request_payload_json,
                pre_state_snapshot_json = '{}',
                status_code = 0,
                response_body_json = '{}',
                response_media_type = 'application/json',
                response_headers_json = '[]',
                response_raw_b64 = NULL,
                rolled_back = 0,
                status = 'IN_FLIGHT',
                expires_at = excluded.expires_at,
                lease_token = excluded.lease_token,
                created_at = excluded.created_at
            """,
            (
                org,
                idempotency_key,
                transaction_id,
                action_name,
                method.upper(),
                path,
                request_fingerprint,
                payload_json,
                expires_at,
                token,
                now,
            ),
        )
        return token

    def commit_execution(
        self,
        *,
        org_id: str = "default",
        idempotency_key: str | None,
        lease_token: str | None,
        transaction_id: str | None,
        action_name: str,
        method: str,
        path: str,
        request_fingerprint: str,
        request_payload: dict[str, Any],
        pre_state_snapshot: dict[str, Any],
        status_code: int,
        response_body: Any,
        response_media_type: str = "application/json",
        response_headers: list[tuple[str, str]] | None = None,
        response_raw_bytes: bytes | None = None,
        consume_approval: bool = True,
    ) -> bool:
        org = normalize_org_id(org_id)
        return self._run_write_tx(
            self._commit_execution_tx,
            org,
            idempotency_key,
            lease_token,
            transaction_id,
            action_name,
            method,
            path,
            request_fingerprint,
            request_payload,
            pre_state_snapshot,
            status_code,
            response_body,
            response_media_type,
            response_headers,
            response_raw_bytes,
            consume_approval,
        )

    def _commit_execution_tx(
        self,
        org: str,
        idempotency_key: str | None,
        lease_token: str | None,
        transaction_id: str | None,
        action_name: str,
        method: str,
        path: str,
        request_fingerprint: str,
        request_payload: dict[str, Any],
        pre_state_snapshot: dict[str, Any],
        status_code: int,
        response_body: Any,
        response_media_type: str,
        response_headers: list[tuple[str, str]] | None,
        response_raw_bytes: bytes | None,
        consume_approval: bool,
    ) -> bool:
        now = time.time()
        if consume_approval:
            self._conn.execute(
                "DELETE FROM agent_dry_run_approvals WHERE org_id = ? AND request_fingerprint = ?",
                (org, request_fingerprint),
            )
        self._maybe_prune_expired(now)
        if idempotency_key is None:
            return True
        if lease_token is None:
            return False
        return self._update_leased_record_unlocked(
            org,
            idempotency_key,
            lease_token,
            transaction_id,
            action_name,
            method,
            path,
            request_fingerprint,
            request_payload,
            pre_state_snapshot,
            status_code,
            response_body,
            response_media_type,
            response_headers,
            response_raw_bytes,
        )

    def _update_leased_record_unlocked(
        self,
        org: str,
        idempotency_key: str,
        lease_token: str,
        transaction_id: str | None,
        action_name: str,
        method: str,
        path: str,
        request_fingerprint: str,
        request_payload: dict[str, Any],
        pre_state_snapshot: dict[str, Any],
        status_code: int,
        response_body: Any,
        response_media_type: str,
        response_headers: list[tuple[str, str]] | None,
        response_raw_bytes: bytes | None,
    ) -> bool:
        payload_json = json.dumps(request_payload, sort_keys=True, default=str)
        snapshot_json = json.dumps(pre_state_snapshot, sort_keys=True, default=str)
        response_json = json.dumps(response_body, sort_keys=True, default=str)
        headers_json = _encode_headers(response_headers)
        raw_b64 = _encode_raw_bytes(response_raw_bytes)
        cursor = self._conn.execute(
            """
            UPDATE agent_idempotency_records
            SET transaction_id=?,
                action_name=?,
                method=?,
                path=?,
                request_fingerprint=?,
                request_payload_json=?,
                pre_state_snapshot_json=?,
                status_code=?,
                response_body_json=?,
                response_media_type=?,
                response_headers_json=?,
                response_raw_b64=?,
                rolled_back=0,
                status='COMMITTED',
                expires_at=NULL
            WHERE org_id=? AND idempotency_key=? AND lease_token=?
            """,
            (
                transaction_id,
                action_name,
                method.upper(),
                path,
                request_fingerprint,
                payload_json,
                snapshot_json,
                status_code,
                response_json,
                response_media_type,
                headers_json,
                raw_b64,
                org,
                idempotency_key,
                lease_token,
            ),
        )
        return cursor.rowcount > 0

    def abort_execution(
        self,
        *,
        org_id: str = "default",
        idempotency_key: str | None,
        lease_token: str | None,
        request_fingerprint: str,
        claimed_dry_run_expiry: float | None,
    ) -> None:
        org = normalize_org_id(org_id)
        self._run_write_tx(
            self._abort_execution_tx,
            org,
            idempotency_key,
            lease_token,
            request_fingerprint,
            claimed_dry_run_expiry,
        )

    def _abort_execution_tx(
        self,
        org: str,
        idempotency_key: str | None,
        lease_token: str | None,
        request_fingerprint: str,
        claimed_dry_run_expiry: float | None,
    ) -> None:
        self._delete_in_flight_unlocked(org, idempotency_key, lease_token)
        if claimed_dry_run_expiry is not None:
            self._restore_dry_run_unlocked(org, request_fingerprint, claimed_dry_run_expiry, time.time())

    def _delete_in_flight_unlocked(
        self,
        org: str,
        idempotency_key: str | None,
        lease_token: str | None,
    ) -> None:
        if not idempotency_key or not lease_token:
            return
        self._conn.execute(
            """
            DELETE FROM agent_idempotency_records
            WHERE org_id = ? AND idempotency_key = ? AND lease_token = ? AND status = 'IN_FLIGHT'
            """,
            (org, idempotency_key, lease_token),
        )

    def get(self, idempotency_key: str, org_id: str = "default") -> StoredIdempotencyRecord | None:
        org = normalize_org_id(org_id)
        with self._lock:
            return self._get_unlocked(org, idempotency_key)

    def get_transaction_records(
        self,
        transaction_id: str,
        org_id: str = "default",
    ) -> list[StoredIdempotencyRecord]:
        org = normalize_org_id(org_id)
        with self._lock:
            return self._fetch_records(
                "WHERE org_id = ? AND status = 'COMMITTED' AND rolled_back = 0 AND transaction_id = ? ORDER BY seq DESC",
                (org, transaction_id),
            )

    def list_active_records_lifo(self, org_id: str = "default") -> list[StoredIdempotencyRecord]:
        org = normalize_org_id(org_id)
        with self._lock:
            return self._fetch_records(
                "WHERE org_id = ? AND status = 'COMMITTED' AND rolled_back = 0 ORDER BY seq DESC",
                (org,),
            )

    def list_recent_records(
        self,
        org_id: str = "default",
        limit: int = 50,
    ) -> list[StoredIdempotencyRecord]:
        org = normalize_org_id(org_id)
        clamped_limit = max(1, min(limit, 200))
        with self._lock:
            return self._fetch_records(
                "WHERE org_id = ? ORDER BY seq DESC LIMIT ?",
                (org, clamped_limit),
            )

    @staticmethod
    def _row_to_approval(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "org_id": str(row["org_id"]),
            "request_fingerprint": str(row["request_fingerprint"]),
            "expires_at": float(row["expires_at"]),
            "created_at": float(row["created_at"]),
        }

    def list_active_approvals(self, org_id: str = "default") -> list[dict[str, Any]]:
        org = normalize_org_id(org_id)
        now = time.time()
        with self._lock:
            cursor = self._conn.execute(
                """
                SELECT org_id, request_fingerprint, expires_at, created_at
                FROM agent_dry_run_approvals
                WHERE org_id = ? AND expires_at > ?
                ORDER BY created_at DESC
                LIMIT 100
                """,
                (org, now),
            )
            return [self._row_to_approval(row) for row in cursor.fetchall()]

    def save(
        self,
        *,
        org_id: str = "default",
        idempotency_key: str,
        transaction_id: str | None,
        action_name: str,
        method: str,
        path: str,
        request_fingerprint: str,
        request_payload: dict[str, Any],
        pre_state_snapshot: dict[str, Any],
        status_code: int,
        response_body: Any,
        response_media_type: str = "application/json",
        response_headers: list[tuple[str, str]] | None = None,
        response_raw_bytes: bytes | None = None,
    ) -> StoredIdempotencyRecord:
        org = normalize_org_id(org_id)
        return self._run_write_tx(
            self._save_tx,
            org,
            idempotency_key,
            transaction_id,
            action_name,
            method,
            path,
            request_fingerprint,
            request_payload,
            pre_state_snapshot,
            status_code,
            response_body,
            response_media_type,
            response_headers,
            response_raw_bytes,
        )

    def _save_tx(
        self,
        org: str,
        idempotency_key: str,
        transaction_id: str | None,
        action_name: str,
        method: str,
        path: str,
        request_fingerprint: str,
        request_payload: dict[str, Any],
        pre_state_snapshot: dict[str, Any],
        status_code: int,
        response_body: Any,
        response_media_type: str,
        response_headers: list[tuple[str, str]] | None,
        response_raw_bytes: bytes | None,
    ) -> StoredIdempotencyRecord:
        now = time.time()
        upper_method = method.upper()
        headers_list = list(response_headers) if response_headers else []
        self._conn.execute(
            """
            INSERT INTO agent_idempotency_records (
                org_id, idempotency_key, transaction_id, action_name, method, path,
                request_fingerprint, request_payload_json, pre_state_snapshot_json,
                status_code, response_body_json, response_media_type, response_headers_json,
                response_raw_b64, rolled_back, status, expires_at, lease_token, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 'COMMITTED', NULL, NULL, ?)
            ON CONFLICT(org_id, idempotency_key) DO UPDATE SET
                transaction_id = excluded.transaction_id,
                action_name = excluded.action_name,
                method = excluded.method,
                path = excluded.path,
                request_fingerprint = excluded.request_fingerprint,
                request_payload_json = excluded.request_payload_json,
                pre_state_snapshot_json = excluded.pre_state_snapshot_json,
                status_code = excluded.status_code,
                response_body_json = excluded.response_body_json,
                response_media_type = excluded.response_media_type,
                response_headers_json = excluded.response_headers_json,
                response_raw_b64 = excluded.response_raw_b64,
                rolled_back = 0,
                status = 'COMMITTED',
                expires_at = NULL,
                lease_token = NULL,
                created_at = excluded.created_at
            """,
            (
                org,
                idempotency_key,
                transaction_id,
                action_name,
                upper_method,
                path,
                request_fingerprint,
                json.dumps(request_payload, sort_keys=True, default=str),
                json.dumps(pre_state_snapshot, sort_keys=True, default=str),
                status_code,
                json.dumps(response_body, sort_keys=True, default=str),
                response_media_type,
                _encode_headers(headers_list),
                _encode_raw_bytes(response_raw_bytes),
                now,
            ),
        )
        return StoredIdempotencyRecord(
            idempotency_key=idempotency_key,
            transaction_id=transaction_id,
            action_name=action_name,
            method=upper_method,
            path=path,
            request_fingerprint=request_fingerprint,
            request_payload=request_payload,
            pre_state_snapshot=pre_state_snapshot,
            status_code=status_code,
            response_body=response_body,
            rolled_back=False,
            created_at=now,
            org_id=org,
            status="COMMITTED",
            expires_at=None,
            lease_token=None,
            response_media_type=response_media_type,
            response_headers=headers_list,
            response_raw_bytes=response_raw_bytes,
        )

    def mark_rolled_back(self, idempotency_key: str, org_id: str = "default") -> None:
        org = normalize_org_id(org_id)
        self._run_write_tx(self._mark_rolled_back_tx, org, idempotency_key)

    def _mark_rolled_back_tx(self, org: str, idempotency_key: str) -> None:
        self._conn.execute(
            "UPDATE agent_idempotency_records SET rolled_back = 1 WHERE org_id = ? AND idempotency_key = ?",
            (org, idempotency_key),
        )

    def mark_rolled_back_batch(self, idempotency_keys: Sequence[str], org_id: str = "default") -> None:
        if not idempotency_keys:
            return
        org = normalize_org_id(org_id)
        self._run_write_tx(self._mark_rolled_back_batch_tx, org, list(idempotency_keys))

    def _mark_rolled_back_batch_tx(self, org: str, keys: list[str]) -> None:
        for offset in range(0, len(keys), 500):
            chunk = keys[offset : offset + 500]
            placeholders = ", ".join(["?"] * len(chunk))
            self._conn.execute(
                f"UPDATE agent_idempotency_records SET rolled_back = 1 WHERE org_id = ? AND idempotency_key IN ({placeholders})",
                (org, *chunk),
            )

    def clear(self) -> None:
        self._run_write_tx(self._clear_tx)

    def _clear_tx(self) -> None:
        self._conn.execute("DELETE FROM agent_idempotency_records")
        self._conn.execute("DELETE FROM agent_dry_run_approvals")

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    @staticmethod
    def _row_to_record(row: sqlite3.Row) -> StoredIdempotencyRecord:
        return StoredIdempotencyRecord(
            idempotency_key=str(row["idempotency_key"]),
            transaction_id=_opt_str(row["transaction_id"]),
            action_name=str(row["action_name"]),
            method=str(row["method"]),
            path=str(row["path"]),
            request_fingerprint=str(row["request_fingerprint"]),
            request_payload=dict(json.loads(str(row["request_payload_json"]))),
            pre_state_snapshot=dict(json.loads(str(row["pre_state_snapshot_json"]))),
            status_code=int(row["status_code"]),
            response_body=json.loads(str(row["response_body_json"])),
            rolled_back=bool(row["rolled_back"]),
            created_at=float(row["created_at"]),
            org_id=str(row["org_id"]),
            status=_parse_status(row["status"]),
            expires_at=_opt_float(row["expires_at"]),
            lease_token=_opt_str(row["lease_token"]),
            response_media_type=str(row["response_media_type"]),
            response_headers=_decode_headers(str(row["response_headers_json"])),
            response_raw_bytes=_decode_raw_bytes(row["response_raw_b64"]),
        )
