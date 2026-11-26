import assert from "node:assert/strict";
import {
  AgentNativeTSRegistry,
  authenticateRequestHeaders,
  computePayloadDiff,
  redactSensitiveData,
  resolveGatewayMode,
  TenantRateLimiter,
} from "../src/index.ts";
import type {
  AgentErrorResponse,
  ExecuteErrorStatus,
  ExecuteResult,
  GatewayMode,
  MCPDiagnosticsResponse,
  MCPToolsManifest,
  PayloadDiff,
  RedactedExecutionRecord,
  RollbackPreview,
} from "../src/index.ts";

function isRecord(val: unknown): val is Record<string, unknown> {
  return typeof val === "object" && val !== null && !Array.isArray(val);
}

function expectOk(res: ExecuteResult): { status: 200; body: unknown; replayed?: boolean } {
  if (res.status !== 200) {
    throw new Error(`Expected 200 OK, got ${String(res.status)} (${res.body.errorCode})`);
  }
  return res;
}

function expectError(
  res: ExecuteResult,
  expectedStatus: ExecuteErrorStatus,
  expectedCode: string
): AgentErrorResponse {
  if (res.status === 200) {
    throw new Error(`Expected ${String(expectedStatus)} ${expectedCode}, got 200 OK`);
  }
  assert.equal(res.status, expectedStatus);
  assert.equal(res.body.errorCode, expectedCode);
  return res.body;
}

function assertSecurityHeaders(res: Response): void {
  assert.equal(res.headers.get("x-content-type-options"), "nosniff");
  assert.equal(res.headers.get("x-frame-options"), "DENY");
  assert.equal(res.headers.get("referrer-policy"), "no-referrer");
  assert.equal(res.headers.get("cache-control"), "no-store");
}

async function testConstantTimeApiKeyAuthAndTenantSpoofing(): Promise<void> {
  const apiKeys = {
    sk_live_org_a_very_long_secret_token_123456: "org_a",
    sk_short_b: "org_b",
  };

  const missing = authenticateRequestHeaders(apiKeys, {});
  assert.equal(missing.ok, false);
  if (!missing.ok) {
    assert.equal(missing.status, 401);
    assert.equal(missing.error.errorCode, "AUTHENTICATION_REQUIRED");
  }

  const wrong = authenticateRequestHeaders(apiKeys, { authHeader: "Bearer wrong_key" });
  assert.equal(wrong.ok, false);
  if (!wrong.ok) {
    assert.equal(wrong.status, 401);
  }

  const validImplicitOrg = authenticateRequestHeaders(apiKeys, {
    authHeader: "Bearer sk_live_org_a_very_long_secret_token_123456",
  });
  assert.deepEqual(validImplicitOrg, { ok: true, orgId: "org_a" });

  const mismatch = authenticateRequestHeaders(apiKeys, {
    apiKey: "sk_live_org_a_very_long_secret_token_123456",
    orgId: "org_b",
  });
  assert.equal(mismatch.ok, false);
  if (!mismatch.ok) {
    assert.equal(mismatch.status, 403);
    assert.equal(mismatch.error.errorCode, "TENANT_MISMATCH");
  }

  const sdk = new AgentNativeTSRegistry({ appName: "SecureSDK", apiKeys });
  sdk.registerAction({
    name: "read_balance",
    description: "Read tenant balance",
    method: "GET",
    path: "/api/balance",
    readOnly: true,
    inputSchema: { type: "object", properties: {} },
    handler: () => ({ ok: true }),
  });

  expectError(await sdk.execute("read_balance", {}), 401, "AUTHENTICATION_REQUIRED");
  expectError(
    await sdk.execute("read_balance", {}, { apiKey: "sk_short_b", orgId: "org_a" }),
    403,
    "TENANT_MISMATCH"
  );
  expectOk(await sdk.execute("read_balance", {}, { apiKey: "sk_short_b" }));

  const handler = sdk.createFetchHandler();

  const noAuthRest = await handler(new Request("http://localhost:3000/api/balance"));
  assert.equal(noAuthRest.status, 401);
  assertSecurityHeaders(noAuthRest);

  const mismatchRest = await handler(
    new Request("http://localhost:3000/api/balance", {
      headers: {
        Authorization: "Bearer sk_live_org_a_very_long_secret_token_123456",
        "X-Org-Id": "org_b",
      },
    })
  );
  assert.equal(mismatchRest.status, 403);
  const mismatchRestBody = (await mismatchRest.json()) as AgentErrorResponse;
  assert.equal(mismatchRestBody.errorCode, "TENANT_MISMATCH");

  const rpcSpoofRes = await handler(
    new Request("http://localhost:3000/mcp/rpc", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Authorization: "Bearer sk_live_org_a_very_long_secret_token_123456",
      },
      body: JSON.stringify({
        jsonrpc: "2.0",
        id: "spoof_1",
        method: "tools/call",
        params: {
          name: "read_balance",
          arguments: {},
          _meta: { orgId: "org_b" },
        },
      }),
    })
  );
  assert.equal(rpcSpoofRes.status, 403);
  const rpcSpoofBody = (await rpcSpoofRes.json()) as AgentErrorResponse;
  assert.equal(rpcSpoofBody.errorCode, "TENANT_MISMATCH");

  const unauthMetrics = await handler(new Request("http://localhost:3000/mcp/metrics"));
  assert.equal(unauthMetrics.status, 401);

  const authMetrics = await handler(
    new Request("http://localhost:3000/mcp/metrics", {
      headers: { "X-API-Key": "sk_short_b" },
    })
  );
  assert.equal(authMetrics.status, 200);
  const metricsText = await authMetrics.text();
  assert.ok(metricsText.includes('org_id="org_b"'));
  assert.ok(!metricsText.includes('org_id="org_a"'));
}

