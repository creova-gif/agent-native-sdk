"""Enterprise security pentest, progressive rollout mode, redaction, WCAG console, and benchmark tests."""

from __future__ import annotations

import importlib
from typing import Any, cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel, ConfigDict, Field

from agent_native_sdk import (
    AgentNativeSDK,
    agent_action,
    redact_sensitive_data,
    resolve_gateway_mode,
)
from benchmarks.run_benchmarks import run_all_benchmarks


class SecretPaymentInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    customer_id: str = Field(..., min_length=2)
    amount_cents: int = Field(..., gt=0)
    api_key: str = Field(..., min_length=4)
    cvv: str = Field(..., min_length=3, max_length=4)


class SmallInput(BaseModel):
    note: str


class DeletePayload(BaseModel):
    reason: str


class RotateSecretReq(BaseModel):
    service: str
    api_key: str


class ArchiveItem(BaseModel):
    item_id: str


def _assert_security_headers(headers: Any) -> None:
    assert headers.get("X-Content-Type-Options") == "nosniff"
    assert headers.get("X-Frame-Options") == "DENY"
    assert headers.get("Referrer-Policy") == "no-referrer"
    assert headers.get("Cache-Control") == "no-store"


def test_api_key_auth_and_tenant_mismatch_protection() -> None:
    db_rows: dict[str, dict[str, Any]] = {}
    app = FastAPI()
    sdk = AgentNativeSDK(
        app_name="ZeroTrustCRM",
        api_keys={
            "ansdk_key_acme_secret_01": "org_acme",
            "ansdk_key_beta_secret_02": "org_beta",
        },
        enable_global_rollback=True,
    )

    @app.post("/vault/charges")
    @agent_action(
        name="charge_card",
        description="Execute a tenant-isolated payment mutation.",
        snapshot_fn=lambda payload: {"prior": db_rows.get(payload["customer_id"])},
        rollback_fn=lambda payload, snap, _resp: {"restored": snap.get("prior"), "cid": payload["customer_id"]},
    )
    async def charge_card(body: SecretPaymentInput) -> dict[str, Any]:
        record = {"customer_id": body.customer_id, "amount_cents": body.amount_cents}
        db_rows[body.customer_id] = record
        return record

    sdk.mount(app)
    client = TestClient(app)

    llms_resp = client.get("/llms.txt")
    assert llms_resp.status_code == 200
    _assert_security_headers(llms_resp.headers)

    tools_resp = client.get("/mcp/tools.json")
    assert tools_resp.status_code == 200
    _assert_security_headers(tools_resp.headers)

    valid_payload = {
        "customer_id": "cust_10",
        "amount_cents": 4500,
        "api_key": "sk_live_downstream_999",
        "cvv": "842",
    }

    for method, path in [
        ("POST", "/vault/charges"),
        ("GET", "/mcp/diagnostics"),
        ("GET", "/mcp/records"),
        ("GET", "/mcp/approvals"),
        ("POST", "/mcp/rpc"),
        ("POST", "/mcp/rollback/idem_1"),
        ("POST", "/mcp/transactions/tx_1/rollback"),
        ("POST", "/mcp/rollback-all"),
    ]:
        resp = client.request(method, path, json=valid_payload if method == "POST" else None)
        assert resp.status_code == 401, f"Expected 401 on {method} {path}"
        assert resp.json()["error_code"] == "AUTHENTICATION_REQUIRED"

    bad_token_resp = client.post(
        "/vault/charges",
        json=valid_payload,
        headers={"Authorization": "Bearer wrong_secret_value"},
    )
    assert bad_token_resp.status_code == 401
    assert bad_token_resp.json()["error_code"] == "AUTHENTICATION_REQUIRED"

    spoof_action = client.post(
        "/vault/charges",
        json=valid_payload,
        headers={
            "Authorization": "bearer ansdk_key_acme_secret_01",
            "X-Org-Id": "org_beta",
        },
    )
    assert spoof_action.status_code == 403
    assert spoof_action.json()["error_code"] == "TENANT_MISMATCH"

    for method, path in [
        ("GET", "/mcp/diagnostics"),
        ("GET", "/mcp/records"),
        ("GET", "/mcp/approvals"),
        ("POST", "/mcp/rollback/idem_1"),
        ("POST", "/mcp/transactions/tx_1/rollback"),
        ("POST", "/mcp/rollback-all"),
    ]:
        spoof_mcp = client.request(
            method,
            path,
            headers={"X-API-Key": "ansdk_key_acme_secret_01", "X-Org-Id": "org_beta"},
        )
        assert spoof_mcp.status_code == 403
        assert spoof_mcp.json()["error_code"] == "TENANT_MISMATCH"
        _assert_security_headers(spoof_mcp.headers)

    ok_acme = client.post(
        "/vault/charges",
        json=valid_payload,
        headers={
            "Authorization": "bearer ansdk_key_acme_secret_01",
            "Idempotency-Key": "idem_acme_1",
            "X-Agent-Transaction-Id": "tx_acme_1",
        },
    )
    assert ok_acme.status_code == 200
    assert ok_acme.headers.get("X-Agent-Action") == "charge_card"

    beta_records = client.get(
        "/mcp/records",
        headers={"X-API-Key": "ansdk_key_beta_secret_02"},
    )
    assert beta_records.status_code == 200
    assert beta_records.json() == {"org_id": "org_beta", "records": []}

    acme_records = client.get(
        "/mcp/records?limit=invalid_int",
        headers={"X-API-Key": "ansdk_key_acme_secret_01"},
    )
    assert acme_records.status_code == 200
    assert acme_records.json()["org_id"] == "org_acme"
    assert len(acme_records.json()["records"]) == 1

    rpc_meta_spoof = client.post(
        "/mcp/rpc",
        headers={"Authorization": "Bearer ansdk_key_acme_secret_01"},
        json={
            "jsonrpc": "2.0",
            "id": 77,
            "method": "tools/call",
            "params": {
                "name": "charge_card",
                "arguments": valid_payload,
                "_meta": {"orgId": "org_beta"},
            },
        },
    )
    assert rpc_meta_spoof.status_code == 200
    rpc_result = rpc_meta_spoof.json()["result"]
    assert rpc_result["isError"] is True
    assert rpc_result["structuredContent"]["error_code"] == "TENANT_MISMATCH"

    sdk.close()


