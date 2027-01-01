"""Governance and rollback HTTP endpoints extracted from sdk.py (T9 routes/ package).

Each function takes the AgentNativeSDK instance as its first parameter; sdk.mount()
binds it via functools.partial. These are package-internal — not part of the public API.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from fastapi import Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse
from pydantic import BaseModel, ConfigDict
from starlette.concurrency import iterate_in_threadpool
from starlette.responses import Response, StreamingResponse

from agent_native_sdk.console import (
    build_approvals_payload,
    build_records_payload,
    parse_records_limit,
    parse_records_since_seq,
    render_console_html,
)
from agent_native_sdk.errors import apply_error_contract
from agent_native_sdk.manifest import (
    EXPORT_SCHEMA_VERSION,
    ManifestError,
    ManifestVersion,
    find_export_manifest,
)
from agent_native_sdk.models import AgentErrorResponse, MCPHealthResponse
from agent_native_sdk.routes.helpers import (
    _attach_optional_rate_headers,
    _build_console_disabled_error,
    _build_payload_too_large_error,
    _build_rate_limit_error,
    _resolve_metrics_org,
    _resolve_rpc_rate_org,
    _rollback_http_response,
    extract_request_transaction_id,
)
from agent_native_sdk.rpc import handle_mcp_rpc
from agent_native_sdk.security import (
    RateLimitDecision,
    apply_rate_limit_headers,
    apply_security_headers,
)

if TYPE_CHECKING:
    from agent_native_sdk.sdk import AgentNativeSDK

    AnyRequest = Request[Any]
else:
    AnyRequest = Request


async def health_endpoint(sdk: AgentNativeSDK) -> Response:
    sdk.refresh_routes()
    healthy = await sdk._store_await("ping")
    payload = MCPHealthResponse(
        status="ok" if healthy else "degraded",
        app_name=sdk.app_name,
        app_version=sdk.app_version,
        mode=sdk.mode,
        store_backend=type(sdk.store).__name__,
        store_healthy=healthy,
        registered_actions=len(sdk._actions),
        uptime_seconds=round(max(0.0, time.monotonic() - sdk._started_mono), 3),
    )
    code = 200 if healthy else 503
    return apply_security_headers(JSONResponse(status_code=code, content=payload.model_dump()))


async def llms_txt_endpoint(sdk: AgentNativeSDK) -> Response:
    sdk.refresh_routes()
    return apply_security_headers(PlainTextResponse(content=sdk.generate_llms_txt()))


async def mcp_tools_endpoint(sdk: AgentNativeSDK) -> Response:
    sdk.refresh_routes()
    manifest = sdk.generate_mcp_manifest()
    return apply_security_headers(JSONResponse(status_code=200, content=manifest.model_dump()))


async def diagnostics_endpoint(sdk: AgentNativeSDK, request: AnyRequest) -> Response:
    org_id = sdk._auth_org(request)
    diagnostics = sdk.telemetry.get_diagnostics(org_id)
    diagnostics.actions_by_reversibility = sdk._reversibility_coverage()
    if sdk.rate_limiter is not None:
        diagnostics.rate_limit_per_minute = round(sdk.rate_limiter.rps * 60.0, 3)
        diagnostics.rate_limit_burst = sdk.rate_limiter.burst
        diagnostics.burst_tokens_remaining = round(sdk.rate_limiter.peek(org_id), 3)
    return apply_security_headers(JSONResponse(status_code=200, content=diagnostics.model_dump()))


def _egress_metrics_lines(sdk: AgentNativeSDK) -> list[str]:
    """Prometheus gauge/counter lines for the egress outbox sidecar (EXP-A / T8)."""
    queue = sdk.egress_queue
    if queue is None:
        return []
    stats = queue.stats()
    return [
        "# HELP agent_egress_buffer_depth Unflushed egress outbox events.",
        "# TYPE agent_egress_buffer_depth gauge",
        f"agent_egress_buffer_depth {stats['depth']}",
        "# HELP agent_egress_flushed_total Egress events acked by flushers.",
        "# TYPE agent_egress_flushed_total counter",
        f"agent_egress_flushed_total {stats['flushed_total']}",
        "# HELP agent_egress_dropped_total Record events dropped at capacity (gap-marked).",
        "# TYPE agent_egress_dropped_total counter",
        f"agent_egress_dropped_total {stats['dropped_total']}",
        "# HELP agent_egress_append_lost_total Sidecar append failures (best-effort).",
        "# TYPE agent_egress_append_lost_total counter",
        f"agent_egress_append_lost_total {stats['append_lost_total']}",
    ]


async def metrics_endpoint(sdk: AgentNativeSDK, request: AnyRequest) -> Response:
    org_id = _resolve_metrics_org(request, sdk.api_keys, sdk.jwt_verifier)
    body = sdk.telemetry.render_prometheus_metrics(org_id=org_id)
    egress_lines = _egress_metrics_lines(sdk)
    if egress_lines:
        body += "\n".join(egress_lines) + "\n"
    resp = PlainTextResponse(content=body, media_type="text/plain; version=0.0.4; charset=utf-8")
    return apply_security_headers(resp)


async def records_endpoint(sdk: AgentNativeSDK, request: AnyRequest) -> Response:
    org_id = sdk._auth_org(request)
    limit = parse_records_limit(request.query_params.get("limit"))
    since_seq = parse_records_since_seq(request.query_params.get("since_seq"))
    payload = build_records_payload(sdk.store, org_id, limit=limit, since_seq=since_seq)
    return apply_security_headers(JSONResponse(status_code=200, content=payload))


async def approvals_endpoint(sdk: AgentNativeSDK, request: AnyRequest) -> Response:
    org_id = sdk._auth_org(request)
    payload = build_approvals_payload(sdk.store, org_id)
    return apply_security_headers(JSONResponse(status_code=200, content=payload))


async def console_endpoint(sdk: AgentNativeSDK) -> Response:
    if not sdk.enable_console:
        err = _build_console_disabled_error()
        apply_error_contract(err, 404)
        return apply_security_headers(JSONResponse(status_code=404, content=err.model_dump()))
    sdk.refresh_routes()
    return apply_security_headers(HTMLResponse(content=render_console_html(sdk)), is_html_console=True)


def _rpc_rate_limit(
    sdk: AgentNativeSDK,
    request: AnyRequest,
    org_id: str,
    raw_bytes: bytes,
) -> tuple[RateLimitDecision | None, Response | None]:
    if sdk.rate_limiter is None:
        return None, None
    has_auth = sdk.api_keys is not None or sdk.jwt_verifier is not None
    eff_org = _resolve_rpc_rate_org(request, org_id, raw_bytes, has_auth)
    decision = sdk.rate_limiter.check(eff_org)
    if decision.allowed:
        return decision, None
    err = _build_rate_limit_error(None, decision)
    apply_error_contract(
        err,
        429,
        retry_after_seconds=int(decision.retry_after_seconds),
        transaction_id=extract_request_transaction_id(request),
    )
    resp = apply_rate_limit_headers(JSONResponse(status_code=429, content=err.model_dump()), decision)
    return decision, apply_security_headers(resp)


async def mcp_rpc_endpoint(sdk: AgentNativeSDK, request: AnyRequest) -> Response:
    org_id = sdk._auth_org(request)
    raw_bytes = await request.body()
    if len(raw_bytes) > sdk.max_body_bytes:
        err = _build_payload_too_large_error(None, len(raw_bytes), sdk.max_body_bytes)
        apply_error_contract(err, 413, transaction_id=extract_request_transaction_id(request))
        return apply_security_headers(JSONResponse(status_code=413, content=err.model_dump()))
    decision, rl_err = _rpc_rate_limit(sdk, request, org_id, raw_bytes)
    if rl_err is not None:
        return rl_err
    resp = await handle_mcp_rpc(sdk, request)
    return apply_security_headers(_attach_optional_rate_headers(resp, decision))


async def preview_rollback_by_key_endpoint(sdk: AgentNativeSDK, idempotency_key: str, request: AnyRequest) -> Response:
    org_id = sdk._auth_org(request)
    preview = await sdk.preview_rollback(idempotency_key, org_id=org_id)
    return apply_security_headers(JSONResponse(status_code=200, content=preview.model_dump()))


async def rollback_by_key_endpoint(sdk: AgentNativeSDK, idempotency_key: str, request: AnyRequest) -> Response:
    org_id = sdk._auth_org(request)
    result = await sdk.rollback(idempotency_key, org_id=org_id)
    return apply_security_headers(_rollback_http_response(result))


async def preview_transaction_rollback_endpoint(
    sdk: AgentNativeSDK, transaction_id: str, request: AnyRequest
) -> Response:
    org_id = sdk._auth_org(request)
    preview = await sdk.preview_transaction_rollback(transaction_id, org_id=org_id)
    return apply_security_headers(JSONResponse(status_code=200, content=preview.model_dump()))


async def rollback_transaction_endpoint(sdk: AgentNativeSDK, transaction_id: str, request: AnyRequest) -> Response:
    org_id = sdk._auth_org(request)
    result = await sdk.rollback_transaction(transaction_id, org_id=org_id)
    return apply_security_headers(_rollback_http_response(result))


async def rollback_all_endpoint(sdk: AgentNativeSDK, request: AnyRequest) -> Response:
    org_id = sdk._auth_org(request)
    result = await sdk.rollback_all(org_id=org_id)
    return apply_security_headers(_rollback_http_response(result))


# ---------------------------------------------------------------------------
# EXP-E (D7/D11): versioned tool manifests + audit export
# ---------------------------------------------------------------------------


class _ManifestPublishBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: str
    spec: dict[str, Any] | None = None


class _ManifestRollbackBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: str


def _actor_from_claims(claims: dict[str, Any] | None) -> str:
    if claims is not None and isinstance(claims.get("sub"), str):
        return str(claims["sub"])
    return "api-key"


def _version_summary(mv: ManifestVersion) -> dict[str, Any]:
    return {
        "version": mv.version,
        "state": mv.state,
        "actor": mv.actor,
        "created_at": mv.created_at,
        "published_at": mv.published_at,
        "superseded_at": mv.superseded_at,
    }


def _manifest_error_response(exc: ManifestError) -> Response:
    retryable = exc.status_code in (409, 429)
    err = AgentErrorResponse(
        error_code=exc.error_code,
        message=str(exc),
        recovery_suggestion="Inspect the manifest version list or adjust the export range, then retry.",
        fix="Use a unique semver version for publish, an existing version for rollback, and a bounded from_seq/to_seq range for export.",
        retryable=retryable,
        side_effects="none",
    )
    apply_error_contract(err, exc.status_code)
    return apply_security_headers(JSONResponse(status_code=exc.status_code, content=err.model_dump()))


def _manifest_call(fn: Callable[[], Response]) -> Response:
    try:
        return fn()
    except ManifestError as exc:
        return _manifest_error_response(exc)


async def manifest_get_endpoint(sdk: AgentNativeSDK, name: str, request: AnyRequest) -> Response:
    org_id = sdk._auth_org(request)

    def _build() -> Response:
        versions = sdk.manifest_registry.list_versions(org_id, name)
        current = sdk.manifest_registry.current(org_id, name)
        return JSONResponse(
            status_code=200,
            content={
                "org_id": org_id,
                "name": name,
                "current": _version_summary(current) if current is not None else None,
                "versions": [_version_summary(mv) for mv in versions],
            },
        )

    return apply_security_headers(_manifest_call(_build))


async def manifest_version_endpoint(
    sdk: AgentNativeSDK, name: str, version: str, request: AnyRequest
) -> Response:
    org_id = sdk._auth_org(request)

    def _build() -> Response:
        mv = sdk.manifest_registry.get_version(org_id, name, version)
        if mv is None:
            raise ManifestError(
                f"Manifest {name!r} has no version {version!r}.",
                error_code="MANIFEST_VERSION_NOT_FOUND",
                status_code=404,
            )
        return JSONResponse(
            status_code=200,
            content={
                "org_id": org_id,
                "name": mv.name,
                "schema_version": "agent-sdk-manifest/1",
                "spec": mv.spec,
                **_version_summary(mv),
            },
        )

    return apply_security_headers(_manifest_call(_build))


async def manifest_diff_endpoint(sdk: AgentNativeSDK, name: str, request: AnyRequest) -> Response:
    org_id = sdk._auth_org(request)
    base = request.query_params.get("base")
    target = request.query_params.get("target")
    if not base or not target:
        err = AgentErrorResponse(
            error_code="MANIFEST_DIFF_PARAMS_INVALID",
            message="Manifest diff requires 'base' and 'target' version query params.",
            recovery_suggestion="Call GET /mcp/manifests/{name}/diff?base=<semver>&target=<semver>.",
            fix="Supply both base and target semver versions.",
            retryable=False,
            side_effects="none",
        )
        apply_error_contract(err, 400)
        return apply_security_headers(JSONResponse(status_code=400, content=err.model_dump()))

    def _build() -> Response:
        diff = sdk.manifest_registry.diff(org_id, name, base_version=base, target_version=target)
        return JSONResponse(status_code=200, content={"org_id": org_id, "name": name, "base": base, "target": target, "diff": diff})

    return apply_security_headers(_manifest_call(_build))


async def manifest_publish_endpoint(sdk: AgentNativeSDK, name: str, request: AnyRequest) -> Response:
    org_id, claims = sdk._auth_claims(request)
    try:
        body = _ManifestPublishBody.model_validate(await request.json())
    except Exception:
        err = AgentErrorResponse(
            error_code="SCHEMA_VALIDATION_FAILED",
            message="Manifest publish body must be JSON with a semver 'version' and optional 'spec' object.",
            recovery_suggestion="POST {\"version\": \"1.2.3\", \"spec\": {...}} or omit spec to snapshot current tools.",
            fix="Provide a valid semver version string.",
            retryable=False,
            side_effects="none",
        )
        apply_error_contract(err, 422)
        return apply_security_headers(JSONResponse(status_code=422, content=err.model_dump()))

    def _build() -> Response:
        mv = sdk.manifest_registry.publish(
            org_id=org_id,
            name=name,
            version=body.version,
            spec=body.spec,
            actor=_actor_from_claims(claims),
        )
        return JSONResponse(status_code=201, content={"org_id": org_id, "name": mv.name, **_version_summary(mv)})

    return apply_security_headers(_manifest_call(_build))


async def manifest_rollback_endpoint(sdk: AgentNativeSDK, name: str, request: AnyRequest) -> Response:
    org_id, claims = sdk._auth_claims(request)
    try:
        body = _ManifestRollbackBody.model_validate(await request.json())
    except Exception:
        err = AgentErrorResponse(
            error_code="SCHEMA_VALIDATION_FAILED",
            message="Manifest rollback body must be JSON with a semver 'version'.",
            recovery_suggestion="POST {\"version\": \"<existing semver>\"}.",
            fix="Provide the version to restore.",
            retryable=False,
            side_effects="none",
        )
        apply_error_contract(err, 422)
        return apply_security_headers(JSONResponse(status_code=422, content=err.model_dump()))

    def _build() -> Response:
        mv = sdk.manifest_registry.rollback(
            org_id=org_id, name=name, version=body.version, actor=_actor_from_claims(claims)
        )
        return JSONResponse(status_code=200, content={"org_id": org_id, "name": mv.name, **_version_summary(mv)})

    return apply_security_headers(_manifest_call(_build))


def _parse_seq_param(request: AnyRequest, key: str) -> int:
    raw = request.query_params.get(key)
    if raw is None:
        raise ManifestError(
            f"Audit export requires '{key}' query param.",
            error_code="EXPORT_RANGE_INVALID",
            status_code=400,
        )
    try:
        return int(raw)
    except ValueError as exc:
        raise ManifestError(
            f"'{key}' must be an integer sequence number.",
            error_code="EXPORT_RANGE_INVALID",
            status_code=400,
        ) from exc


async def audit_export_endpoint(sdk: AgentNativeSDK, request: AnyRequest) -> Response:
    """Stream an org-scoped JSONL audit export with a SHA-256 checksum manifest.

    The org comes ONLY from request auth — there is deliberately no org query
    param, so a caller cannot export another tenant's records (S-4).

    Single-pass: the exporter hashes each line as it streams and records the
    checksum manifest only if the stream completes, so the manifest can never
    describe bytes the client did not receive. ``X-Export-Count`` and
    ``X-Export-Chain-Sha256`` are therefore not knowable up front — fetch the
    manifest via ``GET /mcp/audit/exports/{export_id}`` after the download.
    """
    org_id, claims = sdk._auth_claims(request)
    actor = _actor_from_claims(claims)
    try:
        seq_lo = _parse_seq_param(request, "from_seq")
        seq_hi = _parse_seq_param(request, "to_seq")
        export_id, lines = sdk.audit_exporter.iter_lines_and_record(
            org_id=org_id, seq_lo=seq_lo, seq_hi=seq_hi, actor=actor
        )
    except ManifestError as exc:
        return _manifest_error_response(exc)

    headers = {
        "X-Export-Id": export_id,
        "X-Export-Schema": EXPORT_SCHEMA_VERSION,
        "Content-Disposition": f'attachment; filename="audit-export-{export_id[:12]}.jsonl"',
    }
    return apply_security_headers(
        StreamingResponse(iterate_in_threadpool(lines), media_type="application/x-ndjson", headers=headers)
    )


async def audit_exports_endpoint(sdk: AgentNativeSDK, request: AnyRequest) -> Response:
    org_id = sdk._auth_org(request)
    events = sdk.manifest_store.list_events(org_id, kind="export", limit=50)
    return apply_security_headers(
        JSONResponse(
            status_code=200,
            content={
                "org_id": org_id,
                "exports": [
                    {
                        "export_id": e.ref_id,
                        "actor": e.actor,
                        "created_at": e.created_at,
                        "count": e.detail.get("count"),
                        "chain_sha256": e.detail.get("chain_sha256"),
                    }
                    for e in events
                ],
            },
        )
    )


async def audit_export_manifest_endpoint(sdk: AgentNativeSDK, export_id: str, request: AnyRequest) -> Response:
    org_id = sdk._auth_org(request)
    manifest = find_export_manifest(sdk.manifest_store, org_id, export_id)
    if manifest is None:
        err = AgentErrorResponse(
            error_code="EXPORT_NOT_FOUND",
            message=f"No audit export {export_id!r} recorded for this org.",
            recovery_suggestion="List recorded exports via GET /mcp/audit/exports.",
            fix="Use a valid export_id from the exports list or X-Export-Id response header.",
            retryable=False,
            side_effects="none",
        )
        apply_error_contract(err, 404)
        return apply_security_headers(JSONResponse(status_code=404, content=err.model_dump()))
    return apply_security_headers(JSONResponse(status_code=200, content=manifest))
