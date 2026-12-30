"""Operator-facing status surface (spec §7.8)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from conftest import auth, batch, event, mint_key


def _seed(client: Any, secret: str, events: list[dict[str, object]]) -> None:
    r = client.post("/v1/ingest/events", json=batch(events),
                    headers=auth(secret))
    assert r.status_code == 200, r.text


def test_status_operational_on_fresh_plane(plane: Any) -> None:
    client, _ = plane
    r = client.get("/v1/status")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "operational"
    assert {c["state"] for c in body["components"].values()} == {
        "operational"}
    # unauthenticated and coarse: no org/cluster identifiers leak
    assert "org_id" not in r.text and "cluster_id" not in r.text


def test_status_degraded_on_stale_cluster(plane: Any) -> None:
    client, _ = plane
    secret = mint_key(client)
    old = event("old-1")
    old["occurred_at"] = (
        datetime.now(UTC) - timedelta(minutes=20)
    ).isoformat()
    _seed(client, secret, [old])
    body = client.get("/v1/status").json()
    assert body["status"] == "degraded"
    assert body["components"]["ingest"]["state"] == "degraded"
    assert "15 minutes" in body["components"]["ingest"]["detail"]


def test_status_outage_when_store_down(plane: Any) -> None:
    client, store = plane
    store.close()  # simulate the store going away mid-run
    body = client.get("/v1/status").json()
    assert body["status"] == "outage"
    assert body["components"]["store"]["state"] == "outage"
    assert body["components"]["ingest"]["state"] == "unknown"


def test_status_page_serves_html(plane: Any) -> None:
    client, _ = plane
    r = client.get("/status")
    assert r.status_code == 200
    assert "text/html" in r.headers["content-type"]
    assert "Content-Security-Policy" in r.headers
    assert "/v1/status" in r.text
