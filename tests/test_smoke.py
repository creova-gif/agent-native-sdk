from __future__ import annotations

from typing import Any, Literal

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel, ConfigDict, Field

from agent_native_sdk import (
    AgentActionError,
    AgentNativeSDK,
    FieldErrorHint,
    agent_action,
    healthcheck,
)
from agent_native_sdk.demo_crm import create_crm_app
from agent_native_sdk.eval_harness import run_crm_10_task_benchmark


def test_healthcheck() -> None:
    assert healthcheck() == "ok"


def test_llms_txt_and_mcp_tools_manifest_generation() -> None:
    app, _sdk, _db = create_crm_app()
    client = TestClient(app)

    llms_resp = client.get("/llms.txt")
    assert llms_resp.status_code == 200
    text = llms_resp.text
    assert "# AcmeCRM Agent-Native API" in text
    assert "X-Dry-Run: true" in text
    assert "Idempotency-Key" in text
    assert "`create_contact`" in text
    assert "`archive_contact`" in text

    mcp_resp = client.get("/mcp/tools.json")
    assert mcp_resp.status_code == 200
    manifest = mcp_resp.json()
    assert manifest["schema_version"] == "2025-03-26"
    assert manifest["app_name"] == "AcmeCRM Agent-Native API"
    tool_names = {t["name"] for t in manifest["tools"]}
    assert {
        "create_contact",
        "update_contact_tier",
        "create_deal",
        "advance_deal_stage",
        "apply_deal_discount",
        "create_task",
        "complete_task",
        "add_contact_note",
        "archive_contact",
        "get_pipeline_summary",
    }.issubset(tool_names)

    archive_tool = next(t for t in manifest["tools"] if t["name"] == "archive_contact")
    assert archive_tool["annotations"]["destructiveHint"] is True
    assert archive_tool["annotations"]["supportsDryRun"] is True
    assert archive_tool["annotations"]["supportsRollback"] is True


def test_self_correcting_validation_and_domain_errors() -> None:
    app, _sdk, _db = create_crm_app()
    client = TestClient(app)

    bad_resp = client.post(
        "/crm/contacts",
        json={
            "contact_id": "c_999",
            "name": "Test User",
            "email": "test@acme.io",
            "company": "Acme",
            "tier": "super_vip",
        },
    )
    assert bad_resp.status_code == 422
    err = bad_resp.json()
    assert err["status"] == "error"
    assert err["error_code"] == "SCHEMA_VALIDATION_FAILED"
    assert err["action_name"] == "create_contact"
    tier_hint = next(h for h in err["field_hints"] if h["field"] == "tier")
    assert tier_hint["allowed_values"] == ["free", "pro", "enterprise"]
    assert err["retry_example"]["tier"] in ("free", "pro", "enterprise")

    malformed_resp = client.post(
        "/crm/contacts",
        content=b"{not-valid-json",
        headers={"Content-Type": "application/json"},
    )
    assert malformed_resp.status_code == 400
    assert malformed_resp.json()["error_code"] == "INVALID_JSON_BODY"

    archive_err = client.post(
        "/crm/contacts/c_102/archive",
        json={"reason": "No longer active"},
    )
    assert archive_err.status_code == 409
    domain_body = archive_err.json()
    assert domain_body["error_code"] == "OPEN_DEALS_REQUIRE_REASSIGNMENT"
    assert domain_body["retry_example"]["reassign_open_deals_to"] == "c_101"


class ModeUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["normal", "maintenance"] = Field(..., description="System mode")


class TransferInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    amount: float = Field(..., gt=0)


def test_dry_run_preview_and_require_dry_run_gate() -> None:
    state: dict[str, str] = {"mode": "normal"}
    app = FastAPI()
    sdk = AgentNativeSDK(app_name="GateTest")

    @app.post("/system/mode")
    @agent_action(
        name="set_system_mode",
        description="Switch system mode (requires X-Dry-Run preview first).",
        destructive=True,
        require_dry_run=True,
        snapshot_fn=lambda _p: {"mode": state["mode"]},
        rollback_fn=lambda _p, snap, _r: state.update({"mode": str(snap["mode"])}) or snap,
    )
    async def set_system_mode(body: ModeUpdate) -> dict[str, Any]:
        state["mode"] = body.mode
        return {"mode": state["mode"]}

    sdk.mount(app)
    client = TestClient(app)

    blocked = client.post("/system/mode", json={"mode": "maintenance"})
    assert blocked.status_code == 428
    assert blocked.json()["error_code"] == "DRY_RUN_REQUIRED"
    assert state["mode"] == "normal"

    preview = client.post(
        "/system/mode",
        json={"mode": "maintenance"},
        headers={"X-Dry-Run": "true"},
    )
    assert preview.status_code == 200
    preview_body = preview.json()
    assert preview_body["status"] == "dry_run"
    assert preview_body["dry_run"] is True
    assert preview_body["state_diff"]["before"] == {"mode": "normal"}
    assert state["mode"] == "normal"

    live = client.post(
        "/system/mode",
        json={"mode": "maintenance"},
        headers={"Idempotency-Key": "mode_key_1"},
    )
    assert live.status_code == 200
    assert state["mode"] == "maintenance"

    rb = client.post("/mcp/rollback/mode_key_1")
    assert rb.status_code == 200
    assert rb.json()["status"] == "rolled_back"
    assert state["mode"] == "normal"


