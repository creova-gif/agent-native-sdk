"""T5 lane (c): live Postgres / Redis contract lane.

Runs a core IdempotencyStore lifecycle contract against real services when
environment variables are provided; skips cleanly otherwise.

    AGENT_SDK_TEST_PG_DSN=postgresql://user:pass@localhost:5432/agent_sdk \
    AGENT_SDK_TEST_REDIS_URL=redis://localhost:6379/1 \
        pytest tests/env/test_live_stores.py

Local services: `docker compose -f tests/env/docker-compose.yml up -d`.
This lane MUST stay green before T3/T4 mutate distributed_stores.py
(autoplan eng sequencing).
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from typing import Any

import pytest

from agent_native_sdk.store import IdempotencyStore

PG_DSN = os.environ.get("AGENT_SDK_TEST_PG_DSN")
REDIS_URL = os.environ.get("AGENT_SDK_TEST_REDIS_URL")

requires_live = pytest.mark.skipif(
    not (PG_DSN or REDIS_URL),
    reason="set AGENT_SDK_TEST_PG_DSN / AGENT_SDK_TEST_REDIS_URL to run the live-store lane",
)


def _exercise_contract(store: IdempotencyStore) -> None:
    """Core lifecycle shared by every store backend."""
    org = f"env-lane-{uuid.uuid4().hex[:8]}"
    key = f"key-{uuid.uuid4().hex[:8]}"
    fp = f"fp-{uuid.uuid4().hex[:8]}"

    assert store.ping() is True
    store.record_dry_run_approval(fp, org_id=org)
    assert store.has_dry_run_approval(fp, org_id=org) is True

    outcome = store.reserve_execution(
        org_id=org,
        idempotency_key=key,
        transaction_id="tx-env-lane",
        action_name="env_lane_action",
        method="POST",
        path="/env-lane",
        request_fingerprint=fp,
        request_payload={"n": 1},
        require_dry_run=True,
    )
    assert outcome.state == "RESERVED", outcome.state
    lease = outcome.lease_token
    assert lease

    committed = store.commit_execution(
        org_id=org,
        idempotency_key=key,
        lease_token=lease,
        pre_state_snapshot={"prior": None},
        status_code=200,
        response_body={"ok": True},
        response_headers=[("content-type", "application/json")],
        actor_sub="env-agent",
        actor_act="env-delegate",
    )
    assert committed is True

    record = store.get(key, org_id=org)
    assert record is not None
    assert record.status == "COMMITTED"
    assert record.rolled_back is False
    assert record.response_body == {"ok": True}
    assert record.transaction_id == "tx-env-lane"
    assert record.actor_sub == "env-agent"
    assert record.actor_act == "env-delegate"

    # T4 range-read contract: record_seq populated + iter_records_range paging.
    assert record.record_seq > 0
    range_page = store.iter_records_range(org, record.record_seq, record.record_seq + 10)
    assert any(r.idempotency_key == key for r in range_page.records)
    assert range_page.next_since_seq > record.record_seq
    assert isinstance(range_page.gaps, list)

    lifo = store.list_active_records_lifo(org_id=org)
    assert any(r.idempotency_key == key for r in lifo)

    tx_records = store.get_transaction_records("tx-env-lane", org_id=org)
    assert any(r.idempotency_key == key for r in tx_records)

    approvals = store.list_active_approvals(org_id=org)
    assert isinstance(approvals, list)

    # T3 rollback fencing contract: exclusive claim, fenced finalize, release.
    claimed = store.claim_rollback_batch(
        org_id=org,
        idempotency_keys=[key],
        fencing_token="env-fence-a",
        ttl_seconds=60.0,
    )
    assert claimed == [key]
    assert store.claim_rollback_batch(
        org_id=org,
        idempotency_keys=[key],
        fencing_token="env-fence-b",
        ttl_seconds=60.0,
    ) == []
    assert not store.finalize_rollback_claim(
        org_id=org, idempotency_key=key, fencing_token="env-fence-b"
    )
    assert store.release_rollback_claims(
        org_id=org, idempotency_keys=[key], fencing_token="env-fence-a"
    ) == 1
    still_active = store.get(key, org_id=org)
    assert still_active is not None and still_active.rolled_back is False

    store.mark_rolled_back(key, org_id=org)
    rolled = store.get(key, org_id=org)
    assert rolled is not None and rolled.rolled_back is True


def _pg_store() -> Iterator[Any]:
    psycopg = pytest.importorskip("psycopg")
    from agent_native_sdk.distributed_stores import PostgresIdempotencyStore

    assert PG_DSN is not None
    conn = psycopg.connect(PG_DSN)
    store = PostgresIdempotencyStore(conn)
    try:
        yield store
    finally:
        store.clear()
        store.close()
        conn.close()


def _redis_store() -> Iterator[Any]:
    redis = pytest.importorskip("redis")
    from agent_native_sdk.distributed_stores import RedisIdempotencyStore

    client = redis.Redis.from_url(REDIS_URL or "", decode_responses=True)
    client.ping()
    store = RedisIdempotencyStore(client, key_prefix=f"envlane:{uuid.uuid4().hex[:6]}")
    try:
        yield store
    finally:
        store.clear()
        store.close()


@requires_live
@pytest.mark.skipif(not PG_DSN, reason="AGENT_SDK_TEST_PG_DSN not set")
def test_postgres_store_contract() -> None:
    for store in _pg_store():
        _exercise_contract(store)


@requires_live
@pytest.mark.skipif(not REDIS_URL, reason="AGENT_SDK_TEST_REDIS_URL not set")
def test_redis_store_contract() -> None:
    for store in _redis_store():
        _exercise_contract(store)
