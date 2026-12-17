"""Approval ledger (spec §4.4) — derivation over ingest_events + endpoint auth."""

from __future__ import annotations

import time

from conftest import auth, batch, event, mint_key


def _approval(
    uuid: str,
    *,
    fingerprint: str,
    expires_at: float,
    org_id: str = "org-a",
    cluster_id: str = "prod-1",
) -> dict[str, object]:
    e = event(uuid, org_id=org_id, cluster_id=cluster_id, kind="approval.granted", record_seq=None)
    e["payload"] = {
        "request_fingerprint": fingerprint,
        "expires_at": expires_at,
        "action_name": "refund_charge",
        "method": "POST",
        "path": "/charges/c_1/refund",
        "actor_sub": "agent-7",
    }
    return e


def _consumed_record(uuid: str, *, fingerprint: str, org_id: str = "org-a") -> dict[str, object]:
    e = event(uuid, org_id=org_id, kind="record.committed", record_seq=1)
    e["payload"] = {"action_name": "refund_charge", "request_fingerprint": fingerprint}
    return e


def _seed(client, secret: str, events: list[dict[str, object]]) -> None:  # type: ignore[no-untyped-def]
    r = client.post("/v1/ingest/events", json=batch(events), headers=auth(secret))
    assert r.status_code == 200, r.text


def test_approvals_pending_and_ttl(plane) -> None:  # type: ignore[no-untyped-def]
    client, _ = plane
    secret = mint_key(client)
    soon = time.time() + 60.0
    later = time.time() + 600.0
    _seed(client, secret, [
        _approval("a-later", fingerprint="fp-later", expires_at=later),
        _approval("a-soon", fingerprint="fp-soon", expires_at=soon),
    ])
    r = client.get("/v1/approvals", headers=auth(secret))
    assert r.status_code == 200, r.text
    rows = r.json()["approvals"]
    assert len(rows) == 2
    # expiry-ordered — soonest-decaying first
    assert [r["request_fingerprint"] for r in rows] == ["fp-soon", "fp-later"]
    assert all(r["state"] == "pending" for r in rows)
    assert rows[0]["ttl_remaining_seconds"] <= 60.0
    assert rows[0]["action_name"] == "refund_charge"
    assert rows[0]["method"] == "POST" and rows[0]["path"] == "/charges/c_1/refund"
    assert rows[0]["actor_sub"] == "agent-7"
    assert rows[0]["consumed_at"] is None


def test_approvals_consumed_via_fingerprint(plane) -> None:  # type: ignore[no-untyped-def]
    client, _ = plane
    secret = mint_key(client)
    fp = "fp-used"
    _seed(client, secret, [
        _approval("a-grant", fingerprint=fp, expires_at=time.time() + 300.0),
        _consumed_record("r-commit", fingerprint=fp),
    ])
    rows = client.get("/v1/approvals", headers=auth(secret)).json()["approvals"]
    assert len(rows) == 1
    assert rows[0]["state"] == "consumed"
    assert rows[0]["consumed_at"] is not None


def test_approvals_expired_when_unconsumed(plane) -> None:  # type: ignore[no-untyped-def]
    client, _ = plane
    secret = mint_key(client)
    _seed(client, secret, [
        _approval("a-old", fingerprint="fp-lapsed", expires_at=time.time() - 30.0),
    ])
    rows = client.get("/v1/approvals", headers=auth(secret)).json()["approvals"]
    assert rows[0]["state"] == "expired"
    assert rows[0]["ttl_remaining_seconds"] == 0.0


def test_approvals_consumed_beats_expired(plane) -> None:  # type: ignore[no-untyped-def]
    """A grant used inside its TTL reports consumed even when viewed after
    expiry — consumption is a historical fact."""
    client, _ = plane
    secret = mint_key(client)
    fp = "fp-used-then-lapsed"
    _seed(client, secret, [
        _approval("a-grant", fingerprint=fp, expires_at=time.time() - 10.0),
        _consumed_record("r-commit", fingerprint=fp),
    ])
    rows = client.get("/v1/approvals", headers=auth(secret)).json()["approvals"]
    assert rows[0]["state"] == "consumed"
    assert rows[0]["consumed_at"] is not None


def test_approvals_state_filter(plane) -> None:  # type: ignore[no-untyped-def]
    client, _ = plane
    secret = mint_key(client)
    fp = "fp-mixed"
    _seed(client, secret, [
        _approval("a-pend", fingerprint="fp-pend", expires_at=time.time() + 300.0),
        _approval("a-exp", fingerprint="fp-exp", expires_at=time.time() - 30.0),
        _approval("a-cons", fingerprint=fp, expires_at=time.time() + 300.0),
        _consumed_record("r-c", fingerprint=fp),
    ])
    pending = client.get("/v1/approvals?state=pending", headers=auth(secret)).json()["approvals"]
    assert {r["request_fingerprint"] for r in pending} == {"fp-pend"}
    consumed = client.get("/v1/approvals?state=consumed", headers=auth(secret)).json()["approvals"]
    assert {r["request_fingerprint"] for r in consumed} == {fp}
    expired = client.get("/v1/approvals?state=expired", headers=auth(secret)).json()["approvals"]
    assert {r["request_fingerprint"] for r in expired} == {"fp-exp"}
    bad = client.get("/v1/approvals?state=bogus", headers=auth(secret))
    assert bad.status_code == 422


def test_approvals_org_pinning(plane) -> None:  # type: ignore[no-untyped-def]
    client, _ = plane
    sa = mint_key(client, org_id="org-a")
    sb = mint_key(client, org_id="org-b")
    _seed(client, sa, [_approval("a-1", fingerprint="fp-a", expires_at=time.time() + 300.0)])
    # org-b key sees none of org-a's grants
    rows = client.get("/v1/approvals", headers=auth(sb)).json()["approvals"]
    assert rows == []
    # org-b key asking for org-a explicitly → 403
    r = client.get("/v1/approvals?org_id=org-a", headers=auth(sb))
    assert r.status_code == 403
    assert r.json()["error_code"] == "ORG_SCOPE_MISMATCH"


def test_approvals_requires_auth(plane) -> None:  # type: ignore[no-untyped-def]
    client, _ = plane
    r = client.get("/v1/approvals")
    assert r.status_code == 401


def test_approvals_session_wide_read(plane) -> None:  # type: ignore[no-untyped-def]
    """Operator sessions see the tenant-wide queue; keys are org-pinned."""
    client, _ = plane
    sa = mint_key(client, org_id="org-a")
    sb = mint_key(client, org_id="org-b")
    exp = time.time() + 300.0
    _seed(client, sa, [_approval("a-1", fingerprint="fp-a", expires_at=exp)])
    _seed(client, sb, [_approval("b-1", fingerprint="fp-b", org_id="org-b", expires_at=exp)])
    # bootstrap an owner → rotate → live session cookie (cookie-carried)
    boot = client.post(
        "/v1/auth/bootstrap",
        json={"email": "own@acme.dev"},
        headers={"X-Admin-Token": "test-bootstrap-token"},
    )
    assert boot.status_code == 200, boot.text
    rot = client.post(
        "/v1/auth/rotate", json={"secret": boot.json()["secret"]}
    )
    assert rot.status_code == 200, rot.text
    rows = client.get("/v1/approvals").json()["approvals"]
    assert {r["org_id"] for r in rows} == {"org-a", "org-b"}
    # session narrowing via ?org_id
    only_a = client.get("/v1/approvals?org_id=org-a").json()["approvals"]
    assert {r["request_fingerprint"] for r in only_a} == {"fp-a"}