async function testGatewayModesAndEnvFallback(): Promise<void> {
  const prevEnv = process.env.AGENT_SDK_MODE;
  try {
    delete process.env.AGENT_SDK_MODE;
    assert.equal(resolveGatewayMode(), "enforcing");
    assert.equal(resolveGatewayMode("shadow"), "shadow");
    assert.equal(resolveGatewayMode("disabled"), "disabled");

    process.env.AGENT_SDK_MODE = "  SHADOW  ";
    assert.equal(resolveGatewayMode(), "shadow");
    assert.equal(resolveGatewayMode("enforcing"), "enforcing");

    process.env.AGENT_SDK_MODE = "bogus_mode";
    assert.throws(() => resolveGatewayMode(), /Invalid AGENT_SDK_MODE/);
    assert.throws(() => resolveGatewayMode("bad_explicit" as GatewayMode), /Invalid gateway mode/);
  } finally {
    if (prevEnv === undefined) {
      delete process.env.AGENT_SDK_MODE;
    } else {
      process.env.AGENT_SDK_MODE = prevEnv;
    }
  }

  for (const mode of ["enforcing", "shadow", "disabled"] as const) {
    const sdk = new AgentNativeTSRegistry({ appName: "ModeApp", mode });
    sdk.registerAction({
      name: "dangerous_op",
      description: "Requires dry run in enforcing mode",
      method: "POST",
      path: "/api/danger",
      requireDryRun: true,
      inputSchema: { type: "object", properties: {} },
      handler: () => ({ ran: mode }),
    });
    const fetchHandler = sdk.createFetchHandler();

    switch (mode) {
      case "enforcing": {
        expectError(await sdk.execute("dangerous_op", {}), 428, "DRY_RUN_REQUIRED");
        const llmsRes = await fetchHandler(new Request("http://localhost:3000/llms.txt"));
        assert.equal(llmsRes.status, 200);
        assert.equal(llmsRes.headers.get("x-agent-gateway-mode"), "enforcing");
        break;
      }
      case "shadow": {
        const res = expectOk(
          await sdk.execute("dangerous_op", {}, { idempotencyKey: "shadow_k1" })
        );
        assert.deepEqual(res.body, { ran: "shadow" });
        assert.equal(sdk.listRecords().length, 1);
        const toolsRes = await fetchHandler(new Request("http://localhost:3000/mcp/tools.json"));
        assert.equal(toolsRes.status, 200);
        assert.equal(toolsRes.headers.get("x-agent-gateway-mode"), "shadow");
        break;
      }
      case "disabled": {
        const res = expectOk(
          await sdk.execute("dangerous_op", {}, { idempotencyKey: "disabled_k1" })
        );
        assert.deepEqual(res.body, { ran: "disabled" });
        assert.equal(sdk.listRecords().length, 0);

        const llmsDisabled = await fetchHandler(new Request("http://localhost:3000/llms.txt"));
        assert.equal(llmsDisabled.status, 404);
        const restPassthrough = await fetchHandler(
          new Request("http://localhost:3000/api/danger", {
            method: "POST",
            body: JSON.stringify({}),
          })
        );
        assert.equal(restPassthrough.status, 200);
        break;
      }
      default: {
        const _exhaustive: never = mode;
        throw new Error(`Unhandled mode: ${String(_exhaustive)}`);
      }
    }
  }
}

