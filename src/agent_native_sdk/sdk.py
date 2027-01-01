"""Core FastAPI Agent-Native SDK gateway, middleware, and LIFO rollback orchestrator.

Middleware Pipeline:
  1. Route Match (O(1) Static / Converter Regex)  ->  2. UTF-8 Dict & Pydantic/TypeAdapter Check
  3. URL path_params Precedence + Fingerprint     ->  4. X-Dry-Run Preview (Saves TTL Approval)
  5. Read-Only Pass-Through | Mutating Lock+Lease ->  6. Replay / 428 / Snapshot / Commit + Telemetry
"""

from __future__ import annotations

import asyncio
import inspect
import re
import threading
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import timedelta
from functools import partial
from typing import TYPE_CHECKING, Any, cast

import httpx
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, PlainTextResponse
from fastapi.routing import APIRoute
from starlette.responses import Response

from agent_native_sdk.console import console_font_response
from agent_native_sdk.decorators import get_action_spec
from agent_native_sdk.diff import build_rollback_preview
from agent_native_sdk.egress import EgressQueue
from agent_native_sdk.errors import (
    apply_error_contract,
    build_action_error_response,
    build_validation_error_response,
)
from agent_native_sdk.jwt_auth import JWTVerifier
from agent_native_sdk.manifest import (
    AuditExporter,
    InMemoryManifestStore,
    ManifestRegistry,
    ManifestStore,
)
from agent_native_sdk.models import (
    ActionSpec,
    AgentActionError,
    AgentErrorResponse,
    DryRunPreview,
    MCPDiagnosticsResponse,
    MCPHealthResponse,
    MCPToolsManifest,
    RollbackPreview,
    RollbackResult,
    RollbackStepError,
    normalize_org_id,
)
from agent_native_sdk.openapi import import_openapi_routes as _import_openapi_routes
from agent_native_sdk.openapi import inspect_api_route
from agent_native_sdk.routes.endpoints import (
    approvals_endpoint,
    audit_export_endpoint,
    audit_export_manifest_endpoint,
    audit_exports_endpoint,
    console_endpoint,
    diagnostics_endpoint,
    health_endpoint,
    llms_txt_endpoint,
    manifest_diff_endpoint,
    manifest_get_endpoint,
    manifest_publish_endpoint,
    manifest_rollback_endpoint,
    manifest_version_endpoint,
    mcp_rpc_endpoint,
    mcp_tools_endpoint,
    metrics_endpoint,
    preview_rollback_by_key_endpoint,
    preview_transaction_rollback_endpoint,
    records_endpoint,
    rollback_all_endpoint,
    rollback_by_key_endpoint,
    rollback_transaction_endpoint,
)
from agent_native_sdk.routes.helpers import (
    _RAW_PATH_TOKEN_RE,
    _ActionContext,
    _attach_optional_rate_headers,
    _build_action_timeout_error,
    _build_default_preview,
    _build_internal_error,
    _build_live_buffered_response,
    _build_mcp_tool_definition,
    _build_payload_too_large_error,
    _build_rate_limit_error,
    _build_replay_http_response,
    _clean_media_type,
    _clean_optional_header,
    _close_rpc_client_sync,
    _coerce_duration_seconds,
    _copy_api_keys,
    _decode_response_body_for_store,
    _extract_actor_claims,
    _extract_preserved_headers,
    _extract_replay_headers,
    _extract_slash_params,
    _format_action_markdown,
    _hold_keyed_lock,
    _is_truthy_header,
    _maybe_apply_gateway_headers,
    _maybe_await,
    _parse_json_object_body,
    _preview_from_dict,
    _read_response_bytes,
    _replace_path_token,
    _reservation_conflict_response,
    _resolve_rate_limiter,
    _resolve_store,
    _try_parse_raw_dict,
    _validate_action_timeout,
    _validate_request_inputs,
    extract_request_transaction_id,
)
from agent_native_sdk.security import (
    GatewayMode,
    RateLimitDecision,
    TenantRateLimiter,
    apply_rate_limit_headers,
    apply_security_headers,
    authenticate_request_claims,
    authenticate_request_org,
    redact_sensitive_data,
    redact_sensitive_text,
    resolve_gateway_mode,
)
from agent_native_sdk.store import (
    IdempotencyStore,
    ReservationOutcome,
    StoredIdempotencyRecord,
    compute_request_fingerprint,
)
from agent_native_sdk.telemetry import AgentTelemetry, extract_trace_id

if TYPE_CHECKING:
    AnyRequest = Request[Any]
else:
    AnyRequest = Request


