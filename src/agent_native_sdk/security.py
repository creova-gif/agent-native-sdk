"""Enterprise gateway security: modes, JWT + constant-time API-key tenant auth, rate limiting, redaction, and HTTP headers."""

from __future__ import annotations

import hmac
import math
import os
import threading
import time
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final, Literal, NoReturn

from starlette.responses import Response

from agent_native_sdk.jwt_auth import JWTVerifier
from agent_native_sdk.models import AgentActionError, normalize_org_id

if TYPE_CHECKING:
    from fastapi import Request

    AnyRequest = Request[Any]
else:
    from fastapi import Request as AnyRequest

GatewayMode = Literal["enforcing", "shadow", "disabled"]

_VALID_MODES: Final[dict[str, GatewayMode]] = {
    "enforcing": "enforcing",
    "shadow": "shadow",
    "disabled": "disabled",
}

_SENSITIVE_KEY_PARTS: Final[tuple[str, ...]] = (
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
)

_CONSOLE_CSP: Final[str] = (
    "default-src 'none'; "
    "style-src 'unsafe-inline'; "
    "script-src 'unsafe-inline'; "
    "connect-src 'self'; "
    "font-src 'self'; "
    "img-src 'self' data:; "
    "base-uri 'none'; "
    "form-action 'none'; "
    "frame-ancestors 'none'"
)


@dataclass(slots=True)
class RateLimitDecision:
    """Outcome of a per-tenant token-bucket rate limit check."""

    allowed: bool
    limit: int
    remaining: int
    retry_after_seconds: float


def _resolve_burst(rps: float, burst: int | None) -> int:
    if rps <= 0:
        raise ValueError("rate_limit_rps must be > 0")
    resolved = max(1, int(math.ceil(rps))) if burst is None else burst
    if resolved <= 0:
        raise ValueError("rate_limit_burst must be > 0")
    return resolved


class TenantRateLimiter:
    """Thread-safe bounded FIFO token-bucket rate limiter isolated per tenant org_id."""

    def __init__(self, rps: float, burst: int | None = None, *, max_orgs: int = 2000) -> None:
        self.burst = _resolve_burst(rps, burst)
        self.rps = float(rps)
        self.max_orgs = max(1, max_orgs)
        self._lock = threading.RLock()
        self._buckets: dict[str, tuple[float, float]] = {}

    def _refill_bucket(self, org: str, now: float) -> float:
        existing = self._buckets.pop(org, None)
        if existing is None:
            while len(self._buckets) >= self.max_orgs:
                self._buckets.pop(next(iter(self._buckets)))
            return float(self.burst)
        prev_tokens, prev_time = existing
        elapsed = max(0.0, now - prev_time)
        return min(float(self.burst), prev_tokens + elapsed * self.rps)

    def check(self, org_id: str) -> RateLimitDecision:
        """Consume 1 token for org_id if available or return retry_after_seconds."""
        org = normalize_org_id(org_id)
        now = time.monotonic()
        with self._lock:
            tokens = self._refill_bucket(org, now)
            if tokens >= 1.0:
                remaining_tokens = tokens - 1.0
                self._buckets[org] = (remaining_tokens, now)
                return RateLimitDecision(
                    allowed=True,
                    limit=self.burst,
                    remaining=int(remaining_tokens),
                    retry_after_seconds=0.0,
                )
            self._buckets[org] = (tokens, now)
            wait = round(max(0.05, (1.0 - tokens) / self.rps), 3)
            return RateLimitDecision(
                allowed=False,
                limit=self.burst,
                remaining=0,
                retry_after_seconds=wait,
            )

    def peek(self, org_id: str) -> float:
        """Return the refilled token count for org_id without consuming or mutating."""
        org = normalize_org_id(org_id)
        now = time.monotonic()
        with self._lock:
            existing = self._buckets.get(org)
            if existing is None:
                return float(self.burst)
            prev_tokens, prev_time = existing
            elapsed = max(0.0, now - prev_time)
            return min(float(self.burst), prev_tokens + elapsed * self.rps)


def apply_rate_limit_headers(response: Response, decision: RateLimitDecision) -> Response:
    """Attach X-RateLimit-Limit, X-RateLimit-Remaining, and conditional Retry-After headers."""
    response.headers["X-RateLimit-Limit"] = str(decision.limit)
    response.headers["X-RateLimit-Remaining"] = str(decision.remaining)
    if not decision.allowed:
        response.headers["Retry-After"] = str(max(1, int(math.ceil(decision.retry_after_seconds))))
    return response


