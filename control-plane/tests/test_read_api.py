"""Read path — org scoping, cluster rollups, records paging, quarantine."""

from __future__ import annotations

import hashlib
import hmac
import json
from datetime import UTC, datetime

from fastapi.testclient import TestClient

from agent_native_control_plane.app import create_app
from agent_native_control_plane.models import IngestEvent
from agent_native_control_plane.store import SQLitePlaneStore
from conftest import auth, batch, event, mint_key


def _seed(client, secret: str, n: int = 5, *, org_id: str = "org-a", cluster_id: str = "prod-1", tag: str = "e") -> None:  # type: ignore[no-untyped-def]
    client.post(
        "/v1/ingest/events",
        json=batch([event(f"{tag}{i}", org_id=org_id, cluster_id=cluster_id, record_seq=i + 1) for i in range(n)]),
        headers=auth(secret),
    )


def test_records_paging_watermark(plane) -> None:  # type: ignore[no-untyped-def]
    client, _ = plane
    secret = mint_key(client)
    _seed(client, secret, 5)
    p1 = client.get("/v1/records?limit=2", headers=auth(secret)).json()
    assert [r["record_seq"] for r in p1["records"]] == [1, 2]
    assert p1["next_since_seq"] == 2
    p2 = client.get(f"/v1/records?since_seq={p1['next_since_seq']}&limit=2", headers=auth(secret)).json()
    assert [r["record_seq"] for r in p2["records"]] == [3, 4]


def test_records_org_scope_enforced(plane) -> None:  # type: ignore[no-untyped-def]
    client, _ = plane
    sa = mint_key(client, org_id="org-a")
    sb = mint_key(client, org_id="org-b")
    _seed(client, sa, 2, org_id="org-a")
    # org-b key reading org-a → 403
    r = client.get("/v1/records?org_id=org-a", headers=auth(sb))
    assert r.status_code == 403
    # org-b key default org → empty
    page = client.get("/v1/records", headers=auth(sb)).json()
    assert page["records"] == []


def test_clusters_rollup(plane) -> None:  # type: ignore[no-untyped-def]
    client, _ = plane
    secret = mint_key(client)
    _seed(client, secret, 3, cluster_id="prod-1")
    _seed(client, secret, 2, cluster_id="prod-2", tag="p2")
    body = client.get("/v1/clusters", headers=auth(secret)).json()
    names = {c["cluster_id"] for c in body["clusters"]}
    assert names == {"prod-1", "prod-2"}
    prod1 = next(c for c in body["clusters"] if c["cluster_id"] == "prod-1")
    assert prod1["committed_records"] == 3


def _ev_rev(uuid_: str, rev: str | None, *, cluster_id: str = "prod-1",
            occurred_at: str | None = None) -> dict[str, object]:
    e = event(uuid_, cluster_id=cluster_id)
    e["payload"] = {} if rev is None else {"reversibility": rev, "rollback_confidence": 1.0}
    if occurred_at:
        e["occurred_at"] = occurred_at
    return e


def test_clusters_reversibility_coverage_and_staleness(plane) -> None:  # type: ignore[no-untyped-def]
    """§5.2 — coverage-by-class rollup (§5.2 forbids flat %); §5.1/D30 — the
    stale flag + ingest lag ride the cluster summary so mutation affordances
    can demand a fresh-read confirm."""
    client, _ = plane
    secret = mint_key(client)
    # 4 committed records: 2 reversible, 1 compensatable, 1 predating the field
    client.post(
        "/v1/ingest/events",
        json=batch([
            _ev_rev("c1", "reversible"), _ev_rev("c2", "reversible"),
            _ev_rev("c3", "compensatable"), _ev_rev("c4", None),
        ]),
        headers=auth(secret),
    )
    # a second cluster whose last event is fresh — contrast for the stale flag
    fresh_ev = event("f1", cluster_id="fresh-1")
    fresh_ev["occurred_at"] = datetime.now(UTC).isoformat()
    client.post("/v1/ingest/events", json=batch([fresh_ev]), headers=auth(secret))

    clusters = {c["cluster_id"]: c for c in
                client.get("/v1/clusters", headers=auth(secret)).json()["clusters"]}
    cov = clusters["prod-1"]["reversibility_coverage"]
    assert cov == {"reversible": 2, "compensatable": 1, "irreversible": 0}
    # the 4th committed record predates the field — console derives unknown=1
    assert clusters["prod-1"]["committed_records"] == 4

    # seeded at 2026-12-12 — far beyond the 900s freshness budget → stale
    assert clusters["prod-1"]["stale"] is True
    assert clusters["prod-1"]["ingest_lag_seconds"] > 900
    assert clusters["fresh-1"]["stale"] is False


