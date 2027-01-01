"""MCP 2025-03-26 JSON-RPC 2.0 transport adapter over in-process ASGI loopback.

Pipeline:
  POST /mcp/rpc -> UTF-8/JSON-RPC 2.0 Envelope Check -> Method Router (ping/initialize/tools/*)
                -> Path URL-Encode + Query/Body Split + Header Precedence -> Shared ASGITransport
                -> Middleware Dry-Run/Idempotency/Telemetry -> CallToolResult Envelope
"""

from __future__ import annotations

import json
import urllib.parse
from typing import TYPE_CHECKING, Any

import httpx
from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.responses import Response

from agent_native_sdk.models import ActionSpec, CallToolResult, MCPTextContent, MCPToolDefinition

if TYPE_CHECKING:
    from agent_native_sdk.sdk import AgentNativeSDK

    AnyRequest = Request[Any]
else:
    AnyRequest = Request

_PROTOCOL_VERSION = "2025-03-26"
_HOP_HEADERS = frozenset({"host", "content-length", "content-type", "transfer-encoding"})
_GOVERNANCE_HEADER_META_KEYS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("X-Org-Id", ("X-Org-Id", "x-org-id", "orgId", "org_id")),
    ("X-Dry-Run", ("X-Dry-Run", "x-dry-run", "dryRun", "dry_run")),
    ("Idempotency-Key", ("Idempotency-Key", "idempotency-key", "idempotencyKey", "idempotency_key")),
    (
        "X-Agent-Transaction-Id",
        ("X-Agent-Transaction-Id", "x-agent-transaction-id", "transactionId", "transaction_id"),
    ),
    ("traceparent", ("traceparent",)),
)
_GOVERNANCE_LOWER_NAMES = frozenset(hdr.lower() for hdr, _ in _GOVERNANCE_HEADER_META_KEYS)


def _rpc_error(req_id: Any, code: int, message: str, data: str | dict[str, Any] | None = None) -> JSONResponse:
    safe_id = req_id if isinstance(req_id, (str, int, float)) or req_id is None else None
    error: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        error["data"] = data if isinstance(data, dict) else {"param": data}
    return JSONResponse(
        status_code=200,
        content={"jsonrpc": "2.0", "id": safe_id, "error": error},
    )


def _rpc_result(req_id: Any, result: dict[str, Any]) -> JSONResponse:
    return JSONResponse(
        status_code=200,
        content={"jsonrpc": "2.0", "id": req_id, "result": result},
    )


def _serialize_tool(tool: MCPToolDefinition) -> dict[str, Any]:
    return {
        "name": tool.name,
        "description": tool.description,
        "inputSchema": tool.inputSchema,
        "annotations": tool.annotations.model_dump(),
    }


def _format_meta_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _extract_meta_fallback(meta: dict[str, Any], keys: tuple[str, ...]) -> str | None:
    for key in keys:
        if key in meta and meta[key] is not None:
            return _format_meta_value(meta[key])
    return None


def _copy_passthrough_headers(request: AnyRequest) -> dict[str, str]:
    forwarded: dict[str, str] = {}
    for key, val in request.headers.items():
        lower_key = key.lower()
        if lower_key not in _HOP_HEADERS and lower_key not in _GOVERNANCE_LOWER_NAMES:
            forwarded[key] = val
    return forwarded


def _resolve_forward_headers(request: AnyRequest, params: dict[str, Any]) -> dict[str, str]:
    forwarded = _copy_passthrough_headers(request)
    raw_meta = params.get("_meta")
    meta = raw_meta if isinstance(raw_meta, dict) else {}
    for canonical, aliases in _GOVERNANCE_HEADER_META_KEYS:
        http_val = request.headers.get(canonical)
        if http_val is not None:
            forwarded[canonical] = http_val
        elif (fallback := _extract_meta_fallback(meta, aliases)) is not None:
            forwarded[canonical] = fallback
    return forwarded


def _substitute_path_params(
    spec: ActionSpec,
    arguments: dict[str, Any],
) -> tuple[str | None, str | None, str | None]:
    target_path = spec.path
    for param_name in sorted(spec.path_params):
        raw_val = arguments.get(param_name)
        if raw_val is None or str(raw_val).strip() == "":
            return None, f"Missing required path parameter: {param_name}", param_name
        encoded = urllib.parse.quote(str(raw_val), safe="")
        target_path = target_path.replace(f"{{{param_name}}}", encoded)
    return target_path, None, None


