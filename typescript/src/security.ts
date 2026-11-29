import { createHash, timingSafeEqual } from "node:crypto";
import { JWTVerifier } from "./jwt.ts";
import type {
  AuthResult,
  ExecuteHeaders,
  GatewayMode,
  JWTAuthOptions,
  PayloadDiff,
  PayloadFieldChange,
  RateLimitDecision,
  TenantRateLimiterOptions,
} from "./types.ts";

const MAX_REDACTION_DEPTH = 6;
const REDACTED_LITERAL = "[REDACTED]";

const SENSITIVE_KEY_SUBSTRINGS = [
  "password",
  "passwd",
  "secret",
  "api_key",
  "apikey",
  "access_token",
  "refresh_token",
  "auth_token",
  "id_token",
  "authorization",
  "cookie",
  "private_key",
  "ssn",
  "credit_card",
  "cvv",
] as const;

export function isPlainObject(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value) && !(value instanceof Date);
}

export function canonicalizeValue(value: unknown): unknown {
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

export function compositeTenantKey(rawOrgId: string | undefined, key: string): [string, string] {
  const orgId = normalizeOrgId(rawOrgId);
  return [orgId, JSON.stringify([orgId, key])];
}

export function setBoundedFifo<K, V>(map: Map<K, V>, key: K, val: V, max: number): void {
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

function parseGatewayModeToken(raw: string, sourceLabel: string): GatewayMode {
  const normalized = raw.trim().toLowerCase();
  if (normalized === "enforcing" || normalized === "shadow" || normalized === "disabled") {
    return normalized;
  }
  throw new Error(
    `Invalid ${sourceLabel} '${raw}'. Expected 'enforcing', 'shadow', or 'disabled'.`
  );
}

export function resolveGatewayMode(explicitMode?: GatewayMode): GatewayMode {
  if (explicitMode !== undefined) {
    return parseGatewayModeToken(String(explicitMode), "gateway mode");
  }
  const envRaw = process.env.AGENT_SDK_MODE;
  if (envRaw === undefined || envRaw.trim().length === 0) {
    return "enforcing";
  }
  return parseGatewayModeToken(envRaw, "AGENT_SDK_MODE");
}

function extractCandidateApiKey(authHeader?: string, apiKey?: string): {
  candidate: string;
  hasCandidate: boolean;
} {
  if (authHeader !== undefined && authHeader.trim().length > 0) {
    const trimmed = authHeader.trim();
    if (/^bearer\s+/i.test(trimmed)) {
      const token = trimmed.replace(/^bearer\s+/i, "").trim();
      return { candidate: token, hasCandidate: token.length > 0 };
    }
    if (apiKey !== undefined && apiKey.trim().length > 0) {
      const direct = apiKey.trim();
      return { candidate: direct, hasCandidate: true };
    }
    return { candidate: "", hasCandidate: false };
  }
  if (apiKey !== undefined && apiKey.trim().length > 0) {
    const direct = apiKey.trim();
    return { candidate: direct, hasCandidate: true };
  }
  return { candidate: "", hasCandidate: false };
}

function extractRawAuthInputs(
  headers: Headers | ExecuteHeaders | Record<string, string | undefined>
): { authHeader?: string; apiKey?: string; orgId?: string } {
  if (headers instanceof Headers) {
    return {
      authHeader: headers.get("authorization") ?? undefined,
      apiKey: headers.get("x-api-key") ?? undefined,
      orgId: headers.get("x-org-id") ?? undefined,
    };
  }
  const record = headers as Record<string, unknown>;
  const authHeader =
    typeof record.authHeader === "string"
      ? record.authHeader
      : typeof record.authorization === "string"
        ? record.authorization
        : typeof record.Authorization === "string"
          ? record.Authorization
          : undefined;
  const apiKey =
    typeof record.apiKey === "string"
      ? record.apiKey
      : typeof record["x-api-key"] === "string"
        ? record["x-api-key"]
        : typeof record["X-API-Key"] === "string"
          ? record["X-API-Key"]
          : undefined;
  const orgId =
    typeof record.orgId === "string"
      ? record.orgId
      : typeof record["x-org-id"] === "string"
        ? record["x-org-id"]
        : typeof record["X-Org-Id"] === "string"
          ? record["X-Org-Id"]
          : undefined;
  return { authHeader, apiKey, orgId };
}

function sha256Digest(value: string): Buffer {
  return createHash("sha256").update(value, "utf8").digest();
}

function verifyDeclaredTenantMatch(
  authenticatedOrgRaw: string,
  declaredOrgRaw: string | undefined,
  credentialLabel: string
): AuthResult {
  const authenticatedOrg = normalizeOrgId(authenticatedOrgRaw);
  const declaredTrimmed = (declaredOrgRaw ?? "").trim();
  if (declaredTrimmed.length > 0 && declaredTrimmed !== authenticatedOrg) {
    return {
      ok: false,
      status: 403,
      error: {
        status: "error",
        errorCode: "TENANT_MISMATCH",
        message: `Authenticated ${credentialLabel} is bound to organization '${authenticatedOrg}', not '${declaredTrimmed}'.`,
        fieldHints: [
          {
            field: "headers.X-Org-Id",
            issue: `Requested org '${declaredTrimmed}' conflicts with ${credentialLabel} tenant '${authenticatedOrg}'`,
            expectedType: "string",
            allowedValues: [authenticatedOrg],
            suggestedFix: `Set X-Org-Id to '${authenticatedOrg}' or omit X-Org-Id so it defaults to the authenticated tenant.`,
            exampleValue: authenticatedOrg,
          },
        ],
        recoverySuggestion: `Align X-Org-Id / _meta.orgId with the authenticated ${credentialLabel} tenant and retry.`,
      },
    };
  }
  return { ok: true, orgId: authenticatedOrg };
}

export function authenticateRequestHeaders(
  apiKeys: Record<string, string> | undefined,
  headers: Headers | ExecuteHeaders | Record<string, string | undefined> = {},
  jwtAuth?: JWTAuthOptions | JWTVerifier
): AuthResult {
  const { authHeader, apiKey, orgId: declaredOrgRaw } = extractRawAuthInputs(headers);
  const configuredEntries = apiKeys ? Object.entries(apiKeys) : [];
  const hasApiKeys = configuredEntries.length > 0;
  const verifier =
    jwtAuth === undefined
      ? undefined
      : jwtAuth instanceof JWTVerifier
        ? jwtAuth
        : new JWTVerifier(jwtAuth);

  if (!hasApiKeys && verifier === undefined) {
    return { ok: true, orgId: normalizeOrgId(declaredOrgRaw) };
  }

  const trimmedAuthHeader = authHeader?.trim();
  const bearerToken =
    trimmedAuthHeader !== undefined && /^bearer\s+/i.test(trimmedAuthHeader)
      ? trimmedAuthHeader.replace(/^bearer\s+/i, "").trim()
      : undefined;

  if (verifier !== undefined && bearerToken !== undefined && bearerToken.split(".").length === 3) {
    const jwtResult = verifier.extractOrgId(bearerToken);
    if (!jwtResult.ok) {
      return { ok: false, status: jwtResult.status, error: jwtResult.error };
    }
    return verifyDeclaredTenantMatch(jwtResult.orgId, declaredOrgRaw, "JWT");
  }

  if (hasApiKeys) {
    const { candidate, hasCandidate } = extractCandidateApiKey(authHeader, apiKey);
    const candidateHash = sha256Digest(candidate);

    let matchedOrgRaw: string | null = null;
    for (const [configuredKey, boundOrg] of configuredEntries) {
      const configuredHash = sha256Digest(configuredKey);
      const equal = timingSafeEqual(candidateHash, configuredHash);
      if (hasCandidate && configuredKey.length > 0 && equal) {
        matchedOrgRaw = boundOrg;
      }
    }

    if (matchedOrgRaw !== null) {
      return verifyDeclaredTenantMatch(matchedOrgRaw, declaredOrgRaw, "API key");
    }

    if (verifier !== undefined && bearerToken !== undefined && bearerToken.includes(".")) {
      const malformedJwt = verifier.extractOrgId(bearerToken);
      if (!malformedJwt.ok) {
        return { ok: false, status: malformedJwt.status, error: malformedJwt.error };
      }
    }
  } else if (verifier !== undefined && trimmedAuthHeader !== undefined && trimmedAuthHeader.length > 0) {
    if (bearerToken !== undefined) {
      const malformedJwt = verifier.extractOrgId(bearerToken);
      if (!malformedJwt.ok) {
        return { ok: false, status: malformedJwt.status, error: malformedJwt.error };
      }
    }
    return {
      ok: false,
      status: 401,
      error: {
        status: "error",
        errorCode: "INVALID_AUTH_TOKEN",
        message: "Malformed Authorization header; expected 'Bearer <jwt>'.",
        fieldHints: [
          {
            field: "headers.Authorization",
            issue: "Authorization header must use Bearer JWT scheme",
            expectedType: "string (Bearer <jwt>)",
            suggestedFix: "Provide Authorization: Bearer <signed_jwt>.",
          },
        ],
        recoverySuggestion: "Attach a valid Bearer JWT in Authorization and retry.",
      },
    };
  }

  return {
    ok: false,
    status: 401,
    error: {
      status: "error",
      errorCode: "AUTHENTICATION_REQUIRED",
      message: hasApiKeys
        ? "Missing or invalid API key."
        : "Missing required Bearer JWT authentication token.",
      fieldHints: [
        {
          field: "headers.Authorization",
          issue:
            verifier !== undefined && hasApiKeys
              ? "Valid Bearer JWT, Bearer API key, or X-API-Key header is required"
              : verifier !== undefined
                ? "Valid Bearer JWT header is required"
                : "Valid Bearer token or X-API-Key header is required",
          expectedType: verifier !== undefined ? "string (Bearer <token>)" : "string (Bearer <api_key>)",
          suggestedFix:
            verifier !== undefined && !hasApiKeys
              ? "Provide Authorization: Bearer <jwt>."
              : "Provide Authorization: Bearer <token> or X-API-Key: <api_key>.",
          exampleValue: "Bearer sk_live_example",
        },
      ],
      recoverySuggestion: "Attach valid tenant credentials in Authorization or X-API-Key and retry.",
    },
  };
}

function isSensitiveKeyName(key: string): boolean {
  const snakeNormalized = key
    .replace(/([a-z0-9])([A-Z])/g, "$1_$2")
    .replace(/-/g, "_")
    .toLowerCase();
  const rawLower = key.toLowerCase();
  for (const marker of SENSITIVE_KEY_SUBSTRINGS) {
    if (snakeNormalized.includes(marker)) {
      return true;
    }
    if (marker !== "ssn" && marker !== "cvv" && rawLower.includes(marker)) {
      return true;
    }
  }
  return false;
}

export function redactSensitiveData(value: unknown, depth = 0): unknown {
  if (value === null || value === undefined || typeof value !== "object") {
    return value;
  }
  if (value instanceof Date) {
    return new Date(value.getTime());
  }
  if (depth > MAX_REDACTION_DEPTH) {
    return REDACTED_LITERAL;
  }
  if (Array.isArray(value)) {
    return value.map((item) => redactSensitiveData(item, depth + 1));
  }
  if (isPlainObject(value)) {
    const redacted: Record<string, unknown> = {};
    for (const [key, propValue] of Object.entries(value)) {
      if (isSensitiveKeyName(key)) {
        redacted[key] = REDACTED_LITERAL;
      } else {
        redacted[key] = redactSensitiveData(propValue, depth + 1);
      }
    }
    return redacted;
  }
  return REDACTED_LITERAL;
}

function redactFieldValue(key: string, fieldValue: unknown): unknown {
  if (isSensitiveKeyName(key)) {
    return REDACTED_LITERAL;
  }
  return redactSensitiveData(fieldValue, 1);
}

function areValuesCanonicallyEqual(left: unknown, right: unknown): boolean {
  return JSON.stringify(canonicalizeValue(left)) === JSON.stringify(canonicalizeValue(right));
}

export function computePayloadDiff(
  original: Record<string, unknown>,
  incoming: Record<string, unknown>
): PayloadDiff {
  const added: Record<string, unknown> = {};
  const removed: Record<string, unknown> = {};
  const changed: Record<string, PayloadFieldChange> = {};
  const changedFields: string[] = [];

  const allKeys = Array.from(
    new Set([...Object.keys(original), ...Object.keys(incoming)])
  ).sort();

  for (const key of allKeys) {
    const hasOriginal = Object.prototype.hasOwnProperty.call(original, key) && original[key] !== undefined;
    const hasIncoming = Object.prototype.hasOwnProperty.call(incoming, key) && incoming[key] !== undefined;

    if (!hasOriginal && hasIncoming) {
      added[key] = redactFieldValue(key, incoming[key]);
      changedFields.push(key);
    } else if (hasOriginal && !hasIncoming) {
      removed[key] = redactFieldValue(key, original[key]);
      changedFields.push(key);
    } else if (hasOriginal && hasIncoming && !areValuesCanonicallyEqual(original[key], incoming[key])) {
      changed[key] = {
        previous: redactFieldValue(key, original[key]),
        current: redactFieldValue(key, incoming[key]),
      };
      changedFields.push(key);
    }
  }

  return {
    added,
    removed,
    changed,
    changedFields,
  };
}

interface TokenBucketState {
  tokens: number;
  lastRefillMs: number;
}

export class TenantRateLimiter {
  private readonly ratePerSecond: number;
  private readonly capacity: number;
  private readonly maxOrgs: number;
  private readonly nowFn: () => number;
  private readonly buckets = new Map<string, TokenBucketState>();

  constructor(
    optionsOrRps: TenantRateLimiterOptions | number,
    burst?: number,
    maxOrgs = 2000
  ) {
    if (typeof optionsOrRps === "number") {
      this.ratePerSecond = optionsOrRps;
      this.capacity = burst ?? Math.max(1, Math.ceil(optionsOrRps));
      this.maxOrgs = maxOrgs;
      this.nowFn = () => Date.now();
    } else {
      this.ratePerSecond = optionsOrRps.ratePerSecond;
      this.capacity = optionsOrRps.burst ?? Math.max(1, Math.ceil(optionsOrRps.ratePerSecond));
      this.maxOrgs = optionsOrRps.maxOrgs ?? 2000;
      this.nowFn = optionsOrRps.nowFn ?? (() => Date.now());
    }
    if (this.ratePerSecond <= 0 || !Number.isFinite(this.ratePerSecond)) {
      throw new Error(`Invalid ratePerSecond '${String(this.ratePerSecond)}'. Must be > 0.`);
    }
    if (this.capacity <= 0 || !Number.isFinite(this.capacity)) {
      throw new Error(`Invalid burst capacity '${String(this.capacity)}'. Must be > 0.`);
    }
  }

  consume(rawOrgId?: string, tokensRequested = 1): RateLimitDecision {
    const orgId = normalizeOrgId(rawOrgId);
    const nowMs = this.nowFn();
    const existing = this.buckets.get(orgId);

    let available = this.capacity;
    if (existing !== undefined) {
      const elapsedSeconds = Math.max(0, (nowMs - existing.lastRefillMs) / 1000);
      available = Math.min(this.capacity, existing.tokens + elapsedSeconds * this.ratePerSecond);
    }

    if (available >= tokensRequested) {
      const nextTokens = available - tokensRequested;
      setBoundedFifo(
        this.buckets,
        orgId,
        { tokens: nextTokens, lastRefillMs: nowMs },
        this.maxOrgs
      );
      return {
        allowed: true,
        orgId,
        limit: this.capacity,
        remaining: Math.max(0, Math.floor(nextTokens)),
        retryAfterSeconds: 0,
      };
    }

    setBoundedFifo(
      this.buckets,
      orgId,
      { tokens: available, lastRefillMs: nowMs },
      this.maxOrgs
    );
    const deficit = tokensRequested - available;
    const retryAfterSeconds = Math.max(1, Math.ceil(deficit / this.ratePerSecond));
    return {
      allowed: false,
      orgId,
      limit: this.capacity,
      remaining: 0,
      retryAfterSeconds,
    };
  }

  size(): number {
    return this.buckets.size;
  }

  clear(): void {
    this.buckets.clear();
  }
}
