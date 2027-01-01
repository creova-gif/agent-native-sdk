"""EXP-E (D7/D11): versioned tool manifests + unsigned audit export.

Two governance primitives, both org-scoped and additive (new routes only —
config flip is the rollback):

- :class:`ManifestRegistry` persists versioned snapshots of the MCP tools
  manifest through a :class:`ManifestStore` (``DRAFT -> PUBLISHED ->
  SUPERSEDED``). Publish conflicts and rollbacks to unknown versions are
  rejected loudly; every transition is written to the store's event log.
- :class:`AuditExporter` streams ``IdempotencyStore.iter_records_range``
  pages into canonical JSONL, computes a per-entry SHA-256 plus a chained
  manifest digest, and records the export manifest in the event log so
  auditors can recompute integrity offline (``verify_export_files`` /
  ``python -m agent_native_sdk.manifest verify``). Signing is explicitly
  out of scope per D11 — the checksum manifest provides integrity to the
  holder, not authenticity.

Manifest events live in the manifest store's own event table (same backend
family as records); they are *not* written into the idempotency record
store so governance traffic never pollutes the mutation/rollback stream.
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import re
import sqlite3
import threading
import uuid
from collections.abc import Callable, Iterator
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from agent_native_sdk.security import redact_sensitive_data
from agent_native_sdk.store import IdempotencyStore, StoredIdempotencyRecord

MANIFEST_SCHEMA_VERSION = "agent-sdk-manifest/1"
EXPORT_SCHEMA_VERSION = "agent-sdk-audit-export/1"

#: Hard bound on a single export range — keeps checksum computation and
#: the manifest's per-entry hash list memory-safe (autoplan eng: stream
#: entries, never materialize unbounded ranges).
EXPORT_MAX_RANGE = 10_000

_SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z]+(?:\.[0-9A-Za-z]+)*)?$")
_SAFE_TOKEN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")

ManifestState = str  # "DRAFT" | "PUBLISHED" | "SUPERSEDED"


class ManifestError(Exception):
    """Typed manifest/export failure carrying an HTTP-facing error code."""

    def __init__(self, message: str, *, error_code: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.status_code = status_code


def _utcnow() -> str:
    return datetime.now(UTC).isoformat()


def validate_manifest_name(name: str) -> str:
    """Reject path-ish or oversized manifest names (S-10 traversal guard)."""
    if not _SAFE_TOKEN_RE.match(name):
        raise ManifestError(
            f"Invalid manifest name {name!r}: must match [A-Za-z0-9._-] and be <= 128 chars.",
            error_code="MANIFEST_INVALID_NAME",
            status_code=422,
        )
    return name


def validate_manifest_version(version: str) -> str:
    """Semver-shaped version string; path characters are impossible by regex."""
    if not _SEMVER_RE.match(version):
        raise ManifestError(
            f"Invalid manifest version {version!r}: expected semver MAJOR.MINOR.PATCH.",
            error_code="MANIFEST_INVALID_VERSION",
            status_code=422,
        )
    return version


@dataclass(slots=True)
class ManifestVersion:
    """One stored version of a named tool manifest."""

    org_id: str
    name: str
    version: str
    spec: dict[str, Any]
    state: ManifestState
    actor: str
    created_at: str
    published_at: str | None = None
    superseded_at: str | None = None


@dataclass(slots=True)
class ManifestEvent:
    """Audit event written by publish/rollback/export transitions."""

    id: int
    org_id: str
    kind: str
    ref_id: str | None
    detail: dict[str, Any]
    actor: str
    created_at: str


@runtime_checkable
class ManifestStore(Protocol):
    """Persistence contract for versioned manifests + governance events."""

    def publish(
        self,
        *,
        org_id: str,
        name: str,
        version: str,
        spec: dict[str, Any],
        actor: str,
    ) -> ManifestVersion: ...

    def rollback(
        self,
        *,
        org_id: str,
        name: str,
        version: str,
        actor: str,
    ) -> ManifestVersion: ...

    def get_version(self, org_id: str, name: str, version: str) -> ManifestVersion | None: ...

    def current(self, org_id: str, name: str) -> ManifestVersion | None: ...

    def list_versions(self, org_id: str, name: str) -> list[ManifestVersion]: ...

    def record_event(
        self,
        *,
        org_id: str,
        kind: str,
        ref_id: str | None,
        detail: dict[str, Any],
        actor: str,
    ) -> int: ...

    def list_events(self, org_id: str, *, kind: str | None = None, limit: int = 50) -> list[ManifestEvent]: ...

    def ping(self) -> bool: ...

    def close(self) -> None: ...


def _spec_tool_names(spec: dict[str, Any]) -> dict[str, dict[str, Any]]:
    tools = spec.get("tools")
    if not isinstance(tools, list):
        return {}
    out: dict[str, dict[str, Any]] = {}
    for tool in tools:
        if isinstance(tool, dict) and isinstance(tool.get("name"), str):
            out[tool["name"]] = tool
    return out


def diff_manifest_specs(base: dict[str, Any], target: dict[str, Any]) -> dict[str, Any]:
    """Tool-level diff between two manifest spec snapshots."""
    base_tools = _spec_tool_names(base)
    target_tools = _spec_tool_names(target)
    added = sorted(set(target_tools) - set(base_tools))
    removed = sorted(set(base_tools) - set(target_tools))
    changed = sorted(
        name
        for name in set(base_tools) & set(target_tools)
        if json.dumps(base_tools[name], sort_keys=True, default=str)
        != json.dumps(target_tools[name], sort_keys=True, default=str)
    )
    return {"added": added, "removed": removed, "changed": changed}


class InMemoryManifestStore:
    """Zero-dependency manifest store for tests and stateless edge deploys."""

    def __init__(self, *, max_versions_per_name: int = 500, max_events: int = 10_000) -> None:
        self._versions: dict[tuple[str, str, str], ManifestVersion] = {}
        self._events: list[ManifestEvent] = []
        self._next_event_id = 1
        self._max_versions = max_versions_per_name
        self._max_events = max_events
        self._lock = threading.RLock()
        self._closed = False

    def _check_open(self) -> None:
        if self._closed:
            raise RuntimeError("Manifest store is closed.")

    def publish(
        self,
        *,
        org_id: str,
        name: str,
        version: str,
        spec: dict[str, Any],
        actor: str,
    ) -> ManifestVersion:
        self._check_open()
        with self._lock:
            key = (org_id, name, version)
            existing = self._versions.get(key)
            if existing is not None:
                raise ManifestError(
                    f"Manifest {name!r} version {version!r} already exists for org {org_id!r}.",
                    error_code="MANIFEST_VERSION_CONFLICT",
                    status_code=409,
                )
            now = _utcnow()
            for mv in self._versions.values():
                if mv.org_id == org_id and mv.name == name and mv.state == "PUBLISHED":
                    mv.state = "SUPERSEDED"
                    mv.superseded_at = now
            mv = ManifestVersion(
                org_id=org_id,
                name=name,
                version=version,
                spec=dict(spec),
                state="PUBLISHED",
                actor=actor,
                created_at=now,
                published_at=now,
            )
            self._versions[key] = mv
            self._record_event_tx(org_id=org_id, kind="publish", ref_id=f"{name}@{version}", detail={"state": "PUBLISHED"}, actor=actor)
            return mv

    def rollback(
        self,
        *,
        org_id: str,
        name: str,
        version: str,
        actor: str,
    ) -> ManifestVersion:
        self._check_open()
        with self._lock:
            target = self._versions.get((org_id, name, version))
            if target is None:
                raise ManifestError(
                    f"Manifest {name!r} has no version {version!r} to roll back to.",
                    error_code="MANIFEST_VERSION_NOT_FOUND",
                    status_code=404,
                )
            current = self.current(org_id, name)
            if current is not None and current.version == version and current.state == "PUBLISHED":
                raise ManifestError(
                    f"Manifest {name!r} version {version!r} is already current.",
                    error_code="MANIFEST_ALREADY_CURRENT",
                    status_code=409,
                )
            now = _utcnow()
            if current is not None:
                current.state = "SUPERSEDED"
                current.superseded_at = now
            target.state = "PUBLISHED"
            target.published_at = now
            target.superseded_at = None
            self._record_event_tx(org_id=org_id, kind="rollback", ref_id=f"{name}@{version}", detail={"state": "PUBLISHED"}, actor=actor)
            return target

    def get_version(self, org_id: str, name: str, version: str) -> ManifestVersion | None:
        self._check_open()
        return self._versions.get((org_id, name, version))

    def current(self, org_id: str, name: str) -> ManifestVersion | None:
        self._check_open()
        with self._lock:
            for mv in self._versions.values():
                if mv.org_id == org_id and mv.name == name and mv.state == "PUBLISHED":
                    return mv
            return None

    def list_versions(self, org_id: str, name: str) -> list[ManifestVersion]:
        self._check_open()
        with self._lock:
            versions = [mv for mv in self._versions.values() if mv.org_id == org_id and mv.name == name]
            versions.sort(key=lambda mv: mv.created_at)
            return versions[-self._max_versions :]

    def record_event(
        self,
        *,
        org_id: str,
        kind: str,
        ref_id: str | None,
        detail: dict[str, Any],
        actor: str,
    ) -> int:
        self._check_open()
        with self._lock:
            return self._record_event_tx(org_id=org_id, kind=kind, ref_id=ref_id, detail=detail, actor=actor)

    def _record_event_tx(
        self,
        *,
        org_id: str,
        kind: str,
        ref_id: str | None,
        detail: dict[str, Any],
        actor: str,
    ) -> int:
        event = ManifestEvent(
            id=self._next_event_id,
            org_id=org_id,
            kind=kind,
            ref_id=ref_id,
            detail=dict(detail),
            actor=actor,
            created_at=_utcnow(),
        )
        self._next_event_id += 1
        self._events.append(event)
        if len(self._events) > self._max_events:
            del self._events[: len(self._events) - self._max_events]
        return event.id

    def list_events(self, org_id: str, *, kind: str | None = None, limit: int = 50) -> list[ManifestEvent]:
        self._check_open()
        with self._lock:
            events = [e for e in self._events if e.org_id == org_id and (kind is None or e.kind == kind)]
            return events[-limit:][::-1]

    def ping(self) -> bool:
        return not self._closed

    def close(self) -> None:
        self._closed = True


_MANIFESTS_DDL = """
CREATE TABLE IF NOT EXISTS sdk_manifests (
    org_id TEXT NOT NULL,
    name TEXT NOT NULL,
    version TEXT NOT NULL,
    spec_json TEXT NOT NULL,
    state TEXT NOT NULL,
    actor TEXT NOT NULL,
    created_at TEXT NOT NULL,
    published_at TEXT,
    superseded_at TEXT,
    PRIMARY KEY (org_id, name, version)
);
CREATE TABLE IF NOT EXISTS sdk_manifest_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    org_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    ref_id TEXT,
    detail_json TEXT NOT NULL,
    actor TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sdk_manifest_events_org ON sdk_manifest_events(org_id, id);
