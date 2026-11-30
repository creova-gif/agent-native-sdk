"""Remote JWKS fetcher with rotation cache (EXP-C).

Fetches an IdP's JSON Web Key Set over an allowlisted, TLS-only egress channel,
converts JWKs to PEMs, and feeds a live kid→key map into
``JWTVerifier(public_keys_by_kid=fetcher.key_view, allowed_algorithms={...})``.

Contract (review-pinned):
- JWKS URL is trust configuration: HTTPS scheme only, host allowlist, never
  per-request input (threat row S-1).
- SSRF guard: DNS resolve-check denies loopback/link-local/private/reserved/
  multicast ranges; redirects never followed (S-2).
- kid-miss must NEVER trigger a synchronous in-request fetch — the map is
  consulted read-only per request; a miss schedules a throttled background
  refresh and fails closed (unknown kid → verifier rejects).
- Stale-while-error: transport/parse failures retain the last good map; empty
  key sets never poison the cache. Cache states FRESH → STALE → EXPIRED —
  after ``stale_max_age_seconds`` the map is dropped and verification fails
  closed except for ``pinned_keys_by_kid``.
"""

from __future__ import annotations

import base64
import ipaddress
import json
import random
import socket
import threading
import time
import urllib.parse
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from typing import Any, Final

import httpx

from agent_native_sdk.jwt_auth import _cryptography_available

_CRYPTO_EXTRA_MSG: Final[str] = (
    "RemoteJWKSFetcher requires the optional 'cryptography' dependency: "
    "pip install 'agent-native-sdk[crypto]'"
)

ResolverFn = Callable[[str, int], list[str]]
TransportFn = Callable[[str, float], tuple[int, bytes]]


def _validate_trust_config(
    jwks_url: str,
    allowed_hosts: frozenset[str] | set[str] | tuple[str, ...] | None,
) -> tuple[str, str, int, frozenset[str]]:
    """Pin the trust surface: https-only URL + host allowlist (threat S-1/S-2)."""
    parsed = urllib.parse.urlparse(jwks_url)
    if parsed.scheme != "https" or not parsed.hostname:
        raise ValueError(
            f"JWKS URL must be https with a hostname (threat S-1/S-2); got {jwks_url!r}."
        )
    host = parsed.hostname
    hosts = set(allowed_hosts) if allowed_hosts is not None else {host}
    if host not in hosts:
        raise ValueError(f"JWKS host {host!r} is not in allowed_hosts {sorted(hosts)}.")
    return jwks_url, host, parsed.port or 443, frozenset(hosts)


def _default_resolver(host: str, port: int) -> list[str]:
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return sorted({str(info[4][0]) for info in infos})


def _default_transport(url: str, timeout_seconds: float) -> tuple[int, bytes]:
    with httpx.Client(timeout=timeout_seconds, follow_redirects=False) as client:
        resp = client.get(url)
        return resp.status_code, resp.content


