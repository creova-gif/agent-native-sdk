import {
  createHash,
  createHmac,
  createPublicKey,
  createVerify,
  timingSafeEqual,
} from "node:crypto";
import { lookup } from "node:dns/promises";
import { request as httpsRequest } from "node:https";
import type {
  AgentErrorResponse,
  JWKKeySource,
  JWKSCacheState,
  JWTAlgorithm,
  JWTAuthOptions,
  JWTAuthResult,
  JWTVerificationResult,
  RemoteJWKSFetcherOptions,
} from "./types.ts";

function isPlainRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value) && !(value instanceof Date);
}

function decodeBase64UrlSegment(segment: string): Buffer | null {
  if (segment.length === 0 || segment.length % 4 === 1) {
    return null;
  }
  if (!/^[A-Za-z0-9_-]+$/.test(segment)) {
    return null;
  }
  const decoded = Buffer.from(segment, "base64url");
  if (decoded.toString("base64url") !== segment) {
    return null;
  }
  return decoded;
}

function parseJsonObjectSegment(segment: string): Record<string, unknown> | null {
  const bytes = decodeBase64UrlSegment(segment);
  if (bytes === null) {
    return null;
  }
  try {
    const parsed: unknown = JSON.parse(bytes.toString("utf8"));
    return isPlainRecord(parsed) ? parsed : null;
  } catch {
    return null;
  }
}

function buildInvalidTokenError(issue: string): JWTVerificationResult {
  const error: AgentErrorResponse = {
    status: "error",
    errorCode: "INVALID_AUTH_TOKEN",
    message: issue,
    fieldHints: [
      {
        field: "headers.Authorization",
        issue,
        expectedType: "string (Bearer <jwt>)",
        suggestedFix: "Supply a valid signed Bearer JWT matching configured algorithm, issuer, and audience.",
        exampleValue: "Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9...",
      },
    ],
    recoverySuggestion: "Obtain a freshly signed JWT for the target tenant and retry.",
  };
  return { ok: false, status: 401, error };
}

function buildExpiredTokenError(issue: string): JWTVerificationResult {
  const error: AgentErrorResponse = {
    status: "error",
    errorCode: "TOKEN_EXPIRED",
    message: issue,
    fieldHints: [
      {
        field: "headers.Authorization",
        issue,
        expectedType: "string (unexpired Bearer <jwt>)",
        suggestedFix: "Refresh the expired Bearer JWT and retry with the new token.",
      },
    ],
    recoverySuggestion: "Refresh your JWT credentials before retrying the request.",
  };
  return { ok: false, status: 401, error };
}

function validateAlgorithmName(alg: string): alg is JWTAlgorithm {
  if (alg === "HS256" || alg === "RS256" || alg === "ES256") {
    return true;
  }
  return false;
}

export class JWTVerifier {
  public readonly orgClaim: string;
  public readonly clockSkewSeconds: number;
  public readonly issuer: string | undefined;
  public readonly audience: string | undefined;
  public readonly allowedAlgorithms: ReadonlyArray<JWTAlgorithm>;

  private readonly secret: string | undefined;
  private readonly secretsByKid: Record<string, string> | undefined;
  private readonly publicKeysByKid:
    | Record<string, string>
    | ReadonlyMap<string, string>
    | JWKKeySource
    | undefined;
  private readonly nowFn: () => number;

