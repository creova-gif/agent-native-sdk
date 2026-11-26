from __future__ import annotations

import importlib
import sys
from pathlib import Path

_SRC_PKG = Path(__file__).resolve().parents[2] / "src" / "agent_native_sdk"
_SRC_ROOT = str(_SRC_PKG.parent)
if _SRC_ROOT not in sys.path:
    sys.path.insert(0, _SRC_ROOT)
if str(_SRC_PKG) not in __path__:
    __path__.append(str(_SRC_PKG))

_decorators = importlib.import_module("agent_native_sdk.decorators")
_diff = importlib.import_module("agent_native_sdk.diff")
_errors = importlib.import_module("agent_native_sdk.errors")
_models = importlib.import_module("agent_native_sdk.models")
_openapi = importlib.import_module("agent_native_sdk.openapi")
_sdk = importlib.import_module("agent_native_sdk.sdk")
_security = importlib.import_module("agent_native_sdk.security")
_store = importlib.import_module("agent_native_sdk.store")


def healthcheck() -> str:
    return "ok"


ActionSpec = _models.ActionSpec
AgentActionError = _models.AgentActionError
AgentErrorResponse = _models.AgentErrorResponse
AgentNativeSDK = _sdk.AgentNativeSDK
CallToolResult = _models.CallToolResult
DryRunPreview = _models.DryRunPreview
FieldErrorHint = _models.FieldErrorHint
GatewayMode = _security.GatewayMode
IdempotencyStore = _store.IdempotencyStore
InMemoryIdempotencyStore = _store.InMemoryIdempotencyStore
MCPDiagnosticsResponse = _models.MCPDiagnosticsResponse
MCPTextContent = _models.MCPTextContent
MCPToolAnnotations = _models.MCPToolAnnotations
MCPToolDefinition = _models.MCPToolDefinition
MCPToolsManifest = _models.MCPToolsManifest
RateLimitDecision = _security.RateLimitDecision
ReservationOutcome = _store.ReservationOutcome
RollbackPreview = _models.RollbackPreview
RollbackPreviewStep = _models.RollbackPreviewStep
RollbackResult = _models.RollbackResult
SQLiteIdempotencyStore = _store.SQLiteIdempotencyStore
StoredIdempotencyRecord = _store.StoredIdempotencyRecord
TenantRateLimiter = _security.TenantRateLimiter
agent_action = _decorators.agent_action
authenticate_request_org = _security.authenticate_request_org
build_action_error_response = _errors.build_action_error_response
build_example_payload_from_schema = _errors.build_example_payload_from_schema
build_rollback_preview = _diff.build_rollback_preview
build_validation_error_response = _errors.build_validation_error_response
compute_payload_diff = _diff.compute_payload_diff
compute_request_fingerprint = _store.compute_request_fingerprint
get_action_spec = _decorators.get_action_spec
import_openapi_routes = _openapi.import_openapi_routes
normalize_org_id = _models.normalize_org_id
redact_sensitive_data = _security.redact_sensitive_data
resolve_gateway_mode = _security.resolve_gateway_mode

__all__ = [
    "ActionSpec",
    "AgentActionError",
    "AgentErrorResponse",
    "AgentNativeSDK",
    "CallToolResult",
    "DryRunPreview",
    "FieldErrorHint",
    "GatewayMode",
    "IdempotencyStore",
    "InMemoryIdempotencyStore",
    "MCPDiagnosticsResponse",
    "MCPTextContent",
    "MCPToolAnnotations",
    "MCPToolDefinition",
    "MCPToolsManifest",
    "RateLimitDecision",
    "ReservationOutcome",
    "RollbackPreview",
    "RollbackPreviewStep",
    "RollbackResult",
    "SQLiteIdempotencyStore",
    "StoredIdempotencyRecord",
    "TenantRateLimiter",
    "agent_action",
    "authenticate_request_org",
    "build_action_error_response",
    "build_example_payload_from_schema",
    "build_rollback_preview",
    "build_validation_error_response",
    "compute_payload_diff",
    "compute_request_fingerprint",
    "get_action_spec",
    "healthcheck",
    "import_openapi_routes",
    "normalize_org_id",
    "redact_sensitive_data",
    "resolve_gateway_mode",
]