def _validate_explicit_mode(explicit_mode: str) -> GatewayMode:
    cleaned = explicit_mode.strip().lower()
    resolved = _VALID_MODES.get(cleaned)
    if resolved is None:
        raise ValueError(f"Invalid gateway mode {explicit_mode!r}; expected 'enforcing', 'shadow', or 'disabled'.")
    return resolved


def resolve_gateway_mode(explicit_mode: GatewayMode | None = None) -> GatewayMode:
    """Resolve explicit gateway mode or fall back to AGENT_SDK_MODE environment variable."""
    if explicit_mode is not None:
        return _validate_explicit_mode(explicit_mode)
    env_raw = os.environ.get("AGENT_SDK_MODE", "enforcing").strip().lower()
    return _VALID_MODES.get(env_raw, "enforcing")


def _extract_bearer_token(auth_header: str | None) -> str | None:
    if not auth_header:
        return None
    stripped = auth_header.strip()
    if stripped[:7].lower() != "bearer ":
        return None
    candidate = stripped[7:].strip()
    return candidate if candidate else None


def _extract_header_api_key(headers: Mapping[str, str]) -> str | None:
    raw_key = headers.get("X-API-Key")
    if raw_key is None:
        return None
    cleaned = raw_key.strip()
    return cleaned if cleaned else None


def _match_api_key_org(token: str, api_keys: Mapping[str, str]) -> str | None:
    token_bytes = token.encode("utf-8")
    matched_org: str | None = None
    for configured_key, org_value in api_keys.items():
        if hmac.compare_digest(token_bytes, configured_key.encode("utf-8")):
            matched_org = org_value
    return normalize_org_id(matched_org) if matched_org is not None else None


def _raise_authentication_required() -> NoReturn:
    raise AgentActionError(
        "Valid Bearer token or X-API-Key is required.",
        error_code="AUTHENTICATION_REQUIRED",
        status_code=401,
        recovery_suggestion="Supply a valid Authorization: Bearer <token> or X-API-Key header.",
    )


def _verify_org_header_match(raw_org_header: str | None, bound_org: str) -> None:
    if raw_org_header is None or not raw_org_header.strip():
        return
    if normalize_org_id(raw_org_header) != bound_org:
        raise AgentActionError(
            f"X-Org-Id header does not match authenticated tenant '{bound_org}'.",
            error_code="TENANT_MISMATCH",
            status_code=403,
            recovery_suggestion="Omit X-Org-Id or match the tenant bound to your API key or JWT.",
        )


def _should_verify_as_jwt(
    bearer: str | None,
    api_keys: Mapping[str, str] | None,
    jwt_verifier: JWTVerifier | None,
) -> bool:
    if jwt_verifier is None or bearer is None:
        return False
    return api_keys is None or bearer.count(".") == 2


def _authenticate_api_key_org(
    headers: Mapping[str, str],
    bearer: str | None,
    api_keys: Mapping[str, str],
) -> str:
    token = bearer or _extract_header_api_key(headers)
    if token is None:
        _raise_authentication_required()
    bound_org = _match_api_key_org(token, api_keys)
    if bound_org is None:
        _raise_authentication_required()
    return bound_org


def _resolve_bound_org(
    headers: Mapping[str, str],
    api_keys: Mapping[str, str] | None,
    jwt_verifier: JWTVerifier | None,
) -> str:
    bearer = _extract_bearer_token(headers.get("Authorization"))
    if _should_verify_as_jwt(bearer, api_keys, jwt_verifier):
        assert jwt_verifier is not None and bearer is not None
        return jwt_verifier.extract_org_id(bearer)
    if api_keys is None:
        _raise_authentication_required()
    return _authenticate_api_key_org(headers, bearer, api_keys)


def authenticate_request_org(
    request: AnyRequest,
    api_keys: Mapping[str, str] | None = None,
    *,
    jwt_verifier: JWTVerifier | None = None,
) -> str:
    """Resolve and verify tenant org_id via JWT federation and/or constant-time API-key binding."""
    org_id, _claims = authenticate_request_claims(request, api_keys, jwt_verifier=jwt_verifier)
    return org_id


