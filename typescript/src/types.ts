import type { EgressQueue } from "./egress.ts";
import type { JWTVerifier } from "./jwt.ts";

export type GatewayMode = "enforcing" | "shadow" | "disabled";

export type HttpMethod = "GET" | "POST" | "PUT" | "PATCH" | "DELETE";

export interface FieldErrorHint {
  field: string;
  issue: string;
  expectedType: string;
  allowedValues?: unknown[];
  constraints?: Record<string, unknown>;
  suggestedFix: string;
  exampleValue?: unknown;
}

export type ErrorSideEffectClass = "none" | "partial" | "complete" | "unknown";

export interface AgentErrorResponse {
  status: "error";
  errorCode: string;
  message: string;
  actionName?: string;
  fieldHints: FieldErrorHint[];
  retryExample?: Record<string, unknown>;
  recoverySuggestion: string;
  /** Concrete remediation the agent should apply before retrying (T0.5). */
  fix?: string;
  /** Short pointer to the failing constraint or required next step. */
  hint?: string;
  /** Whether retrying the request can succeed (false for terminal errors). */
  retryable?: boolean;
  /** Seconds to wait before retrying (rate limits, in-flight leases). */
  retryAfterSeconds?: number;
  /** Evidence-based side-effect class: 'none' only pre-dispatch, 'unknown' on 5xx/timeouts. */
  sideEffects?: ErrorSideEffectClass;
  /** W3C trace id correlating this failure with server logs (5xx). */
  traceId?: string;
  /** Per-request id echoed for support correlation (5xx). */
  requestId?: string;
}

export type ReversibilityClass = "reversible" | "compensatable" | "irreversible";

export interface DryRunPreview {
  status: "dry_run";
  dryRun: true;
  actionName: string;
  wouldSucceed: boolean;
  summary: string;
  plannedChanges: string[];
  stateDiff: Record<string, unknown>;
  sideEffects: string[];
  reversible: boolean;
  /** T0.7 reversibility contract — what cannot be undone, by class. */
  reversibility: ReversibilityClass;
  rollbackConfidence: number;
  externalSideEffect: boolean;
  warnings: string[];
}

export interface RollbackStepError {
  actionName: string;
  idempotencyKey?: string;
  errorCode: string;
  message: string;
}

export interface RollbackResult {
  status: "rolled_back" | "noop" | "partial_failure";
  idempotencyKey?: string;
  transactionId?: string;
  rolledBackActions: string[];
  restoredSnapshots: Record<string, unknown>[];
  errors: string[];
  /** Structured per-step failures on partial_failure (T0.5, additive). */
  failedSteps?: RollbackStepError[];
  /** Action names completed before the failure point. */
  completedSteps?: string[];
}

export interface RollbackPreviewStep {
  idempotencyKey: string;
  transactionId?: string;
  actionName: string;
  hasRollbackHandler: boolean;
  reversible: boolean;
  snapshotPreview: Record<string, unknown>;
}

export interface RollbackPreview {
  status: "preview";
  orgId: string;
  idempotencyKey?: string;
  transactionId?: string;
  wouldRollbackCount: number;
  reversible: boolean;
  lifoActions: string[];
  steps: RollbackPreviewStep[];
  warnings: string[];
}

export interface MCPToolAnnotations {
  readOnlyHint: boolean;
  destructiveHint: boolean;
  idempotentHint: boolean;
  openWorldHint: boolean;
  supportsDryRun: boolean;
  supportsRollback: boolean;
}

export interface MCPToolDefinition {
  name: string;
  description: string;
  method: HttpMethod;
  path: string;
  inputSchema: Record<string, unknown>;
  outputSchema?: Record<string, unknown> | null;
  annotations: MCPToolAnnotations;
  reversibility: ReversibilityClass;
  rollbackConfidence: number;
  externalSideEffect: boolean;
  requiredHeaders: string[];
  optionalHeaders: string[];
  examplePayload?: Record<string, unknown> | null;
}

export interface MCPToolsManifest {
  schema_version: string;
  app_name: string;
  app_version: string;
  base_url: string;
  llms_txt_url: string;
  rpc_endpoint: string;
  console_endpoint: string | null;
  health_endpoint: string;
  diagnostics_endpoint: string;
  metrics_endpoint: string;
  rollback_endpoint: string;
  rollback_preview_endpoint: string;
  transaction_rollback_endpoint: string;
  transaction_rollback_preview_endpoint: string;
  global_rollback_endpoint: string | null;
  tools: MCPToolDefinition[];
}

