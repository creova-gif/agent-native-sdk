"""Ingest contract — auth, schema gate, dedupe, transitions, org binding."""

from __future__ import annotations

from conftest import auth, batch, event, mint_key


def _ingest(client, secret: str, payload: dict):  # type: ignore[no-untyped-def]
    return client.post("/v1/ingest/events", json=payload, headers=auth(secret))


def test_missing_key_401(plane) -> None:  # type: ignore[no-untyped-def]
    client, _ = plane
    r = client.post("/v1/ingest/events", json=batch([]))
    assert r.status_code == 401
    assert r.json()["error_code"] == "MISSING_INGEST_KEY"


def test_invalid_key_401(plane) -> None:  # type: ignore[no-untyped-def]
    client, _ = plane
    r = _ingest(client, "ans_ing_deadbeef", batch([]))
    assert r.status_code == 401
    assert r.json()["error_code"] == "INVALID_INGEST_KEY"


def test_read_only_key_cannot_ingest(plane) -> None:  # type: ignore[no-untyped-def]
    client, _ = plane
    secret = mint_key(client, scopes=["ingest-read"])
    r = _ingest(client, secret, batch([]))
    assert r.status_code == 401


def test_bad_schema_major_415(plane) -> None:  # type: ignore[no-untyped-def]
    client, _ = plane
    secret = mint_key(client)
    r = _ingest(client, secret, batch([], schema_version="agent-sdk-egress/2"))
    assert r.status_code == 415
    assert r.json()["error_code"] == "SCHEMA_VERSION_UNSUPPORTED"
    assert r.json()["retryable"] is False


def test_minor_version_accepted(plane) -> None:  # type: ignore[no-untyped-def]
    client, _ = plane
    secret = mint_key(client)
    r = _ingest(client, secret, batch([event("e1")], schema_version="agent-sdk-egress/1.1"))
    assert r.status_code == 200
    assert r.json()["inserted"] == 1


def test_batch_cap_500(plane) -> None:  # type: ignore[no-untyped-def]
    client, _ = plane
    secret = mint_key(client)
    r = _ingest(client, secret, batch([event(f"e{i}") for i in range(501)]))
    assert r.status_code == 422
    assert r.json()["error_code"] == "BATCH_TOO_LARGE"


def test_org_scope_mismatch_403(plane) -> None:  # type: ignore[no-untyped-def]
    client, _ = plane
    secret = mint_key(client, org_id="org-a")
    r = _ingest(client, secret, batch([event("e1", org_id="org-b")]))
    assert r.status_code == 403
    assert r.json()["error_code"] == "ORG_SCOPE_MISMATCH"


def test_insert_and_dedupe(plane) -> None:  # type: ignore[no-untyped-def]
    client, _ = plane
    secret = mint_key(client)
    r = _ingest(client, secret, batch([event("e1"), event("e2")]))
    assert r.status_code == 200
    assert r.json()["inserted"] == 2
    # at-least-once redelivery — identical events dedupe
    r = _ingest(client, secret, batch([event("e1"), event("e2")], batch_id="b-2"))
    assert r.json()["deduped"] == 2
    assert r.json()["inserted"] == 0


def test_pending_then_confirmed_transition(plane) -> None:  # type: ignore[no-untyped-def]
    client, _ = plane
    secret = mint_key(client)
    _ingest(client, secret, batch([event("e1", state="PENDING", record_seq=None)]))
    r = _ingest(client, secret, batch([event("e1", state="COMMIT_CONFIRMED", record_seq=7)], batch_id="b-2"))
    assert r.json()["transitioned"] == 1
    rows = client.get("/v1/records", headers=auth(secret)).json()["records"]
    assert rows[0]["state"] == "COMMIT_CONFIRMED"
    assert rows[0]["record_seq"] == 7


def test_terminal_to_pending_regress_rejected(plane) -> None:  # type: ignore[no-untyped-def]
    client, _ = plane
    secret = mint_key(client)
    _ingest(client, secret, batch([event("e1")]))
    r = _ingest(client, secret, batch([event("e1", state="PENDING")], batch_id="b-2"))
    assert r.json()["rejected"] == 1
    rows = client.get("/v1/records", headers=auth(secret)).json()["records"]
    assert rows[0]["state"] == "COMMIT_CONFIRMED"


def test_pending_rows_hidden_from_records(plane) -> None:  # type: ignore[no-untyped-def]
    client, _ = plane
    secret = mint_key(client)
    _ingest(client, secret, batch([event("e1", state="PENDING", record_seq=None)]))
    page = client.get("/v1/records", headers=auth(secret)).json()
    assert page["records"] == []
