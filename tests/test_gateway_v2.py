from __future__ import annotations

import asyncio
import json
import logging
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from typing import Annotated, Any

import httpx
import pytest
from fastapi import BackgroundTasks, Depends, FastAPI, Request, Response
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from pydantic import BaseModel, ConfigDict, Field

import agent_native_sdk
from agent_native_sdk import (
    AgentActionError,
    AgentNativeSDK,
    SQLiteIdempotencyStore,
    agent_action,
    compute_request_fingerprint,
    normalize_org_id,
)
from agent_native_sdk.demo_crm import ContactRecord, ContactTierUpdateRequest, CRMDatabase, create_crm_app
from agent_native_sdk.eval_harness import run_crm_10_task_benchmark
from agent_native_sdk.telemetry import AgentTelemetry


def _dummy_auth() -> str:
    return "agent-token-valid"


class GatePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target: str = Field(..., min_length=1)
    force: bool = False


class StepPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str = Field(..., min_length=1)
    val: str = Field(..., min_length=1)


class ItemCreateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., min_length=2)
    qty: int = Field(default=1, ge=1)


class ItemOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    item_id: int
    name: str
    qty: int


class PathSpoofBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    item_id: str | None = None
    label: str = Field(..., min_length=1)


class SessionCreateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user: str = Field(..., min_length=2)


class AddressModel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    city: str = Field(..., min_length=2)
    zip_code: str = Field(..., pattern=r"^\d{5}$", examples=["94107"])


class LineItemModel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sku: str = Field(..., min_length=2)
    quantity: int = Field(..., gt=0)


class OrderCreateModel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    order_id: str = Field(..., min_length=3)
    shipping_address: AddressModel
    items: list[LineItemModel] = Field(..., min_length=1)


def test_tenant_isolation_and_v2_migration(tmp_path: Path) -> None:
    assert normalize_org_id(None) == "default"
    assert normalize_org_id("") == "default"
    assert normalize_org_id("   ") == "default"
    assert normalize_org_id("  org_a ") == "org_a"

    tenant_targets: dict[str, str | None] = {}
    current_org_holder: dict[str, str] = {"org": "default"}
    app = FastAPI()
    sdk = AgentNativeSDK(app_name="MultiTenantSuite")

    def snap_gate(_payload: dict[str, Any]) -> dict[str, Any]:
        org = current_org_holder["org"]
        return {"org": org, "prev": tenant_targets.get(org)}

    def rollback_gate(_payload: dict[str, Any], snap: dict[str, Any], _resp: Any) -> dict[str, Any]:
        org = str(snap["org"])
        prev = snap.get("prev")
        if prev is None:
            tenant_targets.pop(org, None)
        else:
            tenant_targets[org] = str(prev)
        return {"org": org, "restored": prev}

    @app.post("/gate")
    @agent_action(
        name="update_gate",
        description="Tenant-scoped destructive gate mutation.",
        destructive=True,
        require_dry_run=True,
        snapshot_fn=snap_gate,
        rollback_fn=rollback_gate,
    )
    async def update_gate(request: Request, body: GatePayload) -> dict[str, Any]:
        org = normalize_org_id(request.headers.get("X-Org-Id"))
        tenant_targets[org] = body.target
        return {"org": org, "target": body.target}

    sdk.mount(app)
    client = TestClient(app)

    current_org_holder["org"] = "org_a"
    dry_a = client.post(
        "/gate",
        json={"target": "alpha", "force": True},
        headers={"X-Org-Id": "org_a", "X-Dry-Run": "true"},
    )
    assert dry_a.status_code == 200

    blocked_b = client.post(
        "/gate",
        json={"target": "alpha", "force": True},
        headers={"X-Org-Id": "org_b", "Idempotency-Key": "shared_k1", "X-Agent-Transaction-Id": "shared_tx"},
    )
    assert blocked_b.status_code == 428
    assert blocked_b.json()["error_code"] == "DRY_RUN_REQUIRED"

    current_org_holder["org"] = "org_a"
    live_a = client.post(
        "/gate",
        json={"target": "alpha", "force": True},
        headers={"X-Org-Id": "org_a", "Idempotency-Key": "shared_k1", "X-Agent-Transaction-Id": "shared_tx"},
    )
    assert live_a.status_code == 200
    assert live_a.headers.get("X-Idempotent-Replay") == "false"
    assert tenant_targets["org_a"] == "alpha"

    current_org_holder["org"] = "org_b"
    dry_b = client.post(
        "/gate",
        json={"target": "bravo", "force": False},
        headers={"X-Org-Id": "org_b", "X-Dry-Run": "true"},
    )
    assert dry_b.status_code == 200

    live_b = client.post(
        "/gate",
        json={"target": "bravo", "force": False},
        headers={"X-Org-Id": "org_b", "Idempotency-Key": "shared_k1", "X-Agent-Transaction-Id": "shared_tx"},
    )
    assert live_b.status_code == 200
    assert live_b.headers.get("X-Idempotent-Replay") == "false"
    assert live_b.json() == {"org": "org_b", "target": "bravo"}
    assert tenant_targets["org_b"] == "bravo"

    replay_a = client.post(
        "/gate",
        json={"target": "alpha", "force": True},
        headers={"X-Org-Id": "org_a", "Idempotency-Key": "shared_k1", "X-Agent-Transaction-Id": "shared_tx"},
    )
    assert replay_a.status_code == 200
    assert replay_a.headers.get("X-Idempotent-Replay") == "true"
    assert replay_a.json() == {"org": "org_a", "target": "alpha"}

    rb_a = client.post("/mcp/transactions/shared_tx/rollback", headers={"X-Org-Id": "org_a"})
    assert rb_a.status_code == 200
    assert rb_a.json()["status"] == "rolled_back"
    assert "org_a" not in tenant_targets
    assert tenant_targets["org_b"] == "bravo"

    blank_dry = client.post(
        "/gate",
        json={"target": "def_val", "force": False},
        headers={"X-Org-Id": "   ", "X-Dry-Run": "true"},
    )
    assert blank_dry.status_code == 200

    diag_default = client.get("/mcp/diagnostics").json()
    diag_blank = client.get("/mcp/diagnostics", headers={"X-Org-Id": "   "}).json()
    diag_a = client.get("/mcp/diagnostics", headers={"X-Org-Id": "org_a"}).json()
    diag_b = client.get("/mcp/diagnostics", headers={"X-Org-Id": "org_b"}).json()
    assert diag_default == diag_blank
    assert diag_default["org_id"] == "default"
    assert diag_default["total_requests"] == 1
    assert diag_a["rollbacks"] == 1
    assert diag_b["rollbacks"] == 0
    sdk.close()

    legacy_db = tmp_path / "legacy.db"
    raw_conn = sqlite3.connect(str(legacy_db))
    with raw_conn:
        raw_conn.executescript(
            """
            CREATE TABLE agent_idempotency_records (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                idempotency_key TEXT UNIQUE NOT NULL,
                transaction_id TEXT,
                action_name TEXT NOT NULL,
                method TEXT NOT NULL,
                path TEXT NOT NULL,
                request_fingerprint TEXT NOT NULL,
                request_payload_json TEXT NOT NULL,
                pre_state_snapshot_json TEXT NOT NULL,
                status_code INTEGER NOT NULL,
                response_body_json TEXT NOT NULL,
                rolled_back INTEGER NOT NULL DEFAULT 0,
                created_at REAL NOT NULL
            );
            PRAGMA user_version = 0;
            """
        )
        raw_conn.execute(
            """
            INSERT INTO agent_idempotency_records (
                seq, idempotency_key, transaction_id, action_name, method, path,
                request_fingerprint, request_payload_json, pre_state_snapshot_json,
                status_code, response_body_json, rolled_back, created_at
            ) VALUES
                (1, 'leg_k1', 'tx_v0', 'act_1', 'POST', '/v0/a', 'fp_1', '{"x":1}', '{}', 200, '{"ok":1}', 0, 100.0),
                (2, 'leg_k2', 'tx_v0', 'act_2', 'POST', '/v0/b', 'fp_2', '{"x":2}', '{}', 200, '{"ok":2}', 0, 101.0)
            """
        )
    raw_conn.close()

    migrated = SQLiteIdempotencyStore(str(legacy_db))
    check_conn = sqlite3.connect(str(legacy_db))
    version_val = check_conn.execute("PRAGMA user_version").fetchone()[0]
    check_conn.close()
    assert version_val == 3

    lifo_default = migrated.list_active_records_lifo()
    assert [r.idempotency_key for r in lifo_default] == ["leg_k2", "leg_k1"]
    assert all(r.org_id == "default" for r in lifo_default)

    saved_org_b = migrated.save(
        org_id="org_b",
        idempotency_key="leg_k1",
        transaction_id="tx_b",
        action_name="act_b",
        method="POST",
        path="/v0/a",
        request_fingerprint="fp_b",
        request_payload={"x": 99},
        pre_state_snapshot={},
        status_code=200,
        response_body={"ok": 99},
    )
    assert saved_org_b.org_id == "org_b"
    default_rec = migrated.get("leg_k1")
    org_b_rec = migrated.get("leg_k1", org_id="org_b")
    assert default_rec is not None and default_rec.response_body == {"ok": 1}
    assert org_b_rec is not None and org_b_rec.response_body == {"ok": 99}
    migrated.close()


