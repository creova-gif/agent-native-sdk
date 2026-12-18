import { CONSOLE_CSP_POLICY, escapeHtml, renderConsoleHtml } from "./console.ts";
import { EgressQueue, type EgressStats } from "./egress.ts";
import { buildFetchHandler } from "./gateway.ts";
import { JWTVerifier, RemoteJWKSFetcher } from "./jwt.ts";
import { buildLlmsTxt, buildMcpManifest, formatPrometheusMetrics } from "./manifest.ts";
import {
  authenticateRequestHeaders, compositeTenantKey, computePayloadDiff, computeRequestFingerprint,
  isPlainObject, normalizeOrgId, redactSensitiveData, resolveGatewayMode, setBoundedFifo, TenantRateLimiter,
} from "./security.ts";
import type {
  ActionDefinition, ActiveApprovalSummary, AgentErrorResponse, DryRunPreview, ExecuteHeaders,
  ExecuteResult, GatewayMode, MCPDiagnosticsResponse, MCPHealthResponse, MCPToolsManifest,
  RateLimitMetadata, RedactedExecutionRecord, RecordRangePage, ReversibilityClass, RegistryOptions, RollbackPreview,
  RollbackPreviewStep, RollbackResult, RollbackStepError, StoredApproval, StoredRecord,
} from "./types.ts";

export {
  authenticateRequestHeaders, computePayloadDiff, computeRequestFingerprint, CONSOLE_CSP_POLICY,
  escapeHtml, JWTVerifier, normalizeOrgId, redactSensitiveData, RemoteJWKSFetcher,
  renderConsoleHtml,
  resolveGatewayMode, TenantRateLimiter,
};

export {
  EgressClient, EgressQueue,
  EGRESS_STATE_ABORTED, EGRESS_STATE_COMMIT_CONFIRMED, EGRESS_STATE_FLUSHED, EGRESS_STATE_PENDING,
  EGRESS_SCHEMA_VERSION,
} from "./egress.ts";

export type {
  EgressClaimOptions, EgressClientOptions, EgressEvent, EgressFlushPayload, EgressQueueOptions,
  EgressRecordLookup, EgressReconcileOptions, EgressState, EgressStats, EgressTransport,
  EgressWireEvent, FlushResult,
} from "./egress.ts";

export type {
  ActionDefinition, ActiveApprovalSummary, AgentErrorResponse, AuthResult, ConsoleRenderOptions,
  DryRunPreview, ExecuteErrorStatus, ExecuteHeaders, ExecuteResult, FieldErrorHint, GatewayMode,
  HttpMethod, JWKKeySource, JWKSCacheState, JWTAlgorithm, JWTAuthOptions, JWTAuthResult,
  JWTVerificationResult,
  MCPDiagnosticsResponse, MCPHealthResponse, MCPToolAnnotations, MCPToolDefinition,
  MCPToolsManifest, PayloadDiff, PayloadFieldChange, RateLimitDecision, RateLimitMetadata,
  RedactedExecutionRecord, RegistryOptions, RemoteJWKSFetcherOptions, ReversibilityClass,
  RollbackPreview, RollbackPreviewStep, RollbackResult, RollbackStepError, TenantRateLimiterOptions,
} from "./types.ts";

class ActionTimeoutError extends Error {
  public readonly timeoutMs: number;
  constructor(actionName: string, timeoutMs: number) {
    super(`Action '${actionName}' exceeded handler timeout of ${String(timeoutMs)}ms.`);
    this.name = "ActionTimeoutError";
    this.timeoutMs = timeoutMs;
  }
}

async function runHandlerWithTimeout<T>(
  actionName: string,
  timeoutMs: number | undefined,
  invoke: () => Promise<T> | T
): Promise<T> {
  if (timeoutMs === undefined) return await invoke();
  let timerId: ReturnType<typeof setTimeout> | undefined;
  const timeoutPromise = new Promise<never>((_, reject) => {
    timerId = setTimeout(() => reject(new ActionTimeoutError(actionName, timeoutMs)), timeoutMs);
  });
  try {
    return await Promise.race([Promise.resolve().then(invoke), timeoutPromise]);
  } finally {
    if (timerId !== undefined) clearTimeout(timerId);
  }
}

function buildActionTimeoutError(
  actionName: string,
  timeoutMs: number,
  validatedInput: Record<string, unknown>
): AgentErrorResponse {
  return {
    status: "error",
    errorCode: "ACTION_TIMEOUT",
    message: `Execution of action '${actionName}' timed out after ${String(timeoutMs)}ms.`,
    actionName,
    fieldHints: [{
      field: "actionTimeoutMs",
      issue: `Handler did not complete within ${String(timeoutMs)}ms`,
      expectedType: "number (milliseconds)",
      constraints: { actionTimeoutMs: timeoutMs },
      suggestedFix: "Retry with smaller batch parameters or increase actionTimeoutMs on the registry.",
    }],
    retryExample: redactSensitiveData(validatedInput) as Record<string, unknown>,
    recoverySuggestion: "Retry once downstream latency clears; prior dry-run approval remains valid.",
    retryable: true,
    sideEffects: "unknown",
    fix: "Retry with a smaller payload or increase actionTimeoutMs on the registry.",
    hint: "The handler may still be running — rely on Idempotency-Key for safe retries.",
  };
}

