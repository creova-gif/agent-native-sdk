"""T3 (EXP-B): delegation claims plumbing + cross-process rollback fencing."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel

from agent_native_sdk import AgentNativeSDK, agent_action
from agent_native_sdk.jwt_auth import JWTVerifier
from agent_native_sdk.store import (
    IdempotencyStore,
    InMemoryIdempotencyStore,
    SQLiteIdempotencyStore,
    StoredIdempotencyRecord,
)

SECRET = "t3_delegate_secret"
ORG = "org_t3"


def _b64url_json(payload: dict[str, Any]) -> str:
    raw = json.dumps(payload, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _sign_jwt(claims: dict[str, Any]) -> str:
    header = {"alg": "HS256", "typ": "JWT"}
    h = _b64url_json(header)
    p = _b64url_json(claims)
    sig = hmac.new(SECRET.encode(), f"{h}.{p}".encode(), hashlib.sha256).digest()
    return f"{h}.{p}.{base64.urlsafe_b64encode(sig).rstrip(b'=').decode()}"


def _verifier() -> JWTVerifier:
    return JWTVerifier(secret=SECRET, org_claim="org_id", clock_skew_seconds=30)


def _jwt(org: str = ORG, **extra: Any) -> str:
    now = time.time()
    return _sign_jwt(
        {
            "sub": "agent_primary",
            "org_id": org,
            "iat": now - 10,
            "nbf": now - 5,
            "exp": now + 300,
            **extra,
        }
    )


def _make_store(kind: str) -> IdempotencyStore:
    if kind == "sqlite":
        return SQLiteIdempotencyStore(":memory:")
    return InMemoryIdempotencyStore()


def _commit_record(store: IdempotencyStore, key: str = "k1") -> StoredIdempotencyRecord:
    outcome = store.reserve_execution(
        org_id=ORG,
        idempotency_key=key,
        transaction_id="tx1",
        action_name="act",
        method="POST",
        path="/x",
        request_fingerprint=f"fp_{key}",
        request_payload={"a": 1},
        require_dry_run=False,
    )
    assert outcome.state == "RESERVED"
    assert store.commit_execution(
        org_id=ORG,
        idempotency_key=key,
        lease_token=outcome.lease_token,
        pre_state_snapshot={"prev": None},
        status_code=200,
        response_body={"ok": True},
    )
    rec = store.get(key, org_id=ORG)
    assert rec is not None
    return rec


@pytest.mark.parametrize("kind", ["sqlite", "inmemory"])
def test_actor_claims_persisted_on_commit(kind: str) -> None:
    store = _make_store(kind)
    outcome = store.reserve_execution(
        org_id=ORG,
        idempotency_key="k2",
        transaction_id=None,
        action_name="act",
        method="POST",
        path="/x",
        request_fingerprint="fp_k2",
        request_payload={},
        require_dry_run=False,
    )
    assert store.commit_execution(
        org_id=ORG,
        idempotency_key="k2",
        lease_token=outcome.lease_token,
        pre_state_snapshot={},
        status_code=200,
        response_body={},
        actor_sub="agent_9",
        actor_act="delegated_bot",
    )
    rec = store.get("k2", org_id=ORG)
    assert rec is not None
    assert rec.actor_sub == "agent_9"
    assert rec.actor_act == "delegated_bot"


@pytest.mark.parametrize("kind", ["sqlite", "inmemory"])
def test_rollback_claim_fencing_and_finalize(kind: str) -> None:
    store = _make_store(kind)
    _commit_record(store, "rk1")
    _commit_record(store, "rk2")

    claimed_a = store.claim_rollback_batch(
        org_id=ORG,
        idempotency_keys=["rk1", "rk2"],
        fencing_token="tok_a",
        ttl_seconds=60.0,
    )
    assert sorted(claimed_a) == ["rk1", "rk2"]

    # A different live fencing token cannot claim the same records.
    claimed_b = store.claim_rollback_batch(
        org_id=ORG,
        idempotency_keys=["rk1", "rk2"],
        fencing_token="tok_b",
        ttl_seconds=60.0,
    )
    assert claimed_b == []

    # Wrong token cannot finalize.
    assert not store.finalize_rollback_claim(
        org_id=ORG, idempotency_key="rk1", fencing_token="tok_b"
    )
    rec1 = store.get("rk1", org_id=ORG)
    assert rec1 is not None and rec1.rolled_back is False

    # Owner finalizes: record marked rolled back, claim cleared.
    assert store.finalize_rollback_claim(org_id=ORG, idempotency_key="rk1", fencing_token="tok_a")
    rec1b = store.get("rk1", org_id=ORG)
    assert rec1b is not None and rec1b.rolled_back is True
    claimed_c = store.claim_rollback_batch(
        org_id=ORG,
        idempotency_keys=["rk2"],
        fencing_token="tok_c",
        ttl_seconds=60.0,
    )
    assert claimed_c == []  # rk2 still held by tok_a


@pytest.mark.parametrize("kind", ["sqlite", "inmemory"])
def test_stale_claim_recovery_and_release(kind: str) -> None:
    store = _make_store(kind)
    _commit_record(store, "sk1")

    # Zero-TTL claim is immediately stale → another token may claim.
    first = store.claim_rollback_batch(
        org_id=ORG, idempotency_keys=["sk1"], fencing_token="tok_old", ttl_seconds=0.0
    )
    assert first == ["sk1"]
    second = store.claim_rollback_batch(
        org_id=ORG, idempotency_keys=["sk1"], fencing_token="tok_new", ttl_seconds=60.0
    )
    assert second == ["sk1"]

    # Release clears the claim without marking the record rolled back.
    released = store.release_rollback_claims(
        org_id=ORG, idempotency_keys=["sk1"], fencing_token="tok_new"
    )
    assert released == 1
    rec = store.get("sk1", org_id=ORG)
    assert rec is not None and rec.rolled_back is False
    third = store.claim_rollback_batch(
        org_id=ORG, idempotency_keys=["sk1"], fencing_token="tok_third", ttl_seconds=60.0
    )
    assert third == ["sk1"]


class ChargeBody(BaseModel):
    amount: int


def _build_app() -> FastAPI:
    app = FastAPI()

    @app.post("/charge")
    @agent_action(
        name="create_charge",
        description="Create a charge with rollback support.",
        snapshot_fn=lambda payload: {"prev": None},
        rollback_fn=lambda payload, snap, resp: {"restored": True},
    )
    async def create_charge(body: ChargeBody) -> dict[str, Any]:
        return {"charge_id": "ch_1", "amount": body.amount}

    return app


def test_delegation_policy_denies_closed() -> None:
    app = _build_app()
    AgentNativeSDK(
        app,
        api_keys={"key_admin": ORG},
        delegation_policy=lambda claims, spec: claims.get("sub") == "agent_primary",
    )
    client = TestClient(app)
    denied = client.post(
        "/charge",
        json={"amount": 5},
        headers={"X-API-Key": "key_admin", "Idempotency-Key": "d1"},
    )
    assert denied.status_code == 403
    assert denied.json()["error_code"] == "DELEGATION_DENIED"

    app2 = _build_app()
    AgentNativeSDK(app2, api_keys={"key_admin": ORG}, delegation_policy=lambda c, s: True)
    allowed = TestClient(app2).post(
        "/charge",
        json={"amount": 5},
        headers={"X-API-Key": "key_admin", "Idempotency-Key": "d2"},
    )
    assert allowed.status_code == 200


def test_delegation_policy_exception_denies() -> None:
    app = _build_app()

    def boom(claims: dict[str, Any], spec: Any) -> bool:
        raise RuntimeError("policy exploded")

    AgentNativeSDK(app, api_keys={"key_admin": ORG}, delegation_policy=boom)
    resp = TestClient(app).post(
        "/charge",
        json={"amount": 5},
        headers={"X-API-Key": "key_admin", "Idempotency-Key": "d3"},
    )
    assert resp.status_code == 403


def test_jwt_actor_claims_stored_on_record() -> None:
    app = _build_app()
    sdk = AgentNativeSDK(app, jwt_verifier=_verifier())
    token = _jwt(act={"sub": "delegated_bot"})
    resp = TestClient(app).post(
        "/charge",
        json={"amount": 7},
        headers={
            "Authorization": f"Bearer {token}",
            "Idempotency-Key": "j1",
        },
    )
    assert resp.status_code == 200
    rec = sdk.store.get("j1", org_id=ORG)
    assert rec is not None
    assert rec.actor_sub == "agent_primary"
    assert rec.actor_act == "delegated_bot"