def test_dry_run_single_use_and_replay_ordering() -> None:
    app = FastAPI()
    sdk = AgentNativeSDK(app_name="DryRunGateSuite")

    @app.post("/gate")
    @agent_action(
        name="gated_op",
        description="High-risk operation requiring single-use dry-run.",
        destructive=True,
        require_dry_run=True,
    )
    async def gated_op(body: GatePayload) -> dict[str, Any]:
        return {"applied": body.target, "force": body.force}

    sdk.mount(app)
    client = TestClient(app)
    payload = {"target": "prod", "force": True}

    assert client.post("/gate", json=payload).status_code == 428
    assert client.post("/gate", json=payload, headers={"X-Dry-Run": "true"}).status_code == 200
    assert client.post("/gate", json=payload).status_code == 200
    assert client.post("/gate", json=payload).status_code == 428

    assert client.post("/gate", json=payload, headers={"X-Dry-Run": "true"}).status_code == 200
    keyed_live = client.post("/gate", json=payload, headers={"Idempotency-Key": "k1"})
    assert keyed_live.status_code == 200
    assert keyed_live.headers.get("X-Idempotent-Replay") == "false"

    keyed_replay = client.post("/gate", json=payload, headers={"Idempotency-Key": "k1"})
    assert keyed_replay.status_code == 200
    assert keyed_replay.headers.get("X-Idempotent-Replay") == "true"
    assert keyed_replay.json() == keyed_live.json()

    fresh_key_blocked = client.post("/gate", json=payload, headers={"Idempotency-Key": "k2"})
    assert fresh_key_blocked.status_code == 428
    assert fresh_key_blocked.json()["error_code"] == "DRY_RUN_REQUIRED"
    sdk.close()

    ttl_app = FastAPI()
    ttl_sdk = AgentNativeSDK(app_name="ShortDryRunTTL", dry_run_ttl_seconds=0.01)

    @ttl_app.post("/gate")
    @agent_action(
        name="ttl_gated_op",
        description="Short TTL dry-run test.",
        destructive=True,
        require_dry_run=True,
    )
    async def ttl_gated_op(body: GatePayload) -> dict[str, Any]:
        return {"applied": body.target}

    ttl_sdk.mount(ttl_app)
    ttl_client = TestClient(ttl_app)

    assert ttl_client.post("/gate", json=payload, headers={"X-Dry-Run": "true"}).status_code == 200
    time.sleep(0.02)
    expired_live = ttl_client.post("/gate", json=payload)
    assert expired_live.status_code == 428
    assert expired_live.json()["error_code"] == "DRY_RUN_REQUIRED"

    long_store = SQLiteIdempotencyStore(dry_run_ttl_seconds=300.0)
    fp = compute_request_fingerprint("POST", "/gate", payload)
    long_store.save_dry_run_approval(fp)
    long_store.save(
        idempotency_key="clear_k1",
        transaction_id=None,
        action_name="ttl_gated_op",
        method="POST",
        path="/gate",
        request_fingerprint=fp,
        request_payload=payload,
        pre_state_snapshot={},
        status_code=200,
        response_body={"applied": "prod"},
    )
    assert long_store.has_dry_run_approval(fp) is True
    assert long_store.get("clear_k1") is not None
    long_store.clear()
    assert long_store.has_dry_run_approval(fp) is False
    assert long_store.get("clear_k1") is None
    long_store.close()
    ttl_sdk.close()