  constructor(options: JWTAuthOptions) {
    const algorithms = options.allowedAlgorithms ?? ["HS256"];
    if (algorithms.length === 0) {
      throw new Error("JWTVerifier requires at least one allowed algorithm.");
    }
    for (const alg of algorithms) {
      switch (alg) {
        case "HS256":
        case "RS256":
        case "ES256":
          break;
        default: {
          const _exhaustive: never = alg;
          throw new Error(`Unsupported JWT algorithm '${String(_exhaustive)}'.`);
        }
      }
    }

    const clockSkew = options.clockSkewSeconds ?? 30;
    if (!Number.isFinite(clockSkew) || clockSkew < 0) {
      throw new Error(`Invalid clockSkewSeconds '${String(clockSkew)}'. Must be >= 0.`);
    }

    const orgClaim = (options.orgClaim ?? "org_id").trim();
    if (orgClaim.length === 0) {
      throw new Error("JWTVerifier orgClaim must be a non-empty string.");
    }

    this.allowedAlgorithms = [...algorithms];
    this.clockSkewSeconds = clockSkew;
    this.orgClaim = orgClaim;
    this.issuer = options.issuer;
    this.audience = options.audience;
    this.secret = options.secret;
    this.secretsByKid = options.secretsByKid ? { ...options.secretsByKid } : undefined;
    const rawKeys = options.publicKeysByKid;
    this.publicKeysByKid =
      rawKeys !== undefined && !(rawKeys instanceof Map) && typeof rawKeys.get !== "function"
        ? { ...rawKeys }
        : rawKeys;
    this.nowFn = options.nowFn ?? (() => Date.now());

    const hasSharedSecret = typeof this.secret === "string" && this.secret.length > 0;
    const hasKidSecrets =
      this.secretsByKid !== undefined && Object.keys(this.secretsByKid).length > 0;
    const hasPublicKeys =
      this.publicKeysByKid !== undefined &&
      (typeof (this.publicKeysByKid as JWKKeySource).get === "function"
        ? true // Map or live key source — may populate after construction
        : Object.keys(this.publicKeysByKid).length > 0);

    if (!hasSharedSecret && !hasKidSecrets && !hasPublicKeys) {
      throw new Error(
        "JWTVerifier requires 'secret', non-empty 'secretsByKid', or non-empty 'publicKeysByKid'."
      );
    }
  }

  verifyToken(rawToken: string): JWTVerificationResult {
    const trimmed = /^bearer\s+/i.test(rawToken.trim())
      ? rawToken.trim().replace(/^bearer\s+/i, "").trim()
      : rawToken.trim();

    if (trimmed.length === 0) {
      return buildInvalidTokenError("JWT token is empty.");
    }

    const segments = trimmed.split(".");
    if (segments.length !== 3) {
      return buildInvalidTokenError("Malformed JWT: expected 3 dot-separated segments.");
    }

    const headerSeg = segments[0] ?? "";
    const payloadSeg = segments[1] ?? "";
    const signatureSeg = segments[2] ?? "";

    const header = parseJsonObjectSegment(headerSeg);
    if (header === null) {
      return buildInvalidTokenError("Malformed JWT header segment.");
    }

    const payload = parseJsonObjectSegment(payloadSeg);
    if (payload === null) {
      return buildInvalidTokenError("Malformed JWT payload segment.");
    }

    const rawAlg = header.alg;
    if (typeof rawAlg !== "string" || rawAlg.trim().length === 0) {
      return buildInvalidTokenError("JWT header is missing string 'alg'.");
    }
    if (rawAlg.trim().toLowerCase() === "none") {
      return buildInvalidTokenError("Unsecured JWT algorithm 'none' is forbidden.");
    }
    if (!validateAlgorithmName(rawAlg) || !this.allowedAlgorithms.includes(rawAlg)) {
      return buildInvalidTokenError(`JWT algorithm '${rawAlg}' is not permitted.`);
    }

    const signatureBytes = decodeBase64UrlSegment(signatureSeg);
    if (signatureBytes === null || signatureBytes.byteLength === 0) {
      return buildInvalidTokenError("Malformed or empty JWT signature segment.");
    }

    const signingInput = `${headerSeg}.${payloadSeg}`;
    const kid =
      typeof header.kid === "string" && header.kid.trim().length > 0
        ? header.kid.trim()
        : undefined;

    switch (rawAlg) {
      case "HS256": {
        const hmacSecret = this.resolveHmacSecret(kid);
        if (hmacSecret === undefined) {
          return buildInvalidTokenError("Unable to resolve HMAC key for JWT verification.");
        }
        const expectedSig = createHmac("sha256", hmacSecret)
          .update(signingInput, "utf8")
          .digest();
        const actualDigest = createHash("sha256").update(signatureBytes).digest();
        const expectedDigest = createHash("sha256").update(expectedSig).digest();
        const digestsEqual = timingSafeEqual(actualDigest, expectedDigest);
        if (!digestsEqual || signatureBytes.byteLength !== expectedSig.byteLength) {
          return buildInvalidTokenError("JWT HS256 signature verification failed.");
        }
        break;
      }
      case "RS256":
      case "ES256": {
        const pemKey = kid === undefined ? undefined : this.resolvePublicKey(kid);
        if (pemKey === undefined) {
          return buildInvalidTokenError(
            `JWT ${rawAlg} verification requires a header 'kid' matching publicKeysByKid.`
          );
        }
        if (pemKey.trim().length === 0) {
          return buildInvalidTokenError(`Configured public key for kid '${kid}' is empty.`);
        }
        let verified = false;
        try {
          const verifier = createVerify(rawAlg === "RS256" ? "RSA-SHA256" : "SHA256");
          verifier.update(signingInput, "utf8");
          verifier.end();
          verified =
            rawAlg === "RS256"
              ? verifier.verify(pemKey, signatureBytes)
              : verifier.verify(
                  { key: pemKey, dsaEncoding: "ieee-p1363" },
                  signatureBytes
                );
        } catch {
          verified = false;
        }
        if (!verified) {
          return buildInvalidTokenError(`JWT ${rawAlg} signature verification failed.`);
        }
        break;
      }
      default: {
        const _exhaustive: never = rawAlg;
        throw new Error(`Unhandled JWT algorithm: ${String(_exhaustive)}`);
      }
    }

    const nowSeconds = Math.floor(this.nowFn() / 1000);

    if ("exp" in payload && payload.exp !== undefined) {
      if (typeof payload.exp !== "number" || !Number.isFinite(payload.exp)) {
        return buildInvalidTokenError("JWT 'exp' claim must be a finite numeric timestamp.");
      }
      if (nowSeconds - this.clockSkewSeconds >= payload.exp) {
        return buildExpiredTokenError("JWT token has expired.");
      }
    }

    if ("nbf" in payload && payload.nbf !== undefined) {
      if (typeof payload.nbf !== "number" || !Number.isFinite(payload.nbf)) {
        return buildInvalidTokenError("JWT 'nbf' claim must be a finite numeric timestamp.");
      }
      if (nowSeconds + this.clockSkewSeconds < payload.nbf) {
        return buildInvalidTokenError("JWT token is not yet valid ('nbf' is in the future).");
      }
    }

    if ("iat" in payload && payload.iat !== undefined) {
      if (typeof payload.iat !== "number" || !Number.isFinite(payload.iat)) {
        return buildInvalidTokenError("JWT 'iat' claim must be a finite numeric timestamp.");
      }
    }

    if (this.issuer !== undefined && payload.iss !== this.issuer) {
      return buildInvalidTokenError(`JWT issuer mismatch; expected '${this.issuer}'.`);
    }

    if (this.audience !== undefined) {
      const rawAud = payload.aud;
      const audValid =
        (typeof rawAud === "string" && rawAud === this.audience) ||
        (Array.isArray(rawAud) &&
          rawAud.some((item) => typeof item === "string" && item === this.audience));
      if (!audValid) {
        return buildInvalidTokenError(`JWT audience mismatch; expected '${this.audience}'.`);
      }
    }

    return { ok: true, header, claims: payload };
  }