async function testRedactionAndPayloadDiffConflict(): Promise<void> {
  const originalPayload = {
    customer: "Alice",
    tokens_used: 420,
    className: "tier_gold",
    api_key: "sk_secret_one",
    nested: {
      password: "pw_1",
      access_token: "at_1",
      cards: [{ cvv: "999", credit_card: "4111", label: "corp" }],
    },
  };
  const snapshotCopy = structuredClone(originalPayload);
  const redacted = redactSensitiveData(originalPayload) as Record<string, unknown>;

  assert.deepEqual(originalPayload, snapshotCopy);
  assert.equal(redacted.tokens_used, 420);
  assert.equal(redacted.className, "tier_gold");
  assert.equal(redacted.api_key, "[REDACTED]");
  const nestedRedacted = redacted.nested as Record<string, unknown>;
  assert.equal(nestedRedacted.password, "[REDACTED]");
  assert.equal(nestedRedacted.access_token, "[REDACTED]");
  const cardsRedacted = nestedRedacted.cards as Array<Record<string, unknown>>;
  assert.equal(cardsRedacted[0]?.cvv, "[REDACTED]");
  assert.equal(cardsRedacted[0]?.credit_card, "[REDACTED]");
  assert.equal(cardsRedacted[0]?.label, "corp");

  const deepObj = { l1: { l2: { l3: { l4: { l5: { l6: { l7: { secret: "too_deep" } } } } } } } };
  const deepRedacted = redactSensitiveData(deepObj) as {
    l1: { l2: { l3: { l4: { l5: { l6: { l7: unknown } } } } } };
  };
  assert.equal(deepRedacted.l1.l2.l3.l4.l5.l6.l7, "[REDACTED]");

  const diff = computePayloadDiff(
    { amount: 100, api_key: "sk_old", legacyFlag: true },
    { amount: 250, api_key: "sk_new", extraNote: "urgent", extraSecret: "s_added" }
  );
  assert.deepEqual(diff.added, { extraNote: "urgent", extraSecret: "[REDACTED]" });
  assert.deepEqual(diff.removed, { legacyFlag: true });
  assert.deepEqual(diff.changed, {
    amount: { previous: 100, current: 250 },
    api_key: { previous: "[REDACTED]", current: "[REDACTED]" },
  });
  assert.deepEqual(diff.changedFields, [
    "amount",
    "api_key",
    "extraNote",
    "extraSecret",
    "legacyFlag",
  ]);

  const sdk = new AgentNativeTSRegistry({ appName: "VaultApp" });
  sdk.registerAction({
    name: "rotate_webhook",
    description: "Configure webhook endpoint",
    method: "POST",
    path: "/api/webhooks",
    inputSchema: { type: "object", properties: {} },
    handler: (input) => ({ configuredUrl: input.url }),
  });

  expectOk(
    await sdk.execute(
      "rotate_webhook",
      { url: "https://a.example/hook", secret: "whsec_alpha", oldTag: "v1" },
      { idempotencyKey: "wh_idem_1" }
    )
  );

  const conflictErr = expectError(
    await sdk.execute(
      "rotate_webhook",
      { url: "https://b.example/hook", secret: "whsec_beta", newTag: "v2" },
      { idempotencyKey: "wh_idem_1" }
    ),
    409,
    "IDEMPOTENCY_KEY_PAYLOAD_MISMATCH"
  );
  assert.deepEqual(conflictErr.retryExample, {
    url: "https://a.example/hook",
    secret: "[REDACTED]",
    oldTag: "v1",
  });
  const attachedDiff = conflictErr.fieldHints[0]?.constraints?.diff as PayloadDiff;
  assert.deepEqual(attachedDiff.added, { newTag: "v2" });
  assert.deepEqual(attachedDiff.removed, { oldTag: "v1" });
  assert.deepEqual(attachedDiff.changed, {
    secret: { previous: "[REDACTED]", current: "[REDACTED]" },
    url: { previous: "https://a.example/hook", current: "https://b.example/hook" },
  });
}