// T0.5 agent-ready error contract — mirrors src/agent_native_sdk/errors.py.
const ERROR_FIX_HINTS: Record<string, readonly [string, string]> = {
  AUTHENTICATION_REQUIRED: [
    "Supply a valid Authorization: Bearer <token> or X-API-Key header.",
    "Check credential validity, expiry, and tenant binding.",
  ],
  INVALID_AUTH_TOKEN: [
    "Provide a valid Bearer token or API key.",
    "Check token expiry, signature, and allowed algorithms.",
  ],
  TENANT_MISMATCH: [
    "Use credentials scoped to the target org_id.",
    "The authenticated org does not match the requested tenant.",
  ],
  RATE_LIMIT_EXCEEDED: [
    "Wait for the rate-limit window to reset, then retry.",
    "Respect Retry-After / X-RateLimit-Reset headers with backoff.",
  ],
  ACTION_TIMEOUT: [
    "Retry with a smaller payload or increase the configured timeout.",
    "The handler may still be running — the Idempotency-Key keeps retries safe.",
  ],
  DRY_RUN_REQUIRED: [
    "Send the dry-run preview flag first, then retry the live call.",
    "This action requires a dry-run approval before live execution.",
  ],
  IDEMPOTENCY_KEY_PAYLOAD_MISMATCH: [
    "Reuse the original payload for this Idempotency-Key or mint a new key.",
    "An Idempotency-Key is bound to its first request payload.",
  ],
  IDEMPOTENCY_KEY_ALREADY_ROLLED_BACK: [
    "Mint a fresh Idempotency-Key before retrying the mutation.",
    "Rolled-back keys are terminal and cannot be reused.",
  ],
  IDEMPOTENCY_KEY_IN_FLIGHT: [
    "Wait for the in-flight execution to settle, then retry with the same key.",
    "The same Idempotency-Key is already executing.",
  ],
  GLOBAL_ROLLBACK_DISABLED: [
    "Enable global rollback or use per-transaction rollback.",
    "Global rollback is disabled by configuration.",
  ],
  SCHEMA_VALIDATION_FAILED: [
    "Apply each fieldHints[i].suggestedFix or use retryExample.",
    "Request body failed schema validation.",
  ],
  INTERNAL_ACTION_ERROR: [
    "Retry once; if persistent, correlate via traceId in server logs.",
    "Unhandled exception in the action handler.",
  ],
  UNKNOWN_AGENT_ACTION: [
    "Use a registered action name from /mcp/tools.json.",
    "The requested action is not registered on this gateway.",
  ],
};

const TERMINAL_ERROR_CODES: ReadonlySet<string> = new Set([
  "IDEMPOTENCY_KEY_ALREADY_ROLLED_BACK",
  "TENANT_MISMATCH",
  "GLOBAL_ROLLBACK_DISABLED",
]);

// T0.7 reversibility contract — mirrors decorators._resolve_reversibility.
function actionReversibility(
  action: ActionDefinition<Record<string, unknown>, unknown>
): ReversibilityClass {
  if (action.reversibility !== undefined) {
    return action.reversibility;
  }
  if (action.readOnly) {
    return "reversible";
  }
  return action.rollback ? "compensatable" : "irreversible";
}

function actionRollbackConfidence(
  action: ActionDefinition<Record<string, unknown>, unknown>
): number {
  if (action.rollbackConfidence !== undefined) {
    return action.rollbackConfidence;
  }
  const cls = actionReversibility(action);
  return cls === "reversible" ? 1 : cls === "compensatable" ? 0.5 : 0;
}

function isAgentErrorBody(body: unknown): body is AgentErrorResponse {
  return (
    typeof body === "object" &&
    body !== null &&
    (body as { status?: unknown }).status === "error"
  );
}

/** Fill fix/hint + recovery classification on any rejection (T0.5 parity). */
function applyErrorContract(
  body: AgentErrorResponse,
  status: number,
  retryAfterSeconds?: number
): AgentErrorResponse {
  const fixHint = ERROR_FIX_HINTS[body.errorCode];
  return {
    ...body,
    fix: body.fix ?? fixHint?.[0],
    hint: body.hint ?? fixHint?.[1],
    retryable: body.retryable ?? !TERMINAL_ERROR_CODES.has(body.errorCode),
    retryAfterSeconds: body.retryAfterSeconds ?? retryAfterSeconds,
    sideEffects: body.sideEffects ?? (status < 500 ? "none" : "unknown"),
  };
}

const DEFAULT_MAX_BODY_BYTES = 1_048_576;
const MAX_DIAGNOSTICS_ORGS = 1000;
const MAX_PENDING_HEAL_KEYS = 4000;

type DiagnosticsCounterField =
  | "total_requests"
  | "dry_runs"
  | "idempotent_replays"
  | "validation_errors"
  | "self_healed_count"
  | "rollbacks";

const DURATION_RE = /^\s*(\d+(?:\.\d+)?)\s*(ms|s|m|h|d)?\s*$/i;
const DURATION_UNIT_MS: Record<string, number> = {
  ms: 1,
  s: 1_000,
  m: 60_000,
  h: 3_600_000,
  d: 86_400_000,
};

/** Accept milliseconds (number) or '<number><ms|s|m|h|d>' duration strings. */
function parseDurationMs(value: number | string, field: string): number {
  let ms: number;
  if (typeof value === "number") {
    ms = value;
  } else {
    const match = DURATION_RE.exec(value);
    if (match === null) {
      throw new Error(
        `Invalid duration '${value}' for ${field}. Use milliseconds or '<number><ms|s|m|h|d>' (e.g. '15m').`
      );
    }
    ms = Number(match[1]) * DURATION_UNIT_MS[(match[2] ?? "ms").toLowerCase()];
  }
  if (!Number.isFinite(ms) || ms <= 0) {
    throw new Error(`Invalid duration for ${field}: '${String(value)}'. Must be > 0.`);
  }
  return ms;
}

function createZeroDiagnostics(orgId: string): MCPDiagnosticsResponse {
  return {
    org_id: orgId,
    total_requests: 0,
    dry_runs: 0,
    idempotent_replays: 0,
    validation_errors: 0,
    self_healed_count: 0,
    rollbacks: 0,
  };
}

export class AgentNativeTSRegistry {
  public readonly appName: string;
  public readonly appVersion: string;
  public readonly baseUrl: string;
  public readonly mode: GatewayMode;
  public readonly maxBodyBytes: number;
  public readonly enableConsole: boolean;
  public readonly apiKeys: Record<string, string> | undefined;
  public readonly jwtVerifier: JWTVerifier | undefined;
  public readonly egressQueue: EgressQueue | undefined;