class AgentNativeSDK:
    """Drop-in SDK converting a FastAPI application into a multi-tenant Agent-First interface."""

    def __init__(
        self,
        app: FastAPI | None = None,
        *,
        app_name: str = "SaaS Agent API",
        app_version: str = "0.4.0",
        base_url: str = "http://localhost:8000",
        description: str = (
            "Agent-First API surface with /llms.txt, MCP tools, X-Dry-Run previews, "
            "idempotency, and compensating rollbacks."
        ),
        db_path: str = ":memory:",
        store: IdempotencyStore | None = None,
        manifest_store: ManifestStore | None = None,
        enable_global_rollback: bool = False,
        dry_run_ttl_seconds: float | str | timedelta = 900.0,
        in_flight_ttl_seconds: float | str | timedelta = 60.0,
        api_keys: dict[str, str] | None = None,
        jwt_verifier: JWTVerifier | None = None,
        action_timeout_seconds: float | str | timedelta | None = None,
        max_body_bytes: int = 1_048_576,
        mode: GatewayMode | None = None,
        enable_console: bool = True,
        rate_limit_rps: float | None = None,
        rate_limit_burst: int | None = None,
        delegation_policy: Callable[[dict[str, Any], ActionSpec], bool] | None = None,
        rollback_claim_ttl_seconds: float | str | timedelta = 300.0,
        egress_db_path: str | None = None,
        egress_max_pending: int = 50_000,
        cluster_id: str = "default",
        audit_signing_key: str | None = None,
    ) -> None:
        self.app_name = app_name
        self.app_version = app_version
        self.base_url = base_url.rstrip("/")
        self.description = description
        self.enable_global_rollback = enable_global_rollback
        self.dry_run_ttl_seconds = _coerce_duration_seconds(dry_run_ttl_seconds, field="dry_run_ttl_seconds")
        self.in_flight_ttl_seconds = _coerce_duration_seconds(in_flight_ttl_seconds, field="in_flight_ttl_seconds")
        self.api_keys = _copy_api_keys(api_keys)
        self.jwt_verifier = jwt_verifier
        self.action_timeout_seconds = _validate_action_timeout(action_timeout_seconds)
        self._started_mono = time.monotonic()
        self.max_body_bytes = max_body_bytes
        self.mode: GatewayMode = resolve_gateway_mode(mode)
        self.enable_console = enable_console
        self.rate_limiter: TenantRateLimiter | None = _resolve_rate_limiter(rate_limit_rps, rate_limit_burst)
        self._action_rate_limiters: dict[str, TenantRateLimiter] = {}
        self._action_limiter_lock = threading.Lock()
        self.delegation_policy = delegation_policy
        self.rollback_claim_ttl_seconds = _coerce_duration_seconds(
            rollback_claim_ttl_seconds, field="rollback_claim_ttl_seconds"
        )
        self.store: IdempotencyStore = _resolve_store(
            store, db_path, self.dry_run_ttl_seconds, self.in_flight_ttl_seconds
        )
        self.manifest_store: ManifestStore = (
            manifest_store if manifest_store is not None else InMemoryManifestStore()
        )
        self.manifest_registry = ManifestRegistry(
            self.manifest_store,
            spec_provider=lambda: self.generate_mcp_manifest().model_dump(),
        )
        self.audit_exporter = AuditExporter(
            record_store=self.store,
            manifest_store=self.manifest_store,
            signing_key=audit_signing_key,
        )
        self.egress_queue: EgressQueue | None = None
        if egress_db_path is not None:
            try:
                self.egress_queue = EgressQueue(
                    egress_db_path,
                    max_pending=egress_max_pending,
                    cluster_id=cluster_id,
                )
            except Exception:
                # Egress is best-effort by contract — an unusable sidecar path
                # degrades to "no egress" rather than failing gateway startup.
                self.egress_queue = None
        self.telemetry = AgentTelemetry()
        self._actions: dict[str, ActionSpec] = {}
        self._static_routes: dict[tuple[str, str], ActionSpec] = {}
        self._param_routes: dict[str, list[tuple[re.Pattern[str], ActionSpec]]] = {}
        self._imported_specs: list[tuple[APIRoute, ActionSpec]] = []
        self._cached_route_count: int = -1
        self._routes_cache_valid: bool = False
        self._exec_locks: dict[tuple[str, str], tuple[asyncio.Lock, int]] = {}
        self._rollback_locks: dict[str, tuple[asyncio.Lock, int]] = {}
        self._rpc_client: httpx.AsyncClient | None = None
        self.app: FastAPI | None = None
        if app is not None:
            self.mount(app)

    @property
    def imported_specs(self) -> list[tuple[APIRoute, ActionSpec]]:
        return list(self._imported_specs)

    def get_action(self, name: str) -> ActionSpec | None:
        """Look up a registered ActionSpec by tool/action name."""
        return self._actions.get(name)

    def register_imported_route(self, route: APIRoute, spec: ActionSpec) -> None:
        """Persist an OpenAPI-imported route specification across route cache refreshes."""
        self._imported_specs.append((route, spec))
        self._routes_cache_valid = False

    def get_rpc_client(self) -> httpx.AsyncClient:
        """Return the shared in-process ASGITransport AsyncClient for POST /mcp/rpc."""
        if self.app is None:
            raise RuntimeError("FastAPI app is not mounted on AgentNativeSDK.")
        if self._rpc_client is None or self._rpc_client.is_closed:
            transport = httpx.ASGITransport(app=self.app, raise_app_exceptions=False)
            self._rpc_client = httpx.AsyncClient(transport=transport, base_url="http://agent-rpc.internal")
        return self._rpc_client

    async def aclose(self) -> None:
        """Asynchronously close the shared RPC client and underlying store."""
        if self._rpc_client is not None and not self._rpc_client.is_closed:
            await self._rpc_client.aclose()
        self._rpc_client = None
        aclose_fn = getattr(self.store, "aclose", None)
        if aclose_fn is not None:
            maybe = aclose_fn()
            if inspect.isawaitable(maybe):
                await maybe
        else:
            self.store.close()
        self.manifest_store.close()
        if self.egress_queue is not None:
            self.egress_queue.close()

    def close(self) -> None:
        """Synchronously close the shared RPC client and underlying stores."""
        _close_rpc_client_sync(self._rpc_client)
        self._rpc_client = None
        self.store.close()
        self.manifest_store.close()
        if self.egress_queue is not None:
            self.egress_queue.close()

    async def _store_await(self, method: str, /, *args: Any, **kwargs: Any) -> Any:
        """Await a store call, preferring the async ``.aio`` face when configured.

        ``ExecutorBackedAsyncStore`` exposes an ``aio`` attribute implementing
        ``AsyncIdempotencyStore``; plain synchronous stores are called
        directly. Awaitable results are awaited, plain values returned — so
        this seam works identically for sync stores, dual-face wrappers, and
        native async stores.
        """
        store = self.store
        aio = getattr(store, "aio", None)
        target = aio if aio is not None else store
        result = getattr(target, method)(*args, **kwargs)
        if inspect.isawaitable(result):
            return await result
        return result

    # -- egress outbox (EXP-A / T8) -----------------------------------------
    # Every append is best-effort: the sidecar must never block or fail the
    # request path. PENDING is written before the store commit, COMMIT_CONFIRMED
    # after success, ABORTED on failure — the plane quarantines PENDING rows
    # until the marker arrives or its bounded timeout elapses.

    def _egress_event_payload(
        self, ctx: _ActionContext, request: AnyRequest, fingerprint: str | None = None
    ) -> dict[str, Any]:
        payload = {
            "action_name": ctx.spec.name,
            "method": request.method,
            "path": request.url.path,
            "transaction_id": ctx.transaction_id,
            "actor_sub": ctx.actor_sub,
            "actor_act": ctx.actor_act,
            "trace_id": ctx.trace_id,
            # §5.2 — the plane renders class + confidence per record and
            # coverage-by-class rollups from these, never a flat %.
            "reversibility": ctx.spec.reversibility,
            "rollback_confidence": ctx.spec.rollback_confidence,
        }
        if fingerprint is not None:
            # Correlates this record back to the dry-run approval that gated it —
            # the plane's approvals view marks the grant consumed by this match.
            payload["request_fingerprint"] = fingerprint
        return payload

    async def _egress_begin_commit(
        self, ctx: _ActionContext, request: AnyRequest, fingerprint: str | None = None
    ) -> str | None:
        queue = self.egress_queue
        if queue is None or ctx.idempotency_key is None:
            return None
        try:
            return await asyncio.to_thread(
                queue.append_record_pending,
                org_id=ctx.org_id,
                idempotency_key=ctx.idempotency_key,
                payload=self._egress_event_payload(ctx, request, fingerprint),
            )
        except Exception:
            return None

    async def _egress_approval_granted(
        self, ctx: _ActionContext, request: AnyRequest, fingerprint: str, expires_at: float
    ) -> None:
        """Best-effort ``approval.granted`` sidecar emit after the approval row
        lands — same never-blocks-the-request contract as record egress."""
        queue = self.egress_queue
        if queue is None:
            return
        try:
            payload = self._egress_event_payload(ctx, request, fingerprint)
            payload["expires_at"] = expires_at
            await asyncio.to_thread(
                queue.append_approval_granted, org_id=ctx.org_id, payload=payload
            )
        except Exception:
            return

    async def _egress_record_seq(self, ctx: _ActionContext) -> int | None:
        if ctx.idempotency_key is None:
            return None
        try:
            record = await self._store_await("get", ctx.idempotency_key, org_id=ctx.org_id)
        except Exception:
            return None
        seq = getattr(record, "record_seq", None)
        return int(seq) if seq is not None else None

    async def _egress_settle_commit(
        self, event_uuid: str | None, ctx: _ActionContext, *, committed: bool
    ) -> None:
        queue = self.egress_queue
        if queue is None or event_uuid is None:
            return
        try:
            if committed:
                seq = await self._egress_record_seq(ctx)
                await asyncio.to_thread(queue.confirm_commit, event_uuid, record_seq=seq)
            else:
                await asyncio.to_thread(queue.abort_event, event_uuid)
        except Exception:
            return

    def _reconcile_egress_pending(self) -> None:
        """Resolve crash-orphaned PENDING rows against the record store at mount."""
        queue = self.egress_queue
        if queue is None:
            return

        def _lookup(org_id: str, idempotency_key: str) -> Any:
            return self.store.get(idempotency_key, org_id=org_id)

        try:
            queue.reconcile_pending(_lookup, min_age_seconds=30.0)
        except Exception:
            return

    def mount(self, app: FastAPI) -> None:
        """Attach middleware, exception handlers, and /llms.txt + /mcp/* endpoints to FastAPI."""
        self.app = app
        self._routes_cache_valid = False
        self.refresh_routes()
        app.add_exception_handler(RequestValidationError, self._handle_validation_error)
        app.add_exception_handler(AgentActionError, self._handle_agent_action_error)
        app.middleware("http")(self._agent_native_middleware)
        app.add_api_route(
            "/llms.txt",
            self._get_llms_txt_endpoint,
            methods=["GET"],
            response_class=PlainTextResponse,
            include_in_schema=False,
        )
        app.add_api_route(
            "/mcp/tools.json",
            self._get_mcp_tools_endpoint,
            methods=["GET"],
            response_model=MCPToolsManifest,
            include_in_schema=False,
        )
        app.add_api_route(
            "/mcp/health",
            self._get_health_endpoint,
            methods=["GET"],
            response_model=MCPHealthResponse,
            include_in_schema=False,
        )
        app.add_api_route(
            "/mcp/diagnostics",
            self._get_diagnostics_endpoint,
            methods=["GET"],
            response_model=MCPDiagnosticsResponse,
            include_in_schema=False,
        )
        app.add_api_route(
            "/mcp/metrics",
            self._get_metrics_endpoint,
            methods=["GET"],
            response_class=PlainTextResponse,
            include_in_schema=False,
        )
        app.add_api_route(
            "/mcp/records",
            self._get_records_endpoint,
            methods=["GET"],
            include_in_schema=False,
        )
        app.add_api_route(
            "/mcp/approvals",
            self._get_approvals_endpoint,
            methods=["GET"],
            include_in_schema=False,
        )
        app.add_api_route(
            "/mcp/console",
            self._get_console_endpoint,
            methods=["GET"],
            include_in_schema=False,
        )
        app.add_api_route(
            "/mcp/fonts/{name}",
            self._get_console_font_endpoint,
            methods=["GET"],
            include_in_schema=False,
        )
        app.add_api_route(
            "/mcp/rpc",
            self._post_mcp_rpc_endpoint,
            methods=["POST"],
            include_in_schema=False,
        )
        app.add_api_route(
            "/mcp/rollback/{idempotency_key}/preview",
            self._preview_rollback_by_key_endpoint,
            methods=["GET"],
            response_model=RollbackPreview,
            include_in_schema=False,
        )
        app.add_api_route(
            "/mcp/rollback/{idempotency_key}",
            self._rollback_by_key_endpoint,
            methods=["POST"],
            response_model=RollbackResult,
            include_in_schema=False,
        )
        app.add_api_route(
            "/mcp/transactions/{transaction_id}/preview-rollback",
            self._preview_transaction_rollback_endpoint,
            methods=["GET"],
            response_model=RollbackPreview,
            include_in_schema=False,
        )
        app.add_api_route(
            "/mcp/transactions/{transaction_id}/rollback",
            self._rollback_transaction_endpoint,
            methods=["POST"],
            response_model=RollbackResult,
            include_in_schema=False,
        )
        app.add_api_route(
            "/mcp/rollback-all",
            self._rollback_all_endpoint,
            methods=["POST"],
            response_model=RollbackResult,
            include_in_schema=False,
        )
        app.add_api_route(
            "/mcp/manifests/{name}",
            self._manifest_get_endpoint,
            methods=["GET"],
            include_in_schema=False,
        )
        app.add_api_route(
            "/mcp/manifests/{name}/versions/{version}",
            self._manifest_version_endpoint,
            methods=["GET"],
            include_in_schema=False,
        )
        app.add_api_route(
            "/mcp/manifests/{name}/diff",
            self._manifest_diff_endpoint,
            methods=["GET"],
            include_in_schema=False,
        )
        app.add_api_route(
            "/mcp/manifests/{name}",
            self._manifest_publish_endpoint,
            methods=["POST"],
            include_in_schema=False,
        )
        app.add_api_route(
            "/mcp/manifests/{name}/rollback",
            self._manifest_rollback_endpoint,
            methods=["POST"],
            include_in_schema=False,
        )
        app.add_api_route(
            "/mcp/audit/export",
            self._audit_export_endpoint,
            methods=["GET"],
            include_in_schema=False,
        )
        app.add_api_route(
            "/mcp/audit/exports",
            self._audit_exports_endpoint,
            methods=["GET"],
            include_in_schema=False,
        )
        app.add_api_route(
            "/mcp/audit/exports/{export_id}",
            self._audit_export_manifest_endpoint,
            methods=["GET"],
            include_in_schema=False,
        )
        self._routes_cache_valid = False
        self._reconcile_egress_pending()

    def _lookup_request_spec(self, request: AnyRequest) -> ActionSpec | None:
        cached = getattr(request.state, "matched_action", None)
        if cached is not None:
            return cast(ActionSpec, cached[0])
        matched = self._match_action(request.method, request.url.path)
        return matched[0] if matched is not None else None

    async def _handle_validation_error(self, request: AnyRequest, exc: Exception) -> Response:
        spec = self._lookup_request_spec(request)
        raw_body: dict[str, Any] | None = getattr(request.state, "agent_raw_body", None)
        errors = [dict(e) for e in exc.errors()] if isinstance(exc, RequestValidationError) else []
        err_resp = build_validation_error_response(errors, spec=spec, raw_body=raw_body)
        request.state.agent_error_code = err_resp.error_code
        request.state.is_agent_error = True
        apply_error_contract(err_resp, 422, transaction_id=extract_request_transaction_id(request))
        resp = JSONResponse(status_code=422, content=err_resp.model_dump())
        return _maybe_apply_gateway_headers(request.url.path, resp)

    async def _handle_agent_action_error(self, request: AnyRequest, exc: Exception) -> Response:
        spec = self._lookup_request_spec(request)
        assert isinstance(exc, AgentActionError)
        err_resp = build_action_error_response(
            exc, spec=spec, payload=getattr(request.state, "agent_raw_body", None)
        )
        request.state.agent_error_code = err_resp.error_code
        request.state.is_agent_error = True
        trace_id = getattr(request.state, "trace_id", None)
        apply_error_contract(
            err_resp,
            exc.status_code,
            trace_id=trace_id,
            transaction_id=extract_request_transaction_id(request),
        )
        resp = JSONResponse(status_code=exc.status_code, content=err_resp.model_dump())
        if exc.status_code >= 500 and trace_id:
            resp.headers["X-Agent-Trace-Id"] = trace_id
        return _maybe_apply_gateway_headers(request.url.path, resp)

    def _auth_org(self, request: AnyRequest) -> str:
        return authenticate_request_org(request, self.api_keys, jwt_verifier=self.jwt_verifier)

    def _auth_claims(self, request: AnyRequest) -> tuple[str, dict[str, Any] | None]:
        return authenticate_request_claims(request, self.api_keys, jwt_verifier=self.jwt_verifier)

    def _reversibility_coverage(self) -> dict[str, int]:
        """Registered-action counts by reversibility class (coverage, never a flat %)."""
        coverage = {"reversible": 0, "compensatable": 0, "irreversible": 0}
        for spec in self._actions.values():
            coverage[spec.reversibility] += 1
        return coverage

    # Route handlers live in agent_native_sdk.routes.endpoints; these thin bound
    # methods preserve FastAPI signature resolution (partial() loses __globals__).
    async def _get_health_endpoint(self) -> Response:
        return await health_endpoint(self)

    async def _get_llms_txt_endpoint(self) -> Response:
        return await llms_txt_endpoint(self)

    async def _get_mcp_tools_endpoint(self) -> Response:
        return await mcp_tools_endpoint(self)

    async def _get_diagnostics_endpoint(self, request: AnyRequest) -> Response:
        return await diagnostics_endpoint(self, request)

    async def _get_metrics_endpoint(self, request: AnyRequest) -> Response:
        return await metrics_endpoint(self, request)

    async def _get_records_endpoint(self, request: AnyRequest) -> Response:
        return await records_endpoint(self, request)

    async def _get_approvals_endpoint(self, request: AnyRequest) -> Response:
        return await approvals_endpoint(self, request)

    async def _get_console_endpoint(self) -> Response:
        return await console_endpoint(self)

    async def _get_console_font_endpoint(self, name: str) -> Response:
        return console_font_response(name)

    async def _post_mcp_rpc_endpoint(self, request: AnyRequest) -> Response:
        return await mcp_rpc_endpoint(self, request)

    async def _preview_rollback_by_key_endpoint(self, idempotency_key: str, request: AnyRequest) -> Response:
        return await preview_rollback_by_key_endpoint(self, idempotency_key, request)

    async def _rollback_by_key_endpoint(self, idempotency_key: str, request: AnyRequest) -> Response:
        return await rollback_by_key_endpoint(self, idempotency_key, request)

    async def _preview_transaction_rollback_endpoint(self, transaction_id: str, request: AnyRequest) -> Response:
        return await preview_transaction_rollback_endpoint(self, transaction_id, request)

    async def _rollback_transaction_endpoint(self, transaction_id: str, request: AnyRequest) -> Response:
        return await rollback_transaction_endpoint(self, transaction_id, request)

    async def _rollback_all_endpoint(self, request: AnyRequest) -> Response:
        return await rollback_all_endpoint(self, request)

    async def _manifest_get_endpoint(self, name: str, request: AnyRequest) -> Response:
        return await manifest_get_endpoint(self, name, request)

    async def _manifest_version_endpoint(self, name: str, version: str, request: AnyRequest) -> Response:
        return await manifest_version_endpoint(self, name, version, request)

    async def _manifest_diff_endpoint(self, name: str, request: AnyRequest) -> Response:
        return await manifest_diff_endpoint(self, name, request)

    async def _manifest_publish_endpoint(self, name: str, request: AnyRequest) -> Response:
        return await manifest_publish_endpoint(self, name, request)

    async def _manifest_rollback_endpoint(self, name: str, request: AnyRequest) -> Response:
        return await manifest_rollback_endpoint(self, name, request)

    async def _audit_export_endpoint(self, request: AnyRequest) -> Response:
        return await audit_export_endpoint(self, request)

    async def _audit_exports_endpoint(self, request: AnyRequest) -> Response:
        return await audit_exports_endpoint(self, request)

    async def _audit_export_manifest_endpoint(self, export_id: str, request: AnyRequest) -> Response:
        return await audit_export_manifest_endpoint(self, export_id, request)

    @staticmethod
    def _compile_path_pattern(
        path_template: str,
        convertors: dict[str, Any] | None = None,
    ) -> tuple[re.Pattern[str], list[str]]:
        param_names = [m.group(1) for m in _RAW_PATH_TOKEN_RE.finditer(path_template)]
        slash_params = _extract_slash_params(convertors)
        regex_body = _RAW_PATH_TOKEN_RE.sub(partial(_replace_path_token, slash_params), path_template)
        return re.compile(f"^{regex_body}$"), param_names

    def _index_action_route(
        self,
        raw_path: str,
        convertors: dict[str, Any] | None,
        spec: ActionSpec,
    ) -> None:
        self._actions[spec.name] = spec
        method_upper = spec.method.upper()
        if "{" not in raw_path and "{" not in spec.path:
            self._static_routes[(method_upper, spec.path)] = spec
            return
        pattern, _ = self._compile_path_pattern(raw_path, convertors)
        self._param_routes.setdefault(method_upper, []).append((pattern, spec))

    def _register_decorated_route(self, route: Any) -> None:
        if not isinstance(route, APIRoute):
            return
        base_spec = get_action_spec(route.endpoint)
        if base_spec is None:
            return
        methods = sorted(m for m in (route.methods or {"POST"}) if m not in ("HEAD", "OPTIONS"))
        method = methods[0] if methods else "POST"
        inspected = inspect_api_route(route, replace(base_spec, method=method))
        self._index_action_route(route.path, getattr(route, "param_convertors", None), inspected)

    def _register_imported_routes(self) -> None:
        for route, base_spec in self._imported_specs:
            inspected = inspect_api_route(route, base_spec)
            self._index_action_route(route.path, getattr(route, "param_convertors", None), inspected)

    def refresh_routes(self) -> None:
        """Introspect FastAPI @agent_action and imported OpenAPI routes into O(1)/regex lookup tables."""
        if self.app is None:
            return
        current_count = len(self.app.routes)
        if self._routes_cache_valid and current_count == self._cached_route_count:
            return
        self._cached_route_count = current_count
        self._routes_cache_valid = True
        self._actions.clear()
        self._static_routes.clear()
        self._param_routes.clear()
        for route in self.app.routes:
            self._register_decorated_route(route)
        self._register_imported_routes()

    def import_openapi_routes(
        self,
        app: FastAPI | None = None,
        *,
        include_tags: list[str] | None = None,
        exclude_paths: list[str] | None = None,
    ) -> int:
        """Import undecorated FastAPI routes onto this SDK instance."""
        return _import_openapi_routes(
            self,
            app,
            include_tags=include_tags,
            exclude_paths=exclude_paths,
        )

    def _match_action(self, method: str, path: str) -> tuple[ActionSpec, dict[str, str]] | None:
        method_upper = method.upper()
        static_spec = self._static_routes.get((method_upper, path))
        if static_spec is not None:
            return static_spec, {}
        for regex, spec in self._param_routes.get(method_upper, ()):
            match = regex.match(path)
            if match is not None:
                return spec, match.groupdict()
        return None

    def _build_action_context(
        self,
        request: AnyRequest,
        spec: ActionSpec,
        *,
        org_id: str,
        actor_claims: dict[str, Any] | None = None,
    ) -> _ActionContext:
        is_dry_run = _is_truthy_header(request.headers.get("X-Dry-Run"))
        idem_key = _clean_optional_header(request.headers.get("Idempotency-Key"))
        tx_id = _clean_optional_header(request.headers.get("X-Agent-Transaction-Id"))
        trace_id = extract_trace_id(request.headers.get("traceparent"))
        request.state.org_id = org_id
        request.state.is_dry_run = is_dry_run
        request.state.idempotency_key = idem_key
        request.state.transaction_id = tx_id
        request.state.trace_id = trace_id
        actor_sub, actor_act = _extract_actor_claims(actor_claims)
        return _ActionContext(
            spec=spec,
            org_id=org_id,
            is_dry_run=is_dry_run,
            idempotency_key=idem_key,
            transaction_id=tx_id,
            trace_id=trace_id,
            started_at=time.perf_counter(),
            actor_sub=actor_sub,
            actor_act=actor_act,
            actor_claims=actor_claims,
        )

    def _authenticate_action_context(
        self,
        request: AnyRequest,
        spec: ActionSpec,
    ) -> tuple[_ActionContext, Response | None]:
        try:
            org_id, claims = self._auth_claims(request)
        except AgentActionError as exc:
            ctx = self._build_action_context(request, spec, org_id="unauthenticated")
            err_resp = build_action_error_response(exc, spec=spec)
            resp = self._finalize_error_model(ctx, exc.status_code, err_resp)
            return ctx, apply_security_headers(resp)
        ctx = self._build_action_context(request, spec, org_id=org_id, actor_claims=claims)
        denied = self._delegation_denied_response(ctx)
        if denied is not None:
            return ctx, denied
        return ctx, None

    def _delegation_denied_response(self, ctx: _ActionContext) -> Response | None:
        """EXP-B: deny-closed delegation gate evaluated on verified JWT claims."""
        if self.delegation_policy is None:
            return None
        try:
            allowed = bool(self.delegation_policy(dict(ctx.actor_claims or {}), ctx.spec))
        except Exception:
            allowed = False
        if allowed:
            return None
        err = AgentActionError(
            f"Delegation policy denied action '{ctx.spec.name}' for this actor.",
            error_code="DELEGATION_DENIED",
            status_code=403,
            recovery_suggestion=(
                "Present a token whose claims satisfy the configured delegation_policy, "
                "or ask an org admin to adjust the delegation rules."
            ),
        )
        err_resp = build_action_error_response(err, spec=ctx.spec)
        resp = self._finalize_error_model(ctx, 403, err_resp)
        return apply_security_headers(resp)

    def _finalize_action_response(
        self,
        ctx: _ActionContext,
        response: Response,
        *,
        error_code: str | None = None,
        replayed: bool = False,
        is_agent_error: bool = False,
    ) -> Response:
        response.headers["X-Agent-Action"] = ctx.spec.name
        response.headers["X-Dry-Run-Executed"] = "true" if ctx.is_dry_run else "false"
        if ctx.transaction_id:
            response.headers["X-Agent-Transaction-Id"] = ctx.transaction_id
        latency_ms = (time.perf_counter() - ctx.started_at) * 1000.0
        self.telemetry.record_action(
            trace_id=ctx.trace_id,
            org_id=ctx.org_id,
            transaction_id=ctx.transaction_id,
            action_name=ctx.spec.name,
            status_code=response.status_code,
            error_code=error_code,
            is_dry_run=ctx.is_dry_run,
            replayed=replayed,
            is_agent_error=is_agent_error,
            latency_ms=latency_ms,
        )
        return response

    def _finalize_error_model(
        self,
        ctx: _ActionContext,
        status_code: int,
        err_resp: AgentErrorResponse,
    ) -> Response:
        retry_after = self.in_flight_ttl_seconds if err_resp.error_code == "IDEMPOTENCY_KEY_IN_FLIGHT" else None
        apply_error_contract(
            err_resp,
            status_code,
            trace_id=ctx.trace_id,
            retry_after_seconds=int(retry_after) if retry_after is not None else None,
            transaction_id=ctx.transaction_id,
        )
        resp = JSONResponse(status_code=status_code, content=err_resp.model_dump())
        if status_code >= 500:
            resp.headers["X-Agent-Trace-Id"] = ctx.trace_id
        return self._finalize_action_response(
            ctx,
            resp,
            error_code=err_resp.error_code,
            is_agent_error=True,
        )

    async def _execute_dry_run(self, spec: ActionSpec, validated_payload: dict[str, Any]) -> DryRunPreview:
        if spec.dry_run_fn is not None:
            res = await _maybe_await(spec.dry_run_fn(validated_payload))
            if isinstance(res, DryRunPreview):
                return res
            if isinstance(res, dict):
                return _preview_from_dict(spec, res)
        pre_snapshot = await self._capture_snapshot_dict(spec, validated_payload)
        return _build_default_preview(spec, validated_payload, pre_snapshot)

    async def _capture_snapshot_dict(self, spec: ActionSpec, validated_payload: dict[str, Any]) -> dict[str, Any]:
        if spec.snapshot_fn is None:
            return {}
        snap_res = await _maybe_await(spec.snapshot_fn(validated_payload))
        return snap_res if isinstance(snap_res, dict) else {}

    async def _handle_dry_run_request(
        self,
        ctx: _ActionContext,
        request: AnyRequest,
        validated_payload: dict[str, Any],
        fingerprint: str,
    ) -> Response:
        try:
            preview = await self._execute_dry_run(ctx.spec, validated_payload)
        except AgentActionError as exc:
            return self._finalize_error_model(
                ctx,
                exc.status_code,
                build_action_error_response(exc, spec=ctx.spec, payload=validated_payload),
            )
        except Exception as exc:
            err = _build_internal_error(
                "DRY_RUN_FAILED",
                f"Dry-run failed for '{ctx.spec.name}': {redact_sensitive_text(str(exc), validated_payload)}",
                ctx.spec,
            )
            return self._finalize_error_model(ctx, 500, err)
        approval_expires_at: float = await self._store_await(
            "record_dry_run_approval", fingerprint, org_id=ctx.org_id
        )
        await self._egress_approval_granted(ctx, request, fingerprint, approval_expires_at)
        preview.state_diff = redact_sensitive_data(preview.state_diff)
        preview.summary = redact_sensitive_text(preview.summary, validated_payload)
        preview.planned_changes = [
            redact_sensitive_text(change, validated_payload) for change in preview.planned_changes
        ]
        preview.warnings = [
            redact_sensitive_text(warning, validated_payload) for warning in preview.warnings
        ]
        resp = JSONResponse(status_code=200, content=preview.model_dump())
        return self._finalize_action_response(ctx, resp)

    async def _call_next_with_timeout(
        self,
        request: AnyRequest,
        call_next: Callable[[AnyRequest], Awaitable[Response]],
    ) -> Response:
        if self.action_timeout_seconds is None:
            return await call_next(request)
        return await asyncio.wait_for(call_next(request), timeout=self.action_timeout_seconds)

    async def _invoke_downstream_safe(
        self,
        ctx: _ActionContext,
        request: AnyRequest,
        call_next: Callable[[AnyRequest], Awaitable[Response]],
    ) -> Response:
        try:
            return await self._call_next_with_timeout(request, call_next)
        except AgentActionError as exc:
            raw_body = getattr(request.state, "agent_raw_body", None)
            err = build_action_error_response(exc, spec=ctx.spec, payload=raw_body)
            request.state.agent_error_code = err.error_code
            request.state.is_agent_error = True
            apply_error_contract(err, exc.status_code, trace_id=ctx.trace_id, transaction_id=ctx.transaction_id)
            return JSONResponse(status_code=exc.status_code, content=err.model_dump())
        except Exception as exc:
            raw_body = getattr(request.state, "agent_raw_body", None)
            err = _build_internal_error(
                "INTERNAL_ACTION_ERROR",
                f"Unhandled exception in action '{ctx.spec.name}': "
                f"{redact_sensitive_text(str(exc), raw_body)}",
                ctx.spec,
            )
            request.state.agent_error_code = err.error_code
            request.state.is_agent_error = True
            apply_error_contract(err, 500, trace_id=ctx.trace_id, transaction_id=ctx.transaction_id)
            resp = JSONResponse(status_code=500, content=err.model_dump())
            resp.headers["X-Agent-Trace-Id"] = ctx.trace_id
            return resp

    async def _handle_readonly_request(
        self,
        ctx: _ActionContext,
        request: AnyRequest,
        call_next: Callable[[AnyRequest], Awaitable[Response]],
    ) -> Response:
        try:
            response = await self._call_next_with_timeout(request, call_next)
        except TimeoutError:
            return self._finalize_error_model(
                ctx, 504, _build_action_timeout_error(ctx.spec, self.action_timeout_seconds)
            )
        except AgentActionError as exc:
            return self._finalize_error_model(
                ctx,
                exc.status_code,
                build_action_error_response(
                    exc, spec=ctx.spec, payload=getattr(request.state, "agent_raw_body", None)
                ),
            )
        except Exception as exc:
            err = _build_internal_error(
                "INTERNAL_ACTION_ERROR",
                f"Unhandled exception in action '{ctx.spec.name}': "
                f"{redact_sensitive_text(str(exc), getattr(request.state, 'agent_raw_body', None))}",
                ctx.spec,
            )
            return self._finalize_error_model(ctx, 500, err)
        err_code: str | None = getattr(request.state, "agent_error_code", None)
        is_agent_err = bool(getattr(request.state, "is_agent_error", False))
        return self._finalize_action_response(ctx, response, error_code=err_code, is_agent_error=is_agent_err)

    async def _abort_reserved_execution(
        self,
        ctx: _ActionContext,
        outcome: ReservationOutcome,
        fingerprint: str,
    ) -> None:
        await self._store_await(
            "abort_execution",
            org_id=ctx.org_id,
            idempotency_key=ctx.idempotency_key,
            lease_token=outcome.lease_token,
            request_fingerprint=fingerprint,
            restored_dry_run_expiry=outcome.claimed_dry_run_expiry,
        )

    async def _run_snapshot_guarded(
        self,
        ctx: _ActionContext,
        validated_payload: dict[str, Any],
    ) -> tuple[dict[str, Any] | None, tuple[int, AgentErrorResponse] | None]:
        try:
            return await self._capture_snapshot_dict(ctx.spec, validated_payload), None
        except AgentActionError as exc:
            return None, (
                exc.status_code,
                build_action_error_response(exc, spec=ctx.spec, payload=validated_payload),
            )
        except Exception as exc:
            err = _build_internal_error(
                "SNAPSHOT_FAILED",
                f"Pre-execution snapshot failed for '{ctx.spec.name}': "
                f"{redact_sensitive_text(str(exc), validated_payload)}",
                ctx.spec,
            )
            return None, (500, err)

    async def _commit_and_rebuild_2xx(
        self,
        ctx: _ActionContext,
        request: AnyRequest,
        outcome: ReservationOutcome,
        fingerprint: str,
        validated_payload: dict[str, Any],
        pre_snapshot: dict[str, Any],
        response: Response,
    ) -> Response:
        raw_bytes = await _read_response_bytes(response)
        media_type = _clean_media_type(response)
        preserved_headers = _extract_preserved_headers(response.raw_headers)
        replay_headers = _extract_replay_headers(response.raw_headers)
        parsed_body = _decode_response_body_for_store(response.status_code, raw_bytes)
        egress_uuid = await self._egress_begin_commit(ctx, request, fingerprint)
        try:
            committed = await self._store_await(
                "commit_execution",
                org_id=ctx.org_id,
                idempotency_key=ctx.idempotency_key,
                lease_token=outcome.lease_token,
                pre_state_snapshot=pre_snapshot,
                status_code=response.status_code,
                response_body=parsed_body,
                response_media_type=media_type,
                response_headers=replay_headers,
                response_raw_bytes=raw_bytes,
                actor_sub=ctx.actor_sub,
                actor_act=ctx.actor_act,
            )
        except Exception:
            await self._egress_settle_commit(egress_uuid, ctx, committed=False)
            raise
        await self._egress_settle_commit(egress_uuid, ctx, committed=bool(committed))
        rebuilt = _build_live_buffered_response(
            response,
            raw_bytes,
            preserved_headers,
            media_type,
            ctx.idempotency_key is not None,
        )
        return self._finalize_action_response(ctx, rebuilt)

    async def _execute_reserved_mutation(
        self,
        ctx: _ActionContext,
        request: AnyRequest,
        call_next: Callable[[AnyRequest], Awaitable[Response]],
        outcome: ReservationOutcome,
        fingerprint: str,
        validated_payload: dict[str, Any],
    ) -> Response:
        pre_snapshot, snap_err = await self._run_snapshot_guarded(ctx, validated_payload)
        if snap_err is not None or pre_snapshot is None:
            await self._abort_reserved_execution(ctx, outcome, fingerprint)
            assert snap_err is not None
            return self._finalize_error_model(ctx, snap_err[0], snap_err[1])
        try:
            response = await self._call_next_with_timeout(request, call_next)
        except TimeoutError:
            await self._abort_reserved_execution(ctx, outcome, fingerprint)
            err = _build_action_timeout_error(ctx.spec, self.action_timeout_seconds)
            return self._finalize_error_model(ctx, 504, err)
        except Exception as exc:
            await self._abort_reserved_execution(ctx, outcome, fingerprint)
            return self._finalize_downstream_exception(ctx, exc, validated_payload)
        return await self._finalize_mutation_response(
            ctx, request, outcome, fingerprint, validated_payload, pre_snapshot, response
        )

    def _finalize_downstream_exception(
        self, ctx: _ActionContext, exc: Exception, validated_payload: dict[str, Any]
    ) -> Response:
        if isinstance(exc, AgentActionError):
            return self._finalize_error_model(
                ctx,
                exc.status_code,
                build_action_error_response(exc, spec=ctx.spec, payload=validated_payload),
            )
        err = _build_internal_error(
            "INTERNAL_ACTION_ERROR",
            f"Unhandled exception in action '{ctx.spec.name}': "
            f"{redact_sensitive_text(str(exc), validated_payload)}",
            ctx.spec,
        )
        return self._finalize_error_model(ctx, 500, err)

    async def _finalize_mutation_response(
        self,
        ctx: _ActionContext,
        request: AnyRequest,
        outcome: ReservationOutcome,
        fingerprint: str,
        validated_payload: dict[str, Any],
        pre_snapshot: dict[str, Any],
        response: Response,
    ) -> Response:
        if response.status_code >= 400:
            await self._abort_reserved_execution(ctx, outcome, fingerprint)
            err_code: str | None = getattr(request.state, "agent_error_code", None)
            is_agent_err = bool(getattr(request.state, "is_agent_error", False))
            return self._finalize_action_response(ctx, response, error_code=err_code, is_agent_error=is_agent_err)
        if 200 <= response.status_code < 300:
            return await self._commit_and_rebuild_2xx(
                ctx, request, outcome, fingerprint, validated_payload, pre_snapshot, response
            )
        await self._abort_reserved_execution(ctx, outcome, fingerprint)
        return self._finalize_action_response(ctx, response)

    async def _handle_mutating_request(
        self,
        ctx: _ActionContext,
        request: AnyRequest,
        call_next: Callable[[AnyRequest], Awaitable[Response]],
        validated_payload: dict[str, Any],
        fingerprint: str,
    ) -> Response:
        lock_key = (ctx.org_id, ctx.idempotency_key or f"fp:{fingerprint}")
        async with _hold_keyed_lock(self._exec_locks, lock_key):
            outcome = await self._store_await(
                "reserve_execution",
                org_id=ctx.org_id,
                idempotency_key=ctx.idempotency_key,
                transaction_id=ctx.transaction_id,
                action_name=ctx.spec.name,
                method=request.method,
                path=request.url.path,
                request_fingerprint=fingerprint,
                request_payload=validated_payload,
                require_dry_run=ctx.spec.require_dry_run,
            )
            if outcome.state == "REPLAY" and outcome.record is not None:
                return self._finalize_action_response(
                    ctx,
                    _build_replay_http_response(outcome.record),
                    replayed=True,
                )
            if outcome.state != "RESERVED":
                code, err_model = _reservation_conflict_response(
                    outcome, ctx.spec, ctx.idempotency_key, validated_payload
                )
                return self._finalize_error_model(ctx, code, err_model)
            return await self._execute_reserved_mutation(
                ctx, request, call_next, outcome, fingerprint, validated_payload
            )

    async def _dispatch_validated_action(
        self,
        ctx: _ActionContext,
        request: AnyRequest,
        call_next: Callable[[AnyRequest], Awaitable[Response]],
        validated_payload: dict[str, Any],
    ) -> Response:
        fingerprint = compute_request_fingerprint(
            request.method,
            request.url.path,
            validated_payload,
            org_id=ctx.org_id,
        )
        if ctx.is_dry_run:
            return await self._handle_dry_run_request(ctx, request, validated_payload, fingerprint)
        if ctx.spec.read_only:
            return await self._handle_readonly_request(ctx, request, call_next)
        return await self._handle_mutating_request(ctx, request, call_next, validated_payload, fingerprint)

    async def _validate_and_dispatch_action(
        self,
        ctx: _ActionContext,
        request: AnyRequest,
        call_next: Callable[[AnyRequest], Awaitable[Response]],
        path_params: dict[str, str],
        raw_bytes: bytes,
    ) -> Response:
        body_dict, body_err = _parse_json_object_body(raw_bytes, ctx.spec)
        if body_err is not None:
            return self._finalize_error_model(ctx, 400, body_err)
        request.state.agent_raw_body = body_dict
        validated_payload, val_err = _validate_request_inputs(
            ctx.spec, path_params, dict(request.query_params), body_dict
        )
        if val_err is not None:
            return self._finalize_error_model(ctx, 422, val_err)
        return await self._dispatch_validated_action(ctx, request, call_next, validated_payload)

    def _action_rate_limiter_for(self, spec: ActionSpec) -> TenantRateLimiter | None:
        if spec.rate_limit_rps is None:
            return None
        limiter = self._action_rate_limiters.get(spec.name)
        if limiter is None:
            with self._action_limiter_lock:
                limiter = self._action_rate_limiters.setdefault(
                    spec.name, TenantRateLimiter(spec.rate_limit_rps, spec.rate_limit_burst)
                )
        return limiter

    def check_action_rate_limit(self, spec: ActionSpec, org_id: str) -> RateLimitDecision | None:
        """Per-action token bucket layered over the org bucket; returns the denying decision."""
        limiter = self._action_rate_limiter_for(spec)
        if limiter is None:
            return None
        decision = limiter.check(org_id)
        return None if decision.allowed else decision

    def _check_action_rate_limit(
        self,
        ctx: _ActionContext,
        request: AnyRequest,
    ) -> tuple[RateLimitDecision | None, Response | None]:
        if request.url.hostname == "agent-rpc.internal":
            return None, None
        decision: RateLimitDecision | None = None
        if self.rate_limiter is not None:
            decision = self.rate_limiter.check(ctx.org_id)
            if not decision.allowed:
                err = _build_rate_limit_error(ctx.spec, decision)
                return decision, apply_rate_limit_headers(self._finalize_error_model(ctx, 429, err), decision)
        action_decision = self.check_action_rate_limit(ctx.spec, ctx.org_id)
        if action_decision is not None:
            err = _build_rate_limit_error(ctx.spec, action_decision, per_action=True)
            return action_decision, apply_rate_limit_headers(
                self._finalize_error_model(ctx, 429, err), action_decision
            )
        return decision, None

    async def _dispatch_rate_checked(
        self,
        ctx: _ActionContext,
        request: AnyRequest,
        call_next: Callable[[AnyRequest], Awaitable[Response]],
        path_params: dict[str, str],
    ) -> Response:
        raw_bytes = await request.body()
        if len(raw_bytes) > self.max_body_bytes:
            err = _build_payload_too_large_error(ctx.spec, len(raw_bytes), self.max_body_bytes)
            return self._finalize_error_model(ctx, 413, err)
        if self.mode == "shadow" and not ctx.is_dry_run:
            request.state.agent_raw_body = _try_parse_raw_dict(raw_bytes)
            return await self._handle_readonly_request(ctx, request, call_next)
        return await self._validate_and_dispatch_action(ctx, request, call_next, path_params, raw_bytes)

    async def _dispatch_after_auth(
        self,
        ctx: _ActionContext,
        request: AnyRequest,
        call_next: Callable[[AnyRequest], Awaitable[Response]],
        path_params: dict[str, str],
    ) -> Response:
        decision, rl_err_resp = self._check_action_rate_limit(ctx, request)
        if rl_err_resp is not None:
            return rl_err_resp
        resp = await self._dispatch_rate_checked(ctx, request, call_next, path_params)
        return _attach_optional_rate_headers(resp, decision)

    async def _agent_native_middleware(
        self,
        request: AnyRequest,
        call_next: Callable[[AnyRequest], Awaitable[Response]],
    ) -> Response:
        if self.mode == "disabled":
            return await call_next(request)
        self.refresh_routes()
        matched = self._match_action(request.method, request.url.path)
        if matched is None:
            return await call_next(request)
        request.state.matched_action = matched
        spec, path_params = matched
        ctx, auth_err_resp = self._authenticate_action_context(request, spec)
        if auth_err_resp is not None:
            return auth_err_resp
        return await self._dispatch_after_auth(ctx, request, call_next, path_params)

    async def _load_single_rollback_records(self, org: str, idempotency_key: str) -> list[StoredIdempotencyRecord]:
        record = await self._store_await("get", idempotency_key, org_id=org)
        if record is None or record.rolled_back:
            return []
        if record.status == "IN_FLIGHT":
            if record.expires_at is not None and record.expires_at > time.time():
                raise AgentActionError(
                    f"Action with Idempotency-Key '{idempotency_key}' is currently in flight.",
                    error_code="IDEMPOTENCY_KEY_IN_FLIGHT",
                    status_code=409,
                    recovery_suggestion="Wait for the active execution to finish before rolling back.",
                )
            return []
        return [record]

    async def _invoke_rollback_step(
        self,
        record: StoredIdempotencyRecord,
    ) -> tuple[dict[str, Any] | None, str | None]:
        spec = self._actions.get(record.action_name)
        restored_info: dict[str, Any] = dict(record.pre_state_snapshot)
        if spec is None or spec.rollback_fn is None:
            return restored_info, None
        try:
            res = await _maybe_await(
                spec.rollback_fn(
                    record.request_payload,
                    record.pre_state_snapshot,
                    record.response_body,
                )
            )
        except Exception as exc:
            return None, (
                f"{record.action_name}: "
                f"{redact_sensitive_text(str(exc), record.request_payload)}"
            )
        return (res if isinstance(res, dict) else restored_info), None

    async def _release_unfinished_claims(
        self,
        org: str,
        records: list[StoredIdempotencyRecord],
        completed_keys: list[str],
        fencing_token: str,
    ) -> None:
        done = set(completed_keys)
        remaining = [r.idempotency_key for r in records if r.idempotency_key not in done]
        if remaining:
            await self._store_await(
                "release_rollback_claims",
                org_id=org, idempotency_keys=remaining, fencing_token=fencing_token
            )

    async def _commit_rollback_prefix(
        self, org: str, completed_keys: list[str], fencing_token: str
    ) -> None:
        finalized = 0
        for key in completed_keys:
            if await self._store_await(
                "finalize_rollback_claim",
                org_id=org, idempotency_key=key, fencing_token=fencing_token
            ):
                finalized += 1
        if finalized:
            self.telemetry.record_rollbacks(org, finalized)

    async def _claim_still_held(self, org: str, key: str, fencing_token: str) -> bool:
        """Recheck rollback claim ownership immediately before an irreversible callback."""
        claimed = await self._store_await(
            "claim_rollback_batch",
            org_id=org,
            idempotency_keys=[key],
            fencing_token=fencing_token,
            ttl_seconds=self.rollback_claim_ttl_seconds,
        )
        return key in claimed

    async def _run_rollback_loop(
        self,
        org: str,
        records: list[StoredIdempotencyRecord],
        *,
        idempotency_key: str | None,
        transaction_id: str | None,
        fencing_token: str,
    ) -> RollbackResult:
        completed_keys: list[str] = []
        actions: list[str] = []
        snapshots: list[dict[str, Any]] = []
        completed_steps: list[str] = []
        failed_steps: list[RollbackStepError] = []
        fallback_tx = records[0].transaction_id if idempotency_key else None
        eff_tx_id = transaction_id if transaction_id is not None else fallback_tx
        for record in records:
            if not await self._claim_still_held(org, record.idempotency_key, fencing_token):
                await self._release_unfinished_claims(org, records, completed_keys, fencing_token)
                await self._commit_rollback_prefix(org, completed_keys, fencing_token)
                message = (
                    f"{record.action_name}: rollback claim lost before compensation "
                    "(another rollback owner holds the fencing token)"
                )
                failed_steps.append(
                    RollbackStepError(
                        action_name=record.action_name,
                        idempotency_key=record.idempotency_key,
                        message=message,
                    )
                )
                return RollbackResult(
                    status="partial_failure",
                    idempotency_key=idempotency_key,
                    transaction_id=eff_tx_id,
                    rolled_back_actions=actions,
                    restored_snapshots=[redact_sensitive_data(s) for s in snapshots],
                    errors=[message],
                    failed_steps=failed_steps,
                    completed_steps=completed_steps,
                )
            restored, err_msg = await self._invoke_rollback_step(record)
            if err_msg is not None or restored is None:
                await self._release_unfinished_claims(org, records, completed_keys, fencing_token)
                await self._commit_rollback_prefix(org, completed_keys, fencing_token)
                message = err_msg or f"{record.action_name}: rollback failed"
                failed_steps.append(
                    RollbackStepError(
                        action_name=record.action_name,
                        idempotency_key=record.idempotency_key,
                        message=str(redact_sensitive_data(message)),
                    )
                )
                return RollbackResult(
                    status="partial_failure",
                    idempotency_key=idempotency_key,
                    transaction_id=eff_tx_id,
                    rolled_back_actions=actions,
                    restored_snapshots=[redact_sensitive_data(s) for s in snapshots],
                    errors=[str(redact_sensitive_data(message))],
                    failed_steps=failed_steps,
                    completed_steps=completed_steps,
                )
            completed_keys.append(record.idempotency_key)
            actions.append(record.action_name)
            completed_steps.append(record.action_name)
            snapshots.append(restored)
        await self._commit_rollback_prefix(org, completed_keys, fencing_token)
        return RollbackResult(
            status="rolled_back",
            idempotency_key=idempotency_key,
            transaction_id=eff_tx_id,
            rolled_back_actions=actions,
            restored_snapshots=[redact_sensitive_data(s) for s in snapshots],
            completed_steps=completed_steps,
        )

    async def _execute_rollback_batch(
        self,
        org: str,
        loader: Callable[[], Awaitable[list[StoredIdempotencyRecord]]],
        *,
        idempotency_key: str | None = None,
        transaction_id: str | None = None,
    ) -> RollbackResult:
        async with _hold_keyed_lock(self._rollback_locks, org):
            records = await loader()
            if not records:
                return RollbackResult(
                    status="noop",
                    idempotency_key=idempotency_key,
                    transaction_id=transaction_id,
                )
            fencing_token = uuid.uuid4().hex
            claimed = set(
                await self._store_await(
                    "claim_rollback_batch",
                    org_id=org,
                    idempotency_keys=[r.idempotency_key for r in records],
                    fencing_token=fencing_token,
                    ttl_seconds=self.rollback_claim_ttl_seconds,
                )
            )
            records = [r for r in records if r.idempotency_key in claimed]
            if not records:
                return RollbackResult(
                    status="noop",
                    idempotency_key=idempotency_key,
                    transaction_id=transaction_id,
                )
            return await self._run_rollback_loop(
                org,
                records,
                idempotency_key=idempotency_key,
                transaction_id=transaction_id,
                fencing_token=fencing_token,
            )

    async def preview_rollback(self, idempotency_key: str, org_id: str = "default") -> RollbackPreview:
        """Build a non-destructive rollback preview for a single Idempotency-Key."""
        org = normalize_org_id(org_id)
        self.refresh_routes()
        records = await self._load_single_rollback_records(org, idempotency_key)
        return build_rollback_preview(org, records, self._actions, idempotency_key=idempotency_key)

    async def preview_transaction_rollback(self, transaction_id: str, org_id: str = "default") -> RollbackPreview:
        """Build a non-destructive LIFO rollback preview for a multi-step transaction."""
        org = normalize_org_id(org_id)
        self.refresh_routes()
        records = await self._store_await("get_transaction_records", transaction_id, org_id=org)
        return build_rollback_preview(org, records, self._actions, transaction_id=transaction_id)

    async def rollback(self, idempotency_key: str, org_id: str = "default") -> RollbackResult:
        """Roll back a single committed mutation by Idempotency-Key for the given tenant."""
        org = normalize_org_id(org_id)
        self.refresh_routes()
        return await self._execute_rollback_batch(
            org,
            partial(self._load_single_rollback_records, org, idempotency_key),
            idempotency_key=idempotency_key,
        )

    async def rollback_transaction(self, transaction_id: str, org_id: str = "default") -> RollbackResult:
        """Roll back all committed mutations in a multi-step transaction in LIFO order."""
        org = normalize_org_id(org_id)
        self.refresh_routes()
        return await self._execute_rollback_batch(
            org,
            partial(self._store_await, "get_transaction_records", transaction_id, org_id=org),
            transaction_id=transaction_id,
        )

    async def rollback_all(self, org_id: str = "default") -> RollbackResult:
        """Roll back all active committed mutations for the given tenant when global rollback is enabled."""
        if not self.enable_global_rollback:
            raise AgentActionError(
                "Global rollback is disabled.",
                error_code="GLOBAL_ROLLBACK_DISABLED",
                status_code=403,
                recovery_suggestion=(
                    "Use POST /mcp/rollback/{idempotency_key} or "
                    "POST /mcp/transactions/{transaction_id}/rollback instead."
                ),
            )
        org = normalize_org_id(org_id)
        self.refresh_routes()
        return await self._execute_rollback_batch(
            org,
            partial(self._store_await, "list_active_records_lifo", org_id=org),
        )

    def generate_mcp_manifest(self) -> MCPToolsManifest:
        """Generate the MCP 2025-03-26 tools manifest for GET /mcp/tools.json."""
        tools = [_build_mcp_tool_definition(spec) for spec in self._actions.values()]
        return MCPToolsManifest(
            app_name=self.app_name,
            app_version=self.app_version,
            base_url=self.base_url,
            rollback_endpoint="/mcp/rollback/{idempotency_key}",
            rollback_preview_endpoint="/mcp/rollback/{idempotency_key}/preview",
            transaction_rollback_endpoint="/mcp/transactions/{transaction_id}/rollback",
            transaction_rollback_preview_endpoint="/mcp/transactions/{transaction_id}/preview-rollback",
            rpc_endpoint="/mcp/rpc",
            health_endpoint="/mcp/health",
            diagnostics_endpoint="/mcp/diagnostics",
            metrics_endpoint="/mcp/metrics",
            console_endpoint="/mcp/console" if self.enable_console else None,
            global_rollback_endpoint="/mcp/rollback-all" if self.enable_global_rollback else None,
            tools=tools,
        )

    def generate_llms_txt(self) -> str:
        """Generate the concise agent discovery document served at GET /llms.txt."""
        global_rb_note = " or `POST /mcp/rollback-all`" if self.enable_global_rollback else ""
        lines: list[str] = [
            f"# {self.app_name} (v{self.app_version})",
            "",
            f"> {self.description}",
            "",
            "## Agent Interaction Protocol",
            (
                f"- **MCP Tool Schema, JSON-RPC & Metrics:** `{self.base_url}/mcp/tools.json` "
                f"| `POST {self.base_url}/mcp/rpc` | `GET {self.base_url}/mcp/health` "
                f"| `GET {self.base_url}/mcp/diagnostics` | `GET {self.base_url}/mcp/metrics`"
            ),
            (
                "- **Tenant Isolation (`X-Org-Id: <org_id>`):** Scope dry-run approvals, "
                "idempotency, rate limits, diagnostics, and rollbacks per tenant (defaults to `default`)."
            ),
            (
                "- **Dry-Run Previews (`X-Dry-Run: true`):** Validate inputs and inspect "
                "`planned_changes`, `state_diff`, and `side_effects` without mutating state."
            ),
            (
                "- **Idempotency (`Idempotency-Key: <uuid>`):** Attach `Idempotency-Key` on "
                "mutating requests for safe retries, non-destructive preview "
                "(`GET /mcp/rollback/{idempotency_key}/preview`), and single-action rollback "
                "(`POST /mcp/rollback/{idempotency_key}`)."
            ),
            (
                "- **Multi-Step Transactions (`X-Agent-Transaction-Id: <tx_id>`):** Group "
                "multi-step mutations, preview LIFO impact via "
                "`GET /mcp/transactions/{transaction_id}/preview-rollback`, and rollback via "
                f"`POST /mcp/transactions/{{transaction_id}}/rollback`{global_rb_note}."
            ),
            (
                "- **Self-Correcting Errors:** Validation (`422`), rate-limit (`429`), and domain (`400`/`409`) "
                "errors return `field_hints` and redacted `retry_example` payloads so you can fix parameters "
                "in a single retry."
            ),
            "",
            "## Rollback Preview Contract",
            "",
            (
                "- `GET /mcp/rollback/{idempotency_key}/preview` — non-destructive preview of a "
                "single-action rollback. Mutates nothing."
            ),
            (
                "- `GET /mcp/transactions/{transaction_id}/preview-rollback` — non-destructive "
                "LIFO preview of a multi-step transaction rollback. Mutates nothing."
            ),
            (
                "- Response body (`RollbackPreview`): `org_id`, `idempotency_key` or `transaction_id`, "
                "`would_rollback_count` (active steps), `reversible` (all steps undoable), "
                "`lifo_actions` (action names in rollback execution order — last committed first), "
                "`warnings`, and `steps[]`."
            ),
            (
                "- Each `steps[]` entry: `idempotency_key`, `action_name`, `method`, `path`, "
                "`reversible` (false marks steps that cannot be compensated), and the redacted "
                "`pre_state_snapshot` used to restore prior state. Steps arrive LIFO-ordered."
            ),
            "",
            "## Audit Records",
            "",
            (
                "- `GET /mcp/records?limit=N` — newest-first audit records for the org scope "
                "(default `limit=50`, capped)."
            ),
            (
                "- `GET /mcp/records?since_seq=<seq>&limit=N` — forward cursor paging. Response adds "
                "`next_since_seq` (pass back to continue) and `gaps` (skipped seq positions); "
                "empty `records` with `next_since_seq` means catch-up complete."
            ),
            "",
            "## Available Agent Actions",
            "",
        ]
        for spec in self._actions.values():
            lines.extend(_format_action_markdown(spec))
        return "\n".join(lines).strip() + "\n"
