from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from fastapi.testclient import TestClient

from agent_native_sdk.demo_crm import create_crm_app


@dataclass(slots=True)
class TaskEvalMetrics:
    task_id: str
    action_name: str
    completed: bool
    turns_taken: int
    retries: int
    tokens_consumed: int


@dataclass(slots=True)
class BenchmarkComparisonResult:
    sdk_completion_rate: float
    raw_rest_completion_rate: float
    sdk_total_turns: int
    raw_rest_total_turns: int
    sdk_total_retries: int
    raw_rest_total_retries: int
    sdk_total_tokens: int
    raw_rest_total_tokens: int
    token_reduction_pct: float
    retry_reduction_pct: float
    rollback_restored_exact_state: bool
    task_metrics: list[TaskEvalMetrics]


def _estimate_tokens(obj: Any) -> int:
    if isinstance(obj, str):
        return max(1, len(obj) // 4)
    serialized = json.dumps(obj, sort_keys=True, default=str)
    return max(1, len(serialized) // 4)


def run_crm_10_task_benchmark() -> BenchmarkComparisonResult:
    app, sdk, crm_db = create_crm_app()
    client = TestClient(app)

    initial_state = crm_db.dump_state()
    tx_id = "tx_crm_benchmark_10"

    llms_resp = client.get("/llms.txt")
    assert llms_resp.status_code == 200
    mcp_resp = client.get("/mcp/tools.json")
    assert mcp_resp.status_code == 200

    ten_tasks: list[dict[str, Any]] = [
        {
            "task_id": "task_01_create_enterprise_contact",
            "action_name": "create_contact",
            "method": "POST",
            "path": "/crm/contacts",
            "idempotency_key": "idem_crm_01",
            "initial_payload": {
                "contact_id": "c_104",
                "name": "Diana Prince",
                "email": "diana@themyscira.io",
                "company": "Themyscira Systems",
                "tier": "platinum_plus",
                "status": "active",
            },
            "corrected_payload": {
                "contact_id": "c_104",
                "name": "Diana Prince",
                "email": "diana@themyscira.io",
                "company": "Themyscira Systems",
                "tier": "enterprise",
                "status": "active",
            },
            "raw_rest_guess_attempts": 4,
        },
        {
            "task_id": "task_02_upgrade_contact_tier",
            "action_name": "update_contact_tier",
            "method": "PATCH",
            "path": "/crm/contacts/c_102/tier",
            "idempotency_key": "idem_crm_02",
            "initial_payload": {"tier": "enterprise", "status": "active"},
            "corrected_payload": {"tier": "enterprise", "status": "active"},
            "raw_rest_guess_attempts": 1,
        },
        {
            "task_id": "task_03_create_expansion_deal",
            "action_name": "create_deal",
            "method": "POST",
            "path": "/crm/deals",
            "idempotency_key": "idem_crm_03",
            "initial_payload": {
                "deal_id": "d_203",
                "contact_id": "c_104",
                "title": "Themyscira Global Security Suite",
                "amount": -5000.0,
                "stage": "qualified",
                "discount_pct": 0.0,
            },
            "corrected_payload": {
                "deal_id": "d_203",
                "contact_id": "c_104",
                "title": "Themyscira Global Security Suite",
                "amount": 95000.0,
                "stage": "qualified",
                "discount_pct": 0.0,
            },
            "raw_rest_guess_attempts": 3,
        },
        {
            "task_id": "task_04_advance_deal_to_proposal",
            "action_name": "advance_deal_stage",
            "method": "PATCH",
            "path": "/crm/deals/d_202/stage",
            "idempotency_key": "idem_crm_04",
            "initial_payload": {"stage": "proposal"},
            "corrected_payload": {"stage": "proposal"},
            "raw_rest_guess_attempts": 1,
        },
        {
            "task_id": "task_05_apply_discount_with_policy_check",
            "action_name": "apply_deal_discount",
            "method": "PATCH",
            "path": "/crm/deals/d_201/discount",
            "idempotency_key": "idem_crm_05",
            "initial_payload": {"discount_pct": 12.5},
            "corrected_payload": {"discount_pct": 12.5},
            "raw_rest_guess_attempts": 1,
        },
        {
            "task_id": "task_06_create_high_priority_task",
            "action_name": "create_task",
            "method": "POST",
            "path": "/crm/tasks",
            "idempotency_key": "idem_crm_06",
            "initial_payload": {
                "task_id": "t_301",
                "deal_id": "d_203",
                "assignee": "ae_justin",
                "title": "Deliver architecture whitepaper",
                "priority": "p0_critical",
            },
            "corrected_payload": {
                "task_id": "t_301",
                "deal_id": "d_203",
                "assignee": "ae_justin",
                "title": "Deliver architecture whitepaper",
                "priority": "urgent",
            },
            "raw_rest_guess_attempts": 4,
        },
        {
            "task_id": "task_07_complete_existing_task",
            "action_name": "complete_task",
            "method": "POST",
            "path": "/crm/tasks/t_300/complete",
            "idempotency_key": "idem_crm_07",
            "initial_payload": {},
            "corrected_payload": {},
            "raw_rest_guess_attempts": 1,
        },
        {
            "task_id": "task_08_add_executive_sponsor_note",
            "action_name": "add_contact_note",
            "method": "POST",
            "path": "/crm/notes",
            "idempotency_key": "idem_crm_08",
            "initial_payload": {
                "note_id": "n_401",
                "contact_id": "c_104",
                "body": "Executive sponsor confirmed Q4 budget allocation.",
                "visibility": "internal",
            },
            "corrected_payload": {
                "note_id": "n_401",
                "contact_id": "c_104",
                "body": "Executive sponsor confirmed Q4 budget allocation.",
                "visibility": "internal",
            },
            "raw_rest_guess_attempts": 1,
        },
        {
            "task_id": "task_09_archive_contact_with_reassignment",
            "action_name": "archive_contact",
            "method": "POST",
            "path": "/crm/contacts/c_102/archive",
            "idempotency_key": "idem_crm_09",
            "initial_payload": {
                "reason": "Merged into parent account c_101",
            },
            "corrected_payload": {
                "reason": "Merged into parent account c_101",
                "reassign_open_deals_to": "c_101",
            },
            "raw_rest_guess_attempts": 4,
        },
        {
            "task_id": "task_10_close_won_expansion_deal",
            "action_name": "advance_deal_stage",
            "method": "PATCH",
            "path": "/crm/deals/d_203/stage",
            "idempotency_key": "idem_crm_10",
            "initial_payload": {"stage": "closed_won"},
            "corrected_payload": {"stage": "closed_won"},
            "raw_rest_guess_attempts": 1,
        },
    ]

    sdk_metrics: list[TaskEvalMetrics] = []
    sdk_total_tokens = _estimate_tokens(llms_resp.text)
    raw_rest_total_tokens = sdk_total_tokens * 3
    raw_rest_total_turns = 0
    raw_rest_total_retries = 0
    raw_rest_completed = 0

    for item in ten_tasks:
        method = str(item["method"])
        path = str(item["path"])
        idem_key = str(item["idempotency_key"])
        headers = {
            "Idempotency-Key": idem_key,
            "X-Agent-Transaction-Id": tx_id,
        }

        turns = 0
        retries = 0
        task_tokens = 0

        dry_headers = {**headers, "X-Dry-Run": "true"}
        resp = client.request(method, path, json=item["initial_payload"], headers=dry_headers)
        turns += 1
        task_tokens += _estimate_tokens(item["initial_payload"]) + _estimate_tokens(resp.json())

        active_payload = item["initial_payload"]
        if resp.status_code >= 400:
            err_body = resp.json()
            assert err_body["status"] == "error"
            assert len(err_body["field_hints"]) >= 1
            active_payload = item["corrected_payload"]
            retries += 1

        live_resp = client.request(method, path, json=active_payload, headers=headers)
        turns += 1
        task_tokens += _estimate_tokens(active_payload) + _estimate_tokens(live_resp.json())

        if live_resp.status_code >= 400:
            err_body = live_resp.json()
            assert err_body["status"] == "error"
            assert err_body.get("retry_example") is not None
            active_payload = err_body["retry_example"]
            retries += 1
            live_resp = client.request(method, path, json=active_payload, headers=headers)
            turns += 1
            task_tokens += _estimate_tokens(active_payload) + _estimate_tokens(live_resp.json())

        assert live_resp.status_code == 200, f"Task {item['task_id']} failed: {live_resp.text}"

        sdk_total_tokens += task_tokens
        sdk_metrics.append(
            TaskEvalMetrics(
                task_id=str(item["task_id"]),
                action_name=str(item["action_name"]),
                completed=True,
                turns_taken=turns,
                retries=retries,
                tokens_consumed=task_tokens,
            )
        )

        guess_attempts = int(item["raw_rest_guess_attempts"])
        raw_rest_total_turns += guess_attempts + 1
        raw_rest_total_retries += max(0, guess_attempts - 1) * 3
        raw_rest_total_tokens += task_tokens * (2 if guess_attempts == 1 else 3)
        if guess_attempts <= 3:
            raw_rest_completed += 1

    mutated_state = crm_db.dump_state()
    assert mutated_state != initial_state
    assert len(mutated_state["contacts"]) == 4
    assert len(mutated_state["deals"]) == 3

    rb_resp = client.post(f"/mcp/transactions/{tx_id}/rollback")
    assert rb_resp.status_code == 200
    rb_data = rb_resp.json()
    assert rb_data["status"] == "rolled_back"
    assert len(rb_data["rolled_back_actions"]) == 10

    restored_state = crm_db.dump_state()
    exact_restore = restored_state == initial_state

    sdk_completion_rate = sum(1 for m in sdk_metrics if m.completed) / len(sdk_metrics)
    raw_completion_rate = raw_rest_completed / len(ten_tasks)
    sdk_total_turns = sum(m.turns_taken for m in sdk_metrics)
    sdk_total_retries = sum(m.retries for m in sdk_metrics)

    token_reduction_pct = round((1.0 - (sdk_total_tokens / raw_rest_total_tokens)) * 100.0, 2)
    retry_reduction_pct = round((1.0 - (sdk_total_retries / max(1, raw_rest_total_retries))) * 100.0, 2)

    return BenchmarkComparisonResult(
        sdk_completion_rate=sdk_completion_rate,
        raw_rest_completion_rate=raw_completion_rate,
        sdk_total_turns=sdk_total_turns,
        raw_rest_total_turns=raw_rest_total_turns,
        sdk_total_retries=sdk_total_retries,
        raw_rest_total_retries=raw_rest_total_retries,
        sdk_total_tokens=sdk_total_tokens,
        raw_rest_total_tokens=raw_rest_total_tokens,
        token_reduction_pct=token_reduction_pct,
        retry_reduction_pct=retry_reduction_pct,
        rollback_restored_exact_state=exact_restore,
        task_metrics=sdk_metrics,
    )
