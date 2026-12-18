"""T8 (EXP-A): egress outbox sidecar — crash matrix + fencing + SDK wiring.

Covers the rewritten outbox contract: PENDING -> COMMIT_CONFIRMED -> FLUSHED
state machine with ABORTED tombstones, best-effort append (never blocks the
request path), bounded capacity with stop-new + coalesced gap markers,
multi-worker claim_batch fencing, restart recovery, and the EgressClient
flush/ack/release loop.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel

from agent_native_sdk import (
    AgentNativeSDK,
    EgressClient,
    EgressQueue,
    agent_action,
)
from agent_native_sdk.egress import (
    STATE_ABORTED,
    STATE_COMMIT_CONFIRMED,
    STATE_FLUSHED,
    STATE_PENDING,
)
from agent_native_sdk.store import InMemoryIdempotencyStore, StoredIdempotencyRecord

ORG = "org_t8"


def _queue(tmp_path: Path | None = None, **kwargs: Any) -> EgressQueue:
    if tmp_path is None:
        return EgressQueue(":memory:", **kwargs)
    return EgressQueue(tmp_path / "sdk_egress_queue.db", **kwargs)


def _states(queue: EgressQueue) -> dict[str, str]:
    rows = queue._conn.execute("SELECT event_uuid, state FROM egress_events").fetchall()
    return {str(r["event_uuid"]): str(r["state"]) for r in rows}


def _record(seq: int = 7, status: str = "COMMITTED") -> StoredIdempotencyRecord:
    return StoredIdempotencyRecord(
        idempotency_key="k",
        transaction_id=None,
        action_name="act",
        method="POST",
        path="/x",
        request_fingerprint="fp",
        request_payload={},
        pre_state_snapshot={},
        status_code=200,
        response_body={},
        rolled_back=False,
        created_at=0.0,
        org_id=ORG,
        status=status,  # type: ignore[arg-type]
        record_seq=seq,
    )


# -- lifecycle / envelope ----------------------------------------------------


def test_pending_confirm_flush_lifecycle(tmp_path: Path) -> None:
    q = _queue(tmp_path)
    uuid_ = q.append_record_pending(
        org_id=ORG, idempotency_key="key-1", payload={"action_name": "charge"}
    )
    assert uuid_ is not None
    assert _states(q)[uuid_] == STATE_PENDING

    assert q.confirm_commit(uuid_, record_seq=42)
    assert _states(q)[uuid_] == STATE_COMMIT_CONFIRMED

    events = q.claim_batch("w1", fencing_token=100, limit=10)
    assert len(events) == 1
    ev = events[0]
    assert ev.event_uuid == uuid_
    assert ev.kind == "record.committed"
    assert ev.state == STATE_COMMIT_CONFIRMED
    assert ev.org_id == ORG
    assert ev.cluster_instance_id == q.instance_id
    assert ev.record_seq == 42
    assert ev.idempotency_key == "key-1"
    assert ev.schema_version.startswith("agent-sdk-egress/")

    wire = ev.to_wire()
    assert wire["event_uuid"] == uuid_
    assert wire["payload"] == {"action_name": "charge"}
    assert "request_body" not in wire["payload"]

    assert q.ack_batch("w1", 100, [uuid_]) == 1
    assert _states(q)[uuid_] == STATE_FLUSHED
    q.close()


def test_event_uuid_independent_of_idempotency_key() -> None:
    q = _queue()
    uuid_ = q.append_record_pending(org_id=ORG, idempotency_key="same-key", payload={})
    assert uuid_ is not None and uuid_ != "same-key"
    # A second event for the same key gets a distinct event_uuid.
    uuid2 = q.append_record_pending(org_id=ORG, idempotency_key="same-key", payload={})
    assert uuid2 is not None and uuid2 != uuid_
    q.close()


def test_append_after_close_is_best_effort_noop() -> None:
    q = _queue()
    q.close()
    assert q.append_record_pending(org_id=ORG, idempotency_key="k", payload={}) is None
    assert q.ping() is False


# -- failure isolation / capacity ---------------------------------------------


def test_capacity_full_stop_new_then_gap_marker() -> None:
    q = _queue(max_pending=2)
    u1 = q.append_record_pending(org_id=ORG, idempotency_key="a", payload={})
    u2 = q.append_record_pending(org_id=ORG, idempotency_key="b", payload={})
    assert u1 is not None and u2 is not None
    # Third record event is dropped (stop-new, never drop-oldest).
    assert q.append_record_pending(org_id=ORG, idempotency_key="c", payload={}) is None
    stats = q.stats()
    assert stats["dropped_total"] == 1
    assert stats["depth"] == 2

    marker = q.flush_pending_gap_marker(org_id=ORG)
    assert marker is not None
    events = {e.event_uuid: e for e in q.claim_batch("w", 1, limit=10)}
    assert events[marker].kind == "gap.marker"
    assert events[marker].state == STATE_COMMIT_CONFIRMED
    assert events[marker].payload["dropped_since_last_marker"] == 1
    # Marker bypassed the capacity bound even though the buffer is full.
    assert q.stats()["depth"] == 3
    q.close()


def test_gap_marker_not_duplicated_without_drops() -> None:
    q = _queue()
    assert q.flush_pending_gap_marker(org_id=ORG) is None
    q.close()


# -- fencing / claim race -----------------------------------------------------


def test_claim_fencing_rejects_stale_workers() -> None:
    q = _queue()
    u1 = q.append_record_pending(org_id=ORG, idempotency_key="a", payload={})
    assert u1 is not None

    batch_a = q.claim_batch("worker-a", fencing_token=11, limit=10, lease_seconds=60)
    assert [e.event_uuid for e in batch_a] == [u1]

    # While worker-a's lease is live, worker-b claims nothing.
    assert q.claim_batch("worker-b", fencing_token=22, limit=10) == []

    # Stale fencing token cannot ack or release worker-a's rows.
    assert q.ack_batch("worker-b", 22, [u1]) == 0
    assert q.release_batch("worker-b", 22, [u1]) == 0
    assert _states(q)[u1] == STATE_PENDING

    # Owner acks successfully.
    assert q.ack_batch("worker-a", 11, [u1]) == 1
    assert _states(q)[u1] == STATE_FLUSHED

    # Double-ack is a no-op (duplicate flush safety).
    assert q.ack_batch("worker-a", 11, [u1]) == 0
    q.close()


def test_expired_lease_is_reclaimable() -> None:
    q = _queue()
    u1 = q.append_record_pending(org_id=ORG, idempotency_key="a", payload={})
    assert u1 is not None
    q.claim_batch("worker-a", fencing_token=1, limit=10, lease_seconds=0.001)
    import time

    time.sleep(0.01)
    batch = q.claim_batch("worker-b", fencing_token=2, limit=10)
    assert [e.event_uuid for e in batch] == [u1]
    q.close()


def test_release_returns_rows_to_pool() -> None:
    q = _queue()
    u1 = q.append_record_pending(org_id=ORG, idempotency_key="a", payload={})
    assert u1 is not None
    q.claim_batch("w", fencing_token=5, limit=10)
    assert q.release_batch("w", 5, [u1]) == 1
    batch = q.claim_batch("w2", fencing_token=6, limit=10)
    assert [e.event_uuid for e in batch] == [u1]
    q.close()


# -- reconcile / restart recovery ----------------------------------------------


def test_reconcile_confirms_committed_and_aborts_missing() -> None:
    q = _queue()
    committed_key = q.append_record_pending(org_id=ORG, idempotency_key="done", payload={})
    missing_key = q.append_record_pending(org_id=ORG, idempotency_key="lost", payload={})
    assert committed_key and missing_key

    def lookup(org_id: str, idempotency_key: str) -> Any:
        if idempotency_key == "done":
            return _record(seq=99)
        return None

    counts = q.reconcile_pending(lookup)
    assert counts == {"confirmed": 1, "aborted": 1, "skipped": 0}
    states = _states(q)
    assert states[committed_key] == STATE_COMMIT_CONFIRMED
    assert states[missing_key] == STATE_ABORTED
    # Confirm carried the backend-issued record_seq onto the event.
    ev = next(e for e in q.claim_batch("w", 1, limit=10) if e.event_uuid == committed_key)
    assert ev.record_seq == 99
    q.close()


def test_reconcile_aborts_in_flight_records() -> None:
    q = _queue()
    u = q.append_record_pending(org_id=ORG, idempotency_key="k", payload={})
    assert u is not None
    inflight = _record(status="IN_FLIGHT")
    counts = q.reconcile_pending(lambda _o, _k: inflight)
    assert counts["aborted"] == 1
    q.close()


def test_reconcile_skips_fresh_rows() -> None:
    q = _queue()
    u = q.append_record_pending(org_id=ORG, idempotency_key="fresh", payload={})
    assert u is not None
    counts = q.reconcile_pending(lambda _o, _k: None, min_age_seconds=3600)
    assert counts == {"confirmed": 0, "aborted": 0, "skipped": 1}
    assert _states(q)[u] == STATE_PENDING
    q.close()


def test_restart_recovery_preserves_queue_and_instance(tmp_path: Path) -> None:
    db = tmp_path / "sdk_egress_queue.db"
    q1 = EgressQueue(db)
    u = q1.append_record_pending(org_id=ORG, idempotency_key="k", payload={"a": 1})
    assert u is not None
    q1.confirm_commit(u, record_seq=3)
    instance = q1.instance_id
    q1.close()

    q2 = EgressQueue(db)
    assert q2.instance_id == instance  # immutable cluster_instance_id survives restart
    events = q2.claim_batch("w", fencing_token=9, limit=10)
    assert [e.event_uuid for e in events] == [u]
    assert events[0].record_seq == 3
    assert events[0].payload == {"a": 1}
    q2.close()


# -- EgressClient flush loop ----------------------------------------------------


def _client(q: EgressQueue, transport: Any, **kwargs: Any) -> EgressClient:
    return EgressClient(q, "https://plane.example/ingest", transport=transport, **kwargs)


def test_client_flush_acks_on_2xx() -> None:
    q = _queue()
    u = q.append_record_pending(org_id=ORG, idempotency_key="k", payload={})
    assert u is not None
    seen: list[dict[str, Any]] = []

    def transport(url: str, payload: dict[str, Any]) -> tuple[int, str]:
        seen.append(payload)
        return 200, "ok"

    res = _client(q, transport).flush_once()
    assert res.ok and res.acked == 1
    assert _states(q)[u] == STATE_FLUSHED
    body = seen[0]
    assert body["schema_version"].startswith("agent-sdk-egress/")
    assert body["cluster_instance_id"] == q.instance_id
    assert body["events"][0]["event_uuid"] == u
    q.close()


def test_default_transport_sends_configured_headers() -> None:
    """Regression: EgressClient.headers was stored but never sent — the
    plane's org key could never reach the wire. The default transport now
    applies configured headers to every POST."""
    import httpx

    from agent_native_sdk.egress import _default_transport

    seen: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(dict(request.headers))
        return httpx.Response(200, json={"ok": True})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    send = _default_transport(client=client, headers={"Authorization": "Bearer ans_ing_x"})
    status, _ = send("https://plane.example/v1/ingest/events", {"events": []})
    assert status == 200
    assert seen.get("authorization") == "Bearer ans_ing_x"


def test_client_flush_all_breaks_on_zero_progress_round() -> None:
    """Regression: a persistent non-2xx spun all 100 rounds — 100 guaranteed
    failures for a permanent 401. Now a fully-released round stops the drain
    and the status_code propagates."""
    q = _queue()
    u = q.append_record_pending(org_id=ORG, idempotency_key="k", payload={})
    assert u is not None
    calls = {"n": 0}

    def transport(url: str, payload: dict[str, Any]) -> tuple[int, str]:
        calls["n"] += 1
        return 401, "bad key"

    res = _client(q, transport).flush_all()
    assert calls["n"] == 1, "zero-progress round must stop the drain"
    assert res.acked == 0
    assert res.released == 1
    assert res.status_code == 401
    q.close()


def test_client_flush_releases_on_failure_and_non2xx() -> None:
    q = _queue()
    u = q.append_record_pending(org_id=ORG, idempotency_key="k", payload={})
    assert u is not None

    def boom(url: str, payload: dict[str, Any]) -> tuple[int, str]:
        raise ConnectionError("plane down")

    res = _client(q, boom).flush_once()
    assert res.error is not None and res.released == 1
    assert _states(q)[u] == STATE_PENDING  # back in the pool for retry

    def server_error(url: str, payload: dict[str, Any]) -> tuple[int, str]:
        return 503, "unavailable"

    res2 = _client(q, server_error).flush_once()
    assert res2.status_code == 503 and res2.released == 1
    assert _states(q)[u] == STATE_PENDING

    # Recovery: next successful flush delivers the same event_uuid.
    res3 = _client(q, lambda _u, _p: (200, "ok")).flush_once()
    assert res3.acked == 1 and _states(q)[u] == STATE_FLUSHED
    q.close()


def test_client_empty_queue_is_noop() -> None:
    q = _queue()
    res = _client(q, lambda _u, _p: (200, "ok")).flush_once()
    assert res.claimed == 0 and res.acked == 0
    q.close()


def test_flush_all_drains_batches() -> None:
    q = _queue()
    for i in range(5):
        assert q.append_record_pending(org_id=ORG, idempotency_key=f"k{i}", payload={}) is not None
    res = _client(q, lambda _u, _p: (200, "ok"), batch_size=2).flush_all()
    assert res.acked == 5 and q.depth() == 0
    q.close()


# -- SDK wiring (request path) ---------------------------------------------------


class ChargeBody(BaseModel):
    amount: float


def _app_with_egress(egress_db_path: str | None, store: Any = None) -> tuple[FastAPI, AgentNativeSDK]:
    app = FastAPI()
    sdk = AgentNativeSDK(
        app_name="EgressTest",
        store=store if store is not None else InMemoryIdempotencyStore(),
        egress_db_path=egress_db_path,
    )

    @app.post("/charge")
    @agent_action(name="charge_card", description="Charge a card.", destructive=True)
    async def charge(body: ChargeBody) -> dict[str, Any]:
        return {"charged": body.amount}

    sdk.mount(app)
    return app, sdk


def test_sdk_commit_enqueues_confirmed_event(tmp_path: Path) -> None:
    db = tmp_path / "sdk_egress_queue.db"
    app, sdk = _app_with_egress(str(db))
    assert sdk.egress_queue is not None
    client = TestClient(app)

    resp = client.post(
        "/charge",
        json={"amount": 10.0},
        headers={"Idempotency-Key": "charge-1"},
    )
    assert resp.status_code == 200

    q = sdk.egress_queue
    events = q.claim_batch("test", fencing_token=1, limit=10)
    assert len(events) == 1
    ev = events[0]
    assert ev.kind == "record.committed"
    assert ev.state == STATE_COMMIT_CONFIRMED
    assert ev.org_id != ""  # resolved org
    assert ev.idempotency_key == "charge-1"
    assert ev.record_seq is not None and ev.record_seq > 0
    assert ev.cluster_instance_id == q.instance_id
    assert ev.payload["action_name"] == "charge_card"
    # §5.2 — class + confidence stamp onto the record payload so the plane
    # renders honest coverage-by-class (never a flat %). charge_card has no
    # rollback_fn → irreversible / 0.0.
    assert ev.payload["reversibility"] == "irreversible"
    assert ev.payload["rollback_confidence"] == 0.0

    metrics = client.get("/mcp/metrics")
    assert metrics.status_code == 200
    assert "agent_egress_buffer_depth 1" in metrics.text
    assert "agent_egress_flushed_total 0" in metrics.text
    sdk.close()


def test_sdk_keyless_mutation_skips_egress(tmp_path: Path) -> None:
    app, sdk = _app_with_egress(str(tmp_path / "q.db"))
    client = TestClient(app)
    resp = client.post("/charge", json={"amount": 1.0})
    assert resp.status_code == 200
    assert sdk.egress_queue is not None
    assert sdk.egress_queue.depth() == 0
    sdk.close()


def test_sdk_commit_failure_aborts_event(tmp_path: Path) -> None:
    class FailingCommitStore(InMemoryIdempotencyStore):
        def commit_execution(self, **kwargs: Any) -> bool:
            raise RuntimeError("store exploded")

    app, sdk = _app_with_egress(str(tmp_path / "q.db"), store=FailingCommitStore())
    client = TestClient(app, raise_server_exceptions=False)
    resp = client.post(
        "/charge",
        json={"amount": 5.0},
        headers={"Idempotency-Key": "charge-fail"},
    )
    assert resp.status_code == 500
    q = sdk.egress_queue
    assert q is not None
    events = q.claim_batch("t", fencing_token=1, limit=10)
    assert len(events) == 1
    assert events[0].state == STATE_ABORTED
    sdk.close()


def test_sdk_sidecar_closed_never_blocks_commit(tmp_path: Path) -> None:
    """Crash-matrix: sidecar unavailable -> record commit still succeeds."""
    app, sdk = _app_with_egress(str(tmp_path / "q.db"))
    client = TestClient(app)
    assert sdk.egress_queue is not None
    sdk.egress_queue.close()  # simulate sidecar loss after startup

    resp = client.post(
        "/charge",
        json={"amount": 3.0},
        headers={"Idempotency-Key": "charge-2"},
    )
    assert resp.status_code == 200  # request path unaffected
    sdk.close()


def test_sdk_unwritable_egress_path_degrades(tmp_path: Path) -> None:
    """Sidecar init failure degrades to no-egress — never blocks startup."""
    blocker = tmp_path / "blocker"
    blocker.write_text("not a dir")
    app, sdk = _app_with_egress(str(blocker / "q.db"))
    assert sdk.egress_queue is None
    client = TestClient(app)
    resp = client.post(
        "/charge",
        json={"amount": 1.0},
        headers={"Idempotency-Key": "k-degraded"},
    )
    assert resp.status_code == 200
    sdk.close()


def test_sdk_egress_disabled_by_default() -> None:
    app, sdk = _app_with_egress(None)
    assert sdk.egress_queue is None
    client = TestClient(app)
    resp = client.post(
        "/charge",
        json={"amount": 1.0},
        headers={"Idempotency-Key": "k"},
    )
    assert resp.status_code == 200
    sdk.close()


def test_egress_metrics_counters(tmp_path: Path) -> None:
    q = _queue(tmp_path, max_pending=1)
    assert q.append_record_pending(org_id=ORG, idempotency_key="a", payload={}) is not None
    assert q.append_record_pending(org_id=ORG, idempotency_key="b", payload={}) is None
    stats = q.stats()
    assert stats["dropped_total"] == 1
    assert stats["append_lost_total"] == 0
    q.flush_pending_gap_marker(org_id=ORG)
    _client(q, lambda _u, _p: (200, "ok")).flush_all()
    stats2 = q.stats()
    assert stats2["flushed_total"] >= 2  # record event + gap marker
    q.close()


def _egress_rows(q: EgressQueue) -> list[dict[str, Any]]:
    rows = q._conn.execute(
        "SELECT kind, state, payload_json FROM egress_events ORDER BY created_at"
    ).fetchall()
    return [
        {"kind": r["kind"], "state": r["state"], "payload": json.loads(r["payload_json"])}
        for r in rows
    ]


def test_sdk_dry_run_emits_approval_granted(tmp_path: Path) -> None:
    app = FastAPI()
    sdk = AgentNativeSDK(
        app_name="EgressApproval",
        store=InMemoryIdempotencyStore(dry_run_ttl_seconds=300.0),
        egress_db_path=str(tmp_path / "q.db"),
    )

    @app.post("/refund")
    @agent_action(
        name="refund_charge",
        description="Refund a charge.",
        require_dry_run=True,
        snapshot_fn=lambda payload: {"amount": payload["amount"]},
        rollback_fn=lambda _p, _s, _r: {},
    )
    async def refund(body: ChargeBody) -> dict[str, Any]:
        return {"refunded": body.amount}

    sdk.mount(app)
    client = TestClient(app)

    dry = client.post("/refund", json={"amount": 7.0}, headers={"X-Dry-Run": "true"})
    assert dry.status_code == 200

    assert sdk.egress_queue is not None
    rows = _egress_rows(sdk.egress_queue)
    grants = [r for r in rows if r["kind"] == "approval.granted"]
    assert len(grants) == 1
    grant = grants[0]
    assert grant["state"] == STATE_COMMIT_CONFIRMED
    assert grant["payload"]["action_name"] == "refund_charge"
    assert grant["payload"]["method"] == "POST"
    assert grant["payload"]["path"] == "/refund"
    assert isinstance(grant["payload"]["request_fingerprint"], str)
    assert grant["payload"]["expires_at"] > 0

    live = client.post(
        "/refund",
        json={"amount": 7.0},
        headers={"Idempotency-Key": "refund-1"},
    )
    assert live.status_code == 200

    rows = _egress_rows(sdk.egress_queue)
    committed = [r for r in rows if r["kind"] == "record.committed" and r["state"] == STATE_COMMIT_CONFIRMED]
    assert len(committed) == 1
    assert (
        committed[0]["payload"]["request_fingerprint"]
        == grant["payload"]["request_fingerprint"]
    )
    sdk.close()
