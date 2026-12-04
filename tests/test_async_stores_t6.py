"""T6 (EXP-D / D23): executor-wrapped AsyncIdempotencyStore.

Covers contract parity with the sync store, the SDK await seam, bounded
backpressure, shield-on-cancel semantics, and executor lifecycle.
"""

from __future__ import annotations

import asyncio
import threading
import time
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel

from agent_native_sdk import AgentNativeSDK, agent_action, wrap_async_store
from agent_native_sdk.async_stores import AsyncIdempotencyStore, ExecutorBackedAsyncStore
from agent_native_sdk.store import IdempotencyStore, InMemoryIdempotencyStore

ORG = "org_async"


class Item(BaseModel):
    name: str


def _scenario(store: IdempotencyStore) -> dict[str, Any]:
    """Core lifecycle shared by sync and async store faces."""
    outcome = store.reserve_execution(
        org_id=ORG,
        idempotency_key="k1",
        transaction_id="tx1",
        action_name="act",
        method="POST",
        path="/x",
        request_fingerprint="fp_k1",
        request_payload={"a": 1},
        require_dry_run=False,
    )
    assert outcome.state == "RESERVED"
    assert store.commit_execution(
        org_id=ORG,
        idempotency_key="k1",
        lease_token=outcome.lease_token,
        pre_state_snapshot={},
        status_code=200,
        response_body={"ok": True},
    )
    rec = store.get("k1", org_id=ORG)
    assert rec is not None and rec.record_seq > 0
    page = store.iter_records_range(ORG, rec.record_seq, rec.record_seq)
    assert [r.idempotency_key for r in page.records] == ["k1"]
    claimed = store.claim_rollback_batch(
        org_id=ORG, idempotency_keys=["k1"], fencing_token="f1", ttl_seconds=60.0
    )
    assert claimed == ["k1"]
    assert store.finalize_rollback_claim(org_id=ORG, idempotency_key="k1", fencing_token="f1")
    return {"seq": rec.record_seq, "status": rec.status}


async def _async_scenario(store: AsyncIdempotencyStore) -> dict[str, Any]:
    outcome = await store.reserve_execution(
        org_id=ORG,
        idempotency_key="k1",
        transaction_id="tx1",
        action_name="act",
        method="POST",
        path="/x",
        request_fingerprint="fp_k1",
        request_payload={"a": 1},
        require_dry_run=False,
    )
    assert outcome.state == "RESERVED"
    assert await store.commit_execution(
        org_id=ORG,
        idempotency_key="k1",
        lease_token=outcome.lease_token,
        pre_state_snapshot={},
        status_code=200,
        response_body={"ok": True},
    )
    rec = await store.get("k1", org_id=ORG)
    assert rec is not None and rec.record_seq > 0
    page = await store.iter_records_range(ORG, rec.record_seq, rec.record_seq)
    assert [r.idempotency_key for r in page.records] == ["k1"]
    claimed = await store.claim_rollback_batch(
        org_id=ORG, idempotency_keys=["k1"], fencing_token="f1", ttl_seconds=60.0
    )
    assert claimed == ["k1"]
    assert await store.finalize_rollback_claim(org_id=ORG, idempotency_key="k1", fencing_token="f1")
    return {"seq": rec.record_seq, "status": rec.status}


def test_async_store_contract_parity_with_sync() -> None:
    sync_result = _scenario(InMemoryIdempotencyStore())
    wrapper = wrap_async_store(InMemoryIdempotencyStore())
    try:
        async_result = asyncio.run(_async_scenario(wrapper.aio))
    finally:
        wrapper.close()
    assert async_result == sync_result


def test_wrapper_is_valid_sync_store() -> None:
    inner = InMemoryIdempotencyStore()
    wrapper = wrap_async_store(inner)
    try:
        assert isinstance(wrapper, IdempotencyStore)
        assert wrapper.ping() is True
        result = _scenario(wrapper)  # sync passthrough face
        assert result["status"] == "COMMITTED"
        assert wrapper.aio is not None
    finally:
        wrapper.close()


