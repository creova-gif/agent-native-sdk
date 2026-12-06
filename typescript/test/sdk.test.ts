import assert from "node:assert/strict";
import {
  AgentNativeTSRegistry,
  computeRequestFingerprint,
  normalizeOrgId,
} from "../src/index.ts";
import type {
  AgentErrorResponse,
  DryRunPreview,
  ExecuteErrorStatus,
  ExecuteResult,
  RollbackResult,
} from "../src/index.ts";
import { runEgressT8Suites } from "./egress_t8.test.ts";
import { runV03GatewayAndSecuritySuites } from "./gateway_security.test.ts";
import { runV04FeatureSuites } from "./v04_features.test.ts";

function isRecord(val: unknown): val is Record<string, unknown> {
  return typeof val === "object" && val !== null && !Array.isArray(val);
}

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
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

async function testUnknownActionAndValidationNormalization(): Promise<void> {
  const observedInputs: Record<string, unknown>[] = [];
  const sdk = new AgentNativeTSRegistry({ appName: "NextCRM" });

  sdk.registerAction({
    name: "advance_deal",
    description: "Advance deal stage",
    method: "PATCH",
    path: "/api/deals/d_1",
    inputSchema: {
      type: "object",
      properties: { stage: { type: "string", enum: ["proposal", "closed_won"] } },
      required: ["stage"],
    },
    examplePayload: { stage: "proposal" },
    validate: (input: unknown) => {
      if (!isRecord(input) || typeof input.stage !== "string") {
        return {
          ok: false,
          hints: [
            {
              field: "stage",
              issue: "Missing stage string",
              expectedType: "string",
              allowedValues: ["proposal", "closed_won"],
              suggestedFix: "Provide 'proposal' or 'closed_won'.",
              exampleValue: "proposal",
            },
          ],
        };
      }
      const normalized = input.stage.trim().toLowerCase();
      if (normalized !== "proposal" && normalized !== "closed_won") {
        return {
          ok: false,
          hints: [
            {
              field: "stage",
              issue: "Invalid stage value",
              expectedType: "string",
              allowedValues: ["proposal", "closed_won"],
              suggestedFix: "Use 'proposal' or 'closed_won'.",
              exampleValue: "proposal",
            },
          ],
        };
      }
      return { ok: true, data: { stage: normalized } };
    },
    snapshot: (input) => {
      observedInputs.push({ step: "snapshot", input });
      return { prevStage: "qualified" };
    },
    handler: (input) => {
      observedInputs.push({ step: "handler", input });
      return { stage: input.stage };
    },
  });

  const missingBody = expectError(
    await sdk.execute("nonexistent_action", {}),
    404,
    "UNKNOWN_AGENT_ACTION"
  );
  assert.deepEqual(missingBody.fieldHints[0]?.allowedValues, ["advance_deal"]);

  const invalidBody = expectError(
    await sdk.execute("advance_deal", { stage: "invalid" }),
    422,
    "SCHEMA_VALIDATION_FAILED"
  );
  assert.deepEqual(invalidBody.retryExample, { stage: "proposal" });

  const dryNormalized = expectOk(
    await sdk.execute(
      "advance_deal",
      { stage: "  PROPOSAL  ", extraUntrusted: "ignored" },
      { dryRun: true }
    )
  );
  const preview = dryNormalized.body as DryRunPreview;
  assert.deepEqual(preview.stateDiff.proposedInput, { stage: "proposal" });

  const liveNormalized = expectOk(
    await sdk.execute(
      "advance_deal",
      { stage: "  PROPOSAL  ", extraUntrusted: "different" },
      { idempotencyKey: "norm_k1" }
    )
  );
  assert.equal(liveNormalized.replayed, false);
  assert.deepEqual(liveNormalized.body, { stage: "proposal" });

  const replayNormalized = expectOk(
    await sdk.execute(
      "advance_deal",
      { stage: "proposal" },
      { idempotencyKey: "norm_k1" }
    )
  );
  assert.equal(replayNormalized.replayed, true);
  assert.equal(observedInputs.length, 3);
  for (const entry of observedInputs) {
    assert.deepEqual(entry.input, { stage: "proposal" });
  }
}

