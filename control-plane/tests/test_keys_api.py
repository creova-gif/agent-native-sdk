"""Org-key admin — bootstrap guard, copy-once mint, revoke."""

from __future__ import annotations

from conftest import BOOTSTRAP, auth, mint_key


def test_mint_requires_bootstrap(plane) -> None:  # type: ignore[no-untyped-def]
    client, _ = plane
    r = client.post("/v1/keys", json={"org_id": "org-a"})
    assert r.status_code == 401
    assert r.json()["error_code"] == "BOOTSTRAP_REQUIRED"


def test_mint_wrong_token(plane) -> None:  # type: ignore[no-untyped-def]
    client, _ = plane
    r = client.post(
        "/v1/keys", json={"org_id": "org-a"}, headers={"X-Admin-Token": "nope"}
    )
    assert r.status_code == 401


def test_mint_returns_copy_once_secret(plane) -> None:  # type: ignore[no-untyped-def]
    client, _ = plane
    r = client.post(
        "/v1/keys", json={"org_id": "org-a"}, headers={"X-Admin-Token": BOOTSTRAP}
    )
    assert r.status_code == 200
    body = r.json()
    assert body["secret"].startswith("ans_ing_")
    assert body["org_id"] == "org-a"
    assert body["scopes"] == ["ingest-write"]
    # the secret never appears in the list endpoint
    keys = client.get("/v1/keys", headers={"X-Admin-Token": BOOTSTRAP}).json()["keys"]
    assert len(keys) == 1
    assert "secret" not in keys[0]
    assert "key_hash" not in keys[0]
    assert keys[0]["key_id"] == body["key_id"]


def test_mint_unknown_scope_rejected(plane) -> None:  # type: ignore[no-untyped-def]
    client, _ = plane
    r = client.post(
        "/v1/keys",
        json={"org_id": "org-a", "scopes": ["admin-all"]},
        headers={"X-Admin-Token": BOOTSTRAP},
    )
    assert r.status_code == 422
    assert r.json()["error_code"] == "VALIDATION_FAILED"


def test_revoke_key_blocks_ingest(plane) -> None:  # type: ignore[no-untyped-def]
    client, _ = plane
    secret = mint_key(client)
    key_id = client.get("/v1/keys", headers={"X-Admin-Token": BOOTSTRAP}).json()["keys"][0][
        "key_id"
    ]
    r = client.delete(f"/v1/keys/{key_id}", headers={"X-Admin-Token": BOOTSTRAP})
    assert r.status_code == 200
    r = client.post("/v1/ingest/events", json={"schema_version": "agent-sdk-egress/1", "cluster_instance_id": "i", "batch_id": "b", "events": []}, headers=auth(secret))
    assert r.status_code == 401
    assert r.json()["error_code"] == "INVALID_INGEST_KEY"


def test_revoke_missing_key_404(plane) -> None:  # type: ignore[no-untyped-def]
    client, _ = plane
    r = client.delete("/v1/keys/ak_nope", headers={"X-Admin-Token": BOOTSTRAP})
    assert r.status_code == 404
    assert r.json()["error_code"] == "KEY_NOT_FOUND"


def test_mint_writes_operator_audit(plane) -> None:  # type: ignore[no-untyped-def]
    client, store = plane
    mint_key(client)
    log = store.audit_log(org_id=None, limit=10)
    assert log[0]["action"] == "key.mint"
    assert log[0]["org_id"] == "org-a"