"""


class SQLiteManifestStore:
    """Persistent manifest store — same SQLite WAL family as the record store."""

    def __init__(self, db_path: str = ":memory:") -> None:
        self._db_path = db_path
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(db_path, check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.execute("PRAGMA busy_timeout=1000")
        with self._lock:
            self._conn.executescript(_MANIFESTS_DDL)
        self._closed = False

    def _check_open(self) -> None:
        if self._closed:
            raise RuntimeError("Manifest store is closed.")

    def _run_write_tx(self, fn: Callable[[], ManifestVersion]) -> ManifestVersion:
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                result = fn()
                self._conn.execute("COMMIT")
                return result
            except Exception:
                if self._conn.in_transaction:
                    self._conn.execute("ROLLBACK")
                raise

    @staticmethod
    def _row_to_version(row: sqlite3.Row) -> ManifestVersion:
        return ManifestVersion(
            org_id=str(row["org_id"]),
            name=str(row["name"]),
            version=str(row["version"]),
            spec=json.loads(str(row["spec_json"])),
            state=str(row["state"]),
            actor=str(row["actor"]),
            created_at=str(row["created_at"]),
            published_at=row["published_at"],
            superseded_at=row["superseded_at"],
        )

    def publish(
        self,
        *,
        org_id: str,
        name: str,
        version: str,
        spec: dict[str, Any],
        actor: str,
    ) -> ManifestVersion:
        self._check_open()

        def _tx() -> ManifestVersion:
            existing = self._conn.execute(
                "SELECT 1 FROM sdk_manifests WHERE org_id=? AND name=? AND version=?",
                (org_id, name, version),
            ).fetchone()
            if existing is not None:
                raise ManifestError(
                    f"Manifest {name!r} version {version!r} already exists for org {org_id!r}.",
                    error_code="MANIFEST_VERSION_CONFLICT",
                    status_code=409,
                )
            now = _utcnow()
            self._conn.execute(
                "UPDATE sdk_manifests SET state='SUPERSEDED', superseded_at=? "
                "WHERE org_id=? AND name=? AND state='PUBLISHED'",
                (now, org_id, name),
            )
            self._conn.execute(
                "INSERT INTO sdk_manifests (org_id, name, version, spec_json, state, actor, "
                "created_at, published_at) VALUES (?,?,?,?,?,?,?,?)",
                (
                    org_id,
                    name,
                    version,
                    json.dumps(spec, sort_keys=True, default=str),
                    "PUBLISHED",
                    actor,
                    now,
                    now,
                ),
            )
            self._record_event_tx(org_id=org_id, kind="publish", ref_id=f"{name}@{version}", detail={"state": "PUBLISHED"}, actor=actor)
            row = self._conn.execute(
                "SELECT * FROM sdk_manifests WHERE org_id=? AND name=? AND version=?",
                (org_id, name, version),
            ).fetchone()
            assert row is not None
            return self._row_to_version(row)

        return self._run_write_tx(_tx)

    def rollback(
        self,
        *,
        org_id: str,
        name: str,
        version: str,
        actor: str,
    ) -> ManifestVersion:
        self._check_open()

        def _tx() -> ManifestVersion:
            row = self._conn.execute(
                "SELECT * FROM sdk_manifests WHERE org_id=? AND name=? AND version=?",
                (org_id, name, version),
            ).fetchone()
            if row is None:
                raise ManifestError(
                    f"Manifest {name!r} has no version {version!r} to roll back to.",
                    error_code="MANIFEST_VERSION_NOT_FOUND",
                    status_code=404,
                )
            cur = self.current(org_id, name)
            if cur is not None and cur.version == version:
                raise ManifestError(
                    f"Manifest {name!r} version {version!r} is already current.",
                    error_code="MANIFEST_ALREADY_CURRENT",
                    status_code=409,
                )
            now = _utcnow()
            self._conn.execute(
                "UPDATE sdk_manifests SET state='SUPERSEDED', superseded_at=? "
                "WHERE org_id=? AND name=? AND state='PUBLISHED'",
                (now, org_id, name),
            )
            self._conn.execute(
                "UPDATE sdk_manifests SET state='PUBLISHED', published_at=?, superseded_at=NULL "
                "WHERE org_id=? AND name=? AND version=?",
                (now, org_id, name, version),
            )
            self._record_event_tx(org_id=org_id, kind="rollback", ref_id=f"{name}@{version}", detail={"state": "PUBLISHED"}, actor=actor)
            out = self._conn.execute(
                "SELECT * FROM sdk_manifests WHERE org_id=? AND name=? AND version=?",
                (org_id, name, version),
            ).fetchone()
            assert out is not None
            return self._row_to_version(out)

        return self._run_write_tx(_tx)

    def get_version(self, org_id: str, name: str, version: str) -> ManifestVersion | None:
        self._check_open()
        row = self._conn.execute(
            "SELECT * FROM sdk_manifests WHERE org_id=? AND name=? AND version=?",
            (org_id, name, version),
        ).fetchone()
        return self._row_to_version(row) if row is not None else None

    def current(self, org_id: str, name: str) -> ManifestVersion | None:
        self._check_open()
        row = self._conn.execute(
            "SELECT * FROM sdk_manifests WHERE org_id=? AND name=? AND state='PUBLISHED'",
            (org_id, name),
        ).fetchone()
        return self._row_to_version(row) if row is not None else None

    def list_versions(self, org_id: str, name: str) -> list[ManifestVersion]:
        self._check_open()
        rows = self._conn.execute(
            "SELECT * FROM sdk_manifests WHERE org_id=? AND name=? ORDER BY created_at, rowid",
            (org_id, name),
        ).fetchall()
        return [self._row_to_version(r) for r in rows]

    def record_event(
        self,
        *,
        org_id: str,
        kind: str,
        ref_id: str | None,
        detail: dict[str, Any],
        actor: str,
    ) -> int:
        self._check_open()
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                event_id = self._record_event_tx(org_id=org_id, kind=kind, ref_id=ref_id, detail=detail, actor=actor)
                self._conn.execute("COMMIT")
                return event_id
            except Exception:
                if self._conn.in_transaction:
                    self._conn.execute("ROLLBACK")
                raise

    def _record_event_tx(
        self,
        *,
        org_id: str,
        kind: str,
        ref_id: str | None,
        detail: dict[str, Any],
        actor: str,
    ) -> int:
        cur = self._conn.execute(
            "INSERT INTO sdk_manifest_events (org_id, kind, ref_id, detail_json, actor, created_at) "
            "VALUES (?,?,?,?,?,?)",
            (org_id, kind, ref_id, json.dumps(detail, sort_keys=True, default=str), actor, _utcnow()),
        )
        return int(cur.lastrowid or 0)

    def list_events(self, org_id: str, *, kind: str | None = None, limit: int = 50) -> list[ManifestEvent]:
        self._check_open()
        if kind is None:
            rows = self._conn.execute(
                "SELECT * FROM sdk_manifest_events WHERE org_id=? ORDER BY id DESC LIMIT ?",
                (org_id, limit),
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM sdk_manifest_events WHERE org_id=? AND kind=? ORDER BY id DESC LIMIT ?",
                (org_id, kind, limit),
            ).fetchall()
        return [
            ManifestEvent(
                id=int(r["id"]),
                org_id=str(r["org_id"]),
                kind=str(r["kind"]),
                ref_id=r["ref_id"],
                detail=json.loads(str(r["detail_json"])),
                actor=str(r["actor"]),
                created_at=str(r["created_at"]),
            )
            for r in rows
        ]

    def ping(self) -> bool:
        try:
            self._conn.execute("SELECT 1")
            return not self._closed
        except sqlite3.Error:
            return False

    def close(self) -> None:
        self._closed = True
        with self._lock:
            self._conn.close()


class ManifestRegistry:
    """Validated facade over a :class:`ManifestStore`.

    ``spec_provider`` supplies the default snapshot (the SDK's current
    ``generate_mcp_manifest`` dump); callers may pass an explicit spec.
    """

    def __init__(
        self,
        store: ManifestStore,
        *,
        spec_provider: Callable[[], dict[str, Any]] | None = None,
    ) -> None:
        self._store = store
        self._spec_provider = spec_provider

    @property
    def store(self) -> ManifestStore:
        return self._store

    def publish(
        self,
        *,
        org_id: str,
        name: str,
        version: str,
        spec: dict[str, Any] | None = None,
        actor: str = "",
    ) -> ManifestVersion:
        name = validate_manifest_name(name)
        version = validate_manifest_version(version)
        resolved = spec if spec is not None else (self._spec_provider() if self._spec_provider else {})
        return self._store.publish(org_id=org_id, name=name, version=version, spec=resolved, actor=actor)

    def rollback(self, *, org_id: str, name: str, version: str, actor: str = "") -> ManifestVersion:
        name = validate_manifest_name(name)
        version = validate_manifest_version(version)
        return self._store.rollback(org_id=org_id, name=name, version=version, actor=actor)

    def get_version(self, org_id: str, name: str, version: str) -> ManifestVersion | None:
        return self._store.get_version(org_id, name, version)

    def current(self, org_id: str, name: str) -> ManifestVersion | None:
        return self._store.current(org_id, name)

    def list_versions(self, org_id: str, name: str) -> list[ManifestVersion]:
        return self._store.list_versions(org_id, name)

    def diff(self, org_id: str, name: str, *, base_version: str, target_version: str) -> dict[str, Any]:
        name = validate_manifest_name(name)
        base_version = validate_manifest_version(base_version)
        target_version = validate_manifest_version(target_version)
        base = self._store.get_version(org_id, name, base_version)
        target = self._store.get_version(org_id, name, target_version)
        if base is None:
            raise ManifestError(
                f"Manifest {name!r} has no version {base_version!r}.",
                error_code="MANIFEST_VERSION_NOT_FOUND",
                status_code=404,
            )
        if target is None:
            raise ManifestError(
                f"Manifest {name!r} has no version {target_version!r}.",
                error_code="MANIFEST_VERSION_NOT_FOUND",
                status_code=404,
            )
        return diff_manifest_specs(base.spec, target.spec)


# ---------------------------------------------------------------------------
# Audit export (EXP-E / D11: unsigned JSONL + SHA-256 checksum manifest)
# ---------------------------------------------------------------------------


def _record_to_entry(record: StoredIdempotencyRecord) -> dict[str, Any]:
    """Deterministic JSON-safe projection of a stored record.

    ``response_raw_bytes`` is replaced by its SHA-256 + length so the export
    stays compact while remaining integrity-bound to the stored bytes.
    """
    entry = asdict(record)
    for field_name in ("request_payload", "pre_state_snapshot", "response_body"):
        if field_name in entry:
            entry[field_name] = redact_sensitive_data(entry[field_name])
    raw = entry.pop("response_raw_bytes", None)
    if raw is not None:
        entry["response_raw_bytes_sha256"] = hashlib.sha256(raw).hexdigest()
        entry["response_raw_bytes_len"] = len(raw)
    return entry


def serialize_record_line(record: StoredIdempotencyRecord) -> bytes:
    """Canonical JSONL line bytes for one record (sorted keys, compact)."""
    payload = json.dumps(_record_to_entry(record), sort_keys=True, separators=(",", ":"), default=str)
    return payload.encode("utf-8")


def _iter_range_pages(
    store: IdempotencyStore,
    org_id: str,
    seq_lo: int,
    seq_hi: int,
    *,
    page_size: int = 500,
) -> Iterator[list[StoredIdempotencyRecord]]:
    cursor = seq_lo
    pending: list[int] = []
    while cursor <= seq_hi:
        page = store.iter_records_range(org_id, cursor, seq_hi, limit=page_size)
        if not page.records:
            break
        committed = [r for r in page.records if r.status == "COMMITTED"]
        pending.extend(
            r.record_seq for r in page.records if r.status != "COMMITTED"
        )
        if committed:
            yield committed
        nxt = page.next_since_seq
        if nxt <= cursor:
            # Defensive: the contract guarantees progress via last seq + 1;
            # bail rather than loop forever if a backend violates it.
            break
        cursor = nxt
    yield from _rescan_pending_seqs(store, org_id, pending)


def _rescan_pending_seqs(
    store: IdempotencyStore,
    org_id: str,
    pending: list[int],
) -> Iterator[list[StoredIdempotencyRecord]]:
    # Rescan seqs that were non-committed during the sweep — seqs are
    # assigned at reserve time, so a record committing mid-export lands
    # below the advanced watermark and would otherwise be silently lost.
    for seq in sorted(set(pending)):
        rescan = store.iter_records_range(org_id, seq, seq, limit=1)
        rec = rescan.records[0] if rescan.records else None
        if rec is not None and rec.status == "COMMITTED":
            yield [rec]


def iter_export_lines(
    store: IdempotencyStore,
    org_id: str,
    seq_lo: int,
    seq_hi: int,
) -> Iterator[bytes]:
    """Yield canonical JSONL line bytes for committed records in ``[seq_lo, seq_hi]``.

    Entries arrive in ``record_seq`` order; a record that commits mid-export
    below the advanced watermark is appended after a pending-seq rescan, so
    ordering is seq order up to scan end plus recovered entries at the tail.
    """
    for records in _iter_range_pages(store, org_id, seq_lo, seq_hi):
        for record in records:
            yield serialize_record_line(record) + b"\n"


def sign_export_manifest(manifest: dict[str, Any], signing_key: str) -> dict[str, Any]:
    """Attach an HMAC-SHA256 ``signature`` block to a manifest dict.

    Signs the canonical JSON of the manifest *without* the signature
    field — verifiers recompute over the same canonical form. ``key_id``
    fingerprints the key so rotations stay identifiable without exposing
    the secret. Mutates and returns ``manifest``.
    """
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
    return manifest


def _export_manifest_dict(
    *,
    export_id: str,
    org_id: str,
    seq_lo: int,
    seq_hi: int,
    entry_hashes: list[str],
    actor: str,
    signing_key: str | None = None,
) -> dict[str, Any]:
    chain = hashlib.sha256("".join(entry_hashes).encode("ascii")).hexdigest()
    manifest = {
        "schema_version": EXPORT_SCHEMA_VERSION,
        "export_id": export_id,
        "org_id": org_id,
        "seq_lo": seq_lo,
        "seq_hi": seq_hi,
        "count": len(entry_hashes),
        "entry_sha256": entry_hashes,
        "chain_sha256": chain,
        "algorithm": "sha256",
        "integrity_note": "unsigned export per D11 — recompute verifies integrity, not authenticity",
        "exported_by": actor,
        "exported_at": _utcnow(),
    }
    if signing_key:
        sign_export_manifest(manifest, signing_key)
    return manifest


def build_export_manifest(
    store: IdempotencyStore,
    *,
    org_id: str,
    seq_lo: int,
    seq_hi: int,
    actor: str,
    signing_key: str | None = None,
) -> dict[str, Any]:
    """Stream the range once to compute per-entry + chained SHA-256 digests.

    Memory stays bounded by the page size plus the bounded per-entry hash
    list (``EXPORT_MAX_RANGE`` caps the range). Empty ranges produce a
    valid zero-count manifest.

    Note: this is a *snapshot* manifest — callers that also emit the JSONL
    bytes should prefer :meth:`AuditExporter.iter_lines_and_record`, which
    hashes the exact bytes it yields in a single pass so a mid-export record
    mutation cannot desync the manifest from the emitted stream.
    """
    entry_hashes: list[str] = []
    for line in iter_export_lines(store, org_id, seq_lo, seq_hi):
        entry_hashes.append(hashlib.sha256(line).hexdigest())
    return _export_manifest_dict(
        export_id=uuid.uuid4().hex,
        org_id=org_id,
        seq_lo=seq_lo,
        seq_hi=seq_hi,
        entry_hashes=entry_hashes,
        actor=actor,
        signing_key=signing_key,
    )


def validate_export_range(seq_lo: int, seq_hi: int) -> tuple[int, int]:
    """Bound the requested range; returns normalized (lo, hi)."""
    if seq_lo < 1 or seq_hi < seq_lo:
        raise ManifestError(
            "Export range requires 1 <= from_seq <= to_seq.",
            error_code="EXPORT_RANGE_INVALID",
            status_code=400,
        )
    if seq_hi - seq_lo + 1 > EXPORT_MAX_RANGE:
        raise ManifestError(
            f"Export range exceeds EXPORT_MAX_RANGE={EXPORT_MAX_RANGE} records.",
            error_code="EXPORT_RANGE_TOO_LARGE",
            status_code=400,
        )
    return seq_lo, seq_hi


def record_export_event(
    manifest_store: ManifestStore,
    manifest: dict[str, Any],
    *,
    actor: str,
) -> None:
    """Persist the export manifest in the governance event log (audited)."""
    manifest_store.record_event(
        org_id=str(manifest["org_id"]),
        kind="export",
        ref_id=str(manifest["export_id"]),
        detail=manifest,
        actor=actor,
    )


def find_export_manifest(manifest_store: ManifestStore, org_id: str, export_id: str) -> dict[str, Any] | None:
    """Look up a previously recorded export manifest by its export_id."""
    for event in manifest_store.list_events(org_id, kind="export", limit=500):
        if event.ref_id == export_id:
            return event.detail
    return None


def _sanitize_filename_token(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]", "_", value)
    return cleaned[:96] or "export"


def write_export_files(
    store: IdempotencyStore,
    manifest_store: ManifestStore,
    *,
    org_id: str,
    seq_lo: int,
    seq_hi: int,
    out_dir: str | Path,
    actor: str,
) -> tuple[Path, Path]:
    """Write ``<org>-<lo>-<hi>-<export_id12>.jsonl`` + ``.manifest.json`` to ``out_dir``.

    Single-pass semantics: each JSONL line is hashed as it is written, so
    the manifest always describes the exact bytes on disk even if a record
    mutates mid-export. Abort semantics: a mid-range store failure deletes
    the partial JSONL and writes no manifest, so nothing claims completeness
    for an incomplete export.
    """
    seq_lo, seq_hi = validate_export_range(seq_lo, seq_hi)
    export_id = uuid.uuid4().hex
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    stem = f"{_sanitize_filename_token(org_id)}-{seq_lo}-{seq_hi}-{export_id[:12]}"
    jsonl_path = out / f"{stem}.jsonl"
    manifest_path = out / f"{stem}.manifest.json"
    entry_hashes: list[str] = []
    try:
        with jsonl_path.open("wb") as fh:
            for line in iter_export_lines(store, org_id, seq_lo, seq_hi):
                fh.write(line)
                entry_hashes.append(hashlib.sha256(line).hexdigest())
    except Exception:
        jsonl_path.unlink(missing_ok=True)
        raise
    manifest = _export_manifest_dict(
        export_id=export_id,
        org_id=org_id,
        seq_lo=seq_lo,
        seq_hi=seq_hi,
        entry_hashes=entry_hashes,
        actor=actor,
    )
    manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    record_export_event(manifest_store, manifest, actor=actor)
    return jsonl_path, manifest_path


@dataclass(slots=True)
class ExportVerifyResult:
    """Outcome of recomputing an export's checksum manifest offline."""

    ok: bool
    entries_checked: int
    errors: list[str] = field(default_factory=list)


