import { createHash } from "node:crypto";

export interface FieldErrorHint {
  field: string;
  issue: string;
  expectedType: string;
  allowedValues?: unknown[];
  constraints?: Record<string, unknown>;
  suggestedFix: string;
  exampleValue?: unknown;
}

export interface AgentErrorResponse {
  status: "error";
  errorCode: string;
  message: string;
  actionName?: string;
  fieldHints: FieldErrorHint[];
  retryExample?: Record<string, unknown>;
  recoverySuggestion: string;
}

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
  warnings: string[];
}

export interface RollbackResult {
  status: "rolled_back" | "noop" | "partial_failure";
  idempotencyKey?: string;
  transactionId?: string;
  rolledBackActions: string[];
  restoredSnapshots: Record<string, unknown>[];
  errors: string[];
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
  method: "GET" | "POST" | "PUT" | "PATCH" | "DELETE";
  path: string;
  inputSchema: Record<string, unknown>;
  outputSchema?: Record<string, unknown> | null;
  annotations: MCPToolAnnotations;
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
  diagnostics_endpoint: string;
  rollback_endpoint: string;
  transaction_rollback_endpoint: string;
  global_rollback_endpoint: string | null;
  tools: MCPToolDefinition[];
}

export interface ActionDefinition<
  TInput extends Record<string, unknown> = Record<string, unknown>,
  TOutput = unknown,
> {
  name: string;
  description: string;
  method: "GET" | "POST" | "PUT" | "PATCH" | "DELETE";
  path: string;
  readOnly?: boolean;
  destructive?: boolean;
  idempotent?: boolean;
  requireDryRun?: boolean;
  inputSchema: Record<string, unknown>;
  outputSchema?: Record<string, unknown>;
  examplePayload?: TInput;
  sideEffects?: string[];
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
  maxRecords?: number;
  maxApprovals?: number;
  dryRunTtlMs?: number;
  enableGlobalRollback?: boolean;
}

export interface ExecuteHeaders {
  orgId?: string;
  dryRun?: boolean;
  idempotencyKey?: string;
  transactionId?: string;
}

export type ExecuteResult =
  | { status: 200; body: unknown; replayed?: boolean }
  | { status: 400 | 403 | 404 | 409 | 422 | 428 | 500; body: AgentErrorResponse };

interface StoredRecord {
  orgId: string;
  idempotencyKey: string;
  transactionId?: string;
  actionName: string;
  fingerprint: string;
  input: Record<string, unknown>;
  snapshot: Record<string, unknown>;
  output: unknown;
  rolledBack: boolean;
}

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function canonicalizeValue(value: unknown): unknown {
  if (Array.isArray(value)) {
    return value.map((item) => canonicalizeValue(item));
  }
  if (value instanceof Date) {
    return value.toISOString();
  }
  if (isPlainObject(value)) {
    const sorted: Record<string, unknown> = {};
    for (const key of Object.keys(value).sort()) {
      const prop = value[key];
      if (prop !== undefined) {
        sorted[key] = canonicalizeValue(prop);
      }
    }
    return sorted;
  }
  return value;
}

export function normalizeOrgId(raw?: string): string {
  const trimmed = (raw ?? "").trim();
  return trimmed.length > 0 ? trimmed : "default";
}

function compositeTenantKey(rawOrgId: string | undefined, key: string): [string, string] {
  const orgId = normalizeOrgId(rawOrgId);
  return [orgId, JSON.stringify([orgId, key])];
}

function setBoundedFifo<K, V>(map: Map<K, V>, key: K, val: V, max: number): void {
  if (max <= 0) {
    return;
  }
  map.delete(key);
  if (map.size >= max) {
    const oldest = map.keys().next();
    if (!oldest.done) {
      map.delete(oldest.value);
    }
  }
  map.set(key, val);
}

