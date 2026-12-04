"""T0.5 agent-ready error contract tests (autoplan DX/eng review 2026-11-30).

Pins: fix/hint + retryable/retry_after_seconds/side_effects on every 4xx,
evidence-based side_effects ('none' pre-dispatch, 'unknown' on 5xx/timeout),
trace_id + X-Agent-Trace-Id on 500 bodies, structured failed_steps/completed_steps
on rollback partial_failure (errors[] retained), -32602 data.param naming,
redaction on dry-run state_diff + RollbackResult surfaces, known_org diagnostics.
"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from agent_native_sdk import AgentNativeSDK, agent_action


def _contract_fields(body: dict[str, Any]) -> None:
    for key in ("fix", "hint", "retryable", "side_effects"):
        assert key in body, f"missing contract field {key} in {body}"


def test_4xx_contract_fields_present() -> None:
    app = FastAPI()
    sdk = AgentNativeSDK(app_name="Contract4xx")

    @app.post("/gate")
    @agent_action(name="gated_op", description="Requires dry-run.", require_dry_run=True)
    async def gated_op(request: Request) -> dict[str, Any]:
        return {"ok": True}

    sdk.mount(app)
    client = TestClient(app)

    resp = client.post("/gate", json={})
    assert resp.status_code == 428
    body = resp.json()
    assert body["error_code"] == "DRY_RUN_REQUIRED"
    _contract_fields(body)
    assert body["fix"]
    assert body["hint"]
    assert body["retryable"] is True
    assert body["side_effects"] == "none"
    sdk.close()


def test_idempotency_conflicts_contract() -> None:
    app = FastAPI()
    sdk = AgentNativeSDK(app_name="Contract409")
    state: dict[str, Any] = {}

    @app.post("/mut")
    @agent_action(name="mut_op", description="Mutating op.", destructive=True)
    async def mut_op(request: Request) -> dict[str, Any]:
        state["calls"] = state.get("calls", 0) + 1
        return {"calls": state["calls"]}

    sdk.mount(app)
    client = TestClient(app)

    first = client.post("/mut", json={}, headers={"Idempotency-Key": "k1"})
    assert first.status_code == 200

    mismatch = client.post("/mut", json={"different": True}, headers={"Idempotency-Key": "k1"})
    assert mismatch.status_code == 409
    body = mismatch.json()
    assert body["error_code"] == "IDEMPOTENCY_KEY_PAYLOAD_MISMATCH"
    _contract_fields(body)
    assert body["retryable"] is True
    assert body["side_effects"] == "none"

    assert client.post("/mcp/rollback/k1").status_code == 200
    rolled = client.post("/mut", json={}, headers={"Idempotency-Key": "k1"})
    assert rolled.status_code == 409
    rbody = rolled.json()
    assert rbody["error_code"] == "IDEMPOTENCY_KEY_ALREADY_ROLLED_BACK"
    _contract_fields(rbody)
    assert rbody["retryable"] is False
    assert rbody["side_effects"] == "none"
    sdk.close()


def test_global_rollback_disabled_contract() -> None:
    app = FastAPI()
    sdk = AgentNativeSDK(app_name="Contract403", enable_global_rollback=False)

    @app.post("/mut")
    @agent_action(name="mut_op", description="Mutating op.", destructive=True)
    async def mut_op(request: Request) -> dict[str, Any]:
        return {"ok": True}

    sdk.mount(app)
    client = TestClient(app)
    client.post("/mut", json={}, headers={"Idempotency-Key": "g1"})

    resp = client.post("/mcp/rollback-all")
    # global rollback disabled surfaces as 403 via AgentActionError path
    assert resp.status_code == 403
    body = resp.json()
    assert body["error_code"] == "GLOBAL_ROLLBACK_DISABLED"
    _contract_fields(body)
    assert body["retryable"] is False
    assert "enable_global_rollback" in (body["fix"] or "")
    sdk.close()


def test_500_carries_trace_id_and_unknown_side_effects() -> None:
    app = FastAPI()
    sdk = AgentNativeSDK(app_name="Contract500")

    @app.post("/boom")
    @agent_action(name="boom_op", description="Always raises.")
    async def boom_op(request: Request) -> dict[str, Any]:
        raise RuntimeError("kaboom")

    sdk.mount(app)
    client = TestClient(app)
    resp = client.post("/boom", json={})
    assert resp.status_code == 500
    body = resp.json()
    assert body["error_code"] == "INTERNAL_ACTION_ERROR"
    _contract_fields(body)
    assert body["side_effects"] == "unknown"
    assert body["retryable"] is True
    assert body["trace_id"]
    assert resp.headers.get("X-Agent-Trace-Id") == body["trace_id"]
    sdk.close()


def test_timeout_side_effects_unknown_not_none() -> None:
    app = FastAPI()
    sdk = AgentNativeSDK(app_name="ContractTimeout", action_timeout_seconds=0.05)

    @app.post("/slow")
    @agent_action(name="slow_op", description="Slow read-only op.", read_only=True)
    async def slow_op(request: Request) -> dict[str, Any]:
        await __import__("asyncio").sleep(0.3)
        return {"ok": True}

    sdk.mount(app)
    client = TestClient(app)
    resp = client.post("/slow", json={})
    assert resp.status_code == 504
    body = resp.json()
    assert body["error_code"] == "ACTION_TIMEOUT"
    _contract_fields(body)
    # Timeout may have partially applied effects — never claim 'none'.
    assert body["side_effects"] == "unknown"
    sdk.close()


def test_rollback_partial_failure_structured_steps() -> None:
    app = FastAPI()
    sdk = AgentNativeSDK(app_name="ContractRollback")

    async def bad_rollback(_p: dict[str, Any], _s: dict[str, Any], _r: Any) -> dict[str, Any]:
        raise RuntimeError("rollback boom")

    @app.post("/mut")
    @agent_action(
        name="fragile_op",
        description="Mutating op whose rollback fails.",
        destructive=True,
        rollback_fn=bad_rollback,
    )
    async def fragile_op(request: Request) -> dict[str, Any]:
        return {"ok": True}

    sdk.mount(app)
    client = TestClient(app)
    live = client.post("/mut", json={}, headers={"Idempotency-Key": "rb1"})
    assert live.status_code == 200

    resp = client.post("/mcp/rollback/rb1")
    assert resp.status_code == 500
    body = resp.json()
    assert body["status"] == "partial_failure"
    assert isinstance(body["errors"], list) and body["errors"]
    assert body["errors"][0].startswith("fragile_op")
    assert len(body["failed_steps"]) == 1
    step = body["failed_steps"][0]
    assert step["action_name"] == "fragile_op"
    assert step["idempotency_key"] == "rb1"
    assert step["error_code"] == "ROLLBACK_STEP_FAILED"
    assert "rollback boom" in step["message"]
    assert body["completed_steps"] == []
    sdk.close()


def test_dry_run_state_diff_redacted() -> None:
    app = FastAPI()
    sdk = AgentNativeSDK(app_name="ContractRedact")

    def snap(_payload: dict[str, Any]) -> dict[str, Any]:
        return {"api_key": "sk-live-secret", "name": "widget"}

    @app.post("/item")
    @agent_action(
        name="make_item",
        description="Creates an item.",
        destructive=True,
        require_dry_run=True,
        snapshot_fn=snap,
    )
    async def make_item(request: Request) -> dict[str, Any]:
        return {"ok": True}

    sdk.mount(app)
    client = TestClient(app)
    resp = client.post("/item", json={"name": "w"}, headers={"X-Dry-Run": "true"})
    assert resp.status_code == 200
    diff = resp.json()["state_diff"]
    rendered = str(diff)
    assert "sk-live-secret" not in rendered
    assert "[REDACTED]" in rendered
    sdk.close()


def test_rpc_invalid_params_names_param() -> None:
    app = FastAPI()
    sdk = AgentNativeSDK(app_name="ContractRpc")

    @app.post("/ping")
    @agent_action(name="ping_op", description="Ping.", read_only=True)
    async def ping_op(request: Request) -> dict[str, Any]:
        return {"pong": True}

    sdk.mount(app)
    client = TestClient(app)

    missing_name = client.post(
        "/mcp/rpc",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"arguments": {}}},
    )
    assert missing_name.status_code == 200
    err = missing_name.json()["error"]
    assert err["code"] == -32602
    assert err["data"]["param"] == "name"

    bad_args = client.post(
        "/mcp/rpc",
        json={
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "ping_op", "arguments": "nope"},
        },
    )
    assert bad_args.json()["error"]["data"]["param"] == "arguments"
    sdk.close()