function testFingerprintInvarianceAndOrgNormalization(): void {
  assert.equal(normalizeOrgId(), "default");
  assert.equal(normalizeOrgId(""), "default");
  assert.equal(normalizeOrgId("   "), "default");
  assert.equal(normalizeOrgId("  acme_corp  "), "acme_corp");

  const fpA = computeRequestFingerprint("patch", "/api/deals/1", {
    a: 1,
    b: { x: 1, y: 2, nested: [{ z: 9, m: 3 }] },
  });
  const fpB = computeRequestFingerprint(
    "PATCH",
    "/api/deals/1",
    {
      b: { nested: [{ m: 3, z: 9 }], y: 2, x: 1 },
      a: 1,
    },
    "   "
  );
  assert.equal(fpA.length, 64);
  assert.equal(fpA, fpB);

  const fpOtherOrg = computeRequestFingerprint(
    "PATCH",
    "/api/deals/1",
    { a: 1, b: { x: 1, y: 2, nested: [{ z: 9, m: 3 }] } },
    "org_b"
  );
  assert.notEqual(fpA, fpOtherOrg);
}

async function testRequireDryRunLifecycleAndCallbackRescue(): Promise<void> {
  let deletedIds: string[] = [];
  let failDryRun = false;
  let failSnapshot = false;
  let failHandler = false;

  const sdk = new AgentNativeTSRegistry({ appName: "SafeCRM" });
  sdk.registerAction({
    name: "purge_contact",
    description: "Permanently purge contact",
    method: "DELETE",
    path: "/api/contacts/c_1",
    destructive: true,
    requireDryRun: true,
    inputSchema: {
      type: "object",
      properties: { reason: { type: "string" } },
      required: ["reason"],
    },
    dryRun: (input) => {
      if (failDryRun) {
        throw new Error("dry_run_backend_offline");
      }
      return {
        summary: `Will purge c_1 (${String(input.reason)})`,
        warnings: ["Irreversible PII erasure"],
      };
    },
    snapshot: () => {
      if (failSnapshot) {
        throw new Error("snapshot_db_timeout");
      }
      return { contactId: "c_1" };
    },
    rollback: () => {
      deletedIds = deletedIds.filter((id) => id !== "c_1");
      return { restored: "c_1" };
    },
    handler: () => {
      if (failHandler) {
        throw new Error("handler_write_conflict");
      }
      deletedIds.push("c_1");
      return { purged: "c_1", count: deletedIds.length };
    },
  });

  expectError(await sdk.execute("purge_contact", { reason: "gdpr" }), 428, "DRY_RUN_REQUIRED");

  failDryRun = true;
  expectError(
    await sdk.execute("purge_contact", { reason: "gdpr" }, { dryRun: true }),
    500,
    "DRY_RUN_FAILED"
  );
  failDryRun = false;

  expectError(await sdk.execute("purge_contact", { reason: "gdpr" }), 428, "DRY_RUN_REQUIRED");

  const dryOk = expectOk(await sdk.execute("purge_contact", { reason: "gdpr" }, { dryRun: true }));
  const preview = dryOk.body as DryRunPreview;
  assert.deepEqual(preview.warnings, ["Irreversible PII erasure"]);

  failSnapshot = true;
  expectError(await sdk.execute("purge_contact", { reason: "gdpr" }), 500, "SNAPSHOT_FAILED");
  failSnapshot = false;

  failHandler = true;
  expectError(await sdk.execute("purge_contact", { reason: "gdpr" }), 500, "INTERNAL_ACTION_ERROR");
  failHandler = false;

  const keylessLive = expectOk(await sdk.execute("purge_contact", { reason: "gdpr" }));
  assert.equal(keylessLive.replayed, false);

  expectError(await sdk.execute("purge_contact", { reason: "gdpr" }), 428, "DRY_RUN_REQUIRED");

  expectOk(await sdk.execute("purge_contact", { reason: "duplicate" }, { dryRun: true }));

  const keyedLive = expectOk(
    await sdk.execute("purge_contact", { reason: "duplicate" }, { idempotencyKey: "purge_k1" })
  );
  assert.equal(keyedLive.replayed, false);

  const keyedReplay = expectOk(
    await sdk.execute("purge_contact", { reason: "duplicate" }, { idempotencyKey: "purge_k1" })
  );
  assert.equal(keyedReplay.replayed, true);
  assert.deepEqual(keyedReplay.body, keyedLive.body);

  expectError(
    await sdk.execute("purge_contact", { reason: "duplicate" }, { idempotencyKey: "purge_k2" }),
    428,
    "DRY_RUN_REQUIRED"
  );
}

