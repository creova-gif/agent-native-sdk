import { canonicalizeValue, redactSensitiveData } from "./security.ts";
import type {
  ActionDefinition,
  MCPDiagnosticsResponse,
  MCPToolDefinition,
  MCPToolsManifest,
} from "./types.ts";

function escapePrometheusLabel(raw: string): string {
  return raw.replace(/\\/g, "\\\\").replace(/"/g, '\\"').replace(/\n/g, "\\n");
}

export function formatPrometheusMetrics(targetMetrics: MCPDiagnosticsResponse[]): string {
  const metricSpecs: Array<{
    name: string;
    help: string;
    select: (d: MCPDiagnosticsResponse) => number;
  }> = [
    {
      name: "agent_sdk_requests_total",
      help: "Total agent action requests processed per tenant.",
      select: (d) => d.total_requests,
    },
    {
      name: "agent_sdk_dry_runs_total",
      help: "Total X-Dry-Run previews executed per tenant.",
      select: (d) => d.dry_runs,
    },
    {
      name: "agent_sdk_idempotent_replays_total",
      help: "Total idempotent mutation replays served per tenant.",
      select: (d) => d.idempotent_replays,
    },
    {
      name: "agent_sdk_validation_errors_total",
      help: "Total schema validation errors returned per tenant.",
      select: (d) => d.validation_errors,
    },
    {
      name: "agent_sdk_self_healed_total",
      help: "Total 4xx to 2xx self-healed agent recoveries per tenant.",
      select: (d) => d.self_healed_count,
    },
    {
      name: "agent_sdk_rollbacks_total",
      help: "Total compensating rollbacks executed per tenant.",
      select: (d) => d.rollbacks,
    },
  ];

  const lines: string[] = [];
  for (const spec of metricSpecs) {
    lines.push(`# HELP ${spec.name} ${spec.help}`);
    lines.push(`# TYPE ${spec.name} counter`);
    for (const diag of targetMetrics) {
      const labelOrg = escapePrometheusLabel(diag.org_id);
      lines.push(`${spec.name}{org_id="${labelOrg}"} ${String(spec.select(diag))}`);
    }
  }
  return `${lines.join("\n")}\n`;
}

export interface ManifestConfig {
  appName: string;
  appVersion: string;
  baseUrl: string;
  description: string;
  enableConsole: boolean;
  enableGlobalRollback: boolean;
  actions: Iterable<ActionDefinition<Record<string, unknown>, unknown>>;
}

export function buildMcpManifest(cfg: ManifestConfig): MCPToolsManifest {
  const tools: MCPToolDefinition[] = [];
  for (const a of cfg.actions) {
    const requiredHeaders: string[] = [];
    const optionalHeaders: string[] = ["X-Dry-Run", "X-Agent-Transaction-Id", "X-Org-Id"];
    if (!a.readOnly) {
      optionalHeaders.unshift("Idempotency-Key");
    }
    if (a.requireDryRun) {
      requiredHeaders.push("X-Dry-Run (required prior to live mutation)");
    }
    const reversibility =
      a.reversibility ?? (a.readOnly ? "reversible" : a.rollback ? "compensatable" : "irreversible");
    const rollbackConfidence =
      a.rollbackConfidence ?? (reversibility === "reversible" ? 1 : reversibility === "compensatable" ? 0.5 : 0);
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
      reversibility,
      rollbackConfidence,
      externalSideEffect: Boolean(a.externalSideEffect),
      requiredHeaders,
      optionalHeaders,
      examplePayload: a.examplePayload
        ? (redactSensitiveData(a.examplePayload) as Record<string, unknown>)
        : null,
    });
  }

  return {
    schema_version: "2025-03-26",
    app_name: cfg.appName,
    app_version: cfg.appVersion,
    base_url: cfg.baseUrl,
    llms_txt_url: "/llms.txt",
    rpc_endpoint: "/mcp/rpc",
    console_endpoint: cfg.enableConsole ? "/mcp/console" : null,
    health_endpoint: "/mcp/health",
    diagnostics_endpoint: "/mcp/diagnostics",
    metrics_endpoint: "/mcp/metrics",
    rollback_endpoint: "/mcp/rollback/{idempotency_key}",
    rollback_preview_endpoint: "/mcp/rollback/{idempotency_key}/preview",
    transaction_rollback_endpoint: "/mcp/transactions/{transaction_id}/rollback",
    transaction_rollback_preview_endpoint: "/mcp/transactions/{transaction_id}/preview-rollback",
    global_rollback_endpoint: cfg.enableGlobalRollback ? "/mcp/rollback-all" : null,
    tools,
  };
}

export function buildLlmsTxt(cfg: ManifestConfig): string {
  const globalRollbackClause = cfg.enableGlobalRollback ? " or `POST /mcp/rollback-all`" : "";
  const lines: string[] = [
    `# ${cfg.appName} (v${cfg.appVersion})`,
    "",
    `> ${cfg.description}`,
    "",
    "## Agent Interaction Protocol",
    `- **MCP Tool Schema:** \`${cfg.baseUrl}/mcp/tools.json\``,
    `- **MCP JSON-RPC 2.0 Endpoint:** \`POST ${cfg.baseUrl}/mcp/rpc\``,
    `- **Health & Readiness Probe:** \`GET ${cfg.baseUrl}/mcp/health\``,
    `- **Agent Diagnostics & Telemetry:** \`GET ${cfg.baseUrl}/mcp/diagnostics\``,
    `- **Prometheus Metrics:** \`GET ${cfg.baseUrl}/mcp/metrics\``,
    "- **Tenant Isolation (`X-Org-Id: <org_id>`):** Scope idempotency keys, dry-run approvals, diagnostics, and rollbacks per tenant (defaults to `default` when omitted or blank).",
    "- **Dry-Run Previews (`X-Dry-Run: true`):** Send `X-Dry-Run: true` on any action to validate inputs and inspect `planned_changes`, `state_diff`, `warnings`, and `side_effects` without mutating state.",
    "- **Idempotency (`Idempotency-Key: <uuid>`):** Attach `Idempotency-Key` on mutating requests for safe retries, non-destructive rollback previews (`GET /mcp/rollback/{idempotency_key}/preview`), and single-action rollback (`POST /mcp/rollback/{idempotency_key}`).",
    `- **Multi-Step Transactions (\`X-Agent-Transaction-Id: <tx_id>\`):** Group multi-step mutations, preview LIFO steps via \`GET /mcp/transactions/{transaction_id}/preview-rollback\`, and rollback the entire workflow in LIFO order via \`POST /mcp/transactions/{transaction_id}/rollback\`${globalRollbackClause}.`,
    "- **Self-Correcting Errors:** Validation (`422`), precondition (`428`), and domain (`400`/`409`) errors return `fieldHints` and `retryExample` so you can fix parameters in a single retry.",
    "",
    "## Available Agent Actions",
    "",
  ];

  for (const a of cfg.actions) {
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
      lines.push(
        `- **Example Payload:** \`${JSON.stringify(
          canonicalizeValue(redactSensitiveData(a.examplePayload))
        )}\``
      );
    }
    if (a.sideEffects && a.sideEffects.length > 0) {
      lines.push(`- **Side Effects:** ${a.sideEffects.join(", ")}`);
    }
    lines.push("");
  }

  return lines.join("\n").trim() + "\n";
}