def test_sdk_end_to_end_with_async_store() -> None:
    app = FastAPI()
    sdk = AgentNativeSDK(
        app_name="AsyncStoreApp",
        store=wrap_async_store(InMemoryIdempotencyStore()),
    )

    @app.post("/items")
    @agent_action(name="create_item", description="Create an item.", destructive=True)
    async def create_item(body: Item) -> dict[str, Any]:
        return {"created": body.name}

    sdk.mount(app)
    client = TestClient(app)
    res = client.post(
        "/items",
        json={"name": "widget"},
        headers={"Idempotency-Key": "async-k1", "X-Org-Id": "org_a"},
    )
    assert res.status_code == 200, res.text
    assert res.json()["created"] == "widget"
    replay = client.post(
        "/items",
        json={"name": "widget"},
        headers={"Idempotency-Key": "async-k1", "X-Org-Id": "org_a"},
    )
    assert replay.status_code == 200
    assert replay.headers.get("x-idempotent-replay") == "true"


def test_backpressure_bounds_concurrency() -> None:
    inner = InMemoryIdempotencyStore()
    wrapper = ExecutorBackedAsyncStore(inner, max_workers=2, max_pending=3)
    in_flight = 0
    max_seen = 0
    lock = threading.Lock()

    def slow_ping() -> bool:
        nonlocal in_flight, max_seen
        with lock:
            in_flight += 1
            max_seen = max(max_seen, in_flight)
        time.sleep(0.05)
        with lock:
            in_flight -= 1
        return True

    async def run_all() -> list[bool]:
        return await asyncio.gather(*(wrapper.aio._run(slow_ping) for _ in range(6)))

    try:
        results = asyncio.run(run_all())
        assert results == [True] * 6
        assert max_seen <= 2
    finally:
        wrapper.close()


def test_cancel_before_dispatch_never_enqueues() -> None:
    inner = InMemoryIdempotencyStore()
    wrapper = ExecutorBackedAsyncStore(inner, max_workers=1, max_pending=1)
    calls: list[int] = []
    release = threading.Event()

    def blocking() -> int:
        release.wait(timeout=5.0)
        calls.append(1)
        return 1

    async def main() -> None:
        first = asyncio.ensure_future(wrapper.aio._run(blocking))
        await asyncio.sleep(0.05)  # let first occupy the single slot
        second = asyncio.ensure_future(wrapper.aio._run(blocking))
        await asyncio.sleep(0.02)
        second.cancel()
        with pytest.raises(asyncio.CancelledError):
            await second
        release.set()
        assert await first == 1
        await asyncio.sleep(0.05)
        assert calls == [1]  # cancelled waiter never ran

    try:
        asyncio.run(main())
    finally:
        wrapper.close()


def test_cancel_after_dispatch_shields_to_completion() -> None:
    inner = InMemoryIdempotencyStore()
    wrapper = ExecutorBackedAsyncStore(inner, max_workers=1)
    release = threading.Event()
    finished = threading.Event()

    def blocking_commit() -> bool:
        release.wait(timeout=5.0)
        finished.set()
        return True

    async def main() -> None:
        task = asyncio.ensure_future(wrapper.aio._run(blocking_commit))
        await asyncio.sleep(0.05)  # dispatched to worker, now blocked
        task.cancel()
        await asyncio.sleep(0.02)
        assert not finished.is_set()  # worker still running — shield held
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert finished.is_set()  # worker ran to completion despite cancel

    try:
        asyncio.run(main())
    finally:
        wrapper.close()


def test_aclose_shuts_down_executor() -> None:
    wrapper = wrap_async_store(InMemoryIdempotencyStore())
    asyncio.run(wrapper.aclose())
    with pytest.raises(RuntimeError):
        asyncio.run(wrapper.aio.ping())
