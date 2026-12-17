"""Distributed PostgreSQL and Redis idempotency stores using zero-dependency structural protocols."""

from __future__ import annotations

import json
import math
import threading
import time
import uuid
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from typing import Any, Final, Protocol, runtime_checkable

from agent_native_sdk.models import normalize_org_id
from agent_native_sdk.store import (
    RecordRangePage,
    ReservationOutcome,
    ReservationState,
    StoredIdempotencyRecord,
    _decode_headers,
    _decode_raw_bytes,
    _encode_headers,
    _encode_raw_bytes,
    _evaluate_existing_record,
    _opt_float,
    _opt_str,
    _parse_status,
    _resolve_restored_expiry,
)

_PG_RECORD_COLUMNS: Final[tuple[str, ...]] = (
    "seq",
    "org_id",
    "idempotency_key",
    "transaction_id",
    "action_name",
    "method",
    "path",
    "request_fingerprint",
    "request_payload_json",
    "pre_state_snapshot_json",
    "status_code",
    "response_body_json",
    "response_media_type",
    "response_headers_json",
    "response_raw_b64",
    "rolled_back",
    "status",
    "expires_at",
    "lease_token",
    "actor_sub",
    "actor_act",
    "rollback_claim_token",
    "rollback_claim_expires_at",
    "created_at",
)

_PG_CREATE_RECORDS_SQL: Final[str] = """
CREATE TABLE IF NOT EXISTS agent_idempotency_records (
    seq BIGSERIAL PRIMARY KEY,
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
    rolled_back BOOLEAN NOT NULL DEFAULT FALSE,
    status TEXT NOT NULL DEFAULT 'COMMITTED',
    expires_at DOUBLE PRECISION,
    lease_token TEXT,
    actor_sub TEXT,
    actor_act TEXT,
    rollback_claim_token TEXT,
    rollback_claim_expires_at DOUBLE PRECISION,
    created_at DOUBLE PRECISION NOT NULL,
    UNIQUE (org_id, idempotency_key)
)
"""

_PG_CREATE_APPROVALS_SQL: Final[str] = """
CREATE TABLE IF NOT EXISTS agent_dry_run_approvals (
    org_id TEXT NOT NULL,
    request_fingerprint TEXT NOT NULL,
    expires_at DOUBLE PRECISION NOT NULL,
    created_at DOUBLE PRECISION NOT NULL,
    PRIMARY KEY (org_id, request_fingerprint)
)
"""

_PG_RECORD_SELECT_SQL: Final[str] = """
SELECT
    seq,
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
    actor_sub,
    actor_act,
    rollback_claim_token,
    rollback_claim_expires_at,
    created_at
FROM agent_idempotency_records
"""

REDIS_INDEX_APPROVAL_LUA: Final[str] = """
redis.call("ZADD", KEYS[1], tonumber(ARGV[1]), ARGV[2])
redis.call("ZADD", KEYS[2], tonumber(ARGV[1]), ARGV[3])
return 1
"""

REDIS_CONSUME_APPROVAL_LUA: Final[str] = """
local raw_app = redis.call("GET", KEYS[1])
if not raw_app then
    return ""
end
redis.call("DEL", KEYS[1])
redis.call("ZREM", KEYS[2], ARGV[1])
local app = cjson.decode(raw_app)
if app.expires_at and tonumber(app.expires_at) > tonumber(ARGV[2]) then
    return tostring(app.expires_at)
end
return ""
"""

REDIS_RESERVE_LUA: Final[str] = """
local has_idem = ARGV[1] == "1"
local idem_key = ARGV[2]
local req_fp = ARGV[3]
local req_dry = ARGV[4] == "1"
local now = tonumber(ARGV[5])
local token = ARGV[6]
local inflight_json = ARGV[7]
local rec_ex = tonumber(ARGV[8])
local org = ARGV[9]

if has_idem then
    local raw_rec = redis.call("GET", KEYS[1])
    if raw_rec then
        local rec = cjson.decode(raw_rec)
        if rec.rolled_back then
            return {"CONFLICT_ROLLED_BACK", raw_rec, ""}
        end
        if rec.status == "IN_FLIGHT" then
            if rec.expires_at and tonumber(rec.expires_at) > now then
                return {"CONFLICT_IN_FLIGHT", raw_rec, ""}
            end
        elseif rec.request_fingerprint ~= req_fp then
            return {"CONFLICT_PAYLOAD", raw_rec, ""}
        else
            return {"REPLAY", raw_rec, ""}
        end
    end
end

local claimed_exp = ""
local raw_app = redis.call("GET", KEYS[2])
if raw_app then
    redis.call("DEL", KEYS[2])
    redis.call("ZREM", KEYS[5], req_fp)
    local app = cjson.decode(raw_app)
    if app.expires_at and tonumber(app.expires_at) > now then
        claimed_exp = tostring(app.expires_at)
    end
end

if req_dry and claimed_exp == "" then
    return {"DRY_RUN_MISSING", "", ""}
end

if not has_idem then
    return {"RESERVED", "", claimed_exp}
end

local existing_score = redis.call("ZSCORE", KEYS[4], idem_key)
local seq = existing_score and tonumber(existing_score) or redis.call("INCR", KEYS[3])
local inflight = cjson.decode(inflight_json)
inflight.record_seq = seq
redis.call("SET", KEYS[1], cjson.encode(inflight), "EX", rec_ex)
redis.call("ZADD", KEYS[4], seq, idem_key)
redis.call("ZADD", KEYS[6], now, org)
return {"RESERVED", token, claimed_exp}
"""

REDIS_COMMIT_LUA: Final[str] = """
if ARGV[3] == "1" and ARGV[4] ~= "" then
    redis.call("DEL", KEYS[2])
    redis.call("ZREM", KEYS[3], ARGV[4])
end
if ARGV[1] ~= "1" then
    return 1
end
if ARGV[2] == "" then
    return 0
end
local raw_rec = redis.call("GET", KEYS[1])
if not raw_rec then
    return 0
end
local rec = cjson.decode(raw_rec)
if rec.lease_token ~= ARGV[2] then
    return 0
end
local patch = cjson.decode(ARGV[5])
for k, v in pairs(patch) do
    rec[k] = v
end
rec["rolled_back"] = false
rec["status"] = "COMMITTED"
rec["expires_at"] = cjson.null
redis.call("SET", KEYS[1], cjson.encode(rec), "EX", tonumber(ARGV[6]))
return 1
"""

REDIS_ABORT_LUA: Final[str] = """
if ARGV[1] == "1" and ARGV[2] ~= "" then
    local raw_rec = redis.call("GET", KEYS[1])
    if raw_rec then
        local rec = cjson.decode(raw_rec)
        if rec.status == "IN_FLIGHT" and rec.lease_token == ARGV[2] then
            redis.call("DEL", KEYS[1])
            redis.call("ZREM", KEYS[2], ARGV[3])
        end
    end
end
if ARGV[4] == "1" then
    if redis.call("EXISTS", KEYS[3]) == 0 then
        redis.call("SET", KEYS[3], ARGV[5], "EX", tonumber(ARGV[6]))
        redis.call("ZADD", KEYS[4], tonumber(ARGV[7]), ARGV[8])
        redis.call("ZADD", KEYS[5], tonumber(ARGV[7]), ARGV[9])
    end
end
return 1
"""

REDIS_CLAIM_ROLLBACK_LUA: Final[str] = """
local cur = redis.call("GET", KEYS[1])
if cur and cur ~= ARGV[1] then
    local pttl = redis.call("PTTL", KEYS[1])
    if pttl > 0 then
        return 0
    end
end
redis.call("SET", KEYS[1], ARGV[1], "PX", tonumber(ARGV[2]))
return 1
"""