  private readonly startedAtMs: number;
  private readonly description: string;
  private readonly maxRecords: number;
  private readonly maxApprovals: number;
  private readonly dryRunTtlMs: number;
  private readonly actionTimeoutMs: number | undefined;
  private readonly enableGlobalRollback: boolean;
  private readonly rateLimitRps: number | undefined;
  private readonly rateLimiter: TenantRateLimiter | undefined;
  private readonly actions = new Map<string, ActionDefinition<Record<string, unknown>, unknown>>();
  private readonly records = new Map<string, StoredRecord>();
  private readonly approvals = new Map<string, StoredApproval>();
  private readonly diagnostics = new Map<string, MCPDiagnosticsResponse>();
  private readonly pendingFailures = new Map<string, boolean>();
  private recordSeqCounter = 0;

  constructor(options: RegistryOptions) {
    this.startedAtMs = Date.now();
    this.appName = options.appName;
    this.appVersion = options.appVersion ?? "0.4.0";
    this.baseUrl = (options.baseUrl ?? "http://localhost:3000").replace(/\/$/, "");
    this.description =
      options.description ??
      "Agent-First API surface with /llms.txt, MCP tools, X-Dry-Run previews, idempotency, and compensating rollbacks.";
    this.mode = resolveGatewayMode(options.mode);
    this.apiKeys = options.apiKeys ? { ...options.apiKeys } : undefined;
    if (options.jwtAuth !== undefined) {
      this.jwtVerifier =
        options.jwtAuth instanceof JWTVerifier
          ? options.jwtAuth
          : new JWTVerifier(options.jwtAuth);
    }
    this.actionTimeoutMs =
      options.actionTimeoutMs !== undefined
        ? parseDurationMs(options.actionTimeoutMs, "actionTimeoutMs")
        : undefined;
    this.maxBodyBytes = options.maxBodyBytes ?? DEFAULT_MAX_BODY_BYTES;
    this.maxRecords = options.maxRecords ?? 1000;
    this.maxApprovals = options.maxApprovals ?? 1000;
    this.dryRunTtlMs =
      options.dryRunTtlMs !== undefined
        ? parseDurationMs(options.dryRunTtlMs, "dryRunTtlMs")
        : 900_000;
    this.enableGlobalRollback = options.enableGlobalRollback ?? false;
    this.enableConsole = options.enableConsole ?? true;
    this.rateLimitRps = options.rateLimitRps;
    this.egressQueue = options.egressQueue;
    if (options.rateLimitRps !== undefined && options.rateLimitRps > 0) {
      this.rateLimiter = new TenantRateLimiter({
        ratePerSecond: options.rateLimitRps,
        burst: options.rateLimitBurst,
        maxOrgs: 2000,
      });
    }
  }

  registerAction<
    TInput extends Record<string, unknown> = Record<string, unknown>,
    TOutput = unknown,
  >(def: ActionDefinition<TInput, TOutput>): void {
    if (
      def.rollbackConfidence !== undefined &&
      (!Number.isFinite(def.rollbackConfidence) ||
        def.rollbackConfidence < 0 ||
        def.rollbackConfidence > 1)
    ) {
      throw new Error(
        `Invalid rollbackConfidence '${String(def.rollbackConfidence)}' for action '${def.name}'. Must be within [0, 1].`
      );
    }
    this.actions.set(
      def.name,
      def as unknown as ActionDefinition<Record<string, unknown>, unknown>
    );
  }

  getRegisteredActions(): Iterable<ActionDefinition<Record<string, unknown>, unknown>> {
    return this.actions.values();
  }

  hasAction(actionName: string): boolean {
    return this.actions.has(actionName);
  }

  listActionNames(): string[] {
    return Array.from(this.actions.keys());
  }

  createFetchHandler(): (request: Request) => Promise<Response> {
    return buildFetchHandler(this);
  }

