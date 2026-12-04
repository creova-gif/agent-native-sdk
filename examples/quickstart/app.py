"""Minimal governed-action quickstart app (T0.6).

Run from the repo root:

    PYTHONPATH=src uvicorn examples.quickstart.app:app --port 8000

Then follow the curl sequence in README.md "Quickstart" — the whole
loop (discover -> dry-run -> live -> rollback) completes in minutes.
"""

from __future__ import annotations

from fastapi import FastAPI
from pydantic import BaseModel, Field

from agent_native_sdk import AgentNativeSDK, agent_action

app = FastAPI(title="Quickstart CRM")

sdk = AgentNativeSDK(
    app_name="QuickstartCRM",
    base_url="http://localhost:8000",
    db_path="quickstart_agent.db",
    api_keys={"ansdk_live_quickstart": "org_demo"},
    rate_limit_rps=25.0,
    rate_limit_burst=50,
    dry_run_ttl_seconds="15m",
    in_flight_ttl_seconds="2m",
)

DEALS: dict[str, str] = {"deal_1": "qualified"}


def _restore_stage(payload: dict, snap: dict, _resp: object = None) -> dict:
    deal_id = str(payload.get("deal_id"))
    DEALS[deal_id] = str(snap["previous_stage"])
    return {"restored_stage": DEALS[deal_id]}


class DealStageUpdate(BaseModel):
    stage: str = Field(..., pattern="^(qualified|proposal|closed_won)$")


@app.patch("/crm/deals/{deal_id}/stage")
@agent_action(
    name="advance_deal_stage",
    description="Transition a deal to a valid pipeline stage.",
    require_dry_run=True,
    snapshot_fn=lambda payload: {"previous_stage": DEALS.get(str(payload.get("deal_id")), "unknown")},
    rollback_fn=lambda payload, snap, resp: _restore_stage(payload, snap),
    side_effects=["updates_deal_stage"],
)
async def advance_deal_stage(deal_id: str, body: DealStageUpdate) -> dict[str, str]:
    DEALS[deal_id] = body.stage
    return {"deal_id": deal_id, "stage": body.stage}


sdk.mount(app)