REDIS_FINALIZE_ROLLBACK_LUA: Final[str] = """
if redis.call("GET", KEYS[1]) ~= ARGV[1] then
    return 0
end
local raw = redis.call("GET", KEYS[2])
if raw then
    local rec = cjson.decode(raw)
    rec.rolled_back = true
    rec.rollback_claim_token = nil
    rec.rollback_claim_expires_at = nil
    local pttl = redis.call("PTTL", KEYS[2])
    redis.call("SET", KEYS[2], cjson.encode(rec))
    if pttl > 0 then
        redis.call("PEXPIRE", KEYS[2], pttl)
    end
end
redis.call("DEL", KEYS[1])
return 1
"""

REDIS_RELEASE_ROLLBACK_LUA: Final[str] = """
if redis.call("GET", KEYS[1]) ~= ARGV[1] then
    return 0
end
return redis.call("DEL", KEYS[1])
"""

REDIS_ITER_RANGE_LUA: Final[str] = """
local members = redis.call("ZRANGEBYSCORE", KEYS[1], ARGV[1], ARGV[2], "WITHSCORES", "LIMIT", 0, tonumber(ARGV[3]))
local out = {}
for i = 1, #members, 2 do
    local raw = redis.call("GET", ARGV[4] .. members[i])
    if raw then
        out[#out + 1] = members[i + 1] .. "\t" .. raw
    end
end
return out
"""


@runtime_checkable
class DBAPICursor(Protocol):
    """PEP-249 structural cursor protocol compatible with psycopg v3 and psycopg2."""

    @property
    def rowcount(self) -> int: ...

    def execute(self, query: str, params: Sequence[Any] | None = ..., /) -> Any: ...

    def fetchone(self) -> Sequence[Any] | Mapping[str, Any] | None: ...

    def fetchall(self) -> Sequence[Sequence[Any] | Mapping[str, Any]]: ...

    def close(self) -> Any: ...


@runtime_checkable
class DBAPIConnection(Protocol):
    """PEP-249 structural connection protocol compatible with psycopg v3 and psycopg2."""

    def cursor(self) -> DBAPICursor: ...

    def commit(self) -> Any: ...

    def rollback(self) -> Any: ...

    def close(self) -> Any: ...


@runtime_checkable
class RedisClientProtocol(Protocol):
    """Structural Redis client protocol compatible with redis.Redis without runtime dependency."""

    def get(self, name: str, /) -> Any: ...

    def set(self, name: str, value: str, /, *, ex: int | None = None) -> Any: ...

    def delete(self, *names: str) -> Any: ...

    def zrevrange(self, name: str, start: int, end: int, /) -> Sequence[Any]: ...

    def eval(self, script: str, numkeys: int, /, *keys_and_args: Any) -> Any: ...

    def ping(self) -> Any: ...


@contextmanager
def _closing_cursor(conn: DBAPIConnection) -> Iterator[DBAPICursor]:
    cur = conn.cursor()
    try:
        yield cur
    finally:
        cur.close()


def _split_conn_or_factory(
    conn_or_factory: DBAPIConnection | Callable[[], DBAPIConnection],
) -> tuple[DBAPIConnection | None, Callable[[], DBAPIConnection] | None]:
    if isinstance(conn_or_factory, DBAPIConnection):
        return conn_or_factory, None
    return None, conn_or_factory


def _row_to_dict(
    row: Sequence[Any] | Mapping[str, Any],
    columns: tuple[str, ...],
) -> dict[str, Any]:
    if isinstance(row, Mapping):
        return {col: row[col] for col in columns}
    return {col: row[idx] for idx, col in enumerate(columns)}


def _first_col(row: Sequence[Any] | Mapping[str, Any], col_name: str) -> Any:
    if isinstance(row, Mapping):
        return row[col_name]
    return row[0]


def _envelope_to_record(data: Mapping[str, Any]) -> StoredIdempotencyRecord:
    return StoredIdempotencyRecord(
        idempotency_key=str(data["idempotency_key"]),
        transaction_id=_opt_str(data.get("transaction_id")),
        action_name=str(data["action_name"]),
        method=str(data["method"]),
        path=str(data["path"]),
        request_fingerprint=str(data["request_fingerprint"]),
        request_payload=dict(json.loads(str(data["request_payload_json"]))),
        pre_state_snapshot=dict(json.loads(str(data["pre_state_snapshot_json"]))),
        status_code=int(data["status_code"]),
        response_body=json.loads(str(data["response_body_json"])),
        rolled_back=bool(data["rolled_back"]),
        created_at=float(data["created_at"]),
        org_id=str(data["org_id"]),
        status=_parse_status(data.get("status")),
        expires_at=_opt_float(data.get("expires_at")),
        lease_token=_opt_str(data.get("lease_token")),
        actor_sub=_opt_str(data.get("actor_sub")),
        actor_act=_opt_str(data.get("actor_act")),
        rollback_claim_token=_opt_str(data.get("rollback_claim_token")),
        rollback_claim_expires_at=_opt_float(data.get("rollback_claim_expires_at")),
        record_seq=(
            int(data["seq"])
            if data.get("seq") is not None
            else int(data["record_seq"])
            if data.get("record_seq") is not None
            else 0
        ),
        response_media_type=str(data.get("response_media_type", "application/json")),
        response_headers=_decode_headers(str(data.get("response_headers_json", "[]"))),
        response_raw_bytes=_decode_raw_bytes(data.get("response_raw_b64")),
    )


def _as_text(value: Any) -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8")
    return str(value)


def _as_opt_text(value: Any) -> str | None:
    if value is None:
        return None
    text = _as_text(value)
    return text if text != "" else None


def _ttl_ex_seconds(ttl: float) -> int:
    return max(1, int(math.ceil(ttl)))


def _build_record_envelope(
    *,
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
    rolled_back: bool,
    status: str,
    expires_at: float | None,
    lease_token: str | None,
    created_at: float,
) -> dict[str, Any]:
    return {
        "org_id": org,
        "idempotency_key": idempotency_key,
        "transaction_id": transaction_id,
        "action_name": action_name,
        "method": method.upper(),
        "path": path,
        "request_fingerprint": request_fingerprint,
        "request_payload_json": json.dumps(request_payload, sort_keys=True, default=str),
        "pre_state_snapshot_json": json.dumps(pre_state_snapshot, sort_keys=True, default=str),
        "status_code": status_code,
        "response_body_json": json.dumps(response_body, sort_keys=True, default=str),
        "response_media_type": response_media_type,
        "response_headers_json": _encode_headers(response_headers),
        "response_raw_b64": _encode_raw_bytes(response_raw_bytes),
        "rolled_back": rolled_back,
        "status": status,
        "expires_at": expires_at,
        "lease_token": lease_token,
        "created_at": created_at,
    }


def _build_commit_patch(
    *,
    pre_state_snapshot: dict[str, Any],
    status_code: int,
    response_body: Any,
    response_media_type: str,
    response_headers: list[tuple[str, str]] | None,
    response_raw_bytes: bytes | None,
    transaction_id: str | None,
    action_name: str | None,
    method: str | None,
    path: str | None,
    request_fingerprint: str | None,
    request_payload: dict[str, Any] | None,
    actor_sub: str | None = None,
    actor_act: str | None = None,
) -> dict[str, Any]:
    patch: dict[str, Any] = {
        "pre_state_snapshot_json": json.dumps(pre_state_snapshot, sort_keys=True, default=str),
        "status_code": status_code,
        "response_body_json": json.dumps(response_body, sort_keys=True, default=str),
        "response_media_type": response_media_type,
        "response_headers_json": _encode_headers(response_headers),
        "response_raw_b64": _encode_raw_bytes(response_raw_bytes),
    }
    _set_if_present(patch, "transaction_id", transaction_id)
    _set_if_present(patch, "actor_sub", actor_sub)
    _set_if_present(patch, "actor_act", actor_act)
    _set_if_present(patch, "action_name", action_name)
    _set_if_present(patch, "method", None if method is None else method.upper())
    _set_if_present(patch, "path", path)
    _set_if_present(patch, "request_fingerprint", request_fingerprint)
    if request_payload is not None:
        patch["request_payload_json"] = json.dumps(request_payload, sort_keys=True, default=str)
    return patch


