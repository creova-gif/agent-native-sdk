"""RemoteJWKSFetcher contract tests (EXP-C).

Pins: HTTPS-only + host allowlist + private-range DNS guard (S-1/S-2), no
synchronous in-request fetch on kid-miss, stale-while-error retention,
empty-set non-poisoning, FRESH→STALE→EXPIRED fail modes, pinned emergency
keys, and RS256/ES256 JWK→PEM→verify round-trips via the [crypto] extra.
"""

from __future__ import annotations

import base64
import json
import time
from collections.abc import Callable
from typing import Any

import pytest

# Crypto lane: the whole file needs key material; in a no-extra environment it
# skips cleanly (T5 lane a) while transport-only coverage lives in CI's
# .[dev,crypto] install.
pytest.importorskip("cryptography")

from cryptography.hazmat.primitives import hashes as c_hashes
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa, utils

from agent_native_sdk.jwks import RemoteJWKSFetcher
from agent_native_sdk.jwt_auth import JWTVerifier
from agent_native_sdk.models import AgentActionError


def _b64url_int(value: int) -> str:
    raw = value.to_bytes((value.bit_length() + 7) // 8, "big")
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _rsa_jwk(public_key: rsa.RSAPublicKey, kid: str) -> dict[str, str]:
    numbers = public_key.public_numbers()
    return {
        "kty": "RSA",
        "kid": kid,
        "use": "sig",
        "alg": "RS256",
        "n": _b64url_int(numbers.n),
        "e": _b64url_int(numbers.e),
    }


def _ec_jwk(public_key: ec.EllipticCurvePublicKey, kid: str) -> dict[str, str]:
    numbers = public_key.public_numbers()
    return {
        "kty": "EC",
        "crv": "P-256",
        "kid": kid,
        "use": "sig",
        "alg": "ES256",
        "x": _b64url_int(numbers.x),
        "y": _b64url_int(numbers.y),
    }


def _jwks_body(keys: list[dict[str, Any]]) -> bytes:
    return json.dumps({"keys": keys}).encode("utf-8")


def _sign_rs256(payload: dict[str, Any], private_key: rsa.RSAPrivateKey, kid: str) -> str:
    header = {"alg": "RS256", "typ": "JWT", "kid": kid}
    h_seg = _b64url(json.dumps(header).encode())
    p_seg = _b64url(json.dumps(payload).encode())
    sig = private_key.sign(f"{h_seg}.{p_seg}".encode(), padding.PKCS1v15(), c_hashes.SHA256())
    return f"{h_seg}.{p_seg}.{_b64url(sig)}"


def _sign_es256(payload: dict[str, Any], private_key: ec.EllipticCurvePrivateKey, kid: str) -> str:
    header = {"alg": "ES256", "typ": "JWT", "kid": kid}
    h_seg = _b64url(json.dumps(header).encode())
    p_seg = _b64url(json.dumps(payload).encode())
    der_sig = private_key.sign(f"{h_seg}.{p_seg}".encode(), ec.ECDSA(c_hashes.SHA256()))
    r, s = utils.decode_dss_signature(der_sig)
    raw = r.to_bytes(32, "big") + s.to_bytes(32, "big")
    return f"{h_seg}.{p_seg}.{_b64url(raw)}"


def _default_resolver(host: str, port: int) -> list[str]:
    return ["93.184.216.34"]


def _make_fetcher(
    *,
    transport: Callable[[str, float], tuple[int, bytes]],
    resolver: Callable[[str, int], list[str]] | None = None,
    clock: Callable[[], float] = time.monotonic,
    **kwargs: Any,
) -> RemoteJWKSFetcher:
    return RemoteJWKSFetcher(
        "https://idp.example.com/.well-known/jwks.json",
        transport=transport,
        resolver=resolver or _default_resolver,
        clock=clock,
        autostart=False,
        **kwargs,
    )


@pytest.fixture()
def rsa_pair() -> tuple[rsa.RSAPrivateKey, rsa.RSAPublicKey]:
    priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return priv, priv.public_key()


def test_fetch_populates_map_and_rs256_verifies(
    rsa_pair: tuple[rsa.RSAPrivateKey, rsa.RSAPublicKey],
) -> None:
    priv, pub = rsa_pair
    calls: list[str] = []

    def transport(url: str, t: float) -> tuple[int, bytes]:
        calls.append(url)
        return (200, _jwks_body([_rsa_jwk(pub, "k1")]))

    fetcher = _make_fetcher(transport=transport)
    assert fetcher.state == "EMPTY"
    assert fetcher.refresh() is True
    assert fetcher.state == "FRESH"
    assert calls == ["https://idp.example.com/.well-known/jwks.json"]
    assert fetcher.metrics.successful_fetches == 1

    verifier = JWTVerifier(
        public_keys_by_kid=fetcher.key_view,
        allowed_algorithms=frozenset({"RS256"}),
    )
    token = _sign_rs256({"org_id": "org_jwks", "exp": time.time() + 300}, priv, "k1")
    assert verifier.extract_org_id(token) == "org_jwks"


def test_es256_jwk_round_trip() -> None:
    priv = ec.generate_private_key(ec.SECP256R1())
    pub = priv.public_key()

    def transport(url: str, t: float) -> tuple[int, bytes]:
        return (200, _jwks_body([_ec_jwk(pub, "ec1")]))

    fetcher = _make_fetcher(transport=transport)
    assert fetcher.refresh() is True

    verifier = JWTVerifier(
        public_keys_by_kid=fetcher.key_view,
        allowed_algorithms=frozenset({"ES256"}),
    )
    token = _sign_es256({"org_id": "org_ec", "exp": time.time() + 300}, priv, "ec1")
    assert verifier.extract_org_id(token) == "org_ec"


def test_empty_key_set_keeps_prior_map(rsa_pair: tuple[rsa.RSAPrivateKey, rsa.RSAPublicKey]) -> None:
    priv, pub = rsa_pair
    responses = iter([(200, _jwks_body([_rsa_jwk(pub, "k1")])), (200, _jwks_body([]))])

    def transport(url: str, t: float) -> tuple[int, bytes]:
        return next(responses)

    fetcher = _make_fetcher(transport=transport)
    assert fetcher.refresh() is True
    assert fetcher.refresh() is False
    assert fetcher.metrics.empty_keys == 1
    # prior map not poisoned
    assert fetcher.get_public_key("k1") is not None


def test_malformed_and_error_responses_retain_stale_map(
    rsa_pair: tuple[rsa.RSAPrivateKey, rsa.RSAPublicKey],
) -> None:
    _, pub = rsa_pair
    responses: list[tuple[int, bytes]] = [
        (200, _jwks_body([_rsa_jwk(pub, "k1")])),
        (200, b"not json at all"),
        (503, b""),
    ]
    idx = {"i": 0}

    def transport(url: str, t: float) -> tuple[int, bytes]:
        resp = responses[min(idx["i"], len(responses) - 1)]
        idx["i"] += 1
        return resp

    fetcher = _make_fetcher(transport=transport)
    assert fetcher.refresh() is True
    assert fetcher.refresh() is False
    assert fetcher.refresh() is False
    assert fetcher.metrics.fetch_errors == 2
    assert fetcher.get_public_key("k1") is not None  # stale-while-error


def test_dns_private_range_blocked() -> None:
    calls: list[str] = []

    def transport(url: str, t: float) -> tuple[int, bytes]:
        calls.append(url)
        return (200, b"{}")

    def metadata_resolver(host: str, port: int) -> list[str]:
        return ["169.254.169.254"]

    fetcher = _make_fetcher(transport=transport, resolver=metadata_resolver)
    assert fetcher.refresh() is False
    assert fetcher.metrics.fetch_errors == 1
    assert calls == []  # request never left the box


def test_https_only_and_host_allowlist_enforced() -> None:
    with pytest.raises(ValueError, match="https"):
        RemoteJWKSFetcher("http://idp.example.com/jwks.json", autostart=False)
    with pytest.raises(ValueError, match="allowed_hosts"):

        def ok_transport(url: str, t: float) -> tuple[int, bytes]:
            return (200, b"{}")

        _make_fetcher(
            transport=ok_transport,
            allowed_hosts=frozenset({"other.example.com"}),
        )


def test_kid_miss_never_fetches_synchronously() -> None:
    calls: list[str] = []

    def transport(url: str, t: float) -> tuple[int, bytes]:
        calls.append(url)
        return (200, _jwks_body([]))

    fetcher = _make_fetcher(transport=transport)
    assert fetcher.get_public_key("never_seen") is None
    assert fetcher.metrics.kid_misses == 1
    assert calls == []  # read path must not block on egress


def test_expired_cache_fails_closed_but_pinned_serves() -> None:
    clock_state = {"now": 1_000.0}

    def clock() -> float:
        return clock_state["now"]

    calls: list[str] = []

    def transport(url: str, t: float) -> tuple[int, bytes]:
        calls.append(url)
        return (200, _jwks_body([]))

    fetcher = _make_fetcher(
        transport=transport,
        clock=clock,
        refresh_interval_seconds=100.0,
        stale_max_age_seconds=300.0,
        pinned_keys_by_kid={"breakglass": "PINNED_PEM"},
    )
    # seed the map via internal swap (fetcher returns empty; do it directly)
    fetcher._keys["stale_kid"] = "STALE_PEM"  # noqa: SLF001
    fetcher._last_fresh_at = clock()  # noqa: SLF001
    assert fetcher.state == "FRESH"

    clock_state["now"] += 150.0
    assert fetcher.state == "STALE"
    assert fetcher.get_public_key("stale_kid") == "STALE_PEM"

    clock_state["now"] += 200.0  # past stale_max_age
    assert fetcher.state == "EXPIRED"
    assert fetcher.get_public_key("stale_kid") is None  # fail-closed
    assert fetcher.get_public_key("breakglass") == "PINNED_PEM"  # pinned rescues
    assert calls == []


def test_full_verifier_fail_closed_on_unknown_kid_after_expiry(
    rsa_pair: tuple[rsa.RSAPrivateKey, rsa.RSAPublicKey],
) -> None:
    priv, pub = rsa_pair
    clock_state = {"now": 1_000.0}

    def clock() -> float:
        return clock_state["now"]

    def transport(url: str, t: float) -> tuple[int, bytes]:
        return (200, _jwks_body([_rsa_jwk(pub, "k1")]))

    fetcher = _make_fetcher(
        transport=transport,
        clock=clock,
        refresh_interval_seconds=100.0,
        stale_max_age_seconds=300.0,
    )
    assert fetcher.refresh() is True
    verifier = JWTVerifier(public_keys_by_kid=fetcher.key_view, allowed_algorithms=frozenset({"RS256"}))
    token = _sign_rs256({"org_id": "o", "exp": time.time() + 300}, priv, "k1")
    assert verifier.extract_org_id(token) == "o"

    clock_state["now"] += 400.0
    with pytest.raises(AgentActionError) as exc_info:
        verifier.extract_org_id(token)
    assert exc_info.value.status_code == 401


def test_notify_kid_miss_throttled() -> None:
    clock_state = {"now": 1_000.0}

    def empty_transport(url: str, t: float) -> tuple[int, bytes]:
        return (200, _jwks_body([]))

    def miss_clock() -> float:
        return clock_state["now"]

    fetcher = _make_fetcher(
        transport=empty_transport,
        clock=miss_clock,
        miss_refresh_cooldown_seconds=60.0,
    )
    fetcher.get_public_key("miss_1")
    fetcher.get_public_key("miss_2")
    first = fetcher._last_miss_refresh_at  # noqa: SLF001
    clock_state["now"] += 70.0
    fetcher.get_public_key("miss_3")
    assert fetcher._last_miss_refresh_at != first  # noqa: SLF001
    assert fetcher.metrics.kid_misses == 3


# --- T0: transport hardening — streamed cap, DNS pinning, dedicated metric ---


def test_oversized_injected_body_rejected_and_metriced(
    rsa_pair: tuple[rsa.RSAPrivateKey, rsa.RSAPublicKey],
) -> None:
    _, pub = rsa_pair

    def transport(url: str, t: float) -> tuple[int, bytes]:
        return (200, _jwks_body([_rsa_jwk(pub, "k1")]) + b" " * 300 * 1024)

    fetcher = _make_fetcher(transport=transport, max_body_bytes=256 * 1024)
    assert fetcher.refresh() is False
    assert fetcher.metrics.response_too_large == 1
    assert fetcher.metrics.fetch_errors == 1
    assert fetcher.get_public_key("k1") is None


def test_oversized_body_never_replaces_good_map(
    rsa_pair: tuple[rsa.RSAPrivateKey, rsa.RSAPublicKey],
) -> None:
    priv, pub = rsa_pair
    state = {"big": False}

    def transport(url: str, t: float) -> tuple[int, bytes]:
        if state["big"]:
            return (200, _jwks_body([_rsa_jwk(pub, "k2")]) + b"x" * 300 * 1024)
        return (200, _jwks_body([_rsa_jwk(pub, "k1")]))

    fetcher = _make_fetcher(transport=transport, max_body_bytes=256 * 1024)
    assert fetcher.refresh() is True
    state["big"] = True
    assert fetcher.refresh() is False
    assert fetcher.metrics.response_too_large == 1
    token = _sign_rs256({"org_id": "o", "exp": time.time() + 300}, priv, "k1")
    verifier = JWTVerifier(public_keys_by_kid=fetcher.key_view, allowed_algorithms=frozenset({"RS256"}))
    assert verifier.extract_org_id(token) == "o"


def test_default_transport_rejects_oversized_content_length() -> None:
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    from agent_native_sdk.jwks import _default_transport

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            body = b"{}"
            self.send_response(200)
            self.send_header("Content-Length", str(1024 * 1024))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args: Any) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{server.server_address[1]}/jwks"
        with pytest.raises(Exception, match="cap"):
            _default_transport(url, 5.0, max_body_bytes=1024)
    finally:
        server.shutdown()


