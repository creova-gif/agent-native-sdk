"""Reproducible latency, multi-store comparison, concurrency, and 10-task CRM evaluation benchmark suite."""

from __future__ import annotations

import argparse
import asyncio
import json
import platform
import statistics
import sys
import time
from dataclasses import asdict, dataclass
from typing import Any

import httpx
from fastapi import FastAPI
from pydantic import BaseModel, ConfigDict, Field

from agent_native_sdk import AgentNativeSDK, InMemoryIdempotencyStore, agent_action
from agent_native_sdk.eval_harness import (
    run_approval_contention_eval,
    run_audit_integrity_eval,
    run_contention_eval,
    run_crm_10_task_benchmark,
    run_heal_detection_eval,
    run_lease_reclaim_eval,
    run_recovery_turn_eval,
    run_redaction_eval,
    run_rollback_contention_eval,
    run_selfhost_eval,
    run_watermark_eval,
)


class BenchPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sku: str = Field(..., min_length=2)
    qty: int = Field(..., gt=0, le=10_000)


@dataclass(slots=True)
class LatencyDistribution:
    operation: str
    samples: int
    p50_ms: float
    p95_ms: float
    p99_ms: float
    mean_ms: float


@dataclass(slots=True)
class BurstLoadSummary:
    concurrent_requests: int
    tenants: int
    unique_executions: int
    replayed_responses: int
    error_count: int
    wall_time_ms: float
    throughput_rps: float


@dataclass(slots=True)
class FullBenchmarkReport:
    runtime: str
    platform: str
    crm_completion_rate: float
    raw_rest_completion_rate: float
    crm_task_completed: int
    crm_task_total: int
    token_reduction_pct: float
    retry_reduction_pct: float
    rollback_restored_exact_state: bool
    crm_suite_median_ms: float
    gateway_overhead_p50_ms: float
    gateway_overhead_p95_ms: float
    inmemory_overhead_p50_ms: float
    latencies: list[LatencyDistribution]
    burst_load: BurstLoadSummary
    recovery_contract_requests: int
    recovery_generic_requests: int
    recovery_contract_writes: int
    recovery_generic_writes: int
    recovery_contract_all_recovered: bool
    recovery_generic_all_recovered: bool
    recovery_generic_intent_violations: int
    recovery_scenario_total: int
    recovery_contract_recovered: int
    recovery_generic_recovered: int
    recovery_contract_intent_violations: int
    recovery_turn_reduction_pct: float | None
    heal_scenario_total: int
    heal_expected_total: int
    heal_observed_total: int
    heal_false_positives: int
    heal_false_negatives: int
    heal_precision: float
    heal_recall: float
    heal_all_correct: bool
    audit_scenario_total: int
    audit_tampered_total: int
    audit_detected_total: int
    audit_false_accepts: int
    audit_false_rejects: int
    audit_detection_rate: float
    audit_restart_persistence: bool
    audit_all_correct: bool
    redact_surfaces_checked: int
    redact_clean_surfaces: int
    redact_leaks_total: int
    redact_all_clean: bool
    selfhost_added_modules: int
    selfhost_socket_attempts: int
    selfhost_cold_import_ms: float
    selfhost_tools_checked: int
    selfhost_wire_fields_missing: int
    selfhost_wheel_built: bool
    selfhost_wheel_entries: int
    selfhost_wheel_foreign: int
    selfhost_all_correct: bool
    contention_backends_exercised: int
    contention_pods_per_backend: int
    contention_winners_total: int
    contention_conflicts_total: int
    contention_unexpected_total: int
    contention_all_correct: bool
    approval_backends_exercised: int
    approval_pods_per_backend: int
    approval_consume_winners_total: int
    approval_gate_reserved_total: int
    approval_same_key_reserved_total: int
    approval_burned_total: int
    approval_unexpected_total: int
    approval_all_correct: bool
    reclaim_backends_exercised: int
    reclaim_pods_per_backend: int
    reclaim_winners_total: int
    reclaim_conflicts_total: int
    reclaim_stale_commits_rejected: int
    reclaim_unexpected_total: int
    reclaim_all_correct: bool
    rollback_backends_exercised: int
    rollback_pods_per_backend: int
    rollback_claim_winners_total: int
    rollback_finalize_winners_total: int
    rollback_lost_claims_total: int
    rollback_unexpected_total: int
    rollback_all_correct: bool
    watermark_backends_exercised: int
    watermark_raw_lost_total: int
    watermark_inflight_emitted: int
    watermark_quiesced_complete: bool
    watermark_all_correct: bool