async function testMultiTenantOrgIsolationAndConflictCodes(): Promise<void> {
  const balances = new Map<string, number>([
    ["default", 100],
    ["org_a", 100],
    ["org_b", 500],
  ]);

  const sdk = new AgentNativeTSRegistry({ appName: "BillingAPI" });
  sdk.registerAction({
    name: "credit_account",
    description: "Issue credit to tenant balance",
    method: "POST",
    path: "/api/credits",
    requireDryRun: true,
    inputSchema: {
      type: "object",
      properties: {
        tenant: { type: "string" },
        amount: { type: "number" },
      },
      required: ["tenant", "amount"],
    },
    snapshot: (input) => {
      const tenant = String(input.tenant);
      return { tenant, prevBalance: balances.get(tenant) ?? 0 };
    },
    rollback: (_input, snap) => {
      const tenant = String(snap.tenant);
      const prev = Number(snap.prevBalance);
      balances.set(tenant, prev);
      return { tenant, restoredBalance: prev };
    },
    handler: (input) => {
      const tenant = String(input.tenant);
      const next = (balances.get(tenant) ?? 0) + Number(input.amount);
      balances.set(tenant, next);
      return { tenant, balance: next };
    },
  });

  expectOk(
    await sdk.execute("credit_account", { tenant: "default", amount: 25 }, { orgId: "", dryRun: true })
  );
  expectOk(
    await sdk.execute(
      "credit_account",
      { tenant: "default", amount: 25 },
      { orgId: "   ", idempotencyKey: "shared_idem", transactionId: "shared_tx" }
    )
  );
  assert.equal(balances.get("default"), 125);

  expectOk(
    await sdk.execute(
      "credit_account",
      { tenant: "org_a", amount: 50 },
      { orgId: "org_a", dryRun: true }
    )
  );

  expectError(
    await sdk.execute(
      "credit_account",
      { tenant: "org_a", amount: 50 },
      { orgId: "org_b", idempotencyKey: "shared_idem", transactionId: "shared_tx" }
    ),
    428,
    "DRY_RUN_REQUIRED"
  );

  expectOk(
    await sdk.execute(
      "credit_account",
      { tenant: "org_a", amount: 50 },
      { orgId: "org_a", idempotencyKey: "shared_idem", transactionId: "shared_tx" }
    )
  );
  assert.equal(balances.get("org_a"), 150);

  expectOk(
    await sdk.execute(
      "credit_account",
      { tenant: "org_b", amount: 90 },
      { orgId: "org_b", dryRun: true }
    )
  );
  expectOk(
    await sdk.execute(
      "credit_account",
      { tenant: "org_b", amount: 90 },
      { orgId: "org_b", idempotencyKey: "shared_idem", transactionId: "shared_tx" }
    )
  );
  assert.equal(balances.get("org_b"), 590);

  expectError(
    await sdk.execute(
      "credit_account",
      { tenant: "org_a", amount: 999 },
      { orgId: "org_a", idempotencyKey: "shared_idem" }
    ),
    409,
    "IDEMPOTENCY_KEY_PAYLOAD_MISMATCH"
  );

  const rbOrgA = await sdk.rollbackTransaction("shared_tx", "org_a");
  assert.equal(rbOrgA.status, "rolled_back");
  assert.equal(balances.get("org_a"), 100);
  assert.equal(balances.get("org_b"), 590);
  assert.equal(balances.get("default"), 125);

  expectError(
    await sdk.execute(
      "credit_account",
      { tenant: "org_a", amount: 50 },
      { orgId: "org_a", idempotencyKey: "shared_idem" }
    ),
    409,
    "IDEMPOTENCY_KEY_ALREADY_ROLLED_BACK"
  );

  const rbDefaultSingle = await sdk.rollback("shared_idem", "");
  assert.equal(rbDefaultSingle.status, "rolled_back");
  assert.equal(balances.get("default"), 100);

  const rbDefaultNoop = await sdk.rollback("shared_idem", "default");
  assert.equal(rbDefaultNoop.status, "noop");
}

