"""Shared fixtures — a plane app on a temp SQLite store with bootstrap auth."""

from __future__ import annotations

import os
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from agent_native_control_plane.app import create_app
from agent_native_control_plane.store import SQLitePlaneStore

BOOTSTRAP = "test-bootstrap-token"


@pytest.fixture()
def plane(tmp_path: pytest.TempPathFactory | object) -> Iterator[tuple[TestClient, SQLitePlaneStore]]:
    os.environ["PLANE_BOOTSTRAP_TOKEN"] = BOOTSTRAP
    os.environ["PLANE_QUARANTINE_SECONDS"] = "300"
    store = SQLitePlaneStore(str(tmp_path / "plane.db"))  # type: ignore[operator]
    client = TestClient(create_app(store))
    with client:
        yield client, store
    os.environ.pop("PLANE_BOOTSTRAP_TOKEN", None)


def mint_key(client: TestClient, org_id: str = "org-a", scopes: list[str] | None = None) -> str:
    body: dict[str, object] = {"org_id": org_id}
    if scopes is not None:
        body["scopes"] = scopes
    r = client.post("/v1/keys", json=body, headers={"X-Admin-Token": BOOTSTRAP})
    assert r.status_code == 200, r.text
    return str(r.json()["secret"])


def auth(secret: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {secret}"}


def event(
    uuid: str,
    *,
    state: str = "COMMIT_CONFIRMED",
    org_id: str = "org-a",
    cluster_id: str = "prod-1",
    instance: str = "inst-1",
    kind: str = "record.committed",
    record_seq: int | None = 1,
    schema_version: str = "agent-sdk-egress/1",
) -> dict[str, object]:
    return {
        "event_uuid": uuid,
        "schema_version": schema_version,
        "kind": kind,
        "state": state,
        "org_id": org_id,
        "cluster_instance_id": instance,
        "cluster_id": cluster_id,
        "occurred_at": "2026-12-12T00:00:00+00:00",
        "idempotency_key": f"key-{uuid}",
        "record_seq": record_seq,
        "payload": {"action": "refund_charge"},
    }


def batch(
    events: list[dict[str, object]],
    *,
    instance: str = "inst-1",
    batch_id: str = "b-1",
    schema_version: str = "agent-sdk-egress/1",
) -> dict[str, object]:
    return {
        "schema_version": schema_version,
        "cluster_instance_id": instance,
        "batch_id": batch_id,
        "events": events,
    }
