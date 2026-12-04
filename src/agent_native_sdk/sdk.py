"""Core FastAPI Agent-Native SDK gateway, middleware, and LIFO rollback orchestrator.

Middleware Pipeline:
  1. Route Match (O(1) Static / Converter Regex)  ->  2. UTF-8 Dict & Pydantic/TypeAdapter Check
  3. URL path_params Precedence + Fingerprint     ->  4. X-Dry-Run Preview (Saves TTL Approval)
  5. Read-Only Pass-Through | Mutating Lock+Lease ->  6. Replay / 428 / Snapshot / Commit + Telemetry
"""

from __future__ import annotations

import asyncio
import inspect
import json
import math
import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from datetime import timedelta
from functools import partial
from typing import TYPE_CHECKING, Any, cast

import httpx
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse
from fastapi.routing import APIRoute
from pydantic import TypeAdapter, ValidationError
from starlette.responses import Response

from agent_native_sdk.console import (
    build_approvals_payload,
    build_records_payload,
    parse_records_limit,
    render_console_html,
)
from agent_native_sdk.decorators import get_action_spec
from agent_native_sdk.diff import build_rollback_preview, compute_payload_diff
from agent_native_sdk.errors import (
    apply_error_contract,
    build_action_error_response,
    build_validation_error_response,
)
from agent_native_sdk.jwt_auth import JWTVerifier
from agent_native_sdk.models import (
    ActionSpec,
    AgentActionError,
    AgentErrorResponse,
    DryRunPreview,
    FieldErrorHint,
    MCPDiagnosticsResponse,
    MCPHealthResponse,
    MCPToolAnnotations,
    MCPToolDefinition,
    MCPToolsManifest,
    RollbackPreview,
    RollbackResult,
    RollbackStepError,
    normalize_org_id,
)
from agent_native_sdk.openapi import import_openapi_routes as _import_openapi_routes
from agent_native_sdk.openapi import inspect_api_route
from agent_native_sdk.rpc import handle_mcp_rpc
from agent_native_sdk.security import (
    GatewayMode,
    RateLimitDecision,
    TenantRateLimiter,
    apply_rate_limit_headers,
    apply_security_headers,
    authenticate_request_org,
    redact_sensitive_data,
    resolve_gateway_mode,
)
from agent_native_sdk.store import (
    IdempotencyStore,
    ReservationOutcome,
    SQLiteIdempotencyStore,
    StoredIdempotencyRecord,
    compute_request_fingerprint,
)
from agent_native_sdk.telemetry import AgentTelemetry, extract_trace_id

if TYPE_CHECKING:
    AnyRequest = Request[Any]
else:
    AnyRequest = Request

_RAW_PATH_TOKEN_RE = re.compile(r"\{([a-zA-Z_][a-zA-Z0-9_]*)(?::([a-zA-Z_][a-zA-Z_0-9]*))?\}")
_FILTERED_RESP_HEADERS = frozenset(
    {
        b"content-length",
        b"content-type",
        b"x-idempotent-replay",
        b"x-agent-action",
        b"x-dry-run-executed",
        b"x-agent-transaction-id",
        b"x-ratelimit-limit",
        b"x-ratelimit-remaining",
        b"retry-after",
    }
)
_REPLAY_CONTENT_HEADERS = frozenset({b"content-type", b"content-language", b"content-encoding"})
_REPLAY_X_DENY_EXACT = frozenset(
    {
        b"x-idempotent-replay",
        b"x-agent-action",
        b"x-dry-run-executed",
        b"x-agent-transaction-id",
        b"x-ratelimit-limit",
        b"x-ratelimit-remaining",
        b"x-request-id",
        b"x-correlation-id",
        b"x-trace-id",
        b"x-amzn-trace-id",
        b"x-forwarded-for",
        b"x-forwarded-host",
        b"x-forwarded-proto",
        b"x-real-ip",
    }
)
_REPLAY_X_DENY_SUBSTRINGS = (
    b"cookie",
    b"token",
    b"secret",
    b"credential",
    b"authorization",
    b"session",
)


def _is_replayable_header(name: bytes) -> bool:
    """T0.8 replay-header allowlist: deterministic content headers + explicitly safe X-*."""
    lowered = name.lower()
    if lowered in _REPLAY_CONTENT_HEADERS:
        return True
    if not lowered.startswith(b"x-"):
        return False
    return not (
        lowered in _REPLAY_X_DENY_EXACT or any(s in lowered for s in _REPLAY_X_DENY_SUBSTRINGS)
    )


@dataclass(slots=True)
class _ActionContext:
    spec: ActionSpec
    org_id: str
    is_dry_run: bool
    idempotency_key: str | None
    transaction_id: str | None
    trace_id: str
    started_at: float


def _is_truthy_header(value: str | None) -> bool:
    if value is None:
        return False
    return value.strip().lower() in ("true", "1", "yes", "on")