def _percentile(sorted_vals: list[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    idx = min(len(sorted_vals) - 1, max(0, int(round((pct / 100.0) * (len(sorted_vals) - 1)))))
    return round(sorted_vals[idx], 4)


def _summarize(name: str, samples_ms: list[float]) -> LatencyDistribution:
    ordered = sorted(samples_ms)
    return LatencyDistribution(
        operation=name,
        samples=len(ordered),
        p50_ms=_percentile(ordered, 50.0),
        p95_ms=_percentile(ordered, 95.0),
        p99_ms=_percentile(ordered, 99.0),
        mean_ms=round(statistics.fmean(ordered), 4),
    )


async def _run_latency_and_burst_benchmarks(
    iterations: int = 200,
    warmup: int = 40,
) -> tuple[list[LatencyDistribution], BurstLoadSummary]:
    state: dict[str, int] = {"invocations": 0}
    app = FastAPI()
    sdk = AgentNativeSDK(app_name="BenchGateway", rate_limit_rps=50_000.0, rate_limit_burst=50_000)

    mem_app = FastAPI()
    mem_sdk = AgentNativeSDK(
        app_name="BenchInMemoryGateway",
        store=InMemoryIdempotencyStore(max_records=10_000, max_approvals=10_000),
    )

    @app.post("/raw/orders")
    async def raw_order(body: BenchPayload) -> dict[str, Any]:
        return {"sku": body.sku, "qty": body.qty}

    @app.post("/agent/orders")
    @agent_action(
        name="create_order",
        description="Create inventory order with dry-run, idempotency, and rollback.",
        snapshot_fn=lambda payload: {"sku": payload["sku"]},
        rollback_fn=lambda payload, _snap, _resp: {"rolled_back": payload["sku"]},
    )
    async def agent_order(body: BenchPayload) -> dict[str, Any]:
        state["invocations"] += 1
        return {"sku": body.sku, "qty": body.qty, "seq": state["invocations"]}

    @mem_app.post("/agent/orders")
    @agent_action(
        name="create_order_mem",
        description="In-memory store benchmark endpoint.",
        snapshot_fn=lambda payload: {"sku": payload["sku"]},
        rollback_fn=lambda payload, _snap, _resp: {"rolled_back": payload["sku"]},
    )
    async def mem_agent_order(body: BenchPayload) -> dict[str, Any]:
        return {"sku": body.sku, "qty": body.qty}

    sdk.mount(app)
    mem_sdk.mount(mem_app)
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    mem_transport = httpx.ASGITransport(app=mem_app, raise_app_exceptions=False)

    raw_samples: list[float] = []
    dry_samples: list[float] = []
    commit_samples: list[float] = []
    mem_commit_samples: list[float] = []
    replay_samples: list[float] = []
    preview_samples: list[float] = []
    rpc_samples: list[float] = []

    payload = {"sku": "SKU-900", "qty": 5}

    async with (
        httpx.AsyncClient(transport=transport, base_url="http://bench.local") as client,
        httpx.AsyncClient(transport=mem_transport, base_url="http://mem.local") as mem_client,
    ):
        await client.post(
            "/agent/orders",
            json=payload,
            headers={"Idempotency-Key": "seed_replay_key", "X-Agent-Transaction-Id": "seed_tx"},
        )

        for idx in range(warmup + iterations):
            t0 = time.perf_counter()
            r_raw = await client.post("/raw/orders", json=payload)
            dt_raw = (time.perf_counter() - t0) * 1000.0
            assert r_raw.status_code == 200

            t0 = time.perf_counter()
            r_dry = await client.post("/agent/orders", json=payload, headers={"X-Dry-Run": "true"})
            dt_dry = (time.perf_counter() - t0) * 1000.0
            assert r_dry.status_code == 200

            t0 = time.perf_counter()
            r_commit = await client.post(
                "/agent/orders",
                json=payload,
                headers={"Idempotency-Key": f"bench_live_{idx}", "X-Org-Id": "org_bench"},
            )
            dt_commit = (time.perf_counter() - t0) * 1000.0
            assert r_commit.status_code == 200

            t0 = time.perf_counter()
            r_mem = await mem_client.post(
                "/agent/orders",
                json=payload,
                headers={"Idempotency-Key": f"mem_live_{idx}", "X-Org-Id": "org_bench"},
            )
            dt_mem = (time.perf_counter() - t0) * 1000.0
            assert r_mem.status_code == 200

            t0 = time.perf_counter()
            r_replay = await client.post(
                "/agent/orders",
                json=payload,
                headers={"Idempotency-Key": "seed_replay_key"},
            )
            dt_replay = (time.perf_counter() - t0) * 1000.0
            assert r_replay.status_code == 200

            t0 = time.perf_counter()
            r_pv = await client.get("/mcp/transactions/seed_tx/preview-rollback")
            dt_pv = (time.perf_counter() - t0) * 1000.0
            assert r_pv.status_code == 200

            t0 = time.perf_counter()
            r_rpc = await client.post(
                "/mcp/rpc",
                headers={"X-Org-Id": "org_bench"},
                json={
                    "jsonrpc": "2.0",
                    "id": idx + 1,
                    "method": "tools/call",
                    "params": {"name": "create_order", "arguments": payload},
                },
            )
            dt_rpc = (time.perf_counter() - t0) * 1000.0
            assert r_rpc.status_code == 200

            if idx >= warmup:
                raw_samples.append(dt_raw)
                dry_samples.append(dt_dry)
                commit_samples.append(dt_commit)
                mem_commit_samples.append(dt_mem)
                replay_samples.append(dt_replay)
                preview_samples.append(dt_pv)
                rpc_samples.append(dt_rpc)

        state["invocations"] = 0
        sdk.store.clear()
        burst_count = 100
        tenant_count = 10

        async def _burst_call(call_idx: int) -> httpx.Response:
            org = f"org_{call_idx % tenant_count}"
            idem = f"burst_key_{call_idx % 20}"
            return await client.post(
                "/agent/orders",
                json={"sku": f"SKU-{call_idx % 20:02d}", "qty": (call_idx % 20) + 1},
                headers={"X-Org-Id": org, "Idempotency-Key": idem},
            )

        t_burst = time.perf_counter()
        responses = await asyncio.gather(*(_burst_call(i) for i in range(burst_count)))
        burst_ms = (time.perf_counter() - t_burst) * 1000.0

    errors = sum(1 for r in responses if r.status_code != 200)
    replays = sum(1 for r in responses if r.headers.get("X-Idempotent-Replay") == "true")
    uniques = sum(1 for r in responses if r.headers.get("X-Idempotent-Replay") == "false")
    await sdk.aclose()
    await mem_sdk.aclose()

    distributions = [
        _summarize("raw_fastapi_post", raw_samples),
        _summarize("sdk_dry_run_preview", dry_samples),
        _summarize("sdk_sqlite_wal_commit", commit_samples),
        _summarize("sdk_inmemory_commit", mem_commit_samples),
        _summarize("sdk_idempotent_replay", replay_samples),
        _summarize("sdk_rollback_preview", preview_samples),
        _summarize("sdk_mcp_jsonrpc_tools_call", rpc_samples),
    ]
    burst = BurstLoadSummary(
        concurrent_requests=burst_count,
        tenants=tenant_count,
        unique_executions=uniques,
        replayed_responses=replays,
        error_count=errors,
        wall_time_ms=round(burst_ms, 3),
        throughput_rps=round((burst_count / max(burst_ms / 1000.0, 1e-6)), 1),
    )
    return distributions, burst


def run_all_benchmarks(iterations: int = 200) -> FullBenchmarkReport:
    crm_times: list[float] = []
    crm_res = run_crm_10_task_benchmark()
    for _ in range(5):
        t0 = time.perf_counter()
        crm_res = run_crm_10_task_benchmark()
        crm_times.append((time.perf_counter() - t0) * 1000.0)

    latencies, burst = asyncio.run(_run_latency_and_burst_benchmarks(iterations=iterations))
    raw_dist = latencies[0]
    sqlite_dist = latencies[2]
    mem_dist = latencies[3]
    recovery = run_recovery_turn_eval()
    heal = run_heal_detection_eval()
    audit = run_audit_integrity_eval()
    redact = run_redaction_eval()
    selfhost = run_selfhost_eval()
    contention = run_contention_eval()
    approval = run_approval_contention_eval()
    reclaim = run_lease_reclaim_eval()
    rollback = run_rollback_contention_eval()
    watermark = run_watermark_eval()

    return FullBenchmarkReport(
        runtime=f"Python {platform.python_version()}",
        platform=f"{platform.system()} {platform.machine()}",
        crm_completion_rate=crm_res.sdk_completion_rate,
        raw_rest_completion_rate=crm_res.raw_rest_completion_rate,
        crm_task_completed=sum(1 for m in crm_res.task_metrics if m.completed),
        crm_task_total=len(crm_res.task_metrics),
        token_reduction_pct=crm_res.token_reduction_pct,
        retry_reduction_pct=crm_res.retry_reduction_pct,
        rollback_restored_exact_state=crm_res.rollback_restored_exact_state,
        crm_suite_median_ms=round(statistics.median(crm_times), 3),
        gateway_overhead_p50_ms=round(max(0.0, sqlite_dist.p50_ms - raw_dist.p50_ms), 4),
        gateway_overhead_p95_ms=round(max(0.0, sqlite_dist.p95_ms - raw_dist.p95_ms), 4),
        inmemory_overhead_p50_ms=round(max(0.0, mem_dist.p50_ms - raw_dist.p50_ms), 4),
        latencies=latencies,
        burst_load=burst,
        recovery_contract_requests=recovery.contract_total_requests,
        recovery_generic_requests=recovery.generic_total_requests,
        recovery_contract_writes=recovery.contract_total_writes,
        recovery_generic_writes=recovery.generic_total_writes,
        recovery_contract_all_recovered=recovery.contract_all_recovered,
        recovery_generic_all_recovered=recovery.generic_all_recovered,
        recovery_generic_intent_violations=recovery.generic_intent_violations,
        recovery_scenario_total=len(recovery.scenarios),
        recovery_contract_recovered=sum(1 for s in recovery.scenarios if s.contract_recovered),
        recovery_generic_recovered=sum(1 for s in recovery.scenarios if s.generic_recovered),
        recovery_contract_intent_violations=sum(
            1 for s in recovery.scenarios if not s.contract_preserved_intent
        ),
        recovery_turn_reduction_pct=recovery.turn_reduction_pct,
        heal_scenario_total=len(heal.scenarios),
        heal_expected_total=heal.expected_total,
        heal_observed_total=heal.observed_total,
        heal_false_positives=heal.false_positives,
        heal_false_negatives=heal.false_negatives,
        heal_precision=heal.precision,
        heal_recall=heal.recall,
        heal_all_correct=heal.all_correct,
        audit_scenario_total=len(audit.scenarios),
        audit_tampered_total=audit.tampered_total,
        audit_detected_total=audit.detected_total,
        audit_false_accepts=audit.false_accepts,
        audit_false_rejects=audit.false_rejects,
        audit_detection_rate=audit.detection_rate,
        audit_restart_persistence=audit.restart_persistence,
        audit_all_correct=audit.all_correct,
        redact_surfaces_checked=redact.surfaces_checked,
        redact_clean_surfaces=redact.clean_surfaces,
        redact_leaks_total=redact.leaks_total,
        redact_all_clean=redact.all_clean,
        selfhost_added_modules=len(selfhost.added_third_party_modules),
        selfhost_socket_attempts=selfhost.socket_connect_attempts,
        selfhost_cold_import_ms=selfhost.sdk_incremental_import_ms,
        selfhost_tools_checked=selfhost.tools_checked,
        selfhost_wire_fields_missing=selfhost.wire_fields_missing,
        selfhost_wheel_built=selfhost.wheel_built,
        selfhost_wheel_entries=selfhost.wheel_entries,
        selfhost_wheel_foreign=selfhost.wheel_foreign_entries,
        selfhost_all_correct=selfhost.all_correct,
        contention_backends_exercised=contention.backends_exercised,
        contention_pods_per_backend=contention.pods_per_backend,
        contention_winners_total=sum(b.reserved_winners for b in contention.backends),
        contention_conflicts_total=sum(b.conflict_in_flight for b in contention.backends),
        contention_unexpected_total=sum(len(b.unexpected) for b in contention.backends),
        contention_all_correct=contention.all_correct,
        approval_backends_exercised=approval.backends_exercised,
        approval_pods_per_backend=approval.pods_per_backend,
        approval_consume_winners_total=sum(
            b.consume_winners for b in approval.backends
        ),
        approval_gate_reserved_total=sum(
            b.gate_reserved for b in approval.backends
        ),
        approval_same_key_reserved_total=sum(
            b.same_key_reserved for b in approval.backends
        ),
        approval_burned_total=sum(b.burned_approval for b in approval.backends),
        approval_unexpected_total=sum(
            len(b.consume_unexpected)
            + len(b.gate_unexpected)
            + len(b.same_key_unexpected)
            for b in approval.backends
        ),
        approval_all_correct=approval.all_correct,
        reclaim_backends_exercised=reclaim.backends_exercised,
        reclaim_pods_per_backend=reclaim.pods_per_backend,
        reclaim_winners_total=sum(b.reclaim_winners for b in reclaim.backends),
        reclaim_conflicts_total=sum(b.reclaim_conflicts for b in reclaim.backends),
        reclaim_stale_commits_rejected=sum(
            b.stale_commit_rejected for b in reclaim.backends
        ),
        reclaim_unexpected_total=sum(
            len(b.unexpected) for b in reclaim.backends
        ),
        reclaim_all_correct=reclaim.all_correct,
        rollback_backends_exercised=rollback.backends_exercised,
        rollback_pods_per_backend=rollback.pods_per_backend,
        rollback_claim_winners_total=sum(
            b.claim_winners for b in rollback.backends
        ),
        rollback_finalize_winners_total=sum(
            b.finalize_winners for b in rollback.backends
        ),
        rollback_lost_claims_total=sum(
            b.lost_claims for b in rollback.backends
        ),
        rollback_unexpected_total=sum(
            len(b.unexpected) for b in rollback.backends
        ),
        rollback_all_correct=rollback.all_correct,
        watermark_backends_exercised=watermark.backends_exercised,
        watermark_raw_lost_total=sum(b.raw_watermark_lost for b in watermark.backends),
        watermark_inflight_emitted=sum(b.export_inflight_emitted for b in watermark.backends),
        watermark_quiesced_complete=all(b.quiesced_complete for b in watermark.backends),
        watermark_all_correct=watermark.all_correct,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Run AgentNativeSDK reproducible benchmarks.")
    parser.add_argument("--iterations", type=int, default=200, help="Timed samples per operation")
    parser.add_argument("--json", action="store_true", help="Print machine-readable JSON report")
    parser.add_argument("--check", action="store_true", help="Enforce SLO acceptance thresholds")
    args = parser.parse_args()

    report = run_all_benchmarks(iterations=args.iterations)
    if args.json:
        print(json.dumps(asdict(report), indent=2, sort_keys=True))
    else:
        print(f"AgentNativeSDK Benchmark Report ({report.runtime} on {report.platform})")
        print(
            f"  10-Task CRM Eval: {report.crm_completion_rate * 100:.1f}% completion "
            f"(vs {report.raw_rest_completion_rate * 100:.1f}% raw REST) | "
            f"-{report.token_reduction_pct:.2f}% tokens | -{report.retry_reduction_pct:.2f}% retries | "
            f"exact_restore={report.rollback_restored_exact_state} | median={report.crm_suite_median_ms:.2f}ms"
        )
        for dist in report.latencies:
            print(
                f"  {dist.operation:<28} p50={dist.p50_ms:.3f}ms  "
                f"p95={dist.p95_ms:.3f}ms  p99={dist.p99_ms:.3f}ms  (n={dist.samples})"
            )
        print(
            f"  SQLite WAL Commit Overhead:  p50={report.gateway_overhead_p50_ms:.3f}ms  "
            f"p95={report.gateway_overhead_p95_ms:.3f}ms"
        )
        print(f"  InMemory Commit Overhead:    p50={report.inmemory_overhead_p50_ms:.3f}ms")
        print(
            f"  100-Req Burst (10 tenants):  {report.burst_load.throughput_rps:.1f} req/s | "
            f"unique={report.burst_load.unique_executions} | replays={report.burst_load.replayed_responses} | "
            f"errors={report.burst_load.error_count}"
        )
        print(
            f"  Recovery-Turn Eval (contract vs generic): "
            f"recovered {report.recovery_contract_recovered}/{report.recovery_scenario_total}v{report.recovery_generic_recovered} | "
            f"requests {report.recovery_contract_requests}v{report.recovery_generic_requests} | "
            f"writes {report.recovery_contract_writes}v{report.recovery_generic_writes} | "
            f"generic_intent_violations={report.recovery_generic_intent_violations}"
        )
        print(
            f"  Heal-Detection Eval (self_healed signal): "
            f"heals {report.heal_observed_total}/{report.heal_expected_total} expected | "
            f"precision={report.heal_precision:.2f} recall={report.heal_recall:.2f} | "
            f"fp={report.heal_false_positives} fn={report.heal_false_negatives}"
        )
        print(
            f"  Audit-Integrity Eval (export checksums):  "
            f"detected {report.audit_detected_total}/{report.audit_tampered_total} tampered | "
            f"rate={report.audit_detection_rate:.2f} | "
            f"false_accepts={report.audit_false_accepts} false_rejects={report.audit_false_rejects} | "
            f"restart_persistence={report.audit_restart_persistence}"
        )
        print(
            f"  Redaction Eval (secret leakage):        "
            f"clean {report.redact_clean_surfaces}/{report.redact_surfaces_checked} surfaces | "
            f"leaked_values={report.redact_leaks_total}"
        )
        print(
            f"  Self-Host Eval (zero-dep posture):      "
            f"added_modules={report.selfhost_added_modules} | "
            f"socket_attempts={report.selfhost_socket_attempts} | "
            f"cold_import=+{report.selfhost_cold_import_ms:.1f}ms | "
            f"wire_tools={report.selfhost_tools_checked} "
            f"(missing_fields={report.selfhost_wire_fields_missing}) | "
            f"wheel={report.selfhost_wheel_entries} entries/{report.selfhost_wheel_foreign} foreign"
        )
        print(
            f"  Contention Eval (multi-pod exactly-once): "
            f"backends={report.contention_backends_exercised} x{report.contention_pods_per_backend} pods | "
            f"winners={report.contention_winners_total} "
            f"conflicts={report.contention_conflicts_total} "
            f"unexpected={report.contention_unexpected_total}"
        )
        print(
            f"  Approval Contention Eval (dry-run gate): "
            f"backends={report.approval_backends_exercised} x{report.approval_pods_per_backend} pods | "
            f"consume_winners={report.approval_consume_winners_total} "
            f"gate_reserved={report.approval_gate_reserved_total} "
            f"burned={report.approval_burned_total} "
            f"unexpected={report.approval_unexpected_total}"
        )
        print(
            f"  Lease Reclaim Eval (expired-lease race): "
            f"backends={report.reclaim_backends_exercised} x{report.reclaim_pods_per_backend} pods | "
            f"winners={report.reclaim_winners_total} "
            f"conflicts={report.reclaim_conflicts_total} "
            f"stale_rejected={report.reclaim_stale_commits_rejected} "
            f"unexpected={report.reclaim_unexpected_total}"
        )
        print(
            f"  Rollback Claim Eval (coordinator fencing): "
            f"backends={report.rollback_backends_exercised} x{report.rollback_pods_per_backend} pods | "
            f"claim_winners={report.rollback_claim_winners_total} "
            f"finalize={report.rollback_finalize_winners_total} "
            f"lost_claims={report.rollback_lost_claims_total} "
            f"unexpected={report.rollback_unexpected_total}"
        )
        print(
            f"  Watermark Eval (export completeness): "
            f"backends={report.watermark_backends_exercised} | "
            f"raw_lost={report.watermark_raw_lost_total} (protocol limit) | "
            f"inflight_exported={report.watermark_inflight_emitted} | "
            f"quiesced_complete={report.watermark_quiesced_complete}"
        )

    if args.check:
        failures: list[str] = []
        if report.crm_completion_rate < 0.95:
            failures.append(f"crm_completion_rate {report.crm_completion_rate} < 0.95")
        if report.token_reduction_pct < 50.0:
            failures.append(f"token_reduction_pct {report.token_reduction_pct} < 50.0")
        if report.retry_reduction_pct < 50.0:
            failures.append(f"retry_reduction_pct {report.retry_reduction_pct} < 50.0")
        if not report.rollback_restored_exact_state:
            failures.append("rollback_restored_exact_state is False")
        if report.gateway_overhead_p95_ms >= 15.0:
            failures.append(f"gateway_overhead_p95_ms {report.gateway_overhead_p95_ms} >= 15.0ms")
        if report.burst_load.error_count != 0 or report.burst_load.unique_executions != 20:
            failures.append(
                f"burst_load errors={report.burst_load.error_count}, uniques={report.burst_load.unique_executions} (expected 20)"
            )
        if not report.recovery_contract_all_recovered:
            failures.append("recovery_contract_all_recovered is False")
        if report.recovery_generic_intent_violations < 1:
            failures.append(
                "recovery_generic_intent_violations < 1 — contract-vs-generic "
                "correctness delta not demonstrated"
            )
        if not report.heal_all_correct:
            failures.append(
                "heal-detection eval mismatched ground truth — "
                f"fp={report.heal_false_positives} fn={report.heal_false_negatives}"
            )
        if not report.audit_all_correct:
            failures.append(
                "audit-integrity eval failed — "
                f"detected {report.audit_detected_total}/{report.audit_tampered_total} "
                f"false_rejects={report.audit_false_rejects} "
                f"restart={report.audit_restart_persistence}"
            )
        if not report.redact_all_clean:
            failures.append(
                "redaction eval leaked secrets — "
                f"leaked_values={report.redact_leaks_total} "
                f"clean {report.redact_clean_surfaces}/{report.redact_surfaces_checked} surfaces"
            )
        if not report.selfhost_all_correct:
            failures.append(
                "self-host posture eval failed — "
                f"added_modules={report.selfhost_added_modules} "
                f"socket_attempts={report.selfhost_socket_attempts} "
                f"cold_import={report.selfhost_cold_import_ms:.1f}ms "
                f"wire_fields_missing={report.selfhost_wire_fields_missing}"
            )
        if not report.contention_all_correct or report.contention_backends_exercised < 2:
            failures.append(
                "contention eval failed — "
                f"backends={report.contention_backends_exercised} "
                f"winners={report.contention_winners_total} "
                f"unexpected={report.contention_unexpected_total}"
            )
        if not report.approval_all_correct or report.approval_backends_exercised < 2:
            failures.append(
                "approval-contention eval failed — "
                f"backends={report.approval_backends_exercised} "
                f"consume_winners={report.approval_consume_winners_total} "
                f"burned={report.approval_burned_total} "
                f"unexpected={report.approval_unexpected_total}"
            )
        if not report.reclaim_all_correct or report.reclaim_backends_exercised < 2:
            failures.append(
                "lease-reclaim eval failed — "
                f"backends={report.reclaim_backends_exercised} "
                f"winners={report.reclaim_winners_total} "
                f"stale_rejected={report.reclaim_stale_commits_rejected} "
                f"unexpected={report.reclaim_unexpected_total}"
            )
        if not report.rollback_all_correct or report.rollback_backends_exercised < 2:
            failures.append(
                "rollback-claim eval failed — "
                f"backends={report.rollback_backends_exercised} "
                f"claim_winners={report.rollback_claim_winners_total} "
                f"lost_claims={report.rollback_lost_claims_total} "
                f"unexpected={report.rollback_unexpected_total}"
            )
        if not report.watermark_all_correct or report.watermark_backends_exercised < 2:
            failures.append(
                "watermark/export eval failed — "
                f"backends={report.watermark_backends_exercised} "
                f"inflight_exported={report.watermark_inflight_emitted} "
                f"quiesced={report.watermark_quiesced_complete}"
            )
        if failures:
            sys.stderr.write("BENCHMARK SLO CHECK FAILED:\n  - " + "\n  - ".join(failures) + "\n")
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
