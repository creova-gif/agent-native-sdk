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

_SCHEMA_TABLES = ("ingest_events", "org_keys", "operator_audit")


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


def _mint(client: TestClient, org: str = "live-org") -> str:
    r = client.post(
        "/v1/keys", json={"org_id": org}, headers={"X-Admin-Token": BOOTSTRAP}
    )
    assert r.status_code == 200, r.text
    return str(r.json()["secret"])


def _ev(uuid_str: str, state: str = "COMMIT_CONFIRMED", seq: int | None = 1) -> dict[str, Any]:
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
        "payload": {"a": 1},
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
        "events": [_ev(u1, "PENDING", None), _ev(u2)],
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