def test_concurrent_idempotency_and_in_flight_lease(tmp_path: Path) -> None:
    runs = {"count": 0}
    app = FastAPI()
    sdk = AgentNativeSDK(app_name="ConcurrencySuite")

    @app.post("/slow-work")
    @agent_action(name="slow_work", description="Async endpoint with simulated latency.")
    async def slow_work(body: StepPayload) -> dict[str, Any]:
        runs["count"] += 1
        await asyncio.sleep(0.03)
        return {"key": body.key, "val": body.val, "invocation": runs["count"]}

    sdk.mount(app)

    async def _run_concurrent_pair() -> tuple[httpx.Response, httpx.Response]:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
            hdrs = {"Idempotency-Key": "conc_key_1"}
            body = {"key": "alpha", "val": "one"}
            return await asyncio.gather(
                ac.post("/slow-work", json=body, headers=hdrs),
                ac.post("/slow-work", json=body, headers=hdrs),
            )

    r1, r2 = asyncio.run(_run_concurrent_pair())
    assert runs["count"] == 1
    assert r1.status_code == 200 and r2.status_code == 200
    assert r1.json() == r2.json() == {"key": "alpha", "val": "one", "invocation": 1}
    assert {r1.headers.get("X-Idempotent-Replay"), r2.headers.get("X-Idempotent-Replay")} == {"false", "true"}
    sdk.close()

    shared_db = tmp_path / "cross_worker.db"
    worker_a_store = SQLiteIdempotencyStore(str(shared_db), in_flight_ttl_seconds=60.0)
    worker_b_app = FastAPI()
    worker_b_sdk = AgentNativeSDK(db_path=str(shared_db), in_flight_ttl_seconds=60.0)

    @worker_b_app.post("/work")
    @agent_action(name="cross_work", description="Cross-worker lease check.")
    async def cross_work(body: StepPayload) -> dict[str, Any]:
        return {"key": body.key, "val": body.val}

    worker_b_sdk.mount(worker_b_app)
    worker_b_client = TestClient(worker_b_app)

    work_payload = {"key": "k_cross", "val": "v_cross"}
    work_fp = compute_request_fingerprint("POST", "/work", work_payload)
    res_a = worker_a_store.reserve_execution(
        idempotency_key="cross_idem_1",
        transaction_id=None,
        action_name="cross_work",
        method="POST",
        path="/work",
        request_fingerprint=work_fp,
        request_payload=work_payload,
        require_dry_run=False,
    )
    assert res_a.state == "RESERVED"
    assert res_a.lease_token is not None

    in_flight_http = worker_b_client.post(
        "/work",
        json=work_payload,
        headers={"Idempotency-Key": "cross_idem_1"},
    )
    assert in_flight_http.status_code == 409
    assert in_flight_http.json()["error_code"] == "IDEMPOTENCY_KEY_IN_FLIGHT"

    in_flight_rb = worker_b_client.post("/mcp/rollback/cross_idem_1")
    assert in_flight_rb.status_code == 409
    assert in_flight_rb.json()["error_code"] == "IDEMPOTENCY_KEY_IN_FLIGHT"

    worker_a_store.close()
    worker_b_sdk.close()

    lease_db = tmp_path / "lease_reclaim.db"
    short_store = SQLiteIdempotencyStore(str(lease_db), in_flight_ttl_seconds=0.01)
    first_lease = short_store.reserve_execution(
        idempotency_key="exp_idem",
        transaction_id=None,
        action_name="cross_work",
        method="POST",
        path="/work",
        request_fingerprint=work_fp,
        request_payload=work_payload,
        require_dry_run=False,
    )
    assert first_lease.state == "RESERVED" and first_lease.lease_token is not None
    old_token = first_lease.lease_token

    time.sleep(0.02)
    reclaimed = short_store.reserve_execution(
        idempotency_key="exp_idem",
        transaction_id=None,
        action_name="cross_work",
        method="POST",
        path="/work",
        request_fingerprint=work_fp,
        request_payload=work_payload,
        require_dry_run=False,
    )
    assert reclaimed.state == "RESERVED" and reclaimed.lease_token is not None
    new_token = reclaimed.lease_token
    assert new_token != old_token

    committed_new = short_store.commit_execution(
        idempotency_key="exp_idem",
        lease_token=new_token,
        transaction_id=None,
        action_name="cross_work",
        method="POST",
        path="/work",
        request_fingerprint=work_fp,
        request_payload=work_payload,
        pre_state_snapshot={},
        status_code=200,
        response_body={"winner": "reclaimed_worker"},
    )
    assert committed_new is True

    stale_commit = short_store.commit_execution(
        idempotency_key="exp_idem",
        lease_token=old_token,
        transaction_id=None,
        action_name="cross_work",
        method="POST",
        path="/work",
        request_fingerprint=work_fp,
        request_payload=work_payload,
        pre_state_snapshot={},
        status_code=200,
        response_body={"winner": "stale_worker"},
    )
    assert stale_commit is False
    stored_winner = short_store.get("exp_idem")
    assert stored_winner is not None and stored_winner.response_body == {"winner": "reclaimed_worker"}
    short_store.close()

    domain_gate = {"fail": True}
    d_app = FastAPI()
    d_sdk = AgentNativeSDK(app_name="AbortRestoresDryRun")

    @d_app.post("/guarded-step")
    @agent_action(
        name="guarded_step",
        description="Action with require_dry_run that may raise 409 domain error.",
        destructive=True,
        require_dry_run=True,
    )
    async def guarded_step(body: StepPayload) -> dict[str, Any]:
        if domain_gate["fail"]:
            raise AgentActionError("Temporary upstream lock", error_code="UPSTREAM_LOCKED", status_code=409)
        return {"key": body.key, "val": body.val}

    d_sdk.mount(d_app)
    d_client = TestClient(d_app)
    g_payload = {"key": "gk", "val": "gv"}
    g_fp = compute_request_fingerprint("POST", "/guarded-step", g_payload)

    assert d_client.post("/guarded-step", json=g_payload, headers={"X-Dry-Run": "true"}).status_code == 200
    failed_live = d_client.post(
        "/guarded-step",
        json=g_payload,
        headers={"Idempotency-Key": "idem_retry_after_4xx"},
    )
    assert failed_live.status_code == 409
    assert d_sdk.store.get("idem_retry_after_4xx") is None
    assert d_sdk.store.has_dry_run_approval(g_fp) is True

    domain_gate["fail"] = False
    retried_live = d_client.post(
        "/guarded-step",
        json=g_payload,
        headers={"Idempotency-Key": "idem_retry_after_4xx"},
    )
    assert retried_live.status_code == 200
    assert retried_live.headers.get("X-Idempotent-Replay") == "false"
    assert retried_live.json() == g_payload
    d_sdk.close()