async function testTenantRateLimiterAndRetryAfterHeaders(): Promise<void> {
  let virtualNow = 1_000_000;
  const limiter = new TenantRateLimiter({
    ratePerSecond: 2,
    burst: 2,
    maxOrgs: 2,
    nowFn: () => virtualNow,
  });

  assert.equal(limiter.consume("t1").allowed, true);
  assert.equal(limiter.consume("t1").allowed, true);
  const blocked = limiter.consume("t1");
  assert.equal(blocked.allowed, false);
  assert.equal(blocked.retryAfterSeconds, 1);

  virtualNow += 500;
  assert.equal(limiter.consume("t1").allowed, true);

  limiter.consume("t2");
  limiter.consume("t3");
  assert.equal(limiter.size(), 2);

  const sdk = new AgentNativeTSRegistry({
    appName: "RateLimitedSDK",
    rateLimitRps: 1,
    rateLimitBurst: 2,
  });
  sdk.registerAction({
    name: "ping_action",
    description: "Lightweight action",
    method: "POST",
    path: "/api/ping",
    inputSchema: { type: "object", properties: {} },
    handler: () => ({ pong: true }),
  });

  const handler = sdk.createFetchHandler();
  const r1 = await handler(
    new Request("http://localhost:3000/api/ping", {
      method: "POST",
      headers: { "X-Org-Id": "org_burst" },
      body: JSON.stringify({}),
    })
  );
  assert.equal(r1.status, 200);
  assert.equal(r1.headers.get("x-ratelimit-limit"), "2");
  assert.equal(r1.headers.get("x-ratelimit-remaining"), "1");

  const r2 = await handler(
    new Request("http://localhost:3000/api/ping", {
      method: "POST",
      headers: { "X-Org-Id": "org_burst" },
      body: JSON.stringify({}),
    })
  );
  assert.equal(r2.status, 200);
  assert.equal(r2.headers.get("x-ratelimit-remaining"), "0");

  const r3 = await handler(
    new Request("http://localhost:3000/api/ping", {
      method: "POST",
      headers: { "X-Org-Id": "org_burst" },
      body: JSON.stringify({}),
    })
  );
  assert.equal(r3.status, 429);
  assert.equal(r3.headers.get("retry-after"), "1");
  assert.equal(r3.headers.get("x-ratelimit-limit"), "2");
  assert.equal(r3.headers.get("x-ratelimit-remaining"), "0");
  const r3Body = (await r3.json()) as AgentErrorResponse;
  assert.equal(r3Body.errorCode, "RATE_LIMIT_EXCEEDED");

  const otherTenantRes = await handler(
    new Request("http://localhost:3000/api/ping", {
      method: "POST",
      headers: { "X-Org-Id": "org_other" },
      body: JSON.stringify({}),
    })
  );
  assert.equal(otherTenantRes.status, 200);
}

