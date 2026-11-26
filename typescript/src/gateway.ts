import { authenticateRequestHeaders, isPlainObject } from "./security.ts";
import type {
  ActionDefinition,
  ActiveApprovalSummary,
  AgentErrorResponse,
  ExecuteHeaders,
  ExecuteResult,
  GatewayMode,
  HttpMethod,
  MCPDiagnosticsResponse,
  MCPToolsManifest,
  RateLimitMetadata,
  RedactedExecutionRecord,
  RollbackPreview,
  RollbackResult,
} from "./types.ts";

export interface GatewayAdapterTarget {
  readonly appName: string;
  readonly appVersion: string;
  readonly baseUrl: string;
  readonly mode: GatewayMode;
  readonly maxBodyBytes: number;
  readonly enableConsole: boolean;
  readonly apiKeys: Record<string, string> | undefined;
  getRegisteredActions(): Iterable<ActionDefinition<Record<string, unknown>, unknown>>;
  hasAction(actionName: string): boolean;
  listActionNames(): string[];
  generateLlmsTxt(): string;
  generateMcpManifest(): MCPToolsManifest;
  getDiagnostics(orgId?: string): MCPDiagnosticsResponse;
  renderPrometheusMetrics(orgId?: string): string;
  listRecords(orgId?: string, limit?: number): RedactedExecutionRecord[];
  listApprovals(orgId?: string): ActiveApprovalSummary[];
  previewRollback(idempotencyKey: string, orgId?: string): RollbackPreview;
  previewTransactionRollback(transactionId: string, orgId?: string): RollbackPreview;
  rollback(idempotencyKey: string, orgId?: string): Promise<RollbackResult>;
  rollbackTransaction(transactionId: string, orgId?: string): Promise<RollbackResult>;
  rollbackAll(orgId?: string): Promise<RollbackResult | { status: 403; body: AgentErrorResponse }>;
  execute(
    actionName: string,
    rawInput: Record<string, unknown>,
    headers?: ExecuteHeaders
  ): Promise<ExecuteResult>;
}

const SECURITY_HEADERS: Record<string, string> = {
  "X-Content-Type-Options": "nosniff",
  "X-Frame-Options": "DENY",
  "Referrer-Policy": "no-referrer",
  "Cache-Control": "no-store",
};

function buildGatewayHeaders(
  mode: GatewayMode,
  contentType?: string,
  extraHeaders?: Record<string, string>
): Headers {
  const headers = new Headers(SECURITY_HEADERS);
  headers.set("X-Agent-Gateway-Mode", mode);
  if (contentType) {
    headers.set("Content-Type", contentType);
  }
  if (extraHeaders) {
    for (const [k, v] of Object.entries(extraHeaders)) {
      headers.set(k, v);
    }
  }
  return headers;
}

function jsonResponse(
  mode: GatewayMode,
  status: number,
  payload: unknown,
  extraHeaders?: Record<string, string>
): Response {
  return new Response(JSON.stringify(payload), {
    status,
    headers: buildGatewayHeaders(mode, "application/json; charset=utf-8", extraHeaders),
  });
}

function textResponse(
  mode: GatewayMode,
  status: number,
  body: string,
  contentType: string,
  extraHeaders?: Record<string, string>
): Response {
  return new Response(body, {
    status,
    headers: buildGatewayHeaders(mode, contentType, extraHeaders),
  });
}

function emptyResponse(
  mode: GatewayMode,
  status: number,
  extraHeaders?: Record<string, string>
): Response {
  return new Response(null, {
    status,
    headers: buildGatewayHeaders(mode, undefined, extraHeaders),
  });
}

function attachRateLimitHeaders(
  headers: Record<string, string>,
  rateLimit?: RateLimitMetadata,
  includeRetryAfter = false
): void {
  if (!rateLimit) {
    return;
  }
  headers["X-RateLimit-Limit"] = String(rateLimit.limit);
  headers["X-RateLimit-Remaining"] = String(rateLimit.remaining);
  if (includeRetryAfter || rateLimit.retryAfterSeconds > 0) {
    headers["Retry-After"] = String(rateLimit.retryAfterSeconds);
  }
}