def test_idempotency_replay_and_conflict_detection() -> None:
    app, _sdk, crm_db = create_crm_app()
    client = TestClient(app)

    payload = {
        "contact_id": "c_500",
        "name": "Replay User",
        "email": "replay@acme.io",
        "company": "Replay Corp",
        "tier": "pro",
        "status": "active",
    }

    first = client.post(
        "/crm/contacts",
        json=payload,
        headers={"Idempotency-Key": "idem_500"},
    )
    assert first.status_code == 200
    assert first.headers.get("X-Idempotent-Replay") == "false"

    second = client.post(
        "/crm/contacts",
        json=payload,
        headers={"Idempotency-Key": "idem_500"},
    )
    assert second.status_code == 200
    assert second.headers.get("X-Idempotent-Replay") == "true"
    assert second.json() == first.json()

    conflict = client.post(
        "/crm/contacts",
        json={**payload, "tier": "enterprise"},
        headers={"Idempotency-Key": "idem_500"},
    )
    assert conflict.status_code == 409
    assert conflict.json()["error_code"] == "IDEMPOTENCY_KEY_PAYLOAD_MISMATCH"

    rb_all_disabled = client.post("/mcp/rollback-all")
    assert rb_all_disabled.status_code == 403
    assert rb_all_disabled.json()["error_code"] == "GLOBAL_ROLLBACK_DISABLED"
    assert crm_db.get_row("contacts", "contact_id", "c_500") is not None

    rb_single = client.post("/mcp/rollback/idem_500")
    assert rb_single.status_code == 200
    assert rb_single.json()["status"] == "rolled_back"
    assert crm_db.get_row("contacts", "contact_id", "c_500") is None

    opt_app, _opt_sdk, opt_db = create_crm_app(enable_global_rollback=True)
    baseline_state = opt_db.dump_state()
    opt_client = TestClient(opt_app)
    opt_create = opt_client.post(
        "/crm/contacts",
        json=payload,
        headers={"Idempotency-Key": "idem_500_opt"},
    )
    assert opt_create.status_code == 200
    assert opt_db.get_row("contacts", "contact_id", "c_500") is not None

    rb_all_enabled = opt_client.post("/mcp/rollback-all")
    assert rb_all_enabled.status_code == 200
    assert rb_all_enabled.json()["status"] == "rolled_back"
    assert opt_db.dump_state() == baseline_state


def test_10_crm_tasks_eval_and_exact_rollback_thresholds() -> None:
    result = run_crm_10_task_benchmark()

    assert len(result.task_metrics) == 10
    assert result.sdk_completion_rate == 1.0
    assert result.sdk_completion_rate > result.raw_rest_completion_rate
    assert result.token_reduction_pct >= 50.0
    assert result.retry_reduction_pct >= 50.0
    assert result.rollback_restored_exact_state is True


def test_custom_dry_run_callback_and_domain_error_in_dry_run() -> None:
    app = FastAPI()
    sdk = AgentNativeSDK(app_name="CustomDryRun")

    def custom_dry_run(payload: dict[str, Any]) -> dict[str, Any]:
        amt = float(payload["amount"])
        if amt > 1000:
            raise AgentActionError(
                "Transfer exceeds daily limit of 1000.",
                error_code="DAILY_LIMIT_EXCEEDED",
                status_code=400,
                field_hints=[
                    FieldErrorHint(
                        field="amount",
                        issue="Amount exceeds 1000 limit",
                        expected_type="number (<= 1000)",
                        suggested_fix="Reduce amount to <= 1000.",
                        example_value=500.0,
                    )
                ],
                retry_example={"amount": 500.0},
            )
        return {
            "would_succeed": True,
            "summary": f"Will transfer ${amt:.2f}",
            "planned_changes": [f"Debit ${amt:.2f}"],
            "state_diff": {"delta": -amt},
        }

    @app.post("/transfer")
    @agent_action(
        name="transfer_funds",
        description="Transfer funds with custom dry-run check.",
        dry_run_fn=custom_dry_run,
    )
    async def transfer_funds(body: TransferInput) -> dict[str, Any]:
        return {"transferred": body.amount}

    sdk.mount(app)
    client = TestClient(app)

    err_dry = client.post("/transfer", json={"amount": 5000}, headers={"X-Dry-Run": "true"})
    assert err_dry.status_code == 400
    assert err_dry.json()["error_code"] == "DAILY_LIMIT_EXCEEDED"

    ok_dry = client.post("/transfer", json={"amount": 250}, headers={"X-Dry-Run": "true"})
    assert ok_dry.status_code == 200
    assert ok_dry.json()["summary"] == "Will transfer $250.00"
