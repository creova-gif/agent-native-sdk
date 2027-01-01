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
_egress = importlib.import_module("agent_native_sdk.egress")
_distributed_stores = importlib.import_module("agent_native_sdk.distributed_stores")
_errors = importlib.import_module("agent_native_sdk.errors")
_eval_report = importlib.import_module("agent_native_sdk.eval_report")
_jwks = importlib.import_module("agent_native_sdk.jwks")
_jwt_auth = importlib.import_module("agent_native_sdk.jwt_auth")
_manifest = importlib.import_module("agent_native_sdk.manifest")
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
EvalDimension = _eval_report.EvalDimension
EvalReportCard = _eval_report.EvalReportCard
EGRESS_DB_FILENAME = _egress.EGRESS_DB_FILENAME
EGRESS_MAX_PENDING_DEFAULT = _egress.EGRESS_MAX_PENDING_DEFAULT
EGRESS_SCHEMA_VERSION = _egress.EGRESS_SCHEMA_VERSION
EgressClient = _egress.EgressClient
EgressEvent = _egress.EgressEvent
EgressQueue = _egress.EgressQueue
ExecutorBackedAsyncStore = _async_stores.ExecutorBackedAsyncStore
FieldErrorHint = _models.FieldErrorHint
FlushResult = _egress.FlushResult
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
EXPORT_MAX_RANGE = _manifest.EXPORT_MAX_RANGE
AuditExporter = _manifest.AuditExporter
InMemoryManifestStore = _manifest.InMemoryManifestStore
MCPToolsManifest = _models.MCPToolsManifest
ManifestError = _manifest.ManifestError
ManifestRegistry = _manifest.ManifestRegistry
ManifestStore = _manifest.ManifestStore
ManifestVersion = _manifest.ManifestVersion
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
SQLiteManifestStore = _manifest.SQLiteManifestStore
StoredIdempotencyRecord = _store.StoredIdempotencyRecord
TenantRateLimiter = _security.TenantRateLimiter
WorkflowSuite = _eval_report.WorkflowSuite
agent_action = _decorators.agent_action
authenticate_request_org = _security.authenticate_request_org
build_action_error_response = _errors.build_action_error_response
build_example_payload_from_schema = _errors.build_example_payload_from_schema
build_report_card = _eval_report.build_report_card
build_rollback_preview = _diff.build_rollback_preview
build_validation_error_response = _errors.build_validation_error_response
compute_payload_diff = _diff.compute_payload_diff
compute_request_fingerprint = _store.compute_request_fingerprint
diff_manifest_specs = _manifest.diff_manifest_specs
get_action_spec = _decorators.get_action_spec
import_openapi_routes = _openapi.import_openapi_routes
incomplete_report_card = _eval_report.incomplete_report_card
normalize_org_id = _models.normalize_org_id
redact_sensitive_data = _security.redact_sensitive_data
resolve_gateway_mode = _security.resolve_gateway_mode
run_report_card = _eval_report.run_report_card
run_safety_scenarios = _eval_report.run_safety_scenarios
sign_export_manifest = _manifest.sign_export_manifest
verify_export_files = _manifest.verify_export_files
wrap_async_store = _async_stores.wrap_async_store
write_export_files = _manifest.write_export_files

__all__ = [
    "ActionSpec",
    "AgentActionError",
    "AgentErrorResponse",
    "AgentNativeSDK",
    "AsyncIdempotencyStore",
    "AuditExporter",
    "CallToolResult",
    "DryRunPreview",
    "EGRESS_DB_FILENAME",
    "EGRESS_MAX_PENDING_DEFAULT",
    "EGRESS_SCHEMA_VERSION",
    "EXPORT_MAX_RANGE",
    "EgressClient",
    "EgressEvent",
    "EgressQueue",
    "EvalDimension",
    "EvalReportCard",
    "ExecutorBackedAsyncStore",
    "FieldErrorHint",
    "FlushResult",
    "GatewayMode",
    "IdempotencyStore",
    "InMemoryIdempotencyStore",
    "InMemoryManifestStore",
    "JWKSFetchMetrics",
    "JWTVerifier",
    "MCPDiagnosticsResponse",
    "MCPHealthResponse",
    "MCPTextContent",
    "MCPToolAnnotations",
    "MCPToolDefinition",
    "MCPToolsManifest",
    "ManifestError",
    "ManifestRegistry",
    "ManifestStore",
    "ManifestVersion",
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
    "SQLiteManifestStore",
    "StoredIdempotencyRecord",
    "TenantRateLimiter",
    "WorkflowSuite",
    "agent_action",
    "authenticate_request_org",
    "build_action_error_response",
    "build_example_payload_from_schema",
    "build_report_card",
    "build_rollback_preview",
    "build_validation_error_response",
    "compute_payload_diff",
    "compute_request_fingerprint",
    "diff_manifest_specs",
    "get_action_spec",
    "healthcheck",
    "import_openapi_routes",
    "incomplete_report_card",
    "normalize_org_id",
    "redact_sensitive_data",
    "resolve_gateway_mode",
    "run_report_card",
    "run_safety_scenarios",
    "sign_export_manifest",
    "verify_export_files",
    "wrap_async_store",
    "write_export_files",
]
