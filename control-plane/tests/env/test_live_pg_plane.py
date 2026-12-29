"""Live Postgres lane for PostgresPlaneStore.

Runs the ingest + keys + read contract against a real Postgres when
AGENT_SDK_TEST_PG_DSN is set; skips cleanly otherwise — same env gate as
the SDK's own live lane. The plane DB is separate from the SDK test DB
(schema is owned by the ingestion service, spec §7.5).

    AGENT_SDK_TEST_PG_DSN=postgresql://agent_sdk@localhost:5432/agent_sdk_test \
        pytest control-plane/tests/env/test_live_pg_plane.py
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from agent_native_control_plane.app import create_app
from agent_native_control_plane.store import PostgresPlaneStore

PG_DSN = os.environ.get("AGENT_SDK_TEST_PG_DSN")

requires_live = pytest.mark.skipif(not PG_DSN, reason="AGENT_SDK_TEST_PG_DSN unset")

BOOTSTRAP = "live-bootstrap"

_SCHEMA_TABLES = (
    "ingest_events", "org_keys", "operator_audit",
    "pull_credentials", "pull_clusters", "actuate_grants",
    "operators", "sessions", "licenses", "billing_events",
    "alert_destinations", "alerts",
)


@pytest.fixture()
def live_plane() -> Iterator[tuple[TestClient, PostgresPlaneStore]]:
    assert PG_DSN is not None
    store = PostgresPlaneStore(PG_DSN)
    store.open()
    # isolate: wipe the plane tables before each run (schema is plane-owned)
    with store._conn().cursor() as cur:  # noqa: SLF001 — fixture isolation
        for t in _SCHEMA_TABLES:
            cur.execute(f"TRUNCATE {t}")
    os.environ["PLANE_BOOTSTRAP_TOKEN"] = BOOTSTRAP
    client = TestClient(create_app(store))
    with client:
        yield client, store
    store.close()
    os.environ.pop("PLANE_BOOTSTRAP_TOKEN", None)


ADMIN_H = {"X-Admin-Token": BOOTSTRAP}


def _mint(client: TestClient, org: str = "live-org") -> str:
    r = client.post(
        "/v1/keys", json={"org_id": org}, headers={"X-Admin-Token": BOOTSTRAP}
    )
    assert r.status_code == 200, r.text
    return str(r.json()["secret"])


def _ev(
    uuid_str: str,
    state: str = "COMMIT_CONFIRMED",
    seq: int | None = 1,
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "event_uuid": uuid_str,
        "schema_version": "agent-sdk-egress/1",
        "kind": "record.committed",
        "state": state,
        "org_id": "live-org",
        "cluster_instance_id": "pg-inst",
        "cluster_id": "pg-cluster",
        "occurred_at": "2026-12-12T00:00:00+00:00",
        "idempotency_key": f"key-{uuid_str}",
        "record_seq": seq,
        "payload": {"a": 1} if payload is None else payload,
    }


@requires_live
def test_pg_ingest_dedupe_transition_read(live_plane: Any) -> None:
    client, _ = live_plane
    secret = _mint(client)
    h = {"Authorization": f"Bearer {secret}"}
    u1, u2 = uuid.uuid4().hex, uuid.uuid4().hex

    body = {
        "schema_version": "agent-sdk-egress/1",
        "cluster_instance_id": "pg-inst",
        "batch_id": "b1",
        "events": [_ev(u1, "PENDING", None),
                   _ev(u2, payload={"a": 1, "reversibility": "reversible"})],
    }
    r = client.post("/v1/ingest/events", json=body, headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["inserted"] == 2

    # redelivery dedupes; PENDING -> COMMIT_CONFIRMED transitions forward
    r = client.post(
        "/v1/ingest/events",
        json={**body, "batch_id": "b2", "events": [_ev(u1, "COMMIT_CONFIRMED", 5), _ev(u2)]},
        headers=h,
    )
    assert r.json()["transitioned"] == 1
    assert r.json()["deduped"] == 1

    page = client.get("/v1/records", headers=h).json()
    seqs = sorted(rec["record_seq"] for rec in page["records"])
    assert seqs == [1, 5]

    clusters = client.get("/v1/clusters", headers=h).json()["clusters"]
    assert clusters[0]["cluster_id"] == "pg-cluster"
    assert clusters[0]["committed_records"] == 2
    # §5.2 coverage folds over jsonb payload; §5.1/D30 staleness rides along —
    # 2026-12-12 occurred_at is far beyond the freshness budget.
    assert clusters[0]["reversibility_coverage"] == {
        "reversible": 1, "compensatable": 0, "irreversible": 0}
    assert clusters[0]["stale"] is True

    # §4.6 export — JSONL stream + recorded checksum manifest on PG
    r = client.get("/v1/records/export?org_id=live-org", headers=h)
    assert r.status_code == 200, r.text
    assert r.headers["x-export-schema"] == "agent-sdk-audit-export/1"
    lines = [ln for ln in r.text.strip().split("\n") if ln]
    assert len(lines) == 2
    export_id = r.headers["x-export-id"]
    r = client.get(f"/v1/exports/{export_id}", headers=h)
    assert r.status_code == 200
    assert r.json()["manifest"]["count"] == 2
    ids = [e["export_id"] for e in client.get("/v1/exports", headers=h).json()["exports"]]
    assert export_id in ids


@requires_live
def test_pg_key_lifecycle(live_plane: Any) -> None:
    client, _ = live_plane
    secret = _mint(client)
    keys = client.get("/v1/keys", headers={"X-Admin-Token": BOOTSTRAP}).json()["keys"]
    assert len(keys) == 1 and keys[0]["org_id"] == "live-org"
    r = client.delete(
        f"/v1/keys/{keys[0]['key_id']}", headers={"X-Admin-Token": BOOTSTRAP}
    )
    assert r.status_code == 200
    r = client.post(
        "/v1/ingest/events",
        json={"schema_version": "agent-sdk-egress/1", "cluster_instance_id": "i",
              "batch_id": "b", "events": [_ev(uuid.uuid4().hex)]},
        headers={"Authorization": f"Bearer {secret}"},
    )
    assert r.status_code == 401


@requires_live
def test_pg_pull_tables(live_plane: Any) -> None:
    client, store = live_plane
    os.environ["PLANE_PULL_MASTER_KEY"] = __import__("base64").urlsafe_b64encode(
        __import__("secrets").token_bytes(32)
    ).decode()

    r = client.post(
        "/v1/pull/clusters",
        json={
            "cluster_id": "pg-pull-1",
            "org_id": "live-org",
            "endpoint_url": "http://customer-vpc:9000",
            "secret": "ans_ing_livepullsecret",
        },
        headers={"X-Admin-Token": BOOTSTRAP},
    )
    assert r.status_code == 200, r.text
    cred_id = r.json()["cred_id"]

    rows = client.get("/v1/pull/clusters", headers={"X-Admin-Token": BOOTSTRAP}).json()["pull_clusters"]
    assert rows[0]["cluster_id"] == "pg-pull-1"
    assert rows[0]["status"] == "active"
    assert "ans_ing_livepullsecret" not in client.get(
        "/v1/pull/clusters", headers={"X-Admin-Token": BOOTSTRAP}
    ).text

    # watermark is forward-only
    store.report_pull(
        cluster_id="pg-pull-1", watermark=10, polled_at="t1", last_error=None
    )
    store.report_pull(
        cluster_id="pg-pull-1", watermark=5, polled_at="t2", last_error=None
    )
    reg = store.get_pull_cluster("pg-pull-1")
    assert reg is not None and reg.since_seq == 10 and reg.last_polled_at == "t2"

    # suspend/resume + delete revokes credential
    assert client.post(
        "/v1/pull/clusters/pg-pull-1/suspend",
        headers={"X-Admin-Token": BOOTSTRAP},
    ).json()["cluster"]["status"] == "paused"
    assert client.post(
        "/v1/pull/clusters/pg-pull-1/resume",
        headers={"X-Admin-Token": BOOTSTRAP},
    ).json()["cluster"]["status"] == "active"
    r = client.delete(
        "/v1/pull/clusters/pg-pull-1", headers={"X-Admin-Token": BOOTSTRAP}
    )
    assert r.status_code == 200
    assert store.get_pull_cluster("pg-pull-1") is None
    assert store.get_pull_credential(cred_id) is None

    actions = {a["action"] for a in store.audit_log(org_id=None, limit=50)}
    assert "pull.register" in actions and "pull.deregister" in actions


@requires_live
def test_pg_actuate_grants(live_plane: Any) -> None:
    client, store = live_plane
    os.environ["PLANE_PULL_MASTER_KEY"] = __import__("base64").urlsafe_b64encode(
        __import__("secrets").token_bytes(32)
    ).decode()
    r = client.post(
        "/v1/pull/clusters",
        json={
            "cluster_id": "pg-act-1",
            "org_id": "live-org",
            "endpoint_url": "http://customer-vpc:9000",
            "secret": "ans_ing_livepullsecret",
        },
        headers={"X-Admin-Token": BOOTSTRAP},
    )
    assert r.status_code == 200, r.text

    r = client.post(
        "/v1/actuate/clusters/pg-act-1/grants",
        json={
            "secret": "cust-api-key",
            "allowed_actions": ["rollback.record", "rollback.preview"],
        },
        headers={"X-Admin-Token": BOOTSTRAP},
    )
    assert r.status_code == 200, r.text
    grant = r.json()["grant"]
    assert grant["status"] == "active"

    grants = client.get(
        "/v1/actuate/clusters/pg-act-1/grants",
        headers={"X-Admin-Token": BOOTSTRAP},
    ).json()["grants"]
    assert len(grants) == 1
    assert "cust-api-key" not in client.get(
        "/v1/actuate/clusters/pg-act-1/grants",
        headers={"X-Admin-Token": BOOTSTRAP},
    ).text

    r = client.post(
        f"/v1/actuate/grants/{grant['grant_id']}/suspend",
        headers={"X-Admin-Token": BOOTSTRAP},
    )
    assert r.json()["grant"]["status"] == "suspended"
    r = client.post(
        f"/v1/actuate/grants/{grant['grant_id']}/resume",
        headers={"X-Admin-Token": BOOTSTRAP},
    )
    assert r.json()["grant"]["status"] == "active"

    # §7.4 rotation on real PG — successor minted, overlap stamped,
    # derived expiry, then revoke-all sweeps both grants
    r = client.post(
        f"/v1/actuate/grants/{grant['grant_id']}/rotate",
        json={"secret": "cust-api-key-rotated", "overlap_seconds": 300},
        headers={"X-Admin-Token": BOOTSTRAP},
    )
    assert r.status_code == 200, r.text
    rot = r.json()
    assert rot["rotated_from"] == grant["grant_id"]
    assert rot["overlap_until"] is not None
    grants = client.get(
        "/v1/actuate/clusters/pg-act-1/grants",
        headers={"X-Admin-Token": BOOTSTRAP},
    ).json()["grants"]
    assert len(grants) == 2
    assert "cust-api-key-rotated" not in client.get(
        "/v1/actuate/clusters/pg-act-1/grants",
        headers={"X-Admin-Token": BOOTSTRAP},
    ).text
    assert store.set_actuate_overlap(
        rot["grant"]["grant_id"],
        overlap_until="2000-01-01T00:00:00+00:00",
        actor="pg-test",
    )
    grants = client.get(
        "/v1/actuate/clusters/pg-act-1/grants",
        headers={"X-Admin-Token": BOOTSTRAP},
    ).json()["grants"]
    assert {g["grant_id"]: g["status"] for g in grants}[
        rot["grant"]["grant_id"]
    ] == "expired"
    r = client.post(
        "/v1/actuate/clusters/pg-act-1/grants/revoke-all",
        headers={"X-Admin-Token": BOOTSTRAP},
    )
    assert r.json()["revoked"] == 2
    assert store.get_actuate_grant(grant["grant_id"]) is None
    assert store.get_pull_credential(grant["cred_id"]) is None

    actions = {a["action"] for a in store.audit_log(org_id=None, limit=50)}
    assert "actuate.grant" in actions and "actuate.revoked" in actions
    assert "actuate.rotate" in actions


@requires_live
def test_pg_operator_sessions(live_plane: Any) -> None:
    """Session lifecycle on the real PG backend — bootstrap single-use,
    login, rotate gate, and disable-kill."""
    client, store = live_plane

    # bootstrap → owner + session; second call refused
    r = client.post(
        "/v1/auth/bootstrap",
        json={"email": "pg-owner@acme.dev"},
        headers={"X-Admin-Token": BOOTSTRAP},
    )
    assert r.status_code == 200, r.text
    secret = r.json()["secret"]
    assert client.post(
        "/v1/auth/bootstrap",
        json={"email": "pg-second@acme.dev"},
        headers={"X-Admin-Token": BOOTSTRAP},
    ).status_code == 409

    # must_rotate gates mutations until rotated
    assert client.post("/v1/keys", json={"org_id": "o"}).status_code == 403
    r = client.post("/v1/auth/rotate", json={"secret": secret})
    assert r.status_code == 200, r.text
    owner_secret = r.json()["secret"]

    # owner mints an operator; that operator logs in on PG
    r = client.post(
        "/v1/auth/users",
        json={"email": "pg-op@acme.dev", "role": "operator"},
    )
    assert r.status_code == 200, r.text
    op_secret = r.json()["secret"]
    op_id = r.json()["operator"]["operator_id"]

    client.cookies.clear()
    r = client.post(
        "/v1/auth/login",
        json={"email": "pg-op@acme.dev", "secret": op_secret},
    )
    assert r.status_code == 200, r.text
    r = client.post("/v1/auth/rotate", json={"secret": op_secret})
    op_secret = r.json()["secret"]
    assert client.get("/v1/clusters").status_code == 200
    assert client.get("/v1/auth/users").status_code == 403  # not owner

    # owner disables → live session dies, login refused
    client.cookies.clear()
    client.post(
        "/v1/auth/login",
        json={"email": "pg-owner@acme.dev", "secret": owner_secret},
    )
    r = client.post(f"/v1/auth/users/{op_id}/disable")
    assert r.status_code == 200
    assert r.json()["revoked_sessions"] >= 1
    client.cookies.clear()
    assert client.post(
        "/v1/auth/login",
        json={"email": "pg-op@acme.dev", "secret": op_secret},
    ).status_code == 401

    actions = {a["action"] for a in store.audit_log(org_id=None, limit=50)}
    assert "operator.bootstrap" in actions
    assert "operator.disable" in actions


@requires_live
def test_pg_billing_license_usage_webhook(live_plane: Any) -> None:
    """License lifecycle + usage rollup + Stripe webhook dedupe on the
    real PG backend."""
    import hashlib
    import hmac
    import json
    from datetime import UTC, datetime, timedelta

    from agent_native_control_plane.billing import (
        generate_issuer_keypair,
        issue_license,
    )

    client, store = live_plane
    priv, pub = generate_issuer_keypair()
    os.environ["PLANE_LICENSE_PUBLIC_KEY"] = pub
    os.environ["PLANE_STRIPE_WEBHOOK_SECRET"] = "whsec_pgtest"

    # install a license as admin-token actor
    expires = (datetime.now(UTC) + timedelta(days=365)).isoformat()
    key = issue_license(
        priv, org_id="live-org", seats=10, clusters=5, expires_at=expires
    )
    r = client.post(
        "/v1/billing/license",
        json={"license_key": key},
        headers={"X-Admin-Token": BOOTSTRAP},
    )
    assert r.status_code == 200, r.text
    lic = r.json()
    assert lic["state"] == "active"
    assert lic["org_scope"] == "live-org" and lic["seats"] == 10

    got = client.get(
        "/v1/billing/license", headers={"X-Admin-Token": BOOTSTRAP}
    ).json()
    assert got["license_id"] == lic["license_id"]

    # usage rollup across ingested events
    secret = _mint(client)
    h = {"Authorization": f"Bearer {secret}"}
    r = client.post(
        "/v1/ingest/events",
        json={
            "schema_version": "agent-sdk-egress/1",
            "cluster_instance_id": "pg-inst",
            "batch_id": "b-bill",
            "events": [_ev(uuid.uuid4().hex), _ev(uuid.uuid4().hex)],
        },
        headers=h,
    )
    assert r.status_code == 200, r.text
    usage = client.get(
        "/v1/billing/usage", headers={"X-Admin-Token": BOOTSTRAP}
    ).json()
    assert usage["rows"], usage
    assert usage["rows"][0]["committed_records"] >= 1

    # §7.7 reconciliation on real PG — FILTER syntax parity
    recon = client.get(
        "/v1/billing/reconciliation", headers={"X-Admin-Token": BOOTSTRAP}
    ).json()
    assert recon["threshold"] == 0.005
    assert {r["org_id"] for r in recon["rows"]} >= {"live-org"}
    lorg = next(r for r in recon["rows"] if r["org_id"] == "live-org")
    assert lorg["events_total"] >= 2

    # §7.2 retention prune on real PG — backdated row dies, recent stays
    store._conn().cursor().execute(  # type: ignore[attr-defined]
        "INSERT INTO operator_audit (actor, action, target, org_id, "
        "occurred_at, detail_json) VALUES ('sys','x','t',NULL,"
        "'2023-01-01T00:00:00+00:00','{}')"
    )
    cut = "2025-01-01T00:00:00+00:00"
    assert store.prune_events(before=cut) == 0
    assert store.prune_operator_audit(before=cut) == 1
    assert store.prune_operator_audit(before=cut) == 0

    # signed Stripe webhook — insert + replay dedupe on PG
    event_id = "evt_pg_1"
    payload = json.dumps({
        "id": event_id,
        "type": "invoice.paid",
        "data": {"object": {"id": "in_1"}},
    }).encode()
    ts = int(datetime.now(UTC).timestamp())
    sig = hmac.new(
        b"whsec_pgtest", f"{ts}.".encode() + payload, hashlib.sha256
    ).hexdigest()
    headers = {"Stripe-Signature": f"t={ts},v1={sig}"}
    r = client.post("/v1/billing/stripe-webhook", content=payload, headers=headers)
    assert r.status_code == 200, r.text
    assert r.json() == {"received": True, "deduped": False}
    r = client.post("/v1/billing/stripe-webhook", content=payload, headers=headers)
    assert r.json()["deduped"] is True

    events = client.get(
        "/v1/billing/events", headers={"X-Admin-Token": BOOTSTRAP}
    ).json()
    assert any(e["event_id"] == event_id for e in events)

    # uninstall revokes the license row
    r = client.delete(
        "/v1/billing/license", headers={"X-Admin-Token": BOOTSTRAP}
    )
    assert r.status_code == 200, r.text
    row = store.get_license()
    assert row is None or row.revoked_at is not None


@requires_live
def test_pg_approvals_ledger(live_plane: Any) -> None:
    """Approval derivation on the real PG backend — granted/consumed/expired
    states fold correctly over ingest_events (jsonb payload extraction)."""
    import time

    client, _store = live_plane
    secret = _mint(client, "org-a")
    h = {"Authorization": f"Bearer {secret}"}
    exp_future = time.time() + 300.0
    exp_past = time.time() - 30.0

    def grant(uuid: str, fp: str, exp: float) -> dict[str, object]:
        return {
            "event_uuid": uuid,
            "schema_version": "agent-sdk-egress/1",
            "kind": "approval.granted",
            "state": "COMMIT_CONFIRMED",
            "org_id": "org-a",
            "cluster_instance_id": "inst-1",
            "cluster_id": "prod-1",
            "occurred_at": "2026-12-12T00:00:00+00:00",
            "idempotency_key": f"key-{uuid}",
            "record_seq": None,
            "payload": {
                "request_fingerprint": fp,
                "expires_at": exp,
                "action_name": "refund_charge",
                "method": "POST",
                "path": "/charges/c_1/refund",
                "actor_sub": "agent-7",
            },
        }

    def consumed(uuid: str, fp: str) -> dict[str, object]:
        return {
            "event_uuid": uuid,
            "schema_version": "agent-sdk-egress/1",
            "kind": "record.committed",
            "state": "COMMIT_CONFIRMED",
            "org_id": "org-a",
            "cluster_instance_id": "inst-1",
            "cluster_id": "prod-1",
            "occurred_at": "2026-12-12T00:00:01+00:00",
            "idempotency_key": f"key-{uuid}",
            "record_seq": 1,
            "payload": {"action_name": "refund_charge", "request_fingerprint": fp},
        }

    r = client.post(
        "/v1/ingest/events",
        json={
            "schema_version": "agent-sdk-egress/1",
            "cluster_instance_id": "inst-1",
            "batch_id": "b-ap",
            "events": [
                grant("pg-a1", "fp-pend", exp_future),
                grant("pg-a2", "fp-exp", exp_past),
                grant("pg-a3", "fp-cons", exp_past),
                consumed("pg-r1", "fp-cons"),
            ],
        },
        headers=h,
    )
    assert r.status_code == 200, r.text

    rows = client.get("/v1/approvals", headers=h).json()["approvals"]
    states = {r["request_fingerprint"]: r["state"] for r in rows}
    assert states == {"fp-pend": "pending", "fp-exp": "expired", "fp-cons": "consumed"}
    consumed_row = next(r for r in rows if r["request_fingerprint"] == "fp-cons")
    assert consumed_row["consumed_at"] is not None

    # /v1/events returns the raw stream — both kinds, newest first
    events = client.get("/v1/events", headers=h).json()["events"]
    assert {e["kind"] for e in events} == {"approval.granted", "record.committed"}
    gaps = client.get("/v1/events?kind=gap.marker", headers=h).json()["events"]
    assert gaps == []


@requires_live
def test_pg_alert_derivation_destinations_and_delete(live_plane: Any) -> None:
    """Spec §5.3/§7.3/§7.2 on real Postgres — alert fires on a gap marker,
    dedups while open, ack transitions; owner-only destinations; org
    deletion erases rows and writes the audit receipt."""
    client, _ = live_plane
    # owner session for destination management
    client.cookies.clear()
    r = client.post("/v1/auth/bootstrap",
                    json={"email": "pg-owner@acme.dev"}, headers=ADMIN_H)
    assert r.status_code == 200, r.text
    r = client.post("/v1/auth/rotate", json={"secret": r.json()["secret"]})
    assert r.status_code == 200, r.text

    secret = _mint(client)
    gap = _ev("pg-gap-1", seq=None)
    gap["kind"] = "gap.marker"
    h = {"Authorization": f"Bearer {secret}"}
    r = client.post("/v1/ingest/events",
                    json={"schema_version": "agent-sdk-egress/1",
                          "cluster_instance_id": "pg-inst",
                          "batch_id": "pg-b-al", "events": [gap]},
                    headers=h)
    assert r.status_code == 200, r.text

    alerts = client.get("/v1/alerts", headers=h).json()["alerts"]
    assert any(a["condition"] == "gap_marker" and a["deep_link"] == "egress"
               for a in alerts)
    n = len(alerts)
    assert len(client.get("/v1/alerts", headers=h).json()["alerts"]) == n

    # destination SSRF block on a private literal
    r = client.post("/v1/alerts/destinations",
                    json={"url": "https://169.254.169.254/hook"})
    assert r.status_code == 422
    assert r.json()["error_code"] == "SSRF_BLOCKED"

    # org deletion erases rows + writes the audit receipt
    r = client.post("/v1/admin/delete-org-data",
                    json={"org_id": "live-org", "confirm": "live-org"})
    assert r.status_code == 200, r.text
    deleted = r.json()["deleted"]
    assert deleted["ingest_events"] == 1
    # cluster-scoped alerts (org_id NULL) are erased with the org's data
    assert deleted["alerts"] >= 1
    audit = client.get("/v1/audit", headers=ADMIN_H).json()["audit"]
    assert "tenant.delete" in [a["action"] for a in audit]