def test_default_transport_aborts_mid_stream_overflow() -> None:
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    from agent_native_sdk.jwks import _default_transport

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.0"

        def do_GET(self) -> None:  # noqa: N802
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"x" * 4096)
            self.wfile.flush()
            self.connection.close()

        def log_message(self, *args: Any) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{server.server_address[1]}/jwks"
        with pytest.raises(Exception, match="cap"):
            _default_transport(url, 5.0, max_body_bytes=1024)
    finally:
        server.shutdown()


def test_default_transport_pins_connect_ip_and_sni_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import agent_native_sdk.jwks as jwks_mod

    captured: dict[str, Any] = {}

    def spy(url: str, timeout: float, **kwargs: Any) -> tuple[int, bytes]:
        captured.update(kwargs)
        captured["url"] = url
        return (200, b"{}")

    monkeypatch.setattr(jwks_mod, "_default_transport", spy)
    fetcher = _make_fetcher(
        transport=None,  # type: ignore[arg-type]
        resolver=lambda host, port: ["93.184.216.34", "8.8.8.8"],
    )
    fetcher.refresh()
    assert captured["connect_ip"] == "93.184.216.34"
    assert captured["sni_host"] == "idp.example.com"
    assert captured["max_body_bytes"] == 256 * 1024


def test_empty_resolution_fails_closed() -> None:
    calls: list[str] = []

    def transport(url: str, t: float) -> tuple[int, bytes]:
        calls.append(url)
        return (200, b"{}")

    fetcher = _make_fetcher(transport=transport, resolver=lambda h, p: [])
    assert fetcher.refresh() is False
    assert fetcher.metrics.fetch_errors == 1
    assert calls == []