  async execute(
    actionName: string,
    rawInput: Record<string, unknown>,
    headers: ExecuteHeaders = {}
  ): Promise<ExecuteResult> {
    const auth = authenticateRequestHeaders(this.apiKeys, headers, this.jwtVerifier);
    if (!auth.ok) {
      return { status: auth.status, body: auth.error };
    }
    const orgId = auth.orgId;

    let rateLimitMeta: RateLimitMetadata | undefined;
    if (this.mode !== "disabled" && this.rateLimiter !== undefined) {
      const decision = this.rateLimiter.consume(orgId);
      rateLimitMeta = {
        limit: decision.limit,
        remaining: decision.remaining,
        retryAfterSeconds: decision.retryAfterSeconds,
      };
      if (!decision.allowed) {
        this.incrementDiagnostics(orgId, "total_requests");
        this.recordFailureForSelfHeal(orgId, headers.transactionId, actionName);
        return {
          status: 429,
          rateLimit: rateLimitMeta,
          body: {
            status: "error",
            errorCode: "RATE_LIMIT_EXCEEDED",
            message: `Rate limit exceeded for organization '${orgId}'. Retry after ${String(decision.retryAfterSeconds)}s.`,
            actionName,
            fieldHints: [
              {
                field: "headers.Retry-After",
                issue: `Token bucket exhausted (limit=${String(decision.limit)}, rps=${String(this.rateLimitRps)})`,
                expectedType: "number (seconds)",
                constraints: {
                  limit: decision.limit,
                  remaining: 0,
                  retryAfterSeconds: decision.retryAfterSeconds,
                },
                suggestedFix: `Wait at least ${String(decision.retryAfterSeconds)} second(s) before retrying.`,
                exampleValue: decision.retryAfterSeconds,
              },
            ],
            recoverySuggestion: `Respect Retry-After (${String(decision.retryAfterSeconds)}s) and retry with backoff.`,
            retryAfterSeconds: decision.retryAfterSeconds,
          },
        };
      }
    }

    const withRateLimit = (result: ExecuteResult): ExecuteResult => {
      if (rateLimitMeta === undefined) {
        return result;
      }
      return { ...result, rateLimit: rateLimitMeta };
    };

    const finalizeOutcome = (result: ExecuteResult): ExecuteResult => {
      if (this.mode !== "disabled") {
        if (result.status === 200) {
          this.checkAndRecordSelfHeal(orgId, headers.transactionId, actionName);
        } else if (result.status >= 400 && result.status < 500) {
          this.recordFailureForSelfHeal(orgId, headers.transactionId, actionName);
        }
      }
      const contracted =
        result.status >= 400 && isAgentErrorBody(result.body)
          ? { ...result, body: applyErrorContract(result.body, result.status) }
          : result;
      return withRateLimit(contracted);
    };

    if (this.mode !== "disabled") {
      this.incrementDiagnostics(orgId, "total_requests");
    }

    const action = this.actions.get(actionName);
    if (!action) {
      const available = Array.from(this.actions.keys());
      return finalizeOutcome({
        status: 404,
        body: {
          status: "error",
          errorCode: "UNKNOWN_AGENT_ACTION",
          message: `Unknown agent action '${actionName}'.`,
          actionName,
          fieldHints: [
            {
              field: "actionName",
              issue: `Action '${actionName}' is not registered`,
              expectedType: "string",
              allowedValues: available.length > 0 ? available : undefined,
              suggestedFix:
                available.length > 0
                  ? `Use one of the registered actions: ${available.join(", ")}.`
                  : "Register the action via registerAction() before calling execute().",
              exampleValue: available[0],
            },
          ],
          recoverySuggestion: "Inspect /mcp/tools.json or /llms.txt for valid action names and retry.",
        },
      });
    }

    let validatedInput: Record<string, unknown> = rawInput;
    if (action.validate) {
      const validation = action.validate(rawInput);
      if (!validation.ok) {
        if (this.mode !== "disabled") {
          this.incrementDiagnostics(orgId, "validation_errors");
        }
        return finalizeOutcome({
          status: 422,
          body: {
            status: "error",
            errorCode: "SCHEMA_VALIDATION_FAILED",
            message: `Validation failed for action '${action.name}'.`,
            actionName: action.name,
            fieldHints: validation.hints,
            retryExample: action.examplePayload
              ? (redactSensitiveData(action.examplePayload) as Record<string, unknown>)
              : undefined,
            recoverySuggestion: "Apply each fieldHints[i].suggestedFix or use retryExample.",
          },
        });
      }
      validatedInput = validation.data;
    }

    switch (this.mode) {
      case "disabled": {
        try {
          const passthroughOutput = await runHandlerWithTimeout(
            action.name,
            this.actionTimeoutMs,
            () => action.handler(validatedInput)
          );
          return withRateLimit({ status: 200, body: passthroughOutput, replayed: false });
        } catch (err: unknown) {
          if (err instanceof ActionTimeoutError) {
            return withRateLimit({
              status: 504,
              body: applyErrorContract(
                buildActionTimeoutError(action.name, err.timeoutMs, validatedInput),
                504
              ),
            });
          }
          return withRateLimit({
            status: 500,
            body: applyErrorContract(
              {
                status: "error",
                errorCode: "INTERNAL_ACTION_ERROR",
                message: `Execution failed for action '${action.name}': ${String(err)}`,
                actionName: action.name,
                fieldHints: [],
                retryExample: redactSensitiveData(validatedInput) as Record<string, unknown>,
                recoverySuggestion: "Inspect error details or retry once transient conditions clear.",
              },
              500
            ),
          });
        }
      }
      case "enforcing":
      case "shadow":
        break;
      default: {
        const _exhaustive: never = this.mode;
        throw new Error(`Unhandled gateway mode: ${String(_exhaustive)}`);
      }
    }

    const fingerprint = computeRequestFingerprint(action.method, action.path, validatedInput, orgId);
    const [, approvalKey] = compositeTenantKey(orgId, fingerprint);

    if (headers.dryRun) {
      this.incrementDiagnostics(orgId, "dry_runs");
      try {
        const preview = await this.buildDryRunPreview(action, validatedInput);
        const expiresAtMs = Date.now() + this.dryRunTtlMs;
        setBoundedFifo(
          this.approvals,
          approvalKey,
          {
            orgId,
            actionName: action.name,
            method: action.method,
            path: action.path,
            fingerprint,
            expiresAtMs,
          },
          this.maxApprovals
        );
        this._egressApprovalGranted(orgId, action, fingerprint, expiresAtMs);
        return finalizeOutcome({ status: 200, body: preview });
      } catch (err: unknown) {
        return finalizeOutcome({
          status: 500,
          body: {
            status: "error",
            errorCode: "DRY_RUN_FAILED",
            message: `Dry-run failed for action '${action.name}': ${String(err)}`,
            actionName: action.name,
            fieldHints: [],
            retryExample: redactSensitiveData(
              action.examplePayload ?? validatedInput
            ) as Record<string, unknown>,
            recoverySuggestion: "Inspect action dryRun/snapshot dependencies and retry.",
          },
        });
      }
    }

    if (!action.readOnly && headers.idempotencyKey) {
      const [, recordKey] = compositeTenantKey(orgId, headers.idempotencyKey);
      const existing = this.records.get(recordKey);
      if (existing) {
        if (existing.rolledBack) {
          return finalizeOutcome({
            status: 409,
            body: {
              status: "error",
              errorCode: "IDEMPOTENCY_KEY_ALREADY_ROLLED_BACK",
              message: `Idempotency-Key '${headers.idempotencyKey}' was already rolled back and cannot be reused.`,
              actionName: action.name,
              fieldHints: [
                {
                  field: "headers.Idempotency-Key",
                  issue: "Idempotency-Key refers to a rolled-back mutation",
                  expectedType: "string (unique UUID)",
                  suggestedFix: "Supply a fresh Idempotency-Key for a new mutation.",
                  exampleValue: `${headers.idempotencyKey}-retry`,
                },
              ],
              retryExample: redactSensitiveData(validatedInput) as Record<string, unknown>,
              recoverySuggestion: "Generate a fresh Idempotency-Key and retry.",
            },
          });
        }
        if (existing.actionName !== action.name || existing.fingerprint !== fingerprint) {
          const diff = computePayloadDiff(existing.input, validatedInput);
          return finalizeOutcome({
            status: 409,
            body: {
              status: "error",
              errorCode: "IDEMPOTENCY_KEY_PAYLOAD_MISMATCH",
              message: `Idempotency-Key '${headers.idempotencyKey}' reused with different payload.`,
              actionName: action.name,
              fieldHints: [
                {
                  field: "headers.Idempotency-Key",
                  issue: "Payload differs from original request with this Idempotency-Key",
                  expectedType: "string (unique UUID)",
                  constraints: { diff },
                  suggestedFix: "Supply a new Idempotency-Key for modified parameters.",
                  exampleValue: `${headers.idempotencyKey}-v2`,
                },
              ],
              retryExample: redactSensitiveData(existing.input) as Record<string, unknown>,
              recoverySuggestion: "Generate a fresh Idempotency-Key and retry.",
            },
          });
        }
        this.incrementDiagnostics(orgId, "idempotent_replays");
        return finalizeOutcome({ status: 200, body: existing.output, replayed: true });
      }
    }

    const enforceDryRunGate = this.mode === "enforcing";
    if (enforceDryRunGate && !action.readOnly && action.requireDryRun) {
      const storedApproval = this.approvals.get(approvalKey);
      if (storedApproval === undefined || storedApproval.expiresAtMs <= Date.now()) {
        if (storedApproval !== undefined) {
          this.approvals.delete(approvalKey);
        }
        return finalizeOutcome({
          status: 428,
          body: {
            status: "error",
            errorCode: "DRY_RUN_REQUIRED",
            message: `Action '${action.name}' requires an X-Dry-Run: true preview before live execution.`,
            actionName: action.name,
            fieldHints: [
              {
                field: "headers.X-Dry-Run",
                issue: "Live execution attempted before dry-run preview or after approval expiry",
                expectedType: "boolean (true)",
                allowedValues: [true],
                suggestedFix: "Call execute() with dryRun: true first, verify the preview, then call live.",
                exampleValue: true,
              },
            ],
            retryExample: redactSensitiveData(validatedInput) as Record<string, unknown>,
            recoverySuggestion: "Execute with dryRun: true first, inspect plannedChanges, and retry live.",
          },
        });
      }
    }

    let snapshot: Record<string, unknown> = {};
    if (!action.readOnly && action.snapshot) {
      try {
        snapshot = await action.snapshot(validatedInput);
      } catch (err: unknown) {
        return finalizeOutcome({
          status: 500,
          body: {
            status: "error",
            errorCode: "SNAPSHOT_FAILED",
            message: `Pre-mutation snapshot failed for action '${action.name}': ${String(err)}`,
            actionName: action.name,
            fieldHints: [],
            retryExample: redactSensitiveData(validatedInput) as Record<string, unknown>,
            recoverySuggestion: "Verify target resource state and retry.",
          },
        });
      }
    }

    let output: unknown;
    try {
      output = await runHandlerWithTimeout(action.name, this.actionTimeoutMs, () =>
        action.handler(validatedInput)
      );
    } catch (err: unknown) {
      if (err instanceof ActionTimeoutError) {
        return finalizeOutcome({
          status: 504,
          body: buildActionTimeoutError(action.name, err.timeoutMs, validatedInput),
        });
      }
      return finalizeOutcome({
        status: 500,
        body: {
          status: "error",
          errorCode: "INTERNAL_ACTION_ERROR",
          message: `Execution failed for action '${action.name}': ${String(err)}`,
          actionName: action.name,
          fieldHints: [],
          retryExample: redactSensitiveData(validatedInput) as Record<string, unknown>,
          recoverySuggestion: "Inspect error details or retry once transient conditions clear.",
        },
      });
    }

    if (!action.readOnly) {
      this.approvals.delete(approvalKey);
      if (headers.idempotencyKey) {
        const [, recordKey] = compositeTenantKey(orgId, headers.idempotencyKey);
        const recordSeq = this._nextRecordSeq();
        const egressUuid = this._egressBeginCommit(orgId, headers, action, fingerprint);
        try {
          setBoundedFifo(
            this.records,
            recordKey,
            {
              orgId,
              idempotencyKey: headers.idempotencyKey,
              transactionId: headers.transactionId,
              actionName: action.name,
              fingerprint,
              input: validatedInput,
              snapshot,
              output,
              rolledBack: false,
              createdAt: new Date().toISOString(),
              recordSeq,
            },
            this.maxRecords
          );
        } catch (err) {
          this._egressAbort(egressUuid);
          throw err;
        }
        this._egressConfirm(egressUuid, recordSeq);
      }
    }

    return finalizeOutcome({ status: 200, body: output, replayed: false });
  }