def test_max_body_bytes_payload_too_large_413() -> None:
    app = FastAPI()
    sdk = AgentNativeSDK(app_name="SizeGuardAPI", max_body_bytes=128)

    @app.post("/notes")
    @agent_action(name="save_note", description="Save short note.")
    async def save_note(body: SmallInput) -> dict[str, str]:
        return {"saved": body.note}

    sdk.mount(app)
    client = TestClient(app)

    oversized = {"note": "x" * 300}
    resp = client.post("/notes", json=oversized)
    assert resp.status_code == 413
    data = resp.json()
    assert data["error_code"] == "PAYLOAD_TOO_LARGE"
    assert data["action_name"] == "save_note"
    assert data["field_hints"][0]["constraints"]["max_bytes"] == 128
    assert resp.headers.get("X-Agent-Action") == "save_note"

    rpc_oversized = client.post(
        "/mcp/rpc",
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "save_note", "arguments": oversized},
        },
    )
    assert rpc_oversized.status_code == 413
    assert rpc_oversized.json()["error_code"] == "PAYLOAD_TOO_LARGE"
    _assert_security_headers(rpc_oversized.headers)

    ok_resp = client.post("/notes", json={"note": "short"})
    assert ok_resp.status_code == 200
    assert ok_resp.json() == {"saved": "short"}
    sdk.close()


def test_gateway_modes_enforcing_shadow_disabled_and_validation(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ValueError, match="Invalid gateway mode"):
        resolve_gateway_mode(cast(Any, "invalid_mode"))

    monkeypatch.setenv("AGENT_SDK_MODE", "shadow")
    assert resolve_gateway_mode() == "shadow"
    monkeypatch.setenv("AGENT_SDK_MODE", "unknown_fallback")
    assert resolve_gateway_mode() == "enforcing"
    monkeypatch.delenv("AGENT_SDK_MODE", raising=False)

    shadow_app = FastAPI()
    shadow_sdk = AgentNativeSDK(app_name="ShadowApp", mode="shadow")

    @shadow_app.post("/purge")
    @agent_action(
        name="purge_cache",
        description="Destructive cache purge.",
        destructive=True,
        require_dry_run=True,
    )
    async def purge_cache(body: DeletePayload) -> dict[str, str]:
        return {"purged": body.reason}

    shadow_sdk.mount(shadow_app)
    shadow_client = TestClient(shadow_app)

    live_shadow = shadow_client.post("/purge", json={"reason": "migration"})
    assert live_shadow.status_code == 200
    assert live_shadow.json() == {"purged": "migration"}
    assert live_shadow.headers.get("X-Agent-Action") == "purge_cache"
    assert shadow_client.get("/mcp/diagnostics").json()["total_requests"] == 1

    dry_shadow = shadow_client.post(
        "/purge",
        json={"reason": "migration"},
        headers={"X-Dry-Run": "true"},
    )
    assert dry_shadow.status_code == 200
    assert dry_shadow.json()["would_succeed"] is True
    shadow_sdk.close()

    disabled_app = FastAPI()
    disabled_sdk = AgentNativeSDK(app_name="DisabledApp", mode="disabled")
    calls = {"count": 0}

    @disabled_app.post("/purge")
    @agent_action(
        name="purge_disabled",
        description="Bypassed when disabled.",
        destructive=True,
        require_dry_run=True,
    )
    async def purge_disabled(body: DeletePayload) -> dict[str, int]:
        calls["count"] += 1
        return {"calls": calls["count"]}

    disabled_sdk.mount(disabled_app)
    disabled_client = TestClient(disabled_app)

    r1 = disabled_client.post(
        "/purge",
        json={"reason": "incident_bypass"},
        headers={"Idempotency-Key": "same_key"},
    )
    r2 = disabled_client.post(
        "/purge",
        json={"reason": "incident_bypass"},
        headers={"Idempotency-Key": "same_key"},
    )
    assert r1.status_code == 200
    assert r2.status_code == 200
    assert r2.json()["calls"] == 2
    assert r1.headers.get("X-Agent-Action") is None
    disabled_sdk.close()