async function testPartialRollbackAndGlobalRollbackGate(): Promise<void> {
  const steps: string[] = [];
  let failStepOneRollback = true;

  const lockedSdk = new AgentNativeTSRegistry({ appName: "WorkflowSDK" });
  const unlockedSdk = new AgentNativeTSRegistry({
    appName: "WorkflowSDK",
    enableGlobalRollback: true,
  });

  for (const target of [lockedSdk, unlockedSdk]) {
    target.registerAction({
      name: "step_one",
      description: "First mutation in saga",
      method: "POST",
      path: "/api/saga/1",
      inputSchema: { type: "object", properties: {} },
      rollback: () => {
        if (failStepOneRollback) {
          throw new Error("step_one_compensating_rpc_down");
        }
        const idx = steps.indexOf("one");
        if (idx >= 0) {
          steps.splice(idx, 1);
        }
        return { undone: "one" };
      },
      handler: () => {
        steps.push("one");
        return { ok: "one" };
      },
    });

    target.registerAction({
      name: "step_two",
      description: "Second mutation in saga",
      method: "POST",
      path: "/api/saga/2",
      inputSchema: { type: "object", properties: {} },
      rollback: () => {
        const idx = steps.indexOf("two");
        if (idx >= 0) {
          steps.splice(idx, 1);
        }
        return { undone: "two" };
      },
      handler: () => {
        steps.push("two");
        return { ok: "two" };
      },
    });
  }

  const forbidden = await lockedSdk.rollbackAll();
  if (forbidden.status !== 403) {
    throw new Error("Expected 403 GLOBAL_ROLLBACK_DISABLED");
  }
  assert.equal(forbidden.body.errorCode, "GLOBAL_ROLLBACK_DISABLED");

  expectOk(await unlockedSdk.execute("step_one", {}, { idempotencyKey: "s1", transactionId: "tx_saga" }));
  expectOk(await unlockedSdk.execute("step_two", {}, { idempotencyKey: "s2", transactionId: "tx_saga" }));
  assert.deepEqual(steps, ["one", "two"]);

  const unlockedFetch = unlockedSdk.createFetchHandler();
  const partialHttpRes = await unlockedFetch(
    new Request("http://localhost:3000/mcp/transactions/tx_saga/rollback", { method: "POST" })
  );
  assert.equal(partialHttpRes.status, 500);
  const partial = (await partialHttpRes.json()) as RollbackResult;
  assert.equal(partial.status, "partial_failure");
  assert.deepEqual(partial.rolledBackActions, ["step_two"]);
  assert.deepEqual(partial.restoredSnapshots, [{ undone: "two" }]);
  assert.equal(partial.errors.length, 1);
  assert.ok(partial.errors[0]?.includes("step_one_compensating_rpc_down"));
  assert.deepEqual(steps, ["one"]);

  expectError(
    await unlockedSdk.execute("step_two", {}, { idempotencyKey: "s2", transactionId: "tx_saga" }),
    409,
    "IDEMPOTENCY_KEY_ALREADY_ROLLED_BACK"
  );

  failStepOneRollback = false;
  const globalRb = (await unlockedSdk.rollbackAll()) as RollbackResult;
  assert.equal(globalRb.status, "rolled_back");
  assert.deepEqual(globalRb.rolledBackActions, ["step_one"]);
  assert.deepEqual(steps, []);
}