def test_clusters_org_isolated(plane) -> None:  # type: ignore[no-untyped-def]
    client, _ = plane
    sa = mint_key(client, org_id="org-a")
    sb = mint_key(client, org_id="org-b")
    _seed(client, sa, 2, org_id="org-a", cluster_id="a-cluster")
    _seed(client, sb, 2, org_id="org-b", cluster_id="b-cluster", tag="b")
    a = client.get("/v1/clusters", headers=auth(sa)).json()["clusters"]
    assert {c["cluster_id"] for c in a} == {"a-cluster"}


def test_orgs_view(plane) -> None:  # type: ignore[no-untyped-def]
    client, _ = plane
    sa = mint_key(client, org_id="org-a")
    mint_key(client, org_id="org-b")
    _seed(client, sa, 2, org_id="org-a")
    orgs = client.get("/v1/orgs", headers=auth(sa)).json()["orgs"]
    assert len(orgs) == 1 and orgs[0]["org_id"] == "org-a"


def test_org_contact_capture(plane) -> None:  # type: ignore[no-untyped-def]
    client, _ = plane
    sa = mint_key(client, org_id="org-a")
    sb = mint_key(client, org_id="org-b")
    _seed(client, sa, 1, org_id="org-a")

    # org key registers its own contact
    r = client.put(
        "/v1/orgs/org-a/contact",
        json={"contact_email": "oncall@org-a.dev"},
        headers=auth(sa),
    )
    assert r.status_code == 200 and r.json()["contact_email"] == "oncall@org-a.dev"

    # cross-org write denied
    denied = client.put(
        "/v1/orgs/org-b/contact",
        json={"contact_email": "x@org-b.dev"},
        headers=auth(sa),
    )
    assert denied.status_code == 403

    # malformed rejected
    bad = client.put("/v1/orgs/org-a/contact", json={"contact_email": "not-an-email"}, headers=auth(sa))
    assert bad.status_code == 422

    # contact rides the orgs view for its own org
    orgs = client.get("/v1/orgs", headers=auth(sa)).json()["orgs"]
    assert orgs[0]["contact_email"] == "oncall@org-a.dev"
    # org-b sees nothing of org-a's contact
    b_orgs = client.get("/v1/orgs", headers=auth(sb)).json()["orgs"]
    assert all(o["contact_email"] is None for o in b_orgs)

    # null clears the registration
    cleared = client.put("/v1/orgs/org-a/contact", json={"contact_email": None}, headers=auth(sa))
    assert cleared.status_code == 200
    orgs = client.get("/v1/orgs", headers=auth(sa)).json()["orgs"]
    assert orgs[0]["contact_email"] is None


def test_quarantined_pending_counted(plane) -> None:  # type: ignore[no-untyped-def]
    client, _ = plane
    secret = mint_key(client)
    client.post(
        "/v1/ingest/events",
        json=batch([event("e-old", state="PENDING", record_seq=None)]),
        headers=auth(secret),
    )
    # occurred_at is 2026-12-12 epoch-ish — far older than the 300s bound
    page = client.get("/v1/records", headers=auth(secret)).json()
    assert page["quarantined_pending"] == 1
    assert page["records"] == []


def test_gap_markers_counted(plane) -> None:  # type: ignore[no-untyped-def]
    client, _ = plane
    secret = mint_key(client)
    client.post(
        "/v1/ingest/events",
        json=batch([event("g1", kind="gap.marker", record_seq=None)]),
        headers=auth(secret),
    )
    page = client.get("/v1/records", headers=auth(secret)).json()
    assert page["gap_markers"] == 1


def test_records_cluster_filter(plane) -> None:  # type: ignore[no-untyped-def]
    """?cluster_id= narrows records server-side — the console's cluster
    drill can't page correctly over a mixed-cluster stream otherwise."""
    client, _ = plane
    secret = mint_key(client)
    _seed(client, secret, 3, cluster_id="prod-1", tag="a")
    _seed(client, secret, 3, cluster_id="prod-2", tag="b")
    page = client.get(
        "/v1/records", params={"cluster_id": "prod-2"}, headers=auth(secret)
    ).json()
    assert len(page["records"]) == 3
    assert all(r["cluster_id"] == "prod-2" for r in page["records"])
    unfiltered = client.get("/v1/records", headers=auth(secret)).json()
    assert len(unfiltered["records"]) == 6