  getHealth(): MCPHealthResponse {
    const storeHealthy =
      this.records instanceof Map &&
      this.approvals instanceof Map &&
      this.diagnostics instanceof Map;
    const uptimeSeconds = Math.max(0, Number(((Date.now() - this.startedAtMs) / 1000).toFixed(3)));
    return {
      status: storeHealthy ? "ok" : "degraded",
      app_name: this.appName,
      app_version: this.appVersion,
      mode: this.mode,
      store_backend: "in_memory",
      store_healthy: storeHealthy,
      registered_actions: this.actions.size,
      uptime_seconds: uptimeSeconds,
    };
  }

  getDiagnostics(orgId?: string): MCPDiagnosticsResponse {
    const normalizedOrg = normalizeOrgId(orgId);
    const existing = this.diagnostics.get(normalizedOrg);
    if (!existing) {
      return { ...createZeroDiagnostics(normalizedOrg), known_org: false, first_seen_at: null };
    }
    const coverage: Record<string, number> = { reversible: 0, compensatable: 0, irreversible: 0 };
    for (const action of this.actions.values()) {
      coverage[actionReversibility(action)] += 1;
    }
    return { ...existing, known_org: true, actions_by_reversibility: coverage };
  }

  renderPrometheusMetrics(orgId?: string): string {
    const targetMetrics: MCPDiagnosticsResponse[] = [];
    if (orgId !== undefined) {
      targetMetrics.push(this.getDiagnostics(orgId));
    } else if (this.diagnostics.size > 0) {
      for (const diag of this.diagnostics.values()) {
        targetMetrics.push({ ...diag });
      }
    } else {
      targetMetrics.push(createZeroDiagnostics("default"));
    }
    return formatPrometheusMetrics(targetMetrics);
  }