def _compute_entry_hashes(jsonl_path: Path) -> tuple[list[str], str | None]:
    """Stream the JSONL file once, returning per-line SHA-256 digests."""
    hashes: list[str] = []
    try:
        with jsonl_path.open("rb") as fh:
            for raw_line in fh:
                line = raw_line.rstrip(b"\n")
                if not line:
                    continue
                hashes.append(hashlib.sha256(line + b"\n").hexdigest())
    except OSError as exc:
        return hashes, f"cannot read export: {exc}"
    return hashes, None


def _manifest_expectations(manifest: dict[str, Any]) -> tuple[list[Any] | None, str | None, int | None, str | None]:
    hashes = manifest.get("entry_sha256")
    chain = manifest.get("chain_sha256")
    count = manifest.get("count")
    if not isinstance(hashes, list) or not isinstance(chain, str):
        return None, None, None, "manifest missing entry_sha256/chain_sha256"
    return hashes, chain, count if isinstance(count, int) else None, None


def verify_export_files(jsonl_path: str | Path, manifest_path: str | Path) -> ExportVerifyResult:
    """Recompute per-entry + chain SHA-256 digests and compare to the manifest.

    Detects byte-level tampering, truncation, and reordering. This verifies
    *integrity* only — per D11 the export is unsigned, so authenticity is
    the holder's responsibility.
    """
    manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    expected_hashes, expected_chain, expected_count, manifest_err = _manifest_expectations(manifest)
    if manifest_err is not None or expected_hashes is None or expected_chain is None:
        return ExportVerifyResult(ok=False, entries_checked=0, errors=[manifest_err or "bad manifest"])

    computed, read_err = _compute_entry_hashes(Path(jsonl_path))
    if read_err is not None:
        return ExportVerifyResult(ok=False, entries_checked=0, errors=[read_err])

    errors = _verify_digests(computed, expected_hashes, expected_chain, expected_count)
    return ExportVerifyResult(ok=not errors, entries_checked=len(computed), errors=errors)