def test_sensitive_field_redaction_in_records_and_telemetry() -> None:
    original: dict[str, Any] = {
        "customer": "Acme",
        "tokens_used": 420,
        "nested": {
            "password": "hunter2_value",
            "client_secret": "sec_abc",
            "auth_token": "tok_xyz",
            "cookie": "sid=secret",
            "items": [{"cvv": "999", "label": "card"}],
        },
    }
    redacted = redact_sensitive_data(original)
    assert original["nested"]["password"] == "hunter2_value"
    assert redacted["tokens_used"] == 420
    assert redacted["nested"]["password"] == "[REDACTED]"
    assert redacted["nested"]["client_secret"] == "[REDACTED]"
    assert redacted["nested"]["auth_token"] == "[REDACTED]"
    assert redacted["nested"]["cookie"] == "[REDACTED]"
    assert redacted["nested"]["items"][0]["cvv"] == "[REDACTED]"
    assert redacted["nested"]["items"][0]["label"] == "card"

    deep: Any = {"api_key": "leaf_secret"}
    for _ in range(8):
        deep = {"layer": deep}
    capped = redact_sensitive_data(deep)
    assert isinstance(capped, dict)

    observed_rollback_snapshots: list[dict[str, Any]] = []
    app = FastAPI()
    sdk = AgentNativeSDK(app_name="RedactionGateway")

    def _record_rb(_payload: dict[str, Any], snap: dict[str, Any], _resp: Any) -> dict[str, Any]:
        observed_rollback_snapshots.append(dict(snap))
        return {"restored_service": snap["service"]}

    @app.post("/secrets/rotate")
    @agent_action(
        name="rotate_secret",
        description="Rotate downstream API credential.",
        snapshot_fn=lambda payload: {"service": payload["service"], "previous_api_key": "old_raw_secret_77"},
        rollback_fn=_record_rb,
    )
    async def rotate_secret(body: RotateSecretReq) -> dict[str, str]:
        return {"service": body.service, "access_token": "issued_live_token_88"}

    sdk.mount(app)
    client = TestClient(app)

    commit = client.post(
        "/secrets/rotate",
        json={"service": "billing", "api_key": "new_raw_secret_99"},
        headers={"Idempotency-Key": "rot_idem_1", "X-Org-Id": "org_sec"},
    )
    assert commit.status_code == 200

    rec_resp = client.get("/mcp/records?limit=10", headers={"X-Org-Id": "org_sec"})
    assert rec_resp.status_code == 200
    records = rec_resp.json()["records"]
    assert len(records) == 1
    rec = records[0]
    assert rec["request_payload"]["api_key"] == "[REDACTED]"
    assert rec["pre_state_snapshot"]["previous_api_key"] == "[REDACTED]"
    assert rec["response_body"]["access_token"] == "[REDACTED]"
    assert "lease_token" not in rec
    assert "response_headers" not in rec
    assert "response_raw_bytes" not in rec

    rb = client.post("/mcp/rollback/rot_idem_1", headers={"X-Org-Id": "org_sec"})
    assert rb.status_code == 200
    assert observed_rollback_snapshots == [{"service": "billing", "previous_api_key": "old_raw_secret_77"}]
    sdk.close()


