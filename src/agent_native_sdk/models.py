from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


def normalize_org_id(raw: str | None) -> str:
    return stripped if (stripped := (raw or "").strip()) else "default"


class FieldErrorHint(BaseModel):
    """Actionable field-level hint for self-correcting AI agents."""

    model_config = ConfigDict(extra="forbid")

    field: str = Field(..., description="Dot-path of the invalid or missing field")
    issue: str = Field(..., description="Why the field failed validation")
    expected_type: str = Field(..., description="Expected JSON/Pydantic type or format")
    allowed_values: list[Any] | None = Field(
        default=None, description="Exhaustive list of valid enum/literal values if applicable"
    )
    constraints: dict[str, Any] = Field(
        default_factory=dict, description="Numeric or string length constraints (gt, le, pattern)"
    )
    suggested_fix: str = Field(..., description="Concrete human- and LLM-readable instruction to fix this field")
    example_value: Any = Field(default=None, description="Valid example value that satisfies this field's schema")


SideEffectClass = Literal["none", "partial", "complete", "unknown"]

ReversibilityClass = Literal["reversible", "compensatable", "irreversible"]


class AgentErrorResponse(BaseModel):
    """Structured error response designed for single-turn agent self-correction (ADR-001)."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["error"] = "error"
    error_code: str = Field(..., description="Machine-readable error classification")
    message: str = Field(..., description="Summary of why the action failed")
    action_name: str | None = Field(default=None, description="Name of the @agent_action")
    field_hints: list[FieldErrorHint] = Field(default_factory=list, description="Per-field actionable correction hints")
    retry_example: dict[str, Any] | None = Field(
        default=None,
        description="Complete valid JSON request body example the agent can adapt and retry",
    )
    recovery_suggestion: str = Field(
        ..., description="Next step for the agent (e.g., fix payload, run X-Dry-Run, or fetch state)"
    )
    fix: str | None = Field(default=None, description="Concrete remediation the agent should apply before retrying")
    hint: str | None = Field(default=None, description="Short pointer to the failing constraint or required next step")
    retryable: bool | None = Field(
        default=None, description="Whether retrying the request can succeed (False for terminal errors)"
    )
    retry_after_seconds: int | None = Field(
        default=None, description="Seconds to wait before retrying (rate limits, in-flight leases)"
    )
    side_effects: SideEffectClass | None = Field(
        default=None,
        description=(
            "Evidence-based side-effect class of the rejected call: 'none' only for "
            "pre-dispatch rejections, 'unknown' for handler exceptions/timeouts/aborts."
        ),
    )
    trace_id: str | None = Field(
        default=None, description="W3C trace id correlating this failure with server logs (5xx)"
    )
    request_id: str | None = Field(default=None, description="Per-request id echoed for support correlation (5xx)")
    transaction_id: str | None = Field(
        default=None,
        description="Echo of the caller's X-Agent-Transaction-Id so a failed step can be correlated with its transaction",
    )


class DryRunPreview(BaseModel):
    """Deterministic preview returned when X-Dry-Run: true is sent (ADR-001)."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["dry_run"] = "dry_run"
    dry_run: Literal[True] = True
    action_name: str
    would_succeed: bool = True
    summary: str
    planned_changes: list[str] = Field(default_factory=list)
    state_diff: dict[str, Any] = Field(default_factory=dict)
    side_effects: list[str] = Field(default_factory=list)
    reversible: bool = True
    reversibility: ReversibilityClass = "irreversible"
    rollback_confidence: float = 0.0
    external_side_effect: bool = False
    warnings: list[str] = Field(default_factory=list)


class RollbackStepError(BaseModel):
    """Structured per-step failure inside a rollback partial_failure result."""

    model_config = ConfigDict(extra="forbid")

    action_name: str
    idempotency_key: str | None = None
    error_code: str = "ROLLBACK_STEP_FAILED"
    message: str