def _clean_optional_header(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    return stripped if stripped else None


async def _maybe_await(value: Any) -> Any:
    if inspect.isawaitable(value):
        return await value
    return value


def _release_keyed_lock(registry: dict[Any, tuple[asyncio.Lock, int]], key: Any) -> None:
    entry = registry.get(key)
    if entry is None:
        return
    lock, remaining = entry[0], entry[1] - 1
    if remaining <= 0:
        registry.pop(key, None)
    else:
        registry[key] = (lock, remaining)


@asynccontextmanager
async def _hold_keyed_lock(
    registry: dict[Any, tuple[asyncio.Lock, int]],
    key: Any,
) -> AsyncIterator[None]:
    existing = registry.get(key)
    lock, count = existing if existing is not None else (asyncio.Lock(), 0)
    registry[key] = (lock, count + 1)
    await lock.acquire()
    try:
        yield
    finally:
        lock.release()
        _release_keyed_lock(registry, key)


def _close_rpc_client_sync(client: httpx.AsyncClient | None) -> None:
    if client is None or client.is_closed:
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        asyncio.run(client.aclose())
        return
    loop.create_task(client.aclose())


def _extract_slash_params(convertors: dict[str, Any] | None) -> set[str]:
    if not convertors:
        return set()
    slash_names: set[str] = set()
    for name, conv in convertors.items():
        if type(conv).__name__ == "PathConvertor":
            slash_names.add(name)
    return slash_names


def _replace_path_token(slash_params: set[str], match: re.Match[str]) -> str:
    name = match.group(1)
    conv = match.group(2)
    if conv == "path" or name in slash_params:
        return f"(?P<{name}>.+)"
    return f"(?P<{name}>[^/]+)"


def _build_invalid_json_error(spec: ActionSpec, issue: str) -> AgentErrorResponse:
    return AgentErrorResponse(
        error_code="INVALID_JSON_BODY",
        message="Request body must be a valid UTF-8 JSON object.",
        action_name=spec.name,
        field_hints=[
            FieldErrorHint(
                field="body",
                issue=issue,
                expected_type="object",
                suggested_fix="Send a valid UTF-8 JSON object matching inputSchema.",
                example_value=spec.example_payload or {},
            )
        ],
        retry_example=spec.example_payload,
        recovery_suggestion="Format the request body as a valid JSON object and retry.",
    )


def _parse_json_object_body(
    raw_bytes: bytes,
    spec: ActionSpec,
) -> tuple[dict[str, Any], AgentErrorResponse | None]:
    if not raw_bytes:
        return {}, None
    try:
        parsed = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return {}, _build_invalid_json_error(spec, "Malformed JSON syntax or invalid UTF-8 bytes")
    if not isinstance(parsed, dict):
        return {}, _build_invalid_json_error(spec, f"Expected JSON object, got {type(parsed).__name__}")
    return parsed, None


def _try_parse_raw_dict(raw_bytes: bytes) -> dict[str, Any] | None:
    if not raw_bytes:
        return None
    try:
        parsed = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _build_payload_too_large_error(
    spec: ActionSpec | None,
    actual_bytes: int,
    max_bytes: int,
) -> AgentErrorResponse:
    example = spec.example_payload if spec is not None else None
    return AgentErrorResponse(
        error_code="PAYLOAD_TOO_LARGE",
        message=f"Request body of {actual_bytes} bytes exceeds maximum limit of {max_bytes} bytes.",
        action_name=spec.name if spec is not None else None,
        field_hints=[
            FieldErrorHint(
                field="body",
                issue=f"Payload size ({actual_bytes} bytes) exceeds limit ({max_bytes} bytes)",
                expected_type=f"JSON object <= {max_bytes} bytes",
                constraints={"max_bytes": max_bytes, "actual_bytes": actual_bytes},
                suggested_fix=f"Reduce request body size to at most {max_bytes} bytes and retry.",
                example_value=example or {},
            )
        ],
        retry_example=example,
        recovery_suggestion=(
            f"Shrink the JSON request payload below {max_bytes} bytes or split into smaller batch actions."
        ),
    )


def _build_console_disabled_error() -> AgentErrorResponse:
    return AgentErrorResponse(
        error_code="CONSOLE_DISABLED",
        message="Agent Governance Console is disabled on this gateway.",
        recovery_suggestion="Initialize AgentNativeSDK with enable_console=True to enable /mcp/console.",
    )


def _is_gateway_path(path: str) -> bool:
    return path == "/llms.txt" or path.startswith("/mcp/")


def _maybe_apply_gateway_headers(path: str, response: Response) -> Response:
    if _is_gateway_path(path):
        return apply_security_headers(response, is_html_console=(path == "/mcp/console"))
    return response


def _resolve_store(
    store: IdempotencyStore | None,
    db_path: str,
    dry_run_ttl_seconds: float,
    in_flight_ttl_seconds: float,
) -> IdempotencyStore:
    if store is not None:
        return store
    return SQLiteIdempotencyStore(
        db_path=db_path,
        dry_run_ttl_seconds=dry_run_ttl_seconds,
        in_flight_ttl_seconds=in_flight_ttl_seconds,
    )


def _resolve_rate_limiter(
    rate_limit_rps: float | None,
    rate_limit_burst: int | None,
) -> TenantRateLimiter | None:
    if rate_limit_rps is None:
        return None
    return TenantRateLimiter(rate_limit_rps, rate_limit_burst)


def _build_rate_limit_error(
    spec: ActionSpec | None,
    decision: RateLimitDecision,
) -> AgentErrorResponse:
    example = spec.example_payload if spec is not None else None
    return AgentErrorResponse(
        error_code="RATE_LIMIT_EXCEEDED",
        message=(
            f"Tenant rate limit of {decision.limit} burst requests exceeded; "
            f"retry after {decision.retry_after_seconds}s."
        ),
        action_name=spec.name if spec is not None else None,
        field_hints=[
            FieldErrorHint(
                field="headers.X-Org-Id",
                issue="Per-tenant token bucket exhausted",
                expected_type=f"<= {decision.limit} burst requests",
                constraints={
                    "limit": decision.limit,
                    "remaining": 0,
                    "retry_after_seconds": decision.retry_after_seconds,
                },
                suggested_fix=f"Wait at least {decision.retry_after_seconds}s before retrying.",
                example_value=decision.retry_after_seconds,
            )
        ],
        retry_example=example,
        retry_after_seconds=int(decision.retry_after_seconds),
        recovery_suggestion=(
            f"Respect Retry-After ({decision.retry_after_seconds}s) with exponential backoff and retry."
        ),
    )


def _attach_optional_rate_headers(response: Response, decision: RateLimitDecision | None) -> Response:
    return apply_rate_limit_headers(response, decision) if decision is not None else response


def _extract_rpc_meta_dict(raw_bytes: bytes) -> dict[str, Any] | None:
    parsed = _try_parse_raw_dict(raw_bytes)
    params = parsed.get("params") if isinstance(parsed, dict) else None
    meta = params.get("_meta") if isinstance(params, dict) else None
    return meta if isinstance(meta, dict) else None


def _extract_rpc_meta_org(raw_bytes: bytes) -> str:
    meta = _extract_rpc_meta_dict(raw_bytes)
    raw_org = meta.get("X-Org-Id") if meta is not None else None
    return normalize_org_id(str(raw_org)) if raw_org is not None else "default"


def _resolve_rpc_rate_org(request: AnyRequest, org_id: str, raw_bytes: bytes, has_api_keys: bool) -> str:
    if has_api_keys or _clean_optional_header(request.headers.get("X-Org-Id")) is not None:
        return org_id
    return _extract_rpc_meta_org(raw_bytes)


def _resolve_metrics_org(
    request: AnyRequest,
    api_keys: dict[str, str] | None,
    jwt_verifier: JWTVerifier | None = None,
) -> str | None:
    if api_keys is not None or jwt_verifier is not None:
        return authenticate_request_org(request, api_keys, jwt_verifier=jwt_verifier)
    query_org = _clean_optional_header(request.query_params.get("org_id"))
    if query_org is not None:
        return query_org
    return _clean_optional_header(request.headers.get("X-Org-Id"))


_DURATION_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*(ms|s|m|h|d)?\s*$", re.IGNORECASE)
_DURATION_UNIT_SECONDS = {"ms": 0.001, "s": 1.0, "m": 60.0, "h": 3600.0, "d": 86400.0}


def _duration_string_seconds(text: str, field: str) -> float:
    match = _DURATION_RE.match(text)
    if match is None:
        raise ValueError(
            f"Invalid duration {text!r} for {field}. "
            "Use seconds or '<number><ms|s|m|h|d>' (e.g. '15m', '500ms')."
        )
    return float(match.group(1)) * _DURATION_UNIT_SECONDS[(match.group(2) or "s").lower()]


def _coerce_duration_seconds(value: float | str | timedelta, *, field: str) -> float:
    """Accept seconds (float/int), '<number><ms|s|m|h|d>' strings, or timedelta."""
    if isinstance(value, bool):
        raise ValueError(f"{field} must be a positive duration, got {value!r}")
    if isinstance(value, timedelta):
        seconds = value.total_seconds()
    elif isinstance(value, str):
        seconds = _duration_string_seconds(value, field)
    else:
        seconds = float(value)
    if not math.isfinite(seconds) or seconds <= 0:
        raise ValueError(f"{field} must be > 0, got {value!r}")
    return seconds


def _validate_action_timeout(timeout: float | str | timedelta | None) -> float | None:
    if timeout is None:
        return None
    return _coerce_duration_seconds(timeout, field="action_timeout_seconds")


def _build_action_timeout_error(spec: ActionSpec, timeout_seconds: float | None) -> AgentErrorResponse:
    limit_label = f"{timeout_seconds}s" if timeout_seconds is not None else "configured limit"
    return AgentErrorResponse(
        error_code="ACTION_TIMEOUT",
        message=f"Action '{spec.name}' timed out after {limit_label}.",
        action_name=spec.name,
        field_hints=[],
        retry_example=spec.example_payload,
        recovery_suggestion=(
            "Retry with the same Idempotency-Key once downstream latency recovers, "
            "or reduce request scope."
        ),
    )


def _copy_api_keys(api_keys: dict[str, str] | None) -> dict[str, str] | None:
    return dict(api_keys) if api_keys is not None else None


def _prefix_adapter_errors(exc: ValidationError, prefix: tuple[str, ...]) -> list[dict[str, Any]]:
    prefixed: list[dict[str, Any]] = []
    for raw_err in exc.errors():
        err_copy: dict[str, Any] = dict(raw_err)
        raw_loc: tuple[Any, ...] = tuple(err_copy.get("loc", ()))
        err_copy["loc"] = (*prefix, *raw_loc)
        prefixed.append(err_copy)
    return prefixed


def _validate_single_adapter(
    adapter: TypeAdapter[Any],
    raw_val: Any,
    loc_prefix: tuple[str, ...],
    errors: list[dict[str, Any]],
) -> Any:
    try:
        validated = adapter.validate_python(raw_val)
        return adapter.dump_python(validated, mode="json")
    except ValidationError as exc:
        errors.extend(_prefix_adapter_errors(exc, loc_prefix))
        return raw_val


def _validate_path_params(
    spec: ActionSpec,
    path_params: dict[str, str],
    errors: list[dict[str, Any]],
) -> dict[str, Any]:
    validated_path: dict[str, Any] = dict(path_params)
    for name, raw_val in path_params.items():
        validator = spec.param_validators.get(name)
        if isinstance(validator, TypeAdapter):
            validated_path[name] = _validate_single_adapter(validator, raw_val, ("path", name), errors)
    return validated_path


def _validate_single_query_param(
    name: str,
    entry: Any,
    raw_query: dict[str, str],
    validated_query: dict[str, Any],
    errors: list[dict[str, Any]],
) -> None:
    if not isinstance(entry, tuple):
        return
    adapter, is_required = entry
    if name in raw_query:
        validated_query[name] = _validate_single_adapter(adapter, raw_query[name], ("query", name), errors)
    elif is_required:
        errors.append({"type": "missing", "loc": ("query", name), "msg": "Field required", "input": None})


def _validate_query_params(
    spec: ActionSpec,
    raw_query: dict[str, str],
    errors: list[dict[str, Any]],
) -> dict[str, Any]:
    validated_query: dict[str, Any] = dict(raw_query)
    for name in sorted(spec.query_params):
        _validate_single_query_param(name, spec.param_validators.get(name), raw_query, validated_query, errors)
    return validated_query


def _validate_body_model(
    spec: ActionSpec,
    body_dict: dict[str, Any],
    errors: list[dict[str, Any]],
) -> dict[str, Any]:
    if spec.input_model is None:
        return dict(body_dict)
    try:
        instance = spec.input_model.model_validate(body_dict)
        return dict(instance.model_dump(mode="json"))
    except ValidationError as exc:
        errors.extend(dict(e) for e in exc.errors())
        return dict(body_dict)


def _validate_request_inputs(
    spec: ActionSpec,
    path_params: dict[str, str],
    raw_query: dict[str, str],
    body_dict: dict[str, Any],
) -> tuple[dict[str, Any], AgentErrorResponse | None]:
    errors: list[dict[str, Any]] = []
    validated_path = _validate_path_params(spec, path_params, errors)
    validated_query = _validate_query_params(spec, raw_query, errors)
    validated_body = _validate_body_model(spec, body_dict, errors)
    if errors:
        merged_raw = {**raw_query, **body_dict, **path_params}
        return {}, build_validation_error_response(errors, spec=spec, raw_body=merged_raw)
    return {**validated_query, **validated_body, **validated_path}, None


def _build_internal_error(error_code: str, message: str, spec: ActionSpec) -> AgentErrorResponse:
    return AgentErrorResponse(
        error_code=error_code,
        message=message,
        action_name=spec.name,
        field_hints=[],
        retry_example=spec.example_payload,
        recovery_suggestion="Inspect server logs or retry once transient failure resolves.",
    )


def _build_dry_run_required_error(spec: ActionSpec, validated_payload: dict[str, Any]) -> AgentErrorResponse:
    return AgentErrorResponse(
        error_code="DRY_RUN_REQUIRED",
        message=(
            f"Action '{spec.name}' is marked destructive/high-risk and requires "
            "an X-Dry-Run: true preview before live execution."
        ),
        action_name=spec.name,
        field_hints=[
            FieldErrorHint(
                field="headers.X-Dry-Run",
                issue="Live execution attempted before dry-run preview",
                expected_type="string ('true')",
                allowed_values=["true"],
                suggested_fix=(
                    "Call this exact endpoint first with header 'X-Dry-Run: true' "
                    "to inspect the DryRunPreview, then repeat without X-Dry-Run."
                ),
                example_value="true",
            )
        ],
        retry_example=validated_payload,
        recovery_suggestion=(
            "Send the identical request with header 'X-Dry-Run: true' first, "
            "verify planned_changes, and then re-send without X-Dry-Run."
        ),
    )


def _build_payload_mismatch_error(
    spec: ActionSpec,
    idempotency_key: str,
    existing: StoredIdempotencyRecord,
    incoming_payload: dict[str, Any],
) -> AgentErrorResponse:
    diff = compute_payload_diff(existing.request_payload, incoming_payload)
    changed_fields: list[str] = list(diff["changed_fields"])
    fields_summary = ", ".join(changed_fields) if changed_fields else "request parameters"
    return AgentErrorResponse(
        error_code="IDEMPOTENCY_KEY_PAYLOAD_MISMATCH",
        message=(
            f"Idempotency-Key '{idempotency_key}' was already used with a "
            f"different request payload on action '{existing.action_name}' "
            f"(changed_fields: {fields_summary})."
        ),
        action_name=spec.name,
        field_hints=[
            FieldErrorHint(
                field="headers.Idempotency-Key",
                issue=f"Reused Idempotency-Key with modified parameters ({fields_summary})",
                expected_type="string (unique UUID or deterministic key)",
                constraints={"diff": diff},
                suggested_fix=(
                    f"Generate a new Idempotency-Key for modified fields ({fields_summary}), "
                    "or resend the original payload."
                ),
                example_value=f"{idempotency_key}-v2",
            )
        ],
        retry_example=redact_sensitive_data(existing.request_payload),
        recovery_suggestion="Supply a fresh Idempotency-Key header for new mutations or match original parameters.",
    )


def _build_rolled_back_conflict_error(spec: ActionSpec, idempotency_key: str) -> AgentErrorResponse:
    return AgentErrorResponse(
        error_code="IDEMPOTENCY_KEY_ALREADY_ROLLED_BACK",
        message=f"Idempotency-Key '{idempotency_key}' was already rolled back and cannot be reused.",
        action_name=spec.name,
        field_hints=[
            FieldErrorHint(
                field="headers.Idempotency-Key",
                issue="Idempotency-Key is in terminal ROLLED_BACK state",
                expected_type="string (fresh UUID)",
                suggested_fix="Supply a brand-new Idempotency-Key to re-execute this action.",
                example_value=f"{idempotency_key}-retry",
            )
        ],
        retry_example=spec.example_payload,
        recovery_suggestion="Generate a fresh Idempotency-Key before retrying a rolled-back mutation.",
    )


def _build_in_flight_conflict_error(spec: ActionSpec | None, idempotency_key: str) -> AgentErrorResponse:
    return AgentErrorResponse(
        error_code="IDEMPOTENCY_KEY_IN_FLIGHT",
        message=f"Idempotency-Key '{idempotency_key}' is currently in flight on another worker.",
        action_name=spec.name if spec else None,
        field_hints=[
            FieldErrorHint(
                field="headers.Idempotency-Key",
                issue="Concurrent execution already holds an active IN_FLIGHT lease",
                expected_type="string",
                suggested_fix="Wait briefly and retry with the same Idempotency-Key to receive the cached result.",
                example_value=idempotency_key,
            )
        ],
        retry_example=spec.example_payload if spec else None,
        recovery_suggestion="Wait for the active request to complete and retry.",
    )


def _reservation_conflict_response(
    outcome: ReservationOutcome,
    spec: ActionSpec,
    idempotency_key: str | None,
    validated_payload: dict[str, Any],
) -> tuple[int, AgentErrorResponse]:
    key_str = idempotency_key or ""
    if outcome.state == "DRY_RUN_MISSING":
        return 428, _build_dry_run_required_error(spec, validated_payload)
    if outcome.state == "CONFLICT_ROLLED_BACK":
        return 409, _build_rolled_back_conflict_error(spec, key_str)
    if outcome.state == "CONFLICT_IN_FLIGHT":
        return 409, _build_in_flight_conflict_error(spec, key_str)
    assert outcome.record is not None
    return 409, _build_payload_mismatch_error(spec, key_str, outcome.record, validated_payload)


def _is_bodyless_status(status_code: int) -> bool:
    return status_code in (204, 304) or status_code < 200


def _clean_media_type(response: Response) -> str:
    raw_ct = response.media_type or response.headers.get("content-type") or "application/json"
    return raw_ct.split(";")[0].strip() or "application/json"


def _extract_preserved_headers(raw_headers: Sequence[tuple[bytes, bytes]]) -> list[tuple[str, str]]:
    preserved: list[tuple[str, str]] = []
    for k_bytes, v_bytes in raw_headers:
        if k_bytes.lower() not in _FILTERED_RESP_HEADERS:
            preserved.append((k_bytes.decode("latin-1"), v_bytes.decode("latin-1")))
    return preserved


def _extract_replay_headers(raw_headers: Sequence[tuple[bytes, bytes]]) -> list[tuple[str, str]]:
    """T0.8: headers safe to persist for idempotent replay (allowlist, not blocklist)."""
    replayable: list[tuple[str, str]] = []
    for k_bytes, v_bytes in raw_headers:
        if _is_replayable_header(k_bytes):
            replayable.append((k_bytes.decode("latin-1"), v_bytes.decode("latin-1")))
    return replayable


def _append_stored_headers(resp: Response, headers: Sequence[tuple[str, str]]) -> None:
    for key, val in headers:
        resp.raw_headers.append((key.encode("latin-1"), val.encode("latin-1")))


def _resolve_replay_bytes(record: StoredIdempotencyRecord) -> bytes:
    if _is_bodyless_status(record.status_code):
        return b""
    if record.response_raw_bytes is not None:
        return record.response_raw_bytes
    if record.response_body is not None:
        return json.dumps(record.response_body).encode("utf-8")
    return b""


def _build_replay_http_response(record: StoredIdempotencyRecord) -> Response:
    bodyless = _is_bodyless_status(record.status_code)
    media_type = None if bodyless else (record.response_media_type or "application/json")
    resp = Response(
        content=_resolve_replay_bytes(record),
        status_code=record.status_code,
        media_type=media_type,
    )
    _append_stored_headers(resp, record.response_headers)
    resp.headers["X-Idempotent-Replay"] = "true"
    return resp


def _coerce_chunk_bytes(chunk: Any) -> bytes:
    if isinstance(chunk, bytes):
        return chunk
    if isinstance(chunk, memoryview):
        return bytes(chunk)
    return str(chunk).encode("utf-8")


async def _read_response_bytes(response: Response) -> bytes:
    iterator = getattr(response, "body_iterator", None)
    if iterator is None:
        body = getattr(response, "body", b"")
        return body if isinstance(body, bytes) else bytes(body)
    chunks: list[bytes] = []
    async for chunk in iterator:
        chunks.append(_coerce_chunk_bytes(chunk))
    return b"".join(chunks)


def _decode_response_body_for_store(status_code: int, raw_bytes: bytes) -> Any:
    if _is_bodyless_status(status_code) or not raw_bytes:
        return None
    try:
        return json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return {"raw": raw_bytes.decode("utf-8", errors="replace")}


def _build_live_buffered_response(
    original: Response,
    raw_bytes: bytes,
    preserved_headers: list[tuple[str, str]],
    media_type: str,
    has_idempotency_key: bool,
) -> Response:
    bodyless = _is_bodyless_status(original.status_code)
    rebuilt = Response(
        content=b"" if bodyless else raw_bytes,
        status_code=original.status_code,
        media_type=None if bodyless else media_type,
        background=original.background,
    )
    _append_stored_headers(rebuilt, preserved_headers)
    if has_idempotency_key:
        rebuilt.headers["X-Idempotent-Replay"] = "false"
    return rebuilt


def _preview_from_dict(spec: ActionSpec, data: dict[str, Any]) -> DryRunPreview:
    return DryRunPreview(
        action_name=spec.name,
        would_succeed=bool(data.get("would_succeed", True)),
        summary=str(data.get("summary", f"Dry-run preview for {spec.name} succeeded.")),
        planned_changes=list(data.get("planned_changes", [])),
        state_diff=dict(data.get("state_diff", {})),
        side_effects=list(data.get("side_effects", spec.side_effects)),
        reversible=spec.rollback_fn is not None or spec.read_only,
        reversibility=spec.reversibility,
        rollback_confidence=spec.rollback_confidence,
        external_side_effect=spec.external_side_effect,
        warnings=list(data.get("warnings", [])),
    )


def _build_default_preview(
    spec: ActionSpec,
    validated_payload: dict[str, Any],
    pre_snapshot: dict[str, Any],
) -> DryRunPreview:
    warnings: list[str] = []
    if spec.destructive:
        warnings.append(
            f"Action '{spec.name}' is destructive; ensure Idempotency-Key is set so rollback remains available."
        )
    return DryRunPreview(
        action_name=spec.name,
        would_succeed=True,
        summary=(
            f"Dry-run validated for '{spec.name}' ({spec.method} {spec.path}). "
            "No database mutations were committed."
        ),
        planned_changes=[f"{spec.method} {spec.path} with parameters {validated_payload}"],
        state_diff={"before": pre_snapshot, "proposed_input": validated_payload},
        side_effects=list(spec.side_effects),
        reversible=spec.rollback_fn is not None or spec.read_only,
        reversibility=spec.reversibility,
        rollback_confidence=spec.rollback_confidence,
        external_side_effect=spec.external_side_effect,
        warnings=warnings,
    )


def _build_mcp_tool_definition(spec: ActionSpec) -> MCPToolDefinition:
    optional_headers = ["X-Org-Id", "X-Dry-Run", "X-Agent-Transaction-Id"]
    if not spec.read_only:
        optional_headers.insert(0, "Idempotency-Key")
    required_headers = ["X-Dry-Run (required prior to live mutation)"] if spec.require_dry_run else []
    return MCPToolDefinition(
        name=spec.name,
        description=spec.description,
        method=spec.method,
        path=spec.path,
        inputSchema=spec.input_schema,
        outputSchema=spec.output_schema,
        annotations=MCPToolAnnotations(
            readOnlyHint=spec.read_only,
            destructiveHint=spec.destructive,
            idempotentHint=spec.idempotent,
            openWorldHint=False,
            supportsDryRun=True,
            supportsRollback=spec.rollback_fn is not None,
        ),
        reversibility=spec.reversibility,
        rollbackConfidence=spec.rollback_confidence,
        externalSideEffect=spec.external_side_effect,
        requiredHeaders=required_headers,
        optionalHeaders=optional_headers,
        examplePayload=spec.example_payload,
    )


def _format_action_flags(spec: ActionSpec) -> str:
    flags = ["read-only" if spec.read_only else "mutating"]
    if spec.destructive:
        flags.append("destructive")
    if spec.require_dry_run:
        flags.append("requires-dry-run-first")
    if spec.rollback_fn is not None:
        flags.append("rollback-supported")
    flags.append(f"reversibility:{spec.reversibility}")
    if spec.external_side_effect:
        flags.append("external-side-effects")
    return ", ".join(flags)


def _format_action_markdown(spec: ActionSpec) -> list[str]:
    section = [
        f"### `{spec.name}` ({spec.method} `{spec.path}`) [{_format_action_flags(spec)}]",
        spec.description,
    ]
    if spec.example_payload:
        section.append(f"- **Example Payload:** `{json.dumps(spec.example_payload, sort_keys=True)}`")
    if spec.side_effects:
        section.append(f"- **Side Effects:** {', '.join(spec.side_effects)}")
    section.append(
        f"- **Reversibility:** `{spec.reversibility}` "
        f"(rollback confidence {spec.rollback_confidence:.2f}"
        + (", includes external side effects" if spec.external_side_effect else "")
        + ")"
    )
    section.append("")
    return section


def _rollback_http_response(result: RollbackResult) -> JSONResponse:
    status_code = 500 if result.status == "partial_failure" else 200
    return JSONResponse(status_code=status_code, content=result.model_dump())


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
    ) -> None:
        self.app_name = app_name
        self.app_version = app_version
        self.base_url = base_url.rstrip("/")
        self.description = description
        self.enable_global_rollback = enable_global_rollback
        self.dry_run_ttl_seconds = _coerce_duration_seconds(
            dry_run_ttl_seconds, field="dry_run_ttl_seconds"
        )
        self.in_flight_ttl_seconds = _coerce_duration_seconds(
            in_flight_ttl_seconds, field="in_flight_ttl_seconds"
        )
        self.api_keys = _copy_api_keys(api_keys)
        self.jwt_verifier = jwt_verifier
        self.action_timeout_seconds = _validate_action_timeout(action_timeout_seconds)
        self._started_mono = time.monotonic()
        self.max_body_bytes = max_body_bytes
        self.mode: GatewayMode = resolve_gateway_mode(mode)
        self.enable_console = enable_console
        self.rate_limiter: TenantRateLimiter | None = _resolve_rate_limiter(rate_limit_rps, rate_limit_burst)
        self.store: IdempotencyStore = _resolve_store(
            store, db_path, self.dry_run_ttl_seconds, self.in_flight_ttl_seconds
        )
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
        """Asynchronously close the shared RPC client and underlying SQLite store."""
        if self._rpc_client is not None and not self._rpc_client.is_closed:
            await self._rpc_client.aclose()
        self._rpc_client = None
        self.store.close()

    def close(self) -> None:
        """Synchronously close the shared RPC client and underlying SQLite store."""
        _close_rpc_client_sync(self._rpc_client)
        self._rpc_client = None
        self.store.close()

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
        self._routes_cache_valid = False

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
        apply_error_contract(err_resp, 422)
        resp = JSONResponse(status_code=422, content=err_resp.model_dump())
        return _maybe_apply_gateway_headers(request.url.path, resp)

    async def _handle_agent_action_error(self, request: AnyRequest, exc: Exception) -> Response:
        spec = self._lookup_request_spec(request)
        assert isinstance(exc, AgentActionError)
        err_resp = build_action_error_response(exc, spec=spec)
        request.state.agent_error_code = err_resp.error_code
        request.state.is_agent_error = True
        trace_id = getattr(request.state, "trace_id", None)
        apply_error_contract(err_resp, exc.status_code, trace_id=trace_id)
        resp = JSONResponse(status_code=exc.status_code, content=err_resp.model_dump())
        if exc.status_code >= 500 and trace_id:
            resp.headers["X-Agent-Trace-Id"] = trace_id
        return _maybe_apply_gateway_headers(request.url.path, resp)

    def _auth_org(self, request: AnyRequest) -> str:
        return authenticate_request_org(request, self.api_keys, jwt_verifier=self.jwt_verifier)

    async def _get_health_endpoint(self) -> Response:
        self.refresh_routes()
        healthy = self.store.ping()
        payload = MCPHealthResponse(
            status="ok" if healthy else "degraded",
            app_name=self.app_name,
            app_version=self.app_version,
            mode=self.mode,
            store_backend=type(self.store).__name__,
            store_healthy=healthy,
            registered_actions=len(self._actions),
            uptime_seconds=round(max(0.0, time.monotonic() - self._started_mono), 3),
        )
        code = 200 if healthy else 503
        return apply_security_headers(JSONResponse(status_code=code, content=payload.model_dump()))

    async def _get_llms_txt_endpoint(self) -> Response:
        self.refresh_routes()
        return apply_security_headers(PlainTextResponse(content=self.generate_llms_txt()))

    async def _get_mcp_tools_endpoint(self) -> Response:
        self.refresh_routes()
        manifest = self.generate_mcp_manifest()
        return apply_security_headers(JSONResponse(status_code=200, content=manifest.model_dump()))

    async def _get_diagnostics_endpoint(self, request: AnyRequest) -> Response:
        org_id = self._auth_org(request)
        diagnostics = self.telemetry.get_diagnostics(org_id)
        diagnostics.actions_by_reversibility = self._reversibility_coverage()
        return apply_security_headers(JSONResponse(status_code=200, content=diagnostics.model_dump()))

    def _reversibility_coverage(self) -> dict[str, int]:
        """Registered-action counts by reversibility class (coverage, never a flat %)."""
        coverage = {"reversible": 0, "compensatable": 0, "irreversible": 0}
        for spec in self._actions.values():
            coverage[spec.reversibility] += 1
        return coverage

    async def _get_metrics_endpoint(self, request: AnyRequest) -> Response:
        org_id = _resolve_metrics_org(request, self.api_keys, self.jwt_verifier)
        body = self.telemetry.render_prometheus_metrics(org_id=org_id)
        resp = PlainTextResponse(content=body, media_type="text/plain; version=0.0.4; charset=utf-8")
        return apply_security_headers(resp)

    async def _get_records_endpoint(self, request: AnyRequest) -> Response:
        org_id = self._auth_org(request)
        limit = parse_records_limit(request.query_params.get("limit"))
        payload = build_records_payload(self.store, org_id, limit=limit)
        return apply_security_headers(JSONResponse(status_code=200, content=payload))

    async def _get_approvals_endpoint(self, request: AnyRequest) -> Response:
        org_id = self._auth_org(request)
        payload = build_approvals_payload(self.store, org_id)
        return apply_security_headers(JSONResponse(status_code=200, content=payload))

    async def _get_console_endpoint(self) -> Response:
        if not self.enable_console:
            err = _build_console_disabled_error()
            apply_error_contract(err, 404)
            return apply_security_headers(JSONResponse(status_code=404, content=err.model_dump()))
        self.refresh_routes()
        return apply_security_headers(HTMLResponse(content=render_console_html(self)), is_html_console=True)

    def _check_rpc_rate_limit(
        self,
        request: AnyRequest,
        org_id: str,
        raw_bytes: bytes,
    ) -> tuple[RateLimitDecision | None, Response | None]:
        if self.rate_limiter is None:
            return None, None
        has_auth = self.api_keys is not None or self.jwt_verifier is not None
        eff_org = _resolve_rpc_rate_org(request, org_id, raw_bytes, has_auth)
        decision = self.rate_limiter.check(eff_org)
        if decision.allowed:
            return decision, None
        err = _build_rate_limit_error(None, decision)
        apply_error_contract(err, 429, retry_after_seconds=int(decision.retry_after_seconds))
        resp = apply_rate_limit_headers(JSONResponse(status_code=429, content=err.model_dump()), decision)
        return decision, apply_security_headers(resp)

    async def _post_mcp_rpc_endpoint(self, request: AnyRequest) -> Response:
        org_id = self._auth_org(request)
        raw_bytes = await request.body()
        if len(raw_bytes) > self.max_body_bytes:
            err = _build_payload_too_large_error(None, len(raw_bytes), self.max_body_bytes)
            apply_error_contract(err, 413)
            return apply_security_headers(JSONResponse(status_code=413, content=err.model_dump()))
        decision, rl_err = self._check_rpc_rate_limit(request, org_id, raw_bytes)
        if rl_err is not None:
            return rl_err
        resp = await handle_mcp_rpc(self, request)
        return apply_security_headers(_attach_optional_rate_headers(resp, decision))

    async def _preview_rollback_by_key_endpoint(self, idempotency_key: str, request: AnyRequest) -> Response:
        org_id = self._auth_org(request)
        preview = self.preview_rollback(idempotency_key, org_id=org_id)
        return apply_security_headers(JSONResponse(status_code=200, content=preview.model_dump()))

    async def _rollback_by_key_endpoint(self, idempotency_key: str, request: AnyRequest) -> Response:
        org_id = self._auth_org(request)
        result = await self.rollback(idempotency_key, org_id=org_id)
        return apply_security_headers(_rollback_http_response(result))

    async def _preview_transaction_rollback_endpoint(self, transaction_id: str, request: AnyRequest) -> Response:
        org_id = self._auth_org(request)
        preview = self.preview_transaction_rollback(transaction_id, org_id=org_id)
        return apply_security_headers(JSONResponse(status_code=200, content=preview.model_dump()))

    async def _rollback_transaction_endpoint(self, transaction_id: str, request: AnyRequest) -> Response:
        org_id = self._auth_org(request)
        result = await self.rollback_transaction(transaction_id, org_id=org_id)
        return apply_security_headers(_rollback_http_response(result))

    async def _rollback_all_endpoint(self, request: AnyRequest) -> Response:
        org_id = self._auth_org(request)
        result = await self.rollback_all(org_id=org_id)
        return apply_security_headers(_rollback_http_response(result))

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
        return _ActionContext(
            spec=spec,
            org_id=org_id,
            is_dry_run=is_dry_run,
            idempotency_key=idem_key,
            transaction_id=tx_id,
            trace_id=trace_id,
            started_at=time.perf_counter(),
        )

    def _authenticate_action_context(
        self,
        request: AnyRequest,
        spec: ActionSpec,
    ) -> tuple[_ActionContext, Response | None]:
        try:
            org_id = self._auth_org(request)
        except AgentActionError as exc:
            ctx = self._build_action_context(request, spec, org_id="unauthenticated")
            err_resp = build_action_error_response(exc, spec=spec)
            resp = self._finalize_error_model(ctx, exc.status_code, err_resp)
            return ctx, apply_security_headers(resp)
        return self._build_action_context(request, spec, org_id=org_id), None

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
        retry_after = (
            self.in_flight_ttl_seconds
            if err_resp.error_code == "IDEMPOTENCY_KEY_IN_FLIGHT"
            else None
        )
        apply_error_contract(
            err_resp,
            status_code,
            trace_id=ctx.trace_id,
            retry_after_seconds=int(retry_after) if retry_after is not None else None,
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
        validated_payload: dict[str, Any],
        fingerprint: str,
    ) -> Response:
        try:
            preview = await self._execute_dry_run(ctx.spec, validated_payload)
        except AgentActionError as exc:
            return self._finalize_error_model(ctx, exc.status_code, build_action_error_response(exc, spec=ctx.spec))
        except Exception as exc:
            err = _build_internal_error("DRY_RUN_FAILED", f"Dry-run failed for '{ctx.spec.name}': {exc}", ctx.spec)
            return self._finalize_error_model(ctx, 500, err)
        self.store.record_dry_run_approval(fingerprint, org_id=ctx.org_id)
        preview.state_diff = redact_sensitive_data(preview.state_diff)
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
            err = build_action_error_response(exc, spec=ctx.spec)
            request.state.agent_error_code = err.error_code
            request.state.is_agent_error = True
            apply_error_contract(err, exc.status_code, trace_id=ctx.trace_id)
            return JSONResponse(status_code=exc.status_code, content=err.model_dump())
        except Exception as exc:
            err = _build_internal_error(
                "INTERNAL_ACTION_ERROR",
                f"Unhandled exception in action '{ctx.spec.name}': {exc}",
                ctx.spec,
            )
            request.state.agent_error_code = err.error_code
            request.state.is_agent_error = True
            apply_error_contract(err, 500, trace_id=ctx.trace_id)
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
            return self._finalize_error_model(ctx, 504, _build_action_timeout_error(ctx.spec, self.action_timeout_seconds))
        except AgentActionError as exc:
            return self._finalize_error_model(ctx, exc.status_code, build_action_error_response(exc, spec=ctx.spec))
        except Exception as exc:
            err = _build_internal_error(
                "INTERNAL_ACTION_ERROR",
                f"Unhandled exception in action '{ctx.spec.name}': {exc}",
                ctx.spec,
            )
            return self._finalize_error_model(ctx, 500, err)
        err_code: str | None = getattr(request.state, "agent_error_code", None)
        is_agent_err = bool(getattr(request.state, "is_agent_error", False))
        return self._finalize_action_response(ctx, response, error_code=err_code, is_agent_error=is_agent_err)

    def _abort_reserved_execution(
        self,
        ctx: _ActionContext,
        outcome: ReservationOutcome,
        fingerprint: str,
    ) -> None:
        self.store.abort_execution(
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
            return None, (exc.status_code, build_action_error_response(exc, spec=ctx.spec))
        except Exception as exc:
            err = _build_internal_error(
                "SNAPSHOT_FAILED",
                f"Pre-execution snapshot failed for '{ctx.spec.name}': {exc}",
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
        self.store.commit_execution(
            org_id=ctx.org_id,
            idempotency_key=ctx.idempotency_key,
            lease_token=outcome.lease_token,
            pre_state_snapshot=pre_snapshot,
            status_code=response.status_code,
            response_body=parsed_body,
            response_media_type=media_type,
            response_headers=replay_headers,
            response_raw_bytes=raw_bytes,
        )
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
            self._abort_reserved_execution(ctx, outcome, fingerprint)
            assert snap_err is not None
            return self._finalize_error_model(ctx, snap_err[0], snap_err[1])
        try:
            response = await self._call_next_with_timeout(request, call_next)
        except TimeoutError:
            self._abort_reserved_execution(ctx, outcome, fingerprint)
            err = _build_action_timeout_error(ctx.spec, self.action_timeout_seconds)
            return self._finalize_error_model(ctx, 504, err)
        except Exception as exc:
            self._abort_reserved_execution(ctx, outcome, fingerprint)
            return self._finalize_downstream_exception(ctx, exc)
        return await self._finalize_mutation_response(
            ctx, request, outcome, fingerprint, validated_payload, pre_snapshot, response
        )

    def _finalize_downstream_exception(self, ctx: _ActionContext, exc: Exception) -> Response:
        if isinstance(exc, AgentActionError):
            return self._finalize_error_model(ctx, exc.status_code, build_action_error_response(exc, spec=ctx.spec))
        err = _build_internal_error(
            "INTERNAL_ACTION_ERROR",
            f"Unhandled exception in action '{ctx.spec.name}': {exc}",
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
            self._abort_reserved_execution(ctx, outcome, fingerprint)
            err_code: str | None = getattr(request.state, "agent_error_code", None)
            is_agent_err = bool(getattr(request.state, "is_agent_error", False))
            return self._finalize_action_response(ctx, response, error_code=err_code, is_agent_error=is_agent_err)
        if 200 <= response.status_code < 300:
            return await self._commit_and_rebuild_2xx(
                ctx, request, outcome, fingerprint, validated_payload, pre_snapshot, response
            )
        self._abort_reserved_execution(ctx, outcome, fingerprint)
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
            outcome = self.store.reserve_execution(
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
            return await self._handle_dry_run_request(ctx, validated_payload, fingerprint)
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

    def _check_action_rate_limit(
        self,
        ctx: _ActionContext,
        request: AnyRequest,
    ) -> tuple[RateLimitDecision | None, Response | None]:
        if self.rate_limiter is None or request.url.hostname == "agent-rpc.internal":
            return None, None
        decision = self.rate_limiter.check(ctx.org_id)
        if decision.allowed:
            return decision, None
        err = _build_rate_limit_error(ctx.spec, decision)
        return decision, apply_rate_limit_headers(self._finalize_error_model(ctx, 429, err), decision)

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

    def _load_single_rollback_records(self, org: str, idempotency_key: str) -> list[StoredIdempotencyRecord]:
        record = self.store.get(idempotency_key, org_id=org)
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
            return None, f"{record.action_name}: {exc}"
        return (res if isinstance(res, dict) else restored_info), None

    def _commit_rollback_prefix(self, org: str, completed_keys: list[str]) -> None:
        if completed_keys:
            self.store.mark_rolled_back_batch(completed_keys, org_id=org)
            self.telemetry.record_rollbacks(org, len(completed_keys))

    async def _run_rollback_loop(
        self,
        org: str,
        records: list[StoredIdempotencyRecord],
        *,
        idempotency_key: str | None,
        transaction_id: str | None,
    ) -> RollbackResult:
        completed_keys: list[str] = []
        actions: list[str] = []
        snapshots: list[dict[str, Any]] = []
        completed_steps: list[str] = []
        failed_steps: list[RollbackStepError] = []
        fallback_tx = records[0].transaction_id if idempotency_key else None
        eff_tx_id = transaction_id if transaction_id is not None else fallback_tx
        for record in records:
            restored, err_msg = await self._invoke_rollback_step(record)
            if err_msg is not None or restored is None:
                self._commit_rollback_prefix(org, completed_keys)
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
        self._commit_rollback_prefix(org, completed_keys)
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
        loader: Callable[[], list[StoredIdempotencyRecord]],
        *,
        idempotency_key: str | None = None,
        transaction_id: str | None = None,
    ) -> RollbackResult:
        async with _hold_keyed_lock(self._rollback_locks, org):
            records = loader()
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
            )

    def preview_rollback(self, idempotency_key: str, org_id: str = "default") -> RollbackPreview:
        """Build a non-destructive rollback preview for a single Idempotency-Key."""
        org = normalize_org_id(org_id)
        self.refresh_routes()
        records = self._load_single_rollback_records(org, idempotency_key)
        return build_rollback_preview(org, records, self._actions, idempotency_key=idempotency_key)

    def preview_transaction_rollback(self, transaction_id: str, org_id: str = "default") -> RollbackPreview:
        """Build a non-destructive LIFO rollback preview for a multi-step transaction."""
        org = normalize_org_id(org_id)
        self.refresh_routes()
        records = self.store.get_transaction_records(transaction_id, org_id=org)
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
            partial(self.store.get_transaction_records, transaction_id, org_id=org),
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
            partial(self.store.list_active_records_lifo, org_id=org),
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
            "## Available Agent Actions",
            "",
        ]
        for spec in self._actions.values():
            lines.extend(_format_action_markdown(spec))
        return "\n".join(lines).strip() + "\n"