function parseBooleanHeader(raw: string | null): boolean {
  if (raw === null) {
    return false;
  }
  const normalized = raw.trim().toLowerCase();
  return normalized === "true" || normalized === "1" || normalized === "yes";
}

function safeDecodeSegment(raw: string): { ok: true; value: string } | { ok: false } {
  try {
    return { ok: true, value: decodeURIComponent(raw) };
  } catch {
    return { ok: false };
  }
}

function rollbackStatusToHttpCode(status: RollbackResult["status"]): number {
  switch (status) {
    case "rolled_back":
    case "noop":
      return 200;
    case "partial_failure":
      return 500;
    default: {
      const _exhaustive: never = status;
      throw new Error(`Unhandled rollback status: ${String(_exhaustive)}`);
    }
  }
}

async function readBodyWithinLimit(
  request: Request,
  maxBodyBytes: number
): Promise<{ ok: true; text: string } | { ok: false; error: AgentErrorResponse }> {
  const buildTooLargeError = (observedBytes: number): AgentErrorResponse => ({
    status: "error",
    errorCode: "PAYLOAD_TOO_LARGE",
    message: `Request body exceeds maximum allowed size of ${String(maxBodyBytes)} bytes (observed >= ${String(observedBytes)} bytes).`,
    fieldHints: [
      {
        field: "body",
        issue: "Request payload exceeds maxBodyBytes limit",
        expectedType: `JSON payload <= ${String(maxBodyBytes)} bytes`,
        constraints: { maxBodyBytes, observedBytes },
        suggestedFix: `Reduce request payload size below ${String(maxBodyBytes)} bytes.`,
      },
    ],
    recoverySuggestion: "Trim oversized fields or paginate batch inputs before retrying.",
  });

  const contentLengthHeader = request.headers.get("content-length");
  if (contentLengthHeader !== null) {
    const parsedLength = Number(contentLengthHeader);
    if (Number.isFinite(parsedLength) && parsedLength > maxBodyBytes) {
      return { ok: false, error: buildTooLargeError(parsedLength) };
    }
  }

  if (!request.body) {
    return { ok: true, text: "" };
  }

  const reader = request.body.getReader();
  const chunks: Uint8Array[] = [];
  let totalBytes = 0;

  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) {
        break;
      }
      if (value) {
        totalBytes += value.byteLength;
        if (totalBytes > maxBodyBytes) {
          await reader.cancel();
          return { ok: false, error: buildTooLargeError(totalBytes) };
        }
        chunks.push(value);
      }
    }
  } finally {
    reader.releaseLock();
  }

  if (chunks.length === 0) {
    return { ok: true, text: "" };
  }

  const merged = new Uint8Array(totalBytes);
  let offset = 0;
  for (const chunk of chunks) {
    merged.set(chunk, offset);
    offset += chunk.byteLength;
  }

  return { ok: true, text: new TextDecoder("utf-8").decode(merged) };
}

interface MatchedRestRoute {
  action: ActionDefinition<Record<string, unknown>, unknown>;
  pathParams: Record<string, string>;
  staticScore: number;
}

function matchRestAction(
  actions: Iterable<ActionDefinition<Record<string, unknown>, unknown>>,
  method: string,
  pathname: string
):
  | { kind: "matched"; match: MatchedRestRoute }
  | { kind: "bad_encoding" }
  | { kind: "method_not_allowed"; allowedMethods: HttpMethod[] }
  | { kind: "none" } {
  const reqSegments = pathname.split("/").filter((s) => s.length > 0);
  let bestMatch: MatchedRestRoute | null = null;
  const pathMatchedMethods = new Set<HttpMethod>();

  for (const action of actions) {
    const tplSegments = action.path.split("/").filter((s) => s.length > 0);
    if (tplSegments.length !== reqSegments.length) {
      continue;
    }

    const extracted: Record<string, string> = {};
    let staticScore = 0;
    let segmentsMatch = true;

    for (let i = 0; i < tplSegments.length; i += 1) {
      const tpl = tplSegments[i] ?? "";
      const actual = reqSegments[i] ?? "";

      if (tpl.startsWith("{") && tpl.endsWith("}") && tpl.length > 2) {
        const paramName = tpl.slice(1, -1);
        const decoded = safeDecodeSegment(actual);
        if (!decoded.ok) {
          return { kind: "bad_encoding" };
        }
        extracted[paramName] = decoded.value;
      } else if (tpl.startsWith(":") && tpl.length > 1) {
        const paramName = tpl.slice(1);
        const decoded = safeDecodeSegment(actual);
        if (!decoded.ok) {
          return { kind: "bad_encoding" };
        }
        extracted[paramName] = decoded.value;
      } else if (tpl === actual) {
        staticScore += 1;
      } else {
        segmentsMatch = false;
        break;
      }
    }

    if (!segmentsMatch) {
      continue;
    }

    pathMatchedMethods.add(action.method);
    if (action.method === method) {
      if (bestMatch === null || staticScore > bestMatch.staticScore) {
        bestMatch = { action, pathParams: extracted, staticScore };
      }
    }
  }

  if (bestMatch !== null) {
    return { kind: "matched", match: bestMatch };
  }
  if (pathMatchedMethods.size > 0) {
    return { kind: "method_not_allowed", allowedMethods: Array.from(pathMatchedMethods) };
  }
  return { kind: "none" };
}

