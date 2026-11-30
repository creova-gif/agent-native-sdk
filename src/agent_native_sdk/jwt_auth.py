"""Zero-dependency JWT / OIDC Bearer token verification and tenant claim federation."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import math
import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Final, NoReturn

from agent_native_sdk.models import AgentActionError, normalize_org_id

_B64URL_SEGMENT_RE: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z0-9_-]+$")


def _raise_invalid_token(message: str = "Invalid or unverifiable JWT Bearer token.") -> NoReturn:
    raise AgentActionError(
        message,
        error_code="INVALID_AUTH_TOKEN",
        status_code=401,
        recovery_suggestion="Obtain a freshly signed JWT with valid header, signature, and claims.",
    )


def _raise_expired_token() -> NoReturn:
    raise AgentActionError(
        "JWT Bearer token has expired.",
        error_code="TOKEN_EXPIRED",
        status_code=401,
        recovery_suggestion="Refresh the expired JWT Bearer token and retry the request.",
    )


def _raise_missing_tenant_claim(org_claim: str) -> NoReturn:
    raise AgentActionError(
        f"JWT is missing required non-empty tenant claim '{org_claim}'.",
        error_code="MISSING_TENANT_CLAIM",
        status_code=403,
        recovery_suggestion=f"Issue a JWT containing a non-empty '{org_claim}' string claim.",
    )


def _split_jwt_segments(token: str) -> tuple[str, str, str]:
    parts = token.split(".")
    if len(parts) != 3:
        _raise_invalid_token("Malformed JWT: expected 3 dot-separated segments.")
    header_b64, payload_b64, sig_b64 = parts[0], parts[1], parts[2]
    if not (_B64URL_SEGMENT_RE.match(header_b64) and _B64URL_SEGMENT_RE.match(payload_b64) and _B64URL_SEGMENT_RE.match(sig_b64)):
        _raise_invalid_token("Malformed JWT: segments must be non-empty base64url strings.")
    return header_b64, payload_b64, sig_b64


def _b64url_decode(segment: str) -> bytes:
    padded = segment + ("=" * (-len(segment) % 4))
    try:
        return base64.urlsafe_b64decode(padded.encode("ascii"))
    except ValueError:
        _raise_invalid_token("Malformed base64url segment in JWT.")


def _decode_json_dict(segment: str) -> dict[str, Any]:
    raw_bytes = _b64url_decode(segment)
    try:
        parsed = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        _raise_invalid_token("JWT segment is not valid UTF-8 JSON.")
    if not isinstance(parsed, dict):
        _raise_invalid_token("JWT header and payload must be JSON objects.")
    return parsed


def _secret_to_bytes(secret: str | bytes) -> bytes:
    return secret if isinstance(secret, bytes) else secret.encode("utf-8")


_ASYMMETRIC_ALGS: Final[frozenset[str]] = frozenset({"RS256", "ES256"})


def _cryptography_available() -> bool:
    try:
        import cryptography  # noqa: F401
    except ImportError:
        return False
    return True


def _verify_rs256(key: Any, signing_input: bytes, sig_bytes: bytes) -> bool:
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import padding, rsa

    if not isinstance(key, rsa.RSAPublicKey):
        return False
    key.verify(sig_bytes, signing_input, padding.PKCS1v15(), hashes.SHA256())
    return True


def _verify_es256(key: Any, signing_input: bytes, sig_bytes: bytes) -> bool:
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec, utils

    # JWS ES256 signatures are raw R||S; cryptography wants DER.
    if not isinstance(key, ec.EllipticCurvePublicKey) or len(sig_bytes) != 64:
        return False
    r = int.from_bytes(sig_bytes[:32], "big")
    s = int.from_bytes(sig_bytes[32:], "big")
    key.verify(
        utils.encode_dss_signature(r, s), signing_input, ec.ECDSA(hashes.SHA256())
    )
    return True


def _verify_asymmetric_signature(
    alg: str, pem: str | bytes, signing_input: bytes, sig_bytes: bytes
) -> bool:
    """Verify RS256/ES256 via the optional `cryptography` extra (`agent-native-sdk[crypto]`)."""
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives import serialization

    pem_bytes = pem.encode("utf-8") if isinstance(pem, str) else pem
    try:
        key = serialization.load_pem_public_key(pem_bytes)
        if alg == "RS256":
            return _verify_rs256(key, signing_input, sig_bytes)
        if alg == "ES256":
            return _verify_es256(key, signing_input, sig_bytes)
    except InvalidSignature:
        return False
    except Exception:
        return False
    return False


def _as_numeric_claim(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    as_float = float(value)
    return as_float if math.isfinite(as_float) else None


def _matches_audience(aud: Any, expected: str) -> bool:
    if isinstance(aud, str):
        return aud == expected
    if isinstance(aud, list):
        return any(isinstance(item, str) and item == expected for item in aud)
    return False


@dataclass(frozen=True, slots=True)
class JWTVerifier:
    """Zero-dependency HS256 (with kid rotation) and pluggable asymmetric JWT verifier."""

    secrets_by_kid: Mapping[str, str | bytes] = field(default_factory=dict)
    secret: str | bytes | None = None
    public_keys_by_kid: Mapping[str, str | bytes] = field(default_factory=dict)
    issuer: str | None = None
    audience: str | None = None
    org_claim: str = "org_id"
    clock_skew_seconds: float = 30.0
    allowed_algorithms: frozenset[str] = frozenset({"HS256"})
    custom_signature_verifier: Callable[[str, bytes, bytes, dict[str, Any]], bool] | None = None

    def __post_init__(self) -> None:
        if self.public_keys_by_kid and not _cryptography_available():
            raise ImportError(
                "Asymmetric JWT verification (RS256/ES256, public_keys_by_kid, JWKS) "
                "requires the optional 'cryptography' dependency: "
                "pip install 'agent-native-sdk[crypto]'"
            )

    def _validate_algorithm(self, header: dict[str, Any]) -> str:
        alg = header.get("alg")
        if not isinstance(alg, str) or not alg.strip() or alg.lower() == "none":
            _raise_invalid_token("JWT header 'alg' is missing or disallowed.")
        if alg not in self.allowed_algorithms:
            _raise_invalid_token(f"JWT algorithm '{alg}' is not in allowed_algorithms.")
        return alg

    def _resolve_hmac_secret(self, header: dict[str, Any]) -> bytes | None:
        kid = header.get("kid")
        if kid is None:
            raw = self.secrets_by_kid.get("default", self.secret)
            return None if raw is None else _secret_to_bytes(raw)
        if not isinstance(kid, str) or not kid.strip():
            return None
        mapped = self.secrets_by_kid.get(kid)
        if mapped is not None:
            return _secret_to_bytes(mapped)
        if kid == "default" and self.secret is not None:
            return _secret_to_bytes(self.secret)
        return None

    def _resolve_public_key(self, header: dict[str, Any]) -> str | bytes | None:
        kid = header.get("kid")
        if not isinstance(kid, str) or not kid.strip():
            return None
        return self.public_keys_by_kid.get(kid.strip())

    def _verify_asymmetric_path(
        self, alg: str, signing_input: bytes, sig_bytes: bytes, header: dict[str, Any]
    ) -> bool:
        pem = self._resolve_public_key(header)
        return pem is not None and _verify_asymmetric_signature(
            alg, pem, signing_input, sig_bytes
        )

    def _verify_hs256_or_custom(
        self,
        alg: str,
        signing_input: bytes,
        sig_bytes: bytes,
        header: dict[str, Any],
    ) -> bool:
        if alg == "HS256":
            key_bytes = self._resolve_hmac_secret(header)
            if key_bytes is not None:
                expected = hmac.new(key_bytes, signing_input, hashlib.sha256).digest()
                return hmac.compare_digest(sig_bytes, expected)
        if alg in _ASYMMETRIC_ALGS and self._verify_asymmetric_path(
            alg, signing_input, sig_bytes, header
        ):
            return True
        if self.custom_signature_verifier is not None:
            return bool(self.custom_signature_verifier(alg, signing_input, sig_bytes, header))
        return False

    def _validate_temporal_claims(self, claims: dict[str, Any], now: float) -> None:
        exp_val = _as_numeric_claim(claims.get("exp"))
        if exp_val is None:
            _raise_invalid_token("JWT is missing a valid numeric 'exp' claim.")
        if now - self.clock_skew_seconds >= exp_val:
            _raise_expired_token()
        if "nbf" in claims:
            nbf_val = _as_numeric_claim(claims.get("nbf"))
            if nbf_val is None or now + self.clock_skew_seconds < nbf_val:
                _raise_invalid_token("JWT 'nbf' claim is invalid or not yet active.")

    def _validate_issuer_and_audience(self, claims: dict[str, Any]) -> None:
        if self.issuer is not None and claims.get("iss") != self.issuer:
            _raise_invalid_token("JWT 'iss' claim does not match expected issuer.")
        if self.audience is not None and not _matches_audience(claims.get("aud"), self.audience):
            _raise_invalid_token("JWT 'aud' claim does not match expected audience.")

    def verify_token(self, token: str) -> dict[str, Any]:
        """Verify JWT format, algorithm, signature, temporal/issuer/audience claims, and tenant claim."""
        header_b64, payload_b64, sig_b64 = _split_jwt_segments(token)
        header = _decode_json_dict(header_b64)
        claims = _decode_json_dict(payload_b64)
        sig_bytes = _b64url_decode(sig_b64)
        alg = self._validate_algorithm(header)
        signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
        if not self._verify_hs256_or_custom(alg, signing_input, sig_bytes, header):
            _raise_invalid_token("JWT signature verification failed.")
        self._validate_temporal_claims(claims, time.time())
        self._validate_issuer_and_audience(claims)
        raw_org = claims.get(self.org_claim)
        if not isinstance(raw_org, str) or not raw_org.strip():
            _raise_missing_tenant_claim(self.org_claim)
        return dict(claims)

    def extract_org_id(self, token: str) -> str:
        """Verify JWT and return normalized tenant org_id."""
        claims = self.verify_token(token)
        return normalize_org_id(str(claims[self.org_claim]))