async function testRollbackPreviewsPrometheusMetricsAndSelfHealing(): Promise<void> {
  let stateItems: string[] = [];
  const sdk = new AgentNativeTSRegistry({ appName: "TelemetrySDK" });

  sdk.registerAction({
    name: "append_entry",
    description: "Append reversible entry",
    method: "POST",
    path: "/api/entries",
    requireDryRun: true,
    inputSchema: {
      type: "object",
      properties: { value: { type: "string" } },
      required: ["value"],
    },
    validate: (input) => {
      if (!isRecord(input) || typeof input.value !== "string" || input.value.length < 2) {
        return {
          ok: false,
          hints: [
            {
              field: "value",
              issue: "Minimum length is 2",
              expectedType: "string",
              suggestedFix: "Supply at least 2 characters.",
              exampleValue: "alpha",
            },
          ],
        };
      }
      return { ok: true, data: input };
    },
    snapshot: (input) => ({
      previousCount: stateItems.length,
      auth_token: "snap_secret_tok",
      addedValue: input.value,
    }),
    rollback: (_input, snap) => {
      const targetVal = String(snap.addedValue);
      stateItems = stateItems.filter((v) => v !== targetVal);
      return { remainingCount: stateItems.length };
    },
    handler: (input) => {
      stateItems.push(String(input.value));
      return { count: stateItems.length };
    },
  });

  assert.equal(sdk.getDiagnostics("unseen_tenant").total_requests, 0);

  expectError(
    await sdk.execute("append_entry", { value: "x" }, { orgId: "org_m", transactionId: "tx_m1" }),
    422,
    "SCHEMA_VALIDATION_FAILED"
  );
  expectError(
    await sdk.execute(
      "append_entry",
      { value: "first" },
      { orgId: "org_m", transactionId: "tx_m1" }
    ),
    428,
    "DRY_RUN_REQUIRED"
  );
  expectOk(
    await sdk.execute(
      "append_entry",
      { value: "first" },
      { orgId: "org_m", transactionId: "tx_m1", dryRun: true }
    )
  );
  expectOk(
    await sdk.execute(
      "append_entry",
      { value: "first" },
      { orgId: "org_m", idempotencyKey: "m_k1", transactionId: "tx_m1" }
    )
  );
  expectOk(
    await sdk.execute(
      "append_entry",
      { value: "first" },
      { orgId: "org_m", idempotencyKey: "m_k1", transactionId: "tx_m1" }
    )
  );

  expectOk(
    await sdk.execute(
      "append_entry",
      { value: "second" },
      { orgId: "org_m", transactionId: "tx_m1", dryRun: true }
    )
  );
  expectOk(
    await sdk.execute(
      "append_entry",
      { value: "second" },
      { orgId: "org_m", idempotencyKey: "m_k2", transactionId: "tx_m1" }
    )
  );
  assert.deepEqual(stateItems, ["first", "second"]);

  const handler = sdk.createFetchHandler();

  const singlePreviewRes = await handler(
    new Request("http://localhost:3000/mcp/rollback/m_k2/preview", {
      headers: { "X-Org-Id": "org_m" },
    })
  );
  assert.equal(singlePreviewRes.status, 200);
  const singlePreview = (await singlePreviewRes.json()) as RollbackPreview;
  assert.equal(singlePreview.wouldRollbackCount, 1);
  assert.equal(singlePreview.reversible, true);
  assert.deepEqual(singlePreview.lifoActions, ["append_entry"]);
  assert.equal(singlePreview.steps[0]?.snapshotPreview.auth_token, "[REDACTED]");
  assert.deepEqual(stateItems, ["first", "second"]);

  const txPreviewRes = await handler(
    new Request("http://localhost:3000/mcp/transactions/tx_m1/preview-rollback", {
      headers: { "X-Org-Id": "org_m" },
    })
  );
  assert.equal(txPreviewRes.status, 200);
  const txPreview = (await txPreviewRes.json()) as RollbackPreview;
  assert.equal(txPreview.wouldRollbackCount, 2);
  assert.equal(txPreview.reversible, true);
  assert.deepEqual(
    txPreview.steps.map((s) => s.idempotencyKey),
    ["m_k2", "m_k1"]
  );
  assert.deepEqual(stateItems, ["first", "second"]);

  const txRollbackRes = await handler(
    new Request("http://localhost:3000/mcp/transactions/tx_m1/rollback", {
      method: "POST",
      headers: { "X-Org-Id": "org_m" },
    })
  );
  assert.equal(txRollbackRes.status, 200);
  assert.deepEqual(stateItems, []);

  const diagRes = await handler(
    new Request("http://localhost:3000/mcp/diagnostics", {
      headers: { "X-Org-Id": "org_m" },
    })
  );
  const diag = (await diagRes.json()) as MCPDiagnosticsResponse;
  assert.equal(diag.org_id, "org_m");
  assert.equal(diag.total_requests, 7);
  assert.equal(diag.dry_runs, 2);
  assert.equal(diag.idempotent_replays, 1);
  assert.equal(diag.validation_errors, 1);
  assert.equal(diag.self_healed_count, 1);
  assert.equal(diag.rollbacks, 2);

  const metricsRes = await handler(
    new Request("http://localhost:3000/mcp/metrics", {
      headers: { "X-Org-Id": "org_m" },
    })
  );
  assert.equal(metricsRes.status, 200);
  assert.equal(
    metricsRes.headers.get("content-type"),
    "text/plain; version=0.0.4; charset=utf-8"
  );
  const metricsBody = await metricsRes.text();
  assert.ok(metricsBody.includes('agent_sdk_requests_total{org_id="org_m"} 7'));
  assert.ok(metricsBody.includes('agent_sdk_dry_runs_total{org_id="org_m"} 2'));
  assert.ok(metricsBody.includes('agent_sdk_idempotent_replays_total{org_id="org_m"} 1'));
  assert.ok(metricsBody.includes('agent_sdk_validation_errors_total{org_id="org_m"} 1'));
  assert.ok(metricsBody.includes('agent_sdk_self_healed_total{org_id="org_m"} 1'));
  assert.ok(metricsBody.includes('agent_sdk_rollbacks_total{org_id="org_m"} 2'));
}

