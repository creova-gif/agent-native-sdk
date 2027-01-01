"""Pilot-request intake — public POST with IP window + owner-gated list."""

from __future__ import annotations

from conftest import BOOTSTRAP


def test_pilot_request_intake_and_list(plane) -> None:  # type: ignore[no-untyped-def]
    client, _ = plane

    # Public: no auth header required.
    r = client.post(
        "/v1/pilot-requests",
        json={
            "name": "Ada Lovelace",
            "email": "ada@analytical.dev",
            "company": "Engines Inc",
            "use_case": "Roll back agent mutations safely",
            "source": "site",
        },
    )
    assert r.status_code == 201
    rid = r.json()["request_id"]
    assert rid.startswith("pr_")

    # Validation still applies on the public surface.
    bad = client.post("/v1/pilot-requests", json={"name": "X", "email": "nope"})
    assert bad.status_code == 422

    # Listing requires an operator/admin credential.
    anon = client.get("/v1/pilot-requests")
    assert anon.status_code == 401
    listed = client.get(
        "/v1/pilot-requests", headers={"X-Admin-Token": BOOTSTRAP}
    ).json()["pilot_requests"]
    assert [p["request_id"] for p in listed] == [rid]
    assert listed[0]["email"] == "ada@analytical.dev"
    assert listed[0]["status"] == "new"


def test_pilot_request_rate_limit(plane) -> None:  # type: ignore[no-untyped-def]
    client, _ = plane
    client.app.state.pilot_rate_per_min = 2
    for i in range(2):
        r = client.post(
            "/v1/pilot-requests",
            json={"name": "N", "email": f"n{i}@x.dev"},
        )
        assert r.status_code == 201
    denied = client.post(
        "/v1/pilot-requests",
        json={"name": "N", "email": "n2@x.dev"},
    )
    assert denied.status_code == 429


def test_pilot_cors_preflight(plane) -> None:  # type: ignore[no-untyped-def]
    client, _ = plane
    client.app.state.pilot_cors_origin = "https://creova-gif.github.io"
    pre = client.options("/v1/pilot-requests")
    assert pre.status_code == 204
    assert pre.headers["access-control-allow-origin"] == "https://creova-gif.github.io"
    r = client.post(
        "/v1/pilot-requests",
        json={"name": "N", "email": "cors@x.dev"},
    )
    assert r.status_code == 201
    assert r.headers["access-control-allow-origin"] == "https://creova-gif.github.io"

    # No configured origin → no CORS headers emitted.
    client.app.state.pilot_cors_origin = None
    r2 = client.post("/v1/pilot-requests", json={"name": "N", "email": "plain@x.dev"})
    assert "access-control-allow-origin" not in r2.headers
