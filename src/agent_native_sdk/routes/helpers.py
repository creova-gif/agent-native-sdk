"""Private route-pipeline helpers extracted from sdk.py (T9 routes/ package).

These are module-private helpers shared by the middleware pipeline, endpoint
handlers, and rollback orchestration. They are not part of the public API.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import math
import re
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING, Any

import httpx
from fastapi import Request
from fastapi.responses import JSONResponse
from pydantic import TypeAdapter, ValidationError
from starlette.responses import Response

from agent_native_sdk.diff import compute_payload_diff
from agent_native_sdk.errors import (
    build_validation_error_response,
)
from agent_native_sdk.jwt_auth import JWTVerifier
from agent_native_sdk.models import (
    ActionSpec,
    AgentErrorResponse,
    DryRunPreview,
    FieldErrorHint,
    MCPToolAnnotations,
    MCPToolDefinition,
    RollbackResult,
    normalize_org_id,
)
from agent_native_sdk.security import (
    RateLimitDecision,
    TenantRateLimiter,
    apply_rate_limit_headers,
    apply_security_headers,
    authenticate_request_org,
    redact_sensitive_data,
)
from agent_native_sdk.store import (
    IdempotencyStore,
    ReservationOutcome,
    SQLiteIdempotencyStore,
    StoredIdempotencyRecord,
)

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
    return not (lowered in _REPLAY_X_DENY_EXACT or any(s in lowered for s in _REPLAY_X_DENY_SUBSTRINGS))


@dataclass(slots=True)
class _ActionContext:
    spec: ActionSpec
    org_id: str
    is_dry_run: bool
    idempotency_key: str | None
    transaction_id: str | None
    trace_id: str
    started_at: float
    actor_sub: str | None = None
    actor_act: str | None = None
    actor_claims: dict[str, Any] | None = None


def _is_truthy_header(value: str | None) -> bool:
    if value is None:
        return False
    return value.strip().lower() in ("true", "1", "yes", "on")


def _clean_optional_header(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    return stripped if stripped else None


def extract_request_transaction_id(request: AnyRequest) -> str | None:
    """Normalized X-Agent-Transaction-Id from request state (set at dispatch) or headers."""
    state_tx = getattr(request.state, "transaction_id", None)
    if state_tx:
        return str(state_tx)
    return _clean_optional_header(request.headers.get("X-Agent-Transaction-Id"))


def _extract_actor_claims(claims: dict[str, Any] | None) -> tuple[str | None, str | None]:
    """EXP-B: normalize JWT ``sub``/``act`` claims for actor attribution."""
    if not claims:
        return None, None
    sub = claims.get("sub")
    act = claims.get("act")
    act_sub = act.get("sub") if isinstance(act, dict) else act
    actor_sub = sub if isinstance(sub, str) and sub else None
    actor_act = act_sub if isinstance(act_sub, str) and act_sub else None
    return actor_sub, actor_act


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
    *,
    per_action: bool = False,
) -> AgentErrorResponse:
    example = spec.example_payload if spec is not None else None
    scope = (
        f"Per-action rate limit for '{spec.name}'" if per_action and spec is not None else "Tenant rate limit"
    )
    return AgentErrorResponse(
        error_code="RATE_LIMIT_EXCEEDED",
        message=(
            f"{scope} of {decision.limit} burst requests exceeded; "
            f"retry after {decision.retry_after_seconds}s."
        ),
        action_name=spec.name if spec is not None else None,
        field_hints=[
            FieldErrorHint(
                field="headers.X-Org-Id",
                issue="Per-action token bucket exhausted" if per_action else "Per-tenant token bucket exhausted",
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
            f"Invalid duration {text!r} for {field}. Use seconds or '<number><ms|s|m|h|d>' (e.g. '15m', '500ms')."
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
            "Retry with the same Idempotency-Key once downstream latency recovers, or reduce request scope."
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
        retry_example=redact_sensitive_data(validated_payload),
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
            f"Dry-run validated for '{spec.name}' ({spec.method} {spec.path}). No database mutations were committed."
        ),
        planned_changes=[
            f"{spec.method} {spec.path} with parameters {redact_sensitive_data(validated_payload)}"
        ],
        state_diff={
            "before": redact_sensitive_data(pre_snapshot),
            "proposed_input": redact_sensitive_data(validated_payload),
        },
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