def _partition_arguments(
    spec: ActionSpec,
    arguments: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    query_args: dict[str, Any] = {}
    body_args: dict[str, Any] = {}
    for key, val in arguments.items():
        if key in spec.path_params:
            continue
        if key in spec.query_params:
            if val is not None:
                query_args[key] = val
        else:
            body_args[key] = val
    return query_args, body_args


def _select_json_body(spec: ActionSpec, body_args: dict[str, Any]) -> dict[str, Any] | None:
    if body_args or spec.input_model is not None or spec.method.upper() in ("POST", "PUT", "PATCH"):
        return body_args
    return None


def _parse_structured_response(resp: httpx.Response) -> dict[str, Any] | None:
    if not resp.content:
        return None
    try:
        parsed = resp.json()
    except ValueError:
        return {"raw": resp.text}
    return parsed if isinstance(parsed, dict) else {"value": parsed}


def _build_call_tool_result(resp: httpx.Response) -> dict[str, Any]:
    text_body = resp.text or json.dumps({"status_code": resp.status_code})
    structured = _parse_structured_response(resp)
    return CallToolResult(
        content=[MCPTextContent(type="text", text=text_body)],
        structuredContent=structured,
        isError=resp.status_code >= 400,
    ).model_dump()


def _validate_call_params(
    sdk: AgentNativeSDK,
    params: Any,
) -> tuple[ActionSpec | None, dict[str, Any] | None, str | None, str | None]:
    if not isinstance(params, dict):
        return None, None, "Invalid params: expected object", "params"
    tool_name = params.get("name")
    if not isinstance(tool_name, str) or not tool_name.strip():
        return None, None, "Invalid params: missing tool name", "name"
    sdk.refresh_routes()
    spec = sdk.get_action(tool_name)
    if spec is None:
        return None, None, f"Unknown tool: {tool_name}", "name"
    raw_args = params.get("arguments", {})
    if not isinstance(raw_args, dict):
        return None, None, "Invalid params: arguments must be an object", "arguments"
    return spec, raw_args, None, None


async def _handle_tools_call(
    sdk: AgentNativeSDK,
    request: AnyRequest,
    req_id: Any,
    params: Any,
) -> JSONResponse:
    spec, arguments, err_msg, err_param = _validate_call_params(sdk, params)
    if err_msg is not None or spec is None or arguments is None:
        return _rpc_error(req_id, -32602, err_msg or "Invalid params", data=err_param)
    rl_decision = sdk.check_action_rate_limit(spec, sdk._auth_org(request))
    if rl_decision is not None:
        return _rpc_error(
            req_id,
            -32000,
            "ACTION_RATE_LIMITED",
            data={"error_code": "RATE_LIMIT_EXCEEDED", "retry_after_seconds": rl_decision.retry_after_seconds},
        )
    target_path, path_err, path_param = _substitute_path_params(spec, arguments)
    if path_err is not None or target_path is None:
        return _rpc_error(
            req_id,
            -32602,
            path_err or "Invalid path parameters",
            data=path_param or "arguments",
        )
    query_args, body_args = _partition_arguments(spec, arguments)
    headers = _resolve_forward_headers(request, params)
    client = sdk.get_rpc_client()
    resp = await client.request(
        spec.method,
        target_path,
        params=query_args or None,
        json=_select_json_body(spec, body_args),
        headers=headers,
    )
    return _rpc_result(req_id, _build_call_tool_result(resp))


def _handle_tools_list(sdk: AgentNativeSDK, req_id: Any) -> JSONResponse:
    sdk.refresh_routes()
    manifest = sdk.generate_mcp_manifest()
    return _rpc_result(req_id, {"tools": [_serialize_tool(t) for t in manifest.tools]})


def _handle_initialize(sdk: AgentNativeSDK, req_id: Any) -> JSONResponse:
    return _rpc_result(
        req_id,
        {
            "protocolVersion": _PROTOCOL_VERSION,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": sdk.app_name, "version": sdk.app_version},
        },
    )


async def _dispatch_rpc_method(
    sdk: AgentNativeSDK,
    request: AnyRequest,
    req_id: Any,
    method: str,
    params: Any,
) -> JSONResponse:
    if method == "ping":
        return _rpc_result(req_id, {})
    if method == "initialize":
        return _handle_initialize(sdk, req_id)
    if method == "tools/list":
        return _handle_tools_list(sdk, req_id)
    if method == "tools/call":
        return await _handle_tools_call(sdk, request, req_id, params)
    return _rpc_error(req_id, -32601, "Method not found")


async def _parse_json_envelope(request: AnyRequest) -> tuple[dict[str, Any] | None, JSONResponse | None]:
    raw_bytes = await request.body()
    try:
        parsed = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None, _rpc_error(None, -32700, "Parse error")
    if not isinstance(parsed, dict):
        return None, _rpc_error(None, -32600, "Invalid Request")
    method = parsed.get("method")
    if parsed.get("jsonrpc") != "2.0" or not isinstance(method, str) or not method:
        return None, _rpc_error(parsed.get("id"), -32600, "Invalid Request")
    return parsed, None


async def handle_mcp_rpc(sdk: AgentNativeSDK, request: AnyRequest) -> Response:
    """Handle MCP 2025-03-26 JSON-RPC 2.0 requests and notifications on POST /mcp/rpc."""
    payload, error_resp = await _parse_json_envelope(request)
    if error_resp is not None or payload is None:
        return error_resp or _rpc_error(None, -32600, "Invalid Request")
    method = str(payload["method"])
    if "id" not in payload or method.startswith("notifications/"):
        return Response(status_code=202, content=b"")
    return await _dispatch_rpc_method(sdk, request, payload["id"], method, payload.get("params"))
