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
from collections.abc import Callable, Iterator, Mapping, MutableMapping
from dataclasses import dataclass
from typing import Any, Final

import httpx

from agent_native_sdk.jwt_auth import _cryptography_available

_CRYPTO_EXTRA_MSG: Final[str] = (
    "RemoteJWKSFetcher requires the optional 'cryptography' dependency: pip install 'agent-native-sdk[crypto]'"
)

ResolverFn = Callable[[str, int], list[str]]
TransportFn = Callable[[str, float], tuple[int, bytes]]

MAX_JWKS_BODY_BYTES: Final[int] = 256 * 1024


class JWKSResponseTooLargeError(ValueError):
    """JWKS body exceeded the streamed byte cap (Content-Length or chunked)."""


def _validate_trust_config(
    jwks_url: str,
    allowed_hosts: frozenset[str] | set[str] | tuple[str, ...] | None,
) -> tuple[str, str, int, frozenset[str]]:
    """Pin the trust surface: https-only URL + host allowlist (threat S-1/S-2)."""
    parsed = urllib.parse.urlparse(jwks_url)
    if parsed.scheme != "https" or not parsed.hostname:
        raise ValueError(f"JWKS URL must be https with a hostname (threat S-1/S-2); got {jwks_url!r}.")
    host = parsed.hostname
    hosts = set(allowed_hosts) if allowed_hosts is not None else {host}
    if host not in hosts:
        raise ValueError(f"JWKS host {host!r} is not in allowed_hosts {sorted(hosts)}.")
    return jwks_url, host, parsed.port or 443, frozenset(hosts)


def _default_resolver(host: str, port: int) -> list[str]:
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return sorted({str(info[4][0]) for info in infos})


def _default_transport(
    url: str,
    timeout_seconds: float,
    *,
    connect_ip: str | None = None,
    sni_host: str | None = None,
    max_body_bytes: int = MAX_JWKS_BODY_BYTES,
    header_sink: MutableMapping[str, str] | None = None,
) -> tuple[int, bytes]:
    """HTTPS GET with DNS-pinning and a streamed body cap (autoplan T0).

    When ``connect_ip`` is supplied the TCP connection is pinned to that
    validation-resolved address while ``Host``/SNI/cert hostname validation
    still use the original host — closing the DNS-rebind TOCTOU between the
    allowlist check and the fetch. The body is streamed and byte-counted:
    oversized ``Content-Length`` is rejected before reading and chunked
    overflow aborts mid-read.
    """
    request_url, headers, extensions = _pinned_request(url, connect_ip, sni_host)
    kwargs: dict[str, Any] = {}
    if headers:
        kwargs["headers"] = headers
    if extensions:
        kwargs["extensions"] = extensions
    with (
        httpx.Client(timeout=timeout_seconds, follow_redirects=False) as client,
        client.stream("GET", request_url, **kwargs) as resp,
    ):
        _reject_oversized_declared(resp.headers.get("content-length"), max_body_bytes)
        if header_sink is not None:
            header_sink.update(resp.headers)
        return resp.status_code, _read_capped_body(resp, max_body_bytes)


def _pinned_request(
    url: str, connect_ip: str | None, sni_host: str | None
) -> tuple[str, dict[str, str], dict[str, str]]:
    """Rewrite the request to the pinned IP while preserving Host/SNI."""
    if connect_ip is None:
        return url, {}, {}
    parts = urllib.parse.urlsplit(url)
    port = parts.port or 443
    literal = f"[{connect_ip}]" if ":" in connect_ip else connect_ip
    pinned = urllib.parse.urlunsplit((parts.scheme, f"{literal}:{port}", parts.path or "/", parts.query, ""))
    headers = {"Host": parts.netloc}
    extensions = {"sni_hostname": sni_host} if sni_host is not None else {}
    return pinned, headers, extensions


def _reject_oversized_declared(content_length: str | None, cap: int) -> None:
    if content_length is None:
        return
    try:
        declared = int(content_length)
    except ValueError:
        return
    if declared > cap:
        raise JWKSResponseTooLargeError(f"JWKS Content-Length {declared} exceeds {cap}-byte cap.")