def test_read_requires_key(plane) -> None:  # type: ignore[no-untyped-def]
    client, _ = plane
    assert client.get("/v1/records").status_code == 401
    assert client.get("/v1/clusters").status_code == 401
    assert client.get("/v1/orgs").status_code == 401


def test_audit_endpoint_lists_mutations(plane) -> None:  # type: ignore[no-untyped-def]
    client, _ = plane
    secret = mint_key(client, org_id="org-a")
    r = client.get("/v1/audit", headers=auth(secret))
    assert r.status_code == 200
    actions = [a["action"] for a in r.json()["audit"]]
    assert "key.mint" in actions
    assert all(a["org_id"] in ("org-a", None) for a in r.json()["audit"])


def test_audit_org_scope_enforced(plane) -> None:  # type: ignore[no-untyped-def]
    client, _ = plane
    sb = mint_key(client, org_id="org-b")
    r = client.get("/v1/audit?org_id=org-a", headers=auth(sb))
    assert r.status_code == 403


def test_audit_requires_auth(plane) -> None:  # type: ignore[no-untyped-def]
    client, _ = plane
    r = client.get("/v1/audit")
    assert r.status_code == 401


def test_quarantine_lists_pending_events(plane) -> None:  # type: ignore[no-untyped-def]
    client, _ = plane
    secret = mint_key(client, org_id="org-a")
    _seed(client, secret, 3)
    # a PENDING event older than the quarantine window is held but
    # invisible to /v1/records — /v1/quarantine surfaces it
    client.post(
        "/v1/ingest/events",
        json=batch([event("held1", state="PENDING", record_seq=None)]),
        headers=auth(secret),
    )
    r = client.get("/v1/quarantine", headers=auth(secret))
    assert r.status_code == 200
    held = r.json()["quarantined"]
    assert len(held) == 1
    assert held[0]["event_uuid"] == "held1"
    assert held[0]["state"] == "PENDING"


def test_quarantine_excludes_confirmed(plane) -> None:  # type: ignore[no-untyped-def]
    client, _ = plane
    secret = mint_key(client, org_id="org-a")
    _seed(client, secret, 3)
    r = client.get("/v1/quarantine", headers=auth(secret))
    assert r.json()["quarantined"] == []


def test_quarantine_org_scope_enforced(plane) -> None:  # type: ignore[no-untyped-def]
    client, _ = plane
    sb = mint_key(client, org_id="org-b")
    r = client.get("/v1/quarantine?org_id=org-a", headers=auth(sb))
    assert r.status_code == 403


def test_events_stream_all_kinds_and_states(plane) -> None:  # type: ignore[no-untyped-def]
    client, _ = plane
    secret = mint_key(client)
    _seed(client, secret, 3)
    client.post(
        "/v1/ingest/events",
        json=batch([
            event("held1", state="PENDING", record_seq=None),
            event("gap1", kind="gap.marker", record_seq=None),
        ]),
        headers=auth(secret),
    )
    r = client.get("/v1/events", headers=auth(secret))
    assert r.status_code == 200
    body = r.json()
    kinds = {e["kind"] for e in body["events"]}
    assert "record.committed" in kinds and "gap.marker" in kinds
    states = {e["state"] for e in body["events"]}
    assert "COMMIT_CONFIRMED" in states and "PENDING" in states
    assert body["gap_markers"] == 1
    assert body["quarantined_pending"] == 1


def test_events_kind_and_cluster_filters(plane) -> None:  # type: ignore[no-untyped-def]
    client, _ = plane
    secret = mint_key(client)
    _seed(client, secret, 2, cluster_id="prod-1")
    _seed(client, secret, 2, cluster_id="prod-2", tag="p2")
    client.post(
        "/v1/ingest/events",
        json=batch([event("g1", kind="gap.marker", cluster_id="prod-1", record_seq=None)]),
        headers=auth(secret),
    )
    only_gaps = client.get("/v1/events?kind=gap.marker", headers=auth(secret)).json()["events"]
    assert {e["kind"] for e in only_gaps} == {"gap.marker"}
    prod2 = client.get("/v1/events?cluster_id=prod-2", headers=auth(secret)).json()["events"]
    assert {e["cluster_id"] for e in prod2} == {"prod-2"}
    assert len(prod2) == 2