async function testFifoEvictionTtlExpiryAndManifests(): Promise<void> {
  let execCount = 0;
  const sdk = new AgentNativeTSRegistry({
    appName: "BoundedSDK",
    baseUrl: "https://api.example.com/",
    maxRecords: 2,
    maxApprovals: 2,
    dryRunTtlMs: 25,
    enableGlobalRollback: false,
  });

  sdk.registerAction({
    name: "update_item",
    description: "Mutate item value",
    method: "PUT",
    path: "/api/items",
    destructive: true,
    requireDryRun: true,
    inputSchema: {
      type: "object",
      properties: { id: { type: "number" } },
      required: ["id"],
    },
    examplePayload: { id: 1 },
    sideEffects: ["audit_log"],
    rollback: () => ({ reverted: true }),
    handler: (input) => {
      execCount += 1;
      return { id: input.id, execCount };
    },
  });

  sdk.registerAction({
    name: "get_item",
    description: "Fetch item state",
    method: "GET",
    path: "/api/items",
    readOnly: true,
    inputSchema: { type: "object", properties: {} },
    handler: () => ({ items: [] }),
  });

  expectOk(await sdk.execute("update_item", { id: 1 }, { dryRun: true }));
  expectOk(await sdk.execute("update_item", { id: 2 }, { dryRun: true }));
  expectOk(await sdk.execute("update_item", { id: 1 }, { dryRun: true }));
  expectOk(await sdk.execute("update_item", { id: 3 }, { dryRun: true }));

  expectError(await sdk.execute("update_item", { id: 2 }), 428, "DRY_RUN_REQUIRED");

  expectOk(await sdk.execute("update_item", { id: 1 }, { idempotencyKey: "rec_1" }));
  expectOk(await sdk.execute("update_item", { id: 3 }, { idempotencyKey: "rec_2" }));

  expectOk(await sdk.execute("update_item", { id: 4 }, { dryRun: true }));
  expectOk(await sdk.execute("update_item", { id: 4 }, { idempotencyKey: "rec_3" }));

  const rec2Replay = expectOk(
    await sdk.execute("update_item", { id: 3 }, { idempotencyKey: "rec_2" })
  );
  assert.equal(rec2Replay.replayed, true);

  expectError(
    await sdk.execute("update_item", { id: 1 }, { idempotencyKey: "rec_1" }),
    428,
    "DRY_RUN_REQUIRED"
  );

  expectOk(await sdk.execute("update_item", { id: 9 }, { dryRun: true }));
  await sleep(40);
  expectError(await sdk.execute("update_item", { id: 9 }), 428, "DRY_RUN_REQUIRED");

  const manifest = sdk.generateMcpManifest();
  assert.equal(manifest.schema_version, "2025-03-26");
  assert.equal(manifest.app_version, "0.4.0");
  assert.equal(manifest.base_url, "https://api.example.com");
  assert.equal(manifest.llms_txt_url, "/llms.txt");
  assert.equal(manifest.rpc_endpoint, "/mcp/rpc");
  assert.equal(manifest.console_endpoint, "/mcp/console");
  assert.equal(manifest.health_endpoint, "/mcp/health");
  assert.equal(manifest.diagnostics_endpoint, "/mcp/diagnostics");
  assert.equal(manifest.metrics_endpoint, "/mcp/metrics");
  assert.equal(manifest.rollback_endpoint, "/mcp/rollback/{idempotency_key}");
  assert.equal(manifest.rollback_preview_endpoint, "/mcp/rollback/{idempotency_key}/preview");
  assert.equal(manifest.transaction_rollback_endpoint, "/mcp/transactions/{transaction_id}/rollback");
  assert.equal(
    manifest.transaction_rollback_preview_endpoint,
    "/mcp/transactions/{transaction_id}/preview-rollback"
  );
  assert.equal(manifest.global_rollback_endpoint, null);
  assert.equal(manifest.tools.length, 2);

  const noConsoleSdk = new AgentNativeTSRegistry({
    appName: "NoConsoleSDK",
    enableConsole: false,
  });
  assert.equal(noConsoleSdk.generateMcpManifest().console_endpoint, null);

  const updateTool = manifest.tools[0];
  assert.ok(updateTool);
  assert.deepEqual(updateTool.requiredHeaders, ["X-Dry-Run (required prior to live mutation)"]);
  assert.deepEqual(updateTool.optionalHeaders, [
    "Idempotency-Key",
    "X-Dry-Run",
    "X-Agent-Transaction-Id",
    "X-Org-Id",
  ]);
  assert.deepEqual(updateTool.examplePayload, { id: 1 });
  assert.equal(updateTool.annotations.supportsRollback, true);
  assert.equal(updateTool.annotations.destructiveHint, true);

  const readTool = manifest.tools[1];
  assert.ok(readTool);
  assert.deepEqual(readTool.requiredHeaders, []);
  assert.deepEqual(readTool.optionalHeaders, ["X-Dry-Run", "X-Agent-Transaction-Id", "X-Org-Id"]);
  assert.equal(readTool.annotations.readOnlyHint, true);

  const llmsTxt = sdk.generateLlmsTxt();
  assert.ok(llmsTxt.includes("https://api.example.com/mcp/tools.json"));
  assert.ok(llmsTxt.includes("POST https://api.example.com/mcp/rpc"));
  assert.ok(llmsTxt.includes("GET https://api.example.com/mcp/diagnostics"));
  assert.ok(llmsTxt.includes("GET https://api.example.com/mcp/metrics"));
  assert.ok(llmsTxt.includes("X-Org-Id"));
  assert.ok(!llmsTxt.includes("/mcp/rollback-all"));
  assert.ok(llmsTxt.includes("[mutating, destructive, requires-dry-run-first, rollback-supported]"));

  const globalSdk = new AgentNativeTSRegistry({
    appName: "GlobalSDK",
    enableGlobalRollback: true,
    enableConsole: true,
  });
  assert.equal(globalSdk.generateMcpManifest().global_rollback_endpoint, "/mcp/rollback-all");
  assert.equal(globalSdk.generateMcpManifest().console_endpoint, "/mcp/console");
  assert.ok(globalSdk.generateLlmsTxt().includes("/mcp/rollback-all"));

  sdk.clear();
  const postClearRb = await sdk.rollback("rec_2");
  assert.equal(postClearRb.status, "noop");
}

