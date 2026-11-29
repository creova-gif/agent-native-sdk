"""Golden JWT verification vectors ported from typescript/test/v04_features.test.ts (D22).

Pins the Python JWTVerifier contract: HS256 happy path, kid rotation, custom
signature verifier, expiry/skew, issuer/audience, malformed-segment and
missing-tenant-claim rejection — byte-identical claim handling to the TS SDK.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from typing import Any

import pytest

from agent_native_sdk.jwt_auth import JWTVerifier
from agent_native_sdk.models import AgentActionError


def _b64url_json(obj: dict[str, Any]) -> str:
    return base64.urlsafe_b64encode(json.dumps(obj).encode("utf-8")).rstrip(b"=").decode("ascii")


def sign_hs256_jwt(
    payload: dict[str, Any],
    secret: str,
    header_overrides: dict[str, Any] | None = None,
) -> str:
    header = {"alg": "HS256", "typ": "JWT", **(header_overrides or {})}
    h_seg = _b64url_json(header)
    p_seg = _b64url_json(payload)
    sig = hmac.new(
        secret.encode("utf-8"), f"{h_seg}.{p_seg}".encode(), hashlib.sha256
    ).digest()
    return f"{h_seg}.{p_seg}.{base64.urlsafe_b64encode(sig).rstrip(b'=').decode('ascii')}"


def _expect_error(
    verifier: JWTVerifier,
    token: str,
    status: int,
    code: str,
    *,
    use_verify_token: bool = False,
) -> None:
    fn = verifier.verify_token if use_verify_token else verifier.extract_org_id
    with pytest.raises(AgentActionError) as exc_info:
        fn(token)
    assert exc_info.value.status_code == status
    assert exc_info.value.error_code == code


SHARED_SECRET = "hs256_super_secret_federation_key_01"
ISSUER = "https://idp.acme.example"
AUDIENCE = "agent-gateway"


def _verifier() -> JWTVerifier:
    return JWTVerifier(secret=SHARED_SECRET, issuer=ISSUER, audience=AUDIENCE, clock_skew_seconds=30)


def test_hs256_happy_path_extracts_org_and_claims() -> None:
    now = time.time()
    token = sign_hs256_jwt(
        {
            "sub": "agent_1",
            "org_id": "org_federated_a",
            "iss": ISSUER,
            "aud": ["other-service", AUDIENCE],
            "iat": now - 10,
            "nbf": now - 5,
            "exp": now + 300,
        },
        SHARED_SECRET,
    )
    verifier = _verifier()
    assert verifier.extract_org_id(token) == "org_federated_a"
    claims = verifier.verify_token(token)
    assert claims["sub"] == "agent_1"


def test_alg_none_rejected() -> None:
    token = (
        f"{_b64url_json({'alg': 'none', 'typ': 'JWT'})}."
        f"{_b64url_json({'org_id': 'org_evil', 'iss': ISSUER, 'aud': AUDIENCE})}."
    )
    _expect_error(_verifier(), token, 401, "INVALID_AUTH_TOKEN")


@pytest.mark.parametrize(
    "token",
    ["", "only.two", "a.b.c.d", "bad$char.eyJvcmdfaWQiOiJhIn0.c2ln"],
)
def test_malformed_tokens_rejected(token: str) -> None:
    _expect_error(_verifier(), token, 401, "INVALID_AUTH_TOKEN", use_verify_token=True)


def test_wrong_secret_rejected() -> None:
    token = sign_hs256_jwt(
        {"org_id": "org_federated_a", "iss": ISSUER, "aud": AUDIENCE, "exp": time.time() + 300},
        "wrong_secret_key",
    )
    _expect_error(_verifier(), token, 401, "INVALID_AUTH_TOKEN")


def test_expired_beyond_skew_rejected_but_within_skew_accepted() -> None:
    verifier = _verifier()
    now = time.time()
    expired = sign_hs256_jwt(
        {"org_id": "org_federated_a", "iss": ISSUER, "aud": AUDIENCE, "exp": now - 31},
        SHARED_SECRET,
    )
    _expect_error(verifier, expired, 401, "TOKEN_EXPIRED")

    within_skew = sign_hs256_jwt(
        {"org_id": "org_federated_a", "iss": ISSUER, "aud": AUDIENCE, "exp": now - 29},
        SHARED_SECRET,
    )
    assert verifier.extract_org_id(within_skew) == "org_federated_a"


def test_future_nbf_rejected() -> None:
    now = time.time()
    token = sign_hs256_jwt(
        {
            "org_id": "org_federated_a",
            "iss": ISSUER,
            "aud": AUDIENCE,
            "nbf": now + 60,
            "exp": now + 300,
        },
        SHARED_SECRET,
    )
    _expect_error(_verifier(), token, 401, "INVALID_AUTH_TOKEN")


def test_missing_exp_rejected() -> None:
    token = sign_hs256_jwt(
        {"org_id": "org_federated_a", "iss": ISSUER, "aud": AUDIENCE},
        SHARED_SECRET,
    )
    _expect_error(_verifier(), token, 401, "INVALID_AUTH_TOKEN")


def test_wrong_issuer_rejected() -> None:
    token = sign_hs256_jwt(
        {
            "org_id": "org_federated_a",
            "iss": "https://rogue.idp.example",
            "aud": AUDIENCE,
            "exp": time.time() + 300,
        },
        SHARED_SECRET,
    )
    _expect_error(_verifier(), token, 401, "INVALID_AUTH_TOKEN")


def test_wrong_audience_rejected() -> None:
    token = sign_hs256_jwt(
        {
            "org_id": "org_federated_a",
            "iss": ISSUER,
            "aud": ["billing-only"],
            "exp": time.time() + 300,
        },
        SHARED_SECRET,
    )
    _expect_error(_verifier(), token, 401, "INVALID_AUTH_TOKEN")


def test_blank_tenant_claim_rejected_403() -> None:
    token = sign_hs256_jwt(
        {
            "sub": "agent_without_org",
            "org_id": "   ",
            "iss": ISSUER,
            "aud": AUDIENCE,
            "exp": time.time() + 300,
        },
        SHARED_SECRET,
    )
    _expect_error(_verifier(), token, 403, "MISSING_TENANT_CLAIM")


def test_kid_rotation_selects_correct_secret() -> None:
    now = time.time()
    verifier = JWTVerifier(
        secrets_by_kid={"k_rot_1": "sec_1", "k_rot_2": "sec_2"},
        org_claim="tenant_id",
    )
    rotated = sign_hs256_jwt(
        {"tenant_id": "tenant_rotated", "exp": now + 120}, "sec_2", {"kid": "k_rot_2"}
    )
    assert verifier.extract_org_id(rotated) == "tenant_rotated"

    wrong_kid_secret = sign_hs256_jwt(
        {"tenant_id": "tenant_rotated", "exp": now + 120}, "sec_1", {"kid": "k_rot_2"}
    )
    _expect_error(verifier, wrong_kid_secret, 401, "INVALID_AUTH_TOKEN")


def test_unknown_kid_rejected() -> None:
    # TS vector: kid "toString" must not resolve via prototype-chain lookup;
    # on Python this pins unknown-kid rejection in general.
    verifier = JWTVerifier(
        secrets_by_kid={"k_rot_1": "sec_1", "k_rot_2": "sec_2"},
        org_claim="tenant_id",
    )
    token = sign_hs256_jwt(
        {"tenant_id": "tenant_evil", "exp": time.time() + 120},
        "sec_2",
        {"kid": "toString"},
    )
    _expect_error(verifier, token, 401, "INVALID_AUTH_TOKEN")


def test_no_kid_falls_back_to_default_entry_then_secret() -> None:
    now = time.time()
    via_default_entry = JWTVerifier(
        secrets_by_kid={"default": "d_sec", "k_rot_1": "sec_1"},
        org_claim="tenant_id",
    )
    token = sign_hs256_jwt({"tenant_id": "t", "exp": now + 120}, "d_sec")
    assert via_default_entry.extract_org_id(token) == "t"

    via_secret_fallback = JWTVerifier(
        secrets_by_kid={"k_rot_1": "sec_1"}, secret="fallback_sec", org_claim="tenant_id"
    )
    token2 = sign_hs256_jwt({"tenant_id": "t2", "exp": now + 120}, "fallback_sec")
    assert via_secret_fallback.extract_org_id(token2) == "t2"

    kid_default_fallback = JWTVerifier(secret="fallback_sec", org_claim="tenant_id")
    token3 = sign_hs256_jwt(
        {"tenant_id": "t3", "exp": now + 120}, "fallback_sec", {"kid": "default"}
    )
    assert kid_default_fallback.extract_org_id(token3) == "t3"


def test_custom_signature_verifier_and_algorithm_gate() -> None:
    now = time.time()
    header = {"alg": "RS256", "typ": "JWT", "kid": "rsa_kid_2026"}
    h_seg = _b64url_json(header)
    p_seg = _b64url_json(
        {
            "org_id": "org_rsa_enterprise",
            "iss": "https://auth.enterprise.example",
            "aud": "agent-sdk",
            "exp": now + 600,
        }
    )
    good_sig = base64.urlsafe_b64encode(b"trusted-sig").rstrip(b"=").decode("ascii")
    rs_token = f"{h_seg}.{p_seg}.{good_sig}"

    # Default allowed_algorithms={HS256} rejects before the verifier is consulted.
    gated = JWTVerifier(
        custom_signature_verifier=lambda alg, signing_input, sig, hdr: True,
    )
    _expect_error(gated, rs_token, 401, "INVALID_AUTH_TOKEN")

    rs_verifier = JWTVerifier(
        allowed_algorithms=frozenset({"RS256"}),
        issuer="https://auth.enterprise.example",
        audience="agent-sdk",
        custom_signature_verifier=lambda alg, signing_input, sig, hdr: (
            alg == "RS256" and hdr.get("kid") == "rsa_kid_2026" and sig == b"trusted-sig"
        ),
    )
    assert rs_verifier.extract_org_id(rs_token) == "org_rsa_enterprise"

    bad_sig_token = f"{h_seg}.{p_seg}.{base64.urlsafe_b64encode(b'wrong-sig').rstrip(b'=').decode('ascii')}"
    _expect_error(rs_verifier, bad_sig_token, 401, "INVALID_AUTH_TOKEN")