def _verify_digests(
    computed: list[str],
    expected_hashes: list[Any],
    expected_chain: str,
    expected_count: int | None,
) -> list[str]:
    errors: list[str] = []
    if expected_count is not None and expected_count != len(computed):
        errors.append(f"count mismatch: manifest={expected_count} file={len(computed)}")
    errors.extend(_entry_hash_errors(computed, expected_hashes))
    chain = hashlib.sha256("".join(computed).encode("ascii")).hexdigest()
    if chain != expected_chain:
        errors.append("chain_sha256 mismatch")
    return errors


def _entry_hash_errors(computed: list[str], expected_hashes: list[Any]) -> list[str]:
    if len(expected_hashes) != len(computed):
        return [f"entry list length mismatch: manifest={len(expected_hashes)} file={len(computed)}"]
    for idx, (exp, act) in enumerate(zip(expected_hashes, computed, strict=False)):
        if exp != act:
            return [f"entry {idx} sha256 mismatch"]
    return []


def _cli_verify(args: argparse.Namespace) -> int:
    jsonl_path = Path(args.jsonl)
    manifest_path = Path(args.manifest) if args.manifest else None
    if manifest_path is None:
        candidates = sorted(jsonl_path.parent.glob("*.manifest.json"))
        if len(candidates) != 1:
            print(f"error: expected exactly one *.manifest.json next to {jsonl_path}, found {len(candidates)}")
            return 2
        manifest_path = candidates[0]
    result = verify_export_files(jsonl_path, manifest_path)
    if result.ok:
        print(f"OK: {result.entries_checked} entries verified against {manifest_path}")
        return 0
    print(f"FAILED: {result.entries_checked} entries checked")
    for err in result.errors:
        print(f"  - {err}")
    return 1


