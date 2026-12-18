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


# ---------- track options (spec §5.7) ----------


def test_tracks_default_pricing(plane: tuple[TestClient, Any]) -> None:
    client, _store = plane
    r = client.get("/v1/billing/tracks", headers=ADMIN)
    assert r.status_code == 200, r.text
    t = r.json()
    prices = {x["name"]: x["price_cents"] for x in t["metered_tiers"]}
    assert prices == {"starter": 14900, "growth": 29900, "scale": 49900}
    assert all(x["period"] == "month" for x in t["metered_tiers"])
    assert t["flat_bands"] == []  # unconfigured → unpriced, not invented
    assert t["trial_days"] == 14
    assert t["refund_window_days"] == 14
    assert t["benchmark_url"] is None and t["eval_report_url"] is None


def test_tracks_env_config(
    plane: tuple[TestClient, Any], monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PLANE_PRICE_METERED_STARTER_CENTS", "9900")
    monkeypatch.setenv("PLANE_PRICE_FLAT_BANDS", "1-5:59000,6-20:149000,21+:299000")
    monkeypatch.setenv("PLANE_TRIAL_DAYS", "30")
    monkeypatch.setenv("PLANE_PROOF_BENCHMARK_URL", "https://example.com/bench")
    client, _store = plane
    r = client.get("/v1/billing/tracks", headers=ADMIN)
    assert r.status_code == 200, r.text
    t = r.json()
    assert t["metered_tiers"][0]["price_cents"] == 9900
    assert [b["name"] for b in t["flat_bands"]] == [
        "1-5 clusters", "6-20 clusters", "21+ clusters"]
    assert [b["price_cents"] for b in t["flat_bands"]] == [59000, 149000, 299000]
    assert all(b["period"] == "year" for b in t["flat_bands"])
    assert t["trial_days"] == 30
    assert t["benchmark_url"] == "https://example.com/bench"


def test_tracks_malformed_bands_ignored(
    plane: tuple[TestClient, Any], monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PLANE_PRICE_FLAT_BANDS", "1-5, 6-10:nope, :0, 11+:99000")
    client, _store = plane
    r = client.get("/v1/billing/tracks", headers=ADMIN)
    assert r.status_code == 200
    assert [b["name"] for b in r.json()["flat_bands"]] == ["11+ clusters"]


def test_tracks_requires_billing_actor(plane: tuple[TestClient, Any]) -> None:
    client, _store = plane
    assert client.get("/v1/billing/tracks").status_code == 401


# ---------- dunning (spec §5.8) ----------


def _stripe_event(
    event_type: str, org_id: str, *, eid: str, created: int,
) -> dict[str, Any]:
    return {
        "id": eid,
        "type": event_type,
        "created": created,
        "livemode": False,
        "data": {"object": {"metadata": {"org_id": org_id}}},
    }


def _post_stripe(client: TestClient, event: dict[str, Any]) -> None:
    body = json.dumps(event).encode()
    r = client.post(
        "/v1/billing/stripe-webhook", content=body,
        headers={"Stripe-Signature": _signed(_WEBHOOK_SECRET, body)},
    )
    assert r.status_code == 200, r.text


def test_dunning_grace_then_paid_clears(
    plane: tuple[TestClient, Any], lic_env: None,
) -> None:
    client, _store = plane
    now = int(datetime.now(UTC).timestamp())
    _post_stripe(client, _stripe_event(
        "invoice.payment_failed", "org-a", eid="evt_f1", created=now - 3600))
    r = client.get("/v1/billing/dunning", headers=ADMIN)
    assert r.status_code == 200
    rows = r.json()
    assert len(rows) == 1 and rows[0]["org_id"] == "org-a"
    assert rows[0]["state"] == "grace"
    assert rows[0]["grace_until"] is not None
    assert rows[0]["retention_until"] is None
    # a later successful payment clears the grace
    _post_stripe(client, _stripe_event(
        "invoice.paid", "org-a", eid="evt_p1", created=now - 100))
    assert client.get("/v1/billing/dunning", headers=ADMIN).json() == []


def test_dunning_suspension_on_subscription_deleted(
    plane: tuple[TestClient, Any], lic_env: None,
) -> None:
    client, _store = plane
    now = int(datetime.now(UTC).timestamp())
    _post_stripe(client, _stripe_event(
        "customer.subscription.deleted", "org-a", eid="evt_d1",
        created=now - 100))
    rows = client.get("/v1/billing/dunning", headers=ADMIN).json()
    assert rows[0]["state"] == "suspended"
    until = datetime.fromisoformat(rows[0]["retention_until"])
    since = datetime.fromisoformat(rows[0]["since"])
    assert (until - since).days == 90


def test_dunning_grace_expiry_suspends(
    plane: tuple[TestClient, Any], lic_env: None,
) -> None:
    client, _store = plane
    now = int(datetime.now(UTC).timestamp())
    _post_stripe(client, _stripe_event(
        "invoice.payment_failed", "org-a", eid="evt_old",
        created=now - 15 * 86400))  # past the 14-day grace
    rows = client.get("/v1/billing/dunning", headers=ADMIN).json()
    assert rows[0]["state"] == "suspended"
    assert rows[0]["retention_until"] is not None


def test_dunning_scoped_by_org_metadata(
    plane: tuple[TestClient, Any], lic_env: None,
) -> None:
    client, _store = plane
    now = int(datetime.now(UTC).timestamp())
    _post_stripe(client, _stripe_event(
        "invoice.payment_failed", "org-a", eid="evt_a", created=now))
    # a Stripe event with no org metadata binds to no org
    body = json.dumps({
        "id": "evt_n", "type": "invoice.payment_failed",
        "created": now, "data": {"object": {}},
    }).encode()
    r = client.post(
        "/v1/billing/stripe-webhook", content=body,
        headers={"Stripe-Signature": _signed(_WEBHOOK_SECRET, body)},
    )
    assert r.status_code == 200
    rows = client.get("/v1/billing/dunning", headers=ADMIN).json()
    assert [x["org_id"] for x in rows] == ["org-a"]


def test_reconciliation_surfaces_under_counts(
    plane: tuple[TestClient, Any], lic_env: None
) -> None:
    """§7.7 — gap markers + pending-quarantined events are customer-
    visible reconciliation line items; flagged past the 0.5% threshold."""
    client, _store = plane
    secret_a = mint_key(client, "org-a")
    secret_b = mint_key(client, "org-b")
    r = client.post(
        "/v1/ingest/events",
        json=batch(
            [
                event("ra1", org_id="org-a", instance="a-i"),
                event("ra2", org_id="org-a", instance="a-i"),
                event("ra3", org_id="org-a", instance="a-i"),
                event("ra-gap", kind="gap.marker", record_seq=None,
                      org_id="org-a", instance="a-i"),
                event("ra-held", state="PENDING", record_seq=None,
                      org_id="org-a", instance="a-i"),
            ],
            instance="a-i", batch_id="recon-a",
        ),
        headers={"Authorization": f"Bearer {secret_a}"},
    )
    assert r.status_code == 200, r.text
    r = client.post(
        "/v1/ingest/events",
        json=batch([event("rb1", org_id="org-b", instance="b-i")],
                   instance="b-i", batch_id="recon-b"),
        headers={"Authorization": f"Bearer {secret_b}"},
    )
    assert r.status_code == 200, r.text

    r = client.get("/v1/billing/reconciliation", headers=ADMIN)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["threshold"] == 0.005
    rows = {row["org_id"]: row for row in body["rows"]}
    a = rows["org-a"]
    assert a["events_total"] == 5
    assert a["committed_records"] == 3
    assert a["gap_markers"] == 1
    assert a["pending_quarantined"] == 1
    # under=2, expected=5+1=6 -> 33% — flagged
    assert a["discrepancy_ratio"] > 0.005
    assert a["flagged"] is True
    b = rows["org-b"]
    assert b["flagged"] is False
    assert b["discrepancy_ratio"] == 0.0

    # period-bound like usage
    r = client.get("/v1/billing/reconciliation?month=2020-01", headers=ADMIN)
    assert r.json()["rows"] == []
    r = client.get("/v1/billing/reconciliation?month=bad", headers=ADMIN)
    assert r.status_code == 422


def test_reconciliation_requires_auth(plane: tuple[TestClient, Any]) -> None:
    client, _ = plane
    assert client.get("/v1/billing/reconciliation").status_code == 401
