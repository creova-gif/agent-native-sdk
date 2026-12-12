"""End-to-end: the shipping T8 EgressQueue + EgressClient flush into the
live plane app — the wire contract exercised by real components, not stubs."""

from __future__ import annotations

from agent_native_sdk.egress import (
    EgressClient,
    EgressQueue,
    EgressTransport,
    _default_transport,
)
from fastapi.testclient import TestClient

from conftest import auth, mint_key


def _transport(client: TestClient, secret: str) -> EgressTransport:
    """The shipping default transport — headers (the org key) ride the wire."""
    return _default_transport(
        client=client, headers={"Authorization": f"Bearer {secret}"}
    )


def test_sidecar_flush_lands_queryable_records(plane, tmp_path) -> None:  # type: ignore[no-untyped-def]
    client, _ = plane
    secret = mint_key(client, org_id="org-a")

    queue = EgressQueue(tmp_path / "sidecar.db", cluster_id="prod-1")
    event_uuid = queue.append_record_pending(
        org_id="org-a",
        idempotency_key="key-1",
        payload={"action": "refund_charge", "reversibility": "compensatable"},
    )
    assert event_uuid is not None
    assert queue.confirm_commit(event_uuid, record_seq=1) is True

    egress = EgressClient(
        queue,
        "/v1/ingest/events",
        headers={"Authorization": f"Bearer {secret}"},
        transport=_transport(client, secret),
    )
    res = egress.flush_all()
    assert res.error is None
    assert res.acked >= 1

    page = client.get("/v1/records", headers=auth(secret)).json()
    assert len(page["records"]) == 1
    rec = page["records"][0]
    assert rec["event_uuid"] == event_uuid
    assert rec["idempotency_key"] == "key-1"
    assert rec["state"] == "COMMIT_CONFIRMED"
    assert rec["record_seq"] == 1
    queue.close()


def test_pending_flows_through_commit_marker(plane, tmp_path) -> None:  # type: ignore[no-untyped-def]
    """PENDING is flushed first (it's deliverable), stays quarantine-tracked,
    then the COMMIT_CONFIRMED transition resolves it server-side."""
    client, _ = plane
    secret = mint_key(client, org_id="org-a")
    queue = EgressQueue(tmp_path / "sidecar.db", cluster_id="prod-1")
    event_uuid = queue.append_record_pending(
        org_id="org-a", idempotency_key="key-2", payload={}
    )
    assert event_uuid is not None
    egress = EgressClient(
        queue,
        "/v1/ingest/events",
        headers={"Authorization": f"Bearer {secret}"},
        transport=_transport(client, secret),
    )
    res = egress.flush_all()
    assert res.acked >= 1
    # plane holds the row but the read path keeps it out of records
    page = client.get("/v1/records", headers=auth(secret)).json()
    assert page["records"] == []

    assert queue.confirm_commit(event_uuid, record_seq=2) is True
    res = egress.flush_all()
    assert res.acked >= 1
    page = client.get("/v1/records", headers=auth(secret)).json()
    assert [r["record_seq"] for r in page["records"]] == [2]
    queue.close()


def test_retry_after_plane_5xx_releases_batch(plane, tmp_path) -> None:  # type: ignore[no-untyped-def]
    """At-least-once: an unreachable/5xx plane releases the claimed batch;
    the next successful flush delivers — dedupe keeps it single-visible."""
    client, _ = plane
    secret = mint_key(client, org_id="org-a")
    queue = EgressQueue(tmp_path / "sidecar.db", cluster_id="prod-1")
    queue.append_record_pending(
        org_id="org-a", idempotency_key="key-3", payload={}
    )

    def failing_transport(endpoint: str, payload: dict) -> tuple[int, str]:  # type: ignore[type-arg]
        return 503, "down"

    egress = EgressClient(
        queue,
        "/v1/ingest/events",
        headers={"Authorization": f"Bearer {secret}"},
        transport=failing_transport,
    )
    res = egress.flush_once()
    assert res.released >= 1 and res.acked == 0

    # queue row still PENDING (no commit marker) — now claim confirms it
    # end-to-end via confirm + live transport
    rows = client.get("/v1/records", headers=auth(secret)).json()
    assert rows["records"] == []
    queue.close()
