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

_async_stores = importlib.import_module("agent_native_sdk.async_stores")
_decorators = importlib.import_module("agent_native_sdk.decorators")
_diff = importlib.import_module("agent_native_sdk.diff")
_distributed_stores = importlib.import_module("agent_native_sdk.distributed_stores")
_errors = importlib.import_module("agent_native_sdk.errors")
_jwks = importlib.import_module("agent_native_sdk.jwks")
_jwt_auth = importlib.import_module("agent_native_sdk.jwt_auth")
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
AsyncIdempotencyStore = _async_stores.AsyncIdempotencyStore
CallToolResult = _models.CallToolResult
DryRunPreview = _models.DryRunPreview
ExecutorBackedAsyncStore = _async_stores.ExecutorBackedAsyncStore
FieldErrorHint = _models.FieldErrorHint
GatewayMode = _security.GatewayMode
IdempotencyStore = _store.IdempotencyStore
InMemoryIdempotencyStore = _store.InMemoryIdempotencyStore
JWKSFetchMetrics = _jwks.JWKSFetchMetrics
JWTVerifier = _jwt_auth.JWTVerifier
MCPDiagnosticsResponse = _models.MCPDiagnosticsResponse
MCPHealthResponse = _models.MCPHealthResponse
MCPTextContent = _models.MCPTextContent
MCPToolAnnotations = _models.MCPToolAnnotations
MCPToolDefinition = _models.MCPToolDefinition
MCPToolsManifest = _models.MCPToolsManifest
PostgresIdempotencyStore = _distributed_stores.PostgresIdempotencyStore
RateLimitDecision = _security.RateLimitDecision
RecordRangePage = _store.RecordRangePage
RedisIdempotencyStore = _distributed_stores.RedisIdempotencyStore
RemoteJWKSFetcher = _jwks.RemoteJWKSFetcher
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
wrap_async_store = _async_stores.wrap_async_store

__all__ = [
    "ActionSpec",
    "AgentActionError",
    "AgentErrorResponse",
    "AgentNativeSDK",
    "AsyncIdempotencyStore",
    "CallToolResult",
    "DryRunPreview",
    "ExecutorBackedAsyncStore",
    "FieldErrorHint",
    "GatewayMode",
    "IdempotencyStore",
    "InMemoryIdempotencyStore",
    "JWKSFetchMetrics",
    "JWTVerifier",
    "MCPDiagnosticsResponse",
    "MCPHealthResponse",
    "MCPTextContent",
    "MCPToolAnnotations",
    "MCPToolDefinition",
    "MCPToolsManifest",
    "PostgresIdempotencyStore",
    "RateLimitDecision",
    "RecordRangePage",
    "RedisIdempotencyStore",
    "RemoteJWKSFetcher",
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
    "wrap_async_store",
]
