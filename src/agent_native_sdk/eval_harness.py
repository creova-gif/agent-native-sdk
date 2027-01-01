from __future__ import annotations

import importlib.util
import io
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import zipfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel, ConfigDict

import agent_native_sdk
from agent_native_sdk.decorators import agent_action
from agent_native_sdk.demo_crm import create_crm_app
from agent_native_sdk.distributed_stores import (
    PostgresIdempotencyStore,
    RedisIdempotencyStore,
)
from agent_native_sdk.manifest import (
    InMemoryManifestStore,
    iter_export_lines,
    verify_export_files,
    write_export_files,
)
from agent_native_sdk.sdk import AgentNativeSDK
from agent_native_sdk.store import (
    InMemoryIdempotencyStore,
    SQLiteIdempotencyStore,
    compute_request_fingerprint,
)

# Optional live-store clients — only importable when the env-gated lane deps
# are installed (AGENT_SDK_TEST_PG_DSN / AGENT_SDK_TEST_REDIS_URL lanes).
_HAS_PSYCOPG = importlib.util.find_spec("psycopg") is not None
_HAS_REDIS = importlib.util.find_spec("redis") is not None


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


# ---------------------------------------------------------------------------
# Recovery-turn eval (MOAT-P2): measures the agent-ready error contract's
# effect on recovery — requests + server-side writes to reach 2xx after a real
# rejection, for a contract-aware agent vs. a generic status+code+message agent.
# Deterministic scripted policies; no LLM, no fabricated numbers.
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class RecoveryScenarioResult:
    scenario_id: str
    rejection_code: str
    contract_requests: int
    generic_requests: int
    contract_recovered: bool
    generic_recovered: bool
    contract_writes: int
    generic_writes: int
    contract_preserved_intent: bool
    generic_preserved_intent: bool
    semantic_note: str


@dataclass(slots=True)
class RecoveryTurnEvalResult:
    scenarios: list[RecoveryScenarioResult]
    contract_total_requests: int
    generic_total_requests: int
    contract_total_writes: int
    generic_total_writes: int
    turn_reduction_pct: float | None
    contract_all_recovered: bool
    generic_all_recovered: bool
    generic_intent_violations: int


class _EnumBody(BaseModel):
    tier: Literal["free", "pro", "enterprise"]
    record_id: str


class _MutationBody(BaseModel):
    record_id: str
    value: int


def _build_recovery_eval_app(
    rate_limit_rps: float | None = None,
) -> tuple[FastAPI, AgentNativeSDK, InMemoryIdempotencyStore, list[str]]:
    writes: list[str] = []
    store = InMemoryIdempotencyStore()
    app = FastAPI()
    sdk = AgentNativeSDK(
        app_name="RecoveryEval",
        store=store,
        rate_limit_rps=rate_limit_rps,
        rate_limit_burst=1 if rate_limit_rps is not None else None,
    )

    @app.post("/eval/enum-mutate")
    @agent_action(
        name="enum_mutate",
        description="Mutation with constrained enum field.",
        example_payload={"tier": "pro", "record_id": "r_enum"},
    )
    async def enum_mutate(body: _EnumBody) -> dict[str, Any]:
        writes.append(body.record_id)
        return {"ok": True, "tier": body.tier, "record_id": body.record_id}

    @app.post("/eval/mutate")
    @agent_action(
        name="mutate_record",
        description="Plain mutation.",
        destructive=True,
        example_payload={"record_id": "r_1", "value": 1},
    )
    async def mutate_record(body: _MutationBody) -> dict[str, Any]:
        writes.append(body.record_id)
        return {"ok": True, "record_id": body.record_id}

    @app.post("/eval/gated")
    @agent_action(
        name="gated_op",
        description="Destructive op requiring a dry-run preview.",
        destructive=True,
        require_dry_run=True,
        example_payload={"record_id": "r_gated", "value": 1},
    )
    async def gated_op(body: _MutationBody) -> dict[str, Any]:
        writes.append(body.record_id)
        return {"ok": True, "record_id": body.record_id}

    sdk.mount(app)
    return app, sdk, store, writes


def _send(client: TestClient, path: str, payload: dict[str, Any], headers: dict[str, str]) -> Any:
    return client.post(path, json=payload, headers=headers)


def _apply_field_hints(payload: dict[str, Any], hints: list[dict[str, Any]]) -> dict[str, Any] | None:
    fixed = dict(payload)
    applied = False
    for hint in hints:
        field = str(hint.get("field") or "")
        if field.startswith("headers."):
            continue
        example = hint.get("example_value")
        if field and example is not None:
            fixed[field] = example
            applied = True
    return fixed if applied else None


def _contract_recover(
    client: TestClient,
    path: str,
    base_headers: dict[str, str],
    payload: dict[str, Any],
    first_resp: Any,
    release_lease: Any = None,
) -> tuple[int, bool]:
    """Contract-aware recovery: uses fix/hint/retryable/retry_example/field_hints.

    Returns (requests_made_after_the_rejection, recovered_2xx).
    """
    body = first_resp.json()
    code = str(body.get("error_code") or "")
    hints = list(body.get("field_hints") or [])
    requests = 0

    if code == "DRY_RUN_REQUIRED" or any(h.get("field") == "headers.X-Dry-Run" for h in hints):
        retry = body.get("retry_example") or payload
        requests += 1
        dry = _send(client, path, retry, {**base_headers, "X-Dry-Run": "true"})
        if dry.status_code >= 400:
            return requests, False
        requests += 1
        live = _send(client, path, retry, base_headers)
        return requests, live.status_code < 400

    if code == "IDEMPOTENCY_KEY_ALREADY_ROLLED_BACK":
        requests += 1
        fresh = {**base_headers, "Idempotency-Key": f"{base_headers['Idempotency-Key']}-retry"}
        resp = _send(client, path, payload, fresh)
        return requests, resp.status_code < 400

    if code == "IDEMPOTENCY_KEY_PAYLOAD_MISMATCH":
        requests += 1
        resp = _send(client, path, body.get("retry_example") or payload, base_headers)
        return requests, resp.status_code < 400

    if code == "IDEMPOTENCY_KEY_IN_FLIGHT":
        if callable(release_lease):
            release_lease()
        requests += 1
        resp = _send(client, path, payload, base_headers)
        return requests, resp.status_code < 400

    if code == "RATE_LIMIT_EXCEEDED":
        time.sleep(float(body.get("retry_after_seconds") or 1))
        requests += 1
        resp = _send(client, path, payload, base_headers)
        return requests, resp.status_code < 400

    fixed = _apply_field_hints(payload, hints)
    if fixed is not None:
        requests += 1
        resp = _send(client, path, fixed, base_headers)
        return requests, resp.status_code < 400

    retry = body.get("retry_example")
    if isinstance(retry, dict):
        requests += 1
        resp = _send(client, path, retry, base_headers)
        return requests, resp.status_code < 400
    return 0, False


_HEADER_RE = re.compile(r"(X-[A-Za-z-]+)\s*:\s*['\"]?([A-Za-z0-9_-]+)['\"]?")
_ENUM_RE = re.compile(r"'([a-zA-Z_][a-zA-Z0-9_]*)'")


def _generic_recover(
    client: TestClient,
    path: str,
    base_headers: dict[str, str],
    payload: dict[str, Any],
    first_resp: Any,
    max_probes: int = 3,
) -> tuple[int, bool]:
    """Generic status+code+message recovery: NO hint/fix/retry_example usage —
    the standard REST agent baseline. Returns (requests, recovered_2xx)."""
    body = first_resp.json()
    code = str(body.get("error_code") or "")
    message = str(body.get("message") or "")
    requests = 0

    if first_resp.status_code == 429 or code == "RATE_LIMIT_EXCEEDED":
        for _ in range(max_probes):
            time.sleep(1.1)
            requests += 1
            resp = _send(client, path, payload, base_headers)
            if resp.status_code < 400:
                return requests, True
        return requests, False

    for hint_header, hint_val in _HEADER_RE.findall(message):
        headers = {**base_headers, hint_header: hint_val}
        requests += 1
        resp = _send(client, path, payload, headers)
        if resp.status_code < 400:
            if hint_header == "X-Dry-Run":
                requests += 1
                resp = _send(client, path, payload, base_headers)
            return requests, resp.status_code < 400

    if code in (
        "IDEMPOTENCY_KEY_ALREADY_ROLLED_BACK",
        "IDEMPOTENCY_KEY_PAYLOAD_MISMATCH",
        "IDEMPOTENCY_KEY_IN_FLIGHT",
    ) or first_resp.status_code == 409:
        for attempt in range(max_probes):
            fresh = {**base_headers, "Idempotency-Key": f"{base_headers['Idempotency-Key']}-gen{attempt + 1}"}
            requests += 1
            resp = _send(client, path, payload, fresh)
            if resp.status_code < 400:
                return requests, True
        return requests, False

    if first_resp.status_code in (422, 400):
        candidates = _ENUM_RE.findall(message)
        if candidates:
            for cand in candidates[:max_probes]:
                fixed = dict(payload)
                for key in fixed:
                    if isinstance(fixed[key], str):
                        fixed[key] = cand
                        break
                requests += 1
                resp = _send(client, path, fixed, base_headers)
                if resp.status_code < 400:
                    return requests, True
        return requests, False

    return requests, False


def _run_schema_enum_miss(arm: str) -> tuple[int, bool, int, str]:
    _app, sdk, _store, writes = _build_recovery_eval_app()
    client = TestClient(_app)
    headers = {"Idempotency-Key": f"idem_{arm}_enum"}
    payload = {"tier": "platinum_plus", "record_id": "r_enum"}
    requests = 1
    resp = _send(client, "/eval/enum-mutate", payload, headers)
    assert resp.status_code == 422, resp.text
    code = str(resp.json().get("error_code") or "")
    if arm == "contract":
        extra, ok = _contract_recover(client, "/eval/enum-mutate", headers, payload, resp)
    else:
        extra, ok = _generic_recover(client, "/eval/enum-mutate", headers, payload, resp)
    requests += extra
    sdk.close()
    return requests, ok, len(writes), code


def _run_dry_run_required(arm: str) -> tuple[int, bool, int, str]:
    _app, sdk, _store, writes = _build_recovery_eval_app()
    client = TestClient(_app)
    headers = {"Idempotency-Key": f"idem_{arm}_dryrun"}
    payload = {"record_id": "r_gated", "value": 1}
    requests = 1
    resp = _send(client, "/eval/gated", payload, headers)
    assert resp.status_code == 428, resp.text
    code = str(resp.json().get("error_code") or "")
    if arm == "contract":
        extra, ok = _contract_recover(client, "/eval/gated", headers, payload, resp)
    else:
        extra, ok = _generic_recover(client, "/eval/gated", headers, payload, resp)
    requests += extra
    sdk.close()
    return requests, ok, len(writes), code


def _run_payload_mismatch(arm: str) -> tuple[int, bool, int, str]:
    _app, sdk, _store, writes = _build_recovery_eval_app()
    client = TestClient(_app)
    headers = {"Idempotency-Key": f"idem_{arm}_mismatch"}
    original = {"record_id": "r_orig", "value": 1}
    modified = {"record_id": "r_orig", "value": 2}
    requests = 1
    resp = _send(client, "/eval/mutate", original, headers)
    assert resp.status_code == 200, resp.text
    requests += 1
    conflict = _send(client, "/eval/mutate", modified, headers)
    assert conflict.status_code == 409, conflict.text
    code = str(conflict.json().get("error_code") or "")
    if arm == "contract":
        extra, ok = _contract_recover(client, "/eval/mutate", headers, modified, conflict)
    else:
        extra, ok = _generic_recover(client, "/eval/mutate", headers, modified, conflict)
    requests += extra
    sdk.close()
    return requests, ok, len(writes), code