  listRecords(orgId?: string, limit = 50): RedactedExecutionRecord[] {
    const normalizedOrg = normalizeOrgId(orgId);
    const clampedLimit = Math.max(0, Math.min(limit, 500));
    if (clampedLimit === 0) {
      return [];
    }
    const matching = Array.from(this.records.values())
      .filter((rec) => rec.orgId === normalizedOrg)
      .reverse()
      .slice(0, clampedLimit);

    return matching.map((rec) => {
      const action = this.actions.get(rec.actionName);
      const item: RedactedExecutionRecord = {
        orgId: rec.orgId,
        idempotencyKey: rec.idempotencyKey,
        actionName: rec.actionName,
        fingerprint: rec.fingerprint,
        input: redactSensitiveData(rec.input) as Record<string, unknown>,
        snapshot: redactSensitiveData(rec.snapshot) as Record<string, unknown>,
        output: redactSensitiveData(rec.output),
        rolledBack: rec.rolledBack,
        reversible: Boolean(action?.rollback) && !rec.rolledBack,
        createdAt: rec.createdAt,
        recordSeq: rec.recordSeq,
      };
      if (rec.transactionId !== undefined) {
        item.transactionId = rec.transactionId;
      }
      return item;
    });
  }

  // -- egress outbox (EXP-A / T8) -------------------------------------------
  // Best-effort by contract: egress must never block or fail the request path.

  private _egressBeginCommit(
    orgId: string,
    headers: ExecuteHeaders,
    action: ActionDefinition<Record<string, unknown>, unknown>,
    fingerprint?: string
  ): string | undefined {
    const queue = this.egressQueue;
    if (queue === undefined || headers.idempotencyKey === undefined) {
      return undefined;
    }
    try {
      const payload: Record<string, unknown> = {
        action_name: action.name,
        method: action.method,
        path: action.path,
        transaction_id: headers.transactionId ?? null,
        // §5.2 — the plane renders class + confidence per record and
        // coverage-by-class rollups from these, never a flat %.
        reversibility: actionReversibility(action),
        rollback_confidence: actionRollbackConfidence(action),
      };
      if (fingerprint !== undefined) {
        // Correlates this record back to the dry-run approval that gated it —
        // the plane's approvals view marks the grant consumed by this match.
        payload.request_fingerprint = fingerprint;
      }
      return queue.appendRecordPending({
        orgId,
        idempotencyKey: headers.idempotencyKey,
        payload,
      });
    } catch {
      return undefined;
    }
  }

  private _egressApprovalGranted(
    orgId: string,
    action: ActionDefinition<Record<string, unknown>, unknown>,
    fingerprint: string,
    expiresAtMs: number
  ): void {
    // Best-effort approval.granted emit — same never-blocks-the-request
    // contract as record egress.
    const queue = this.egressQueue;
    if (queue === undefined) {
      return;
    }
    try {
      queue.appendApprovalGranted({
        orgId,
        payload: {
          action_name: action.name,
          method: action.method,
          path: action.path,
          request_fingerprint: fingerprint,
          expires_at: expiresAtMs / 1000,
        },
      });
    } catch {
      // Egress is best-effort — a sidecar failure never affects the grant.
    }
  }

  private _egressConfirm(eventUuid: string | undefined, recordSeq: number): void {
    if (eventUuid === undefined || this.egressQueue === undefined) {
      return;
    }
    try {
      this.egressQueue.confirmCommit(eventUuid, recordSeq);
    } catch {
      // Egress is best-effort — a sidecar failure never affects the commit.
    }
  }

  private _egressAbort(eventUuid: string | undefined): void {
    if (eventUuid === undefined || this.egressQueue === undefined) {
      return;
    }
    try {
      this.egressQueue.abortEvent(eventUuid);
    } catch {
      // Egress is best-effort — a sidecar failure never affects the commit.
    }
  }

  getEgressStats(): EgressStats | undefined {
    return this.egressQueue?.stats();
  }

  reconcileEgressPending(
    minAgeMs = 30_000
  ): { confirmed: number; aborted: number; skipped: number } | undefined {
    const queue = this.egressQueue;
    if (queue === undefined) {
      return undefined;
    }
    return queue.reconcilePending(
      (orgId, idempotencyKey) => {
        for (const rec of this.records.values()) {
          if (rec.orgId === orgId && rec.idempotencyKey === idempotencyKey) {
            return { status: "COMMITTED", recordSeq: rec.recordSeq };
          }
        }
        return undefined;
      },
      { minAgeMs }
    );
  }

  private _nextRecordSeq(): number {
    this.recordSeqCounter += 1;
    return this.recordSeqCounter;
  }

  iterRecordsRange(
    orgId: string | undefined,
    seqLo: number,
    seqHi: number,
    limit = 500
  ): RecordRangePage {
    const normalizedOrg = normalizeOrgId(orgId);
    const clamped = Math.max(1, Math.min(limit, 5000));
    const matched = Array.from(this.records.values())
      .filter((rec) => rec.orgId === normalizedOrg && rec.recordSeq >= seqLo && rec.recordSeq <= seqHi)
      .sort((a, b) => a.recordSeq - b.recordSeq)
      .slice(0, clamped);
    const nextSinceSeq = matched.length > 0 ? matched[matched.length - 1].recordSeq + 1 : seqLo;
    return { records: matched, nextSinceSeq, gaps: [] };
  }