def test_events_org_scope_enforced(plane) -> None:  # type: ignore[no-untyped-def]
    client, _ = plane
    sb = mint_key(client, org_id="org-b")
    r = client.get("/v1/events?org_id=org-a", headers=auth(sb))
    assert r.status_code == 403
    assert client.get("/v1/events").status_code == 401


# ---------- Records export (spec §4.6 third tier) ----------


def test_export_streams_jsonl_and_records_manifest(plane) -> None:  # type: ignore[no-untyped-def]
    client, _ = plane
    secret = mint_key(client)
    _seed(client, secret, 3)
    r = client.get("/v1/records/export?org_id=org-a", headers=auth(secret))
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("application/x-ndjson")
    assert r.headers["x-export-schema"] == "agent-sdk-audit-export/1"
    export_id = r.headers["x-export-id"]
    lines = [ln for ln in r.text.strip().split("\n") if ln]
    assert len(lines) == 3
    seqs = [json.loads(ln)["record_seq"] for ln in lines]
    assert seqs == [1, 2, 3]
    # manifest recorded post-stream — fetchable and internally consistent
    r = client.get(f"/v1/exports/{export_id}", headers=auth(secret))
    assert r.status_code == 200, r.text
    m = r.json()["manifest"]
    assert m["count"] == 3
    assert m["org_id"] == "org-a"
    computed = [hashlib.sha256((ln + "\n").encode()).hexdigest() for ln in lines]
    assert m["entry_sha256"] == computed
    chain = hashlib.sha256("".join(computed).encode("ascii")).hexdigest()
    assert m["chain_sha256"] == chain
    # exports list surfaces it
    r = client.get("/v1/exports", headers=auth(secret))
    assert r.status_code == 200
    ids = [e["export_id"] for e in r.json()["exports"]]
    assert export_id in ids


def test_export_range_and_org_scope(plane) -> None:  # type: ignore[no-untyped-def]
    client, _ = plane
    sa = mint_key(client, org_id="org-a")
    sb = mint_key(client, org_id="org-b")
    _seed(client, sa, 3)
    # org-b key cannot export org-a
    r = client.get("/v1/records/export?org_id=org-a", headers=auth(sb))
    assert r.status_code == 403
    # range beyond EXPORT_MAX_RANGE → typed error
    r = client.get("/v1/records/export?org_id=org-a&to_seq=20000",
                   headers=auth(sa))
    assert r.status_code == 400
    assert r.json()["error_code"] == "EXPORT_RANGE_INVALID"
    # scoped to the asked range
    r = client.get("/v1/records/export?org_id=org-a&from_seq=2&to_seq=2",
                   headers=auth(sa))
    assert r.status_code == 200
    assert len([ln for ln in r.text.strip().split("\n") if ln]) == 1


def test_export_requires_auth(plane) -> None:  # type: ignore[no-untyped-def]
    client, _ = plane
    assert client.get("/v1/records/export?org_id=org-a").status_code == 401


def test_export_manifest_signed_when_key_configured(plane) -> None:  # type: ignore[no-untyped-def]
    """P3 — PLANE_AUDIT_SIGNING_KEY adds an hmac-sha256 signature block to
    the recorded manifest (authenticity on top of the integrity chain)."""
    client, _ = plane
    client.app.state.audit_signing_key = "plane-audit-key"
    secret = mint_key(client)
    _seed(client, secret, 2)
    r = client.get("/v1/records/export?org_id=org-a", headers=auth(secret))
    assert r.status_code == 200
    export_id = r.headers["x-export-id"]
    m = client.get(f"/v1/exports/{export_id}", headers=auth(secret)).json()["manifest"]
    sig = m.pop("signature")
    assert sig["algorithm"] == "hmac-sha256"
    assert sig["key_id"] == hashlib.sha256(b"plane-audit-key").hexdigest()[:12]
    canonical = json.dumps(
        m, sort_keys=True, separators=(",", ":"), default=str
    ).encode()
    assert (
        hmac.new(b"plane-audit-key", canonical, hashlib.sha256).hexdigest()
        == sig["value"]
    )
    assert "sans signature" in sig["note"]