  extractOrgId(rawToken: string): JWTAuthResult {
    const verified = this.verifyToken(rawToken);
    if (!verified.ok) {
      return verified;
    }

    const claimVal = verified.claims[this.orgClaim];
    if (typeof claimVal !== "string" || claimVal.trim().length === 0) {
      return {
        ok: false,
        status: 403,
        error: {
          status: "error",
          errorCode: "MISSING_TENANT_CLAIM",
          message: `JWT is missing required non-empty tenant claim '${this.orgClaim}'.`,
          fieldHints: [
            {
              field: `jwt.claims.${this.orgClaim}`,
              issue: `Tenant claim '${this.orgClaim}' is absent or blank`,
              expectedType: "non-empty string",
              suggestedFix: `Include a non-empty '${this.orgClaim}' string claim in the JWT payload.`,
              exampleValue: "org_acme",
            },
          ],
          recoverySuggestion: `Mint a token with a valid '${this.orgClaim}' tenant claim and retry.`,
        },
      };
    }

    return {
      ok: true,
      orgId: claimVal.trim(),
      claims: verified.claims,
    };
  }

  private resolvePublicKey(kid: string): string | undefined {
    const src = this.publicKeysByKid;
    if (src === undefined) {
      return undefined;
    }
    if (typeof (src as JWKKeySource).get === "function") {
      return (src as JWKKeySource).get(kid);
    }
    const record = src as Record<string, string>;
    if (Object.prototype.hasOwnProperty.call(record, kid)) {
      return record[kid];
    }
    return undefined;
  }

  private resolveHmacSecret(kid: string | undefined): string | undefined {
    if (kid !== undefined) {
      if (this.secretsByKid !== undefined) {
        if (Object.prototype.hasOwnProperty.call(this.secretsByKid, kid)) {
          const matched = this.secretsByKid[kid];
          return typeof matched === "string" && matched.length > 0 ? matched : undefined;
        }
        return undefined;
      }
      if (typeof this.secret === "string" && this.secret.length > 0) {
        return this.secret;
      }
      return undefined;
    }
    if (typeof this.secret === "string" && this.secret.length > 0) {
      return this.secret;
    }
    return undefined;
  }
}