  listApprovals(orgId?: string): ActiveApprovalSummary[] {
    const normalizedOrg = normalizeOrgId(orgId);
    const now = Date.now();
    const active: ActiveApprovalSummary[] = [];

    for (const entry of Array.from(this.approvals.values()).reverse()) {
      if (entry.orgId !== normalizedOrg || entry.expiresAtMs <= now) {
        continue;
      }
      active.push({
        orgId: entry.orgId,
        actionName: entry.actionName,
        method: entry.method,
        path: entry.path,
        fingerprint: entry.fingerprint,
        expiresAt: new Date(entry.expiresAtMs).toISOString(),
        ttl_remaining_seconds: Math.max(1, Math.ceil((entry.expiresAtMs - now) / 1000)),
      });
    }

    return active;
  }

  previewRollback(idempotencyKey: string, orgId?: string): RollbackPreview {
    const [normalizedOrg, recordKey] = compositeTenantKey(orgId, idempotencyKey);
    const rec = this.records.get(recordKey);
    if (!rec) {
      return {
        status: "preview",
        orgId: normalizedOrg,
        idempotencyKey,
        wouldRollbackCount: 0,
        reversible: false,
        lifoActions: [],
        steps: [],
        warnings: [
          `No recorded mutation found for Idempotency-Key '${idempotencyKey}' in organization '${normalizedOrg}'.`,
        ],
      };
    }
    if (rec.rolledBack) {
      return {
        status: "preview",
        orgId: normalizedOrg,
        idempotencyKey,
        ...(rec.transactionId !== undefined ? { transactionId: rec.transactionId } : {}),
        wouldRollbackCount: 0,
        reversible: false,
        lifoActions: [],
        steps: [],
        warnings: [`Idempotency-Key '${idempotencyKey}' has already been rolled back.`],
      };
    }
    return this.buildRollbackPreview(normalizedOrg, [rec], {
      idempotencyKey,
      ...(rec.transactionId !== undefined ? { transactionId: rec.transactionId } : {}),
    });
  }

  previewTransactionRollback(transactionId: string, orgId?: string): RollbackPreview {
    const normalizedOrg = normalizeOrgId(orgId);
    const active = Array.from(this.records.values())
      .filter(
        (rec) => rec.orgId === normalizedOrg && rec.transactionId === transactionId && !rec.rolledBack
      )
      .reverse();

    if (active.length === 0) {
      return {
        status: "preview",
        orgId: normalizedOrg,
        transactionId,
        wouldRollbackCount: 0,
        reversible: false,
        lifoActions: [],
        steps: [],
        warnings: [
          `No active mutations found for transaction '${transactionId}' in organization '${normalizedOrg}'.`,
        ],
      };
    }

    return this.buildRollbackPreview(normalizedOrg, active, { transactionId });
  }

  async rollback(idempotencyKey: string, orgId?: string): Promise<RollbackResult> {
    const [, recordKey] = compositeTenantKey(orgId, idempotencyKey);
    const rec = this.records.get(recordKey);
    if (!rec || rec.rolledBack) {
      return {
        status: "noop",
        idempotencyKey,
        rolledBackActions: [],
        restoredSnapshots: [],
        errors: [],
      };
    }
    const meta: { idempotencyKey: string; transactionId?: string } = { idempotencyKey };
    if (rec.transactionId !== undefined) {
      meta.transactionId = rec.transactionId;
    }
    return this.executeRollbackBatch([rec], meta);
  }

  async rollbackTransaction(transactionId: string, orgId?: string): Promise<RollbackResult> {
    const normalizedOrg = normalizeOrgId(orgId);
    const active = Array.from(this.records.values())
      .filter((r) => r.orgId === normalizedOrg && r.transactionId === transactionId && !r.rolledBack)
      .reverse();
    return this.executeRollbackBatch(active, { transactionId });
  }

  async rollbackAll(
    orgId?: string
  ): Promise<RollbackResult | { status: 403; body: AgentErrorResponse }> {
    if (!this.enableGlobalRollback) {
      return {
        status: 403,
        body: applyErrorContract(
          {
            status: "error",
            errorCode: "GLOBAL_ROLLBACK_DISABLED",
            message: "Global rollback is disabled on this registry instance.",
            fieldHints: [],
            recoverySuggestion:
              "Use rollback(idempotencyKey) or rollbackTransaction(transactionId), or set enableGlobalRollback: true.",
          },
          403
        ),
      };
    }
    const normalizedOrg = normalizeOrgId(orgId);
    const active = Array.from(this.records.values())
      .filter((r) => r.orgId === normalizedOrg && !r.rolledBack)
      .reverse();
    return this.executeRollbackBatch(active);
  }

  clear(): void {
    this.records.clear();
    this.approvals.clear();
    this.diagnostics.clear();
    this.pendingFailures.clear();
    this.rateLimiter?.clear();
  }

  generateMcpManifest(): MCPToolsManifest {
    return buildMcpManifest({
      appName: this.appName,
      appVersion: this.appVersion,
      baseUrl: this.baseUrl,
      description: this.description,
      enableConsole: this.enableConsole,
      enableGlobalRollback: this.enableGlobalRollback,
      actions: this.actions.values(),
    });
  }

  generateLlmsTxt(): string {
    return buildLlmsTxt({
      appName: this.appName,
      appVersion: this.appVersion,
      baseUrl: this.baseUrl,
      description: this.description,
      enableConsole: this.enableConsole,
      enableGlobalRollback: this.enableGlobalRollback,
      actions: this.actions.values(),
    });
  }

  private incrementDiagnostics(orgId: string, field: DiagnosticsCounterField, delta = 1): void {
    const normalizedOrg = normalizeOrgId(orgId);
    const current = this.diagnostics.get(normalizedOrg) ?? createZeroDiagnostics(normalizedOrg);
    const updated: MCPDiagnosticsResponse = {
      ...current,
      [field]: current[field] + delta,
      known_org: true,
      first_seen_at: current.first_seen_at ?? new Date().toISOString(),
    };
    setBoundedFifo(this.diagnostics, normalizedOrg, updated, MAX_DIAGNOSTICS_ORGS);
  }

  private buildSelfHealKey(
    orgId: string,
    transactionId: string | undefined,
    actionName: string
  ): string {
    return JSON.stringify([normalizeOrgId(orgId), transactionId ?? "", actionName]);
  }