export interface MCPHealthResponse {
  status: "ok" | "degraded";
  app_name: string;
  app_version: string;
  mode: GatewayMode;
  store_backend: "in_memory";
  store_healthy: boolean;
  registered_actions: number;
  uptime_seconds: number;
}

export interface MCPDiagnosticsResponse {
  org_id: string;
  total_requests: number;
  dry_runs: number;
  idempotent_replays: number;
  validation_errors: number;
  self_healed_count: number;
  rollbacks: number;
  /** False when the org has no telemetry records — distinguishes "unknown org" from "healthy, zero traffic". */
  known_org?: boolean;
  /** ISO-8601 timestamp of the org's first recorded request. */
  first_seen_at?: string | null;
  /** Registered-action counts by reversibility class (T0.7 coverage, never a flat %). */
  actions_by_reversibility?: Record<string, number>;
}

export interface RedactedExecutionRecord {
  orgId: string;
  idempotencyKey: string;
  transactionId?: string;
  actionName: string;
  fingerprint: string;
  input: Record<string, unknown>;
  snapshot: Record<string, unknown>;
  output: unknown;
  rolledBack: boolean;
  reversible: boolean;
  createdAt: string;
  recordSeq?: number;
}

export interface ActiveApprovalSummary {
  orgId: string;
  actionName: string;
  method: HttpMethod;
  path: string;
  fingerprint: string;
  expiresAt: string;
  ttl_remaining_seconds: number;
}

export interface PayloadFieldChange {
  previous: unknown;
  current: unknown;
}

export interface PayloadDiff {
  added: Record<string, unknown>;
  removed: Record<string, unknown>;
  changed: Record<string, PayloadFieldChange>;
  changedFields: string[];
}

export interface RateLimitMetadata {
  limit: number;
  remaining: number;
  retryAfterSeconds: number;
}

export interface RateLimitDecision extends RateLimitMetadata {
  allowed: boolean;
  orgId: string;
}

export interface TenantRateLimiterOptions {
  ratePerSecond: number;
  burst?: number;
  maxOrgs?: number;
  nowFn?: () => number;
}

export type JWTAlgorithm = "HS256" | "RS256" | "ES256";

/** Live kid→PEM key source (e.g. RemoteJWKSFetcher.keyView). Read per request; never fetches. */
export interface JWKKeySource {
  get(kid: string): string | undefined;
}

/** JWKS rotation-cache lifecycle: EMPTY → FRESH → STALE → EXPIRED (drives fail modes). */
export type JWKSCacheState = "EMPTY" | "FRESH" | "STALE" | "EXPIRED";

export interface JWTAuthOptions {
  secret?: string;
  secretsByKid?: Record<string, string>;
  publicKeysByKid?: Record<string, string> | ReadonlyMap<string, string> | JWKKeySource;
  issuer?: string;
  audience?: string;
  orgClaim?: string;
  clockSkewSeconds?: number;
  allowedAlgorithms?: ReadonlyArray<JWTAlgorithm>;
  nowFn?: () => number;
}

export interface RemoteJWKSFetcherOptions {
  jwksUrl: string;
  /** Host allowlist for the JWKS URL (defaults to the URL's own host). */
  allowedHosts?: ReadonlyArray<string>;
  refreshIntervalMs?: number;
  /** How long a stale key map keeps serving before verification fails closed. */
  staleMaxAgeMs?: number;
  fetchTimeoutMs?: number;
  jitterMs?: number;
  /** Minimum interval between kid-miss-triggered background refreshes. */
  missRefreshCooldownMs?: number;
  /** Emergency keys that always resolve, even when the JWKS map is expired. */
  pinnedKeysByKid?: Record<string, string>;
  fetchFn?: (
    url: string,
    timeoutMs: number
  ) => Promise<{ status: number; body: Uint8Array }>;
  resolveFn?: (host: string) => Promise<ReadonlyArray<string>>;
  nowFn?: () => number;
  /** Streamed JWKS body cap in bytes (default 256 KiB). */
  maxBodyBytes?: number;
  autostart?: boolean;
}