def test_records_since_seq_cursor_pagination() -> None:
    app = FastAPI()
    sdk = AgentNativeSDK(app_name="CursorCheck")

    @app.post("/items/{item_id}")
    @agent_action(name="create_item", description="Create an item.")
    async def create_item(item_id: str) -> dict[str, str]:
        return {"item_id": item_id}

    sdk.mount(app)
    client = TestClient(app)
    for i in range(3):
        resp = client.post(
            f"/items/i{i}",
            headers={"Idempotency-Key": f"cur-{i}", "X-Org-Id": "org_cur"},
        )
        assert resp.status_code == 200

    page1 = client.get(
        "/mcp/records?since_seq=0&limit=2", headers={"X-Org-Id": "org_cur"}
    )
    assert page1.status_code == 200
    body1 = page1.json()
    assert len(body1["records"]) == 2
    assert body1["records"][0]["idempotency_key"] == "cur-0"
    assert body1["records"][1]["idempotency_key"] == "cur-1"
    nxt = body1["next_since_seq"]
    assert isinstance(body1["gaps"], list)

    page2 = client.get(
        f"/mcp/records?since_seq={nxt}&limit=2", headers={"X-Org-Id": "org_cur"}
    )
    body2 = page2.json()
    assert len(body2["records"]) == 1
    assert body2["records"][0]["idempotency_key"] == "cur-2"

    # No cursor param: legacy newest-first shape is unchanged (no page keys).
    legacy = client.get("/mcp/records?limit=10", headers={"X-Org-Id": "org_cur"})
    lbody = legacy.json()
    assert "next_since_seq" not in lbody
    assert lbody["records"][0]["idempotency_key"] == "cur-2"
    sdk.close()


def test_error_contract_echoes_transaction_id() -> None:
    app = FastAPI()
    sdk = AgentNativeSDK(app_name="TxEcho")

    @app.post("/items/{item_id}")
    @agent_action(name="create_item", description="Create an item.")
    async def create_item(item_id: str, quantity: int) -> dict[str, str]:
        return {"item_id": item_id}

    sdk.mount(app)
    client = TestClient(app)
    resp = client.post(
        "/items/i1",
        json={"quantity": "not-an-int"},
        headers={"X-Agent-Transaction-Id": "txn_echo_1", "X-Org-Id": "org_tx"},
    )
    assert resp.status_code == 422
    assert resp.json()["transaction_id"] == "txn_echo_1"

    no_tx = client.post("/items/i1", json={"quantity": "nope"}, headers={"X-Org-Id": "org_tx"})
    assert no_tx.status_code == 422
    assert no_tx.json()["transaction_id"] is None
    sdk.close()


def test_per_action_rate_limit_override() -> None:
    app = FastAPI()
    sdk = AgentNativeSDK(app_name="ActionLimit")

    @app.post("/items/{item_id}")
    @agent_action(name="create_item", description="Create an item.", rate_limit_rps=1.0, rate_limit_burst=1)
    async def create_item(item_id: str) -> dict[str, str]:
        return {"item_id": item_id}

    @app.post("/bulk")
    @agent_action(name="bulk_op", description="Unlimited op.")
    async def bulk_op() -> dict[str, str]:
        return {"ok": "true"}

    sdk.mount(app)
    client = TestClient(app)

    first = client.post("/items/a", headers={"Idempotency-Key": "rl-1", "X-Org-Id": "org_rl"})
    assert first.status_code == 200
    denied = client.post("/items/b", headers={"Idempotency-Key": "rl-2", "X-Org-Id": "org_rl"})
    assert denied.status_code == 429
    body = denied.json()
    assert body["error_code"] == "RATE_LIMIT_EXCEEDED"
    assert body["action_name"] == "create_item"

    # A different action keeps its own bucket: same org, same window, still allowed.
    other = client.post("/bulk", headers={"Idempotency-Key": "rl-3", "X-Org-Id": "org_rl"})
    assert other.status_code == 200

    # RPC tools/call enforces the same per-action bucket.
    rpc = client.post(
        "/mcp/rpc",
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "create_item", "arguments": {"item_id": "c"}},
        },
        headers={"X-Org-Id": "org_rl"},
    )
    assert rpc.status_code == 200
    rpc_err = rpc.json().get("error")
    assert rpc_err is not None
    assert rpc_err["data"]["error_code"] == "RATE_LIMIT_EXCEEDED"
    assert rpc_err["data"]["retry_after_seconds"] > 0
    sdk.close()