def test_rotation_overlap_serves_retiring_kid_within_window(
    rsa_pair: tuple[rsa.RSAPrivateKey, rsa.RSAPublicKey],
) -> None:
    """P3 — a token signed with the retiring key still verifies inside the
    rotation-overlap window; outside it the kid fails closed."""
    priv, pub = rsa_pair
    new_priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    bodies = [
        _jwks_body([_rsa_jwk(pub, "old-kid")]),
        _jwks_body([_rsa_jwk(new_priv.public_key(), "new-kid")]),
    ]
    clock_now = [1000.0]

    def transport(url: str, t: float) -> tuple[int, bytes]:
        return (200, bodies.pop(0))

    fetcher = _make_fetcher(
        transport=transport,
        clock=lambda: clock_now[0],
        rotation_overlap_seconds=60.0,
    )
    assert fetcher.refresh() is True
    assert fetcher.refresh() is True  # rotate: old-kid leaves serving set
    assert "old-kid" not in fetcher._keys
    # inside the window the retiring kid still resolves
    pem = fetcher.get_public_key("old-kid")
    assert pem is not None
    assert fetcher.metrics.overlap_serves == 1
    verifier = JWTVerifier(
        public_keys_by_kid=fetcher.key_view,
        allowed_algorithms=frozenset({"RS256"}),
    )
    token = _sign_rs256({"org_id": "org_jwks", "exp": time.time() + 300}, priv, "old-kid")
    assert verifier.extract_org_id(token) == "org_jwks"
    assert "old-kid" in fetcher.current_kids()
    # past the window it fails closed
    clock_now[0] += 61.0
    assert fetcher.get_public_key("old-kid") is None
    assert fetcher.metrics.kid_misses >= 1