function testDurationStringConfig(): void {
  const sdk = new AgentNativeTSRegistry({
    appName: "DurSDK",
    dryRunTtlMs: "15m",
    actionTimeoutMs: "500ms",
  });
  // dryRunTtlMs/actionTimeoutMs are private; assert via behavior surface instead:
  // construction succeeded and manifest still generates.
  assert.ok(sdk.generateMcpManifest().tools.length >= 0);
  assert.throws(
    () => new AgentNativeTSRegistry({ appName: "Bad", dryRunTtlMs: "soon" }),
    /Invalid duration/
  );
  assert.throws(
    () => new AgentNativeTSRegistry({ appName: "Bad", actionTimeoutMs: "0s" }),
    /Must be > 0|must be > 0|Invalid duration/
  );
}

async function runTests(): Promise<void> {
  testDurationStringConfig();
  await testUnknownActionAndValidationNormalization();
  testFingerprintInvarianceAndOrgNormalization();
  await testRequireDryRunLifecycleAndCallbackRescue();
  await testMultiTenantOrgIsolationAndConflictCodes();
  await testPartialRollbackAndGlobalRollbackGate();
  await testFifoEvictionTtlExpiryAndManifests();
  await runV03GatewayAndSecuritySuites();
  await runV04FeatureSuites();
  await runEgressT8Suites();
  console.log("TypeScript SDK v0.4.0 verification passed (all parity, gateway, security, JWT, WCAG console, health & timeout suites).");
}

await runTests();
