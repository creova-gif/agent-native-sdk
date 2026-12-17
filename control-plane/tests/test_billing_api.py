"""Dual-track billing — flat license lifecycle (offline Ed25519 verify,
install/get/uninstall, grace states), metered usage, and the Stripe
webhook ingress contract (v1 signature + 300s tolerance + event dedupe).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient

from agent_native_control_plane.billing import (
    generate_issuer_keypair,
    issue_license,
)
from conftest import BOOTSTRAP, batch, event, mint_key

ADMIN = {"X-Admin-Token": BOOTSTRAP}
OWNER_EMAIL = "owner@acme.dev"

_PRIV, _PUB = generate_issuer_keypair()
_WEBHOOK_SECRET = "whsec_test_secret"


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _future(days: int = 365) -> str:
    return (datetime.now(UTC) + timedelta(days=days)).isoformat()


def _license(**over: Any) -> str:
    fields: dict[str, Any] = {
        "org_id": "*", "seats": 10, "clusters": 25, "expires_at": _future(),
    }
    fields.update(over)
    return issue_license(_PRIV, **fields)


@pytest.fixture()
def lic_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PLANE_LICENSE_PUBLIC_KEY", _PUB)
    monkeypatch.setenv("PLANE_STRIPE_WEBHOOK_SECRET", _WEBHOOK_SECRET)


def _owner_session(client: TestClient) -> None:
    client.cookies.clear()
    r = client.post("/v1/auth/bootstrap", json={"email": OWNER_EMAIL}, headers=ADMIN)
    assert r.status_code == 200, r.text
    r = client.post("/v1/auth/rotate", json={"secret": r.json()["secret"]})
    assert r.status_code == 200, r.text


def _signed(secret: str, body: bytes, *, ts: float | None = None) -> str:
    t = ts if ts is not None else datetime.now(UTC).timestamp()
    sig = hmac.new(secret.encode(), f"{int(t)}.".encode() + body, hashlib.sha256)
    return f"t={int(t)},v1={sig.hexdigest()}"


# ---------- auth boundary ----------

def test_billing_requires_auth(plane: tuple[TestClient, Any]) -> None:
    client, _store = plane
    assert client.get("/v1/billing/license").status_code == 401
    assert client.post("/v1/billing/license", json={"license_key": "x"}).status_code == 401
    assert client.get("/v1/billing/usage").status_code == 401
    assert client.get("/v1/billing/events").status_code == 401


def test_billing_wrong_admin_token(plane: tuple[TestClient, Any]) -> None:
    client, _store = plane
    r = client.get(
        "/v1/billing/license", headers={"X-Admin-Token": "wrong"}
    )
    assert r.status_code == 401


def test_billing_operator_and_auditor_denied(plane: tuple[TestClient, Any]) -> None:
    client, _store = plane
    _owner_session(client)
    secrets: dict[str, str] = {}
    for email, role in (("op@acme.dev", "operator"), ("aud@acme.dev", "auditor")):
        r = client.post("/v1/auth/users", json={"email": email, "role": role})
        assert r.status_code == 200, r.text
        secrets[email] = r.json()["secret"]
    for email, role in (("op@acme.dev", "operator"), ("aud@acme.dev", "auditor")):
        client.cookies.clear()
        secret = secrets[email]
        assert client.post("/v1/auth/login", json={"email": email, "secret": secret}).status_code == 200
        r = client.post("/v1/auth/rotate", json={"secret": secret})
        assert r.status_code == 200, r.text
        resp = client.get("/v1/billing/license")
        assert resp.status_code == 403, (role, resp.text)
        assert resp.json()["error_code"] == "INSUFFICIENT_ROLE"


# ---------- flat track ----------

def test_license_state_none(plane: tuple[TestClient, Any], lic_env: None) -> None:
    client, _store = plane
    r = client.get("/v1/billing/license", headers=ADMIN)
    assert r.status_code == 200
    assert r.json()["state"] == "none"


def test_install_without_verifier_key(plane: tuple[TestClient, Any]) -> None:
    client, _store = plane
    r = client.post("/v1/billing/license", json={"license_key": _license()}, headers=ADMIN)
    assert r.status_code == 503, r.text
    assert r.json()["error_code"] == "LICENSE_VERIFICATION_UNAVAILABLE"


def test_install_rejects_malformed(plane: tuple[TestClient, Any], lic_env: None) -> None:
    client, _store = plane
    for key in ("not-a-license", "ans_lic_bad", f"ans_lic_{_b64e(b'{}')}.{_b64e(b'x' * 64)}"):
        r = client.post("/v1/billing/license", json={"license_key": key}, headers=ADMIN)
        assert r.status_code == 422, key
        assert r.json()["error_code"] == "LICENSE_INVALID"


def test_install_rejects_wrong_signature(
    plane: tuple[TestClient, Any], lic_env: None
) -> None:
    client, _store = plane
    other_priv, _ = generate_issuer_keypair()
    key = issue_license(other_priv, seats=5, clusters=5, expires_at=_future())
    r = client.post("/v1/billing/license", json={"license_key": key}, headers=ADMIN)
    assert r.status_code == 422
    assert r.json()["error_code"] == "LICENSE_INVALID"


def test_install_get_uninstall(plane: tuple[TestClient, Any], lic_env: None) -> None:
    client, store = plane
    key = _license(seats=7, clusters=3, org_id="org-a")
    r = client.post("/v1/billing/license", json={"license_key": key}, headers=ADMIN)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["state"] == "active"
    assert body["seats"] == 7 and body["clusters"] == 3
    assert body["org_scope"] == "org-a"

    # duplicate install -> 409
    r = client.post("/v1/billing/license", json={"license_key": key}, headers=ADMIN)
    assert r.status_code == 409
    assert r.json()["error_code"] == "LICENSE_ALREADY_INSTALLED"

    r = client.get("/v1/billing/license", headers=ADMIN)
    assert r.json()["state"] == "active"

    r = client.delete("/v1/billing/license", headers=ADMIN)
    assert r.status_code == 200
    assert client.get("/v1/billing/license", headers=ADMIN).json()["state"] == "none"
    assert client.delete("/v1/billing/license", headers=ADMIN).status_code == 404

    actions = {
        row["action"] for row in store.audit_log(org_id=None, limit=50)
    }
    assert "license.install" in actions
    assert "license.revoke" in actions


def test_license_grace_and_expired_states(
    plane: tuple[TestClient, Any], lic_env: None
) -> None:
    client, _store = plane
    # expired 5 days ago -> inside the 14d grace window
    grace = _license(expires_at=(datetime.now(UTC) - timedelta(days=5)).isoformat())
    r = client.post("/v1/billing/license", json={"license_key": grace}, headers=ADMIN)
    assert r.status_code == 200
    assert r.json()["state"] == "grace"
    client.delete("/v1/billing/license", headers=ADMIN)

    dead = _license(expires_at=(datetime.now(UTC) - timedelta(days=20)).isoformat())
    r = client.post("/v1/billing/license", json={"license_key": dead}, headers=ADMIN)
    assert r.status_code == 200
    assert r.json()["state"] == "expired"


def test_license_entitlement_usage(plane: tuple[TestClient, Any], lic_env: None) -> None:
    client, _store = plane
    _owner_session(client)  # one enabled operator -> 1 seat used
    # two clusters ingested -> 2 clusters used
    secret = mint_key(client)
    for i, inst in enumerate(("i-1", "i-2")):
        r = client.post(
            "/v1/ingest/events",
            json=batch([event(f"e{i}", instance=inst)], instance=inst, batch_id=f"b{i}"),
            headers={"Authorization": f"Bearer {secret}"},
        )
        assert r.status_code == 200, r.text
    r = client.get("/v1/billing/license", headers=ADMIN)
    assert r.status_code == 200
    # no license yet -> usage still computed on install
    r = client.post(
        "/v1/billing/license",
        json={"license_key": _license(seats=2, clusters=2)},
        headers=ADMIN,
    )
    body = r.json()
    assert body["seats_used"] == 1
    assert body["clusters_used"] == 2


# ---------- metered track ----------

def test_usage_counts_from_ingested_events(
    plane: tuple[TestClient, Any], lic_env: None
) -> None:
    client, _store = plane
    secret_a = mint_key(client, "org-a")
    secret_b = mint_key(client, "org-b")
    for secret, org, n in ((secret_a, "org-a", 3), (secret_b, "org-b", 1)):
        events = [
            event(f"u{org}{i}", org_id=org, instance=f"{org}-i")
            for i in range(n)
        ]
        r = client.post(
            "/v1/ingest/events",
            json=batch(events, instance=f"{org}-i", batch_id=f"ub-{org}"),
            headers={"Authorization": f"Bearer {secret}"},
        )
        assert r.status_code == 200, r.text
    r = client.get("/v1/billing/usage", headers=ADMIN)
    assert r.status_code == 200, r.text
    rows = {row["org_id"]: row for row in r.json()["rows"]}
    assert rows["org-a"]["events_total"] == 3
    assert rows["org-a"]["committed_records"] == 3
    assert rows["org-b"]["events_total"] == 1
    # a different month reports nothing — usage is period-bound
    r = client.get("/v1/billing/usage?month=2020-01", headers=ADMIN)
    assert r.json()["rows"] == []
    r = client.get("/v1/billing/usage?month=not-a-month", headers=ADMIN)
    assert r.status_code == 422
    assert r.json()["error_code"] == "USAGE_PERIOD_INVALID"


def test_stripe_webhook_unconfigured(plane: tuple[TestClient, Any]) -> None:
    client, _store = plane
    r = client.post("/v1/billing/stripe-webhook", content=b"{}")
    assert r.status_code == 503
    assert r.json()["error_code"] == "WEBHOOK_NOT_CONFIGURED"


def test_stripe_webhook_full_contract(
    plane: tuple[TestClient, Any], lic_env: None
) -> None:
    client, _store = plane
    body = json.dumps(
        {"id": "evt_1", "type": "invoice.paid", "livemode": False, "data": {}}
    ).encode()
    url = "/v1/billing/stripe-webhook"

    # missing signature parts
    assert client.post(url, content=body).status_code == 400
    # bad signature
    r = client.post(
        url, content=body,
        headers={"Stripe-Signature": "t=1,v1=deadbeef"},
    )
    assert r.status_code == 400
    assert r.json()["error_code"] in {
        "WEBHOOK_SIGNATURE_INVALID", "WEBHOOK_TIMESTAMP_STALE",
    }
    # stale timestamp
    stale = _signed(_WEBHOOK_SECRET, body, ts=datetime.now(UTC).timestamp() - 400)
    r = client.post(url, content=body, headers={"Stripe-Signature": stale})
    assert r.status_code == 400
    assert r.json()["error_code"] == "WEBHOOK_TIMESTAMP_STALE"
    # valid
    r = client.post(
        url, content=body,
        headers={"Stripe-Signature": _signed(_WEBHOOK_SECRET, body)},
    )
    assert r.status_code == 200, r.text
    assert r.json() == {"received": True, "deduped": False}
    # replay -> deduped
    r = client.post(
        url, content=body,
        headers={"Stripe-Signature": _signed(_WEBHOOK_SECRET, body)},
    )
    assert r.status_code == 200
    assert r.json()["deduped"] is True
    # event listed in history
    r = client.get("/v1/billing/events", headers=ADMIN)
    assert r.status_code == 200
    assert r.json()[0]["event_id"] == "evt_1"
    assert r.json()[0]["provider"] == "stripe"


def test_stripe_webhook_no_id(plane: tuple[TestClient, Any], lic_env: None) -> None:
    client, _store = plane
    body = json.dumps({"type": "ping"}).encode()
    r = client.post(
        "/v1/billing/stripe-webhook", content=body,
        headers={"Stripe-Signature": _signed(_WEBHOOK_SECRET, body)},
    )
    assert r.status_code == 400
    assert r.json()["error_code"] == "WEBHOOK_PAYLOAD_INVALID"