def test_fetch_budget_caps_per_minute(
    rsa_pair: tuple[rsa.RSAPrivateKey, rsa.RSAPublicKey],
) -> None:
    """P3 — per-issuer rolling-minute budget bounds egress even when a
    caller drives refresh() hot."""
    _, pub = rsa_pair
    calls: list[str] = []

    def transport(url: str, t: float) -> tuple[int, bytes]:
        calls.append(url)
        return (200, _jwks_body([_rsa_jwk(pub, "k")]))

    fetcher = _make_fetcher(transport=transport, max_fetches_per_minute=3)
    results = [fetcher.refresh() for _ in range(5)]
    assert results == [True, True, True, False, False]
    assert len(calls) == 3
    assert fetcher.metrics.budget_limited == 2
    # a zero budget means unlimited
    free = _make_fetcher(transport=transport, max_fetches_per_minute=0)
    assert all(free.refresh() for _ in range(4))


def test_cache_control_hint_shortens_next_delay() -> None:
    """P3 — issuer Cache-Control bounds the next background refresh; it may
    shorten but never stretch the configured interval."""
    from agent_native_sdk.jwks import _cache_hint_seconds

    assert _cache_hint_seconds({"cache-control": "max-age=120"}) == 120.0
    assert _cache_hint_seconds({"cache-control": "no-store"}) == 0.0
    assert _cache_hint_seconds({"cache-control": "no-cache"}) == 0.0
    assert _cache_hint_seconds({"Cache-Control": "public, max-age=30"}) == 30.0
    assert _cache_hint_seconds({}) is None
    assert _cache_hint_seconds({"cache-control": "private"}) is None

    def transport(url: str, t: float) -> tuple[int, bytes]:
        return (200, b"{}")

    fetcher = _make_fetcher(transport=transport, refresh_interval_seconds=300.0)
    # hint shorter than interval wins
    fetcher._next_refresh_hint = 60.0
    assert fetcher._next_delay() == 60.0
    # hint longer than interval is clamped to the interval
    fetcher._next_refresh_hint = 9999.0
    assert fetcher._next_delay() == 300.0
    # floor at 15s
    fetcher._next_refresh_hint = 0.0
    assert fetcher._next_delay() == 15.0
    # no hint → configured interval + jitter
    fetcher._next_refresh_hint = None
    delay = fetcher._next_delay()
    assert 300.0 <= delay <= 330.0