def _set_if_present(target: dict[str, Any], key: str, value: Any) -> None:
    if value is not None:
        target[key] = value


class PostgresIdempotencyStore:
    """Thread-safe PostgreSQL idempotency store over any PEP-249 DB-API 2.0 connection."""

    def __init__(
        self,
        conn_or_factory: DBAPIConnection | Callable[[], DBAPIConnection],
        *,
        dry_run_ttl_seconds: float = 900.0,
        in_flight_ttl_seconds: float = 60.0,
        auto_create_schema: bool = True,
    ) -> None:
        self._conn, self._conn_factory = _split_conn_or_factory(conn_or_factory)
        self._dry_run_ttl = dry_run_ttl_seconds
        self._in_flight_ttl = in_flight_ttl_seconds
        self._last_prune_mono: float = 0.0
        self._closed: bool = False
        self._lock = threading.RLock()
        if auto_create_schema:
            self._init_schema()

    def _get_conn(self) -> DBAPIConnection:
        if self._closed:
            raise RuntimeError("PostgresIdempotencyStore is closed.")
        if self._conn is None:
            assert self._conn_factory is not None
            self._conn = self._conn_factory()
        return self._conn

    def _run_tx(self, fn: Callable[..., Any], *args: Any) -> Any:
        with self._lock:
            conn = self._get_conn()
            try:
                result = fn(conn, *args)
                conn.commit()
                return result
            except Exception:
                conn.rollback()
                raise

    def _init_schema(self) -> None:
        self._run_tx(self._init_schema_tx)

    @staticmethod
    def _init_schema_tx(conn: DBAPIConnection) -> None:
        with _closing_cursor(conn) as cur:
            cur.execute(_PG_CREATE_RECORDS_SQL)
            cur.execute(_PG_CREATE_APPROVALS_SQL)
            cur.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_pg_agent_org_tx_seq
                ON agent_idempotency_records (org_id, status, rolled_back, transaction_id, seq DESC)
                """
            )
            cur.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_pg_dry_run_expires
                ON agent_dry_run_approvals (expires_at)
                """
            )
            for ddl in (
                "ALTER TABLE agent_idempotency_records ADD COLUMN IF NOT EXISTS actor_sub TEXT",
                "ALTER TABLE agent_idempotency_records ADD COLUMN IF NOT EXISTS actor_act TEXT",
                "ALTER TABLE agent_idempotency_records ADD COLUMN IF NOT EXISTS rollback_claim_token TEXT",
                "ALTER TABLE agent_idempotency_records ADD COLUMN IF NOT EXISTS rollback_claim_expires_at DOUBLE PRECISION",
            ):
                cur.execute(ddl)
            cur.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_pg_org_seq
                ON agent_idempotency_records (org_id, seq)
                """
            )

    def _maybe_prune_expired(self, cur: DBAPICursor, now: float) -> None:
        mono = time.monotonic()
        if mono - self._last_prune_mono < 60.0:
            return
        self._last_prune_mono = mono
        cur.execute("DELETE FROM agent_dry_run_approvals WHERE expires_at <= %s", (now,))
        cur.execute(
            "DELETE FROM agent_idempotency_records WHERE status = 'IN_FLIGHT' AND expires_at IS NOT NULL AND expires_at <= %s",
            (now,),
        )

    @staticmethod
    def _fetch_records_unlocked(
        conn: DBAPIConnection,
        where_sql: str,
        params: Sequence[Any],
    ) -> list[StoredIdempotencyRecord]:
        with _closing_cursor(conn) as cur:
            cur.execute(f"{_PG_RECORD_SELECT_SQL} {where_sql}", params)
            rows = cur.fetchall()
        return [_envelope_to_record(_row_to_dict(row, _PG_RECORD_COLUMNS)) for row in rows]

    def _get_unlocked(
        self,
        conn: DBAPIConnection,
        org: str,
        idempotency_key: str,
    ) -> StoredIdempotencyRecord | None:
        records = self._fetch_records_unlocked(
            conn,
            "WHERE org_id = %s AND idempotency_key = %s",
            (org, idempotency_key),
        )
        return records[0] if records else None

    def record_dry_run_approval(self, request_fingerprint: str, org_id: str = "default") -> float:
        return self.save_dry_run_approval(request_fingerprint, org_id=org_id)

    def save_dry_run_approval(self, request_fingerprint: str, org_id: str = "default") -> float:
        org = normalize_org_id(org_id)
        res: float = self._run_tx(self._save_approval_tx, org, request_fingerprint)
        return res

    def _save_approval_tx(self, conn: DBAPIConnection, org: str, request_fingerprint: str) -> float:
        now = time.time()
        expires_at = now + self._dry_run_ttl
        with _closing_cursor(conn) as cur:
            cur.execute(
                """
                INSERT INTO agent_dry_run_approvals (org_id, request_fingerprint, expires_at, created_at)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT (org_id, request_fingerprint) DO UPDATE SET
                    expires_at = EXCLUDED.expires_at,
                    created_at = EXCLUDED.created_at
                """,
                (org, request_fingerprint, expires_at, now),
            )
            self._maybe_prune_expired(cur, now)
        return expires_at

    def has_dry_run_approval(self, request_fingerprint: str, org_id: str = "default") -> bool:
        org = normalize_org_id(org_id)
        res: bool = self._run_tx(self._has_approval_tx, org, request_fingerprint, time.time())
        return res

    @staticmethod
    def _has_approval_tx(
        conn: DBAPIConnection,
        org: str,
        request_fingerprint: str,
        now: float,
    ) -> bool:
        with _closing_cursor(conn) as cur:
            cur.execute(
                "SELECT 1 FROM agent_dry_run_approvals WHERE org_id = %s AND request_fingerprint = %s AND expires_at > %s",
                (org, request_fingerprint, now),
            )
            return cur.fetchone() is not None

    def consume_dry_run_approval(self, request_fingerprint: str, org_id: str = "default") -> float | None:
        org = normalize_org_id(org_id)
        res: float | None = self._run_tx(self._consume_approval_unlocked, org, request_fingerprint, time.time())
        return res

    @staticmethod
    def _consume_approval_unlocked(
        conn: DBAPIConnection,
        org: str,
        request_fingerprint: str,
        now: float,
    ) -> float | None:
        with _closing_cursor(conn) as cur:
            cur.execute(
                "DELETE FROM agent_dry_run_approvals WHERE org_id = %s AND request_fingerprint = %s RETURNING expires_at",
                (org, request_fingerprint),
            )
            row = cur.fetchone()
        if row is None:
            return None
        expires_at = float(_first_col(row, "expires_at"))
        return expires_at if expires_at > now else None

    def restore_dry_run_approval(
        self,
        request_fingerprint: str,
        expires_at: float,
        org_id: str = "default",
    ) -> None:
        org = normalize_org_id(org_id)
        self._run_tx(self._restore_approval_unlocked, org, request_fingerprint, expires_at, time.time())

    @staticmethod
    def _restore_approval_unlocked(
        conn: DBAPIConnection,
        org: str,
        request_fingerprint: str,
        expires_at: float,
        now: float,
    ) -> None:
        if expires_at <= now:
            return
        with _closing_cursor(conn) as cur:
            cur.execute(
                """
                INSERT INTO agent_dry_run_approvals (org_id, request_fingerprint, expires_at, created_at)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT (org_id, request_fingerprint) DO NOTHING
                """,
                (org, request_fingerprint, expires_at, now),
            )

    def _check_existing_for_reserve(
        self,
        conn: DBAPIConnection,
        org: str,
        idempotency_key: str | None,
        request_fingerprint: str,
        now: float,
    ) -> ReservationOutcome | None:
        if not idempotency_key:
            return None
        existing = self._get_unlocked(conn, org, idempotency_key)
        if existing is None:
            return None
        return _evaluate_existing_record(existing, request_fingerprint, now)

    def _claim_dry_run_for_reserve(
        self,
        conn: DBAPIConnection,
        org: str,
        request_fingerprint: str,
        now: float,
        require_dry_run: bool,
    ) -> tuple[float | None, bool]:
        claimed = self._consume_approval_unlocked(conn, org, request_fingerprint, now)
        if require_dry_run and claimed is None:
            return None, True
        return claimed, False

    def _upsert_in_flight_unlocked(
        self,
        conn: DBAPIConnection,
        org: str,
        idempotency_key: str,
        transaction_id: str | None,
        action_name: str,
        method: str,
        path: str,
        request_fingerprint: str,
        request_payload: dict[str, Any],
        now: float,
    ) -> str | None:
        # Atomic exactly-once gate: the conflict update only reclaims an
        # EXPIRED IN_FLIGHT row. Any other existing row (active lease,
        # COMMITTED, rolled_back) makes the statement a no-op so the caller
        # can re-evaluate and return the right CONFLICT/REPLAY outcome —
        # an unconditional DO UPDATE would let a racing pod clobber the
        # winner's lease.
        token = uuid.uuid4().hex
        expires_at = now + self._in_flight_ttl
        payload_json = json.dumps(request_payload, sort_keys=True, default=str)
        with _closing_cursor(conn) as cur:
            cur.execute(
                """
                INSERT INTO agent_idempotency_records (
                    org_id, idempotency_key, transaction_id, action_name, method, path,
                    request_fingerprint, request_payload_json, pre_state_snapshot_json,
                    status_code, response_body_json, response_media_type, response_headers_json,
                    response_raw_b64, rolled_back, status, expires_at, lease_token, created_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, '{}', 0, '{}', 'application/json', '[]', NULL, FALSE, 'IN_FLIGHT', %s, %s, %s)
                ON CONFLICT (org_id, idempotency_key) DO UPDATE SET
                    transaction_id = EXCLUDED.transaction_id,
                    action_name = EXCLUDED.action_name,
                    method = EXCLUDED.method,
                    path = EXCLUDED.path,
                    request_fingerprint = EXCLUDED.request_fingerprint,
                    request_payload_json = EXCLUDED.request_payload_json,
                    pre_state_snapshot_json = '{}',
                    status_code = 0,
                    response_body_json = '{}',
                    response_media_type = 'application/json',
                    response_headers_json = '[]',
                    response_raw_b64 = NULL,
                    rolled_back = FALSE,
                    status = 'IN_FLIGHT',
                    expires_at = EXCLUDED.expires_at,
                    lease_token = EXCLUDED.lease_token,
                    created_at = EXCLUDED.created_at
                WHERE agent_idempotency_records.status = 'IN_FLIGHT'
                    AND agent_idempotency_records.expires_at <= %s
                RETURNING seq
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
                    now,
                ),
            )
            row = cur.fetchone()
        return token if row is not None else None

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
        outcome: ReservationOutcome = self._run_tx(
            self._reserve_tx,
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
        return outcome

    def _reserve_tx(
        self,
        conn: DBAPIConnection,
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
        existing = self._check_existing_for_reserve(conn, org, idempotency_key, request_fingerprint, now)
        if existing is not None:
            return existing
        claimed_exp, missing_dry = self._claim_dry_run_for_reserve(conn, org, request_fingerprint, now, require_dry_run)
        if missing_dry:
            return ReservationOutcome(state="DRY_RUN_MISSING")
        if idempotency_key is None:
            return ReservationOutcome(state="RESERVED", lease_token=None, claimed_dry_run_expiry=claimed_exp)
        token = self._upsert_in_flight_unlocked(
            conn,
            org,
            idempotency_key,
            transaction_id,
            action_name,
            method,
            path,
            request_fingerprint,
            request_payload,
            now,
        )
        if token is not None:
            return ReservationOutcome(state="RESERVED", lease_token=token, claimed_dry_run_expiry=claimed_exp)
        return self._resolve_lost_reserve(
            conn, org, idempotency_key, request_fingerprint, claimed_exp, now
        )

    def _resolve_lost_reserve(
        self,
        conn: DBAPIConnection,
        org: str,
        idempotency_key: str,
        request_fingerprint: str,
        claimed_exp: float | None,
        now: float,
    ) -> ReservationOutcome:
        # Lost the reserve race — a non-reclaimable row now exists. Refund the
        # consumed dry-run approval, then re-read and evaluate it.
        if claimed_exp is not None:
            self._restore_approval_unlocked(conn, org, request_fingerprint, claimed_exp, now)
        existing = self._check_existing_for_reserve(conn, org, idempotency_key, request_fingerprint, now)
        if existing is not None:
            return existing
        return ReservationOutcome(state="CONFLICT_IN_FLIGHT")

    def commit_execution(
        self,
        *,
        org_id: str = "default",
        idempotency_key: str | None,
        lease_token: str | None,
        pre_state_snapshot: dict[str, Any],
        status_code: int,
        response_body: Any,
        response_media_type: str = "application/json",
        response_headers: list[tuple[str, str]] | None = None,
        response_raw_bytes: bytes | None = None,
        transaction_id: str | None = None,
        action_name: str | None = None,
        method: str | None = None,
        path: str | None = None,
        request_fingerprint: str | None = None,
        request_payload: dict[str, Any] | None = None,
        consume_approval: bool = True,
        actor_sub: str | None = None,
        actor_act: str | None = None,
    ) -> bool:
        org = normalize_org_id(org_id)
        params = (
            transaction_id,
            action_name,
            None if method is None else method.upper(),
            path,
            request_fingerprint,
            None if request_payload is None else json.dumps(request_payload, sort_keys=True, default=str),
            json.dumps(pre_state_snapshot, sort_keys=True, default=str),
            status_code,
            json.dumps(response_body, sort_keys=True, default=str),
            response_media_type,
            _encode_headers(response_headers),
            _encode_raw_bytes(response_raw_bytes),
            actor_sub,
            actor_act,
            org,
            idempotency_key,
            lease_token,
        )
        committed: bool = self._run_tx(
            self._commit_tx,
            org,
            idempotency_key,
            lease_token,
            request_fingerprint,
            consume_approval,
            params,
        )
        return committed

    def _commit_tx(
        self,
        conn: DBAPIConnection,
        org: str,
        idempotency_key: str | None,
        lease_token: str | None,
        request_fingerprint: str | None,
        consume_approval: bool,
        update_params: tuple[Any, ...],
    ) -> bool:
        with _closing_cursor(conn) as cur:
            if consume_approval and request_fingerprint is not None:
                cur.execute(
                    "DELETE FROM agent_dry_run_approvals WHERE org_id = %s AND request_fingerprint = %s",
                    (org, request_fingerprint),
                )
            self._maybe_prune_expired(cur, time.time())
            if idempotency_key is None:
                return True
            if lease_token is None:
                return False
            cur.execute(
                """
                UPDATE agent_idempotency_records
                SET transaction_id = COALESCE(%s, transaction_id),
                    action_name = COALESCE(%s, action_name),
                    method = COALESCE(%s, method),
                    path = COALESCE(%s, path),
                    request_fingerprint = COALESCE(%s, request_fingerprint),
                    request_payload_json = COALESCE(%s, request_payload_json),
                    pre_state_snapshot_json = %s,
                    status_code = %s,
                    response_body_json = %s,
                    response_media_type = %s,
                    response_headers_json = %s,
                    response_raw_b64 = %s,
                    rolled_back = FALSE,
                    status = 'COMMITTED',
                    expires_at = NULL,
                    actor_sub = COALESCE(%s, actor_sub),
                    actor_act = COALESCE(%s, actor_act)
                WHERE org_id = %s AND idempotency_key = %s AND lease_token = %s
                """,
                update_params,
            )
            return cur.rowcount > 0

    def claim_rollback_batch(
        self,
        *,
        org_id: str = "default",
        idempotency_keys: list[str],
        fencing_token: str,
        ttl_seconds: float,
    ) -> list[str]:
        org = normalize_org_id(org_id)
        now = time.time()
        expires = now + max(0.0, ttl_seconds)
        claimed: list[str] = []

        def _tx(conn: DBAPIConnection) -> None:
            with _closing_cursor(conn) as cur:
                for key in idempotency_keys:
                    cur.execute(
                        """
                        UPDATE agent_idempotency_records
                        SET rollback_claim_token = %s, rollback_claim_expires_at = %s
                        WHERE org_id = %s AND idempotency_key = %s
                          AND (rollback_claim_token IS NULL
                               OR rollback_claim_token = %s
                               OR rollback_claim_expires_at IS NULL
                               OR rollback_claim_expires_at <= %s)
                        """,
                        (fencing_token, expires, org, key, fencing_token, now),
                    )
                    if cur.rowcount > 0:
                        claimed.append(key)

        self._run_tx(_tx)
        return claimed

    def finalize_rollback_claim(
        self,
        *,
        org_id: str = "default",
        idempotency_key: str,
        fencing_token: str,
    ) -> bool:
        org = normalize_org_id(org_id)

        def _tx(conn: DBAPIConnection) -> bool:
            with _closing_cursor(conn) as cur:
                cur.execute(
                    """
                    UPDATE agent_idempotency_records
                    SET rolled_back = TRUE,
                        rollback_claim_token = NULL,
                        rollback_claim_expires_at = NULL
                    WHERE org_id = %s AND idempotency_key = %s AND rollback_claim_token = %s
                    """,
                    (org, idempotency_key, fencing_token),
                )
                return cur.rowcount > 0

        result: bool = self._run_tx(_tx)
        return result

    def release_rollback_claims(
        self,
        *,
        org_id: str = "default",
        idempotency_keys: list[str],
        fencing_token: str,
    ) -> int:
        org = normalize_org_id(org_id)
        released = 0

        def _tx(conn: DBAPIConnection) -> None:
            nonlocal released
            with _closing_cursor(conn) as cur:
                for key in idempotency_keys:
                    cur.execute(
                        """
                        UPDATE agent_idempotency_records
                        SET rollback_claim_token = NULL, rollback_claim_expires_at = NULL
                        WHERE org_id = %s AND idempotency_key = %s AND rollback_claim_token = %s
                        """,
                        (org, key, fencing_token),
                    )
                    released += cur.rowcount

        self._run_tx(_tx)
        return released

    def abort_execution(
        self,
        *,
        org_id: str = "default",
        idempotency_key: str | None,
        lease_token: str | None,
        request_fingerprint: str,
        restored_dry_run_expiry: float | None = None,
        claimed_dry_run_expiry: float | None = None,
    ) -> None:
        org = normalize_org_id(org_id)
        expiry = _resolve_restored_expiry(restored_dry_run_expiry, claimed_dry_run_expiry)
        self._run_tx(self._abort_tx, org, idempotency_key, lease_token, request_fingerprint, expiry)

    def _abort_tx(
        self,
        conn: DBAPIConnection,
        org: str,
        idempotency_key: str | None,
        lease_token: str | None,
        request_fingerprint: str,
        expiry: float | None,
    ) -> None:
        if idempotency_key and lease_token:
            with _closing_cursor(conn) as cur:
                cur.execute(
                    """
                    DELETE FROM agent_idempotency_records
                    WHERE org_id = %s AND idempotency_key = %s AND lease_token = %s AND status = 'IN_FLIGHT'
                    """,
                    (org, idempotency_key, lease_token),
                )
        if expiry is not None:
            self._restore_approval_unlocked(conn, org, request_fingerprint, expiry, time.time())

    def get(self, idempotency_key: str, org_id: str = "default") -> StoredIdempotencyRecord | None:
        org = normalize_org_id(org_id)
        rec: StoredIdempotencyRecord | None = self._run_tx(self._get_unlocked, org, idempotency_key)
        return rec

    def get_transaction_records(
        self,
        transaction_id: str,
        org_id: str = "default",
    ) -> list[StoredIdempotencyRecord]:
        org = normalize_org_id(org_id)
        res: list[StoredIdempotencyRecord] = self._run_tx(
            self._fetch_records_unlocked,
            "WHERE org_id = %s AND status = 'COMMITTED' AND rolled_back = FALSE AND transaction_id = %s ORDER BY seq DESC",
            (org, transaction_id),
        )
        return res

    def list_active_records_lifo(self, org_id: str = "default") -> list[StoredIdempotencyRecord]:
        org = normalize_org_id(org_id)
        res: list[StoredIdempotencyRecord] = self._run_tx(
            self._fetch_records_unlocked,
            "WHERE org_id = %s AND status = 'COMMITTED' AND rolled_back = FALSE ORDER BY seq DESC",
            (org,),
        )
        return res

    def list_recent_records(
        self,
        org_id: str = "default",
        limit: int = 50,
    ) -> list[StoredIdempotencyRecord]:
        org = normalize_org_id(org_id)
        clamped = max(1, min(limit, 200))
        res: list[StoredIdempotencyRecord] = self._run_tx(
            self._fetch_records_unlocked,
            "WHERE org_id = %s ORDER BY seq DESC LIMIT %s",
            (org, clamped),
        )
        return res

    def iter_records_range(
        self,
        org_id: str,
        seq_lo: int,
        seq_hi: int,
        *,
        limit: int = 500,
    ) -> RecordRangePage:
        org = normalize_org_id(org_id)
        clamped = max(1, min(limit, 5000))
        records: list[StoredIdempotencyRecord] = self._run_tx(
            self._fetch_records_unlocked,
            "WHERE org_id = %s AND seq BETWEEN %s AND %s ORDER BY seq ASC LIMIT %s",
            (org, seq_lo, seq_hi, clamped),
        )
        next_seq = records[-1].record_seq + 1 if records else seq_lo
        return RecordRangePage(records=records, next_since_seq=next_seq, gaps=[])

    def list_active_approvals(self, org_id: str = "default") -> list[dict[str, Any]]:
        org = normalize_org_id(org_id)
        res: list[dict[str, Any]] = self._run_tx(self._list_approvals_tx, org, time.time())
        return res

    @staticmethod
    def _list_approvals_tx(conn: DBAPIConnection, org: str, now: float) -> list[dict[str, Any]]:
        cols = ("org_id", "request_fingerprint", "expires_at", "created_at")
        with _closing_cursor(conn) as cur:
            cur.execute(
                """
                SELECT org_id, request_fingerprint, expires_at, created_at
                FROM agent_dry_run_approvals
                WHERE org_id = %s AND expires_at > %s
                ORDER BY created_at DESC
                LIMIT 100
                """,
                (org, now),
            )
            rows = cur.fetchall()
        approvals: list[dict[str, Any]] = []
        for row in rows:
            mapped = _row_to_dict(row, cols)
            approvals.append(
                {
                    "org_id": str(mapped["org_id"]),
                    "request_fingerprint": str(mapped["request_fingerprint"]),
                    "expires_at": float(mapped["expires_at"]),
                    "created_at": float(mapped["created_at"]),
                }
            )
        return approvals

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
        now = time.time()
        envelope = _build_record_envelope(
            org=org,
            idempotency_key=idempotency_key,
            transaction_id=transaction_id,
            action_name=action_name,
            method=method,
            path=path,
            request_fingerprint=request_fingerprint,
            request_payload=request_payload,
            pre_state_snapshot=pre_state_snapshot,
            status_code=status_code,
            response_body=response_body,
            response_media_type=response_media_type,
            response_headers=response_headers,
            response_raw_bytes=response_raw_bytes,
            rolled_back=False,
            status="COMMITTED",
            expires_at=None,
            lease_token=None,
            created_at=now,
        )
        self._run_tx(self._save_envelope_tx, envelope)
        return _envelope_to_record(envelope)

    @staticmethod
    def _save_envelope_tx(conn: DBAPIConnection, env: dict[str, Any]) -> None:
        with _closing_cursor(conn) as cur:
            cur.execute(
                """
                INSERT INTO agent_idempotency_records (
                    org_id, idempotency_key, transaction_id, action_name, method, path,
                    request_fingerprint, request_payload_json, pre_state_snapshot_json,
                    status_code, response_body_json, response_media_type, response_headers_json,
                    response_raw_b64, rolled_back, status, expires_at, lease_token, created_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, FALSE, 'COMMITTED', NULL, NULL, %s)
                ON CONFLICT (org_id, idempotency_key) DO UPDATE SET
                    transaction_id = EXCLUDED.transaction_id,
                    action_name = EXCLUDED.action_name,
                    method = EXCLUDED.method,
                    path = EXCLUDED.path,
                    request_fingerprint = EXCLUDED.request_fingerprint,
                    request_payload_json = EXCLUDED.request_payload_json,
                    pre_state_snapshot_json = EXCLUDED.pre_state_snapshot_json,
                    status_code = EXCLUDED.status_code,
                    response_body_json = EXCLUDED.response_body_json,
                    response_media_type = EXCLUDED.response_media_type,
                    response_headers_json = EXCLUDED.response_headers_json,
                    response_raw_b64 = EXCLUDED.response_raw_b64,
                    rolled_back = FALSE,
                    status = 'COMMITTED',
                    expires_at = NULL,
                    lease_token = NULL,
                    created_at = EXCLUDED.created_at
                """,
                (
                    env["org_id"],
                    env["idempotency_key"],
                    env["transaction_id"],
                    env["action_name"],
                    env["method"],
                    env["path"],
                    env["request_fingerprint"],
                    env["request_payload_json"],
                    env["pre_state_snapshot_json"],
                    env["status_code"],
                    env["response_body_json"],
                    env["response_media_type"],
                    env["response_headers_json"],
                    env["response_raw_b64"],
                    env["created_at"],
                ),
            )

    def mark_rolled_back(self, idempotency_key: str, org_id: str = "default") -> None:
        org = normalize_org_id(org_id)
        self._run_tx(self._mark_rolled_back_tx, org, idempotency_key)

    @staticmethod
    def _mark_rolled_back_tx(conn: DBAPIConnection, org: str, idempotency_key: str) -> None:
        with _closing_cursor(conn) as cur:
            cur.execute(
                "UPDATE agent_idempotency_records SET rolled_back = TRUE WHERE org_id = %s AND idempotency_key = %s",
                (org, idempotency_key),
            )

    def mark_rolled_back_batch(self, idempotency_keys: Sequence[str], org_id: str = "default") -> None:
        if not idempotency_keys:
            return
        org = normalize_org_id(org_id)
        self._run_tx(self._mark_rolled_back_batch_tx, org, list(idempotency_keys))

    @staticmethod
    def _mark_rolled_back_batch_tx(conn: DBAPIConnection, org: str, keys: list[str]) -> None:
        with _closing_cursor(conn) as cur:
            for offset in range(0, len(keys), 500):
                chunk = keys[offset : offset + 500]
                placeholders = ", ".join(["%s"] * len(chunk))
                cur.execute(
                    f"UPDATE agent_idempotency_records SET rolled_back = TRUE WHERE org_id = %s AND idempotency_key IN ({placeholders})",
                    (org, *chunk),
                )

    def clear(self) -> None:
        self._run_tx(self._clear_tx)

    @staticmethod
    def _clear_tx(conn: DBAPIConnection) -> None:
        with _closing_cursor(conn) as cur:
            cur.execute("DELETE FROM agent_idempotency_records")
            cur.execute("DELETE FROM agent_dry_run_approvals")

    def ping(self) -> bool:
        with self._lock:
            if self._closed:
                return False
            try:
                conn = self._get_conn()
                with _closing_cursor(conn) as cur:
                    cur.execute("SELECT 1")
                    row = cur.fetchone()
                conn.commit()
                return row is not None
            except Exception:
                return False

    def close(self) -> None:
        with self._lock:
            self._closed = True
            if self._conn is not None:
                self._conn.close()


class RedisIdempotencyStore:
    """Distributed Redis idempotency store using atomic Lua scripts for fenced leases and ZSET LIFO ordering."""

    def __init__(
        self,
        client: RedisClientProtocol,
        *,
        key_prefix: str = "agent_sdk",
        dry_run_ttl_seconds: float = 900.0,
        in_flight_ttl_seconds: float = 60.0,
        record_ttl_seconds: float = 86_400.0,
    ) -> None:
        self._client = client
        self._prefix = key_prefix.strip(":") or "agent_sdk"
        self._dry_run_ttl = dry_run_ttl_seconds
        self._in_flight_ttl = in_flight_ttl_seconds
        self._record_ttl = record_ttl_seconds
        self._closed: bool = False
        self._lock = threading.RLock()

    def _seq_key(self, org: str) -> str:
        return f"{self._prefix}:org:{org}:seq"

    def _records_zset_key(self, org: str) -> str:
        return f"{self._prefix}:org:{org}:records"

    def _record_key(self, org: str, idempotency_key: str) -> str:
        return f"{self._prefix}:org:{org}:rec:{idempotency_key}"

    def _approval_key(self, org: str, request_fingerprint: str) -> str:
        return f"{self._prefix}:org:{org}:approval:{request_fingerprint}"

    def _approvals_zset_key(self, org: str) -> str:
        return f"{self._prefix}:org:{org}:approvals"

    def _orgs_zset_key(self) -> str:
        return f"{self._prefix}:orgs"

    def _load_record_json(self, raw: Any) -> StoredIdempotencyRecord | None:
        text = _as_opt_text(raw)
        if text is None:
            return None
        parsed: dict[str, Any] = json.loads(text)
        return _envelope_to_record(parsed)

    def record_dry_run_approval(self, request_fingerprint: str, org_id: str = "default") -> float:
        return self.save_dry_run_approval(request_fingerprint, org_id=org_id)

    def save_dry_run_approval(self, request_fingerprint: str, org_id: str = "default") -> float:
        org = normalize_org_id(org_id)
        now = time.time()
        expires_at = now + self._dry_run_ttl
        approval_json = json.dumps(
            {
                "org_id": org,
                "request_fingerprint": request_fingerprint,
                "expires_at": expires_at,
                "created_at": now,
            },
            sort_keys=True,
        )
        with self._lock:
            self._client.set(
                self._approval_key(org, request_fingerprint), approval_json, ex=_ttl_ex_seconds(self._dry_run_ttl)
            )
            self._client.eval(
                REDIS_INDEX_APPROVAL_LUA,
                2,
                self._approvals_zset_key(org),
                self._orgs_zset_key(),
                str(now),
                request_fingerprint,
                org,
            )
        return expires_at

    def has_dry_run_approval(self, request_fingerprint: str, org_id: str = "default") -> bool:
        org = normalize_org_id(org_id)
        now = time.time()
        with self._lock:
            raw = self._client.get(self._approval_key(org, request_fingerprint))
        text = _as_opt_text(raw)
        if text is None:
            return False
        parsed: dict[str, Any] = json.loads(text)
        return float(parsed["expires_at"]) > now

    def consume_dry_run_approval(self, request_fingerprint: str, org_id: str = "default") -> float | None:
        org = normalize_org_id(org_id)
        now = time.time()
        with self._lock:
            raw_exp = self._client.eval(
                REDIS_CONSUME_APPROVAL_LUA,
                2,
                self._approval_key(org, request_fingerprint),
                self._approvals_zset_key(org),
                request_fingerprint,
                str(now),
            )
        exp_text = _as_opt_text(raw_exp)
        return float(exp_text) if exp_text is not None else None

    def restore_dry_run_approval(
        self,
        request_fingerprint: str,
        expires_at: float,
        org_id: str = "default",
    ) -> None:
        self.abort_execution(
            org_id=org_id,
            idempotency_key=None,
            lease_token=None,
            request_fingerprint=request_fingerprint,
            restored_dry_run_expiry=expires_at,
        )

    def _decode_reserve_reply(self, reply: Sequence[Any]) -> ReservationOutcome:
        state = _as_text(reply[0])
        second = _as_opt_text(reply[1]) if len(reply) > 1 else None
        third = _as_opt_text(reply[2]) if len(reply) > 2 else None
        if state == "RESERVED":
            claimed = float(third) if third is not None else None
            return ReservationOutcome(state="RESERVED", lease_token=second, claimed_dry_run_expiry=claimed)
        if state == "DRY_RUN_MISSING":
            return ReservationOutcome(state="DRY_RUN_MISSING")
        rec = self._load_record_json(second)
        return ReservationOutcome(state=_parse_conflict_state(state), record=rec)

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
        now = time.time()
        token = uuid.uuid4().hex
        idem_str = idempotency_key or ""
        inflight_env = _build_record_envelope(
            org=org,
            idempotency_key=idem_str,
            transaction_id=transaction_id,
            action_name=action_name,
            method=method,
            path=path,
            request_fingerprint=request_fingerprint,
            request_payload=request_payload,
            pre_state_snapshot={},
            status_code=0,
            response_body={},
            response_media_type="application/json",
            response_headers=[],
            response_raw_bytes=None,
            rolled_back=False,
            status="IN_FLIGHT",
            expires_at=now + self._in_flight_ttl,
            lease_token=token,
            created_at=now,
        )
        rec_key = self._record_key(org, idem_str) if idempotency_key else f"{self._prefix}:noop"
        with self._lock:
            reply = self._client.eval(
                REDIS_RESERVE_LUA,
                6,
                rec_key,
                self._approval_key(org, request_fingerprint),
                self._seq_key(org),
                self._records_zset_key(org),
                self._approvals_zset_key(org),
                self._orgs_zset_key(),
                "1" if idempotency_key is not None else "0",
                idem_str,
                request_fingerprint,
                "1" if require_dry_run else "0",
                str(now),
                token,
                json.dumps(inflight_env, sort_keys=True),
                str(_ttl_ex_seconds(max(self._in_flight_ttl, self._record_ttl))),
                org,
            )
        return self._decode_reserve_reply(reply)

    def commit_execution(
        self,
        *,
        org_id: str = "default",
        idempotency_key: str | None,
        lease_token: str | None,
        pre_state_snapshot: dict[str, Any],
        status_code: int,
        response_body: Any,
        response_media_type: str = "application/json",
        response_headers: list[tuple[str, str]] | None = None,
        response_raw_bytes: bytes | None = None,
        transaction_id: str | None = None,
        action_name: str | None = None,
        method: str | None = None,
        path: str | None = None,
        request_fingerprint: str | None = None,
        request_payload: dict[str, Any] | None = None,
        consume_approval: bool = True,
        actor_sub: str | None = None,
        actor_act: str | None = None,
    ) -> bool:
        org = normalize_org_id(org_id)
        patch = _build_commit_patch(
            pre_state_snapshot=pre_state_snapshot,
            status_code=status_code,
            response_body=response_body,
            response_media_type=response_media_type,
            response_headers=response_headers,
            response_raw_bytes=response_raw_bytes,
            transaction_id=transaction_id,
            action_name=action_name,
            method=method,
            path=path,
            request_fingerprint=request_fingerprint,
            request_payload=request_payload,
            actor_sub=actor_sub,
            actor_act=actor_act,
        )
        fp_str = request_fingerprint or ""
        rec_key = self._record_key(org, idempotency_key) if idempotency_key else f"{self._prefix}:noop"
        app_key = self._approval_key(org, fp_str) if fp_str else f"{self._prefix}:noop_app"
        with self._lock:
            res = self._client.eval(
                REDIS_COMMIT_LUA,
                3,
                rec_key,
                app_key,
                self._approvals_zset_key(org),
                "1" if idempotency_key is not None else "0",
                lease_token or "",
                "1" if consume_approval else "0",
                fp_str,
                json.dumps(patch, sort_keys=True),
                str(_ttl_ex_seconds(self._record_ttl)),
            )
        return int(res) == 1

    def _rollback_claim_key(self, org: str, idempotency_key: str) -> str:
        return f"{self._prefix}:org:{org}:rbclaim:{idempotency_key}"

    def claim_rollback_batch(
        self,
        *,
        org_id: str = "default",
        idempotency_keys: list[str],
        fencing_token: str,
        ttl_seconds: float,
    ) -> list[str]:
        org = normalize_org_id(org_id)
        px = max(1, int(math.ceil(max(0.0, ttl_seconds) * 1000)))
        claimed: list[str] = []
        with self._lock:
            for key in idempotency_keys:
                res = self._client.eval(
                    REDIS_CLAIM_ROLLBACK_LUA,
                    1,
                    self._rollback_claim_key(org, key),
                    fencing_token,
                    str(px),
                )
                if int(res) == 1:
                    claimed.append(key)
        return claimed

    def finalize_rollback_claim(
        self,
        *,
        org_id: str = "default",
        idempotency_key: str,
        fencing_token: str,
    ) -> bool:
        org = normalize_org_id(org_id)
        with self._lock:
            res = self._client.eval(
                REDIS_FINALIZE_ROLLBACK_LUA,
                2,
                self._rollback_claim_key(org, idempotency_key),
                self._record_key(org, idempotency_key),
                fencing_token,
            )
        return int(res) == 1

    def release_rollback_claims(
        self,
        *,
        org_id: str = "default",
        idempotency_keys: list[str],
        fencing_token: str,
    ) -> int:
        org = normalize_org_id(org_id)
        released = 0
        with self._lock:
            for key in idempotency_keys:
                released += int(
                    self._client.eval(
                        REDIS_RELEASE_ROLLBACK_LUA,
                        1,
                        self._rollback_claim_key(org, key),
                        fencing_token,
                    )
                )
        return released

    def abort_execution(
        self,
        *,
        org_id: str = "default",
        idempotency_key: str | None,
        lease_token: str | None,
        request_fingerprint: str,
        restored_dry_run_expiry: float | None = None,
        claimed_dry_run_expiry: float | None = None,
    ) -> None:
        org = normalize_org_id(org_id)
        now = time.time()
        expiry = _resolve_restored_expiry(restored_dry_run_expiry, claimed_dry_run_expiry)
        should_restore = expiry is not None and expiry > now
        rem_ttl = _ttl_ex_seconds(expiry - now) if should_restore and expiry is not None else 1
        app_json = (
            json.dumps(
                {
                    "org_id": org,
                    "request_fingerprint": request_fingerprint,
                    "expires_at": expiry,
                    "created_at": now,
                },
                sort_keys=True,
            )
            if should_restore
            else "{}"
        )
        rec_key = self._record_key(org, idempotency_key) if idempotency_key else f"{self._prefix}:noop"
        with self._lock:
            self._client.eval(
                REDIS_ABORT_LUA,
                5,
                rec_key,
                self._records_zset_key(org),
                self._approval_key(org, request_fingerprint),
                self._approvals_zset_key(org),
                self._orgs_zset_key(),
                "1" if idempotency_key is not None else "0",
                lease_token or "",
                idempotency_key or "",
                "1" if should_restore else "0",
                app_json,
                str(rem_ttl),
                str(now),
                request_fingerprint,
                org,
            )

    def get(self, idempotency_key: str, org_id: str = "default") -> StoredIdempotencyRecord | None:
        org = normalize_org_id(org_id)
        with self._lock:
            raw = self._client.get(self._record_key(org, idempotency_key))
        return self._load_record_json(raw)

    def _iter_org_records_lifo(self, org: str) -> list[StoredIdempotencyRecord]:
        with self._lock:
            raw_keys = self._client.zrevrange(self._records_zset_key(org), 0, -1)
            records: list[StoredIdempotencyRecord] = []
            for raw_key in raw_keys:
                rec = self._load_record_json(self._client.get(self._record_key(org, _as_text(raw_key))))
                if rec is not None:
                    records.append(rec)
            return records

    def get_transaction_records(
        self,
        transaction_id: str,
        org_id: str = "default",
    ) -> list[StoredIdempotencyRecord]:
        org = normalize_org_id(org_id)
        return [
            rec
            for rec in self._iter_org_records_lifo(org)
            if rec.status == "COMMITTED" and not rec.rolled_back and rec.transaction_id == transaction_id
        ]

    def list_active_records_lifo(self, org_id: str = "default") -> list[StoredIdempotencyRecord]:
        org = normalize_org_id(org_id)
        return [rec for rec in self._iter_org_records_lifo(org) if rec.status == "COMMITTED" and not rec.rolled_back]

    def list_recent_records(
        self,
        org_id: str = "default",
        limit: int = 50,
    ) -> list[StoredIdempotencyRecord]:
        org = normalize_org_id(org_id)
        clamped = max(1, min(limit, 200))
        return self._iter_org_records_lifo(org)[:clamped]

    def iter_records_range(
        self,
        org_id: str,
        seq_lo: int,
        seq_hi: int,
        *,
        limit: int = 500,
    ) -> RecordRangePage:
        org = normalize_org_id(org_id)
        clamped = max(1, min(limit, 5000))
        rec_prefix = f"{self._prefix}:org:{org}:rec:"
        with self._lock:
            raw_rows = self._client.eval(
                REDIS_ITER_RANGE_LUA,
                1,
                self._records_zset_key(org),
                str(seq_lo),
                str(seq_hi),
                str(clamped),
                rec_prefix,
            )
            max_raw = self._client.get(self._seq_key(org))
        records: list[StoredIdempotencyRecord] = []
        present: set[int] = set()
        for row in raw_rows or []:
            text = _as_text(row)
            seq_text, _, payload = text.partition("\t")
            try:
                seq_val = int(float(seq_text))
                parsed = json.loads(payload)
            except (ValueError, json.JSONDecodeError):
                continue
            if not isinstance(parsed, dict):
                continue
            rec = _envelope_to_record(parsed)
            rec.record_seq = seq_val
            records.append(rec)
            present.add(seq_val)
        next_seq = records[-1].record_seq + 1 if records else seq_lo
        return RecordRangePage(
            records=records,
            next_since_seq=next_seq,
            gaps=self._seq_gaps(seq_lo, seq_hi, present, _as_opt_text(max_raw)),
        )

    @staticmethod
    def _seq_gaps(
        seq_lo: int,
        seq_hi: int,
        present: set[int],
        max_raw: str | None,
    ) -> list[int]:
        try:
            max_seq = int(max_raw) if max_raw else 0
        except ValueError:
            max_seq = 0
        gap_hi = min(seq_hi, max_seq)
        in_range = sorted(s for s in present if seq_lo <= s <= gap_hi)
        bounds = [seq_lo - 1, *in_range, gap_hi + 1]
        gaps: list[int] = []
        for left, right in zip(bounds, bounds[1:], strict=False):
            gaps.extend(range(left + 1, right))
            if len(gaps) >= 4096:
                break
        return gaps[:4096]

    def _load_active_approval(self, org: str, fp: str, now: float) -> dict[str, Any] | None:
        raw = self._client.get(self._approval_key(org, fp))
        text = _as_opt_text(raw)
        if text is None:
            return None
        parsed: dict[str, Any] = json.loads(text)
        return parsed if float(parsed["expires_at"]) > now else None

    def list_active_approvals(self, org_id: str = "default") -> list[dict[str, Any]]:
        org = normalize_org_id(org_id)
        now = time.time()
        with self._lock:
            fps = self._client.zrevrange(self._approvals_zset_key(org), 0, -1)
            items: list[dict[str, Any]] = []
            for raw_fp in fps:
                loaded = self._load_active_approval(org, _as_text(raw_fp), now)
                if loaded is not None:
                    items.append(loaded)
        items.sort(key=lambda item: float(item["created_at"]), reverse=True)
        return items[:100]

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
        outcome = self.reserve_execution(
            org_id=org,
            idempotency_key=idempotency_key,
            transaction_id=transaction_id,
            action_name=action_name,
            method=method,
            path=path,
            request_fingerprint=request_fingerprint,
            request_payload=request_payload,
            require_dry_run=False,
        )
        if outcome.lease_token is not None:
            self.commit_execution(
                org_id=org,
                idempotency_key=idempotency_key,
                lease_token=outcome.lease_token,
                pre_state_snapshot=pre_state_snapshot,
                status_code=status_code,
                response_body=response_body,
                response_media_type=response_media_type,
                response_headers=response_headers,
                response_raw_bytes=response_raw_bytes,
                consume_approval=False,
            )
        rec = self.get(idempotency_key, org_id=org)
        assert rec is not None
        return rec

    def _mark_single_rolled_back_unlocked(self, org: str, idempotency_key: str) -> None:
        rec_key = self._record_key(org, idempotency_key)
        text = _as_opt_text(self._client.get(rec_key))
        if text is None:
            return
        parsed: dict[str, Any] = json.loads(text)
        parsed["rolled_back"] = True
        self._client.set(rec_key, json.dumps(parsed, sort_keys=True), ex=_ttl_ex_seconds(self._record_ttl))

    def mark_rolled_back(self, idempotency_key: str, org_id: str = "default") -> None:
        org = normalize_org_id(org_id)
        with self._lock:
            self._mark_single_rolled_back_unlocked(org, idempotency_key)

    def mark_rolled_back_batch(self, idempotency_keys: Sequence[str], org_id: str = "default") -> None:
        org = normalize_org_id(org_id)
        with self._lock:
            for key in idempotency_keys:
                self._mark_single_rolled_back_unlocked(org, key)

    def _collect_org_keys_unlocked(self, org: str) -> list[str]:
        rec_ids = self._client.zrevrange(self._records_zset_key(org), 0, -1)
        app_fps = self._client.zrevrange(self._approvals_zset_key(org), 0, -1)
        keys = [self._seq_key(org), self._records_zset_key(org), self._approvals_zset_key(org)]
        keys.extend(self._record_key(org, _as_text(rid)) for rid in rec_ids)
        keys.extend(self._approval_key(org, _as_text(fp)) for fp in app_fps)
        return keys

    def clear(self) -> None:
        with self._lock:
            orgs_key = self._orgs_zset_key()
            orgs = self._client.zrevrange(orgs_key, 0, -1)
            to_delete: list[str] = [orgs_key]
            for raw_org in orgs:
                to_delete.extend(self._collect_org_keys_unlocked(_as_text(raw_org)))
            if to_delete:
                self._client.delete(*to_delete)

    def ping(self) -> bool:
        with self._lock:
            if self._closed:
                return False
            try:
                res = self._client.ping()
                return _interpret_ping(res)
            except Exception:
                return False

    def close(self) -> None:
        with self._lock:
            self._closed = True
            close_fn = getattr(self._client, "close", None)
            if callable(close_fn):
                close_fn()


def _interpret_ping(res: Any) -> bool:
    if isinstance(res, bytes):
        return res.upper() == b"PONG"
    if isinstance(res, str):
        return res.upper() == "PONG"
    return bool(res)


_CONFLICT_STATES: Final[dict[str, ReservationState]] = {
    "REPLAY": "REPLAY",
    "CONFLICT_PAYLOAD": "CONFLICT_PAYLOAD",
    "CONFLICT_ROLLED_BACK": "CONFLICT_ROLLED_BACK",
    "CONFLICT_IN_FLIGHT": "CONFLICT_IN_FLIGHT",
}


def _parse_conflict_state(state: str) -> ReservationState:
    return _CONFLICT_STATES.get(state, "CONFLICT_PAYLOAD")