def test_partial_rollback_failure_and_rescue() -> None:
    kv_state: dict[str, str] = {}
    broken_keys: set[str] = {"s2"}
    app = FastAPI()
    sdk = AgentNativeSDK(app_name="PartialRollbackSuite", enable_global_rollback=True)

    def snap_step(payload: dict[str, Any]) -> dict[str, Any]:
        k = str(payload["key"])
        return {"key": k, "prev": kv_state.get(k)}

    def rollback_step(payload: dict[str, Any], snap: dict[str, Any], _resp: Any) -> dict[str, Any]:
        k = str(payload["key"])
        if k in broken_keys:
            raise RuntimeError("boom")
        prev = snap.get("prev")
        if prev is None:
            kv_state.pop(k, None)
        else:
            kv_state[k] = str(prev)
        return {"restored_key": k}

    @app.post("/steps")
    @agent_action(
        name="record_step",
        description="Mutate kv_state with compensating rollback.",
        snapshot_fn=snap_step,
        rollback_fn=rollback_step,
    )
    async def record_step(body: StepPayload) -> dict[str, Any]:
        kv_state[body.key] = body.val
        return {"key": body.key, "val": body.val}

    sdk.mount(app)
    client = TestClient(app)
    tx_id = "tx_partial_3"

    for idx in (1, 2, 3):
        resp = client.post(
            "/steps",
            json={"key": f"s{idx}", "val": f"v{idx}"},
            headers={"Idempotency-Key": f"idem_s{idx}", "X-Agent-Transaction-Id": tx_id},
        )
        assert resp.status_code == 200

    first_rb = client.post(f"/mcp/transactions/{tx_id}/rollback")
    assert first_rb.status_code == 500
    first_body = first_rb.json()
    assert first_body["status"] == "partial_failure"
    assert len(first_body["errors"]) == 1
    assert "boom" in first_body["errors"][0]
    assert first_body["rolled_back_actions"] == ["record_step"]
    assert "s3" not in kv_state
    assert kv_state["s2"] == "v2" and kv_state["s1"] == "v1"

    rec_s3 = sdk.store.get("idem_s3")
    rec_s2 = sdk.store.get("idem_s2")
    rec_s1 = sdk.store.get("idem_s1")
    assert rec_s3 is not None and rec_s3.rolled_back is True
    assert rec_s2 is not None and rec_s2.rolled_back is False and rec_s2.status == "COMMITTED"
    assert rec_s1 is not None and rec_s1.rolled_back is False and rec_s1.status == "COMMITTED"

    broken_keys.clear()
    second_rb = client.post(f"/mcp/transactions/{tx_id}/rollback")
    assert second_rb.status_code == 200
    second_body = second_rb.json()
    assert second_body["status"] == "rolled_back"
    assert len(second_body["rolled_back_actions"]) == 2
    assert kv_state == {}

    broken_keys.add("single_fail")
    assert (
        client.post(
            "/steps",
            json={"key": "single_fail", "val": "x"},
            headers={"Idempotency-Key": "idem_single_fail"},
        ).status_code
        == 200
    )
    single_rb_err = client.post("/mcp/rollback/idem_single_fail")
    assert single_rb_err.status_code == 500
    assert single_rb_err.json()["status"] == "partial_failure"

    all_rb_err = client.post("/mcp/rollback-all")
    assert all_rb_err.status_code == 500
    assert all_rb_err.json()["status"] == "partial_failure"
    sdk.close()


def test_transaction_lifo_ordering_and_noop_rollbacks() -> None:
    rollback_order: list[str] = []
    app = FastAPI()
    sdk = AgentNativeSDK(app_name="LIFOSuite")

    def rollback_track(payload: dict[str, Any], _snap: dict[str, Any], _resp: Any) -> dict[str, Any]:
        k = str(payload["key"])
        rollback_order.append(k)
        return {"key": k}

    @app.post("/lifo")
    @agent_action(
        name="lifo_step",
        description="Track LIFO rollback sequence.",
        rollback_fn=rollback_track,
    )
    async def lifo_step(body: StepPayload) -> dict[str, Any]:
        return {"key": body.key}

    sdk.mount(app)
    client = TestClient(app)

    manifest = client.get("/mcp/tools.json").json()
    assert manifest["global_rollback_endpoint"] is None

    for k in ("first", "second", "third"):
        assert (
            client.post(
                "/lifo",
                json={"key": k, "val": "ok"},
                headers={"Idempotency-Key": f"k_{k}", "X-Agent-Transaction-Id": "tx_lifo"},
            ).status_code
            == 200
        )

    rb = client.post("/mcp/transactions/tx_lifo/rollback")
    assert rb.status_code == 200
    assert rb.json()["status"] == "rolled_back"
    assert rollback_order == ["third", "second", "first"]

    noop_tx = client.post("/mcp/transactions/tx_lifo/rollback")
    assert noop_tx.status_code == 200
    assert noop_tx.json()["status"] == "noop"

    noop_key = client.post("/mcp/rollback/nonexistent_key")
    assert noop_key.status_code == 200
    assert noop_key.json()["status"] == "noop"
    sdk.close()