export type JWTVerificationResult =
  | { ok: true; header: Record<string, unknown>; claims: Record<string, unknown> }
  | { ok: false; status: 401; error: AgentErrorResponse };

export type JWTAuthResult =
  | { ok: true; orgId: string; claims: Record<string, unknown> }
  | { ok: false; status: 401 | 403; error: AgentErrorResponse };

export interface ConsoleRenderOptions {
  appName: string;
  appVersion: string;
  mode: GatewayMode;
}

export type AuthResult =
  | { ok: true; orgId: string }
  | { ok: false; status: 401 | 403; error: AgentErrorResponse };

export interface ActionDefinition<
  TInput extends Record<string, unknown> = Record<string, unknown>,
  TOutput = unknown,
> {
  name: string;
  description: string;
  method: HttpMethod;
  path: string;
  readOnly?: boolean;
  destructive?: boolean;
  idempotent?: boolean;
  requireDryRun?: boolean;
  inputSchema: Record<string, unknown>;
  outputSchema?: Record<string, unknown>;
  examplePayload?: TInput;
  sideEffects?: string[];
  /** Explicit reversibility class; derived safely when omitted (never 'reversible' for unsafe/unknown). */
  reversibility?: ReversibilityClass;
  /** Author-estimated rollback confidence in [0, 1]; derived when omitted. */
  rollbackConfidence?: number;
  /** True when the action causes effects outside gateway-managed state (email, payments, third parties). */
  externalSideEffect?: boolean;
  validate?: (input: unknown) => { ok: true; data: TInput } | { ok: false; hints: FieldErrorHint[] };
  dryRun?: (
    input: TInput
  ) => Promise<DryRunPreview | Partial<DryRunPreview>> | DryRunPreview | Partial<DryRunPreview>;
  snapshot?: (input: TInput) => Promise<Record<string, unknown>> | Record<string, unknown>;
  rollback?: (
    input: TInput,
    snapshot: Record<string, unknown>,
    output: TOutput
  ) => Promise<Record<string, unknown> | void> | Record<string, unknown> | void;
  handler: (input: TInput) => Promise<TOutput> | TOutput;
}

export interface RegistryOptions {
  appName: string;
  appVersion?: string;
  baseUrl?: string;
  description?: string;
  mode?: GatewayMode;
  apiKeys?: Record<string, string>;
  jwtAuth?: JWTAuthOptions | JWTVerifier;
  /** Milliseconds, or a duration string like "500ms"/"30s"/"15m"/"2h"/"1d". */
  actionTimeoutMs?: number | string;
  rateLimitRps?: number;
  rateLimitBurst?: number;
  maxBodyBytes?: number;
  maxRecords?: number;
  maxApprovals?: number;
  /** Milliseconds, or a duration string like "15m". */
  dryRunTtlMs?: number | string;
  enableGlobalRollback?: boolean;
  enableConsole?: boolean;
  /** Optional egress outbox (EXP-A / T8). When set, committed mutations emit
   * `record.committed` events through the PENDING -> COMMIT_CONFIRMED -> FLUSHED
   * state machine for plane delivery via EgressClient. */
  egressQueue?: EgressQueue;
}

export interface ExecuteHeaders {
  orgId?: string;
  dryRun?: boolean;
  idempotencyKey?: string;
  transactionId?: string;
  authHeader?: string;
  apiKey?: string;
}

export type ExecuteErrorStatus = 400 | 401 | 403 | 404 | 409 | 422 | 428 | 429 | 500 | 504;

export type ExecuteResult =
  | { status: 200; body: unknown; replayed?: boolean; rateLimit?: RateLimitMetadata }
  | { status: ExecuteErrorStatus; body: AgentErrorResponse; rateLimit?: RateLimitMetadata };

export interface StoredRecord {
  orgId: string;
  idempotencyKey: string;
  transactionId?: string;
  actionName: string;
  fingerprint: string;
  input: Record<string, unknown>;
  snapshot: Record<string, unknown>;
  output: unknown;
  rolledBack: boolean;
  createdAt: string;
  actorSub?: string;
  actorAct?: string;
  recordSeq: number;
}

export interface RecordRangePage {
  records: StoredRecord[];
  nextSinceSeq: number;
  gaps: number[];
}

export interface StoredApproval {
  orgId: string;
  actionName: string;
  method: HttpMethod;
  path: string;
  fingerprint: string;
  expiresAtMs: number;
}
