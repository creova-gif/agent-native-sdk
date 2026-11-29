import { createHash, createHmac, createVerify, timingSafeEqual } from "node:crypto";
import type {
  AgentErrorResponse,
  JWTAlgorithm,
  JWTAuthOptions,
  JWTAuthResult,
  JWTVerificationResult,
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
  if (alg === "HS256" || alg === "RS256") {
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
  private readonly publicKeysByKid: Record<string, string> | undefined;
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
    this.publicKeysByKid = options.publicKeysByKid ? { ...options.publicKeysByKid } : undefined;
    this.nowFn = options.nowFn ?? (() => Date.now());

    const hasSharedSecret = typeof this.secret === "string" && this.secret.length > 0;
    const hasKidSecrets =
      this.secretsByKid !== undefined && Object.keys(this.secretsByKid).length > 0;
    const hasPublicKeys =
      this.publicKeysByKid !== undefined && Object.keys(this.publicKeysByKid).length > 0;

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
      case "RS256": {
        if (
          kid === undefined ||
          this.publicKeysByKid === undefined ||
          !Object.prototype.hasOwnProperty.call(this.publicKeysByKid, kid)
        ) {
          return buildInvalidTokenError(
            "JWT RS256 verification requires a header 'kid' matching publicKeysByKid."
          );
        }
        const pemKey = this.publicKeysByKid[kid];
        if (typeof pemKey !== "string" || pemKey.trim().length === 0) {
          return buildInvalidTokenError(`Configured public key for kid '${kid}' is empty.`);
        }
        let verified = false;
        try {
          const verifier = createVerify("RSA-SHA256");
          verifier.update(signingInput, "utf8");
          verifier.end();
          verified = verifier.verify(pemKey, signatureBytes);
        } catch {
          verified = false;
        }
        if (!verified) {
          return buildInvalidTokenError("JWT RS256 signature verification failed.");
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