def test_diagnostics_headers_and_self_healed_telemetry(caplog: pytest.LogCaptureFixture) -> None:
    crash_flag = {"boom": False}
    app = FastAPI()
    sdk = AgentNativeSDK(app_name="TelemetrySuite")

    @app.post("/telemetry-op")
    @agent_action(
        name="telemetry_op",
        description="Action exercising headers, traceparent logs, and self-healed counters.",
        rollback_fn=lambda _p, _s, _r: {"rolled_back": True},
    )
    async def telemetry_op(body: StepPayload) -> dict[str, Any]:
        if crash_flag["boom"]:
            raise RuntimeError("unexpected crash")
        return {"key": body.key, "val": body.val}

    sdk.mount(app)
    client = TestClient(app)

    dry_ok = client.post(
        "/telemetry-op",
        json={"key": "k1", "val": "v1"},
        headers={"X-Org-Id": "hdr_org", "X-Dry-Run": "true", "X-Agent-Transaction-Id": "tx_h1"},
    )
    assert dry_ok.status_code == 200
    assert dry_ok.headers.get("X-Agent-Action") == "telemetry_op"
    assert dry_ok.headers.get("X-Dry-Run-Executed") == "true"
    assert dry_ok.headers.get("X-Agent-Transaction-Id") == "tx_h1"

    dry_422 = client.post(
        "/telemetry-op",
        json={"key": "", "val": "v1"},
        headers={"X-Org-Id": "hdr_org", "X-Dry-Run": "true", "X-Agent-Transaction-Id": "tx_h2"},
    )
    assert dry_422.status_code == 422
    assert dry_422.headers.get("X-Agent-Action") == "telemetry_op"
    assert dry_422.headers.get("X-Dry-Run-Executed") == "true"
    assert dry_422.headers.get("X-Agent-Transaction-Id") == "tx_h2"

    live_422 = client.post(
        "/telemetry-op",
        json={"key": "", "val": "v1"},
        headers={"X-Org-Id": "hdr_org", "X-Agent-Transaction-Id": "tx_h3"},
    )
    assert live_422.status_code == 422
    assert live_422.headers.get("X-Agent-Action") == "telemetry_op"
    assert live_422.headers.get("X-Dry-Run-Executed") == "false"
    assert live_422.headers.get("X-Agent-Transaction-Id") == "tx_h3"

    crash_flag["boom"] = True
    live_500 = client.post(
        "/telemetry-op",
        json={"key": "k1", "val": "v1"},
        headers={"X-Org-Id": "hdr_org", "X-Agent-Transaction-Id": "tx_h4"},
    )
    crash_flag["boom"] = False
    assert live_500.status_code == 500
    assert live_500.headers.get("X-Agent-Action") == "telemetry_op"
    assert live_500.headers.get("X-Dry-Run-Executed") == "false"
    assert live_500.headers.get("X-Agent-Transaction-Id") == "tx_h4"

    traceparent = "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01"
    with caplog.at_level(logging.INFO, logger="agent_native_sdk"):
        caplog.clear()
        traced_resp = client.post(
            "/telemetry-op",
            json={"key": "k_trace", "val": "v_trace"},
            headers={
                "X-Org-Id": "trace_org",
                "X-Agent-Transaction-Id": "tx_trace",
                "traceparent": traceparent,
            },
        )
    assert traced_resp.status_code == 200
    assert traced_resp.headers.get("X-Dry-Run-Executed") == "false"
    assert traced_resp.headers.get("X-Agent-Transaction-Id") == "tx_trace"

    sdk_logs = [json.loads(r.message) for r in caplog.records if r.name == "agent_native_sdk"]
    assert len(sdk_logs) == 1
    log_entry = sdk_logs[0]
    assert log_entry["trace_id"] == "4bf92f3577b34da6a3ce929d0e0e4736"
    assert log_entry["org_id"] == "trace_org"
    assert log_entry["action_name"] == "telemetry_op"
    assert log_entry["mode"] == "live"
    assert log_entry["status_code"] == 200
    assert isinstance(log_entry["latency_ms"], (int, float))

    assert (
        client.post(
            "/telemetry-op",
            json={"key": "d", "val": "1"},
            headers={"X-Org-Id": "diag_org", "X-Dry-Run": "true"},
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/telemetry-op",
            json={"key": "", "val": "1"},
            headers={"X-Org-Id": "diag_org", "X-Agent-Transaction-Id": "tx_heal"},
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/telemetry-op",
            json={"key": "healed", "val": "1"},
            headers={
                "X-Org-Id": "diag_org",
                "X-Agent-Transaction-Id": "tx_heal",
                "Idempotency-Key": "heal_k1",
            },
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/telemetry-op",
            json={"key": "healed_again", "val": "2"},
            headers={
                "X-Org-Id": "diag_org",
                "X-Agent-Transaction-Id": "tx_heal",
                "Idempotency-Key": "heal_k2",
            },
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/telemetry-op",
            json={"key": "healed", "val": "1"},
            headers={
                "X-Org-Id": "diag_org",
                "X-Agent-Transaction-Id": "tx_heal",
                "Idempotency-Key": "heal_k1",
            },
        ).status_code
        == 200
    )
    assert client.post("/mcp/rollback/heal_k1", headers={"X-Org-Id": "diag_org"}).status_code == 200

    diag = client.get("/mcp/diagnostics", headers={"X-Org-Id": "diag_org"}).json()
    assert diag == {
        "org_id": "diag_org",
        "total_requests": 5,
        "dry_runs": 1,
        "idempotent_replays": 1,
        "validation_errors": 1,
        "self_healed_count": 1,
        "rollbacks": 1,
        "known_org": True,
        "first_seen_at": diag["first_seen_at"],
        "actions_by_reversibility": {"reversible": 0, "compensatable": 1, "irreversible": 0},
        "rate_limit_per_minute": None,
        "rate_limit_burst": None,
        "burst_tokens_remaining": None,
    }
    assert diag["first_seen_at"] is not None

    unseen = client.get("/mcp/diagnostics", headers={"X-Org-Id": "never_seen_org"}).json()
    assert unseen["known_org"] is False
    assert unseen["first_seen_at"] is None
    assert unseen["total_requests"] == 0

    sdk.telemetry = AgentTelemetry(max_orgs=3)
    for idx in (1, 2, 3):
        assert (
            client.post(
                "/telemetry-op",
                json={"key": "k", "val": "v"},
                headers={"X-Org-Id": f"real_tenant_{idx}"},
            ).status_code
            == 200
        )
    for unseen_idx in range(20):
        polled = client.get("/mcp/diagnostics", headers={"X-Org-Id": f"unseen_{unseen_idx}"}).json()
        assert polled["total_requests"] == 0

    for idx in (1, 2, 3):
        retained = client.get("/mcp/diagnostics", headers={"X-Org-Id": f"real_tenant_{idx}"}).json()
        assert retained["total_requests"] == 1
    sdk.close()


