"""Alert triage + destinations (spec §5.3 + §7.3) + danger-zone deletion."""

from __future__ import annotations

import time
from typing import Any

import pytest
from fastapi.testclient import TestClient

from agent_native_control_plane.alerts import validate_webhook_url
from conftest import BOOTSTRAP, auth, batch, event, mint_key

ADMIN = {"X-Admin-Token": BOOTSTRAP}


def _bootstrap(client: TestClient, email: str = "owner@acme.dev") -> str:
    r = client.post("/v1/auth/bootstrap", json={"email": email}, headers=ADMIN)
    assert r.status_code == 200, r.text
    return str(r.json()["secret"])


def _rotate(client: TestClient, secret: str) -> str:
    r = client.post("/v1/auth/rotate", json={"secret": secret})
    assert r.status_code == 200, r.text
    return str(r.json()["secret"])


def _owner_session(client: TestClient) -> str:
    client.cookies.clear()
    return _rotate(client, _bootstrap(client))


def _login(client: TestClient, email: str, secret: str) -> Any:
    client.cookies.clear()
    return client.post("/v1/auth/login", json={"email": email, "secret": secret})


def _seed(client: TestClient, secret: str, events: list[dict[str, object]]) -> None:
    r = client.post("/v1/ingest/events", json=batch(events), headers=auth(secret))
    assert r.status_code == 200, r.text


def test_ssrf_validator_blocks() -> None:
    assert validate_webhook_url("http://example.com/hook") is not None
    assert validate_webhook_url("https://127.0.0.1/hook") is not None
    assert validate_webhook_url("https://10.0.0.5/hook") is not None
    assert validate_webhook_url("https://localhost/hook") is not None
    assert validate_webhook_url("not-a-url") is not None


def test_ssrf_validator_allow_private(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ALLOW_PRIVATE_WEBHOOKS", "true")
    assert validate_webhook_url("https://127.0.0.1/hook") is None
    assert validate_webhook_url("http://example.com/hook") is not None


def test_destinations_owner_only_and_ssrf(plane: Any) -> None:
    client, _ = plane
    _owner_session(client)
    r = client.post("/v1/alerts/destinations",
                    json={"url": "https://127.0.0.1/hook"})
    assert r.status_code == 422
    assert r.json()["error_code"] == "SSRF_BLOCKED"
    # auditor cannot even list destinations
    r = client.post("/v1/auth/users",
                    json={"email": "aud@acme.dev", "role": "auditor"})
    assert r.status_code == 200, r.text
    aud_secret = r.json()["secret"]
    _login(client, "aud@acme.dev", aud_secret)
    r = client.get("/v1/alerts/destinations")
    assert r.status_code == 403


def test_gap_marker_alert_fires_and_dedups(plane: Any) -> None:
    client, store = plane
    _owner_session(client)
    secret = mint_key(client)
    gap = event("gap-1", kind="gap.marker", record_seq=None)
    _seed(client, secret, [gap, event("r-1")])
    r = client.get("/v1/alerts")
    assert r.status_code == 200, r.text
    alerts = r.json()["alerts"]
    conds = {a["condition"] for a in alerts}
    assert "gap_marker" in conds
    gap_alert = next(a for a in alerts if a["condition"] == "gap_marker")
    assert gap_alert["deep_link"] == "egress"
    assert gap_alert["cluster_id"] == "prod-1"
    # re-evaluating while the alert is open does not refire
    n1 = len(alerts)
    r = client.get("/v1/alerts")
    assert len(r.json()["alerts"]) == n1


def test_approval_ttl_alert(plane: Any) -> None:
    client, _ = plane
    _owner_session(client)
    secret = mint_key(client)
    ap = event("ap-1", kind="approval.granted", record_seq=None)
    ap["payload"] = {
        "request_fingerprint": "fp-ttl", "expires_at": time.time() + 60,
        "action_name": "refund", "method": "POST", "path": "/x",
        "actor_sub": "a-1",
    }
    _seed(client, secret, [ap])
    r = client.get("/v1/alerts")
    conds = {a["condition"] for a in r.json()["alerts"]}
    assert "approval_ttl" in conds


def test_ack_flow(plane: Any) -> None:
    client, _ = plane
    _owner_session(client)
    secret = mint_key(client)
    _seed(client, secret, [event("gap-1", kind="gap.marker", record_seq=None)])
    r = client.get("/v1/alerts")
    aid = r.json()["alerts"][0]["alert_id"]
    r = client.post(f"/v1/alerts/{aid}/ack", headers=ADMIN)
    # ack requires admin — X-Admin-Token counts as the bootstrap actor
    assert r.status_code == 200, r.text
    r = client.get("/v1/alerts?state=open")
    assert all(a["alert_id"] != aid for a in r.json()["alerts"])
    # second ack → 404 (not open anymore)
    r = client.post(f"/v1/alerts/{aid}/ack", headers=ADMIN)
    assert r.status_code == 404


def test_delete_org_data(plane: Any) -> None:
    client, _ = plane
    _owner_session(client)
    secret = mint_key(client)
    # a gap marker fires a cluster-scoped alert (org_id NULL) — deletion
    # must erase it too, not just org-scoped rows
    _seed(client, secret, [event("r-1"),
                           event("gap-1", kind="gap.marker", record_seq=None)])
    before = client.get("/v1/alerts").json()["alerts"]
    assert any(a["condition"] == "gap_marker" for a in before)
    # confirm mismatch → 422
    r = client.post("/v1/admin/delete-org-data",
                    json={"org_id": "org-a", "confirm": "nope"})
    assert r.status_code == 422
    r = client.post("/v1/admin/delete-org-data",
                    json={"org_id": "org-a", "confirm": "org-a"})
    assert r.status_code == 200, r.text
    deleted = r.json()["deleted"]
    assert deleted["ingest_events"] == 2
    assert deleted["org_keys"] == 1
    assert deleted["alerts"] >= 1
    # the gap-marker alert row itself is gone, not just marked
    after = client.get("/v1/alerts").json()["alerts"]
    assert not any(a["condition"] == "gap_marker" and a["state"] == "open"
                   for a in after)
    # audit receipt landed
    r = client.get("/v1/audit", headers=ADMIN)
    actions = [a["action"] for a in r.json()["audit"]]
    assert "tenant.delete" in actions


def test_alerts_read_auth(plane: Any) -> None:
    client, _ = plane
    r = client.get("/v1/alerts")
    assert r.status_code == 401
    secret = mint_key(client, scopes=["ingest-read"])
    r = client.get("/v1/alerts", headers=auth(secret))
    assert r.status_code == 200


def test_billing_reconciliation_alert(plane: Any) -> None:
    """§7.7 — trailing-24h under-count >0.5% fires a billing deep-link."""
    client, _ = plane
    _owner_session(client)
    secret = mint_key(client)
    _seed(client, secret, [
        event("rc-1"), event("rc-2"),
        event("rc-gap", kind="gap.marker", record_seq=None),
        event("rc-held", state="PENDING", record_seq=None),
    ])
    r = client.get("/v1/alerts")
    assert r.status_code == 200, r.text
    alerts = r.json()["alerts"]
    recon = [a for a in alerts if a["condition"] == "billing_reconciliation"]
    assert len(recon) == 1
    assert recon[0]["org_id"] == "org-a"
    assert recon[0]["deep_link"] == "billing"
    assert "unaccounted" in recon[0]["detail"]