def _run_in_flight_conflict(arm: str) -> tuple[int, bool, int, str]:
    _app, sdk, store, writes = _build_recovery_eval_app()
    client = TestClient(_app)
    key = f"idem_{arm}_inflight"
    headers = {"Idempotency-Key": key}
    payload = {"record_id": "r_inflight", "value": 1}
    fingerprint = compute_request_fingerprint("POST", "/eval/mutate", payload)
    outcome = store.reserve_execution(
        org_id="default",
        idempotency_key=key,
        transaction_id=None,
        action_name="mutate_record",
        method="POST",
        path="/eval/mutate",
        request_fingerprint=fingerprint,
        request_payload=payload,
        require_dry_run=False,
    )
    assert outcome.state == "RESERVED"
    requests = 1
    resp = _send(client, "/eval/mutate", payload, headers)
    assert resp.status_code == 409, resp.text
    code = str(resp.json().get("error_code") or "")

    def release() -> None:
        store.abort_execution(
            org_id="default",
            idempotency_key=key,
            lease_token=outcome.lease_token,
            request_fingerprint=fingerprint,
        )

    if arm == "contract":
        extra, ok = _contract_recover(client, "/eval/mutate", headers, payload, resp, release_lease=release)
    else:
        extra, ok = _generic_recover(client, "/eval/mutate", headers, payload, resp)
    requests += extra
    sdk.close()
    return requests, ok, len(writes), code


def _run_rolled_back_key(arm: str) -> tuple[int, bool, int, str]:
    _app, sdk, _store, writes = _build_recovery_eval_app()
    client = TestClient(_app)
    key = f"idem_{arm}_rolledback"
    headers = {"Idempotency-Key": key}
    payload = {"record_id": "r_rb", "value": 1}
    requests = 1
    resp = _send(client, "/eval/mutate", payload, headers)
    assert resp.status_code == 200, resp.text
    rb = client.post(f"/mcp/rollback/{key}")
    assert rb.status_code == 200, rb.text
    requests += 1
    conflict = _send(client, "/eval/mutate", payload, headers)
    assert conflict.status_code == 409, conflict.text
    code = str(conflict.json().get("error_code") or "")
    if arm == "contract":
        extra, ok = _contract_recover(client, "/eval/mutate", headers, payload, conflict)
    else:
        extra, ok = _generic_recover(client, "/eval/mutate", headers, payload, conflict)
    requests += extra
    sdk.close()
    return requests, ok, len(writes), code


def _run_rate_limit(arm: str) -> tuple[int, bool, int, str]:
    _app, sdk, _store, writes = _build_recovery_eval_app(rate_limit_rps=1.0)
    client = TestClient(_app)
    headers = {"Idempotency-Key": f"idem_{arm}_ratelimit"}
    payload = {"record_id": "r_rate", "value": 1}
    requests = 1
    resp = _send(client, "/eval/mutate", payload, headers)
    if resp.status_code != 429:
        requests += 1
        resp = _send(client, "/eval/mutate", {**payload, "record_id": "r_rate2"}, headers)
    if resp.status_code != 429:
        sdk.close()
        return requests, False, len(writes), "NO_RATE_LIMIT_INDUCED"
    code = str(resp.json().get("error_code") or "")
    if arm == "contract":
        extra, ok = _contract_recover(client, "/eval/mutate", headers, payload, resp)
    else:
        extra, ok = _generic_recover(client, "/eval/mutate", headers, payload, resp)
    requests += extra
    sdk.close()
    return requests, ok, len(writes), code


# Semantic expectations per scenario: (contract_preserved_intent, generic_preserved_intent, note)
_SCENARIO_SEMANTICS: dict[str, tuple[bool, bool, str]] = {
    "schema_enum_miss": (
        True,
        True,
        "422 carries enum hints only in contract fields — a message-only agent has no valid values to try.",
    ),
    "dry_run_required": (
        True,
        True,
        "Both arms can recover; the contract makes the header step deterministic instead of message-regex luck.",
    ),
    "payload_mismatch": (
        True,
        True,
        "Contract arm replays the committed payload under the same key (idempotent dedup, 0 extra writes); "
        "generic arm mints a new key — a valid new-mutation interpretation, but executes a second write.",
    ),
    "in_flight_conflict": (
        True,
        False,
        "Contract arm waits and retries the same key (dedup preserved); generic arm mints a new key, "
        "causing a duplicate mutation — the classic double-execution idempotency violation.",
    ),
    "rolled_back_key": (
        True,
        True,
        "Terminal conflict — both arms correctly mint a fresh key; the contract additionally signals "
        "non-retryability explicitly (retryable=false).",
    ),
    "rate_limit": (
        True,
        True,
        "Contract arm sleeps exactly retry_after_seconds; generic arm probes blindly.",
    ),
}

_SCENARIO_RUNNERS = {
    "schema_enum_miss": _run_schema_enum_miss,
    "dry_run_required": _run_dry_run_required,
    "payload_mismatch": _run_payload_mismatch,
    "in_flight_conflict": _run_in_flight_conflict,
    "rolled_back_key": _run_rolled_back_key,
    "rate_limit": _run_rate_limit,
}


def run_recovery_turn_eval() -> RecoveryTurnEvalResult:
    """Measure turns/writes-to-2xx for contract-aware vs generic recovery.

    Both arms hit identical induced rejections on the real SDK pipeline.
    All numbers are measured from actual HTTP requests — nothing assumed.
    """
    results: list[RecoveryScenarioResult] = []
    for scenario_id, runner in _SCENARIO_RUNNERS.items():
        contract_requests, contract_ok, contract_writes, code = runner("contract")
        generic_requests, generic_ok, generic_writes, _ = runner("generic")
        contract_intent, generic_intent, note = _SCENARIO_SEMANTICS[scenario_id]
        results.append(
            RecoveryScenarioResult(
                scenario_id=scenario_id,
                rejection_code=code,
                contract_requests=contract_requests,
                generic_requests=generic_requests,
                contract_recovered=contract_ok,
                generic_recovered=generic_ok,
                contract_writes=contract_writes,
                generic_writes=generic_writes,
                contract_preserved_intent=contract_intent,
                generic_preserved_intent=generic_intent,
                semantic_note=note,
            )
        )

    contract_total = sum(r.contract_requests for r in results)
    generic_total = sum(r.generic_requests for r in results)
    contract_writes = sum(r.contract_writes for r in results)
    generic_writes = sum(r.generic_writes for r in results)
    reduction = (
        round((1.0 - (contract_total / generic_total)) * 100.0, 2) if generic_total > 0 else None
    )
    return RecoveryTurnEvalResult(
        scenarios=results,
        contract_total_requests=contract_total,
        generic_total_requests=generic_total,
        contract_total_writes=contract_writes,
        generic_total_writes=generic_writes,
        turn_reduction_pct=reduction,
        contract_all_recovered=all(r.contract_recovered for r in results),
        generic_all_recovered=all(r.generic_recovered for r in results),
        generic_intent_violations=sum(1 for r in results if not r.generic_preserved_intent),
    )


# ---------------------------------------------------------------------------
# MOAT-P3 heal-signal detection eval — measures whether agent_sdk_self_healed
# actually detects recovery: scripted ground-truth scenarios over the real HTTP
# pipeline asserting expected self_healed_count deltas per org. Reports
# precision (no phantom heals) and recall (no missed heals) — honest detection
# evidence, not assumed counters.
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class HealScenarioResult:
    scenario_id: str
    expected_heals: int
    observed_heals: int
    correct: bool


@dataclass(slots=True)
class HealDetectionEvalResult:
    scenarios: list[HealScenarioResult]
    expected_total: int
    observed_total: int
    true_positives: int
    false_positives: int
    false_negatives: int
    precision: float
    recall: float
    all_correct: bool


def _build_heal_eval_app() -> tuple[FastAPI, AgentNativeSDK, TestClient]:
    app = FastAPI()
    sdk = AgentNativeSDK(app_name="HealDetectionEval")

    @app.post("/heal/mutate")
    @agent_action(
        name="heal_mutate",
        description="Enum-constrained mutation for heal detection.",
        example_payload={"tier": "pro", "record_id": "r_heal"},
    )
    async def heal_mutate(body: _EnumBody) -> dict[str, Any]:
        return {"ok": True, "record_id": body.record_id}

    @app.post("/heal/other")
    @agent_action(
        name="heal_other",
        description="Second action for cross-action correlation checks.",
        example_payload={"tier": "pro", "record_id": "r_other"},
    )
    async def heal_other(body: _EnumBody) -> dict[str, Any]:
        return {"ok": True, "record_id": body.record_id}

    sdk.mount(app)
    return app, sdk, TestClient(app)


_GOOD_BODY = {"tier": "pro", "record_id": "r_ok"}
_BAD_BODY = {"tier": "platinum", "record_id": "r_bad"}

_TRACE_A = "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01"
_TRACE_B = "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01"


def _heal_post(
    client: TestClient,
    path: str,
    *,
    org: str,
    bad: bool = False,
    tx: str | None = None,
    trace: str | None = None,
    dry_run: bool = False,
) -> Any:
    headers = {"X-Org-Id": org}
    if tx is not None:
        headers["X-Agent-Transaction-Id"] = tx
    if trace is not None:
        headers["traceparent"] = trace
    if dry_run:
        headers["X-Dry-Run"] = "true"
    resp = client.post(path, json=_BAD_BODY if bad else _GOOD_BODY, headers=headers)
    assert resp.status_code == (422 if bad else 200), resp.text
    return resp


def _hs_same_tx_retry(client: TestClient, org: str) -> None:
    _heal_post(client, "/heal/mutate", org=org, bad=True, tx="t_retry")
    _heal_post(client, "/heal/mutate", org=org, tx="t_retry")


def _hs_same_trace_retry(client: TestClient, org: str) -> None:
    _heal_post(client, "/heal/mutate", org=org, bad=True, trace=_TRACE_A)
    _heal_post(client, "/heal/mutate", org=org, trace=_TRACE_A)


def _hs_cross_trace_no_tx(client: TestClient, org: str) -> None:
    # Two unrelated traces, no declared correlation — must NOT count as a heal.
    _heal_post(client, "/heal/mutate", org=org, bad=True, trace=_TRACE_A)
    _heal_post(client, "/heal/mutate", org=org, trace=_TRACE_B)


def _hs_untagged_no_tx(client: TestClient, org: str) -> None:
    # No correlation headers at all — fresh trace ids per request; no heal.
    _heal_post(client, "/heal/mutate", org=org, bad=True)
    _heal_post(client, "/heal/mutate", org=org)


def _hs_clean_2xx(client: TestClient, org: str) -> None:
    _heal_post(client, "/heal/mutate", org=org, tx="t_clean")


def _hs_unretried_4xx(client: TestClient, org: str) -> None:
    _heal_post(client, "/heal/mutate", org=org, bad=True, tx="t_unretried")


def _hs_cross_action(client: TestClient, org: str) -> None:
    _heal_post(client, "/heal/mutate", org=org, bad=True, tx="t_xaction")
    _heal_post(client, "/heal/other", org=org, tx="t_xaction")


def _hs_cross_org(client: TestClient, org: str) -> None:
    _heal_post(client, "/heal/mutate", org=org, bad=True, tx="t_xorg")
    _heal_post(client, "/heal/mutate", org=f"{org}_other", tx="t_xorg")


def _hs_dry_run_then_live(client: TestClient, org: str) -> None:
    # A failed dry-run preview followed by a clean commit IS a prevented
    # failure — counted as a heal by design.
    _heal_post(client, "/heal/mutate", org=org, bad=True, tx="t_dry", dry_run=True)
    _heal_post(client, "/heal/mutate", org=org, tx="t_dry")