export function computeRequestFingerprint(
  method: string,
  path: string,
  payload: Record<string, unknown>,
  orgId?: string
): string {
  const canonical = JSON.stringify(
    canonicalizeValue({
      method: method.toUpperCase(),
      org_id: normalizeOrgId(orgId),
      path,
      payload,
    })
  );
  return createHash("sha256").update(canonical, "utf8").digest("hex");
}

export class AgentNativeTSRegistry {
  private readonly appName: string;
  private readonly appVersion: string;
  private readonly baseUrl: string;
  private readonly description: string;
  private readonly maxRecords: number;
  private readonly maxApprovals: number;
  private readonly dryRunTtlMs: number;
  private readonly enableGlobalRollback: boolean;
  private readonly actions = new Map<string, ActionDefinition<Record<string, unknown>, unknown>>();
  private readonly records = new Map<string, StoredRecord>();
  private readonly approvals = new Map<string, number>();

  constructor(options: RegistryOptions) {
    this.appName = options.appName;
    this.appVersion = options.appVersion ?? "0.2.0";
    this.baseUrl = (options.baseUrl ?? "http://localhost:3000").replace(/\/$/, "");
    this.description =
      options.description ??
      "Agent-First API surface with /llms.txt, MCP tools, X-Dry-Run previews, idempotency, and compensating rollbacks.";
    this.maxRecords = options.maxRecords ?? 1000;
    this.maxApprovals = options.maxApprovals ?? 1000;
    this.dryRunTtlMs = options.dryRunTtlMs ?? 900_000;
    this.enableGlobalRollback = options.enableGlobalRollback ?? false;
  }

  registerAction<
    TInput extends Record<string, unknown> = Record<string, unknown>,
    TOutput = unknown,
  >(def: ActionDefinition<TInput, TOutput>): void {
    this.actions.set(
      def.name,
      def as unknown as ActionDefinition<Record<string, unknown>, unknown>
    );
  }

