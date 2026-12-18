"""Control-actuate — grant lifecycle, allowlist, kill switch, real-wire e2e.

The e2e binds the actuator's httpx client to a *real* SDK app (mounted
``/mcp/rollback/*`` endpoints, api-key authed) via ``ASGITransport`` — the
plane stores the customer key encrypted, presents it on the wire, and the
customer's ``rollback_fn`` actually executes.
"""

from __future__ import annotations

import base64
import secrets
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from agent_native_sdk import AgentNativeSDK, agent_action
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel

from agent_native_control_plane.actuate import Actuator
from agent_native_control_plane.store import SQLitePlaneStore
from conftest import BOOTSTRAP

MASTER_KEY = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode()
CUSTOMER_KEY = "cust-api-key-12345"
CLUSTER = "cust-prod-1"


@pytest.fixture()
def master_key(monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setenv("PLANE_PULL_MASTER_KEY", MASTER_KEY)
    return MASTER_KEY


class RefundBody(BaseModel):
    amount: int = 0


@pytest.fixture()
def customer_app() -> Iterator[tuple[FastAPI, list[dict[str, Any]], AgentNativeSDK]]:
    """A real SDK app with a rollbackable action + a committed record."""
    observed: list[dict[str, Any]] = []
    app = FastAPI()
    sdk = AgentNativeSDK(app_name="CustApp", api_keys={CUSTOMER_KEY: "org-a"})

    @app.post("/refunds")
    @agent_action(
        name="issue_refund",
        description="Issue refund.",
        snapshot_fn=lambda p: {"amount": p.get("amount")},
        rollback_fn=lambda p, s, r: observed.append(s or {}) or {"reversed": True},
        external_side_effect=True,
    )
    async def issue_refund(body: RefundBody) -> dict[str, Any]:
        return {"refunded": True}

    sdk.mount(app)
    client = TestClient(app)
    commit = client.post(
        "/refunds",
        json={"amount": 42},
        headers={
            "Authorization": f"Bearer {CUSTOMER_KEY}",
            "Idempotency-Key": "idem-r1",
        },
    )
    assert commit.status_code == 200, commit.text
    yield app, observed, sdk
    sdk.close()


def _register_pull(client: TestClient) -> None:
    r = client.post(
        "/v1/pull/clusters",
        json={
            "cluster_id": CLUSTER,
            "org_id": "org-a",
            "endpoint_url": "http://cust",
            "secret": "ans_ing_pullsecret",
        },
        headers={"X-Admin-Token": BOOTSTRAP},
    )
    assert r.status_code == 200, r.text


def _grant(
    client: TestClient,
    *,
    secret: str = CUSTOMER_KEY,
    actions: list[str] | None = None,
) -> dict[str, Any]:
    r = client.post(
        f"/v1/actuate/clusters/{CLUSTER}/grants",
        json={
            "secret": secret,
            "allowed_actions": actions or ["rollback.record"],
        },
        headers={"X-Admin-Token": BOOTSTRAP},
    )
    assert r.status_code == 200, r.text
    return r.json()["grant"]  # type: ignore[no-any-return]


def _invoke(
    client: TestClient, action: str, target: str | None = "idem-r1"
) -> httpx.Response:
    return client.post(
        f"/v1/actuate/clusters/{CLUSTER}/invoke",
        json={"action": action, "target": target},
        headers={"X-Admin-Token": BOOTSTRAP},
    )


def _bind_actuator(hosted_app: Any, customer: FastAPI, store: SQLitePlaneStore) -> None:
    hosted_app.state.actuator = Actuator(
        store,
        http=httpx.AsyncClient(
            transport=httpx.ASGITransport(app=customer), base_url="http://cust"
        ),
    )


def test_grant_requires_admin(plane: Any, master_key: str) -> None:
    client, _ = plane
    r = client.post(
        f"/v1/actuate/clusters/{CLUSTER}/grants",
        json={"secret": "x" * 12, "allowed_actions": ["rollback.record"]},
    )
    assert r.status_code == 401
    assert r.json()["error_code"] == "ADMIN_AUTH_REQUIRED"


def test_grant_requires_pull_registration(plane: Any, master_key: str) -> None:
    client, _ = plane
    r = client.post(
        "/v1/actuate/clusters/nope/grants",
        json={"secret": "x" * 12, "allowed_actions": ["rollback.record"]},
        headers={"X-Admin-Token": BOOTSTRAP},
    )
    assert r.status_code == 404
    assert r.json()["error_code"] == "PULL_CLUSTER_NOT_FOUND"


def test_grant_rejects_unknown_action(plane: Any, master_key: str) -> None:
    client, _ = plane
    _register_pull(client)
    r = client.post(
        f"/v1/actuate/clusters/{CLUSTER}/grants",
        json={"secret": "x" * 12, "allowed_actions": ["nuke.everything"]},
        headers={"X-Admin-Token": BOOTSTRAP},
    )
    assert r.status_code == 400
    assert r.json()["error_code"] == "ACTUATE_ACTION_UNKNOWN"


def test_grant_and_list_secret_hidden(plane: Any, master_key: str) -> None:
    client, _ = plane
    _register_pull(client)
    g = _grant(client)
    assert g["status"] == "active"
    assert g["allowed_actions"] == ["rollback.record"]

    r = client.get(
        f"/v1/actuate/clusters/{CLUSTER}/grants",
        headers={"X-Admin-Token": BOOTSTRAP},
    )
    assert r.status_code == 200
    assert CUSTOMER_KEY not in r.text
    assert len(r.json()["grants"]) == 1


def test_invoke_executes_real_rollback_and_audits(
    plane: Any,
    customer_app: tuple[FastAPI, list[dict[str, Any]], AgentNativeSDK],
    master_key: str,
) -> None:
    client, store = plane
    customer, observed, _sdk = customer_app
    _register_pull(client)
    g = _grant(client, actions=["rollback.record", "rollback.preview"])
    _bind_actuator(client.app, customer, store)

    r = _invoke(client, "rollback.preview")
    assert r.status_code == 200, r.text
    assert r.json()["ok"] is True
    assert r.json()["status_code"] == 200

    r = _invoke(client, "rollback.record")
    assert r.status_code == 200, r.text
    assert r.json()["ok"] is True
    assert observed == [{"amount": 42}]  # rollback_fn ran customer-side

    audits = [
        a for a in store.audit_log(org_id=None, limit=50)
        if a["action"] == "actuate.invoke.rollback.record"
    ]
    assert len(audits) == 1
    import json as _json
    detail = _json.loads(audits[0]["detail_json"])
    assert detail["grant_id"] == g["grant_id"]
    assert detail["cred_id"] == g["cred_id"]
    assert detail["target"] == "idem-r1"
    assert detail["upstream_status"] == 200


def test_invoke_denied_without_grant_and_audited(
    plane: Any,
    customer_app: tuple[FastAPI, list[dict[str, Any]], AgentNativeSDK],
    master_key: str,
) -> None:
    client, store = plane
    customer, _, _sdk = customer_app
    _register_pull(client)
    _bind_actuator(client.app, customer, store)
    # grant exists but does NOT cover rollback.record
    _grant(client, actions=["rollback.preview"])

    r = _invoke(client, "rollback.record")
    assert r.status_code == 403
    assert r.json()["error_code"] == "ACTUATE_ACTION_NOT_ALLOWED"

    audits = [
        a for a in store.audit_log(org_id=None, limit=50)
        if a["action"] == "actuate.invoke.rollback.record"
    ]
    assert len(audits) == 1
    import json as _json
    assert "denied" in _json.loads(audits[0]["detail_json"])


def test_suspend_is_kill_switch(
    plane: Any,
    customer_app: tuple[FastAPI, list[dict[str, Any]], AgentNativeSDK],
    master_key: str,
) -> None:
    client, store = plane
    customer, observed, _sdk = customer_app
    _register_pull(client)
    g = _grant(client)
    _bind_actuator(client.app, customer, store)

    r = client.post(
        f"/v1/actuate/grants/{g['grant_id']}/suspend",
        headers={"X-Admin-Token": BOOTSTRAP},
    )
    assert r.status_code == 200
    assert r.json()["grant"]["status"] == "suspended"

    r = _invoke(client, "rollback.record")
    assert r.status_code == 403  # no *active* grant covers the action
    assert observed == []  # nothing reached the customer

    client.post(
        f"/v1/actuate/grants/{g['grant_id']}/resume",
        headers={"X-Admin-Token": BOOTSTRAP},
    )
    r = _invoke(client, "rollback.record")
    assert r.status_code == 200
    assert observed == [{"amount": 42}]


def test_revoke_grant_revokes_credential(
    plane: Any,
    customer_app: tuple[FastAPI, list[dict[str, Any]], AgentNativeSDK],
    master_key: str,
) -> None:
    client, store = plane
    customer, observed, _sdk = customer_app
    _register_pull(client)
    g = _grant(client)
    _bind_actuator(client.app, customer, store)

    r = client.delete(
        f"/v1/actuate/grants/{g['grant_id']}",
        headers={"X-Admin-Token": BOOTSTRAP},
    )
    assert r.status_code == 200
    assert store.get_pull_credential(g["cred_id"]) is None

    r = _invoke(client, "rollback.record")
    assert r.status_code == 403
    assert observed == []

    actions = {a["action"] for a in store.audit_log(org_id=None, limit=50)}
    assert "actuate.grant" in actions
    assert "actuate.revoked" in actions


def test_invoke_validates_action_and_target(plane: Any, master_key: str) -> None:
    client, _ = plane
    _register_pull(client)
    _grant(client)

    r = _invoke(client, "nuke.everything")
    assert r.status_code == 400
    assert r.json()["error_code"] == "ACTUATE_ACTION_UNKNOWN"

    r = _invoke(client, "rollback.record", target=None)
    assert r.status_code == 400
    assert r.json()["error_code"] == "VALIDATION_FAILED"


def test_invoke_on_unregistered_cluster(
    plane: Any, master_key: str
) -> None:
    client, _ = plane
    r = client.post(
        "/v1/actuate/clusters/nope/invoke",
        json={"action": "rollback.record", "target": "k"},
        headers={"X-Admin-Token": BOOTSTRAP},
    )
    assert r.status_code in (409, 502)
    assert r.json()["error_code"] == "ACTUATE_UPSTREAM_ERROR"


def test_actions_endpoint_lists_contract(plane: Any) -> None:
    client, _ = plane
    r = client.get("/v1/actuate/actions", headers={"X-Admin-Token": BOOTSTRAP})
    assert r.status_code == 200
    actions = {a["action"]: a for a in r.json()["actions"]}
    assert set(actions) == {
        "rollback.preview", "rollback.record",
        "rollback.transaction.preview", "rollback.transaction",
        "rollback.all", "manifest.get", "manifest.diff",
        "cluster.health", "cluster.diagnostics",
    }
    assert actions["rollback.preview"]["read_only"] is True
    assert actions["rollback.all"]["read_only"] is False


def test_actions_endpoint_requires_auth(plane: Any) -> None:
    client, _ = plane
    assert client.get("/v1/actuate/actions").status_code == 401


def _publish(customer_client: TestClient, name: str, version: str,
             spec: dict[str, Any]) -> None:
    r = customer_client.post(
        f"/mcp/manifests/{name}",
        json={"version": version, "spec": spec},
        headers={"Authorization": f"Bearer {CUSTOMER_KEY}"},
    )
    assert r.status_code == 201, r.text


def test_manifest_actions_are_read_only(plane: Any, master_key: str) -> None:
    client, _ = plane
    r = client.get("/v1/actuate/actions", headers={"X-Admin-Token": BOOTSTRAP})
    assert r.status_code == 200
    actions = {a["action"]: a for a in r.json()["actions"]}
    assert actions["manifest.get"]["read_only"] is True
    assert actions["manifest.diff"]["read_only"] is True


def test_manifest_get_and_diff_via_actuate(
    plane: Any,
    customer_app: tuple[FastAPI, list[dict[str, Any]], AgentNativeSDK],
    master_key: str,
) -> None:
    """§4.5 manifests pane data path — the plane reads the cluster's
    embedded manifest registry over the actuate boundary."""
    client, store = plane
    customer, _observed, _sdk = customer_app
    cust = TestClient(customer)
    _publish(cust, "tools", "1.0.0", {"tools": [{"name": "issue_refund"}]})
    _publish(cust, "tools", "1.1.0", {"tools": [{"name": "issue_refund"},
                                               {"name": "charge"}]})
    _register_pull(client)
    _grant(client, actions=["manifest.get", "manifest.diff"])
    _bind_actuator(client.app, customer, store)

    r = _invoke(client, "manifest.get", target="tools")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is True
    result = body["result"]
    assert result["current"]["version"] == "1.1.0"
    assert {v["version"] for v in result["versions"]} == {"1.0.0", "1.1.0"}

    r = client.post(
        f"/v1/actuate/clusters/{CLUSTER}/invoke",
        json={"action": "manifest.diff", "target": "tools",
              "query": {"base": "1.0.0", "target": "1.1.0"}},
        headers={"X-Admin-Token": BOOTSTRAP},
    )
    assert r.status_code == 200, r.text
    assert r.json()["ok"] is True
    assert r.json()["result"]["diff"]
    # invoked reads are audited like mutations
    audits = [
        a for a in store.audit_log(org_id=None, limit=50)
        if a["action"] == "actuate.invoke.manifest.diff"
    ]
    assert len(audits) == 1


def test_cluster_diagnostics_actions_via_actuate(
    plane: Any,
    customer_app: tuple[FastAPI, list[dict[str, Any]], AgentNativeSDK],
    master_key: str,
) -> None:
    """§6.6 — the plane consumes the cluster's embedded /mcp/health +
    /mcp/diagnostics over read-only actuate actions; diagnostics carries
    actions_by_reversibility for §5.2 per-class rendering."""
    client, store = plane
    customer, _observed, _sdk = customer_app
    _register_pull(client)
    _grant(client, actions=["cluster.health", "cluster.diagnostics"])
    _bind_actuator(client.app, customer, store)

    r = _invoke(client, "cluster.health", target=None)
    assert r.status_code == 200, r.text
    assert r.json()["ok"] is True
    result = r.json()["result"]
    assert result["status"] == "ok"
    assert result["registered_actions"] >= 1

    r = _invoke(client, "cluster.diagnostics", target=None)
    assert r.status_code == 200, r.text
    assert r.json()["ok"] is True
    diag = r.json()["result"]
    assert "actions_by_reversibility" in diag
    assert diag["known_org"] is True or diag["org_id"]

    # read-only classification feeds the console's stale-gate exemption
    r = client.get("/v1/actuate/actions", headers={"X-Admin-Token": BOOTSTRAP})
    actions = {a["action"]: a for a in r.json()["actions"]}
    assert actions["cluster.health"]["read_only"] is True
    assert actions["cluster.diagnostics"]["read_only"] is True


def test_invoke_rejects_path_injection(
    plane: Any, master_key: str
) -> None:
    """Query/fragment/traversal in target must not bypass the per-action
    allowlist — manifest.get granting access to manifest.diff paths, or
    '../' escaping the rollback route."""
    client, _ = plane
    _register_pull(client)
    _grant(client, actions=["manifest.get"])
    for bad in ("tools/diff?base=1&target=2",
                "../manifests/tools",
                "tools?x=1",
                "tools#frag"):
        r = _invoke(client, "manifest.get", target=bad)
        assert r.status_code == 403, (bad, r.status_code, r.text)
        assert r.json()["error_code"] == "ACTUATE_ACTION_NOT_ALLOWED"


def test_invoke_denied_when_org_in_dunning_suspension(
    plane: Any,
    customer_app: tuple[FastAPI, list[dict[str, Any]], AgentNativeSDK],
    master_key: str,
) -> None:
    """§5.8 — suspended orgs downgrade to read-only ingest: every
    control-actuate invoke is denied; ingest/export are unaffected."""
    import json as _json

    client, store = plane
    customer, observed, _sdk = customer_app
    _register_pull(client)
    _grant(client, actions=["rollback.record", "rollback.preview"])
    _bind_actuator(client.app, customer, store)

    now = int(datetime.now(UTC).timestamp())
    payload = _json.dumps({
        "id": "evt_dun", "type": "customer.subscription.deleted",
        "created": now, "data": {"object": {"metadata": {"org_id": "org-a"}}},
    }, sort_keys=True, separators=(",", ":"))
    store.put_billing_event(
        event_id="evt_dun", provider="stripe",
        event_type="customer.subscription.deleted",
        livemode=0, payload_json=payload,
    )

    for action in ("rollback.preview", "rollback.record"):
        r = _invoke(client, action)
        assert r.status_code == 403, r.text
        assert r.json()["error_code"] == "ORG_SUSPENDED"
        assert "dunning" in r.json()["message"].lower()
    assert observed == []  # nothing ran customer-side

    # a later recovery event cannot revive — suspension is terminal until
    # a new subscription/retention path is wired (derived state wins).


def test_rotate_mints_successor_and_overlap(
    plane: Any, master_key: str
) -> None:
    """§7.4 — rotate leaves the old grant invocable for the overlap
    window; the successor is active immediately; both are audited."""
    client, store = plane
    _register_pull(client)
    g = _grant(client)

    r = client.post(
        f"/v1/actuate/grants/{g['grant_id']}/rotate",
        json={"secret": CUSTOMER_KEY, "overlap_seconds": 300},
        headers={"X-Admin-Token": BOOTSTRAP},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["rotated_from"] == g["grant_id"]
    assert body["overlap_until"] is not None
    new = body["grant"]
    assert new["grant_id"] != g["grant_id"]
    assert new["status"] == "active"
    assert new["allowed_actions"] == g["allowed_actions"]

    listed = client.get(
        f"/v1/actuate/clusters/{CLUSTER}/grants",
        headers={"X-Admin-Token": BOOTSTRAP},
    ).json()["grants"]
    by_id = {x["grant_id"]: x for x in listed}
    assert by_id[g["grant_id"]]["status"] == "active"
    assert by_id[g["grant_id"]]["overlap_until"] == body["overlap_until"]
    assert by_id[new["grant_id"]]["overlap_until"] is None

    actions = {a["action"] for a in store.audit_log(org_id=None, limit=50)}
    assert "actuate.rotate" in actions


def test_rotate_invoke_prefers_successor(
    plane: Any,
    customer_app: tuple[FastAPI, list[dict[str, Any]], AgentNativeSDK],
    master_key: str,
) -> None:
    """During overlap the still-valid old grant loses selection — the
    successor's credential is what goes over the wire (§7.4)."""
    client, store = plane
    customer, _, _sdk = customer_app
    _register_pull(client)
    g = _grant(client)  # valid CUSTOMER_KEY
    _bind_actuator(client.app, customer, store)

    r = client.post(
        f"/v1/actuate/grants/{g['grant_id']}/rotate",
        json={"secret": "ans_wrong_key", "overlap_seconds": 300},
        headers={"X-Admin-Token": BOOTSTRAP},
    )
    assert r.status_code == 200, r.text

    # if the old (valid) grant had been selected the SDK would have
    # accepted; the upstream rejection proves the successor credential
    # was used.
    r = _invoke(client, "rollback.record")
    assert r.json()["error_code"] == "ACTUATE_UPSTREAM_ERROR"
    assert "401" in r.json()["message"]


def test_rotate_zero_overlap_revokes_immediately(
    plane: Any, master_key: str
) -> None:
    client, _ = plane
    _register_pull(client)
    g = _grant(client)
    r = client.post(
        f"/v1/actuate/grants/{g['grant_id']}/rotate",
        json={"secret": CUSTOMER_KEY, "overlap_seconds": 0},
        headers={"X-Admin-Token": BOOTSTRAP},
    )
    assert r.status_code == 200, r.text
    assert r.json()["overlap_until"] is None
    listed = client.get(
        f"/v1/actuate/clusters/{CLUSTER}/grants",
        headers={"X-Admin-Token": BOOTSTRAP},
    ).json()["grants"]
    assert {x["grant_id"] for x in listed} == {r.json()["grant"]["grant_id"]}


def test_overlap_expiry_derived_not_scheduled(
    plane: Any,
    customer_app: tuple[FastAPI, list[dict[str, Any]], AgentNativeSDK],
    master_key: str,
) -> None:
    """A grant past its overlap window is inert — derived at read; no
    background sweep required (§7.4, same posture as approvals)."""
    client, store = plane
    customer, _, _sdk = customer_app
    _register_pull(client)
    g = _grant(client)
    _bind_actuator(client.app, customer, store)

    assert store.set_actuate_overlap(
        g["grant_id"],
        overlap_until="2000-01-01T00:00:00+00:00",
        actor="test",
    )
    listed = client.get(
        f"/v1/actuate/clusters/{CLUSTER}/grants",
        headers={"X-Admin-Token": BOOTSTRAP},
    ).json()["grants"]
    assert listed[0]["status"] == "expired"

    r = _invoke(client, "rollback.record")
    assert r.status_code == 403
    assert r.json()["error_code"] == "ACTUATE_ACTION_NOT_ALLOWED"


def test_rotate_rejects_non_active_grant(
    plane: Any, master_key: str
) -> None:
    client, _ = plane
    _register_pull(client)
    r = client.post(
        "/v1/actuate/grants/ag_nope/rotate",
        json={"secret": CUSTOMER_KEY},
        headers={"X-Admin-Token": BOOTSTRAP},
    )
    assert r.status_code == 404
    g = _grant(client)
    client.post(
        f"/v1/actuate/grants/{g['grant_id']}/suspend",
        headers={"X-Admin-Token": BOOTSTRAP},
    )
    r = client.post(
        f"/v1/actuate/grants/{g['grant_id']}/rotate",
        json={"secret": CUSTOMER_KEY},
        headers={"X-Admin-Token": BOOTSTRAP},
    )
    assert r.status_code == 409
    assert r.json()["error_code"] == "ACTUATE_GRANT_NOT_ROTATABLE"

    # a grant already rotating out cannot be rotated again
    g2 = _grant(client)
    client.post(
        f"/v1/actuate/grants/{g2['grant_id']}/rotate",
        json={"secret": CUSTOMER_KEY},
        headers={"X-Admin-Token": BOOTSTRAP},
    )
    r = client.post(
        f"/v1/actuate/grants/{g2['grant_id']}/rotate",
        json={"secret": CUSTOMER_KEY},
        headers={"X-Admin-Token": BOOTSTRAP},
    )
    assert r.status_code == 409


def test_revoke_all_is_rotate_on_leave(
    plane: Any,
    customer_app: tuple[FastAPI, list[dict[str, Any]], AgentNativeSDK],
    master_key: str,
) -> None:
    """§7.4 — departing operators' grants revoked in one sweep; every
    credential dies with its grant."""
    client, store = plane
    customer, _, _sdk = customer_app
    _register_pull(client)
    g1 = _grant(client)
    _grant(client, actions=["rollback.preview"])
    _bind_actuator(client.app, customer, store)

    r = client.post(
        f"/v1/actuate/clusters/{CLUSTER}/grants/revoke-all",
        headers={"X-Admin-Token": BOOTSTRAP},
    )
    assert r.status_code == 200, r.text
    assert r.json()["revoked"] == 2

    listed = client.get(
        f"/v1/actuate/clusters/{CLUSTER}/grants",
        headers={"X-Admin-Token": BOOTSTRAP},
    ).json()["grants"]
    assert listed == []
    assert store.get_pull_credential(g1["cred_id"]) is None

    r = _invoke(client, "rollback.record")
    assert r.status_code == 403
    assert r.json()["error_code"] == "ACTUATE_ACTION_NOT_ALLOWED"