function extractRpcId(payload: unknown): string | number | null {
  if (!isPlainObject(payload)) {
    return null;
  }
  const rawId = payload.id;
  if (typeof rawId === "string" || typeof rawId === "number" || rawId === null) {
    return rawId;
  }
  return null;
}

async function handleMcpRpc(
  target: GatewayAdapterTarget,
  request: Request
): Promise<Response> {
  const transportAuth = authenticateRequestHeaders(target.apiKeys, request.headers);
  if (!transportAuth.ok) {
    return jsonResponse(target.mode, transportAuth.status, transportAuth.error);
  }

  const bodyResult = await readBodyWithinLimit(request, target.maxBodyBytes);
  if (!bodyResult.ok) {
    return jsonResponse(target.mode, 413, bodyResult.error);
  }

  let parsedRpc: unknown;
  try {
    parsedRpc = JSON.parse(bodyResult.text);
  } catch {
    return jsonResponse(target.mode, 200, {
      jsonrpc: "2.0",
      id: null,
      error: {
        code: -32700,
        message: "Parse error: malformed JSON in JSON-RPC request.",
      },
    });
  }

  if (
    !isPlainObject(parsedRpc) ||
    parsedRpc.jsonrpc !== "2.0" ||
    typeof parsedRpc.method !== "string" ||
    parsedRpc.method.trim().length === 0
  ) {
    return jsonResponse(target.mode, 200, {
      jsonrpc: "2.0",
      id: extractRpcId(parsedRpc),
      error: {
        code: -32600,
        message: "Invalid Request: expected JSON-RPC 2.0 envelope with string 'method'.",
      },
    });
  }

  if (
    "id" in parsedRpc &&
    parsedRpc.id !== undefined &&
    parsedRpc.id !== null &&
    typeof parsedRpc.id !== "string" &&
    typeof parsedRpc.id !== "number"
  ) {
    return jsonResponse(target.mode, 200, {
      jsonrpc: "2.0",
      id: null,
      error: {
        code: -32600,
        message: "Invalid Request: 'id' must be a string, number, or null.",
      },
    });
  }

  const rpcMethod = parsedRpc.method;
  if (rpcMethod.startsWith("notifications/")) {
    return emptyResponse(target.mode, 202);
  }

  const rpcId = extractRpcId(parsedRpc);
  const rawParams = parsedRpc.params;
  if (rawParams !== undefined && !isPlainObject(rawParams)) {
    return jsonResponse(target.mode, 200, {
      jsonrpc: "2.0",
      id: rpcId,
      error: {
        code: -32602,
        message: "Invalid params: 'params' must be a JSON object.",
      },
    });
  }

  if (rpcMethod === "ping") {
    return jsonResponse(target.mode, 200, {
      jsonrpc: "2.0",
      id: rpcId,
      result: {},
    });
  }

  if (rpcMethod === "initialize") {
    return jsonResponse(target.mode, 200, {
      jsonrpc: "2.0",
      id: rpcId,
      result: {
        protocolVersion: "2025-03-26",
        capabilities: {
          tools: { listChanged: false },
        },
        serverInfo: {
          name: target.appName,
          version: target.appVersion,
        },
        instructions:
          "Inspect /llms.txt or call tools/list. Supports X-Dry-Run, Idempotency-Key, X-Agent-Transaction-Id, and X-Org-Id.",
      },
    });
  }

  if (rpcMethod === "tools/list") {
    const manifest = target.generateMcpManifest();
    return jsonResponse(target.mode, 200, {
      jsonrpc: "2.0",
      id: rpcId,
      result: {
        tools: manifest.tools.map((tool) => ({
          name: tool.name,
          description: tool.description,
          inputSchema: tool.inputSchema,
          ...(tool.outputSchema ? { outputSchema: tool.outputSchema } : {}),
          annotations: tool.annotations,
        })),
      },
    });
  }

  if (rpcMethod === "tools/call") {
    if (!rawParams || typeof rawParams.name !== "string" || rawParams.name.trim().length === 0) {
      return jsonResponse(target.mode, 200, {
        jsonrpc: "2.0",
        id: rpcId,
        error: {
          code: -32602,
          message: "Invalid params: 'params.name' must be a non-empty tool name string.",
        },
      });
    }

    const toolName = rawParams.name;
    if (!target.hasAction(toolName)) {
      return jsonResponse(target.mode, 200, {
        jsonrpc: "2.0",
        id: rpcId,
        error: {
          code: -32602,
          message: `Unknown tool '${toolName}'.`,
          data: {
            availableTools: target.listActionNames(),
          },
        },
      });
    }

    const rawArgs = rawParams.arguments;
    if (rawArgs !== undefined && !isPlainObject(rawArgs)) {
      return jsonResponse(target.mode, 200, {
        jsonrpc: "2.0",
        id: rpcId,
        error: {
          code: -32602,
          message: "Invalid params: 'params.arguments' must be a JSON object.",
        },
      });
    }
    const toolArguments: Record<string, unknown> = rawArgs ?? {};

    const meta = isPlainObject(rawParams._meta) ? rawParams._meta : {};
    const metaOrgId =
      typeof meta.orgId === "string"
        ? meta.orgId
        : typeof meta.org_id === "string"
          ? meta.org_id
          : typeof meta["X-Org-Id"] === "string"
            ? meta["X-Org-Id"]
            : undefined;
    const metaDryRun =
      typeof meta.dryRun === "boolean"
        ? meta.dryRun
        : typeof meta.dry_run === "boolean"
          ? meta.dry_run
          : typeof meta["X-Dry-Run"] === "boolean"
            ? meta["X-Dry-Run"]
            : undefined;
    const metaIdempotencyKey =
      typeof meta.idempotencyKey === "string"
        ? meta.idempotencyKey
        : typeof meta.idempotency_key === "string"
          ? meta.idempotency_key
          : typeof meta["Idempotency-Key"] === "string"
            ? meta["Idempotency-Key"]
            : undefined;
    const metaTransactionId =
      typeof meta.transactionId === "string"
        ? meta.transactionId
        : typeof meta.transaction_id === "string"
          ? meta.transaction_id
          : typeof meta["X-Agent-Transaction-Id"] === "string"
            ? meta["X-Agent-Transaction-Id"]
            : undefined;

    const httpOrgHeader = request.headers.get("x-org-id");
    const httpDryRunHeader = request.headers.get("x-dry-run");
    const httpIdemHeader = request.headers.get("idempotency-key");
    const httpTxHeader = request.headers.get("x-agent-transaction-id");

    const effectiveRequestedOrg =
      httpOrgHeader !== null && httpOrgHeader.trim().length > 0 ? httpOrgHeader.trim() : metaOrgId;
    const effectiveDryRun =
      httpDryRunHeader !== null ? parseBooleanHeader(httpDryRunHeader) : Boolean(metaDryRun);
    const effectiveIdempotencyKey =
      httpIdemHeader !== null && httpIdemHeader.trim().length > 0
        ? httpIdemHeader.trim()
        : metaIdempotencyKey;
    const effectiveTransactionId =
      httpTxHeader !== null && httpTxHeader.trim().length > 0
        ? httpTxHeader.trim()
        : metaTransactionId;

    const callAuth = authenticateRequestHeaders(target.apiKeys, {
      authHeader: request.headers.get("authorization") ?? undefined,
      apiKey: request.headers.get("x-api-key") ?? undefined,
      orgId: effectiveRequestedOrg,
    });
    if (!callAuth.ok) {
      return jsonResponse(target.mode, callAuth.status, callAuth.error);
    }

    const execResult = await target.execute(toolName, toolArguments, {
      orgId: callAuth.orgId,
      dryRun: effectiveDryRun,
      idempotencyKey: effectiveIdempotencyKey,
      transactionId: effectiveTransactionId,
      authHeader: request.headers.get("authorization") ?? undefined,
      apiKey: request.headers.get("x-api-key") ?? undefined,
    });

    const extraHeaders: Record<string, string> = {
      "X-Agent-Action": toolName,
      "X-Dry-Run-Executed": effectiveDryRun && execResult.status === 200 ? "true" : "false",
      "X-Idempotent-Replay":
        execResult.status === 200 && Boolean(execResult.replayed) ? "true" : "false",
    };
    if (effectiveTransactionId) {
      extraHeaders["X-Agent-Transaction-Id"] = effectiveTransactionId;
    }
    attachRateLimitHeaders(extraHeaders, execResult.rateLimit, execResult.status === 429);

    if (execResult.status === 401 || execResult.status === 403 || execResult.status === 429) {
      return jsonResponse(target.mode, execResult.status, execResult.body, extraHeaders);
    }

    const isError = execResult.status !== 200;
    const structuredContent = isPlainObject(execResult.body)
      ? execResult.body
      : { value: execResult.body };

    return jsonResponse(
      target.mode,
      200,
      {
        jsonrpc: "2.0",
        id: rpcId,
        result: {
          content: [
            {
              type: "text",
              text: JSON.stringify(execResult.body),
            },
          ],
          structuredContent,
          isError,
        },
      },
      extraHeaders
    );
  }

  return jsonResponse(target.mode, 200, {
    jsonrpc: "2.0",
    id: rpcId,
    error: {
      code: -32601,
      message: `Method not found: '${rpcMethod}'.`,
    },
  });
}