  async execute(
    actionName: string,
    rawInput: Record<string, unknown>,
    headers: ExecuteHeaders = {}
  ): Promise<ExecuteResult> {
    const action = this.actions.get(actionName);
    if (!action) {
      const available = Array.from(this.actions.keys());
      return {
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
      };
    }

    let validatedInput: Record<string, unknown> = rawInput;
    if (action.validate) {
      const validation = action.validate(rawInput);
      if (!validation.ok) {
        return {
          status: 422,
          body: {
            status: "error",
            errorCode: "SCHEMA_VALIDATION_FAILED",
            message: `Validation failed for action '${action.name}'.`,
            actionName: action.name,
            fieldHints: validation.hints,
            retryExample: action.examplePayload,
            recoverySuggestion: "Apply each fieldHints[i].suggestedFix or use retryExample.",
          },
        };
      }
      validatedInput = validation.data;
    }

    const orgId = normalizeOrgId(headers.orgId);
    const fingerprint = computeRequestFingerprint(action.method, action.path, validatedInput, orgId);
    const [, approvalKey] = compositeTenantKey(orgId, fingerprint);

    if (headers.dryRun) {
      try {
        const preview = await this.buildDryRunPreview(action, validatedInput);
        setBoundedFifo(this.approvals, approvalKey, Date.now() + this.dryRunTtlMs, this.maxApprovals);
        return { status: 200, body: preview };
      } catch (err: unknown) {
        return {
          status: 500,
          body: {
            status: "error",
            errorCode: "DRY_RUN_FAILED",
            message: `Dry-run failed for action '${action.name}': ${String(err)}`,
            actionName: action.name,
            fieldHints: [],
            retryExample: action.examplePayload ?? validatedInput,
            recoverySuggestion: "Inspect action dryRun/snapshot dependencies and retry.",
          },
        };
      }
    }

    if (!action.readOnly && headers.idempotencyKey) {
      const [, recordKey] = compositeTenantKey(orgId, headers.idempotencyKey);
      const existing = this.records.get(recordKey);
      if (existing) {
        if (existing.rolledBack) {
          return {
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
              retryExample: validatedInput,
              recoverySuggestion: "Generate a fresh Idempotency-Key and retry.",
            },
          };
        }
        if (existing.actionName !== action.name || existing.fingerprint !== fingerprint) {
          return {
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
                  suggestedFix: "Supply a new Idempotency-Key for modified parameters.",
                  exampleValue: `${headers.idempotencyKey}-v2`,
                },
              ],
              retryExample: existing.input,
              recoverySuggestion: "Generate a fresh Idempotency-Key and retry.",
            },
          };
        }
        return { status: 200, body: existing.output, replayed: true };
      }
    }

    if (!action.readOnly && action.requireDryRun) {
      const expiresAt = this.approvals.get(approvalKey);
      if (expiresAt === undefined || expiresAt <= Date.now()) {
        if (expiresAt !== undefined) {
          this.approvals.delete(approvalKey);
        }
        return {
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
            retryExample: validatedInput,
            recoverySuggestion: "Execute with dryRun: true first, inspect plannedChanges, and retry live.",
          },
        };
      }
    }

    let snapshot: Record<string, unknown> = {};
    if (!action.readOnly && action.snapshot) {
      try {
        snapshot = await action.snapshot(validatedInput);
      } catch (err: unknown) {
        return {
          status: 500,
          body: {
            status: "error",
            errorCode: "SNAPSHOT_FAILED",
            message: `Pre-mutation snapshot failed for action '${action.name}': ${String(err)}`,
            actionName: action.name,
            fieldHints: [],
            retryExample: validatedInput,
            recoverySuggestion: "Verify target resource state and retry.",
          },
        };
      }
    }

    let output: unknown;
    try {
      output = await action.handler(validatedInput);
    } catch (err: unknown) {
      return {
        status: 500,
        body: {
          status: "error",
          errorCode: "INTERNAL_ACTION_ERROR",
          message: `Execution failed for action '${action.name}': ${String(err)}`,
          actionName: action.name,
          fieldHints: [],
          retryExample: validatedInput,
          recoverySuggestion: "Inspect error details or retry once transient conditions clear.",
        },
      };
    }

    if (!action.readOnly) {
      this.approvals.delete(approvalKey);
      if (headers.idempotencyKey) {
        const [, recordKey] = compositeTenantKey(orgId, headers.idempotencyKey);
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
          },
          this.maxRecords
        );
      }
    }

    return { status: 200, body: output, replayed: false };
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
        body: {
          status: "error",
          errorCode: "GLOBAL_ROLLBACK_DISABLED",
          message: "Global rollback is disabled on this registry instance.",
          fieldHints: [],
          recoverySuggestion:
            "Use rollback(idempotencyKey) or rollbackTransaction(transactionId), or set enableGlobalRollback: true.",
        },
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
  }

  generateMcpManifest(): MCPToolsManifest {
    const tools: MCPToolDefinition[] = [];
    for (const a of this.actions.values()) {
      const requiredHeaders: string[] = [];
      const optionalHeaders: string[] = ["X-Dry-Run", "X-Agent-Transaction-Id", "X-Org-Id"];
      if (!a.readOnly) {
        optionalHeaders.unshift("Idempotency-Key");
      }
      if (a.requireDryRun) {
        requiredHeaders.push("X-Dry-Run (required prior to live mutation)");
      }
      tools.push({
        name: a.name,
        description: a.description,
        method: a.method,
        path: a.path,
        inputSchema: a.inputSchema,
        outputSchema: a.outputSchema ?? null,
        annotations: {
          readOnlyHint: Boolean(a.readOnly),
          destructiveHint: Boolean(a.destructive),
          idempotentHint: a.idempotent ?? true,
          openWorldHint: false,
          supportsDryRun: true,
          supportsRollback: Boolean(a.rollback),
        },
        requiredHeaders,
        optionalHeaders,
        examplePayload: a.examplePayload ?? null,
      });
    }

    return {
      schema_version: "2025-03-26",
      app_name: this.appName,
      app_version: this.appVersion,
      base_url: this.baseUrl,
      llms_txt_url: "/llms.txt",
      rpc_endpoint: "/mcp/rpc",
      diagnostics_endpoint: "/mcp/diagnostics",
      rollback_endpoint: "/mcp/rollback/{idempotency_key}",
      transaction_rollback_endpoint: "/mcp/transactions/{transaction_id}/rollback",
      global_rollback_endpoint: this.enableGlobalRollback ? "/mcp/rollback-all" : null,
      tools,
    };
  }

  generateLlmsTxt(): string {
    const globalRollbackClause = this.enableGlobalRollback ? " or `POST /mcp/rollback-all`" : "";
    const lines: string[] = [
      `# ${this.appName} (v${this.appVersion})`,
      "",
      `> ${this.description}`,
      "",
      "## Agent Interaction Protocol",
      `- **MCP Tool Schema:** \`${this.baseUrl}/mcp/tools.json\``,
      `- **MCP JSON-RPC 2.0 Endpoint:** \`POST ${this.baseUrl}/mcp/rpc\``,
      `- **Agent Diagnostics & Telemetry:** \`GET ${this.baseUrl}/mcp/diagnostics\``,
      "- **Tenant Isolation (`X-Org-Id: <org_id>`):** Scope idempotency keys, dry-run approvals, diagnostics, and rollbacks per tenant (defaults to `default` when omitted or blank).",
      "- **Dry-Run Previews (`X-Dry-Run: true`):** Send `X-Dry-Run: true` on any action to validate inputs and inspect `planned_changes`, `state_diff`, `warnings`, and `side_effects` without mutating state.",
      "- **Idempotency (`Idempotency-Key: <uuid>`):** Attach `Idempotency-Key` on mutating requests for safe retries and single-action rollback (`POST /mcp/rollback/{idempotency_key}`).",
      `- **Multi-Step Transactions (\`X-Agent-Transaction-Id: <tx_id>\`):** Group multi-step mutations and rollback the entire workflow in LIFO order via \`POST /mcp/transactions/{transaction_id}/rollback\`${globalRollbackClause}.`,
      "- **Self-Correcting Errors:** Validation (`422`), precondition (`428`), and domain (`400`/`409`) errors return `fieldHints` and `retryExample` so you can fix parameters in a single retry.",
      "",
      "## Available Agent Actions",
      "",
    ];

    for (const a of this.actions.values()) {
      const flags: string[] = [a.readOnly ? "read-only" : "mutating"];
      if (a.destructive) {
        flags.push("destructive");
      }
      if (a.requireDryRun) {
        flags.push("requires-dry-run-first");
      }
      if (a.rollback) {
        flags.push("rollback-supported");
      }
      lines.push(`### \`${a.name}\` (${a.method} \`${a.path}\`) [${flags.join(", ")}]`);
      lines.push(a.description);
      if (a.examplePayload) {
        lines.push(`- **Example Payload:** \`${JSON.stringify(canonicalizeValue(a.examplePayload))}\``);
      }
      if (a.sideEffects && a.sideEffects.length > 0) {
        lines.push(`- **Side Effects:** ${a.sideEffects.join(", ")}`);
      }
      lines.push("");
    }

    return lines.join("\n").trim() + "\n";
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
      };
    }

    const rolledBackActions: string[] = [];
    const restoredSnapshots: Record<string, unknown>[] = [];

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
          return {
            status: "partial_failure",
            ...meta,
            rolledBackActions,
            restoredSnapshots,
            errors: [String(err)],
          };
        }
      }
      rec.rolledBack = true;
      rolledBackActions.push(rec.actionName);
      restoredSnapshots.push(restored);
    }

    return {
      status: "rolled_back",
      ...meta,
      rolledBackActions,
      restoredSnapshots,
      errors: [],
    };
  }
}
