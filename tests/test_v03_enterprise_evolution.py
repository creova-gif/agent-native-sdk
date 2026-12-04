"""v0.3.0 enterprise evolution tests: Store Protocol, InMemory store, 409 diff, rollback preview, 429 rate-limit, OpenMetrics, and WCAG console UX."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel, ConfigDict, Field

import agent_native_sdk as src_pkg
from agent_native_sdk import (
    AgentNativeSDK,
    IdempotencyStore,
    InMemoryIdempotencyStore,
    SQLiteIdempotencyStore,
    TenantRateLimiter,
    agent_action,
    compute_payload_diff,
    compute_request_fingerprint,
)


class OrderMutationInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sku: str = Field(..., min_length=2)
    qty: int = Field(..., gt=0)
    discount_pct: int = Field(default=0, ge=0, le=50)
    api_key: str = Field(default="sk_default_token")


class AuditAppendInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event_type: str
    secret_token: str = "tok_initial"


@pytest.mark.parametrize("backend_kind", ["sqlite", "inmemory"])
def test_idempotency_store_protocol_conformance_sqlite_and_inmemory(backend_kind: str) -> None:
    store: IdempotencyStore = (
        SQLiteIdempotencyStore(":memory:", dry_run_ttl_seconds=60.0, in_flight_ttl_seconds=0.05)
        if backend_kind == "sqlite"
        else InMemoryIdempotencyStore(
            dry_run_ttl_seconds=60.0,
            in_flight_ttl_seconds=0.05,
            max_records=100,
            max_approvals=100,
        )
    )
    assert isinstance(store, IdempotencyStore)

    fp = compute_request_fingerprint("POST", "/orders", {"sku": "A1", "qty": 2}, org_id="org_p")
    assert store.has_dry_run_approval(fp, org_id="org_p") is False
    store.record_dry_run_approval(fp, org_id="org_p")
    assert store.has_dry_run_approval(fp, org_id="org_p") is True
    assert store.has_dry_run_approval(fp, org_id="org_other") is False
    assert len(store.list_active_approvals(org_id="org_p")) == 1

    res = store.reserve_execution(
        org_id="org_p",
        idempotency_key="idem_p1",
        transaction_id="tx_p1",
        action_name="place_order",
        method="POST",
        path="/orders",
        request_fingerprint=fp,
        request_payload={"sku": "A1", "qty": 2},
        require_dry_run=True,
    )
    assert res.state == "RESERVED"
    assert res.lease_token is not None

    store.abort_execution(
        org_id="org_p",
        idempotency_key="idem_p1",
        lease_token=res.lease_token,
        request_fingerprint=fp,
        restored_dry_run_expiry=res.claimed_dry_run_expiry,
    )
    assert store.has_dry_run_approval(fp, org_id="org_p") is True

    res2 = store.reserve_execution(
        org_id="org_p",
        idempotency_key="idem_p1",
        transaction_id="tx_p1",
        action_name="place_order",
        method="POST",
        path="/orders",
        request_fingerprint=fp,
        request_payload={"sku": "A1", "qty": 2},
        require_dry_run=True,
    )
    assert res2.state == "RESERVED"
    assert (
        store.commit_execution(
            org_id="org_p",
            idempotency_key="idem_p1",
            lease_token="stale_wrong_lease",
            pre_state_snapshot={"prior_qty": 0},
            status_code=200,
            response_body={"ok": True},
        )
        is False
    )
    assert (
        store.commit_execution(
            org_id="org_p",
            idempotency_key="idem_p1",
            lease_token=res2.lease_token,
            pre_state_snapshot={"prior_qty": 0},
            status_code=200,
            response_body={"ok": True},
        )
        is True
    )

    inventory: dict[str, int] = {"SKU-MEM": 10}
    app = FastAPI()
    sdk = AgentNativeSDK(app_name=f"Gateway-{backend_kind}", store=store)

    def _restore_inv(_payload: dict[str, Any], snap: dict[str, Any], _resp: Any) -> dict[str, Any]:
        inventory[snap["sku"]] = snap["before_qty"]
        return {"restored_qty": snap["before_qty"]}

    @app.post("/inventory/deduct")
    @agent_action(
        name="deduct_inventory",
        description="Deduct stock units with full LIFO rollback.",
        require_dry_run=True,
        snapshot_fn=lambda payload: {"sku": payload["sku"], "before_qty": inventory[payload["sku"]]},
        rollback_fn=_restore_inv,
    )
    async def deduct_inventory(body: OrderMutationInput) -> dict[str, Any]:
        inventory[body.sku] -= body.qty
        return {"sku": body.sku, "remaining": inventory[body.sku]}

    sdk.mount(app)
    client = TestClient(app)

    dry = client.post(
        "/inventory/deduct",
        json={"sku": "SKU-MEM", "qty": 4},
        headers={"X-Dry-Run": "true", "X-Org-Id": "org_e2e"},
    )
    assert dry.status_code == 200

    live = client.post(
        "/inventory/deduct",
        json={"sku": "SKU-MEM", "qty": 4},
        headers={"X-Org-Id": "org_e2e", "Idempotency-Key": "e2e_k1", "X-Agent-Transaction-Id": "tx_e2e"},
    )
    assert live.status_code == 200
    assert inventory["SKU-MEM"] == 6

    replay = client.post(
        "/inventory/deduct",
        json={"sku": "SKU-MEM", "qty": 4},
        headers={"X-Org-Id": "org_e2e", "Idempotency-Key": "e2e_k1", "X-Agent-Transaction-Id": "tx_e2e"},
    )
    assert replay.status_code == 200
    assert replay.headers.get("X-Idempotent-Replay") == "true"
    assert inventory["SKU-MEM"] == 6

    rb = client.post("/mcp/transactions/tx_e2e/rollback", headers={"X-Org-Id": "org_e2e"})
    assert rb.status_code == 200
    assert rb.json()["status"] == "rolled_back"
    assert inventory["SKU-MEM"] == 10
    sdk.close()


def test_inmemory_bounded_fifo_eviction() -> None:
    mem = InMemoryIdempotencyStore(max_records=2, max_approvals=2)
    for idx in range(4):
        mem.record_dry_run_approval(f"fp_{idx}", org_id="org_fifo")
        mem.save(
            org_id="org_fifo",
            idempotency_key=f"k_{idx}",
            transaction_id="tx_fifo",
            action_name="op",
            method="POST",
            path="/op",
            request_fingerprint=f"fp_{idx}",
            request_payload={"idx": idx},
            pre_state_snapshot={"idx": idx},
            status_code=200,
            response_body={"ok": idx},
        )
    assert mem.get("k_0", org_id="org_fifo") is None
    assert mem.get("k_1", org_id="org_fifo") is None
    assert mem.get("k_2", org_id="org_fifo") is not None
    assert mem.get("k_3", org_id="org_fifo") is not None
    assert len(mem.list_active_approvals(org_id="org_fifo")) == 2
    mem.clear()
    assert mem.list_recent_records(org_id="org_fifo") == []


def test_payload_mismatch_409_field_diff_and_secret_redaction() -> None:
    unit_diff = compute_payload_diff(
        {"sku": "A1", "qty": 2, "legacy_flag": True, "api_key": "raw_secret_old"},
        {"sku": "A1", "qty": 5, "new_note": "rush", "api_key": "raw_secret_new"},
    )
    assert unit_diff["added"] == {"new_note": "rush"}
    assert unit_diff["removed"] == {"legacy_flag": True}
    assert unit_diff["changed"] == {
        "api_key": {"previous": "[REDACTED]", "current": "[REDACTED]"},
        "qty": {"previous": 2, "current": 5},
    }
    assert unit_diff["changed_fields"] == ["api_key", "legacy_flag", "new_note", "qty"]

    app = FastAPI()
    sdk = AgentNativeSDK(app_name="DiffGateway", store=InMemoryIdempotencyStore())

    @app.post("/orders")
    @agent_action(name="submit_order", description="Create order.")
    async def submit_order(body: OrderMutationInput) -> dict[str, Any]:
        return {"sku": body.sku, "qty": body.qty, "discount_pct": body.discount_pct}

    sdk.mount(app)
    client = TestClient(app)

    first = client.post(
        "/orders",
        json={"sku": "PRO-1", "qty": 3, "discount_pct": 10, "api_key": "sk_secret_alpha_111"},
        headers={"Idempotency-Key": "diff_idem_1"},
    )
    assert first.status_code == 200

    conflict = client.post(
        "/orders",
        json={"sku": "PRO-1", "qty": 9, "discount_pct": 10, "api_key": "sk_secret_beta_222"},
        headers={"Idempotency-Key": "diff_idem_1"},
    )
    assert conflict.status_code == 409
    err = conflict.json()
    assert err["error_code"] == "IDEMPOTENCY_KEY_PAYLOAD_MISMATCH"
    assert "api_key" in err["message"]
    assert "qty" in err["message"]
    assert "sk_secret_alpha_111" not in conflict.text
    assert "sk_secret_beta_222" not in conflict.text
    assert err["retry_example"]["api_key"] == "[REDACTED]"
    diff_meta = err["field_hints"][0]["constraints"]["diff"]
    assert diff_meta["changed"]["qty"] == {"previous": 3, "current": 9}
    assert diff_meta["changed"]["api_key"] == {"previous": "[REDACTED]", "current": "[REDACTED]"}
    sdk.close()


def test_non_destructive_rollback_previews_and_console_focus_ux() -> None:
    app = FastAPI()
    sdk = AgentNativeSDK(app_name="PreviewGateway")

    @app.post("/orders")
    @agent_action(
        name="create_reversible_order",
        description="Reversible mutation.",
        snapshot_fn=lambda payload: {"sku": payload["sku"], "api_key": payload["api_key"]},
        rollback_fn=lambda payload, _snap, _resp: {"undone": payload["sku"]},
    )
    async def create_reversible_order(body: OrderMutationInput) -> dict[str, str]:
        return {"created": body.sku}

    @app.post("/audit")
    @agent_action(
        name="append_irreversible_audit",
        description="Mutation without rollback_fn.",
        snapshot_fn=lambda payload: {"event_type": payload["event_type"], "secret_token": payload["secret_token"]},
    )
    async def append_irreversible_audit(body: AuditAppendInput) -> dict[str, str]:
        return {"logged": body.event_type}

    sdk.mount(app)
    client = TestClient(app)

    empty_preview = client.get("/mcp/transactions/tx_missing/preview-rollback").json()
    assert empty_preview["would_rollback_count"] == 0
    assert empty_preview["reversible"] is True
    assert len(empty_preview["warnings"]) == 1

    r1 = client.post(
        "/orders",
        json={"sku": "ENT-9", "qty": 1, "api_key": "super_secret_snap_key"},
        headers={"Idempotency-Key": "pv_1", "X-Agent-Transaction-Id": "tx_mix", "X-Org-Id": "org_pv"},
    )
    r2 = client.post(
        "/audit",
        json={"event_type": "ORDER_CREATED", "secret_token": "audit_secret_99"},
        headers={"Idempotency-Key": "pv_2", "X-Agent-Transaction-Id": "tx_mix", "X-Org-Id": "org_pv"},
    )
    assert r1.status_code == 200
    assert r2.status_code == 200

    single_pv = client.get("/mcp/rollback/pv_1/preview", headers={"X-Org-Id": "org_pv"})
    assert single_pv.status_code == 200
    sp_data = single_pv.json()
    assert sp_data["would_rollback_count"] == 1
    assert sp_data["reversible"] is True
    assert sp_data["transaction_id"] == "tx_mix"
    assert sp_data["steps"][0]["pre_state_snapshot"]["api_key"] == "[REDACTED]"

    tx_pv = client.get("/mcp/transactions/tx_mix/preview-rollback", headers={"X-Org-Id": "org_pv"})
    assert tx_pv.status_code == 200
    tp_data = tx_pv.json()
    assert tp_data["would_rollback_count"] == 2
    assert tp_data["lifo_actions"] == ["append_irreversible_audit", "create_reversible_order"]
    assert tp_data["reversible"] is False
    assert any("append_irreversible_audit" in w for w in tp_data["warnings"])
    assert "super_secret_snap_key" not in tx_pv.text
    assert "audit_secret_99" not in tx_pv.text

    stored_after_preview = sdk.store.get("pv_1", org_id="org_pv")
    assert stored_after_preview is not None and stored_after_preview.rolled_back is False

    console_html = client.get("/mcp/console").text
    assert 'id="rollback-preview-box"' in console_html
    assert 'id="status-filter"' in console_html
    assert 'id="tx-filter"' in console_html
    assert 'id="copy-curl-btn"' in console_html
    assert "aria-busy" in console_html
    assert "lastFocusedTrigger" in console_html

    manifest = client.get("/mcp/tools.json").json()
    assert manifest["app_version"] == sdk.app_version
    assert manifest["metrics_endpoint"] == "/mcp/metrics"
    assert manifest["rollback_preview_endpoint"] == "/mcp/rollback/{idempotency_key}/preview"
    assert manifest["transaction_rollback_preview_endpoint"] == "/mcp/transactions/{transaction_id}/preview-rollback"
    sdk.close()


def test_per_tenant_rate_limiting_429_and_headers() -> None:
    with pytest.raises(ValueError, match="rate_limit_rps"):
        TenantRateLimiter(0.0)
    with pytest.raises(ValueError, match="rate_limit_burst"):
        TenantRateLimiter(5.0, burst=0)

    small_limiter = TenantRateLimiter(10.0, burst=2, max_orgs=2)
    assert small_limiter.check("org_1").allowed is True
    assert small_limiter.check("org_2").allowed is True
    assert small_limiter.check("org_3").allowed is True

    app = FastAPI()
    sdk = AgentNativeSDK(
        app_name="RateLimitedGateway",
        rate_limit_rps=0.5,
        rate_limit_burst=2,
    )

    @app.post("/orders")
    @agent_action(name="fast_order", description="Rate-limited order endpoint.")
    async def fast_order(body: OrderMutationInput) -> dict[str, str]:
        return {"sku": body.sku}

    sdk.mount(app)
    client = TestClient(app)

    ok1 = client.post("/orders", json={"sku": "RL-1", "qty": 1}, headers={"X-Org-Id": "org_noisy"})
    assert ok1.status_code == 200
    assert ok1.headers.get("X-RateLimit-Limit") == "2"
    assert ok1.headers.get("X-RateLimit-Remaining") == "1"

    rpc_ok2 = client.post(
        "/mcp/rpc",
        headers={"X-Org-Id": "org_noisy"},
        json={
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "fast_order", "arguments": {"sku": "RL-2", "qty": 1}},
        },
    )
    assert rpc_ok2.status_code == 200
    assert rpc_ok2.json()["result"]["isError"] is False

    throttled = client.post("/orders", json={"sku": "RL-3", "qty": 1}, headers={"X-Org-Id": "org_noisy"})
    assert throttled.status_code == 429
    assert throttled.json()["error_code"] == "RATE_LIMIT_EXCEEDED"
    assert throttled.headers.get("X-RateLimit-Remaining") == "0"
    assert int(throttled.headers.get("Retry-After", "0")) >= 1

    rpc_throttled = client.post(
        "/mcp/rpc",
        headers={"X-Org-Id": "org_noisy"},
        json={
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "fast_order", "arguments": {"sku": "RL-4", "qty": 1}},
        },
    )
    assert rpc_throttled.status_code == 429
    assert rpc_throttled.json()["error_code"] == "RATE_LIMIT_EXCEEDED"

    clean_tenant = client.post("/orders", json={"sku": "RL-CLEAN", "qty": 1}, headers={"X-Org-Id": "org_clean"})
    assert clean_tenant.status_code == 200
    sdk.close()


def test_prometheus_openmetrics_endpoint_and_label_escaping() -> None:
    app = FastAPI()
    sdk = AgentNativeSDK(app_name="MetricsGateway")

    @app.post("/orders")
    @agent_action(
        name="metric_order",
        description="Tracked order action.",
        rollback_fn=lambda payload, _snap, _resp: {"undone": payload["sku"]},
    )
    async def metric_order(body: OrderMutationInput) -> dict[str, str]:
        return {"sku": body.sku}

    sdk.mount(app)
    client = TestClient(app)

    tricky_org = 'org_"quoted"\\slash'
    bad = client.post(
        "/orders",
        json={"sku": "X", "qty": 0},
        headers={"X-Org-Id": tricky_org, "X-Agent-Transaction-Id": "tx_m"},
    )
    assert bad.status_code == 422

    healed = client.post(
        "/orders",
        json={"sku": "OK-1", "qty": 2},
        headers={"X-Org-Id": tricky_org, "X-Agent-Transaction-Id": "tx_m", "Idempotency-Key": "m_k1"},
    )
    assert healed.status_code == 200

    rb = client.post("/mcp/rollback/m_k1", headers={"X-Org-Id": tricky_org})
    assert rb.status_code == 200

    prom = client.get("/mcp/metrics")
    assert prom.status_code == 200
    assert "text/plain; version=0.0.4" in prom.headers.get("content-type", "")
    text = prom.text
    assert "# TYPE agent_sdk_requests_total counter" in text
    assert 'agent_sdk_requests_total{org_id="org_\\"quoted\\"\\\\slash"} 2' in text
    assert 'agent_sdk_validation_errors_total{org_id="org_\\"quoted\\"\\\\slash"} 1' in text
    assert 'agent_sdk_self_healed_total{org_id="org_\\"quoted\\"\\\\slash"} 1' in text
    assert 'agent_sdk_rollbacks_total{org_id="org_\\"quoted\\"\\\\slash"} 1' in text

    unseen = client.get("/mcp/metrics?org_id=org_never_seen")
    assert unseen.status_code == 200
    assert 'agent_sdk_requests_total{org_id="org_never_seen"} 0' in unseen.text
    sdk.close()

    auth_app = FastAPI()
    auth_sdk = AgentNativeSDK(app_name="AuthMetrics", api_keys={"tok_m": "org_metrics_bound"})
    auth_sdk.mount(auth_app)
    auth_client = TestClient(auth_app)
    assert auth_client.get("/mcp/metrics").status_code == 401
    ok_metrics = auth_client.get("/mcp/metrics", headers={"Authorization": "Bearer tok_m"})
    assert ok_metrics.status_code == 200
    assert 'org_id="org_metrics_bound"' in ok_metrics.text
    auth_sdk.close()


def test_dual_init_v03_symbol_exports() -> None:
    shim_path = Path(__file__).resolve().parents[1] / "python" / "agent_native_sdk" / "__init__.py"
    spec = importlib.util.spec_from_file_location("agent_native_sdk_shim_check", shim_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert list(src_pkg.__all__) == sorted(src_pkg.__all__)
    assert list(mod.__all__) == list(src_pkg.__all__)
    for sym in src_pkg.__all__:
        assert hasattr(src_pkg, sym)
        assert hasattr(mod, sym)