def _is_denied_ip(raw: str) -> bool:
    try:
        ip = ipaddress.ip_address(raw)
    except ValueError:
        return True
    return (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def _b64url_to_int(segment: str) -> int:
    padded = segment + ("=" * (-len(segment) % 4))
    return int.from_bytes(base64.urlsafe_b64decode(padded.encode("ascii")), "big")


def _jwk_to_pem(jwk: Mapping[str, Any]) -> str | None:
    """Convert one JWK to a SubjectPublicKeyInfo PEM, or None if unusable."""
    # Lazy import: `cryptography` is an optional extra (`agent-native-sdk[crypto]`);
    # a top-level import would make this module unloadable without it.
    from cryptography.hazmat.primitives.asymmetric import ec, rsa
    from cryptography.hazmat.primitives.serialization import (
        Encoding,
        PublicFormat,
    )

    try:
        if jwk.get("use") not in (None, "sig"):
            return None
        kty = jwk.get("kty")
        if kty == "RSA" and isinstance(jwk.get("n"), str) and isinstance(jwk.get("e"), str):
            return rsa.RSAPublicNumbers(
                e=_b64url_to_int(jwk["e"]), n=_b64url_to_int(jwk["n"])
            ).public_key().public_bytes(
                Encoding.PEM, PublicFormat.SubjectPublicKeyInfo
            ).decode("ascii")
        if (
            kty == "EC"
            and jwk.get("crv") == "P-256"
            and isinstance(jwk.get("x"), str)
            and isinstance(jwk.get("y"), str)
        ):
            return ec.EllipticCurvePublicNumbers(
                x=_b64url_to_int(jwk["x"]),
                y=_b64url_to_int(jwk["y"]),
                curve=ec.SECP256R1(),
            ).public_key().public_bytes(
                Encoding.PEM, PublicFormat.SubjectPublicKeyInfo
            ).decode("ascii")
        return None
    except Exception:
        return None


@dataclass(slots=True)
class JWKSFetchMetrics:
    """Observable counters for JWKS cache operations (alerting surface)."""

    successful_fetches: int = 0
    fetch_errors: int = 0
    empty_keys: int = 0
    kid_misses: int = 0


class _LiveKeyView(Mapping[str, str]):
    """Read-through Mapping the JWTVerifier consults per request (never fetches)."""

    def __init__(self, fetcher: RemoteJWKSFetcher) -> None:
        self._fetcher = fetcher

    def __getitem__(self, kid: str) -> str:
        key = self._fetcher.get_public_key(kid)
        if key is None:
            raise KeyError(kid)
        return key

    def __iter__(self) -> Iterator[str]:
        return iter(self._fetcher.current_kids())

    def __len__(self) -> int:
        return len(self._fetcher.current_kids())


class RemoteJWKSFetcher:
    """Background-refreshing JWKS rotation cache. Opt-in; static keys still work without it."""

    def __init__(
        self,
        jwks_url: str,
        *,
        allowed_hosts: frozenset[str] | set[str] | tuple[str, ...] | None = None,
        refresh_interval_seconds: float = 300.0,
        stale_max_age_seconds: float = 86400.0,
        fetch_timeout_seconds: float = 5.0,
        jitter_seconds: float = 30.0,
        miss_refresh_cooldown_seconds: float = 60.0,
        pinned_keys_by_kid: Mapping[str, str] | None = None,
        transport: TransportFn | None = None,
        resolver: ResolverFn | None = None,
        clock: Callable[[], float] = time.monotonic,
        autostart: bool = True,
    ) -> None:
        if not _cryptography_available():
            raise ImportError(_CRYPTO_EXTRA_MSG)
        self._url, self._host, self._port, self._allowed_hosts = _validate_trust_config(
            jwks_url, allowed_hosts
        )
        if refresh_interval_seconds <= 0 or stale_max_age_seconds <= 0:
            raise ValueError("refresh_interval_seconds and stale_max_age_seconds must be > 0.")
        self._refresh_interval = refresh_interval_seconds
        self._stale_max_age = stale_max_age_seconds
        self._fetch_timeout = fetch_timeout_seconds
        self._jitter = max(0.0, jitter_seconds)
        self._miss_cooldown = miss_refresh_cooldown_seconds
        self._pinned = dict(pinned_keys_by_kid or {})
        self._transport = transport or _default_transport
        self._resolver = resolver or _default_resolver
        self._clock = clock

        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._closed = threading.Event()
        self._keys: dict[str, str] = {}
        self._last_fresh_at: float | None = None
        self._last_miss_refresh_at: float = float("-inf")
        self._thread: threading.Thread | None = None
        self.metrics = JWKSFetchMetrics()
        self.key_view: Mapping[str, str] = _LiveKeyView(self)
        if autostart:
            self.refresh()
            self.start()

    # -- read path (per-request, never blocks on egress) --

    def get_public_key(self, kid: str) -> str | None:
        """Return the PEM for kid from the serving cache, else a pinned key, else None."""
        with self._lock:
            serving = self.state != "EXPIRED"
            pem = self._keys.get(kid) if serving else None
        if pem is not None:
            return pem
        self.metrics.kid_misses += 1
        pinned = self._pinned.get(kid)
        if pinned is None:
            self._schedule_miss_refresh()
        return pinned

    def current_kids(self) -> frozenset[str]:
        with self._lock:
            kids = set(self._keys) if self.state != "EXPIRED" else set()
        return frozenset(kids | set(self._pinned))

    @property
    def state(self) -> str:
        """EMPTY → FRESH → STALE → EXPIRED (drives fail modes)."""
        if self._last_fresh_at is None or not self._keys:
            return "EMPTY"
        age = self._clock() - self._last_fresh_at
        if age <= self._refresh_interval:
            return "FRESH"
        if age <= self._stale_max_age:
            return "STALE"
        return "EXPIRED"

    # -- refresh path (background only) --

    def refresh(self) -> bool:
        """Fetch + parse + atomically swap the key map. Returns True on a fresh swap."""
        try:
            self._check_dns_allowlist()
            status, body = self._transport(self._url, self._fetch_timeout)
            if status != 200:
                raise ValueError(f"JWKS endpoint returned HTTP {status}.")
            keys = self._parse_jwks(body)
            if not keys:
                self.metrics.empty_keys += 1
                return False
            with self._lock:
                self._keys = keys
                self._last_fresh_at = self._clock()
            self.metrics.successful_fetches += 1
            return True
        except Exception:
            self.metrics.fetch_errors += 1
            return False

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._thread = threading.Thread(
                target=self._run, name="jwks-refresh", daemon=True
            )
            self._thread.start()

    def close(self) -> None:
        self._closed.set()
        self._wake.set()
        thread = self._thread
        if thread is not None:
            thread.join(timeout=self._fetch_timeout + 1.0)

    def __enter__(self) -> RemoteJWKSFetcher:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # -- internals --

    def _run(self) -> None:
        while not self._closed.is_set():
            delay = self._refresh_interval + random.uniform(0.0, self._jitter)
            self._wake.wait(timeout=delay)
            self._wake.clear()
            if self._closed.is_set():
                return
            self.refresh()

    def _schedule_miss_refresh(self) -> None:
        now = self._clock()
        with self._lock:
            if now - self._last_miss_refresh_at < self._miss_cooldown:
                return
            self._last_miss_refresh_at = now
        self._wake.set()

    def _check_dns_allowlist(self) -> None:
        if self._host not in self._allowed_hosts:
            raise ValueError(f"JWKS host {self._host!r} not in allowlist.")
        for ip in self._resolver(self._host, self._port):
            if _is_denied_ip(ip):
                raise ValueError(
                    f"JWKS host {self._host!r} resolved to denied IP {ip} "
                    "(loopback/link-local/private/reserved blocked — S-2)."
                )

    def _parse_jwks(self, body: bytes) -> dict[str, str]:
        doc = json.loads(body.decode("utf-8"))
        if not isinstance(doc, dict) or not isinstance(doc.get("keys"), list):
            raise ValueError("JWKS document missing 'keys' array.")
        keys: dict[str, str] = {}
        for jwk in doc["keys"]:
            self._collect_jwk(jwk, keys)
        return keys

    @staticmethod
    def _collect_jwk(jwk: Any, keys: dict[str, str]) -> None:
        if not isinstance(jwk, dict):
            return
        kid = jwk.get("kid")
        if not isinstance(kid, str) or not kid.strip():
            return
        pem = _jwk_to_pem(jwk)
        if pem is not None:
            keys[kid.strip()] = pem