def _read_capped_body(resp: httpx.Response, cap: int) -> bytes:
    chunks = bytearray()
    for chunk in resp.iter_bytes():
        chunks += chunk
        if len(chunks) > cap:
            raise JWKSResponseTooLargeError(f"JWKS body exceeded {cap}-byte cap mid-stream.")
    return bytes(chunks)


def _is_denied_ip(raw: str) -> bool:
    try:
        ip = ipaddress.ip_address(raw)
    except ValueError:
        return True
    return ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved or ip.is_unspecified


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
            return (
                rsa.RSAPublicNumbers(e=_b64url_to_int(jwk["e"]), n=_b64url_to_int(jwk["n"]))
                .public_key()
                .public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo)
                .decode("ascii")
            )
        if (
            kty == "EC"
            and jwk.get("crv") == "P-256"
            and isinstance(jwk.get("x"), str)
            and isinstance(jwk.get("y"), str)
        ):
            return (
                ec.EllipticCurvePublicNumbers(
                    x=_b64url_to_int(jwk["x"]),
                    y=_b64url_to_int(jwk["y"]),
                    curve=ec.SECP256R1(),
                )
                .public_key()
                .public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo)
                .decode("ascii")
            )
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
    response_too_large: int = 0
    budget_limited: int = 0
    overlap_serves: int = 0