def authenticate_request_claims(
    request: AnyRequest,
    api_keys: Mapping[str, str] | None = None,
    *,
    jwt_verifier: JWTVerifier | None = None,
) -> tuple[str, dict[str, Any] | None]:
    """Resolve tenant org_id and, for JWT auth, the verified claim set.

    Returns ``(org_id, claims)`` where ``claims`` is the verified JWT payload
    for bearer-JWT requests and ``None`` for API-key or header-only auth.
    """
    if api_keys is None and jwt_verifier is None:
        return normalize_org_id(request.headers.get("X-Org-Id")), None
    bearer = _extract_bearer_token(request.headers.get("Authorization"))
    if _should_verify_as_jwt(bearer, api_keys, jwt_verifier):
        assert jwt_verifier is not None and bearer is not None
        claims = jwt_verifier.verify_token(bearer)
        bound_org = normalize_org_id(str(claims[jwt_verifier.org_claim]))
        _verify_org_header_match(request.headers.get("X-Org-Id"), bound_org)
        return bound_org, claims
    bound_org = _resolve_bound_org(request.headers, api_keys, jwt_verifier)
    _verify_org_header_match(request.headers.get("X-Org-Id"), bound_org)
    return bound_org, None


def _is_sensitive_key(key: Any) -> bool:
    lowered = str(key).lower()
    return any(part in lowered for part in _SENSITIVE_KEY_PARTS)


def _redact_dict(mapping: dict[Any, Any], depth: int) -> dict[Any, Any]:
    return {
        k: "[REDACTED]" if _is_sensitive_key(k) else redact_sensitive_data(v, _depth=depth + 1)
        for k, v in mapping.items()
    }


def _redact_list(items: list[Any], depth: int) -> list[Any]:
    return [redact_sensitive_data(item, _depth=depth + 1) for item in items]


_MAX_REDACTION_DEPTH: Final = 16


def _leaf_children(value: Any) -> list[Any] | None:
    if isinstance(value, Mapping):
        return list(value.values())
    if isinstance(value, (list, tuple)):
        return list(value)
    return None


_MAX_LEAF_DEPTH: Final = 256


def _iter_sensitive_leaf_strings(value: Any, *, _depth: int) -> Iterator[str]:
    """Yield every leaf string inside ``value`` (used for subtrees under a sensitive key)."""
    if _depth > _MAX_LEAF_DEPTH:
        return
    children = _leaf_children(value)
    if children is None:
        if isinstance(value, str) and value:
            yield value
        return
    for child in children:
        yield from _iter_sensitive_leaf_strings(child, _depth=_depth + 1)


def _keyed_items(payload: Any) -> Iterator[tuple[Any, Any]] | None:
    if isinstance(payload, Mapping):
        return iter(payload.items())
    if isinstance(payload, (list, tuple)):
        return enumerate(payload)
    return None


def iter_sensitive_values(payload: Any, *, _depth: int = 0) -> Iterator[str]:
    """Yield raw string values nested under sensitive keys within ``payload``.

    Subtrees beyond the structured-redaction depth cap are treated as fully
    sensitive — ``redact_sensitive_data`` replaces them wholesale, so any leaf
    string they contain must be masked in free text too.
    """
    if _depth > _MAX_REDACTION_DEPTH:
        yield from _iter_sensitive_leaf_strings(payload, _depth=0)
        return
    items = _keyed_items(payload)
    if items is None:
        return
    for key, val in items:
        if _is_sensitive_key(key):
            yield from _iter_sensitive_leaf_strings(val, _depth=0)
        else:
            yield from iter_sensitive_values(val, _depth=_depth + 1)


def redact_sensitive_text(text: str, payload: Any) -> str:
    """Mask sensitive payload values embedded inside free-text ``text``.

    Used for strings the SDK composes from payloads (planned_changes,
    exception messages) where key-aware redaction cannot apply.
    """
    for secret in sorted(set(iter_sensitive_values(payload)), key=len, reverse=True):
        if len(secret) >= 4:
            text = text.replace(secret, "[REDACTED]")
    return text


def redact_sensitive_data(value: Any, *, _depth: int = 0) -> Any:
    """Recursively redact sensitive dictionary fields to depth 16 without mutating input.

    Beyond the depth cap the value is replaced with ``"[REDACTED]"`` outright —
    a pathologically nested structure can never emit raw secrets.
    """
    if _depth > _MAX_REDACTION_DEPTH:
        return "[REDACTED]"
    if isinstance(value, dict):
        return _redact_dict(value, _depth)
    if isinstance(value, list):
        return _redact_list(value, _depth)
    return value


def apply_security_headers(response: Response, *, is_html_console: bool = False) -> Response:
    """Attach enterprise HTTP security and cache-prevention headers to gateway responses."""
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Cache-Control"] = "no-store"
    if is_html_console:
        response.headers["Content-Security-Policy"] = _CONSOLE_CSP
    return response
