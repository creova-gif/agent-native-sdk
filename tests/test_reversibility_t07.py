"""T0.7: reversibility wire contract — class + confidence + external_side_effect."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel

from agent_native_sdk import AgentNativeSDK, agent_action


class ItemBody(BaseModel):
    x: int = 0


class RefundBody(BaseModel):
    amount: int = 0


def _client() -> tuple[TestClient, AgentNativeSDK]:
    app = FastAPI()
    sdk = AgentNativeSDK(app_name="RevTest", api_keys={"tok": "org_a"})

    @app.post("/items")
    @agent_action(name="create_item", description="Create item.", side_effects=["inserts_row"])
    async def create_item(body: ItemBody) -> dict[str, Any]:
        return {"ok": True}

    @app.post("/refunds")
    @agent_action(
        name="issue_refund",
        description="Issue refund.",
        snapshot_fn=lambda p: {"amount": p.get("amount")},
        rollback_fn=lambda p, s, r: {"reversed": True},
        external_side_effect=True,
    )
    async def issue_refund(body: RefundBody) -> dict[str, Any]:
        return {"refunded": True}

    @app.get("/status")
    @agent_action(name="get_status", description="Read status.", read_only=True)
    async def get_status() -> dict[str, Any]:
        return {"ok": True}

    sdk.mount(app)
    return TestClient(app), sdk


def test_unsafe_default_is_irreversible_never_reversible() -> None:
    client, _ = _client()
    manifest = client.get("/mcp/tools.json", headers={"Authorization": "Bearer tok"}).json()
    tools = {t["name"]: t for t in manifest["tools"]}
    assert tools["create_item"]["reversibility"] == "irreversible"
    assert tools["create_item"]["rollbackConfidence"] == 0.0
    assert tools["issue_refund"]["reversibility"] == "compensatable"
    assert tools["issue_refund"]["externalSideEffect"] is True
    assert tools["get_status"]["reversibility"] == "reversible"
    # additive: boolean annotations retained
    assert "supportsRollback" in tools["issue_refund"]["annotations"]


def test_preview_and_diagnostics_carry_class() -> None:
    client, _ = _client()
    headers = {"Authorization": "Bearer tok", "X-Dry-Run": "true"}
    preview = client.post("/refunds", json={"amount": 5}, headers=headers).json()
    assert preview["reversibility"] == "compensatable"
    assert preview["rollback_confidence"] == 0.5
    assert preview["external_side_effect"] is True
    assert preview["reversible"] is True  # legacy bool retained

    preview_irrev = client.post("/items", json={"x": 1}, headers=headers).json()
    assert preview_irrev["reversibility"] == "irreversible"

    diag = client.get("/mcp/diagnostics", headers={"Authorization": "Bearer tok"}).json()
    assert diag["actions_by_reversibility"] == {
        "reversible": 1,
        "compensatable": 1,
        "irreversible": 1,
    }


def test_explicit_reversible_and_confidence_bounds() -> None:
    app = FastAPI()

    @app.post("/safe")
    @agent_action(
        name="safe_write",
        description="Fully reversible write.",
        snapshot_fn=lambda p: {},
        rollback_fn=lambda p, s, r: {},
        reversibility="reversible",
        rollback_confidence=0.9,
    )
    async def safe_write(body: dict[str, Any]) -> dict[str, Any]:
        return {}

    sdk = AgentNativeSDK(app_name="RevExplicit")
    sdk.mount(app)
    client = TestClient(app)
    manifest = client.get("/mcp/tools.json").json()
    tool = next(t for t in manifest["tools"] if t["name"] == "safe_write")
    assert tool["reversibility"] == "reversible"
    assert tool["rollbackConfidence"] == 0.9


def test_confidence_out_of_range_rejected() -> None:
    import pytest

    with pytest.raises(ValueError, match="rollback_confidence"):

        @agent_action(name="bad", rollback_confidence=1.5)
        async def _bad() -> None:  # pragma: no cover
            return None