async function testEndToEndWebFetchGatewayAndMcpRpc(): Promise<void> {
  const deals = new Map<string, string>([["d_42", "qualified"]]);
  const sdk = new AgentNativeTSRegistry({
    appName: "FetchGatewayCRM",
    maxBodyBytes: 256,
    enableConsole: true,
  });

  sdk.registerAction({
    name: "set_deal_stage",
    description: "Update deal stage by path parameter",
    method: "PATCH",
    path: "/api/deals/{dealId}",
    requireDryRun: true,
    inputSchema: {
      type: "object",
      properties: {
        dealId: { type: "string" },
        stage: { type: "string" },
        webhook_secret: { type: "string" },
      },
      required: ["dealId", "stage"],
    },
    snapshot: (input) => ({
      dealId: input.dealId,
      prevStage: deals.get(String(input.dealId)) ?? "none",
    }),
    rollback: (_input, snap) => {
      deals.set(String(snap.dealId), String(snap.prevStage));
      return { restoredStage: snap.prevStage };
    },
    handler: (input) => {
      const id = String(input.dealId);
      const stage = String(input.stage);
      deals.set(id, stage);
      return { dealId: id, stage, apiKeyEcho: input.webhook_secret };
    },
  });

  const handler = sdk.createFetchHandler();

  const llmsRes = await handler(new Request("http://localhost:3000/llms.txt"));
  assert.equal(llmsRes.status, 200);
  assertSecurityHeaders(llmsRes);
  assert.ok((await llmsRes.text()).includes("# FetchGatewayCRM (v0.3.0)"));

  const toolsRes = await handler(new Request("http://localhost:3000/mcp/tools.json"));
  assert.equal(toolsRes.status, 200);
  const manifest = (await toolsRes.json()) as MCPToolsManifest;
  assert.equal(manifest.console_endpoint, "/mcp/console");

  const initRes = await handler(
    new Request("http://localhost:3000/mcp/rpc", {
      method: "POST",
      body: JSON.stringify({ jsonrpc: "2.0", id: 1, method: "initialize", params: {} }),
    })
  );
  assert.equal(initRes.status, 200);
  const initJson = (await initRes.json()) as { result: { protocolVersion: string } };
  assert.equal(initJson.result.protocolVersion, "2025-03-26");

  const notifRes = await handler(
    new Request("http://localhost:3000/mcp/rpc", {
      method: "POST",
      body: JSON.stringify({ jsonrpc: "2.0", method: "notifications/initialized" }),
    })
  );
  assert.equal(notifRes.status, 202);
  assert.equal(await notifRes.text(), "");

  const parseErrRes = await handler(
    new Request("http://localhost:3000/mcp/rpc", { method: "POST", body: "{not_json" })
  );
  assert.equal(((await parseErrRes.json()) as { error: { code: number } }).error.code, -32700);

  const invalidReqRes = await handler(
    new Request("http://localhost:3000/mcp/rpc", {
      method: "POST",
      body: JSON.stringify({ jsonrpc: "1.0", id: 2, method: "ping" }),
    })
  );
  assert.equal(((await invalidReqRes.json()) as { error: { code: number } }).error.code, -32600);

  const unknownMethodRes = await handler(
    new Request("http://localhost:3000/mcp/rpc", {
      method: "POST",
      body: JSON.stringify({ jsonrpc: "2.0", id: 3, method: "resources/subscribe" }),
    })
  );
  assert.equal(
    ((await unknownMethodRes.json()) as { error: { code: number } }).error.code,
    -32601
  );

  const unknownToolRes = await handler(
    new Request("http://localhost:3000/mcp/rpc", {
      method: "POST",
      body: JSON.stringify({
        jsonrpc: "2.0",
        id: 4,
        method: "tools/call",
        params: { name: "missing_tool", arguments: {} },
      }),
    })
  );
  assert.equal(((await unknownToolRes.json()) as { error: { code: number } }).error.code, -32602);

  const listToolsRes = await handler(
    new Request("http://localhost:3000/mcp/rpc", {
      method: "POST",
      body: JSON.stringify({ jsonrpc: "2.0", id: 5, method: "tools/list" }),
    })
  );
  const listedTools = (await listToolsRes.json()) as {
    result: { tools: Array<{ name: string }> };
  };
  assert.equal(listedTools.result.tools[0]?.name, "set_deal_stage");

  const rpcDryRes = await handler(
    new Request("http://localhost:3000/mcp/rpc", {
      method: "POST",
      headers: { "X-Dry-Run": "true" },
      body: JSON.stringify({
        jsonrpc: "2.0",
        id: 6,
        method: "tools/call",
        params: {
          name: "set_deal_stage",
          arguments: { dealId: "d_42", stage: "closed_won", webhook_secret: "sec_rpc" },
          _meta: { dryRun: false },
        },
      }),
    })
  );
  assert.equal(rpcDryRes.headers.get("x-dry-run-executed"), "true");
  assert.equal(deals.get("d_42"), "qualified");

  const approvalsRes = await handler(new Request("http://localhost:3000/mcp/approvals"));
  const approvalsBody = (await approvalsRes.json()) as {
    count: number;
    approvals: Array<{ actionName: string; ttl_remaining_seconds: number }>;
  };
  assert.equal(approvalsBody.count, 1);
  assert.ok((approvalsBody.approvals[0]?.ttl_remaining_seconds ?? 0) > 0);

  const rpcLiveRes = await handler(
    new Request("http://localhost:3000/mcp/rpc", {
      method: "POST",
      body: JSON.stringify({
        jsonrpc: "2.0",
        id: 7,
        method: "tools/call",
        params: {
          name: "set_deal_stage",
          arguments: { dealId: "d_42", stage: "closed_won", webhook_secret: "sec_rpc" },
          _meta: { idempotencyKey: "rpc_idem_1", transactionId: "tx_e2e" },
        },
      }),
    })
  );
  assert.equal(rpcLiveRes.headers.get("x-idempotent-replay"), "false");
  assert.equal(rpcLiveRes.headers.get("x-agent-transaction-id"), "tx_e2e");
  assert.equal(deals.get("d_42"), "closed_won");

  const rpcReplayRes = await handler(
    new Request("http://localhost:3000/mcp/rpc", {
      method: "POST",
      body: JSON.stringify({
        jsonrpc: "2.0",
        id: 8,
        method: "tools/call",
        params: {
          name: "set_deal_stage",
          arguments: { dealId: "d_42", stage: "closed_won", webhook_secret: "sec_rpc" },
          _meta: { idempotencyKey: "rpc_idem_1", transactionId: "tx_e2e" },
        },
      }),
    })
  );
  assert.equal(rpcReplayRes.headers.get("x-idempotent-replay"), "true");

  const restDryRes = await handler(
    new Request("http://localhost:3000/api/deals/d_42", {
      method: "PATCH",
      headers: { "X-Dry-Run": "true" },
      body: JSON.stringify({ dealId: "spoofed_id", stage: "negotiation" }),
    })
  );
  assert.equal(restDryRes.status, 200);
  assert.equal(restDryRes.headers.get("x-agent-action"), "set_deal_stage");
  assert.equal(restDryRes.headers.get("x-dry-run-executed"), "true");

  const restLiveRes = await handler(
    new Request("http://localhost:3000/api/deals/d_42", {
      method: "PATCH",
      headers: { "Idempotency-Key": "rest_idem_1", "X-Agent-Transaction-Id": "tx_e2e" },
      body: JSON.stringify({ dealId: "spoofed_id", stage: "negotiation" }),
    })
  );
  assert.equal(restLiveRes.status, 200);
  const restLiveBody = (await restLiveRes.json()) as { dealId: string; stage: string };
  assert.equal(restLiveBody.dealId, "d_42");
  assert.equal(deals.get("d_42"), "negotiation");

  const recordsRes = await handler(new Request("http://localhost:3000/mcp/records"));
  const recordsBody = (await recordsRes.json()) as {
    count: number;
    records: RedactedExecutionRecord[];
  };
  assert.equal(recordsBody.count, 2);
  assert.equal(recordsBody.records[0]?.idempotencyKey, "rest_idem_1");
  assert.equal(recordsBody.records[1]?.input.webhook_secret, "[REDACTED]");

  const oversizedStream = new ReadableStream<Uint8Array>({
    start(controller) {
      controller.enqueue(new TextEncoder().encode("x".repeat(400)));
      controller.close();
    },
  });
  const tooLargeRes = await handler(
    new Request("http://localhost:3000/mcp/rpc", {
      method: "POST",
      body: oversizedStream,
      duplex: "half",
    } as RequestInit)
  );
  assert.equal(tooLargeRes.status, 413);
  assert.equal(((await tooLargeRes.json()) as AgentErrorResponse).errorCode, "PAYLOAD_TOO_LARGE");

  const globalBlockedRes = await handler(
    new Request("http://localhost:3000/mcp/rollback-all", { method: "POST" })
  );
  assert.equal(globalBlockedRes.status, 403);

  const singleRbRes = await handler(
    new Request("http://localhost:3000/mcp/rollback/rest_idem_1", { method: "POST" })
  );
  assert.equal(singleRbRes.status, 200);
  assert.equal(deals.get("d_42"), "closed_won");

  const txRbRes = await handler(
    new Request("http://localhost:3000/mcp/transactions/tx_e2e/rollback", { method: "POST" })
  );
  assert.equal(txRbRes.status, 200);
  assert.equal(deals.get("d_42"), "qualified");
}

export async function runV03GatewayAndSecuritySuites(): Promise<void> {
  await testConstantTimeApiKeyAuthAndTenantSpoofing();
  await testGatewayModesAndEnvFallback();
  await testRedactionAndPayloadDiffConflict();
  await testTenantRateLimiterAndRetryAfterHeaders();
  await testRollbackPreviewsPrometheusMetricsAndSelfHealing();
  await testEndToEndWebFetchGatewayAndMcpRpc();
}