class RollbackResult(BaseModel):
    """Response returned when a compensating rollback is executed."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["rolled_back", "noop", "partial_failure"]
    idempotency_key: str | None = None
    transaction_id: str | None = None
    rolled_back_actions: list[str] = Field(default_factory=list)
    restored_snapshots: list[dict[str, Any]] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
    failed_steps: list[RollbackStepError] = Field(default_factory=list)
    completed_steps: list[str] = Field(default_factory=list)


class RollbackPreviewStep(BaseModel):
    """Single mutation step included in a non-destructive rollback preview."""

    model_config = ConfigDict(extra="forbid")

    idempotency_key: str
    action_name: str
    method: str
    path: str
    reversible: bool
    pre_state_snapshot: dict[str, Any]


class RollbackPreview(BaseModel):
    """Non-destructive dry-run preview of single-key or LIFO transaction rollback impact."""

    model_config = ConfigDict(extra="forbid")

    org_id: str
    idempotency_key: str | None = None
    transaction_id: str | None = None
    would_rollback_count: int
    reversible: bool
    lifo_actions: list[str] = Field(default_factory=list)
    steps: list[RollbackPreviewStep] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class MCPToolAnnotations(BaseModel):
    """MCP 2025+ tool behavior annotations."""

    model_config = ConfigDict(extra="forbid")

    readOnlyHint: bool = False
    destructiveHint: bool = False
    idempotentHint: bool = True
    openWorldHint: bool = False
    supportsDryRun: bool = True
    supportsRollback: bool = False


class MCPToolDefinition(BaseModel):
    """Model Context Protocol (MCP) tool schema definition."""

    model_config = ConfigDict(extra="forbid")

    name: str
    description: str
    method: str
    path: str
    inputSchema: dict[str, Any]
    outputSchema: dict[str, Any] | None = None
    annotations: MCPToolAnnotations
    reversibility: ReversibilityClass = "irreversible"
    rollbackConfidence: float = 0.0
    externalSideEffect: bool = False
    requiredHeaders: list[str] = Field(default_factory=list)
    optionalHeaders: list[str] = Field(default_factory=list)
    examplePayload: dict[str, Any] | None = None


class MCPToolsManifest(BaseModel):
    """Root response model for GET /mcp/tools.json."""

    model_config = ConfigDict(extra="forbid")

    schema_version: str = "2025-03-26"
    app_name: str
    app_version: str = "0.4.0"
    base_url: str
    llms_txt_url: str = "/llms.txt"
    rollback_endpoint: str = "/mcp/rollback/{idempotency_key}"
    rollback_preview_endpoint: str = "/mcp/rollback/{idempotency_key}/preview"
    transaction_rollback_endpoint: str = "/mcp/transactions/{transaction_id}/rollback"
    transaction_rollback_preview_endpoint: str = "/mcp/transactions/{transaction_id}/preview-rollback"
    rpc_endpoint: str = "/mcp/rpc"
    health_endpoint: str = "/mcp/health"
    diagnostics_endpoint: str = "/mcp/diagnostics"
    metrics_endpoint: str = "/mcp/metrics"
    console_endpoint: str | None = "/mcp/console"
    global_rollback_endpoint: str | None = None
    tools: list[MCPToolDefinition]


class MCPHealthResponse(BaseModel):
    """Gateway liveness and idempotency store readiness status for GET /mcp/health."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["ok", "degraded"]
    app_name: str
    app_version: str
    mode: str
    store_backend: str
    store_healthy: bool
    registered_actions: int
    uptime_seconds: float


class MCPDiagnosticsResponse(BaseModel):
    """Tenant-scoped SDK runtime diagnostics snapshot."""

    model_config = ConfigDict(extra="forbid")

    org_id: str = "default"
    total_requests: int = 0
    dry_runs: int = 0
    idempotent_replays: int = 0
    validation_errors: int = 0
    self_healed_count: int = 0
    rollbacks: int = 0
    known_org: bool = False
    first_seen_at: str | None = None
    actions_by_reversibility: dict[str, int] = Field(default_factory=dict)
    rate_limit_per_minute: float | None = None
    rate_limit_burst: int | None = None
    burst_tokens_remaining: float | None = None


class MCPTextContent(BaseModel):
    """MCP text content block for tool call responses."""

    model_config = ConfigDict(extra="forbid")

    type: Literal["text"] = "text"
    text: str


class CallToolResult(BaseModel):
    """MCP tools/call result envelope."""

    model_config = ConfigDict(extra="forbid")

    content: list[MCPTextContent] = Field(default_factory=list)
    structuredContent: dict[str, Any] | None = None
    isError: bool = False


class AgentActionError(Exception):
    """Domain exception that carries self-correcting hints for the agent."""

    def __init__(
        self,
        message: str,
        *,
        error_code: str = "DOMAIN_CONSTRAINT_VIOLATION",
        status_code: int = 400,
        field_hints: list[FieldErrorHint] | None = None,
        retry_example: dict[str, Any] | None = None,
        recovery_suggestion: str = "Adjust the request parameters based on field_hints and retry.",
    ) -> None:
        super().__init__(message)
        self.message = message
        self.error_code = error_code
        self.status_code = status_code
        self.field_hints = field_hints or []
        self.retry_example = retry_example
        self.recovery_suggestion = recovery_suggestion


SnapshotCallback = Callable[[dict[str, Any]], dict[str, Any] | Awaitable[dict[str, Any]]]
RollbackCallback = Callable[
    [dict[str, Any], dict[str, Any], Any],
    dict[str, Any] | None | Awaitable[dict[str, Any] | None],
]
DryRunCallback = Callable[
    [dict[str, Any]],
    DryRunPreview | dict[str, Any] | Awaitable[DryRunPreview | dict[str, Any]],
]


@dataclass(slots=True)
class ActionSpec:
    name: str
    description: str
    read_only: bool = False
    destructive: bool = False
    idempotent: bool = True
    require_dry_run: bool = False
    tags: list[str] = field(default_factory=list)
    snapshot_fn: SnapshotCallback | None = None
    rollback_fn: RollbackCallback | None = None
    dry_run_fn: DryRunCallback | None = None
    side_effects: list[str] = field(default_factory=list)
    example_payload: dict[str, Any] | None = None
    method: str = "POST"
    path: str = ""
    input_model: type[BaseModel] | None = None
    output_model: type[BaseModel] | None = None
    input_schema: dict[str, Any] = field(default_factory=dict)
    output_schema: dict[str, Any] | None = None
    query_params: set[str] = field(default_factory=set)
    path_params: set[str] = field(default_factory=set)
    param_validators: dict[str, Any] = field(default_factory=dict)
    reversibility: ReversibilityClass = "irreversible"
    rollback_confidence: float = 0.0
    external_side_effect: bool = False
    rate_limit_rps: float | None = None
    rate_limit_burst: int | None = None
