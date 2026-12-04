"""Governance and rollback HTTP endpoints extracted from sdk.py (T9 routes/ package).

Each function takes the AgentNativeSDK instance as its first parameter; sdk.mount()
binds it via functools.partial. These are package-internal — not part of the public API.
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Any

from fastapi import Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse
from starlette.responses import Response

from agent_native_sdk.console import (
    build_approvals_payload,
    build_records_payload,
    parse_records_limit,
    render_console_html,
)
from agent_native_sdk.errors import apply_error_contract
from agent_native_sdk.models import MCPHealthResponse
from agent_native_sdk.routes.helpers import (
    _attach_optional_rate_headers,
    _build_console_disabled_error,
    _build_payload_too_large_error,
    _build_rate_limit_error,
    _resolve_metrics_org,
    _resolve_rpc_rate_org,
    _rollback_http_response,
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
    return apply_security_headers(JSONResponse(status_code=200, content=diagnostics.model_dump()))


async def metrics_endpoint(sdk: AgentNativeSDK, request: AnyRequest) -> Response:
    org_id = _resolve_metrics_org(request, sdk.api_keys, sdk.jwt_verifier)
    body = sdk.telemetry.render_prometheus_metrics(org_id=org_id)
    resp = PlainTextResponse(content=body, media_type="text/plain; version=0.0.4; charset=utf-8")
    return apply_security_headers(resp)


async def records_endpoint(sdk: AgentNativeSDK, request: AnyRequest) -> Response:
    org_id = sdk._auth_org(request)
    limit = parse_records_limit(request.query_params.get("limit"))
    payload = build_records_payload(sdk.store, org_id, limit=limit)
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
    apply_error_contract(err, 429, retry_after_seconds=int(decision.retry_after_seconds))
    resp = apply_rate_limit_headers(JSONResponse(status_code=429, content=err.model_dump()), decision)
    return decision, apply_security_headers(resp)


async def mcp_rpc_endpoint(sdk: AgentNativeSDK, request: AnyRequest) -> Response:
    org_id = sdk._auth_org(request)
    raw_bytes = await request.body()
    if len(raw_bytes) > sdk.max_body_bytes:
        err = _build_payload_too_large_error(None, len(raw_bytes), sdk.max_body_bytes)
        apply_error_contract(err, 413)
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
