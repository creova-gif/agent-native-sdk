import assert from "node:assert/strict";
import { createHmac, createSign, generateKeyPairSync } from "node:crypto";
import {
  AgentNativeTSRegistry,
  authenticateRequestHeaders,
  CONSOLE_CSP_POLICY,
  JWTVerifier,
  RemoteJWKSFetcher,
  renderConsoleHtml,
} from "../src/index.ts";
import type {
  AgentErrorResponse,
  ExecuteErrorStatus,
  ExecuteResult,
  MCPHealthResponse,
} from "../src/index.ts";

function encodeBase64UrlJson(obj: Record<string, unknown>): string {
  return Buffer.from(JSON.stringify(obj), "utf8").toString("base64url");
}

function signHs256Jwt(
  payload: Record<string, unknown>,
  secret: string,
  headerOverrides: Record<string, unknown> = {}
): string {
  const header = { alg: "HS256", typ: "JWT", ...headerOverrides };
  const hSeg = encodeBase64UrlJson(header);
  const pSeg = encodeBase64UrlJson(payload);
  const sig = createHmac("sha256", secret).update(`${hSeg}.${pSeg}`, "utf8").digest("base64url");
  return `${hSeg}.${pSeg}.${sig}`;
}

function signRs256Jwt(
  payload: Record<string, unknown>,
  privateKeyPem: string,
  kid?: string,
  headerOverrides: Record<string, unknown> = {}
): string {
  const header: Record<string, unknown> = {
    alg: "RS256",
    typ: "JWT",
    ...(kid !== undefined ? { kid } : {}),
    ...headerOverrides,
  };
  const hSeg = encodeBase64UrlJson(header);
  const pSeg = encodeBase64UrlJson(payload);
  const signer = createSign("RSA-SHA256");
  signer.update(`${hSeg}.${pSeg}`, "utf8");
  signer.end();
  const sig = signer.sign(privateKeyPem).toString("base64url");
  return `${hSeg}.${pSeg}.${sig}`;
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

async function testJwtVerifierHs256Rs256AndSecurityEdgeCases(): Promise<void> {
  let fakeNowMs = 1_700_000_000_000;
  const nowSec = Math.floor(fakeNowMs / 1000);
  const sharedSecret = "hs256_super_secret_federation_key_01";

  const hsVerifier = new JWTVerifier({
    secret: sharedSecret,
    issuer: "https://idp.acme.example",
    audience: "agent-gateway",
    clockSkewSeconds: 30,
    nowFn: () => fakeNowMs,
  });

  const validHsToken = signHs256Jwt(
    {
      sub: "agent_1",
      org_id: "org_federated_a",
      iss: "https://idp.acme.example",
      aud: ["other-service", "agent-gateway"],
      iat: nowSec - 10,
      nbf: nowSec + 15,
      exp: nowSec + 300,
    },
    sharedSecret
  );
  const verifiedHs = hsVerifier.extractOrgId(validHsToken);
  assert.equal(verifiedHs.ok, true);
  if (verifiedHs.ok) {
    assert.equal(verifiedHs.orgId, "org_federated_a");
    assert.equal(verifiedHs.claims.sub, "agent_1");
  }

  const algNoneToken = `${encodeBase64UrlJson({ alg: "none", typ: "JWT" })}.${encodeBase64UrlJson({
    org_id: "org_evil",
    iss: "https://idp.acme.example",
    aud: "agent-gateway",
  })}.`;
  const noneRes = hsVerifier.extractOrgId(algNoneToken);
  assert.equal(noneRes.ok, false);
  if (!noneRes.ok) {
    assert.equal(noneRes.status, 401);
    assert.equal(noneRes.error.errorCode, "INVALID_AUTH_TOKEN");
  }

  for (const malformed of ["", "only.two", "a.b.c.d", "bad$char.eyJvcmdfaWQiOiJhIn0.c2ln"]) {
    const malRes = hsVerifier.verifyToken(malformed);
    assert.equal(malRes.ok, false);
    if (!malRes.ok) {
      assert.equal(malRes.status, 401);
      assert.equal(malRes.error.errorCode, "INVALID_AUTH_TOKEN");
    }
  }

  const wrongSecretToken = signHs256Jwt(
    {
      org_id: "org_federated_a",
      iss: "https://idp.acme.example",
      aud: "agent-gateway",
      exp: nowSec + 300,
    },
    "wrong_secret_key"
  );
  const wrongSigRes = hsVerifier.extractOrgId(wrongSecretToken);
  assert.equal(wrongSigRes.ok, false);
  if (!wrongSigRes.ok) {
    assert.equal(wrongSigRes.status, 401);
    assert.equal(wrongSigRes.error.errorCode, "INVALID_AUTH_TOKEN");
  }

  const expiredToken = signHs256Jwt(
    {
      org_id: "org_federated_a",
      iss: "https://idp.acme.example",
      aud: "agent-gateway",
      exp: nowSec - 31,
    },
    sharedSecret
  );
  const expiredRes = hsVerifier.extractOrgId(expiredToken);
  assert.equal(expiredRes.ok, false);
  if (!expiredRes.ok) {
    assert.equal(expiredRes.status, 401);
    assert.equal(expiredRes.error.errorCode, "TOKEN_EXPIRED");
  }

  const futureNbfToken = signHs256Jwt(
    {
      org_id: "org_federated_a",
      iss: "https://idp.acme.example",
      aud: "agent-gateway",
      nbf: nowSec + 60,
      exp: nowSec + 300,
    },
    sharedSecret
  );
  const nbfRes = hsVerifier.extractOrgId(futureNbfToken);
  assert.equal(nbfRes.ok, false);
  if (!nbfRes.ok) {
    assert.equal(nbfRes.status, 401);
    assert.equal(nbfRes.error.errorCode, "INVALID_AUTH_TOKEN");
  }

  const wrongIssToken = signHs256Jwt(
    {
      org_id: "org_federated_a",
      iss: "https://rogue.idp.example",
      aud: "agent-gateway",
      exp: nowSec + 300,
    },
    sharedSecret
  );
  const issRes = hsVerifier.extractOrgId(wrongIssToken);
  assert.equal(issRes.ok, false);
  if (!issRes.ok) {
    assert.equal(issRes.status, 401);
    assert.equal(issRes.error.errorCode, "INVALID_AUTH_TOKEN");
  }

  const wrongAudToken = signHs256Jwt(
    {
      org_id: "org_federated_a",
      iss: "https://idp.acme.example",
      aud: ["billing-only"],
      exp: nowSec + 300,
    },
    sharedSecret
  );
  const audRes = hsVerifier.extractOrgId(wrongAudToken);
  assert.equal(audRes.ok, false);
  if (!audRes.ok) {
    assert.equal(audRes.status, 401);
    assert.equal(audRes.error.errorCode, "INVALID_AUTH_TOKEN");
  }

  const missingTenantToken = signHs256Jwt(
    {
      sub: "agent_without_org",
      org_id: "   ",
      iss: "https://idp.acme.example",
      aud: "agent-gateway",
      exp: nowSec + 300,
    },
    sharedSecret
  );
  const missingOrgRes = hsVerifier.extractOrgId(missingTenantToken);
  assert.equal(missingOrgRes.ok, false);
  if (!missingOrgRes.ok) {
    assert.equal(missingOrgRes.status, 403);
    assert.equal(missingOrgRes.error.errorCode, "MISSING_TENANT_CLAIM");
  }

  const kidHsVerifier = new JWTVerifier({
    secretsByKid: { k_rot_1: "sec_1", k_rot_2: "sec_2" },
    orgClaim: "tenant_id",
    nowFn: () => fakeNowMs,
  });
  const rotatedTok = signHs256Jwt(
    { tenant_id: "tenant_rotated", exp: nowSec + 120 },
    "sec_2",
    { kid: "k_rot_2" }
  );
  const rotatedRes = kidHsVerifier.extractOrgId(rotatedTok);
  assert.equal(rotatedRes.ok, true);
  if (rotatedRes.ok) {
    assert.equal(rotatedRes.orgId, "tenant_rotated");
  }

  const protoPollutionTok = signHs256Jwt(
    { tenant_id: "tenant_evil", exp: nowSec + 120 },
    "sec_2",
    { kid: "toString" }
  );
  assert.equal(kidHsVerifier.extractOrgId(protoPollutionTok).ok, false);

  const { publicKey, privateKey } = generateKeyPairSync("rsa", { modulusLength: 2048 });
  const otherPair = generateKeyPairSync("rsa", { modulusLength: 2048 });
  const publicPem = publicKey.export({ type: "spki", format: "pem" }).toString();
  const privatePem = privateKey.export({ type: "pkcs8", format: "pem" }).toString();
  const otherPrivatePem = otherPair.privateKey.export({ type: "pkcs8", format: "pem" }).toString();

  const rsToken = signRs256Jwt(
    {
      org_id: "org_rsa_enterprise",
      iss: "https://auth.enterprise.example",
      aud: "agent-sdk",
      exp: nowSec + 600,
    },
    privatePem,
    "rsa_kid_2026"
  );

  const defaultAlgVerifier = new JWTVerifier({
    publicKeysByKid: { rsa_kid_2026: publicPem },
  });
  const disallowedAlgRes = defaultAlgVerifier.extractOrgId(rsToken);
  assert.equal(disallowedAlgRes.ok, false);
  if (!disallowedAlgRes.ok) {
    assert.equal(disallowedAlgRes.status, 401);
    assert.equal(disallowedAlgRes.error.errorCode, "INVALID_AUTH_TOKEN");
  }

  const rsVerifier = new JWTVerifier({
    publicKeysByKid: { rsa_kid_2026: publicPem },
    allowedAlgorithms: ["RS256"],
    issuer: "https://auth.enterprise.example",
    audience: "agent-sdk",
    nowFn: () => fakeNowMs,
  });

  const validRs = rsVerifier.extractOrgId(rsToken);
  assert.equal(validRs.ok, true);
  if (validRs.ok) {
    assert.equal(validRs.orgId, "org_rsa_enterprise");
  }

  const wrongRsaKeyToken = signRs256Jwt(
    {
      org_id: "org_rsa_enterprise",
      iss: "https://auth.enterprise.example",
      aud: "agent-sdk",
      exp: nowSec + 600,
    },
    otherPrivatePem,
    "rsa_kid_2026"
  );
  const badRsaSig = rsVerifier.extractOrgId(wrongRsaKeyToken);
  assert.equal(badRsaSig.ok, false);
  if (!badRsaSig.ok) {
    assert.equal(badRsaSig.status, 401);
    assert.equal(badRsaSig.error.errorCode, "INVALID_AUTH_TOKEN");
  }

  fakeNowMs += 1_000_000;
  const nowExpiredRs = rsVerifier.extractOrgId(rsToken);
  assert.equal(nowExpiredRs.ok, false);
  if (!nowExpiredRs.ok) {
    assert.equal(nowExpiredRs.status, 401);
    assert.equal(nowExpiredRs.error.errorCode, "TOKEN_EXPIRED");
  }
}

async function testJwtAndApiKeyCoexistenceAndGatewayTenantMismatch(): Promise<void> {
  const jwtSecret = "hybrid_gateway_jwt_secret_key";
  const nowSec = Math.floor(Date.now() / 1000);
  const apiKeys = {
    sk_static_partner_b: "org_static_b",
  };

  const jwtOrgA = signHs256Jwt(
    { org_id: "org_jwt_a", iss: "https://issuer.local", exp: nowSec + 600 },
    jwtSecret
  );
  const expiredJwtOrgA = signHs256Jwt(
    { org_id: "org_jwt_a", iss: "https://issuer.local", exp: nowSec - 120 },
    jwtSecret
  );

  const directJwtAuth = authenticateRequestHeaders(
    apiKeys,
    { authHeader: `Bearer ${jwtOrgA}` },
    { secret: jwtSecret, issuer: "https://issuer.local" }
  );
  assert.deepEqual(directJwtAuth, { ok: true, orgId: "org_jwt_a" });

  const directMismatch = authenticateRequestHeaders(
    apiKeys,
    { authHeader: `Bearer ${jwtOrgA}`, orgId: "org_static_b" },
    { secret: jwtSecret, issuer: "https://issuer.local" }
  );
  assert.equal(directMismatch.ok, false);
  if (!directMismatch.ok) {
    assert.equal(directMismatch.status, 403);
    assert.equal(directMismatch.error.errorCode, "TENANT_MISMATCH");
  }

  const directApiKeyFallback = authenticateRequestHeaders(
    apiKeys,
    { apiKey: "sk_static_partner_b" },
    { secret: jwtSecret, issuer: "https://issuer.local" }
  );
  assert.deepEqual(directApiKeyFallback, { ok: true, orgId: "org_static_b" });

  const opaqueBearerFallback = authenticateRequestHeaders(
    apiKeys,
    { authHeader: "Bearer sk_static_partner_b" },
    { secret: jwtSecret, issuer: "https://issuer.local" }
  );
  assert.deepEqual(opaqueBearerFallback, { ok: true, orgId: "org_static_b" });

  const sdk = new AgentNativeTSRegistry({
    appName: "HybridAuthGateway",
    apiKeys,
    jwtAuth: { secret: jwtSecret, issuer: "https://issuer.local" },
  });

  sdk.registerAction({
    name: "record_event",
    description: "Record tenant-scoped audit event",
    method: "POST",
    path: "/api/events",
    inputSchema: {
      type: "object",
      properties: { event: { type: "string" } },
      required: ["event"],
    },
    handler: (input) => ({ recorded: input.event }),
  });

  const handler = sdk.createFetchHandler();

  const jwtRestOk = await handler(
    new Request("http://localhost:3000/api/events", {
      method: "POST",
      headers: {
        Authorization: `Bearer ${jwtOrgA}`,
        "Idempotency-Key": "idem_hybrid_1",
      },
      body: JSON.stringify({ event: "jwt_login" }),
    })
  );
  assert.equal(jwtRestOk.status, 200);

  const jwtTenantSpoof = await handler(
    new Request("http://localhost:3000/api/events", {
      method: "POST",
      headers: {
        Authorization: `Bearer ${jwtOrgA}`,
        "X-Org-Id": "org_static_b",
      },
      body: JSON.stringify({ event: "spoof_attempt" }),
    })
  );
  assert.equal(jwtTenantSpoof.status, 403);
  assert.equal(((await jwtTenantSpoof.json()) as AgentErrorResponse).errorCode, "TENANT_MISMATCH");

  const expiredRestRes = await handler(
    new Request("http://localhost:3000/api/events", {
      method: "POST",
      headers: { Authorization: `Bearer ${expiredJwtOrgA}` },
      body: JSON.stringify({ event: "late_call" }),
    })
  );
  assert.equal(expiredRestRes.status, 401);
  assert.equal(((await expiredRestRes.json()) as AgentErrorResponse).errorCode, "TOKEN_EXPIRED");

  const staticKeyRestOk = await handler(
    new Request("http://localhost:3000/api/events", {
      method: "POST",
      headers: {
        "X-API-Key": "sk_static_partner_b",
        "Idempotency-Key": "idem_hybrid_1",
      },
      body: JSON.stringify({ event: "static_key_call" }),
    })
  );
  assert.equal(staticKeyRestOk.status, 200);
  assert.equal(staticKeyRestOk.headers.get("x-idempotent-replay"), "false");

  const jwtMetricsRes = await handler(
    new Request("http://localhost:3000/mcp/metrics", {
      headers: { Authorization: `Bearer ${jwtOrgA}` },
    })
  );
  assert.equal(jwtMetricsRes.status, 200);
  const jwtMetricsBody = await jwtMetricsRes.text();
  assert.ok(jwtMetricsBody.includes('org_id="org_jwt_a"'));
  assert.ok(!jwtMetricsBody.includes('org_id="org_static_b"'));

  const jwtOnlySdk = new AgentNativeTSRegistry({
    appName: "JwtOnlyGateway",
    jwtAuth: new JWTVerifier({ secret: jwtSecret }),
  });
  jwtOnlySdk.registerAction({
    name: "ping_jwt",
    description: "JWT-protected ping",
    method: "GET",
    path: "/api/ping-jwt",
    readOnly: true,
    inputSchema: { type: "object", properties: {} },
    handler: () => ({ ok: true }),
  });
  expectError(await jwtOnlySdk.execute("ping_jwt", {}), 401, "AUTHENTICATION_REQUIRED");
  expectError(
    await jwtOnlySdk.execute("ping_jwt", {}, { authHeader: "Bearer malformed_token" }),
    401,
    "INVALID_AUTH_TOKEN"
  );
  expectOk(await jwtOnlySdk.execute("ping_jwt", {}, { authHeader: `Bearer ${jwtOrgA}` }));
}

async function testWcagGovernanceConsoleCspXssAndDisableGate(): Promise<void> {
  const xssAppName = `Evil<script>alert("xss")</script>&App'Name`;
  const rendered = renderConsoleHtml({
    appName: xssAppName,
    appVersion: `0.4.0"><img src=x onerror=alert(1)>`,
    mode: "enforcing",
  });

  assert.ok(!rendered.includes(`<script>alert("xss")</script>`));
  assert.ok(!rendered.includes(`<img src=x`));
  assert.ok(rendered.includes(`Evil&lt;script&gt;alert(&quot;xss&quot;)&lt;/script&gt;&amp;App&#39;Name`));
  assert.ok(rendered.includes(`<html lang="en">`));
  assert.ok(rendered.includes(`<meta name="viewport"`));
  assert.ok(rendered.includes(`href="#main-content"`));
  assert.ok(rendered.includes(`<header role="banner">`));
  assert.ok(rendered.includes(`<nav`));
  assert.ok(rendered.includes(`<main id="main-content"`));
  assert.ok(rendered.includes(`aria-live="polite"`));
  assert.ok(rendered.includes(`<dialog id="rollback-dialog"`));
  assert.ok(rendered.includes(`id="rollback-preview-box"`));
  assert.ok(rendered.includes(`lastTriggerElement.focus()`));
  assert.ok(rendered.includes(`#0F172A`));
  assert.ok(rendered.includes(`#38BDF8`));
  assert.ok(rendered.includes(`#10B981`));
  assert.ok(rendered.includes(`prefers-reduced-motion: reduce`));
  assert.ok(rendered.includes(`@media (max-width: 960px)`));

  const enabledSdk = new AgentNativeTSRegistry({ appName: xssAppName });
  assert.equal(enabledSdk.enableConsole, true);
  assert.equal(enabledSdk.generateMcpManifest().console_endpoint, "/mcp/console");

  const enabledHandler = enabledSdk.createFetchHandler();
  const consoleRes = await enabledHandler(new Request("http://localhost:3000/mcp/console"));
  assert.equal(consoleRes.status, 200);
  assert.equal(consoleRes.headers.get("content-type"), "text/html; charset=utf-8");
  assert.equal(consoleRes.headers.get("content-security-policy"), CONSOLE_CSP_POLICY);
  assert.equal(
    consoleRes.headers.get("content-security-policy"),
    "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'self'; img-src 'self' data:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
  );
  assertSecurityHeaders(consoleRes);
  const consoleBody = await consoleRes.text();
  assert.ok(consoleBody.includes(`<dialog id="rollback-dialog"`));
  assert.ok(!consoleBody.includes(`<script>alert("xss")</script>`));

  const disabledConsoleSdk = new AgentNativeTSRegistry({
    appName: "HeadlessGateway",
    enableConsole: false,
  });
  assert.equal(disabledConsoleSdk.generateMcpManifest().console_endpoint, null);
  const disabledHandler = disabledConsoleSdk.createFetchHandler();
  const disabledRes = await disabledHandler(new Request("http://localhost:3000/mcp/console"));
  assert.equal(disabledRes.status, 404);
  assertSecurityHeaders(disabledRes);
  const disabledErr = (await disabledRes.json()) as AgentErrorResponse;
  assert.equal(disabledErr.errorCode, "CONSOLE_DISABLED");
}

async function testHealthProbeAndActionTimeoutPreservingDryRunApproval(): Promise<void> {
  let shouldHang = true;
  let executions = 0;

  const sdk = new AgentNativeTSRegistry({
    appName: "ResilientGateway",
    actionTimeoutMs: 25,
  });

  sdk.registerAction({
    name: "slow_settlement",
    description: "Settle ledger batch with strict handler timeout",
    method: "POST",
    path: "/api/settlements",
    requireDryRun: true,
    inputSchema: {
      type: "object",
      properties: { batchId: { type: "string" } },
      required: ["batchId"],
    },
    handler: async (input) => {
      if (shouldHang) {
        await new Promise<void>((resolve) => {
          const t = setTimeout(resolve, 120);
          t.unref();
        });
      }
      executions += 1;
      return { settledBatch: input.batchId, executions };
    },
  });

  const directHealth = sdk.getHealth();
  assert.equal(directHealth.status, "ok");
  assert.equal(directHealth.app_name, "ResilientGateway");
  assert.equal(directHealth.app_version, "0.4.0");
  assert.equal(directHealth.mode, "enforcing");
  assert.equal(directHealth.store_backend, "in_memory");
  assert.equal(directHealth.store_healthy, true);
  assert.equal(directHealth.registered_actions, 1);
  assert.ok(directHealth.uptime_seconds >= 0);

  const handler = sdk.createFetchHandler();
  const healthRes = await handler(new Request("http://localhost:3000/mcp/health"));
  assert.equal(healthRes.status, 200);
  assertSecurityHeaders(healthRes);
  const httpHealth = (await healthRes.json()) as MCPHealthResponse;
  assert.equal(httpHealth.status, "ok");
  assert.equal(httpHealth.registered_actions, 1);
  assert.equal(httpHealth.store_backend, "in_memory");

  expectOk(
    await sdk.execute("slow_settlement", { batchId: "batch_01" }, { orgId: "org_t", dryRun: true })
  );
  assert.equal(sdk.listApprovals("org_t").length, 1);

  const timeoutErr = expectError(
    await sdk.execute(
      "slow_settlement",
      { batchId: "batch_01" },
      { orgId: "org_t", idempotencyKey: "settle_idem_1" }
    ),
    504,
    "ACTION_TIMEOUT"
  );
  assert.equal(timeoutErr.actionName, "slow_settlement");
  assert.equal(sdk.listApprovals("org_t").length, 1);
  assert.equal(sdk.listRecords("org_t").length, 0);

  const restTimeoutRes = await handler(
    new Request("http://localhost:3000/api/settlements", {
      method: "POST",
      headers: {
        "X-Org-Id": "org_t",
        "Idempotency-Key": "settle_idem_1",
      },
      body: JSON.stringify({ batchId: "batch_01" }),
    })
  );
  assert.equal(restTimeoutRes.status, 504);
  const restTimeoutBody = (await restTimeoutRes.json()) as AgentErrorResponse;
  assert.equal(restTimeoutBody.errorCode, "ACTION_TIMEOUT");
  assert.equal(sdk.listApprovals("org_t").length, 1);

  shouldHang = false;
  const recoveredLive = expectOk(
    await sdk.execute(
      "slow_settlement",
      { batchId: "batch_01" },
      { orgId: "org_t", idempotencyKey: "settle_idem_1" }
    )
  );
  assert.deepEqual(recoveredLive.body, { settledBatch: "batch_01", executions: 1 });
  assert.equal(sdk.listApprovals("org_t").length, 0);
  assert.equal(sdk.listRecords("org_t").length, 1);
}

function jwksDoc(keys: Record<string, unknown>[]): Uint8Array {
  return new TextEncoder().encode(JSON.stringify({ keys }));
}

function jwkFor(
  publicKey: ReturnType<typeof generateKeyPairSync>["publicKey"],
  kid: string,
  alg: string
): Record<string, unknown> {
  const jwk = publicKey.export({ format: "jwk" }) as unknown as Record<string, unknown>;
  return { ...jwk, kid, use: "sig", alg };
}

async function testRemoteJwksFetcherRotationCache(): Promise<void> {
  let fakeNowMs = 1_700_000_000_000;
  const nowSec = () => Math.floor(fakeNowMs / 1000);

  const { publicKey, privateKey } = generateKeyPairSync("rsa", { modulusLength: 2048 });
  const publicJwk = jwkFor(publicKey, "rsa_jwks_1", "RS256");

  const fetchCalls: string[] = [];
  let jwksResponse: { status: number; body: Uint8Array } = {
    status: 200,
    body: jwksDoc([publicJwk]),
  };
  const fetchFn = async (
    url: string,
    _timeoutMs: number
  ): Promise<{ status: number; body: Uint8Array }> => {
    fetchCalls.push(url);
    return jwksResponse;
  };
  const resolveFn = async (_host: string): Promise<ReadonlyArray<string>> => ["93.184.216.34"];

  const fetcher = new RemoteJWKSFetcher({
    jwksUrl: "https://idp.example.com/.well-known/jwks.json",
    refreshIntervalMs: 100_000,
    staleMaxAgeMs: 300_000,
    fetchFn,
    resolveFn,
    nowFn: () => fakeNowMs,
    autostart: false,
  });
  assert.equal(fetcher.state, "EMPTY");
  assert.equal(await fetcher.refresh(), true);
  assert.equal(fetcher.state, "FRESH");
  assert.deepEqual(fetchCalls, ["https://idp.example.com/.well-known/jwks.json"]);
  assert.equal(fetcher.successfulFetches, 1);

  const verifier = new JWTVerifier({
    publicKeysByKid: fetcher.keyView,
    allowedAlgorithms: ["RS256"],
    nowFn: () => fakeNowMs,
  });
  const token = signRs256Jwt(
    { org_id: "org_jwks", exp: nowSec() + 300 },
    privateKey.export({ type: "pkcs8", format: "pem" }).toString(),
    "rsa_jwks_1"
  );
  const okRes = verifier.extractOrgId(token);
  assert.equal(okRes.ok, true);
  if (okRes.ok) assert.equal(okRes.orgId, "org_jwks");

  // Empty key set must never poison the cache.
  jwksResponse = { status: 200, body: jwksDoc([]) };
  assert.equal(await fetcher.refresh(), false);
  assert.equal(fetcher.emptyKeys, 1);
  assert.notEqual(fetcher.getPublicKey("rsa_jwks_1"), undefined);

  // Malformed + 5xx retain the stale map (stale-while-error).
  jwksResponse = { status: 200, body: new TextEncoder().encode("not json") };
  assert.equal(await fetcher.refresh(), false);
  jwksResponse = { status: 503, body: new Uint8Array() };
  assert.equal(await fetcher.refresh(), false);
  assert.equal(fetcher.fetchErrors, 2);
  assert.notEqual(fetcher.getPublicKey("rsa_jwks_1"), undefined);

  // kid-miss is read-only — never a synchronous fetch.
  const callsBefore = fetchCalls.length;
  assert.equal(fetcher.getPublicKey("never_seen"), undefined);
  assert.equal(fetcher.kidMisses, 1);
  assert.equal(fetchCalls.length, callsBefore);

  // FRESH → STALE → EXPIRED; past staleMaxAge known kids fail closed,
  // pinned emergency keys still resolve.
  const pinnedFetcher = new RemoteJWKSFetcher({
    jwksUrl: "https://idp.example.com/jwks.json",
    refreshIntervalMs: 100_000,
    staleMaxAgeMs: 300_000,
    pinnedKeysByKid: { breakglass: "PINNED_PEM" },
    fetchFn: async () => ({ status: 200, body: jwksDoc([publicJwk]) }),
    resolveFn,
    nowFn: () => fakeNowMs,
    autostart: false,
  });
  assert.equal(await pinnedFetcher.refresh(), true);
  fakeNowMs += 150_000;
  assert.equal(pinnedFetcher.state, "STALE");
  fakeNowMs += 200_000;
  assert.equal(pinnedFetcher.state, "EXPIRED");
  assert.equal(pinnedFetcher.getPublicKey("rsa_jwks_1"), undefined);
  assert.equal(pinnedFetcher.getPublicKey("breakglass"), "PINNED_PEM");

  const expiredVerifier = new JWTVerifier({
    publicKeysByKid: pinnedFetcher.keyView,
    allowedAlgorithms: ["RS256"],
    nowFn: () => fakeNowMs,
  });
  assert.equal(expiredVerifier.extractOrgId(token).ok, false);

  // SSRF guards: https-only constructor + host allowlist + private DNS deny.
  assert.throws(
    () =>
      new RemoteJWKSFetcher({
        jwksUrl: "http://idp.example.com/jwks.json",
        autostart: false,
      }),
    /https/
  );
  assert.throws(
    () =>
      new RemoteJWKSFetcher({
        jwksUrl: "https://idp.example.com/jwks.json",
        allowedHosts: ["other.example.com"],
        autostart: false,
      }),
    /allowedHosts/
  );
  const ssrfCalls: string[] = [];
  const ssrfFetcher = new RemoteJWKSFetcher({
    jwksUrl: "https://metadata.google.internal/jwks.json",
    fetchFn: async (url: string) => {
      ssrfCalls.push(url);
      return { status: 200, body: new Uint8Array() };
    },
    resolveFn: async () => ["169.254.169.254"],
    autostart: false,
  });
  assert.equal(await ssrfFetcher.refresh(), false);
  assert.equal(ssrfFetcher.fetchErrors, 1);
  assert.equal(ssrfCalls.length, 0);
}

async function testRemoteJwksBodyCapAndEmptyResolution(): Promise<void> {
  const { publicKey } = generateKeyPairSync("rsa", { modulusLength: 2048 });
  const publicJwk = jwkFor(publicKey, "rsa_cap_1", "RS256");
  const resolveFn = async (_host: string): Promise<ReadonlyArray<string>> => ["93.184.216.34"];

  // Oversized injected body: rejected, metriced, prior map retained.
  let big = false;
  const fetcher = new RemoteJWKSFetcher({
    jwksUrl: "https://idp.example.com/jwks.json",
    maxBodyBytes: 1024,
    fetchFn: async () => ({
      status: 200,
      body: big
        ? new Uint8Array(jwksDoc([publicJwk]).length + 2048)
        : jwksDoc([publicJwk]),
    }),
    resolveFn,
    autostart: false,
  });
  assert.equal(await fetcher.refresh(), true);
  assert.equal(fetcher.getPublicKey("rsa_cap_1") !== undefined, true);
  big = true;
  assert.equal(await fetcher.refresh(), false);
  assert.equal(fetcher.responseTooLarge, 1);
  assert.equal(fetcher.fetchErrors, 1);
  assert.equal(fetcher.getPublicKey("rsa_cap_1") !== undefined, true);

  // Empty DNS resolution fails closed — fetchFn is never invoked.
  const emptyResolveFetcher = new RemoteJWKSFetcher({
    jwksUrl: "https://idp.example.com/jwks.json",
    fetchFn: async () => {
      throw new Error("must not be called");
    },
    resolveFn: async () => [],
    autostart: false,
  });
  assert.equal(await emptyResolveFetcher.refresh(), false);
  assert.equal(emptyResolveFetcher.fetchErrors, 1);
}

async function testEs256JwtVerifierParity(): Promise<void> {
  let fakeNowMs = 1_700_000_000_000;
  const nowSec = Math.floor(fakeNowMs / 1000);
  const { publicKey, privateKey } = generateKeyPairSync("ec", { namedCurve: "P-256" });
  const privatePem = privateKey.export({ type: "pkcs8", format: "pem" }).toString();
  const publicPem = publicKey.export({ type: "spki", format: "pem" }).toString();

  const signEs256 = (payload: Record<string, unknown>, kid: string): string => {
    const hSeg = encodeBase64UrlJson({ alg: "ES256", typ: "JWT", kid });
    const pSeg = encodeBase64UrlJson(payload);
    const signer = createSign("SHA256");
    signer.update(`${hSeg}.${pSeg}`, "utf8");
    signer.end();
    const sig = signer.sign({ key: privatePem, dsaEncoding: "ieee-p1363" }).toString("base64url");
    return `${hSeg}.${pSeg}.${sig}`;
  };

  const verifier = new JWTVerifier({
    publicKeysByKid: { ec_kid_1: publicPem },
    allowedAlgorithms: ["ES256"],
    nowFn: () => fakeNowMs,
  });
  const token = signEs256(
    { org_id: "org_ec_tenant", exp: nowSec + 300 },
    "ec_kid_1"
  );
  const res = verifier.extractOrgId(token);
  assert.equal(res.ok, true);
  if (res.ok) assert.equal(res.orgId, "org_ec_tenant");

  const hsVerifier = new JWTVerifier({ secret: "hs_secret" });
  const hsRes = hsVerifier.extractOrgId(token);
  assert.equal(hsRes.ok, false);
  if (!hsRes.ok) assert.equal(hsRes.error.errorCode, "INVALID_AUTH_TOKEN");

  const { privateKey: otherEc } = generateKeyPairSync("ec", { namedCurve: "P-256" });
  const badSigner = createSign("SHA256");
  const h2 = encodeBase64UrlJson({ alg: "ES256", typ: "JWT", kid: "ec_kid_1" });
  const p2 = encodeBase64UrlJson({ org_id: "org_ec_tenant", exp: nowSec + 300 });
  badSigner.update(`${h2}.${p2}`, "utf8");
  badSigner.end();
  const badTok = `${h2}.${p2}.${badSigner
    .sign({ key: otherEc.export({ type: "pkcs8", format: "pem" }).toString(), dsaEncoding: "ieee-p1363" })
    .toString("base64url")}`;
  assert.equal(verifier.extractOrgId(badTok).ok, false);
  fakeNowMs += 1;
}

export async function runV04FeatureSuites(): Promise<void> {
  await testJwtVerifierHs256Rs256AndSecurityEdgeCases();
  await testJwtAndApiKeyCoexistenceAndGatewayTenantMismatch();
  await testWcagGovernanceConsoleCspXssAndDisableGate();
  await testHealthProbeAndActionTimeoutPreservingDryRunApproval();
  await testRemoteJwksFetcherRotationCache();
  await testRemoteJwksBodyCapAndEmptyResolution();
  await testEs256JwtVerifierParity();
}
