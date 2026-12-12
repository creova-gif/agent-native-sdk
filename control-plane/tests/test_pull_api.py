"""Pull leg — registration, credential hygiene, watermark resume, e2e.

The e2e lane binds the puller's httpx client to a second plane app via
``ASGITransport`` — two real stores, two real apps, no listener needed.
"""

from __future__ import annotations

import asyncio
import base64
import secrets
from collections.abc import Iterator

import httpx
import pytest
from fastapi.testclient import TestClient

from agent_native_control_plane.app import create_app
from agent_native_control_plane.pull import PullPoller
from agent_native_control_plane.store import SQLitePlaneStore
from conftest import BOOTSTRAP, auth, batch, event, mint_key

MASTER_KEY = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode()


@pytest.fixture()
def master_key(monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setenv("PLANE_PULL_MASTER_KEY", MASTER_KEY)
    return MASTER_KEY


@pytest.fixture()
def source_plane(
    tmp_path: pytest.TempPathFactory,
) -> Iterator[tuple[TestClient, SQLitePlaneStore]]:
    """The customer-VPC plane the hosted plane pulls from."""
    store = SQLitePlaneStore(str(tmp_path / "source.db"))
    client = TestClient(create_app(store))
    with client:
        yield client, store


def _seed_source(
    client: TestClient, secret: str, uuids: list[str], seq_start: int = 1
) -> None:
    events = [
        event(u, record_seq=seq_start + i)
        for i, u in enumerate(uuids)
    ]
    r = client.post(
        "/v1/ingest/events",
        json=batch(events, batch_id=f"seed-{uuids[0]}"),
        headers=auth(secret),
    )
    assert r.status_code == 200, r.text


def _register(
    client: TestClient,
    *,
    cluster_id: str = "cust-prod-1",
    endpoint_url: str = "http://source",
    secret: str = "ans_ing_test_secret",
) -> dict[str, object]:
    r = client.post(
        "/v1/pull/clusters",
        json={
            "cluster_id": cluster_id,
            "org_id": "org-a",
            "endpoint_url": endpoint_url,
            "secret": secret,
        },
        headers={"X-Admin-Token": BOOTSTRAP},
    )
    assert r.status_code == 200, r.text
    return r.json()  # type: ignore[no-any-return]


def _asgi_poller(
    store: SQLitePlaneStore, source_app: object
) -> PullPoller:
    http = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=source_app),  # type: ignore[arg-type]
        base_url="http://source",
    )
    return PullPoller(store, http=http)


def test_register_requires_admin_token(
    plane: tuple[TestClient, SQLitePlaneStore], master_key: str
) -> None:
    client, _ = plane
    r = client.post(
        "/v1/pull/clusters",
        json={
            "cluster_id": "c1",
            "org_id": "org-a",
            "endpoint_url": "http://x",
            "secret": "ans_ing_abcdefgh",
        },
    )
    assert r.status_code == 401
    assert r.json()["error_code"] == "ADMIN_AUTH_REQUIRED"