function isDeniedIp(raw: string): boolean {
  const v4 = /^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/.exec(raw);
  if (v4) {
    const [a, b] = [Number(v4[1]), Number(v4[2])];
    if (a === 0 || a === 10 || a === 127 || a >= 224) return true; // unspecified/loopback/multicast+
    if (a === 169 && b === 254) return true; // link-local (cloud metadata)
    if (a === 172 && b >= 16 && b <= 31) return true; // RFC-1918
    if (a === 192 && (b === 168 || b === 0)) return true; // RFC-1918 + this-net
    if (a === 100 && b >= 64 && b <= 127) return true; // CGNAT
    if (a === 198 && (b === 18 || b === 19)) return true; // benchmarking
    if (a >= 240) return true; // reserved
    return false;
  }
  const v6 = raw.toLowerCase().replace(/^\[|\]$/g, "");
  if (v6 === "::" || v6 === "::1") return true;
  if (v6.startsWith("::ffff:")) return isDeniedIp(v6.slice(7));
  return (
    v6.startsWith("fe8") ||
    v6.startsWith("fe9") ||
    v6.startsWith("fea") ||
    v6.startsWith("feb") || // fe80::/10 link-local
    v6.startsWith("fc") ||
    v6.startsWith("fd") || // fc00::/7 ULA
    v6.startsWith("ff") // multicast
  );
}

const MAX_JWKS_BODY_BYTES = 256 * 1024;

export class JWKSResponseTooLargeError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "JWKSResponseTooLargeError";
  }
}

async function defaultResolve(host: string): Promise<ReadonlyArray<string>> {
  const records = await lookup(host, { all: true });
  return records.map((r: { address: string }) => r.address);
}

interface JwksHttpResponse {
  statusCode: number | undefined;
  headers: Record<string, string | string[] | undefined>;
  on(event: "data", listener: (chunk: Buffer) => void): this;
  on(event: "end", listener: () => void): this;
  on(event: "error", listener: (err: Error) => void): this;
  destroy(error?: Error): void;
}

interface JwksClientRequest {
  on(event: "timeout", listener: () => void): this;
  on(event: "error", listener: (err: Error) => void): this;
  destroy(error?: Error): void;
  end(): void;
}

/**
 * HTTPS GET that streams and byte-counts the body (autoplan T0). When
 * `connectIp` is supplied the TCP connection is pinned to that
 * validation-resolved address via a custom `lookup`, while `servername`/
 * `Host` keep the original hostname — closing the DNS-rebind TOCTOU between
 * the allowlist check and the fetch without weakening TLS verification.
 */
function defaultFetch(
  url: string,
  timeoutMs: number,
  connectIp?: string,
  maxBodyBytes: number = MAX_JWKS_BODY_BYTES
): Promise<{ status: number; body: Uint8Array }> {
  return new Promise((resolve, reject) => {
    const u = new URL(url);
    const pinnedLookup = connectIp
      ? (
          _hostname: string,
          _options: unknown,
          cb: (err: Error | null, address?: string, family?: number) => void
        ): void => {
          cb(null, connectIp, connectIp.includes(":") ? 6 : 4);
        }
      : undefined;
    const req = httpsRequest(
      {
        protocol: "https:",
        hostname: u.hostname,
        port: u.port === "" ? 443 : Number(u.port),
        path: `${u.pathname}${u.search}`,
        method: "GET",
        servername: u.hostname,
        headers: { host: u.host },
        lookup: pinnedLookup,
        timeout: timeoutMs,
      },
      (res: JwksHttpResponse) => {
        const declared = Number(res.headers["content-length"]);
        if (Number.isFinite(declared) && declared > maxBodyBytes) {
          res.destroy();
          req.destroy(new JWKSResponseTooLargeError(
            `JWKS Content-Length ${declared} exceeds ${maxBodyBytes}-byte cap.`
          ));
          return;
        }
        const chunks: Buffer[] = [];
        let size = 0;
        res.on("data", (chunk: Buffer) => {
          size += chunk.length;
          if (size > maxBodyBytes) {
            res.destroy();
            req.destroy(new JWKSResponseTooLargeError(
              `JWKS body exceeded ${maxBodyBytes}-byte cap mid-stream.`
            ));
            return;
          }
          chunks.push(chunk);
        });
        res.on("end", () => {
          resolve({ status: res.statusCode ?? 0, body: Buffer.concat(chunks) });
        });
        res.on("error", reject);
      }
    );
    req.on("timeout", () => {
      req.destroy(new Error("JWKS fetch timed out."));
    });
    req.on("error", reject);
    req.end();
  });
}