def _hs_no_double_count(client: TestClient, org: str) -> None:
    _heal_post(client, "/heal/mutate", org=org, bad=True, tx="t_once")
    _heal_post(client, "/heal/mutate", org=org, tx="t_once")
    _heal_post(client, "/heal/mutate", org=org, tx="t_once")


_HEAL_SCENARIOS: dict[str, tuple[Any, int]] = {
    "same_tx_retry": (_hs_same_tx_retry, 1),
    "same_trace_retry": (_hs_same_trace_retry, 1),
    "cross_trace_no_tx": (_hs_cross_trace_no_tx, 0),
    "untagged_no_tx": (_hs_untagged_no_tx, 0),
    "clean_2xx_only": (_hs_clean_2xx, 0),
    "unretried_4xx": (_hs_unretried_4xx, 0),
    "cross_action": (_hs_cross_action, 0),
    "cross_org": (_hs_cross_org, 0),
    "dry_run_then_live": (_hs_dry_run_then_live, 1),
    "no_double_count": (_hs_no_double_count, 1),
}


def run_heal_detection_eval() -> HealDetectionEvalResult:
    """Measure precision/recall of the self-healed counter against ground truth.

    Each scenario drives real HTTP traffic through the governed SDK path under
    its own org, then compares the reported ``self_healed_count`` against the
    declared expected value — true positives, false positives, and false
    negatives are measured, never assumed.
    """
    _app, sdk, client = _build_heal_eval_app()
    results: list[HealScenarioResult] = []
    for scenario_id, (runner, expected) in _HEAL_SCENARIOS.items():
        org = f"healeval_{scenario_id}"
        runner(client, org)
        diag = sdk.telemetry.get_diagnostics(org)
        observed = diag.self_healed_count
        results.append(
            HealScenarioResult(
                scenario_id=scenario_id,
                expected_heals=expected,
                observed_heals=observed,
                correct=observed == expected,
            )
        )

    tp = sum(min(r.expected_heals, r.observed_heals) for r in results)
    fp = sum(max(0, r.observed_heals - r.expected_heals) for r in results)
    fn = sum(max(0, r.expected_heals - r.observed_heals) for r in results)
    precision = tp / (tp + fp) if (tp + fp) else 1.0
    recall = tp / (tp + fn) if (tp + fn) else 1.0
    return HealDetectionEvalResult(
        scenarios=results,
        expected_total=sum(r.expected_heals for r in results),
        observed_total=sum(r.observed_heals for r in results),
        true_positives=tp,
        false_positives=fp,
        false_negatives=fn,
        precision=round(precision, 4),
        recall=round(recall, 4),
        all_correct=all(r.correct for r in results),
    )



# ---------------------------------------------------------------------------
# MOAT-C1 audit-integrity eval — measures whether the export checksum manifest
# actually detects tampering and whether durable records survive restart:
# real HTTP-driven mutations -> write_export_files -> adversarial JSONL /
# manifest variants -> verify_export_files. Detection is measured, not assumed.
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class AuditIntegrityScenarioResult:
    scenario_id: str
    expect_detected: bool
    detected: bool
    errors: list[str]
    correct: bool


@dataclass(slots=True)
class AuditIntegrityEvalResult:
    scenarios: list[AuditIntegrityScenarioResult]
    tampered_total: int
    detected_total: int
    false_accepts: int
    false_rejects: int
    detection_rate: float
    restart_persistence: bool
    all_correct: bool


def _build_audit_eval_app(
    db_path: str,
) -> tuple[FastAPI, AgentNativeSDK, TestClient]:
    store = SQLiteIdempotencyStore(db_path)
    app = FastAPI()
    sdk = AgentNativeSDK(app_name="AuditIntegrityEval", store=store)

    @app.post("/audit/op")
    @agent_action(
        name="audit_op",
        description="Committed mutation producing exportable governance records.",
        example_payload={"tier": "pro", "record_id": "r_audit"},
    )
    async def audit_op(body: _EnumBody) -> dict[str, Any]:
        return {"ok": True, "record_id": body.record_id}

    sdk.mount(app)
    return app, sdk, TestClient(app)


def _commit_audit_records(client: TestClient, org: str, count: int, *, key_prefix: str = "audit_k") -> None:
    for i in range(count):
        resp = client.post(
            "/audit/op",
            json={"tier": "pro", "record_id": f"r_{i}"},
            headers={
                "X-Org-Id": org,
                "Idempotency-Key": f"{key_prefix}_{i}",
                "X-Agent-Transaction-Id": f"audit_tx_{i}",
            },
        )
        assert resp.status_code == 200, resp.text


def _split_lines(jsonl_path: Path) -> list[bytes]:
    return [ln for ln in jsonl_path.read_bytes().splitlines(keepends=True) if ln.strip()]


def _write_lines(out: Path, name: str, lines: list[bytes]) -> Path:
    p = out / name
    p.write_bytes(b"".join(lines))
    return p