def test_ingest_rate_limit_per_org(plane) -> None:  # type: ignore[no-untyped-def]
    """§7.6 — per-org events/min cap; 429 typed + Retry-After; rejected
    payloads don't burn quota; windows are org-isolated."""
    client, _ = plane
    client.app.state.ingest_rate_per_min = 3
    secret_a = mint_key(client, "org-a")
    secret_b = mint_key(client, "org-b")

    r = client.post(
        "/v1/ingest/events",
        json=batch([event(f"rl{i}", org_id="org-a", instance="a-i")
                    for i in range(3)], instance="a-i", batch_id="rl-1"),
        headers=auth(secret_a),
    )
    assert r.status_code == 200, r.text

    # over the cap — typed 429 carrying Retry-After
    r = client.post(
        "/v1/ingest/events",
        json=batch([event("rl-x", org_id="org-a", instance="a-i")],
                   instance="a-i", batch_id="rl-2"),
        headers=auth(secret_a),
    )
    assert r.status_code == 429
    assert r.json()["error_code"] == "INGEST_RATE_LIMITED"
    assert r.json()["retryable"] is True
    assert int(r.headers["retry-after"]) >= 1

    # rejected events never reached the counter: dedupe-safe org-b is fine
    r = client.post(
        "/v1/ingest/events",
        json=batch([event("rl-b1", org_id="org-b", instance="b-i")],
                   instance="b-i", batch_id="rl-3"),
        headers=auth(secret_b),
    )
    assert r.status_code == 200, r.text

    # a batch rejected by validation doesn't consume quota
    r = client.post(
        "/v1/ingest/events",
        json=batch([event("rl-bad", org_id="org-b", instance="a-i")],
                   instance="a-i", batch_id="rl-4"),
        headers=auth(secret_a),
    )
    assert r.status_code == 403  # ORG_SCOPE_MISMATCH — not counted

    # window rollover admits again
    client.app.state.ingest_windows.clear()
    r = client.post(
        "/v1/ingest/events",
        json=batch([event("rl-ok", org_id="org-a", instance="a-i")],
                   instance="a-i", batch_id="rl-5"),
        headers=auth(secret_a),
    )
    assert r.status_code == 200, r.text


def test_ingest_rate_limit_disabled(plane) -> None:  # type: ignore[no-untyped-def]
    """limit <= 0 disables the cap (operator opt-out)."""
    client, _ = plane
    client.app.state.ingest_rate_per_min = 0
    secret = mint_key(client, "org-a")
    for i in range(3):
        r = client.post(
            "/v1/ingest/events",
            json=batch([event(f"off{i}", instance="a-i")],
                       instance="a-i", batch_id=f"off-{i}"),
            headers=auth(secret),
        )
        assert r.status_code == 200, r.text


def test_retention_prune(plane) -> None:  # type: ignore[no-untyped-def]
    """§7.2 — governance-metadata + operator-audit retention windows."""
    client, store = plane
    secret = mint_key(client, "org-a")
    r = client.post(
        "/v1/ingest/events",
        json=batch([event("old-1", instance="a-i")],
                   instance="a-i", batch_id="ret-1"),
        headers=auth(secret),
    )
    assert r.status_code == 200, r.text
    conn = store._require()  # type: ignore[attr-defined]
    conn.execute(
        "UPDATE ingest_events SET occurred_at='2024-01-01T00:00:00+00:00'"
    )
    conn.execute(
        "INSERT INTO operator_audit (actor, action, target, org_id, "
        "occurred_at, detail_json) VALUES ('sys', 'x', 't', NULL, "
        "'2023-01-01T00:00:00+00:00', '{}')"
    )
    conn.commit()
    cut = "2025-01-01T00:00:00+00:00"
    assert store.prune_events(before=cut) == 1
    assert store.prune_events(before=cut) == 0
    assert store.prune_operator_audit(before=cut) == 1
    assert store.prune_operator_audit(before=cut) == 0


def test_retention_sweep_on_open(  # type: ignore[no-untyped-def]
    tmp_path, monkeypatch
) -> None:
    """The lifespan sweep applies PLANE_RETENTION_DAYS once at open —
    the 2026-12-12 fixture timestamp is older than a 10-day window."""
    monkeypatch.setenv("PLANE_RETENTION_DAYS", "10")
    store = SQLitePlaneStore(str(tmp_path / "p.db"))
    store.open()
    store.insert_event_batch(
        batch_id="sweep-1",
        cluster_instance_id="a-i",
        events=[IngestEvent(**event("sw-1", instance="a-i"))],
    )
    client = TestClient(create_app(store))
    with client:
        assert store.iter_events(org_id="org-a", limit=10) == []