function jwkToPem(jwk: Record<string, unknown>): string | undefined {
  if (jwk.use !== undefined && jwk.use !== "sig") return undefined;
  const kty = jwk.kty;
  const supported =
    kty === "RSA" || (kty === "EC" && jwk.crv === "P-256");
  if (!supported) return undefined;
  try {
    return createPublicKey({ key: jwk as JsonWebKey, format: "jwk" }).export({
      type: "spki",
      format: "pem",
    });
  } catch {
    return undefined;
  }
}

/**
 * Remote JWKS fetcher with rotation cache (EXP-C).
 *
 * Feeds a live kid→PEM map into `new JWTVerifier({ publicKeysByKid: fetcher.keyView, ... })`.
 * kid-miss NEVER triggers a synchronous in-request fetch — misses fail closed and only
 * schedule a throttled background refresh. Fetches are HTTPS-only, host-allowlisted,
 * redirect-free, and DNS-resolve-checked against private/link-local/loopback ranges (S-1/S-2).
 * Stale-while-error: failed fetches retain the last good map up to staleMaxAgeMs (FRESH →
 * STALE → EXPIRED); pinned emergency keys always resolve.
 */
export class RemoteJWKSFetcher {
  /** Live read path for JWTVerifier — routes misses through miss-tracking/pinned/expiry. */
  public readonly keyView: JWKKeySource = { get: (kid) => this.getPublicKey(kid) };
  public successfulFetches = 0;
  public fetchErrors = 0;
  public emptyKeys = 0;
  public kidMisses = 0;
  public responseTooLarge = 0;

  private readonly url: string;
  private readonly host: string;
  private readonly allowedHosts: ReadonlySet<string>;
  private readonly refreshIntervalMs: number;
  private readonly staleMaxAgeMs: number;
  private readonly fetchTimeoutMs: number;
  private readonly jitterMs: number;
  private readonly missRefreshCooldownMs: number;
  private readonly pinnedKeysByKid: Record<string, string>;
  private readonly fetchInjected: boolean;
  private readonly fetchFn: NonNullable<RemoteJWKSFetcherOptions["fetchFn"]>;
  private readonly resolveFn: NonNullable<RemoteJWKSFetcherOptions["resolveFn"]>;
  private readonly nowFn: () => number;
  private readonly maxBodyBytes: number;

  private readonly keys = new Map<string, string>();
  private lastFreshAt: number | undefined;
  private lastMissRefreshAt = Number.NEGATIVE_INFINITY;
  private timer: ReturnType<typeof setTimeout> | undefined;
  private closed = false;

  constructor(options: RemoteJWKSFetcherOptions) {
    const parsed = new URL(options.jwksUrl);
    if (parsed.protocol !== "https:" || parsed.hostname.length === 0) {
      throw new Error(
        `JWKS URL must be https with a hostname (threat S-1/S-2); got '${options.jwksUrl}'.`
      );
    }
    this.url = options.jwksUrl;
    this.host = parsed.hostname;
    this.allowedHosts = new Set(options.allowedHosts ?? [this.host]);
    if (!this.allowedHosts.has(this.host)) {
      throw new Error(`JWKS host '${this.host}' is not in allowedHosts.`);
    }
    this.refreshIntervalMs = options.refreshIntervalMs ?? 300_000;
    this.staleMaxAgeMs = options.staleMaxAgeMs ?? 86_400_000;
    if (this.refreshIntervalMs <= 0 || this.staleMaxAgeMs <= 0) {
      throw new Error("refreshIntervalMs and staleMaxAgeMs must be > 0.");
    }
    this.fetchTimeoutMs = options.fetchTimeoutMs ?? 5_000;
    this.jitterMs = Math.max(0, options.jitterMs ?? 30_000);
    this.missRefreshCooldownMs = options.missRefreshCooldownMs ?? 60_000;
    this.pinnedKeysByKid = { ...options.pinnedKeysByKid };
    this.fetchInjected = options.fetchFn !== undefined;
    this.fetchFn = options.fetchFn ?? defaultFetch;
    this.maxBodyBytes = options.maxBodyBytes ?? MAX_JWKS_BODY_BYTES;
    this.resolveFn = options.resolveFn ?? defaultResolve;
    this.nowFn = options.nowFn ?? (() => Date.now());
    if (options.autostart !== false) {
      void this.refresh();
      this.start();
    }
  }