def test_register_without_master_key(
    plane: tuple[TestClient, SQLitePlaneStore],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("PLANE_PULL_MASTER_KEY", raising=False)
    client, _ = plane
    r = client.post(
        "/v1/pull/clusters",
        json={
            "cluster_id": "c1",
            "org_id": "org-a",
            "endpoint_url": "http://x",
            "secret": "ans_ing_abcdefgh",
        },
        headers={"X-Admin-Token": BOOTSTRAP},
    )
    assert r.status_code == 503
    assert r.json()["error_code"] == "PULL_SECRETS_UNAVAILABLE"


def test_register_list_and_secret_never_exposed(
    plane: tuple[TestClient, SQLitePlaneStore], master_key: str
) -> None:
    client, _ = plane
    out = _register(client)
    assert out["cluster"]["status"] == "active"  # type: ignore[index]
    assert out["cluster"]["since_seq"] == 0  # type: ignore[index]
    assert "cred_id" in out

    r = client.get("/v1/pull/clusters", headers={"X-Admin-Token": BOOTSTRAP})
    assert r.status_code == 200
    rows = r.json()["pull_clusters"]
    assert len(rows) == 1
    blob = r.text
    assert "ans_ing_test_secret" not in blob


def test_register_duplicate_conflict(
    plane: tuple[TestClient, SQLitePlaneStore], master_key: str
) -> None:
    client, _ = plane
    _register(client)
    r = client.post(
        "/v1/pull/clusters",
        json={
            "cluster_id": "cust-prod-1",
            "org_id": "org-a",
            "endpoint_url": "http://other",
            "secret": "ans_ing_other_key",
        },
        headers={"X-Admin-Token": BOOTSTRAP},
    )
    assert r.status_code == 409
    assert r.json()["error_code"] == "PULL_CLUSTER_EXISTS"


def test_register_invalid_endpoint(
    plane: tuple[TestClient, SQLitePlaneStore], master_key: str
) -> None:
    client, _ = plane
    r = client.post(
        "/v1/pull/clusters",
        json={
            "cluster_id": "c1",
            "org_id": "org-a",
            "endpoint_url": "not-a-url",
            "secret": "ans_ing_abcdefgh",
        },
        headers={"X-Admin-Token": BOOTSTRAP},
    )
    assert r.status_code == 400
    assert r.json()["error_code"] == "PULL_ENDPOINT_INVALID"


def test_pull_e2e_watermark_and_dedupe(
    plane: tuple[TestClient, SQLitePlaneStore],
    source_plane: tuple[TestClient, SQLitePlaneStore],
    master_key: str,
) -> None:
    hosted, hosted_store = plane
    source, source_store = source_plane
    read_secret = mint_key(source, org_id="org-a", scopes=["ingest-read"])
    _seed_source(source, _find_write_secret(source), ["e-1", "e-2", "e-3"])

    out = _register(hosted, secret=read_secret)
    assert out["cluster"]["status"] == "active"  # type: ignore[index]

    poller = _asgi_poller(hosted_store, source.app)
    stats = asyncio.run(poller.run_once())
    assert len(stats) == 1
    s = stats[0]
    assert s.status == "ok"
    assert s.events_ingested == 3
    assert s.watermark == 3

    # records are queryable on the hosted side
    hosted_secret = mint_key(hosted, org_id="org-a", scopes=["ingest-read"])
    r = hosted.get("/v1/records?org_id=org-a", headers=auth(hosted_secret))
    assert r.status_code == 200
    assert len(r.json()["records"]) == 3

    # re-poll fetches nothing — the watermark already covers them
    stats = asyncio.run(poller.run_once())
    assert stats[0].events_ingested == 0
    assert stats[0].pages == 0
    assert stats[0].watermark == 3

    # new source records resume from the watermark
    _seed_source(source, _find_write_secret(source), ["e-4", "e-5"], seq_start=4)
    stats = asyncio.run(poller.run_once())
    assert stats[0].events_ingested == 2
    assert stats[0].watermark == 5

    # watermark loss → re-registration re-pulls everything, event_uuid
    # dedupe makes it a no-op
    hosted.delete(
        "/v1/pull/clusters/cust-prod-1",
        headers={"X-Admin-Token": BOOTSTRAP},
    )
    _register(hosted, cluster_id="cust-prod-2", secret=read_secret)
    stats = asyncio.run(poller.run_once())
    assert stats[0].events_ingested == 0
    assert stats[0].events_deduped == 5
    assert stats[0].watermark == 5


def _find_write_secret(client: TestClient, org_id: str = "org-a") -> str:
    return mint_key(client, org_id=org_id, scopes=["ingest-write"])


def test_poll_auth_failure_marks_error(
    plane: tuple[TestClient, SQLitePlaneStore],
    source_plane: tuple[TestClient, SQLitePlaneStore],
    master_key: str,
) -> None:
    hosted, hosted_store = plane
    source, _ = source_plane
    _register(hosted, secret="ans_ing_wrong_secret_value")
    reg = hosted_store.get_pull_cluster("cust-prod-1")
    assert reg is not None
    poller = _asgi_poller(hosted_store, source.app)
    stats = asyncio.run(poller.poll_cluster(reg))
    assert stats.status == "error"
    assert "401" in (stats.error or "")
    reg = hosted_store.get_pull_cluster("cust-prod-1")
    assert reg is not None
    assert reg.status == "error"
    assert reg.last_error and "401" in reg.last_error


def test_suspend_pauses_poll(
    plane: tuple[TestClient, SQLitePlaneStore],
    source_plane: tuple[TestClient, SQLitePlaneStore],
    master_key: str,
) -> None:
    hosted, hosted_store = plane
    source, _ = source_plane
    _register(hosted)
    r = hosted.post(
        "/v1/pull/clusters/cust-prod-1/suspend",
        headers={"X-Admin-Token": BOOTSTRAP},
    )
    assert r.status_code == 200
    assert r.json()["cluster"]["status"] == "paused"

    reg = hosted_store.get_pull_cluster("cust-prod-1")
    assert reg is not None
    poller = _asgi_poller(hosted_store, source.app)
    stats = asyncio.run(poller.poll_cluster(reg))
    assert stats.status == "paused"
    assert stats.pages == 0

    r = hosted.post(
        "/v1/pull/clusters/cust-prod-1/resume",
        headers={"X-Admin-Token": BOOTSTRAP},
    )
    assert r.status_code == 200
    assert r.json()["cluster"]["status"] == "active"


def test_delete_revokes_credential_and_audits(
    plane: tuple[TestClient, SQLitePlaneStore], master_key: str
) -> None:
    hosted, hosted_store = plane
    out = _register(hosted)
    cred_id = str(out["cred_id"])

    r = hosted.delete(
        "/v1/pull/clusters/cust-prod-1",
        headers={"X-Admin-Token": BOOTSTRAP},
    )
    assert r.status_code == 200
    assert hosted_store.get_pull_cluster("cust-prod-1") is None
    assert hosted_store.get_pull_credential(cred_id) is None

    actions = {
        row["action"] for row in hosted_store.audit_log(org_id=None, limit=50)
    }
    assert "pull.register" in actions
    assert "pull.credential.grant" in actions
    assert "pull.credential.revoke" in actions
    assert "pull.deregister" in actions


def test_poll_unknown_cluster_404(
    plane: tuple[TestClient, SQLitePlaneStore], master_key: str
) -> None:
    hosted, _ = plane
    r = hosted.post(
        "/v1/pull/clusters/nope/poll",
        headers={"X-Admin-Token": BOOTSTRAP},
    )
    assert r.status_code == 404
    assert r.json()["error_code"] == "PULL_CLUSTER_NOT_FOUND"


def test_manual_poll_endpoint(
    plane: tuple[TestClient, SQLitePlaneStore],
    source_plane: tuple[TestClient, SQLitePlaneStore],
    master_key: str,
) -> None:
    hosted, hosted_store = plane
    source, _ = source_plane
    read_secret = mint_key(source, org_id="org-a", scopes=["ingest-read"])
    _seed_source(source, _find_write_secret(source), ["m-1", "m-2"])
    _register(hosted, secret=read_secret)

    # repoint the app-level poller at the source ASGI app
    hosted.app.state.puller = _asgi_poller(hosted_store, source.app)

    r = hosted.post(
        "/v1/pull/clusters/cust-prod-1/poll",
        headers={"X-Admin-Token": BOOTSTRAP},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert body["events_ingested"] == 2