function renderMinimalConsoleHtml(appName: string, appVersion: string): string {
  const safeTitle = appName.replace(/[<>&"']/g, "");
  const safeVersion = appVersion.replace(/[<>&"']/g, "");
  return `<!doctype html><html lang="en"><head><meta charset="utf-8"><title>${safeTitle} v${safeVersion} Console</title></head><body><h1>${safeTitle} (v${safeVersion}) Agent Console</h1><p>Endpoints: /llms.txt, /mcp/tools.json, /mcp/diagnostics, /mcp/metrics, /mcp/records, /mcp/approvals</p></body></html>`;
}

export function buildFetchHandler(
  target: GatewayAdapterTarget
): (request: Request) => Promise<Response> {
  return async (request: Request): Promise<Response> => {
    const parsedUrl = new URL(request.url, target.baseUrl);
    const pathname =
      parsedUrl.pathname.length > 1
        ? parsedUrl.pathname.replace(/\/+$/, "")
        : parsedUrl.pathname;
    const method = request.method.toUpperCase();

    const isControlPlaneRoute = pathname === "/llms.txt" || pathname.startsWith("/mcp/");
    switch (target.mode) {
      case "disabled": {
        if (isControlPlaneRoute) {
          const disabledBody: AgentErrorResponse = {
            status: "error",
            errorCode: "GATEWAY_DISABLED",
            message: "Agent control-plane endpoints are disabled when mode is 'disabled'.",
            fieldHints: [],
            recoverySuggestion:
              "Configure mode: 'enforcing' or 'shadow' to enable /llms.txt and /mcp routes.",
          };
          return jsonResponse(target.mode, 404, disabledBody);
        }
        break;
      }
      case "enforcing":
      case "shadow":
        break;
      default: {
        const _exhaustive: never = target.mode;
        throw new Error(`Unhandled gateway mode: ${String(_exhaustive)}`);
      }
    }

    const authenticateWithQueryOrg = () =>
      authenticateRequestHeaders(target.apiKeys, {
        authHeader: request.headers.get("authorization") ?? undefined,
        apiKey: request.headers.get("x-api-key") ?? undefined,
        orgId:
          request.headers.get("x-org-id") ??
          parsedUrl.searchParams.get("org_id") ??
          undefined,
      });

    if (method === "GET" && pathname === "/llms.txt") {
      return textResponse(
        target.mode,
        200,
        target.generateLlmsTxt(),
        "text/plain; charset=utf-8"
      );
    }

    if (method === "GET" && pathname === "/mcp/tools.json") {
      return jsonResponse(target.mode, 200, target.generateMcpManifest());
    }

    if (method === "GET" && pathname === "/mcp/console" && target.enableConsole) {
      const auth = authenticateWithQueryOrg();
      if (!auth.ok) {
        return jsonResponse(target.mode, auth.status, auth.error);
      }
      return textResponse(
        target.mode,
        200,
        renderMinimalConsoleHtml(target.appName, target.appVersion),
        "text/html; charset=utf-8"
      );
    }

    if (method === "GET" && pathname === "/mcp/diagnostics") {
      const auth = authenticateWithQueryOrg();
      if (!auth.ok) {
        return jsonResponse(target.mode, auth.status, auth.error);
      }
      return jsonResponse(target.mode, 200, target.getDiagnostics(auth.orgId));
    }

    if (method === "GET" && pathname === "/mcp/metrics") {
      const auth = authenticateWithQueryOrg();
      if (!auth.ok) {
        return jsonResponse(target.mode, auth.status, auth.error);
      }
      const explicitOrg =
        request.headers.get("x-org-id") ?? parsedUrl.searchParams.get("org_id");
      const hasConfiguredKeys =
        target.apiKeys !== undefined && Object.keys(target.apiKeys).length > 0;
      const metricsOrg =
        hasConfiguredKeys || (explicitOrg !== null && explicitOrg.trim().length > 0)
          ? auth.orgId
          : undefined;
      return textResponse(
        target.mode,
        200,
        target.renderPrometheusMetrics(metricsOrg),
        "text/plain; version=0.0.4; charset=utf-8"
      );
    }

    if (method === "GET" && pathname === "/mcp/records") {
      const auth = authenticateWithQueryOrg();
      if (!auth.ok) {
        return jsonResponse(target.mode, auth.status, auth.error);
      }
      const rawLimit = parsedUrl.searchParams.get("limit");
      const parsedLimit = rawLimit !== null ? Number.parseInt(rawLimit, 10) : 50;
      const safeLimit = Number.isFinite(parsedLimit) && parsedLimit >= 0 ? parsedLimit : 50;
      const records = target.listRecords(auth.orgId, safeLimit);
      return jsonResponse(target.mode, 200, {
        org_id: auth.orgId,
        count: records.length,
        records,
      });
    }

    if (method === "GET" && pathname === "/mcp/approvals") {
      const auth = authenticateWithQueryOrg();
      if (!auth.ok) {
        return jsonResponse(target.mode, auth.status, auth.error);
      }
      const approvals = target.listApprovals(auth.orgId);
      return jsonResponse(target.mode, 200, {
        org_id: auth.orgId,
        count: approvals.length,
        approvals,
      });
    }

    const rollbackPreviewMatch = /^\/mcp\/rollback\/([^/]+)\/preview$/.exec(pathname);
    if (method === "GET" && rollbackPreviewMatch) {
      const decoded = safeDecodeSegment(rollbackPreviewMatch[1] ?? "");
      if (!decoded.ok) {
        return jsonResponse(target.mode, 400, {
          status: "error",
          errorCode: "INVALID_URL_PARAMETER",
          message: "Malformed URL-encoded idempotency key.",
          fieldHints: [],
          recoverySuggestion: "Percent-encode path parameters as valid UTF-8 and retry.",
        } satisfies AgentErrorResponse);
      }
      const auth = authenticateWithQueryOrg();
      if (!auth.ok) {
        return jsonResponse(target.mode, auth.status, auth.error);
      }
      return jsonResponse(target.mode, 200, target.previewRollback(decoded.value, auth.orgId));
    }

    const txPreviewMatch = /^\/mcp\/transactions\/([^/]+)\/preview-rollback$/.exec(pathname);
    if (method === "GET" && txPreviewMatch) {
      const decoded = safeDecodeSegment(txPreviewMatch[1] ?? "");
      if (!decoded.ok) {
        return jsonResponse(target.mode, 400, {
          status: "error",
          errorCode: "INVALID_URL_PARAMETER",
          message: "Malformed URL-encoded transaction ID.",
          fieldHints: [],
          recoverySuggestion: "Percent-encode path parameters as valid UTF-8 and retry.",
        } satisfies AgentErrorResponse);
      }
      const auth = authenticateWithQueryOrg();
      if (!auth.ok) {
        return jsonResponse(target.mode, auth.status, auth.error);
      }
      return jsonResponse(
        target.mode,
        200,
        target.previewTransactionRollback(decoded.value, auth.orgId)
      );
    }

    const rollbackSingleMatch = /^\/mcp\/rollback\/([^/]+)$/.exec(pathname);
    if (method === "POST" && rollbackSingleMatch) {
      const decoded = safeDecodeSegment(rollbackSingleMatch[1] ?? "");
      if (!decoded.ok) {
        return jsonResponse(target.mode, 400, {
          status: "error",
          errorCode: "INVALID_URL_PARAMETER",
          message: "Malformed URL-encoded idempotency key.",
          fieldHints: [],
          recoverySuggestion: "Percent-encode path parameters as valid UTF-8 and retry.",
        } satisfies AgentErrorResponse);
      }
      const auth = authenticateWithQueryOrg();
      if (!auth.ok) {
        return jsonResponse(target.mode, auth.status, auth.error);
      }
      const rbResult = await target.rollback(decoded.value, auth.orgId);
      return jsonResponse(target.mode, rollbackStatusToHttpCode(rbResult.status), rbResult);
    }

    const txRollbackMatch = /^\/mcp\/transactions\/([^/]+)\/rollback$/.exec(pathname);
    if (method === "POST" && txRollbackMatch) {
      const decoded = safeDecodeSegment(txRollbackMatch[1] ?? "");
      if (!decoded.ok) {
        return jsonResponse(target.mode, 400, {
          status: "error",
          errorCode: "INVALID_URL_PARAMETER",
          message: "Malformed URL-encoded transaction ID.",
          fieldHints: [],
          recoverySuggestion: "Percent-encode path parameters as valid UTF-8 and retry.",
        } satisfies AgentErrorResponse);
      }
      const auth = authenticateWithQueryOrg();
      if (!auth.ok) {
        return jsonResponse(target.mode, auth.status, auth.error);
      }
      const rbResult = await target.rollbackTransaction(decoded.value, auth.orgId);
      return jsonResponse(target.mode, rollbackStatusToHttpCode(rbResult.status), rbResult);
    }

    if (method === "POST" && pathname === "/mcp/rollback-all") {
      const auth = authenticateWithQueryOrg();
      if (!auth.ok) {
        return jsonResponse(target.mode, auth.status, auth.error);
      }
      const globalResult = await target.rollbackAll(auth.orgId);
      if ("body" in globalResult) {
        return jsonResponse(target.mode, globalResult.status, globalResult.body);
      }
      return jsonResponse(
        target.mode,
        rollbackStatusToHttpCode(globalResult.status),
        globalResult
      );
    }

    if (method === "POST" && pathname === "/mcp/rpc") {
      return handleMcpRpc(target, request);
    }

    const routeLookup = matchRestAction(target.getRegisteredActions(), method, pathname);
    if (routeLookup.kind === "bad_encoding") {
      return jsonResponse(target.mode, 400, {
        status: "error",
        errorCode: "INVALID_URL_PARAMETER",
        message: "Malformed percent-encoding in URL path parameter.",
        fieldHints: [],
        recoverySuggestion: "Encode URL path segments using valid UTF-8 percent-encoding.",
      } satisfies AgentErrorResponse);
    }

    if (routeLookup.kind === "method_not_allowed") {
      return jsonResponse(
        target.mode,
        405,
        {
          status: "error",
          errorCode: "METHOD_NOT_ALLOWED",
          message: `HTTP method '${method}' is not allowed on '${pathname}'.`,
          fieldHints: [
            {
              field: "method",
              issue: `Unsupported HTTP method '${method}'`,
              expectedType: "string (HTTP method)",
              allowedValues: routeLookup.allowedMethods,
              suggestedFix: `Use one of: ${routeLookup.allowedMethods.join(", ")}.`,
              exampleValue: routeLookup.allowedMethods[0],
            },
          ],
          recoverySuggestion: "Inspect /mcp/tools.json for the expected HTTP method.",
        } satisfies AgentErrorResponse,
        { Allow: routeLookup.allowedMethods.join(", ") }
      );
    }

    if (routeLookup.kind === "none") {
      return jsonResponse(target.mode, 404, {
        status: "error",
        errorCode: "ROUTE_NOT_FOUND",
        message: `No agent route or action registered for ${method} ${pathname}.`,
        fieldHints: [],
        recoverySuggestion: "Inspect /llms.txt or /mcp/tools.json for available endpoints.",
      } satisfies AgentErrorResponse);
    }

    const restAuth = authenticateRequestHeaders(target.apiKeys, request.headers);
    if (!restAuth.ok) {
      return jsonResponse(target.mode, restAuth.status, restAuth.error);
    }

    const bodyResult = await readBodyWithinLimit(request, target.maxBodyBytes);
    if (!bodyResult.ok) {
      return jsonResponse(target.mode, 413, bodyResult.error);
    }

    let parsedBody: Record<string, unknown> = {};
    if (method === "GET") {
      for (const [k, v] of parsedUrl.searchParams.entries()) {
        parsedBody[k] = v;
      }
    }

    if (bodyResult.text.trim().length > 0) {
      let decodedJson: unknown;
      try {
        decodedJson = JSON.parse(bodyResult.text);
      } catch {
        return jsonResponse(target.mode, 400, {
          status: "error",
          errorCode: "INVALID_JSON_BODY",
          message: "Request body is not valid JSON.",
          actionName: routeLookup.match.action.name,
          fieldHints: [
            {
              field: "body",
              issue: "Malformed JSON syntax",
              expectedType: "JSON object",
              suggestedFix: "Send a valid UTF-8 JSON object matching inputSchema.",
            },
          ],
          retryExample: routeLookup.match.action.examplePayload,
          recoverySuggestion: "Fix JSON syntax errors and retry.",
        } satisfies AgentErrorResponse);
      }
      if (!isPlainObject(decodedJson)) {
        return jsonResponse(target.mode, 400, {
          status: "error",
          errorCode: "INVALID_PAYLOAD_TYPE",
          message: "Request JSON payload must be an object.",
          actionName: routeLookup.match.action.name,
          fieldHints: [
            {
              field: "body",
              issue: "Expected JSON object at root",
              expectedType: "object",
              suggestedFix: "Wrap parameters in a top-level JSON object.",
            },
          ],
          retryExample: routeLookup.match.action.examplePayload,
          recoverySuggestion: "Provide a JSON object matching inputSchema and retry.",
        } satisfies AgentErrorResponse);
      }
      parsedBody = { ...parsedBody, ...decodedJson };
    }

    const mergedInput: Record<string, unknown> = {
      ...parsedBody,
      ...routeLookup.match.pathParams,
    };

    const dryRunRequested = parseBooleanHeader(request.headers.get("x-dry-run"));
    const idempotencyKey = request.headers.get("idempotency-key")?.trim() || undefined;
    const transactionId = request.headers.get("x-agent-transaction-id")?.trim() || undefined;

    const execResult = await target.execute(routeLookup.match.action.name, mergedInput, {
      orgId: restAuth.orgId,
      dryRun: dryRunRequested,
      idempotencyKey,
      transactionId,
      authHeader: request.headers.get("authorization") ?? undefined,
      apiKey: request.headers.get("x-api-key") ?? undefined,
    });

    const responseHeaders: Record<string, string> = {
      "X-Agent-Action": routeLookup.match.action.name,
      "X-Dry-Run-Executed": dryRunRequested && execResult.status === 200 ? "true" : "false",
      "X-Idempotent-Replay":
        execResult.status === 200 && Boolean(execResult.replayed) ? "true" : "false",
    };
    if (transactionId) {
      responseHeaders["X-Agent-Transaction-Id"] = transactionId;
    }
    attachRateLimitHeaders(responseHeaders, execResult.rateLimit, execResult.status === 429);

    return jsonResponse(target.mode, execResult.status, execResult.body, responseHeaders);
  };
}