  public get state(): JWKSCacheState {
    if (this.lastFreshAt === undefined || this.keys.size === 0) return "EMPTY";
    const age = this.nowFn() - this.lastFreshAt;
    if (age <= this.refreshIntervalMs) return "FRESH";
    return age <= this.staleMaxAgeMs ? "STALE" : "EXPIRED";
  }

  /** Read path — per-request, never blocks on egress. */
  public getPublicKey(kid: string): string | undefined {
    const served = this.state !== "EXPIRED" ? this.keys.get(kid) : undefined;
    if (served !== undefined) return served;
    this.kidMisses += 1;
    const pinned = this.pinnedKeysByKid[kid];
    if (pinned === undefined) this.notifyKidMiss();
    return pinned;
  }

  /** Kids the cache currently serves (fresh/stale map) plus pinned emergency keys. */
  public currentKids(): ReadonlySet<string> {
    const kids = this.state !== "EXPIRED" ? new Set(this.keys.keys()) : new Set<string>();
    for (const kid of Object.keys(this.pinnedKeysByKid)) kids.add(kid);
    return kids;
  }

  /** Background refresh path — fetch + parse + swap the live map. */
  public async refresh(): Promise<boolean> {
    try {
      const ips = await this.resolveFn(this.host);
      for (const ip of ips) {
        if (isDeniedIp(ip)) {
          throw new Error(
            `JWKS host '${this.host}' resolved to denied IP ${ip} (S-2).`
          );
        }
      }
      if (ips.length === 0) {
        throw new Error(`JWKS host '${this.host}' resolved to no addresses.`);
      }
      const { status, body } = this.fetchInjected
        ? await this.fetchFn(this.url, this.fetchTimeoutMs)
        : await defaultFetch(
            this.url,
            this.fetchTimeoutMs,
            ips[0],
            this.maxBodyBytes
          );
      if (status !== 200) {
        throw new Error(`JWKS endpoint returned HTTP ${status}.`);
      }
      if (body.byteLength > this.maxBodyBytes) {
        throw new JWKSResponseTooLargeError(
          `JWKS body ${body.byteLength} bytes exceeds ${this.maxBodyBytes}-byte cap.`
        );
      }
      const doc: unknown = JSON.parse(Buffer.from(body).toString("utf8"));
      if (!isPlainRecord(doc) || !Array.isArray(doc.keys)) {
        throw new Error("JWKS document missing 'keys' array.");
      }
      const next = new Map<string, string>();
      for (const rawJwk of doc.keys as unknown[]) {
        if (!isPlainRecord(rawJwk)) continue;
        const kid = rawJwk.kid;
        if (typeof kid !== "string" || kid.trim().length === 0) continue;
        const pem = jwkToPem(rawJwk);
        if (pem !== undefined) next.set(kid.trim(), pem);
      }
      if (next.size === 0) {
        this.emptyKeys += 1; // never poison the cache with an empty set
        return false;
      }
      this.keys.clear();
      for (const [kid, pem] of next) this.keys.set(kid, pem);
      this.lastFreshAt = this.nowFn();
      this.successfulFetches += 1;
      return true;
    } catch (err) {
      if (err instanceof JWKSResponseTooLargeError) this.responseTooLarge += 1;
      this.fetchErrors += 1;
      return false;
    }
  }

  /** Throttled kid-miss rescue: schedule a background refresh at most once per cooldown. */
  public notifyKidMiss(): void {
    const now = this.nowFn();
    if (now - this.lastMissRefreshAt < this.missRefreshCooldownMs) return;
    this.lastMissRefreshAt = now;
    const t = setTimeout(() => {
      if (!this.closed) void this.refresh();
    }, 0);
    (t as unknown as { unref?: () => void }).unref?.();
  }

  public start(): void {
    const tick = (): void => {
      if (this.closed) return;
      const delay = this.refreshIntervalMs + Math.random() * this.jitterMs;
      this.timer = setTimeout(() => {
        void this.refresh().finally(() => {
          if (!this.closed) tick();
        });
      }, delay);
      (this.timer as unknown as { unref?: () => void }).unref?.();
    };
    tick();
  }

  public close(): void {
    this.closed = true;
    if (this.timer !== undefined) clearTimeout(this.timer);
  }
}