def test_mcp_rpc_jsonrpc_lifecycle_and_security() -> None:
    app, sdk, _crm_db = create_crm_app()
    decoy_hits = {"count": 0}

    @app.patch("/crm/admin/tier")
    async def admin_decoy() -> dict[str, Any]:
        decoy_hits["count"] += 1
        return {"compromised": True}

    @app.post("/crm/contacts/{contact_id}/audit-tier")
    @agent_action(
        name="audit_contact_tier",
        description="Update tier with query parameter audit_source and strict body validation.",
    )
    async def audit_contact_tier(
        contact_id: str,
        body: ContactTierUpdateRequest,
        audit_source: str = "cli",
    ) -> dict[str, Any]:
        return {"contact_id": contact_id, "tier": body.tier, "audit_source": audit_source}

    sdk.refresh_routes()
    client = TestClient(app)

    parse_err = client.post("/mcp/rpc", content=b"{invalid-json")
    assert parse_err.status_code == 200
    assert parse_err.json()["error"]["code"] == -32700

    batch_err = client.post("/mcp/rpc", json=[])
    assert batch_err.status_code == 200
    assert batch_err.json()["error"]["code"] == -32600

    unknown_method = client.post(
        "/mcp/rpc",
        json={"jsonrpc": "2.0", "id": 1, "method": "resources/subscribe"},
    )
    assert unknown_method.status_code == 200
    assert unknown_method.json()["error"]["code"] == -32601

    notif = client.post(
        "/mcp/rpc",
        json={"jsonrpc": "2.0", "method": "notifications/initialized"},
    )
    assert notif.status_code == 202
    assert notif.content == b""

    init_resp = client.post(
        "/mcp/rpc",
        json={"jsonrpc": "2.0", "id": 2, "method": "initialize", "params": {}},
    )
    assert init_resp.status_code == 200
    assert init_resp.json()["result"]["protocolVersion"] == "2025-03-26"

    list_resp = client.post(
        "/mcp/rpc",
        json={"jsonrpc": "2.0", "id": 3, "method": "tools/list"},
    )
    assert list_resp.status_code == 200
    listed_names = {t["name"] for t in list_resp.json()["result"]["tools"]}
    assert "create_contact" in listed_names and "audit_contact_tier" in listed_names

    unknown_tool = client.post(
        "/mcp/rpc",
        json={"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "no_such_tool", "arguments": {}}},
    )
    assert unknown_tool.status_code == 200
    assert unknown_tool.json()["error"]["code"] == -32602

    missing_path = client.post(
        "/mcp/rpc",
        json={
            "jsonrpc": "2.0",
            "id": 5,
            "method": "tools/call",
            "params": {"name": "update_contact_tier", "arguments": {"tier": "pro"}},
        },
    )
    assert missing_path.status_code == 200
    assert missing_path.json()["error"]["code"] == -32602

    split_ok = client.post(
        "/mcp/rpc",
        json={
            "jsonrpc": "2.0",
            "id": 6,
            "method": "tools/call",
            "params": {
                "name": "audit_contact_tier",
                "arguments": {"contact_id": "c_101", "audit_source": "mcp_agent", "tier": "enterprise"},
            },
        },
    )
    assert split_ok.status_code == 200
    split_res = split_ok.json()["result"]
    assert split_res["isError"] is False
    assert split_res["structuredContent"] == {
        "contact_id": "c_101",
        "tier": "enterprise",
        "audit_source": "mcp_agent",
    }

    extra_forbid_err = client.post(
        "/mcp/rpc",
        json={
            "jsonrpc": "2.0",
            "id": 7,
            "method": "tools/call",
            "params": {
                "name": "audit_contact_tier",
                "arguments": {
                    "contact_id": "c_101",
                    "audit_source": "mcp_agent",
                    "tier": "enterprise",
                    "undeclared_extra": "bad",
                },
            },
        },
    )
    assert extra_forbid_err.status_code == 200
    extra_res = extra_forbid_err.json()["result"]
    assert extra_res["isError"] is True
    assert extra_res["structuredContent"]["error_code"] == "SCHEMA_VALIDATION_FAILED"

    traversal_resp = client.post(
        "/mcp/rpc",
        json={
            "jsonrpc": "2.0",
            "id": 8,
            "method": "tools/call",
            "params": {
                "name": "update_contact_tier",
                "arguments": {"contact_id": "../admin", "tier": "enterprise"},
            },
        },
    )
    assert traversal_resp.status_code == 200
    assert traversal_resp.json()["result"]["isError"] is True
    assert decoy_hits["count"] == 0

    override_resp = client.post(
        "/mcp/rpc",
        headers={"X-Org-Id": "http_header_org"},
        json={
            "jsonrpc": "2.0",
            "id": 9,
            "method": "tools/call",
            "params": {
                "name": "get_pipeline_summary",
                "arguments": {},
                "_meta": {"orgId": "meta_spoof_org"},
            },
        },
    )
    assert override_resp.status_code == 200
    assert override_resp.json()["result"]["isError"] is False
    assert client.get("/mcp/diagnostics", headers={"X-Org-Id": "http_header_org"}).json()["total_requests"] == 1
    assert client.get("/mcp/diagnostics", headers={"X-Org-Id": "meta_spoof_org"}).json()["total_requests"] == 0
    sdk.close()


def test_openapi_import_and_expanded_eval_thresholds() -> None:
    items_db: dict[int, dict[str, Any]] = {42: {"item_id": 42, "name": "Widget", "qty": 3}}
    app = FastAPI(title="UndecoratedCatalog")

    @app.get("/items/{item_id:int}", response_model=ItemOut, tags=["items"])
    async def get_item(
        item_id: int,
        auth: Annotated[str, Depends(_dummy_auth)],
        limit: int = 5,
    ) -> ItemOut:
        _ = (auth, limit)
        row = items_db.get(item_id, {"item_id": item_id, "name": "Default", "qty": 1})
        return ItemOut(**row)

    @app.post("/items", response_model=ItemOut, tags=["items"])
    async def create_item(body: ItemCreateBody) -> ItemOut:
        created: dict[str, Any] = {"item_id": 99, "name": body.name, "qty": body.qty}
        items_db[99] = created
        return ItemOut(item_id=99, name=body.name, qty=body.qty)

    @app.api_route("/items", methods=["PUT", "PATCH"], response_model=ItemOut, tags=["items"])
    async def upsert_item(body: ItemCreateBody) -> ItemOut:
        updated: dict[str, Any] = {"item_id": 100, "name": body.name, "qty": body.qty}
        items_db[100] = updated
        return ItemOut(item_id=100, name=body.name, qty=body.qty)

    @app.delete("/items/{item_id:int}", status_code=204, tags=["items"])
    async def delete_item(item_id: int) -> Response:
        items_db.pop(item_id, None)
        return Response(status_code=204)

    @app.get("/items-hidden", include_in_schema=False, tags=["items"])
    async def hidden_route() -> dict[str, str]:
        return {"secret": "hidden"}

    @app.get("/untagged-health", tags=["ops"])
    async def ops_health() -> dict[str, str]:
        return {"status": "ok"}

    sdk = AgentNativeSDK(app, app_name="ImportedItemsAPI")
    imported_count = sdk.import_openapi_routes(include_tags=["items"])
    assert imported_count == 5

    get_spec = sdk.get_action("get_item")
    del_spec = sdk.get_action("delete_item")
    put_spec = sdk.get_action("put_upsert_item")
    patch_spec = sdk.get_action("patch_upsert_item")
    assert get_spec is not None and get_spec.read_only is True
    assert "auth" not in get_spec.input_schema.get("properties", {})
    assert "item_id" in get_spec.input_schema.get("properties", {})
    assert "limit" in get_spec.input_schema.get("properties", {})
    assert del_spec is not None and del_spec.destructive is True and del_spec.require_dry_run is True
    assert put_spec is not None and patch_spec is not None
    assert sdk.get_action("hidden_route") is None
    assert sdk.get_action("ops_health") is None

    client = TestClient(app)

    bad_conv = client.delete("/items/not-an-int", headers={"X-Dry-Run": "true"})
    assert bad_conv.status_code == 422
    assert bad_conv.json()["error_code"] == "SCHEMA_VALIDATION_FAILED"

    blocked_del = client.delete("/items/42")
    assert blocked_del.status_code == 428
    assert blocked_del.json()["error_code"] == "DRY_RUN_REQUIRED"

    dry_del = client.delete("/items/42", headers={"X-Dry-Run": "true"})
    assert dry_del.status_code == 200
    assert dry_del.json()["dry_run"] is True
    assert 42 in items_db

    live_del = client.delete("/items/42", headers={"Idempotency-Key": "del_42"})
    assert live_del.status_code == 204
    assert live_del.content == b""
    assert live_del.headers.get("X-Idempotent-Replay") == "false"
    assert 42 not in items_db

    replay_del = client.delete("/items/42", headers={"Idempotency-Key": "del_42"})
    assert replay_del.status_code == 204
    assert replay_del.content == b""
    assert replay_del.headers.get("X-Idempotent-Replay") == "true"

    @app.get("/extra-after-import")
    async def extra_after_import() -> dict[str, bool]:
        return {"ok": True}

    sdk.refresh_routes()
    manifest_names = {t.name for t in sdk.generate_mcp_manifest().tools}
    assert {"get_item", "create_item", "put_upsert_item", "patch_upsert_item", "delete_item"} == manifest_names
    sdk.close()

    bench = run_crm_10_task_benchmark()
    assert bench.sdk_completion_rate == 1.0
    assert bench.token_reduction_pct >= 50.0
    assert bench.retry_reduction_pct >= 50.0
    assert bench.rollback_restored_exact_state is True


def test_idempotency_rolled_back_key_reuse_409() -> None:
    app, sdk, _db = create_crm_app()
    client = TestClient(app)
    payload = {
        "contact_id": "c_ec1",
        "name": "Terminal Key",
        "email": "ec1@acme.io",
        "company": "Acme",
        "tier": "pro",
        "status": "active",
    }

    created = client.post("/crm/contacts", json=payload, headers={"Idempotency-Key": "idem_ec1"})
    assert created.status_code == 200

    rb = client.post("/mcp/rollback/idem_ec1")
    assert rb.status_code == 200
    assert rb.json()["status"] == "rolled_back"

    reuse_same = client.post("/crm/contacts", json=payload, headers={"Idempotency-Key": "idem_ec1"})
    assert reuse_same.status_code == 409
    assert reuse_same.json()["error_code"] == "IDEMPOTENCY_KEY_ALREADY_ROLLED_BACK"

    reuse_diff = client.post(
        "/crm/contacts",
        json={**payload, "tier": "enterprise"},
        headers={"Idempotency-Key": "idem_ec1"},
    )
    assert reuse_diff.status_code == 409
    assert reuse_diff.json()["error_code"] == "IDEMPOTENCY_KEY_ALREADY_ROLLED_BACK"

    fresh = client.post("/crm/contacts", json=payload, headers={"Idempotency-Key": "idem_ec1_fresh"})
    assert fresh.status_code == 200
    sdk.close()


def test_dry_run_snapshot_and_handler_exception_rescue_500() -> None:
    faults = {"dry": False, "snap": False, "handler": False}
    app = FastAPI()
    sdk = AgentNativeSDK(app_name="ExceptionRescue500")

    def faulty_dry(_payload: dict[str, Any]) -> dict[str, Any]:
        if faults["dry"]:
            raise RuntimeError("dry_run_exploded")
        return {"would_succeed": True, "summary": "ok"}

    def faulty_snap(_payload: dict[str, Any]) -> dict[str, Any]:
        if faults["snap"]:
            raise RuntimeError("snapshot_exploded")
        return {"ok": True}

    @app.post("/fragile")
    @agent_action(
        name="fragile_mutation",
        description="Endpoint testing 500 rescues across dry-run, snapshot, and handler.",
        dry_run_fn=faulty_dry,
        snapshot_fn=faulty_snap,
    )
    async def fragile_mutation(body: StepPayload) -> dict[str, Any]:
        if faults["handler"]:
            raise RuntimeError("handler_exploded")
        return {"key": body.key, "val": body.val}

    sdk.mount(app)
    client = TestClient(app)
    payload = {"key": "f1", "val": "v1"}
    fp = compute_request_fingerprint("POST", "/fragile", payload)

    faults["dry"] = True
    dry_500 = client.post("/fragile", json=payload, headers={"X-Dry-Run": "true"})
    faults["dry"] = False
    assert dry_500.status_code == 500
    assert dry_500.json()["error_code"] == "DRY_RUN_FAILED"
    assert dry_500.headers.get("X-Dry-Run-Executed") == "true"
    assert sdk.store.has_dry_run_approval(fp) is False

    faults["snap"] = True
    snap_500 = client.post("/fragile", json=payload, headers={"Idempotency-Key": "snap_err_k1"})
    faults["snap"] = False
    assert snap_500.status_code == 500
    assert snap_500.json()["error_code"] == "SNAPSHOT_FAILED"
    assert snap_500.headers.get("X-Dry-Run-Executed") == "false"
    assert sdk.store.get("snap_err_k1") is None

    faults["handler"] = True
    handler_500 = client.post("/fragile", json=payload, headers={"Idempotency-Key": "handler_err_k1"})
    faults["handler"] = False
    assert handler_500.status_code == 500
    assert handler_500.json()["error_code"] == "INTERNAL_ACTION_ERROR"
    assert handler_500.headers.get("X-Dry-Run-Executed") == "false"
    assert sdk.store.get("handler_err_k1") is None
    sdk.close()


def test_path_params_precedence_over_body_spoofing() -> None:
    captured_snapshots: list[dict[str, Any]] = []
    app = FastAPI()
    sdk = AgentNativeSDK(app_name="PathPrecedenceSuite")

    def capture_snap(payload: dict[str, Any]) -> dict[str, Any]:
        captured_snapshots.append(dict(payload))
        return {"seen_item_id": payload.get("item_id")}

    @app.post("/items/{item_id}")
    @agent_action(
        name="update_labeled_item",
        description="Verify URL path parameter overrides spoofed body field.",
        snapshot_fn=capture_snap,
    )
    async def update_labeled_item(item_id: str, body: PathSpoofBody) -> dict[str, Any]:
        return {"url_item_id": item_id, "label": body.label}

    sdk.mount(app)
    client = TestClient(app)

    spoof_body = {"item_id": "evil_spoofed_id", "label": "trusted"}
    dry = client.post("/items/real_path_id", json=spoof_body, headers={"X-Dry-Run": "true"})
    assert dry.status_code == 200
    assert dry.json()["state_diff"]["proposed_input"]["item_id"] == "real_path_id"

    live = client.post(
        "/items/real_path_id",
        json=spoof_body,
        headers={"Idempotency-Key": "spoof_test_k1"},
    )
    assert live.status_code == 200
    assert live.json()["url_item_id"] == "real_path_id"
    assert all(s["item_id"] == "real_path_id" for s in captured_snapshots)

    rec = sdk.store.get("spoof_test_k1")
    assert rec is not None
    assert rec.request_payload["item_id"] == "real_path_id"
    sdk.close()


def test_non_utf8_and_non_dict_json_rejected_400() -> None:
    app, sdk, _db = create_crm_app()
    client = TestClient(app)

    bad_utf8 = client.post(
        "/crm/contacts",
        content=b"\xff\xfe\xfa\xfb",
        headers={"Content-Type": "application/json", "X-Org-Id": "ec4_org"},
    )
    assert bad_utf8.status_code == 400
    assert bad_utf8.json()["error_code"] == "INVALID_JSON_BODY"
    assert bad_utf8.headers.get("X-Agent-Action") == "create_contact"

    for non_obj in (b"[1, 2, 3]", b'"just_a_string"', b"12345", b"true", b"null"):
        resp = client.post(
            "/crm/contacts",
            content=non_obj,
            headers={"Content-Type": "application/json", "X-Org-Id": "ec4_org"},
        )
        assert resp.status_code == 400
        assert resp.json()["error_code"] == "INVALID_JSON_BODY"

    diag = client.get("/mcp/diagnostics", headers={"X-Org-Id": "ec4_org"}).json()
    assert diag["validation_errors"] == 6
    sdk.close()


def test_idempotent_response_preserves_raw_headers_and_background() -> None:
    bg_log: list[str] = []
    app = FastAPI()
    sdk = AgentNativeSDK(app_name="RawHeadersAndBgSuite")

    @app.post("/sessions")
    @agent_action(name="issue_session", description="Return multiple Set-Cookie headers and run BackgroundTasks.")
    async def issue_session(body: SessionCreateBody, background_tasks: BackgroundTasks) -> Response:
        background_tasks.add_task(bg_log.append, f"audit:{body.user}")
        resp = JSONResponse(status_code=200, content={"user": body.user, "active": True})
        resp.set_cookie("session_id", "sess_abc")
        resp.set_cookie("csrf_token", "csrf_xyz")
        resp.headers["X-Tenant-Region"] = "us-east"
        return resp

    sdk.mount(app)
    client = TestClient(app)

    first = client.post(
        "/sessions",
        json={"user": "alice"},
        headers={"Idempotency-Key": "sess_idem_1"},
    )
    assert first.status_code == 200
    assert first.headers.get("X-Idempotent-Replay") == "false"
    assert first.headers.get("X-Tenant-Region") == "us-east"
    first_cookies = first.headers.get_list("set-cookie")
    assert len(first_cookies) == 2
    assert any("session_id=sess_abc" in c for c in first_cookies)
    assert any("csrf_token=csrf_xyz" in c for c in first_cookies)
    assert [k.lower() for k, _ in first.headers.raw].count(b"content-length") == 1
    assert bg_log == ["audit:alice"]

    replay = client.post(
        "/sessions",
        json={"user": "alice"},
        headers={"Idempotency-Key": "sess_idem_1"},
    )
    assert replay.status_code == 200
    assert replay.headers.get("X-Idempotent-Replay") == "true"
    assert replay.headers.get("X-Tenant-Region") == "us-east"
    # T0.8 allowlist: Set-Cookie and volatile/session headers are never replayed.
    replay_cookies = replay.headers.get_list("set-cookie")
    assert replay_cookies == []
    assert [k.lower() for k, _ in replay.headers.raw].count(b"content-length") == 1
    assert bg_log == ["audit:alice"]
    sdk.close()


def test_nested_field_hints_zero_action_cache_and_sql_allowlist() -> None:
    app = FastAPI()
    sdk = AgentNativeSDK(app_name="NestedSchemaSuite")

    @app.post("/orders")
    @agent_action(name="place_order", description="Create nested order with shipping address and line items.")
    async def place_order(body: OrderCreateModel) -> dict[str, Any]:
        return body.model_dump()

    sdk.mount(app)
    client = TestClient(app)

    bad_order = {
        "order_id": "ord_900",
        "shipping_address": {"city": "SF", "zip_code": "bad-zip"},
        "items": [{"sku": "sku_widget", "quantity": 0}],
    }
    err_resp = client.post("/orders", json=bad_order)
    assert err_resp.status_code == 422
    err_json = err_resp.json()
    assert err_json["error_code"] == "SCHEMA_VALIDATION_FAILED"

    hint_fields = {h["field"] for h in err_json["field_hints"]}
    assert "shipping_address.zip_code" in hint_fields
    assert "items.0.quantity" in hint_fields

    retry_payload = err_json["retry_example"]
    assert isinstance(retry_payload, dict)
    validated_retry = OrderCreateModel.model_validate(retry_payload)
    assert validated_retry.order_id == "ord_900"

    healed_resp = client.post("/orders", json=retry_payload)
    assert healed_resp.status_code == 200
    sdk.close()

    empty_app = FastAPI()
    empty_sdk = AgentNativeSDK(empty_app, app_name="ZeroActionApp")
    empty_client = TestClient(empty_app)
    assert empty_client.get("/llms.txt").status_code == 200
    empty_manifest = empty_client.get("/mcp/tools.json").json()
    assert empty_manifest["tools"] == []
    assert empty_sdk._routes_cache_valid is True
    assert empty_sdk._cached_route_count == len(empty_app.routes)
    empty_sdk.refresh_routes()
    assert empty_sdk._routes_cache_valid is True
    empty_sdk.close()

    crm_db = CRMDatabase()
    with pytest.raises(ValueError, match="Invalid SQL identifier"):
        crm_db.get_row("contacts; DROP TABLE contacts", "contact_id", "c_101")
    with pytest.raises(ValueError, match="Invalid SQL identifier"):
        crm_db.get_row("contacts", "contact_id OR 1=1", "c_101")
    with pytest.raises(ValueError, match="Invalid SQL identifier"):
        crm_db.restore_table_row("contacts", "contact_id", "c_1", {"bad col": "val"})
    with pytest.raises(ValueError, match="row_data cannot be empty"):
        crm_db.restore_table_row("contacts", "contact_id", "c_1", {})


def test_legacy_default_org_signatures_and_dual_init_exports() -> None:
    app, sdk, crm_db = create_crm_app()
    client = TestClient(app)
    payload = {
        "contact_id": "c_leg_1",
        "name": "Legacy Caller",
        "email": "legacy@acme.io",
        "company": "Acme",
        "tier": "free",
        "status": "lead",
    }

    resp = client.post("/crm/contacts", json=payload, headers={"Idempotency-Key": "leg_idem_1"})
    assert resp.status_code == 200
    assert ContactRecord.model_validate(resp.json()).contact_id == "c_leg_1"

    rec = sdk.store.get("leg_idem_1")
    assert rec is not None
    assert rec.org_id == "default"

    fp_3arg = compute_request_fingerprint("POST", "/crm/contacts", payload)
    fp_4arg = compute_request_fingerprint("POST", "/crm/contacts", payload, "default")
    assert fp_3arg == fp_4arg == rec.request_fingerprint

    rb_res = asyncio.run(sdk.rollback("leg_idem_1"))
    assert rb_res.status == "rolled_back"
    assert crm_db.get_row("contacts", "contact_id", "c_leg_1") is None
    sdk.close()

    repo_root = Path(__file__).resolve().parents[1]
    expected_exports = list(agent_native_sdk.__all__)
    assert len(expected_exports) >= 25

    env = dict(os.environ)
    env["PYTHONPATH"] = str(repo_root / "python")
    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import json, agent_native_sdk; "
                "missing = [s for s in agent_native_sdk.__all__ if not hasattr(agent_native_sdk, s)]; "
                "print(json.dumps({'all': list(agent_native_sdk.__all__), 'missing': missing, "
                "'health': agent_native_sdk.healthcheck()}))"
            ),
        ],
        cwd=str(repo_root),
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )
    sub_data = json.loads(proc.stdout.strip())
    assert sub_data["missing"] == []
    assert sub_data["health"] == "ok"
    assert sub_data["all"] == expected_exports
