"""T4: record_seq + iter_records_range contract across local store impls.

Covers the Python InMemory + SQLite backends; Postgres/Redis are exercised by
the live-store lane in tests/env/test_live_stores.py when env vars are set.
"""

from __future__ import annotations

import pytest

from agent_native_sdk.distributed_stores import RedisIdempotencyStore
from agent_native_sdk.store import (
    IdempotencyStore,
    InMemoryIdempotencyStore,
    SQLiteIdempotencyStore,
    StoredIdempotencyRecord,
)


def _make_store(kind: str) -> IdempotencyStore:
    if kind == "sqlite":
        return SQLiteIdempotencyStore(":memory:")
    return InMemoryIdempotencyStore()


def _commit(store: IdempotencyStore, org: str, key: str) -> StoredIdempotencyRecord:
    outcome = store.reserve_execution(
        org_id=org,
        idempotency_key=key,
        transaction_id=None,
        action_name="act",
        method="POST",
        path="/x",
        request_fingerprint=f"fp_{org}_{key}",
        request_payload={"k": key},
        require_dry_run=False,
    )
    assert outcome.state == "RESERVED"
    assert store.commit_execution(
        org_id=org,
        idempotency_key=key,
        lease_token=outcome.lease_token,
        pre_state_snapshot={},
        status_code=200,
        response_body={"ok": True},
    )
    rec = store.get(key, org_id=org)
    assert rec is not None
    return rec


@pytest.mark.parametrize("kind", ["sqlite", "inmemory"])
def test_record_seq_monotonic_unique_positive(kind: str) -> None:
    store = _make_store(kind)
    seqs = [_commit(store, "org_a", f"k{i}").record_seq for i in range(4)]
    assert all(s > 0 for s in seqs)
    assert seqs == sorted(seqs)
    assert len(set(seqs)) == len(seqs)


@pytest.mark.parametrize("kind", ["sqlite", "inmemory"])
def test_iter_records_range_orders_and_paginates(kind: str) -> None:
    store = _make_store(kind)
    expected = [_commit(store, "org_a", f"k{i}") for i in range(5)]
    lo = min(r.record_seq for r in expected)
    hi = max(r.record_seq for r in expected)

    seen: list[int] = []
    cursor = lo
    while True:
        page = store.iter_records_range("org_a", cursor, hi, limit=2)
        assert page.gaps == []
        seen.extend(r.record_seq for r in page.records)
        if not page.records or page.next_since_seq > hi:
            break
        assert page.next_since_seq == page.records[-1].record_seq + 1
        cursor = page.next_since_seq

    assert seen == sorted(r.record_seq for r in expected)


@pytest.mark.parametrize("kind", ["sqlite", "inmemory"])
def test_iter_records_range_org_isolation(kind: str) -> None:
    store = _make_store(kind)
    a = _commit(store, "org_a", "ka")
    _commit(store, "org_b", "kb")
    page = store.iter_records_range("org_a", 0, 10_000)
    keys = [r.idempotency_key for r in page.records]
    assert "ka" in keys and "kb" not in keys
    assert all(r.org_id == "org_a" for r in page.records)
    assert a.record_seq in {r.record_seq for r in page.records}


@pytest.mark.parametrize("kind", ["sqlite", "inmemory"])
def test_iter_records_range_includes_rolled_back_and_empty(kind: str) -> None:
    store = _make_store(kind)
    rec = _commit(store, "org_a", "k1")
    store.mark_rolled_back("k1", org_id="org_a")
    page = store.iter_records_range("org_a", rec.record_seq, rec.record_seq)
    assert [r.idempotency_key for r in page.records] == ["k1"]
    assert page.records[0].rolled_back is True

    empty = store.iter_records_range("org_a", rec.record_seq + 100, rec.record_seq + 200)
    assert empty.records == []
    assert empty.next_since_seq == rec.record_seq + 100


@pytest.mark.parametrize("kind", ["sqlite", "inmemory"])
def test_iter_records_range_seq_lo_gt_hi_returns_empty(kind: str) -> None:
    store = _make_store(kind)
    _commit(store, "org_a", "k1")
    page = store.iter_records_range("org_a", 50, 10)
    assert page.records == []


def test_redis_seq_gaps_marks_ttl_expired_seq() -> None:
    # Redis records carry per-key TTLs; expired seqs must surface as explicit
    # gaps rather than silently skipping in the export stream.
    gaps = RedisIdempotencyStore._seq_gaps(1, 10, {1, 3, 4, 10}, "10")
    assert gaps == [2, 5, 6, 7, 8, 9]


def test_redis_seq_gaps_bounded_by_max_seq() -> None:
    # Seqs above the org counter's high-water mark were never issued — they
    # are not gaps.
    gaps = RedisIdempotencyStore._seq_gaps(1, 100, {1, 2}, "2")
    assert gaps == []


def test_redis_seq_gaps_empty_org() -> None:
    gaps = RedisIdempotencyStore._seq_gaps(1, 10, set(), None)
    assert gaps == []