def test_governance_console_csp_wcag_and_endpoints() -> None:
    app = FastAPI()
    sdk = AgentNativeSDK(app_name="Acme <script>alert(1)</script> Portal")

    @app.post("/archive")
    @agent_action(
        name="archive_item",
        description="Archive record after dry-run preview.",
        destructive=True,
        require_dry_run=True,
    )
    async def archive_item(body: ArchiveItem) -> dict[str, str]:
        return {"archived": body.item_id}

    sdk.mount(app)
    client = TestClient(app)

    manifest = client.get("/mcp/tools.json").json()
    assert manifest["console_endpoint"] == "/mcp/console"

    console_resp = client.get("/mcp/console")
    assert console_resp.status_code == 200
    assert "text/html" in console_resp.headers.get("content-type", "")
    _assert_security_headers(console_resp.headers)
    csp = console_resp.headers.get("Content-Security-Policy", "")
    assert "default-src 'none'" in csp
    assert "frame-ancestors 'none'" in csp

    html_body = console_resp.text
    assert '<html lang="en">' in html_body
    assert '<meta name="viewport"' in html_body
    assert 'href="#main-content"' in html_body
    assert '<main id="main-content"' in html_body
    assert "<header" in html_body
    assert "<nav" in html_body
    assert 'aria-live="polite"' in html_body
    assert "<dialog" in html_body
    assert "prefers-reduced-motion: reduce" in html_body
    assert "@media (max-width: 1020px)" in html_body
    # AgentNative brand-kit tokens (Paper canonical light product register)
    assert "#E8930C" in html_body  # accent
    assert "#2F6FED" in html_body  # preview
    assert "#1E8E4F" in html_body  # success
    assert "#0D0F12" in html_body  # dark island surface
    assert "font-src 'self'" in csp
    assert "<script>alert(1)</script>" not in html_body

    dry = client.post(
        "/archive",
        json={"item_id": "itm_55"},
        headers={"X-Dry-Run": "true", "X-Org-Id": "org_ui"},
    )
    assert dry.status_code == 200

    approvals = client.get("/mcp/approvals", headers={"X-Org-Id": "org_ui"}).json()
    assert approvals["org_id"] == "org_ui"
    assert len(approvals["approvals"]) == 1
    assert approvals["approvals"][0]["ttl_remaining_seconds"] > 0

    live = client.post(
        "/archive",
        json={"item_id": "itm_55"},
        headers={"X-Org-Id": "org_ui", "Idempotency-Key": "ui_idem_1"},
    )
    assert live.status_code == 200
    after_approvals = client.get("/mcp/approvals", headers={"X-Org-Id": "org_ui"}).json()
    assert after_approvals["approvals"] == []
    sdk.close()

    no_console_app = FastAPI()
    no_console_sdk = AgentNativeSDK(app_name="HeadlessGateway", enable_console=False)
    no_console_sdk.mount(no_console_app)
    no_console_client = TestClient(no_console_app)
    assert no_console_client.get("/mcp/tools.json").json()["console_endpoint"] is None
    disabled_resp = no_console_client.get("/mcp/console")
    assert disabled_resp.status_code == 404
    assert disabled_resp.json()["error_code"] == "CONSOLE_DISABLED"
    _assert_security_headers(disabled_resp.headers)
    no_console_sdk.close()


def test_console_font_route_whitelist_and_packaging() -> None:
    app = FastAPI()
    sdk = AgentNativeSDK(app_name="FontSuite")
    sdk.mount(app)
    client = TestClient(app)

    resp = client.get("/mcp/fonts/jetbrains-mono-latin.woff2")
    assert resp.status_code == 200
    assert resp.headers.get("content-type") == "font/woff2"
    assert resp.content[:4] == b"wOF2"
    assert "immutable" in resp.headers.get("cache-control", "")

    # Name whitelist: unknown names and traversal attempts are both rejected.
    assert client.get("/mcp/fonts/does-not-exist.woff2").status_code == 404
    assert client.get("/mcp/fonts/..%2F..%2Fsdk.py").status_code == 404
    sdk.close()


def test_docker_entrypoint_and_benchmark_harness_smoke(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENT_SDK_DB_PATH", ":memory:")
    monkeypatch.setenv("AGENT_SDK_MAX_BODY_BYTES", "524288")
    mod = importlib.import_module("examples.demo-crm.app")
    importlib.reload(mod)
    entry_client = TestClient(mod.app)
    assert entry_client.get("/llms.txt").status_code == 200
    assert mod.sdk.max_body_bytes == 524_288
    mod.sdk.close()

    report = run_all_benchmarks(iterations=15)
    assert report.crm_completion_rate == 1.0
    assert report.token_reduction_pct > 50.0
    assert report.retry_reduction_pct > 50.0
    assert report.rollback_restored_exact_state is True
    assert report.burst_load.error_count == 0
    assert report.burst_load.unique_executions == 20