  private recordFailureForSelfHeal(
    orgId: string,
    transactionId: string | undefined,
    actionName: string
  ): void {
    const key = this.buildSelfHealKey(orgId, transactionId, actionName);
    setBoundedFifo(this.pendingFailures, key, true, MAX_PENDING_HEAL_KEYS);
  }

  private checkAndRecordSelfHeal(
    orgId: string,
    transactionId: string | undefined,
    actionName: string
  ): void {
    const key = this.buildSelfHealKey(orgId, transactionId, actionName);
    if (this.pendingFailures.has(key)) {
      this.pendingFailures.delete(key);
      this.incrementDiagnostics(orgId, "self_healed_count");
    }
  }

  private buildRollbackPreview(
    orgId: string,
    active: StoredRecord[],
    meta: { idempotencyKey?: string; transactionId?: string }
  ): RollbackPreview {
    const steps: RollbackPreviewStep[] = [];
    const warnings: string[] = [];

    for (const rec of active) {
      const action = this.actions.get(rec.actionName);
      const hasRollbackHandler = Boolean(action?.rollback);
      if (!hasRollbackHandler) {
        warnings.push(
          `Action '${rec.actionName}' (Idempotency-Key '${rec.idempotencyKey}') has no compensating rollback handler.`
        );
      }
      const step: RollbackPreviewStep = {
        idempotencyKey: rec.idempotencyKey,
        actionName: rec.actionName,
        hasRollbackHandler,
        reversible: hasRollbackHandler,
        snapshotPreview: redactSensitiveData(rec.snapshot) as Record<string, unknown>,
      };
      if (rec.transactionId !== undefined) {
        step.transactionId = rec.transactionId;
      }
      steps.push(step);
    }

    return {
      status: "preview",
      orgId,
      ...meta,
      wouldRollbackCount: active.length,
      reversible: active.length > 0 && steps.every((s) => s.reversible),
      lifoActions: active.map((rec) => rec.actionName),
      steps,
      warnings,
    };
  }

  private async buildDryRunPreview(
    action: ActionDefinition<Record<string, unknown>, unknown>,
    validatedInput: Record<string, unknown>
  ): Promise<DryRunPreview> {
    const defaultWarnings = action.destructive
      ? [
          `Action '${action.name}' is destructive; ensure Idempotency-Key is set so rollback remains available.`,
        ]
      : [];

    if (action.dryRun) {
      const custom = await action.dryRun(validatedInput);
      return {
        status: "dry_run",
        dryRun: true,
        actionName: custom.actionName ?? action.name,
        wouldSucceed: custom.wouldSucceed ?? true,
        summary:
          custom.summary ?? `Dry-run validated for '${action.name}' (${action.method} ${action.path}).`,
        plannedChanges: custom.plannedChanges ?? [`${action.method} ${action.path}`],
        stateDiff: custom.stateDiff ?? { proposedInput: validatedInput },
        sideEffects: custom.sideEffects ?? action.sideEffects ?? [],
        reversible: custom.reversible ?? Boolean(action.rollback || action.readOnly),
        reversibility: custom.reversibility ?? actionReversibility(action),
        rollbackConfidence: custom.rollbackConfidence ?? actionRollbackConfidence(action),
        externalSideEffect: custom.externalSideEffect ?? Boolean(action.externalSideEffect),
        warnings: custom.warnings ?? defaultWarnings,
      };
    }

    const snap = action.snapshot ? await action.snapshot(validatedInput) : {};
    return {
      status: "dry_run",
      dryRun: true,
      actionName: action.name,
      wouldSucceed: true,
      summary: `Dry-run validated for '${action.name}' (${action.method} ${action.path}).`,
      plannedChanges: [`${action.method} ${action.path}`],
      stateDiff: { before: snap, proposedInput: validatedInput },
      sideEffects: action.sideEffects ?? [],
      reversible: Boolean(action.rollback || action.readOnly),
      reversibility: actionReversibility(action),
      rollbackConfidence: actionRollbackConfidence(action),
      externalSideEffect: Boolean(action.externalSideEffect),
      warnings: defaultWarnings,
    };
  }

  private async executeRollbackBatch(
    active: StoredRecord[],
    meta: { idempotencyKey?: string; transactionId?: string } = {}
  ): Promise<RollbackResult> {
    if (active.length === 0) {
      return {
        status: "noop",
        ...meta,
        rolledBackActions: [],
        restoredSnapshots: [],
        errors: [],
        failedSteps: [],
        completedSteps: [],
      };
    }

    const rolledBackActions: string[] = [];
    const restoredSnapshots: Record<string, unknown>[] = [];
    const failedSteps: RollbackStepError[] = [];
    const completedSteps: string[] = [];

    for (const rec of active) {
      const action = this.actions.get(rec.actionName);
      let restored: Record<string, unknown> = { ...rec.snapshot };
      if (action?.rollback) {
        try {
          const res = await action.rollback(rec.input, rec.snapshot, rec.output);
          if (isPlainObject(res)) {
            restored = res;
          }
        } catch (err: unknown) {
          const message = String(err);
          failedSteps.push({
            actionName: rec.actionName,
            idempotencyKey: rec.idempotencyKey,
            errorCode: "ROLLBACK_STEP_FAILED",
            message: String(redactSensitiveData(message)),
          });
          return {
            status: "partial_failure",
            ...meta,
            rolledBackActions,
            restoredSnapshots: restoredSnapshots.map((s) => redactSensitiveData(s) as Record<string, unknown>),
            errors: [String(redactSensitiveData(message))],
            failedSteps,
            completedSteps,
          };
        }
      }
      rec.rolledBack = true;
      this.incrementDiagnostics(rec.orgId, "rollbacks");
      rolledBackActions.push(rec.actionName);
      completedSteps.push(rec.actionName);
      restoredSnapshots.push(restored);
    }

    return {
      status: "rolled_back",
      ...meta,
      rolledBackActions,
      restoredSnapshots: restoredSnapshots.map((s) => redactSensitiveData(s) as Record<string, unknown>),
      errors: [],
      failedSteps,
      completedSteps,
    };
  }
}