def _cache_hint_seconds(headers: Mapping[str, str] | None) -> float | None:
    """Next-refresh hint from the Cache-Control response header.

    ``no-store``/``no-cache`` → refresh at the floor; ``max-age=N`` → the
    issuer's stated freshness window. The caller clamps to its configured
    interval so a header can only shorten refreshes, never stretch them.
    """
    if not headers:
        return None
    cc = next((v for k, v in headers.items() if k.lower() == "cache-control"), "")
    directives = {part.strip().lower() for part in cc.split(",")}
    if directives & {"no-store", "no-cache"}:
        return 0.0
    max_age = next((d for d in directives if d.startswith("max-age=")), None)
    if max_age is None:
        return None
    try:
        return max(0.0, float(max_age.split("=", 1)[1]))
    except ValueError:
        return None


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
        rotation_overlap_seconds: float = 300.0,
        max_fetches_per_minute: int = 30,
        pinned_keys_by_kid: Mapping[str, str] | None = None,
        transport: TransportFn | None = None,
        resolver: ResolverFn | None = None,
        clock: Callable[[], float] = time.monotonic,
        max_body_bytes: int = MAX_JWKS_BODY_BYTES,
        autostart: bool = True,
    ) -> None:
        if not _cryptography_available():
            raise ImportError(_CRYPTO_EXTRA_MSG)
        self._url, self._host, self._port, self._allowed_hosts = _validate_trust_config(jwks_url, allowed_hosts)
        if refresh_interval_seconds <= 0 or stale_max_age_seconds <= 0:
            raise ValueError("refresh_interval_seconds and stale_max_age_seconds must be > 0.")
        self._refresh_interval = refresh_interval_seconds
        self._stale_max_age = stale_max_age_seconds
        self._fetch_timeout = fetch_timeout_seconds
        self._jitter = max(0.0, jitter_seconds)
        self._miss_cooldown = miss_refresh_cooldown_seconds
        self._overlap = max(0.0, rotation_overlap_seconds)
        self._fetch_budget = max(0, max_fetches_per_minute)
        self._pinned = dict(pinned_keys_by_kid or {})
        self._transport = transport
        self._body_cap = max_body_bytes
        self._resolver = resolver or _default_resolver
        self._clock = clock

        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._closed = threading.Event()
        self._keys: dict[str, str] = {}
        self._prev_keys: dict[str, str] = {}
        self._prev_swapped_at: float | None = None
        self._last_fresh_at: float | None = None
        self._last_miss_refresh_at: float = float("-inf")
        self._next_refresh_hint: float | None = None
        self._fetch_window_start: float = self._clock()
        self._fetch_window_count: int = 0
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
            prev_pem = (
                self._prev_keys.get(kid)
                if serving
                and self._prev_swapped_at is not None
                and self._clock() - self._prev_swapped_at <= self._overlap
                else None
            )
        if pem is not None:
            return pem
        pinned = self._pinned.get(kid)
        if pinned is not None:
            return pinned
        if prev_pem is not None:
            self.metrics.overlap_serves += 1
            return prev_pem
        self.metrics.kid_misses += 1
        self._schedule_miss_refresh()
        return None

    def current_kids(self) -> frozenset[str]:
        with self._lock:
            kids = set(self._keys) if self.state != "EXPIRED" else set()
            if (
                self._prev_swapped_at is not None
                and self._clock() - self._prev_swapped_at <= self._overlap
            ):
                kids |= set(self._prev_keys)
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
        if not self._spend_fetch_budget():
            self.metrics.budget_limited += 1
            return False
        try:
            body, headers = self._fetch_body()
            keys = self._parse_jwks(body)
            if not keys:
                self.metrics.empty_keys += 1
                return False
            with self._lock:
                self._prev_keys = self._keys
                self._prev_swapped_at = self._clock() if self._keys else None
                self._keys = keys
                self._last_fresh_at = self._clock()
                self._next_refresh_hint = _cache_hint_seconds(headers)
            self.metrics.successful_fetches += 1
            return True
        except JWKSResponseTooLargeError:
            self.metrics.response_too_large += 1
            self.metrics.fetch_errors += 1
            return False
        except Exception:
            self.metrics.fetch_errors += 1
            return False

    def _fetch_body(self) -> tuple[bytes, Mapping[str, str] | None]:
        """Resolve+pin DNS, fetch over the egress channel, enforce the body cap.

        Response headers are captured only on the default transport (for
        Cache-Control honoring); injected transports return no headers.
        """
        ips = self._resolve_allowed_ips()
        if self._transport is not None:
            status, body = self._transport(self._url, self._fetch_timeout)
            headers = None
        else:
            sink: dict[str, str] = {}
            status, body = _default_transport(
                self._url,
                self._fetch_timeout,
                connect_ip=ips[0],
                sni_host=self._host,
                max_body_bytes=self._body_cap,
                header_sink=sink,
            )
            headers = sink
        if status != 200:
            raise ValueError(f"JWKS endpoint returned HTTP {status}.")
        if len(body) > self._body_cap:
            raise JWKSResponseTooLargeError(f"JWKS body {len(body)} bytes exceeds {self._body_cap}-byte cap.")
        return body, headers

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._thread = threading.Thread(target=self._run, name="jwks-refresh", daemon=True)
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
            delay = self._next_delay()
            self._wake.wait(timeout=delay)
            self._wake.clear()
            if self._closed.is_set():
                return
            self.refresh()

    def _next_delay(self) -> float:
        """Seconds until the next background refresh.

        A Cache-Control hint from the last fetch may shorten the wait (an
        issuer's stated freshness bounds how long we serve the set) but
        never stretch it past the configured interval — a header cannot
        pin the cache lazier than configured.
        """
        hint = self._next_refresh_hint
        if hint is not None:
            return min(max(hint, 15.0), self._refresh_interval)
        return self._refresh_interval + random.uniform(0.0, self._jitter)

    def _spend_fetch_budget(self) -> bool:
        """Rolling-minute fetch cap — bounds egress per issuer even if a
        caller (or a miss-refresh storm) drives ``refresh()`` hot."""
        if self._fetch_budget <= 0:
            return True
        now = self._clock()
        with self._lock:
            if now - self._fetch_window_start >= 60.0:
                self._fetch_window_start = now
                self._fetch_window_count = 0
            if self._fetch_window_count >= self._fetch_budget:
                return False
            self._fetch_window_count += 1
        return True

    def _schedule_miss_refresh(self) -> None:
        now = self._clock()
        with self._lock:
            if now - self._last_miss_refresh_at < self._miss_cooldown:
                return
            self._last_miss_refresh_at = now
        self._wake.set()

    def _resolve_allowed_ips(self) -> list[str]:
        if self._host not in self._allowed_hosts:
            raise ValueError(f"JWKS host {self._host!r} not in allowlist.")
        ips = self._resolver(self._host, self._port)
        for ip in ips:
            if _is_denied_ip(ip):
                raise ValueError(
                    f"JWKS host {self._host!r} resolved to denied IP {ip} "
                    "(loopback/link-local/private/reserved blocked — S-2)."
                )
        if not ips:
            raise ValueError(f"JWKS host {self._host!r} resolved to no addresses.")
        return ips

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
