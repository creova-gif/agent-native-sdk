"""Pinned route mount-map contract (D22): all SDK-mounted routes, middleware
order, and the AgentErrorResponse wire envelope. Guards every route+method the
gateway exposes before any refactor moves them."""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from fastapi import FastAPI, Request, Response
from fastapi.testclient import TestClient

from agent_native_sdk import AgentNativeSDK

EXPECTED_SDK_ROUTES: frozenset[tuple[str, str]] = frozenset(
    {
        ("GET", "/llms.txt"),
        ("GET", "/mcp/tools.json"),
        ("GET", "/mcp/health"),
        ("GET", "/mcp/diagnostics"),
        ("GET", "/mcp/metrics"),
        ("GET", "/mcp/records"),
        ("GET", "/mcp/approvals"),
        ("GET", "/mcp/console"),
        # Same-origin brand fonts for the console (name whitelist, no traversal).
        ("GET", "/mcp/fonts/{name}"),
        ("POST", "/mcp/rpc"),
        ("GET", "/mcp/rollback/{idempotency_key}/preview"),
        ("POST", "/mcp/rollback/{idempotency_key}"),
        ("GET", "/mcp/transactions/{transaction_id}/preview-rollback"),
        ("POST", "/mcp/transactions/{transaction_id}/rollback"),
        ("POST", "/mcp/rollback-all"),
        # T7 governance surface: versioned manifests + audit export.
        ("GET", "/mcp/manifests/{name}"),
        ("POST", "/mcp/manifests/{name}"),
        ("GET", "/mcp/manifests/{name}/versions/{version}"),
        ("GET", "/mcp/manifests/{name}/diff"),
        ("POST", "/mcp/manifests/{name}/rollback"),
        ("GET", "/mcp/audit/export"),
        ("GET", "/mcp/audit/exports"),
        ("GET", "/mcp/audit/exports/{export_id}"),
    }
)


def _sdk_route_map(app: FastAPI) -> set[tuple[str, str]]:
    return {
        (method, path)
        for route in app.routes
        for method in getattr(route, "methods", set()) or set()
        if getattr(route, "include_in_schema", True) is False
        and (path := getattr(route, "path", "")).startswith(("/mcp", "/llms.txt"))
    }


def test_mount_registers_exactly_the_23_sdk_routes() -> None:
    app = FastAPI()
    sdk = AgentNativeSDK(app_name="MountMap")
    sdk.mount(app)
    mounted = _sdk_route_map(app)
    missing = EXPECTED_SDK_ROUTES - mounted
    extra = mounted - EXPECTED_SDK_ROUTES
    assert not missing, f"missing SDK routes: {sorted(missing)}"
    assert not extra, f"unexpected SDK routes: {sorted(extra)}"
    sdk.close()


def test_agent_middleware_is_outermost_and_exception_handlers_registered() -> None:
    app = FastAPI()

    async def _host_marker(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        return await call_next(request)

    app.middleware("http")(_host_marker)
    sdk = AgentNativeSDK(app_name="MwOrder")
    sdk.mount(app)

    # Starlette inserts middleware at position 0 (outermost); the SDK's must sit
    # ahead of any host middleware so the error envelope wraps all traffic.
    assert app.user_middleware[0].kwargs["dispatch"] == sdk._agent_native_middleware

    from fastapi.exceptions import RequestValidationError

    from agent_native_sdk.models import AgentActionError

    assert app.exception_handlers[RequestValidationError] == sdk._handle_validation_error
    assert app.exception_handlers[AgentActionError] == sdk._handle_agent_action_error
    sdk.close()


def test_error_envelope_shape_is_stable() -> None:
    app = FastAPI()
    sdk = AgentNativeSDK(app_name="Envelope", api_keys={"tok_a": "org_a"})
    sdk.mount(app)
    client = TestClient(app)

    resp = client.get("/mcp/records")
    assert resp.status_code == 401
    body = resp.json()
    assert set(body.keys()) == {
        "status",
        "error_code",
        "message",
        "action_name",
        "field_hints",
        "retry_example",
        "recovery_suggestion",
        "fix",
        "hint",
        "retryable",
        "retry_after_seconds",
        "side_effects",
        "trace_id",
        "request_id",
        "transaction_id",
    }
    assert body["status"] == "error"
    assert body["error_code"] == "AUTHENTICATION_REQUIRED"
    assert isinstance(body["message"], str) and body["message"]
    assert isinstance(body["field_hints"], list)
    assert isinstance(body["recovery_suggestion"], str) and body["recovery_suggestion"]
    # T0.5 agent-ready contract: every rejection carries fix/hint + recovery class.
    assert body["fix"]
    assert body["hint"]
    assert body["retryable"] is True
    assert body["side_effects"] == "none"
    sdk.close()