def main(argv: list[str] | None = None) -> int:
    """Auditor-facing verify CLI: ``python -m agent_native_sdk.manifest verify``."""
    parser = argparse.ArgumentParser(prog="agent_native_sdk.manifest", description="Verify audit export integrity.")
    sub = parser.add_subparsers(dest="command", required=True)
    verify = sub.add_parser("verify", help="Recompute SHA-256 manifest for an export JSONL file.")
    verify.add_argument("jsonl", help="Path to the export .jsonl file")
    verify.add_argument("--manifest", help="Path to the .manifest.json (auto-detected if omitted)")
    args = parser.parse_args(argv)
    if args.command == "verify":
        return _cli_verify(args)
    return 2


if __name__ == "__main__":  # pragma: no cover - CLI entry
    raise SystemExit(main())


@dataclass(slots=True)
class AuditExporter:
    """Facade binding an ``IdempotencyStore`` + ``ManifestStore`` for exports.

    ``signing_key`` (optional) attaches an HMAC-SHA256 ``signature`` block
    to every emitted manifest — authenticity on top of the integrity chain.
    """

    record_store: IdempotencyStore
    manifest_store: ManifestStore
    signing_key: str | None = None

    def build_manifest(self, *, org_id: str, seq_lo: int, seq_hi: int, actor: str) -> dict[str, Any]:
        seq_lo, seq_hi = validate_export_range(seq_lo, seq_hi)
        return build_export_manifest(
            self.record_store, org_id=org_id, seq_lo=seq_lo, seq_hi=seq_hi,
            actor=actor, signing_key=self.signing_key,
        )

    def iter_lines(self, org_id: str, seq_lo: int, seq_hi: int) -> Iterator[bytes]:
        seq_lo, seq_hi = validate_export_range(seq_lo, seq_hi)
        return iter_export_lines(self.record_store, org_id, seq_lo, seq_hi)

    def export_and_record(self, *, org_id: str, seq_lo: int, seq_hi: int, actor: str) -> dict[str, Any]:
        """Build the manifest and persist it as an audited export event."""
        manifest = self.build_manifest(org_id=org_id, seq_lo=seq_lo, seq_hi=seq_hi, actor=actor)
        record_export_event(self.manifest_store, manifest, actor=actor)
        return manifest

    def iter_lines_and_record(
        self, *, org_id: str, seq_lo: int, seq_hi: int, actor: str
    ) -> tuple[str, Iterator[bytes]]:
        """Single-pass streaming export for HTTP responses.

        Returns ``(export_id, line_iterator)``. Each yielded line is hashed
        as it streams; the checksum manifest is written to the event log
        only if the iterator runs to completion — a mid-stream store
        failure or client disconnect leaves no manifest claiming a partial
        export is complete. ``export_id`` is known upfront so callers can
        advertise it in response headers; ``count``/``chain_sha256`` become
        available via the exports endpoints after the stream finishes.
        """
        seq_lo, seq_hi = validate_export_range(seq_lo, seq_hi)
        export_id = uuid.uuid4().hex
        entry_hashes: list[str] = []

        def _lines() -> Iterator[bytes]:
            completed = False
            try:
                for line in iter_export_lines(self.record_store, org_id, seq_lo, seq_hi):
                    entry_hashes.append(hashlib.sha256(line).hexdigest())
                    yield line
                completed = True
            finally:
                if completed:
                    record_export_event(
                        self.manifest_store,
                        _export_manifest_dict(
                            export_id=export_id,
                            org_id=org_id,
                            seq_lo=seq_lo,
                            seq_hi=seq_hi,
                            entry_hashes=entry_hashes,
                            actor=actor,
                            signing_key=self.signing_key,
                        ),
                        actor=actor,
                    )

        return export_id, _lines()


__all__ = [
    "EXPORT_MAX_RANGE",
    "EXPORT_SCHEMA_VERSION",
    "sign_export_manifest",
    "MANIFEST_SCHEMA_VERSION",
    "AuditExporter",
    "ExportVerifyResult",
    "InMemoryManifestStore",
    "ManifestError",
    "ManifestEvent",
    "ManifestRegistry",
    "ManifestState",
    "ManifestStore",
    "ManifestVersion",
    "SQLiteManifestStore",
    "build_export_manifest",
    "diff_manifest_specs",
    "find_export_manifest",
    "iter_export_lines",
    "main",
    "record_export_event",
    "serialize_record_line",
    "validate_export_range",
    "validate_manifest_name",
    "validate_manifest_version",
    "verify_export_files",
    "write_export_files",
]