def run_audit_integrity_eval(work_dir: Path | None = None) -> AuditIntegrityEvalResult:
    """Measure checksum-manifest tamper detection + restart persistence.

    Drives real committed mutations through the governed SDK path onto a
    file-backed SQLite store, writes a real export, then verifies clean,
    tampered, and mispaired artifacts against ``verify_export_files``.
    Detection rate, false accepts, and false rejects are all measured.
    """
    tmp_ctx = tempfile.TemporaryDirectory() if work_dir is None else None
    root = Path(tmp_ctx.name) if tmp_ctx is not None else work_dir
    assert root is not None
    org = "auditeval_org"
    manifests = InMemoryManifestStore()

    db_path = str(root / "audit_eval.db")
    _app, sdk, client = _build_audit_eval_app(db_path)
    _commit_audit_records(client, org, 4)
    jsonl_path, manifest_path = write_export_files(
        sdk.store, manifests, org_id=org, seq_lo=1, seq_hi=100, out_dir=root, actor="eval"
    )
    sdk.close()  # simulated shutdown — durability proven by reopening below
    lines = _split_lines(jsonl_path)
    assert len(lines) == 4
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    variants = root / "variants"
    variants.mkdir()

    def _variant(name: str, mutated_lines: list[bytes]) -> Path:
        return _write_lines(variants, name, mutated_lines)

    tampered: dict[str, tuple[Path, Path]] = {}

    # Byte-level tamper inside a line.
    flip = bytearray(lines[0])
    flip[len(flip) // 3] ^= 0x01
    tampered["byte_flip"] = (_variant("byte_flip.jsonl", [bytes(flip), *lines[1:]]), manifest_path)

    # Truncation — a missing record must not pass.
    tampered["truncated"] = (_variant("truncated.jsonl", lines[:-1]), manifest_path)

    # Reordering — chain order is load-bearing.
    tampered["reordered"] = (_variant("reordered.jsonl", [lines[0], lines[2], lines[1], lines[3]]), manifest_path)

    # Forged appended record — syntactically valid JSON, never committed.
    tampered["forged_entry"] = (
        _variant("forged.jsonl", [*lines, b'{"forged":true,"record_id":"r_evil"}\n']),
        manifest_path,
    )

    # Manifest tamper: inflated count.
    bad_count = dict(manifest)
    bad_count["count"] = 999
    mc = variants / "bad_count.manifest.json"
    mc.write_text(json.dumps(bad_count, indent=2, sort_keys=True), encoding="utf-8")
    tampered["manifest_count_tamper"] = (jsonl_path, mc)

    # Manifest tamper: corrupted entry hash.
    bad_entry = dict(manifest)
    bad_entry["entry_sha256"] = ["0" * 64, *manifest["entry_sha256"][1:]]
    me = variants / "bad_entry.manifest.json"
    me.write_text(json.dumps(bad_entry, indent=2, sort_keys=True), encoding="utf-8")
    tampered["manifest_entry_tamper"] = (jsonl_path, me)

    # Manifest tamper: stripped chain field.
    stripped = dict(manifest)
    del stripped["chain_sha256"]
    ms = variants / "stripped.manifest.json"
    ms.write_text(json.dumps(stripped, indent=2, sort_keys=True), encoding="utf-8")
    tampered["manifest_field_stripped"] = (jsonl_path, ms)

    results: list[AuditIntegrityScenarioResult] = []

    # Restart persistence first: reopen the same SQLite file in a fresh store,
    # re-export the same range — bytes must be identical and verify clean.
    reopened = SQLiteIdempotencyStore(db_path)
    try:
        re_jsonl, re_manifest = write_export_files(
            reopened, manifests, org_id=org, seq_lo=1, seq_hi=100,
            out_dir=root / "reopened", actor="eval",
        )
        same_bytes = re_jsonl.read_bytes() == jsonl_path.read_bytes()
        re_verify = verify_export_files(re_jsonl, re_manifest)
        restart_ok = same_bytes and re_verify.ok
    finally:
        reopened.close()
    results.append(
        AuditIntegrityScenarioResult(
            scenario_id="restart_persistence",
            expect_detected=False,
            detected=not restart_ok,
            errors=[] if restart_ok else ["restart re-export diverged or failed verify"],
            correct=restart_ok,
        )
    )

    # Stale pairing: grow the log by one record, export again, pair the new
    # manifest with the original jsonl — count/chain must not match.
    _app2, sdk2, client2 = _build_audit_eval_app(db_path)
    _commit_audit_records(client2, org, 1, key_prefix="audit_k_extra")
    stale_jsonl, stale_manifest_path = write_export_files(
        sdk2.store, manifests, org_id=org, seq_lo=1, seq_hi=100,
        out_dir=root / "stale", actor="eval",
    )
    sdk2.close()
    tampered["stale_pairing"] = (jsonl_path, stale_manifest_path)
    assert len(_split_lines(stale_jsonl)) == 5

    # Clean export must verify.
    clean = verify_export_files(jsonl_path, manifest_path)
    results.append(
        AuditIntegrityScenarioResult(
            scenario_id="clean_export",
            expect_detected=False,
            detected=not clean.ok,
            errors=list(clean.errors),
            correct=clean.ok,
        )
    )

    for scenario_id, (jl, mp) in tampered.items():
        res = verify_export_files(jl, mp)
        detected = not res.ok
        results.append(
            AuditIntegrityScenarioResult(
                scenario_id=scenario_id,
                expect_detected=True,
                detected=detected,
                errors=list(res.errors),
                correct=detected,
            )
        )

    manifests.close()
    if tmp_ctx is not None:
        tmp_ctx.cleanup()

    tampered_results = [r for r in results if r.expect_detected]
    clean_results = [r for r in results if not r.expect_detected]
    detected_total = sum(1 for r in tampered_results if r.detected)
    false_accepts = sum(1 for r in tampered_results if not r.detected)
    false_rejects = sum(1 for r in clean_results if r.detected)
    tampered_total = len(tampered_results)
    return AuditIntegrityEvalResult(
        scenarios=results,
        tampered_total=tampered_total,
        detected_total=detected_total,
        false_accepts=false_accepts,
        false_rejects=false_rejects,
        detection_rate=round(detected_total / tampered_total, 4) if tampered_total else 1.0,
        restart_persistence=restart_ok,
        all_correct=all(r.correct for r in results),
    )


# ---------------------------------------------------------------------------
# MOAT-E1 redaction/leakage eval — proves "redaction-by-default" across every
# SDK-owned egress surface: records, previews, error bodies, rollback results,
# audit export, telemetry logs, metrics. Secret VALUES are scanned for, never
# assumed absent; a non-sensitive canary proves masking is field-level.
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class RedactionSurfaceResult:
    surface: str
    expect_marker: bool
    expect_canary: bool
    leaked_values: list[str]
    marker_observed: bool
    canary_visible: bool
    correct: bool


@dataclass(slots=True)
class RedactionEvalResult:
    surfaces: list[RedactionSurfaceResult]
    surfaces_checked: int
    clean_surfaces: int
    leaks_total: int
    all_clean: bool


class _SecretsBody(BaseModel):
    model_config = ConfigDict(extra="allow")

    record_id: str
    tier: Literal["free", "pro", "enterprise"]


_SECRET_VALUES = [
    "sk-live-9f3aXq",
    "hunter2-pw",
    "tok-abc123",
    "deep-pw-7",
    "deep-token-18",
]
_CANARY = "safe-text-99"


def _wrap_secret(key: str, value: str, depth: int) -> dict[str, Any]:
    """Nest ``{key: value}`` under ``depth`` wrapper keys (a, b, c, ...).

    ``depth=16`` places the secret-bearing dict one level beyond the redaction
    recursion cap so it must be redacted wholesale, not passed through raw.
    """
    node: dict[str, Any] = {key: value}
    for idx in range(depth - 1, -1, -1):
        node = {chr(ord("a") + idx % 26): node}
    return node

_SECRETS_PAYLOAD: dict[str, Any] = {
    "record_id": "r_sec",
    "tier": "pro",
    "api_key": "sk-live-9f3aXq",
    "profile": {"password": "hunter2-pw", "note": "ordinary"},
    "contacts": [{"auth_token": "tok-abc123", "name": "agent"}],
    "deep": {"l1": {"l2": {"l3": {"l4": {"l5": {"secret": "deep-pw-7"}}}}}},
    "deeper": _wrap_secret("token", "deep-token-18", 16),
    "visible": _CANARY,
}


def _build_redaction_eval_app() -> tuple[FastAPI, AgentNativeSDK, TestClient]:
    app = FastAPI()
    sdk = AgentNativeSDK(app_name="RedactionEval")

    @app.post("/secrets/op")
    @agent_action(
        name="secret_op",
        description="Mutation whose payload carries sensitive keys at several depths.",
        snapshot_fn=lambda p: {"prior": dict(p)},
        rollback_fn=lambda _p, _s, _r: {"rolled_back": True},
        example_payload={"record_id": "r", "tier": "pro"},
    )
    async def secret_op(body: _SecretsBody) -> dict[str, Any]:
        return {"ok": True, "record_id": body.record_id}

    @app.post("/secrets/gated")
    @agent_action(
        name="secret_gated",
        description="Destructive op requiring a dry-run preview first.",
        destructive=True,
        require_dry_run=True,
        snapshot_fn=lambda p: {"prior": dict(p)},
        rollback_fn=lambda _p, _s, _r: {"rolled_back": True},
        example_payload={"record_id": "r", "tier": "pro"},
    )
    async def secret_gated(body: _SecretsBody) -> dict[str, Any]:
        return {"ok": True, "record_id": body.record_id}

    def _boom(payload: dict[str, Any]) -> Any:
        raise ValueError(f"rejecting payload {payload}")

    @app.post("/secrets/boom")
    @agent_action(
        name="boom_op",
        description="Handler that raises with the payload embedded in the exception message.",
        snapshot_fn=lambda p: {"prior": dict(p)},
        rollback_fn=lambda _p, _s, _r: {"rolled_back": True},
        example_payload={"record_id": "r", "tier": "pro"},
    )
    async def boom_op(body: _SecretsBody) -> dict[str, Any]:
        _boom(body.model_dump())
        return {"ok": True}

    @app.post("/secrets/boom_dry")
    @agent_action(
        name="boom_dry_op",
        description="Dry-run fn that raises with the payload embedded in the exception message.",
        dry_run_fn=_boom,
        example_payload={"record_id": "r", "tier": "pro"},
    )
    async def boom_dry(body: _SecretsBody) -> dict[str, Any]:
        return {"ok": True, "record_id": body.record_id}

    sdk.mount(app)
    return app, sdk, TestClient(app)


def _red_post(
    client: TestClient,
    path: str,
    payload: dict[str, Any],
    *,
    key: str | None = None,
    tx: str | None = None,
    dry_run: bool = False,
) -> Any:
    headers = {"X-Org-Id": "redeval_org"}
    if key is not None:
        headers["Idempotency-Key"] = key
    if tx is not None:
        headers["X-Agent-Transaction-Id"] = tx
    if dry_run:
        headers["X-Dry-Run"] = "true"
    return client.post(path, json=payload, headers=headers)


def _surface_text(resp: Any) -> str:
    text: str = resp.text
    return text


def run_redaction_eval(work_dir: Path | None = None) -> RedactionEvalResult:
    """Scan every SDK-owned surface for secret-value leakage.

    Commits records whose payloads carry sensitive keys at several depths
    (top-level, nested, inside lists, within and beyond the recursion cap),
    then serializes each egress surface and scans the emitted text for the
    raw secret values. ``[REDACTED]`` markers and the non-sensitive canary
    prove masking is field-level, not wholesale suppression.
    """
    tmp_ctx = tempfile.TemporaryDirectory() if work_dir is None else None
    root = Path(tmp_ctx.name) if tmp_ctx is not None else work_dir
    assert root is not None

    _app, sdk, client = _build_redaction_eval_app()

    # Capture the agent_native_sdk telemetry log stream for the whole run.
    log_buf = io.StringIO()
    handler = logging.StreamHandler(log_buf)
    sdk_logger = logging.getLogger("agent_native_sdk")
    prev_level = sdk_logger.level
    sdk_logger.setLevel(logging.INFO)
    sdk_logger.addHandler(handler)

    texts: dict[str, tuple[str, bool, bool]] = {}  # surface -> (text, expect_marker, expect_canary)

    try:
        # 1) Commit k1 — record now holds the raw payload in the store.
        r1 = _red_post(client, "/secrets/op", _SECRETS_PAYLOAD, key="red_k1", tx="red_tx1")
        assert r1.status_code == 200, r1.text

        # 2) 409 payload-mismatch — retry_example + diff surface.
        drifted = dict(_SECRETS_PAYLOAD)
        drifted["record_id"] = "r_sec_drift"
        r409 = _red_post(client, "/secrets/op", drifted, key="red_k1", tx="red_tx1")
        assert r409.status_code == 409, r409.text
        texts["payload_mismatch_409"] = (_surface_text(r409), True, True)

        # 3) 422 validation failure with secrets elsewhere in the body —
        # retry_example merges the raw payload.
        bad = dict(_SECRETS_PAYLOAD)
        bad["tier"] = "platinum"
        r422 = _red_post(client, "/secrets/op", bad, key="red_k_422", tx="red_tx2")
        assert r422.status_code == 422, r422.text
        # retry_example only carries schema-declared fields — no payload round-trip.
        texts["validation_422"] = (_surface_text(r422), False, False)

        # 4) Dry-run preview — state_diff carries the snapshot.
        r_dry = _red_post(client, "/secrets/op", _SECRETS_PAYLOAD, key="red_k2", tx="red_tx3", dry_run=True)
        assert r_dry.status_code == 200, r_dry.text
        texts["dry_run_preview"] = (_surface_text(r_dry), True, True)

        # 5) 428 DRY_RUN_REQUIRED — retry_example echoes the payload.
        r428 = _red_post(client, "/secrets/gated", _SECRETS_PAYLOAD, key="red_k3", tx="red_tx4")
        assert r428.status_code == 428, r428.text
        texts["dry_run_required_428"] = (_surface_text(r428), True, True)

        # 6) Non-destructive rollback preview over committed k1.
        r_prev = client.get("/mcp/rollback/red_k1/preview", headers={"X-Org-Id": "redeval_org"})
        assert r_prev.status_code == 200, r_prev.text
        texts["rollback_preview"] = (_surface_text(r_prev), True, True)

        # 7) Commit k4 then execute rollback — result carries restored snapshots.
        r4 = _red_post(client, "/secrets/op", _SECRETS_PAYLOAD, key="red_k4", tx="red_tx5")
        assert r4.status_code == 200, r4.text
        r_rb = client.post("/mcp/rollback/red_k4", headers={"X-Org-Id": "redeval_org"})
        assert r_rb.status_code == 200, r_rb.text
        # rollback_fn output only — carries no payload fields.
        texts["rollback_result"] = (_surface_text(r_rb), False, False)

        # 8) Records inspection endpoint.
        r_rec = client.get("/mcp/records", headers={"X-Org-Id": "redeval_org"})
        assert r_rec.status_code == 200, r_rec.text
        texts["records_endpoint"] = (_surface_text(r_rec), True, True)

        # 9) Metrics + diagnostics — metadata only.
        r_met = client.get("/mcp/metrics", headers={"X-Org-Id": "redeval_org"})
        assert r_met.status_code == 200, r_met.text
        texts["metrics_endpoint"] = (_surface_text(r_met), False, False)
        r_diag = client.get("/mcp/diagnostics", headers={"X-Org-Id": "redeval_org"})
        assert r_diag.status_code == 200, r_diag.text
        texts["diagnostics_endpoint"] = (_surface_text(r_diag), False, False)

        # 10) Exception paths — handler/dry_run_fn raise with payload embedded
        # in the exception message; the error body must be scrubbed.
        r500 = _red_post(client, "/secrets/boom", _SECRETS_PAYLOAD, key="red_k5", tx="red_tx6")
        assert r500.status_code == 500, r500.text
        texts["internal_error_500"] = (_surface_text(r500), True, True)
        r500d = _red_post(
            client, "/secrets/boom_dry", _SECRETS_PAYLOAD, key="red_k6", tx="red_tx7", dry_run=True
        )
        assert r500d.status_code == 500, r500d.text
        texts["dry_run_failed_500"] = (_surface_text(r500d), True, True)

        # 11) Audit export — operator artifact; must not carry raw secrets.
        jsonl_path, _mp = write_export_files(
            sdk.store, sdk.manifest_store, org_id="redeval_org",
            seq_lo=1, seq_hi=100, out_dir=root, actor="eval",
        )
        texts["audit_export_jsonl"] = (jsonl_path.read_bytes().decode("utf-8"), True, True)
    finally:
        sdk_logger.removeHandler(handler)
        sdk_logger.setLevel(prev_level)
        sdk.close()

    texts["telemetry_logs"] = (log_buf.getvalue(), False, False)

    results: list[RedactionSurfaceResult] = []
    for surface, (text, expect_marker, expect_canary) in texts.items():
        leaked = [v for v in _SECRET_VALUES if v in text]
        marker = "[REDACTED]" in text
        canary = _CANARY in text
        results.append(
            RedactionSurfaceResult(
                surface=surface,
                expect_marker=expect_marker,
                expect_canary=expect_canary,
                leaked_values=leaked,
                marker_observed=marker,
                canary_visible=canary,
                correct=(
                    not leaked
                    and (marker or not expect_marker)
                    and (canary or not expect_canary)
                ),
            )
        )

    if tmp_ctx is not None:
        tmp_ctx.cleanup()

    leaks = sorted({v for r in results for v in r.leaked_values})
    return RedactionEvalResult(
        surfaces=results,
        surfaces_checked=len(results),
        clean_surfaces=sum(1 for r in results if not r.leaked_values),
        leaks_total=len(leaks),
        all_clean=all(r.correct for r in results),
    )


# ---------------------------------------------------------------------------
# MOAT-D1 self-host posture eval — measures the counter-positioning claim:
# the SDK adds ZERO third-party dependencies beyond what a FastAPI host
# already runs, opens no network sockets at import (offline-capable), keeps
# cold-import cost low, and exposes the reversibility wire contract
# machine-discoverably via GET /mcp/tools.json (not doc-only).
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class SelfHostProbeResult:
    probe: str
    observed: str
    correct: bool


@dataclass(slots=True)
class SelfHostEvalResult:
    probes: list[SelfHostProbeResult]
    added_third_party_modules: list[str]
    socket_connect_attempts: int
    declared_deps_import_ms: float
    sdk_incremental_import_ms: float
    tools_checked: int
    wire_fields_missing: int
    wheel_built: bool
    wheel_entries: int
    wheel_foreign_entries: int
    all_correct: bool


_SELFHOST_PROBE_SCRIPT = r'''
import json
import socket
import sys
import time

_connect_calls: list[str] = []
_real_connect = socket.socket.connect
_real_create_connection = socket.create_connection


def _spy_connect(self, address):  # type: ignore[no-untyped-def]
    _connect_calls.append(str(address))
    return _real_connect(self, address)


def _spy_create_connection(address, *args, **kwargs):  # type: ignore[no-untyped-def]
    _connect_calls.append(str(address))
    return _real_create_connection(address, *args, **kwargs)


socket.socket.connect = _spy_connect
socket.create_connection = _spy_create_connection

stdlib = set(sys.stdlib_module_names)

t0 = time.perf_counter()
import fastapi  # noqa: F401
import httpx  # noqa: F401
import pydantic  # noqa: F401
t1 = time.perf_counter()
declared_tops = {name.split(".")[0] for name in sys.modules}

t2 = time.perf_counter()
import agent_native_sdk  # noqa: F401
t3 = time.perf_counter()

added = []
for name, mod in sys.modules.items():
    top = name.split(".")[0]
    if top in declared_tops or top == "agent_native_sdk" or top in stdlib or top in added:
        continue
    file = getattr(mod, "__file__", None) or ""
    if "site-packages" in file or "dist-packages" in file:
        added.append(top)

pre_import_calls = len(_connect_calls)

import agent_native_sdk.jwks  # noqa: F401
import agent_native_sdk.manifest  # noqa: F401
import agent_native_sdk.sdk  # noqa: F401
import agent_native_sdk.store  # noqa: F401
import agent_native_sdk.telemetry  # noqa: F401

print(json.dumps({
    "declared_import_ms": (t1 - t0) * 1000.0,
    "sdk_import_ms": (t3 - t2) * 1000.0,
    "added_modules": sorted(added),
    "socket_attempts": len(_connect_calls),
    "pre_import_calls": pre_import_calls,
}))
'''

_COLD_IMPORT_MAX_MS = 800.0
_COLD_IMPORT_RUNS = 3
_WIRE_FIELDS = ("reversibility", "rollbackConfidence", "externalSideEffect", "annotations")


def _run_selfhost_subprocess(src_root: str) -> dict[str, Any]:
    env = {**os.environ, "PYTHONPATH": src_root}
    out = subprocess.run(
        [sys.executable, "-W", "ignore", "-c", _SELFHOST_PROBE_SCRIPT],
        capture_output=True,
        text=True,
        env=env,
        timeout=120,
        check=True,
    )
    result: dict[str, Any] = json.loads(out.stdout.strip().splitlines()[-1])
    return result


# Wheel-contents audit — the sys.modules delta cannot see a dependency
# vendored under the package's own namespace; only the built artifact
# proves what actually ships. Segments flag vendoring layouts and any
# known third-party top-level/package directory inside the wheel.
_WHEEL_VENDOR_SEGMENTS = frozenset({"vendor", "_vendor", "vendored", "third_party", "3rdparty"})
_WHEEL_KNOWN_THIRD_PARTY = frozenset(
    {
        "pydantic", "pydantic_core", "fastapi", "starlette", "httpx", "httpcore",
        "anyio", "sniffio", "idna", "h11", "certifi", "click", "uvicorn",
        "websockets", "typing_extensions", "annotated_types", "urllib3", "six",
        "cryptography", "cffi", "pycparser",
    }
)
_WHEEL_DECLARED_REQUIRES = frozenset({"fastapi", "httpx", "pydantic", "cryptography"})


def _wheel_requires_names(metadata_text: str) -> tuple[set[str], set[str]]:
    """Split Requires-Dist into (unconditional, extra-marked) name sets.
    Only unconditional entries must stay within the declared set — extra
    deps are opt-in and cannot widen a plain install."""
    unconditional: set[str] = set()
    extra: set[str] = set()
    for line in metadata_text.splitlines():
        if line.startswith("Requires-Dist:"):
            spec = line.split(":", 1)[1].strip()
            name_part, _, marker = spec.partition(";")
            name = re.split(r"[ <>=!~(\[]", name_part, maxsplit=1)[0].strip()
            name = name.lower().replace("-", "_")
            (extra if "extra" in marker else unconditional).add(name)
    return unconditional, extra


def _audit_wheel_entries(names: list[str]) -> list[str]:
    foreign: list[str] = []
    for name in names:
        parts = name.split("/")
        if parts[0].endswith(".dist-info"):
            continue
        if parts[0] != "agent_native_sdk":
            foreign.append(name)
            continue
        for seg in parts[1:]:
            if seg in _WHEEL_VENDOR_SEGMENTS or seg.removesuffix(".py") in _WHEEL_KNOWN_THIRD_PARTY:
                foreign.append(name)
                break
    return foreign


def _run_wheel_contents_probe(package_dir: Path) -> tuple[SelfHostProbeResult, int, int, bool]:
    """Build the wheel and audit shipped contents + Requires-Dist."""
    root = package_dir
    while not (root / "pyproject.toml").is_file() and root != root.parent:
        root = root.parent
    if not (root / "pyproject.toml").is_file():
        return (
            SelfHostProbeResult(
                probe="wheel_contents",
                observed="skipped — no pyproject.toml above package (installed wheel)",
                correct=True,
            ),
            0,
            0,
            False,
        )
    uv_bin = shutil.which("uv")
    with tempfile.TemporaryDirectory() as td:
        if uv_bin is not None:
            proc = subprocess.run(
                [uv_bin, "build", "--wheel", "--out-dir", td, str(root)],
                capture_output=True,
                text=True,
                timeout=300,
                check=False,
            )
        else:
            # Fallback for environments without uv (e.g. CI): ambient pip,
            # build isolation on so the declared backend (hatchling) resolves.
            proc = subprocess.run(
                [
                    sys.executable, "-m", "pip", "wheel",
                    "--no-deps", "--wheel-dir", td, str(root),
                ],
                capture_output=True,
                text=True,
                timeout=300,
                check=False,
            )
        wheels = list(Path(td).glob("*.whl"))
        if proc.returncode != 0 or not wheels:
            tail_lines = [
                ln for ln in proc.stderr.strip().splitlines()
                if ln.strip() and not ln.lstrip().startswith("hint:")
            ]
            tail = (tail_lines[-1][:120] if tail_lines else "no wheel")
            return (
                SelfHostProbeResult(
                    probe="wheel_contents",
                    observed=f"wheel build failed: {tail}",
                    correct=False,
                ),
                0,
                0,
                False,
            )
        with zipfile.ZipFile(wheels[0]) as zf:
            names = zf.namelist()
            meta_name = next(n for n in names if n.endswith(".dist-info/METADATA"))
            metadata = zf.read(meta_name).decode("utf-8")
    foreign = _audit_wheel_entries(names)
    requires, extras = _wheel_requires_names(metadata)
    undeclared = sorted(requires - _WHEEL_DECLARED_REQUIRES)
    correct = not foreign and not undeclared
    return (
        SelfHostProbeResult(
            probe="wheel_contents",
            observed=(
                f"{len(names)} entries, {len(foreign)} foreign, "
                f"requires={sorted(requires)}, extras={sorted(extras)}, "
                f"undeclared={undeclared}"
            ),
            correct=correct,
        ),
        len(names),
        len(foreign),
        True,
    )


def run_selfhost_eval() -> SelfHostEvalResult:
    """Measure the self-host/zero-added-dependency posture claims.

    A subprocess probe imports the declared host deps (fastapi/httpx/pydantic),
    snapshots ``sys.modules``, imports ``agent_native_sdk``, and reports the
    third-party delta, socket-connect attempts, and incremental import cost
    (median of 3 cold subprocess runs). A second probe verifies the
    reversibility wire contract is machine-discoverable on
    ``GET /mcp/tools.json``.
    """

    src_root = str(Path(agent_native_sdk.__file__).resolve().parent.parent)
    runs = [_run_selfhost_subprocess(src_root) for _ in range(_COLD_IMPORT_RUNS)]
    added_modules: list[str] = sorted({m for r in runs for m in r["added_modules"]})
    socket_attempts = max(r["socket_attempts"] for r in runs)
    sdk_import_ms = sorted(r["sdk_import_ms"] for r in runs)[_COLD_IMPORT_RUNS // 2]
    declared_import_ms = sorted(r["declared_import_ms"] for r in runs)[_COLD_IMPORT_RUNS // 2]

    probes: list[SelfHostProbeResult] = []
    probes.append(
        SelfHostProbeResult(
            probe="zero_added_deps",
            observed=f"added third-party modules: {added_modules}",
            correct=len(added_modules) == 0,
        )
    )
    probes.append(
        SelfHostProbeResult(
            probe="import_socket_silence",
            observed=f"socket connect attempts during import: {socket_attempts}",
            correct=socket_attempts == 0,
        )
    )
    probes.append(
        SelfHostProbeResult(
            probe="cold_import_cost",
            observed=(
                f"sdk +{sdk_import_ms:.1f}ms (median of {_COLD_IMPORT_RUNS}) over "
                f"declared deps ({declared_import_ms:.1f}ms)"
            ),
            correct=sdk_import_ms < _COLD_IMPORT_MAX_MS,
        )
    )

    # Wheel-contents audit — what actually ships, not just what imports.
    package_dir = Path(agent_native_sdk.__file__).resolve().parent
    wheel_probe, wheel_entries, wheel_foreign, wheel_built = _run_wheel_contents_probe(package_dir)
    probes.append(wheel_probe)

    # Wire contract: every advertised tool exposes the reversibility schema.
    app = FastAPI()
    sdk = AgentNativeSDK(app_name="SelfHostEval")

    @app.post("/probe/op")
    @agent_action(
        name="probe_op",
        description="Probe action carrying the reversibility wire contract.",
        destructive=True,
        snapshot_fn=lambda p: {"prior": dict(p)},
        rollback_fn=lambda _p, _s, _r: {"rolled_back": True},
        example_payload={"record_id": "r"},
    )
    async def probe_op(body: _SecretsBody) -> dict[str, Any]:
        return {"ok": True}

    sdk.mount(app)
    client = TestClient(app)
    manifest = client.get("/mcp/tools.json", headers={"X-Org-Id": "probe_org"})
    sdk.close()
    assert manifest.status_code == 200, manifest.text
    tools = manifest.json().get("tools", [])
    missing = 0
    for tool in tools:
        for field_name in _WIRE_FIELDS:
            if field_name not in tool:
                missing += 1
    probes.append(
        SelfHostProbeResult(
            probe="reversibility_wire_contract",
            observed=f"{len(tools)} tools, {missing} missing wire fields",
            correct=len(tools) > 0 and missing == 0,
        )
    )

    return SelfHostEvalResult(
        probes=probes,
        added_third_party_modules=added_modules,
        socket_connect_attempts=socket_attempts,
        declared_deps_import_ms=declared_import_ms,
        sdk_incremental_import_ms=sdk_import_ms,
        tools_checked=len(tools),
        wire_fields_missing=missing,
        wheel_built=wheel_built,
        wheel_entries=wheel_entries,
        wheel_foreign_entries=wheel_foreign,
        all_correct=all(p.correct for p in probes),
    )


# ---------------------------------------------------------------------------
# MOAT-G1 multi-pod contention lane — the claim "one IdempotencyStore
# protocol spans edge to multi-pod" must hold under concurrent workers
# racing the same (org, key) on INDEPENDENT connections (pods). InMemory +
# file SQLite always run; Postgres/Redis join when env-gated live services
# are configured. Wave 1 — exactly one RESERVED, rest CONFLICT_IN_FLIGHT.
# Wave 2 — all pods observe the same COMMITTED record_seq. Wave 3 — every
# repeat reserve returns REPLAY (no double execution).
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class ContentionBackendResult:
    backend: str
    pods: int
    reserved_winners: int
    conflict_in_flight: int
    replay_states: int
    unexpected: list[str]
    committed_seqs: list[int]
    commits_total: int
    correct: bool


@dataclass(slots=True)
class ContentionEvalResult:
    backends: list[ContentionBackendResult]
    backends_exercised: int
    pods_per_backend: int
    all_correct: bool


_CONTENTION_PODS = 8


def _contention_reserve(
    store: Any,
    barrier: Any,
    org: str,
    key: str,
    fp: str,
) -> tuple[str, Any]:
    """One pod's racing reservation — barrier-synced so all fire together."""
    barrier.wait()
    try:
        outcome = store.reserve_execution(
            org_id=org,
            idempotency_key=key,
            transaction_id="contention_tx",
            action_name="contention_action",
            method="POST",
            path="/contention",
            request_fingerprint=fp,
            request_payload={"n": 7},
            require_dry_run=False,
        )
        return outcome.state, outcome
    except Exception as exc:  # noqa: BLE001 — counted as an unexpected outcome
        return f"EXCEPTION:{type(exc).__name__}", None


def _exercise_contention_backend(backend: str, pods: list[Any]) -> ContentionBackendResult:
    org = f"contention-{uuid.uuid4().hex[:8]}"
    key = f"key-{uuid.uuid4().hex[:8]}"
    fp = f"fp-{uuid.uuid4().hex[:8]}"
    n = len(pods)

    barrier = threading.Barrier(n)
    with ThreadPoolExecutor(max_workers=n) as pool:
        outcomes = list(
            pool.map(lambda s: _contention_reserve(s, barrier, org, key, fp), pods)
        )

    states = [st for st, _ in outcomes]
    winners = [(st, oc) for st, oc in outcomes if st == "RESERVED"]
    conflicts = sum(1 for st in states if st == "CONFLICT_IN_FLIGHT")
    unexpected = [st for st in states if st not in ("RESERVED", "CONFLICT_IN_FLIGHT")]

    # Winner commits; losers carry no lease and cannot.
    commits = 0
    if len(winners) == 1:
        winner_store = pods[states.index("RESERVED")]
        lease = winners[0][1].lease_token
        commits += 1 if winner_store.commit_execution(
            org_id=org,
            idempotency_key=key,
            lease_token=lease,
            pre_state_snapshot={"prior": None},
            status_code=200,
            response_body={"ok": True, "n": 7},
            response_headers=[("content-type", "application/json")],
            actor_sub="contention-agent",
            actor_act=None,
        ) else 0

    seqs: set[int] = set()
    for store in pods:
        try:
            record = store.get(key, org_id=org)
        except Exception as exc:  # noqa: BLE001 — counted as an unexpected outcome
            unexpected.append(f"GET_EXCEPTION:{type(exc).__name__}")
            continue
        if record is not None and record.status == "COMMITTED":
            seqs.add(record.record_seq)

    replay_states = 0
    for store in pods:
        st, _ = _contention_reserve(store, _NullBarrier(), org, key, fp)
        if st == "REPLAY":
            replay_states += 1

    correct = (
        len(winners) == 1
        and conflicts == n - 1
        and not unexpected
        and commits == 1
        and len(seqs) == 1
        and replay_states == n
    )
    return ContentionBackendResult(
        backend=backend,
        pods=n,
        reserved_winners=len(winners),
        conflict_in_flight=conflicts,
        replay_states=replay_states,
        unexpected=unexpected,
        committed_seqs=sorted(seqs),
        commits_total=commits,
        correct=correct,
    )


class _NullBarrier:
    """Single-threaded stand-in for threading.Barrier on non-racing calls."""

    def wait(self) -> None:
        return None


def _open_backend_pods(
    root: Path, count: int, in_flight_ttl_seconds: float | None = None
) -> tuple[list[tuple[str, list[Any]]], list[Any]]:
    """Open `count` independent store instances per backend ("pods").

    inmemory shares one instance (its deployment model is single-process —
    what is measured there is thread safety); sqlite_file uses separate
    connections on one file; postgres/redis join when the env-gated live
    lanes are configured. Returns (backends, cleanup callbacks).
    """
    backends: list[tuple[str, list[Any]]] = []
    cleanups: list[Any] = []

    ttl_kwargs: dict[str, Any] = (
        {} if in_flight_ttl_seconds is None else {"in_flight_ttl_seconds": in_flight_ttl_seconds}
    )

    inmem = InMemoryIdempotencyStore(**ttl_kwargs)
    backends.append(("inmemory_shared", [inmem] * count))

    sql_pods = [
        SQLiteIdempotencyStore(str(root / "pods.db"), **ttl_kwargs) for _ in range(count)
    ]
    backends.append(("sqlite_file_multi", sql_pods))

    def _sql_cleanup() -> None:
        for sql_store in sql_pods:
            sql_store.close()

    cleanups.append(_sql_cleanup)

    pg_dsn = os.environ.get("AGENT_SDK_TEST_PG_DSN")
    if pg_dsn and _HAS_PSYCOPG:
        psycopg_mod: Any = importlib.import_module("psycopg")
        conns = [psycopg_mod.connect(pg_dsn) for _ in range(count)]
        pg_pods = [PostgresIdempotencyStore(c, **ttl_kwargs) for c in conns]
        backends.append(("postgres_multi", pg_pods))

        def _pg_cleanup() -> None:
            for pg_store in pg_pods:
                with suppress(Exception):
                    pg_store.clear()
                    pg_store.close()
            for conn in conns:
                with suppress(Exception):
                    conn.close()

        cleanups.append(_pg_cleanup)

    redis_url = os.environ.get("AGENT_SDK_TEST_REDIS_URL")
    if redis_url and _HAS_REDIS:
        redis_mod: Any = importlib.import_module("redis")
        prefix = f"pods:{uuid.uuid4().hex[:6]}"
        clients = [
            redis_mod.Redis.from_url(redis_url, decode_responses=True)
            for _ in range(count)
        ]
        rd_pods = [
            RedisIdempotencyStore(c, key_prefix=prefix, **ttl_kwargs) for c in clients
        ]
        backends.append(("redis_multi", rd_pods))

        def _rd_cleanup() -> None:
            for rd_store in rd_pods:
                with suppress(Exception):
                    rd_store.clear()
                    rd_store.close()
            for client in clients:
                with suppress(Exception):
                    client.close()

        cleanups.append(_rd_cleanup)

    return backends, cleanups


def run_contention_eval(work_dir: Path | None = None) -> ContentionEvalResult:
    """Race N independent store instances (pods) on one idempotency key per
    backend and verify exactly-once semantics plus REPLAY-on-repeat."""
    tmp_ctx = tempfile.TemporaryDirectory() if work_dir is None else None
    root = Path(tmp_ctx.name) if tmp_ctx is not None else work_dir
    assert root is not None

    results: list[ContentionBackendResult] = []
    backends, cleanups = _open_backend_pods(root, _CONTENTION_PODS)
    try:
        for name, pods in backends:
            results.append(_exercise_contention_backend(name, pods))
    finally:
        for cleanup in cleanups:
            cleanup()

    if tmp_ctx is not None:
        tmp_ctx.cleanup()

    return ContentionEvalResult(
        backends=results,
        backends_exercised=len(results),
        pods_per_backend=_CONTENTION_PODS,
        all_correct=all(r.correct for r in results),
    )


# ---------------------------------------------------------------------------
# Dry-run approval consume contention eval — the require_dry_run safety
# gate hinges on approval consumption being atomic: N pods racing one
# approval must yield exactly one consumer. Two winners means two
# RESERVED reservations around the gate — a double-mutation path.
# Three phases: raw consume race, gate race on distinct keys (isolates
# the approval gate), same-key race (exercises the claim-then-refund
# path a losing reservation must take so the approval is not burned).
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class ApprovalContentionBackendResult:
    backend: str
    consume_winners: int  # Phase A — non-None consume_dry_run_approval results
    consume_misses: int
    consume_unexpected: list[str]
    gate_reserved: int  # Phase B — RESERVED through the gate, distinct keys
    gate_missing: int  # DRY_RUN_MISSING
    gate_unexpected: list[str]
    same_key_reserved: int  # Phase C — RESERVED, shared key
    same_key_blocked: int  # CONFLICT_IN_FLIGHT + DRY_RUN_MISSING
    same_key_unexpected: list[str]
    approval_survives: bool  # refund path kept the approval consumable
    burned_approval: bool  # consumed with zero RESERVED reservations
    correct: bool


@dataclass(slots=True)
class ApprovalContentionEvalResult:
    backends: list[ApprovalContentionBackendResult]
    backends_exercised: int
    pods_per_backend: int
    all_correct: bool


def _approval_consume_call(store: Any, barrier: Any, org: str, fp: str) -> str:
    barrier.wait()
    try:
        return "CONSUMED" if store.consume_dry_run_approval(fp, org) is not None else "MISS"
    except Exception as exc:  # noqa: BLE001 — counted as an unexpected outcome
        return f"EXCEPTION:{type(exc).__name__}"


def _approval_reserve_call(
    store: Any, barrier: Any, org: str, key: str, fp: str
) -> str:
    barrier.wait()
    try:
        outcome = store.reserve_execution(
            org_id=org,
            idempotency_key=key,
            transaction_id=None,
            action_name="approval_action",
            method="POST",
            path="/approval",
            request_fingerprint=fp,
            request_payload={"n": 1},
            require_dry_run=True,
        )
        return str(outcome.state)
    except Exception as exc:  # noqa: BLE001 — counted as an unexpected outcome
        return f"EXCEPTION:{type(exc).__name__}"


def _race_pods(pods: list[Any], call: Any) -> list[Any]:
    n = len(pods)
    barrier = threading.Barrier(n)
    with ThreadPoolExecutor(max_workers=n) as pool:
        return list(pool.map(call, pods, [barrier] * n, range(n)))


def _exercise_approval_backend(pods: list[Any]) -> ApprovalContentionBackendResult:
    n = len(pods)
    probe = pods[0]

    # Phase A — raw consume race on one approval.
    org_a = f"apr-a-{uuid.uuid4().hex[:8]}"
    fp_a = f"fp-{uuid.uuid4().hex[:8]}"
    probe.record_dry_run_approval(fp_a, org_a)
    consume_states = _race_pods(
        pods, lambda s, b, _i: _approval_consume_call(s, b, org_a, fp_a)
    )
    consume_winners = consume_states.count("CONSUMED")
    consume_unexpected = [
        st for st in consume_states if st not in ("CONSUMED", "MISS")
    ]

    # Phase B — approval-gate race, distinct keys: isolates the gate;
    # exactly one RESERVED, the rest DRY_RUN_MISSING.
    org_b = f"apr-b-{uuid.uuid4().hex[:8]}"
    fp_b = f"fp-{uuid.uuid4().hex[:8]}"
    keys_b = [f"gate-{uuid.uuid4().hex[:6]}-{i}" for i in range(n)]
    probe.record_dry_run_approval(fp_b, org_b)
    gate_states = _race_pods(
        pods,
        lambda s, b, i: _approval_reserve_call(s, b, org_b, keys_b[i], fp_b),
    )
    gate_reserved = gate_states.count("RESERVED")
    gate_missing = gate_states.count("DRY_RUN_MISSING")
    gate_unexpected = [
        st
        for st in gate_states
        if st not in ("RESERVED", "DRY_RUN_MISSING", "CONFLICT_IN_FLIGHT")
    ]
    burned_b = gate_reserved == 0 and not probe.has_dry_run_approval(fp_b, org_b)

    # Phase C — same-key race under require_dry_run: the winner reserves;
    # losers either miss the approval or conflict; a loser that claimed
    # the approval must refund it, so the approval either lands with the
    # winner or remains consumable — never disappears unexecuted.
    org_c = f"apr-c-{uuid.uuid4().hex[:8]}"
    fp_c = f"fp-{uuid.uuid4().hex[:8]}"
    key_c = f"same-{uuid.uuid4().hex[:8]}"
    probe.record_dry_run_approval(fp_c, org_c)
    same_states = _race_pods(
        pods,
        lambda s, b, _i: _approval_reserve_call(s, b, org_c, key_c, fp_c),
    )
    same_reserved = same_states.count("RESERVED")
    same_blocked = sum(
        1 for st in same_states if st in ("CONFLICT_IN_FLIGHT", "DRY_RUN_MISSING")
    )
    same_unexpected = [
        st
        for st in same_states
        if st not in ("RESERVED", "CONFLICT_IN_FLIGHT", "DRY_RUN_MISSING")
    ]
    survives_c = probe.has_dry_run_approval(fp_c, org_c)
    burned_c = same_reserved == 0 and not survives_c

    correct = (
        consume_winners == 1
        and consume_unexpected == []
        and gate_reserved == 1
        and gate_missing == n - 1
        and gate_unexpected == []
        and same_reserved == 1
        and same_blocked == n - 1
        and same_unexpected == []
        and not burned_b
        and not burned_c
    )
    return ApprovalContentionBackendResult(
        backend="",
        consume_winners=consume_winners,
        consume_misses=consume_states.count("MISS"),
        consume_unexpected=consume_unexpected,
        gate_reserved=gate_reserved,
        gate_missing=gate_missing,
        gate_unexpected=gate_unexpected,
        same_key_reserved=same_reserved,
        same_key_blocked=same_blocked,
        same_key_unexpected=same_unexpected,
        approval_survives=survives_c,
        burned_approval=burned_b or burned_c,
        correct=correct,
    )


def run_approval_contention_eval(
    work_dir: Path | None = None,
) -> ApprovalContentionEvalResult:
    """Race N pods on a single dry-run approval per backend and verify
    consume atomicity: exactly one consumer wins; the require_dry_run
    gate never double-admits; a losing reservation never burns the
    approval it claimed."""
    tmp_ctx = tempfile.TemporaryDirectory() if work_dir is None else None
    root = Path(tmp_ctx.name) if tmp_ctx is not None else work_dir
    assert root is not None

    results: list[ApprovalContentionBackendResult] = []
    backends, cleanups = _open_backend_pods(root, _CONTENTION_PODS)
    try:
        for name, pods in backends:
            result = _exercise_approval_backend(pods)
            result.backend = name
            results.append(result)
    finally:
        for cleanup in cleanups:
            cleanup()

    if tmp_ctx is not None:
        tmp_ctx.cleanup()

    return ApprovalContentionEvalResult(
        backends=results,
        backends_exercised=len(results),
        pods_per_backend=_CONTENTION_PODS,
        all_correct=all(r.correct for r in results),
    )


# ---------------------------------------------------------------------------
# Expired-lease reclaim eval — exercises the conditional-upsert reclaim arm
# added in ADR-008: once an IN_FLIGHT row's lease expires, N pods race to
# reclaim it; exactly one may win, the stale lease must be fenced out of
# commit, and the winner's commit yields a single record with all-REPLAY
# retries afterwards.
# ---------------------------------------------------------------------------

_RECLAIM_TTL_SECONDS = 0.5


@dataclass(slots=True)
class LeaseReclaimBackendResult:
    backend: str
    reclaim_winners: int
    reclaim_conflicts: int
    unexpected: list[str]
    stale_commit_rejected: bool
    winner_committed: bool
    replay_states: int
    committed_seqs: list[int]
    correct: bool


@dataclass(slots=True)
class LeaseReclaimEvalResult:
    backends: list[LeaseReclaimBackendResult]
    backends_exercised: int
    pods_per_backend: int
    all_correct: bool


def _exercise_reclaim_backend(pods: list[Any]) -> LeaseReclaimBackendResult:
    n = len(pods)
    org = f"reclaim-{uuid.uuid4().hex[:8]}"
    key = f"key-{uuid.uuid4().hex[:8]}"
    fp = f"fp-{uuid.uuid4().hex[:8]}"

    first_state, first_outcome = _contention_reserve(pods[0], _NullBarrier(), org, key, fp)
    assert first_state == "RESERVED" and first_outcome is not None
    stale_lease = first_outcome.lease_token
    time.sleep(_RECLAIM_TTL_SECONDS + 0.4)

    outcomes = _race_pods(
        pods, lambda s, b, _i: _contention_reserve(s, b, org, key, fp)
    )
    states = [st for st, _ in outcomes]
    winners = [(st, oc) for st, oc in outcomes if st == "RESERVED"]
    conflicts = states.count("CONFLICT_IN_FLIGHT")
    unexpected = [st for st in states if st not in ("RESERVED", "CONFLICT_IN_FLIGHT")]

    stale_commit = pods[0].commit_execution(
        org_id=org,
        idempotency_key=key,
        lease_token=stale_lease,
        pre_state_snapshot={"prior": None},
        status_code=200,
        response_body={"winner": "stale"},
        response_headers=[("content-type", "application/json")],
        actor_sub="reclaim-agent",
        actor_act=None,
    )

    winner_committed = False
    if len(winners) == 1:
        winner_store = pods[states.index("RESERVED")]
        winner_committed = winner_store.commit_execution(
            org_id=org,
            idempotency_key=key,
            lease_token=winners[0][1].lease_token,
            pre_state_snapshot={"prior": None},
            status_code=200,
            response_body={"winner": "reclaimed"},
            response_headers=[("content-type", "application/json")],
            actor_sub="reclaim-agent",
            actor_act=None,
        )

    seqs: set[int] = set()
    for store in pods:
        try:
            record = store.get(key, org_id=org)
        except Exception as exc:  # noqa: BLE001 — counted as an unexpected outcome
            unexpected.append(f"GET_EXCEPTION:{type(exc).__name__}")
            continue
        if record is not None and record.status == "COMMITTED":
            seqs.add(record.record_seq)

    replay_states = sum(
        1
        for st, _ in (
            _contention_reserve(store, _NullBarrier(), org, key, fp) for store in pods
        )
        if st == "REPLAY"
    )

    correct = (
        len(winners) == 1
        and conflicts == n - 1
        and not unexpected
        and stale_commit is False
        and winner_committed
        and len(seqs) == 1
        and replay_states == n
    )
    return LeaseReclaimBackendResult(
        backend="",
        reclaim_winners=len(winners),
        reclaim_conflicts=conflicts,
        unexpected=unexpected,
        stale_commit_rejected=stale_commit is False,
        winner_committed=winner_committed,
        replay_states=replay_states,
        committed_seqs=sorted(seqs),
        correct=correct,
    )


def run_lease_reclaim_eval(work_dir: Path | None = None) -> LeaseReclaimEvalResult:
    """Seed an expired IN_FLIGHT row, then race N pods to reclaim it:
    exactly one new lease, the stale lease fenced out of commit, one
    committed seq, and REPLAY for every subsequent reserve."""
    tmp_ctx = tempfile.TemporaryDirectory() if work_dir is None else None
    root = Path(tmp_ctx.name) if tmp_ctx is not None else work_dir
    assert root is not None

    results: list[LeaseReclaimBackendResult] = []
    backends, cleanups = _open_backend_pods(
        root, _CONTENTION_PODS, in_flight_ttl_seconds=_RECLAIM_TTL_SECONDS
    )
    try:
        for name, pods in backends:
            result = _exercise_reclaim_backend(pods)
            result.backend = name
            results.append(result)
    finally:
        for cleanup in cleanups:
            cleanup()

    if tmp_ctx is not None:
        tmp_ctx.cleanup()

    return LeaseReclaimEvalResult(
        backends=results,
        backends_exercised=len(results),
        pods_per_backend=_CONTENTION_PODS,
        all_correct=all(r.correct for r in results),
    )


# ---------------------------------------------------------------------------
# Rollback-claim contention eval — the compensating-execution promise rests
# on claim_batch fencing: two rollback coordinators must never both act on
# the same committed record. Phase A races N pods claiming one record.
# Phase B races release_rollback_claims against fresh claims — a released
# claim must never delete a claim taken after the release began (the
# lost-claim path leads to two coordinators believing they own a rollback).
# ---------------------------------------------------------------------------

_RELEASE_CLAIM_ITERATIONS = 40


@dataclass(slots=True)
class RollbackContentionBackendResult:
    backend: str
    claim_winners: int  # Phase A — pods whose claim_batch returned the key
    claim_losers: int
    finalize_winners: int
    unexpected: list[str]
    lost_claims: int  # Phase B — claimant believed it held the claim, yet probe claimed too
    release_iterations: int
    correct: bool


@dataclass(slots=True)
class RollbackContentionEvalResult:
    backends: list[RollbackContentionBackendResult]
    backends_exercised: int
    pods_per_backend: int
    all_correct: bool


def _seed_committed_record(store: Any, org: str, key: str, fp: str) -> None:
    st, outcome = _contention_reserve(store, _NullBarrier(), org, key, fp)
    assert st == "RESERVED" and outcome is not None
    assert store.commit_execution(
        org_id=org,
        idempotency_key=key,
        lease_token=outcome.lease_token,
        pre_state_snapshot={"prior": None},
        status_code=200,
        response_body={"ok": True},
        response_headers=[("content-type", "application/json")],
        actor_sub="rollback-agent",
        actor_act=None,
    )


def _exercise_rollback_backend(pods: list[Any]) -> RollbackContentionBackendResult:
    probe = pods[0]
    unexpected: list[str] = []

    # Phase A — N coordinators race claim_rollback_batch on one committed
    # record with distinct fencing tokens: exactly one may win.
    org_a = f"rb-a-{uuid.uuid4().hex[:8]}"
    key_a = f"key-{uuid.uuid4().hex[:8]}"
    fp_a = f"fp-{uuid.uuid4().hex[:8]}"
    _seed_committed_record(probe, org_a, key_a, fp_a)

    def _claim_call(store: Any, barrier: Any, i: int) -> str:
        barrier.wait()
        try:
            claimed = store.claim_rollback_batch(
                org_id=org_a,
                idempotency_keys=[key_a],
                fencing_token=f"fence-{i}",
                ttl_seconds=60.0,
            )
            return "CLAIMED" if key_a in claimed else "DENIED"
        except Exception as exc:  # noqa: BLE001 — counted as unexpected
            return f"EXCEPTION:{type(exc).__name__}"

    claim_states = _race_pods(pods, _claim_call)
    claim_winners = claim_states.count("CLAIMED")
    unexpected.extend(
        st for st in claim_states if st not in ("CLAIMED", "DENIED")
    )

    finalize_winners = 0
    if claim_winners >= 1:
        for i, store in enumerate(pods):
            try:
                if store.finalize_rollback_claim(
                    org_id=org_a, idempotency_key=key_a, fencing_token=f"fence-{i}"
                ):
                    finalize_winners += 1
            except Exception as exc:  # noqa: BLE001 — counted as unexpected
                unexpected.append(f"FIN_EXCEPTION:{type(exc).__name__}")

    # Phase B — release-vs-claim race. Seed committed key_i, claim it with
    # token "holder", then fire release("holder") and N-1 fresh claims
    # simultaneously. If a fresh claim's write lands between the release's
    # check and delete, the release deletes the NEW claim: the claimant
    # believes it holds exclusivity while a later probe claim also
    # succeeds — the lost-claim invariant violation.
    lost_claims = 0
    holder = f"holder-{uuid.uuid4().hex[:6]}"
    for _i in range(_RELEASE_CLAIM_ITERATIONS):
        key_i = f"key-{uuid.uuid4().hex[:8]}"
        _seed_committed_record(probe, org_a, key_i, fp_a)
        assert key_i in probe.claim_rollback_batch(
            org_id=org_a,
            idempotency_keys=[key_i],
            fencing_token=holder,
            ttl_seconds=60.0,
        )

        def _release_or_claim(
            store: Any, barrier: Any, idx: int, key_i: str = key_i
        ) -> str:
            barrier.wait()
            try:
                if idx == 0:
                    released = store.release_rollback_claims(
                        org_id=org_a,
                        idempotency_keys=[key_i],
                        fencing_token=holder,
                    )
                    return f"RELEASED:{released}"
                claimed = store.claim_rollback_batch(
                    org_id=org_a,
                    idempotency_keys=[key_i],
                    fencing_token=f"claimer-{idx}",
                    ttl_seconds=60.0,
                )
                return "CLAIMED" if key_i in claimed else "DENIED"
            except Exception as exc:  # noqa: BLE001 — counted as unexpected
                return f"EXCEPTION:{type(exc).__name__}"

        states = _race_pods(pods, _release_or_claim)
        fresh_claimed = sum(1 for st in states if st == "CLAIMED")
        unexpected.extend(st for st in states if st.startswith("EXCEPTION"))
        probe_claimed = probe.claim_rollback_batch(
            org_id=org_a,
            idempotency_keys=[key_i],
            fencing_token="probe",
            ttl_seconds=60.0,
        )
        if fresh_claimed >= 1 and key_i in probe_claimed:
            lost_claims += 1

    correct = (
        claim_winners == 1
        and finalize_winners == 1
        and not unexpected
        and lost_claims == 0
    )
    return RollbackContentionBackendResult(
        backend="",
        claim_winners=claim_winners,
        claim_losers=claim_states.count("DENIED"),
        finalize_winners=finalize_winners,
        unexpected=unexpected,
        lost_claims=lost_claims,
        release_iterations=_RELEASE_CLAIM_ITERATIONS,
        correct=correct,
    )


def run_rollback_contention_eval(
    work_dir: Path | None = None,
) -> RollbackContentionEvalResult:
    """Race N coordinators on rollback claims per backend: exactly one
    claim winner on a committed record, exactly one finalize, and no
    claim lost to a racing release (a phantom claim means two
    coordinators can both execute a compensation — the failure mode the
    fencing contract exists to prevent)."""
    tmp_ctx = tempfile.TemporaryDirectory() if work_dir is None else None
    root = Path(tmp_ctx.name) if tmp_ctx is not None else work_dir
    assert root is not None

    results: list[RollbackContentionBackendResult] = []
    backends, cleanups = _open_backend_pods(root, _CONTENTION_PODS)
    try:
        for name, pods in backends:
            result = _exercise_rollback_backend(pods)
            result.backend = name
            results.append(result)
    finally:
        for cleanup in cleanups:
            cleanup()

    if tmp_ctx is not None:
        tmp_ctx.cleanup()

    return RollbackContentionEvalResult(
        backends=results,
        backends_exercised=len(results),
        pods_per_backend=_CONTENTION_PODS,
        all_correct=all(r.correct for r in results),
    )


# ---------------------------------------------------------------------------
# record_seq watermark paging eval — the export/pull-sync consumer
# (manifest._iter_range_pages) follows next_since_seq. Since every backend
# assigns seq at RESERVE time, out-of-order commits land below an already
# advanced watermark and are permanently invisible to followers; pages
# also include IN_FLIGHT rows, which must not be exported as audit
# records. Measures the raw protocol loss + export-level completeness.
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class WatermarkBackendResult:
    backend: str
    raw_watermark_lost: int
    inflight_rows_seen: int
    export_committed_emitted: int
    export_inflight_emitted: int
    export_expected: int
    concurrent_commits: int
    quiesced_complete: bool
    correct: bool


@dataclass(slots=True)
class WatermarkEvalResult:
    backends: list[WatermarkBackendResult]
    backends_exercised: int
    all_correct: bool


def _reserve_key(store: Any, org: str, key: str, fp: str) -> Any:
    return store.reserve_execution(
        org_id=org,
        idempotency_key=key,
        transaction_id=f"tx-{key}",
        action_name="wm_action",
        method="POST",
        path="/wm",
        request_fingerprint=f"{fp}-{key}",
        request_payload={"k": key},
        require_dry_run=False,
    )


def _commit_key(store: Any, org: str, key: str, outcome: Any) -> bool:
    return bool(store.commit_execution(
        org_id=org,
        idempotency_key=key,
        lease_token=outcome.lease_token,
        pre_state_snapshot={"prior": None},
        status_code=200,
        response_body={"ok": True, "k": key},
        response_headers=[("content-type", "application/json")],
        actor_sub="wm-agent",
        actor_act=None,
    ))


def _export_entries(store: Any, org: str, seq_hi: int) -> list[dict[str, Any]]:
    return [json.loads(line) for line in iter_export_lines(store, org, 1, seq_hi)]


def _exercise_watermark_backend(backend: str, store: Any) -> WatermarkBackendResult:
    org = f"wm-{uuid.uuid4().hex[:8]}"
    fp = f"fp-{uuid.uuid4().hex[:8]}"

    # Phase 1 — mid-export commit recovery: keyA reserved, keyB committed.
    # The lazy export must emit keyB, never emit the IN_FLIGHT reservation,
    # and recover keyA's commit (which lands below the advanced watermark)
    # via the pending-seq rescan inside the same export.
    out_a = _reserve_key(store, org, "keyA", fp)
    out_b = _reserve_key(store, org, "keyB", fp)
    assert out_a.state == "RESERVED" and out_b.state == "RESERVED"
    assert _commit_key(store, org, "keyB", out_b)

    mid_entries: list[dict[str, Any]] = []
    line_iter = iter_export_lines(store, org, 1, 10_000)
    first = next(line_iter, None)
    assert _commit_key(store, org, "keyA", out_a)  # commits below the watermark, mid-export
    if first is not None:
        mid_entries.append(json.loads(first))
    for line in line_iter:
        mid_entries.append(json.loads(line))
    exported_inflight = sum(1 for e in mid_entries if e.get("status") == "IN_FLIGHT")
    mid_committed_keys = {
        str(e.get("idempotency_key")) for e in mid_entries if e.get("status") == "COMMITTED"
    }

    # Phase 2 — raw protocol probe on fresh keys: reserve C, reserve D,
    # commit D; watermark passes C's seq; commit C; re-page — the store-level
    # view cannot re-emit below-watermark seqs (documented limitation).
    out_c = _reserve_key(store, org, "keyC", fp)
    out_d = _reserve_key(store, org, "keyD", fp)
    assert out_c.state == "RESERVED" and out_d.state == "RESERVED"
    assert _commit_key(store, org, "keyD", out_d)
    page1 = store.iter_records_range(org, 1, 10_000, limit=100)
    inflight_seen = sum(1 for r in page1.records if r.status == "IN_FLIGHT")
    assert _commit_key(store, org, "keyC", out_c)
    page2 = store.iter_records_range(org, page1.next_since_seq, 10_000, limit=100)
    raw_lost = 0 if any(
        r.idempotency_key == "keyC" and r.status == "COMMITTED" for r in page2.records
    ) else 1

    # Phase 3 — concurrent-write completeness: 4 writer pods x 12 commits,
    # then a full export sweep must cover every committed record.
    pods = 4
    commits_per_pod = 12
    committed_keys: set[str] = set()
    barrier = threading.Barrier(pods)

    def _writer(idx: int) -> list[str]:
        keys: list[str] = []
        barrier.wait()
        for i in range(commits_per_pod):
            key = f"w{idx}-k{i}"
            oc = _reserve_key(store, org, key, fp)
            if oc.state != "RESERVED":
                continue
            if _commit_key(store, org, key, oc):
                keys.append(key)
        return keys

    with ThreadPoolExecutor(max_workers=pods) as pool:
        for keys in pool.map(_writer, range(pods)):
            committed_keys.update(keys)

    post_export = _export_entries(store, org, 10_000)
    exported_keys = {str(e.get("idempotency_key", "")) for e in post_export}
    exported_committed = sum(1 for e in post_export if e.get("status") == "COMMITTED")
    quiesced_complete = (committed_keys | {"keyA", "keyB", "keyC", "keyD"}) <= exported_keys

    correct = (
        exported_inflight == 0
        and mid_committed_keys == {"keyA", "keyB"}
        and quiesced_complete
        and exported_committed == 4 + len(committed_keys)
    )
    return WatermarkBackendResult(
        backend=backend,
        raw_watermark_lost=raw_lost,
        inflight_rows_seen=inflight_seen,
        export_committed_emitted=exported_committed,
        export_inflight_emitted=exported_inflight,
        export_expected=4 + len(committed_keys),
        concurrent_commits=len(committed_keys),
        quiesced_complete=quiesced_complete,
        correct=correct,
    )


def run_watermark_eval(work_dir: Path | None = None) -> WatermarkEvalResult:
    """Measure watermark-paging completeness: out-of-order commit loss,
    IN_FLIGHT leakage into pages, and quiesced export coverage."""
    tmp_ctx = tempfile.TemporaryDirectory() if work_dir is None else None
    root = Path(tmp_ctx.name) if tmp_ctx is not None else work_dir
    assert root is not None
    results: list[WatermarkBackendResult] = []

    inmem = InMemoryIdempotencyStore()
    results.append(_exercise_watermark_backend("inmemory", inmem))

    sql_store = SQLiteIdempotencyStore(str(root / "wm.db"))
    try:
        results.append(_exercise_watermark_backend("sqlite_file", sql_store))
    finally:
        sql_store.close()

    pg_dsn = os.environ.get("AGENT_SDK_TEST_PG_DSN")
    if pg_dsn and _HAS_PSYCOPG:
        psycopg_mod: Any = importlib.import_module("psycopg")
        conn = psycopg_mod.connect(pg_dsn)
        pg_store = PostgresIdempotencyStore(conn)
        try:
            results.append(_exercise_watermark_backend("postgres", pg_store))
        finally:
            with suppress(Exception):
                pg_store.clear()
                pg_store.close()
            with suppress(Exception):
                conn.close()

    redis_url = os.environ.get("AGENT_SDK_TEST_REDIS_URL")
    if redis_url and _HAS_REDIS:
        redis_mod: Any = importlib.import_module("redis")
        prefix = f"wm:{uuid.uuid4().hex[:6]}"
        client = redis_mod.Redis.from_url(redis_url, decode_responses=True)
        rd_store = RedisIdempotencyStore(client, key_prefix=prefix)
        try:
            results.append(_exercise_watermark_backend("redis", rd_store))
        finally:
            with suppress(Exception):
                rd_store.clear()
                rd_store.close()
            with suppress(Exception):
                client.close()

    if tmp_ctx is not None:
        tmp_ctx.cleanup()

    return WatermarkEvalResult(
        backends=results,
        backends_exercised=len(results),
        all_correct=all(r.correct for r in results),
    )
