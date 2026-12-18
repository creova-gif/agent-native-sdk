"""Plane console shell — zero-build HTML surface + security headers."""

from __future__ import annotations


def test_console_serves_html(plane) -> None:  # type: ignore[no-untyped-def]
    client, _ = plane
    r = client.get("/console")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/html")
    body = r.text
    # the shell carries the login + app boot logic; auth happens client-side
    assert "ans_session" not in body  # cookie name isn't hardcoded client-side
    assert "/v1/auth/me" in body
    assert "/v1/auth/login" in body
    assert "/v1/keys" in body
    assert "/v1/clusters" in body
    assert "/v1/records" in body
    assert "/v1/approvals" in body
    assert "approvalsView" in body
    assert "/v1/events" in body
    assert "egressView" in body
    assert "connectView" in body
    assert "ceremonyAfterMint" in body
    assert "dead-air" in body or "dead" in body
    # alerts surface (spec 5.3) + settings view (spec 4.11)
    assert "/v1/alerts" in body
    assert "alertsView" in body
    assert "settingsView" in body
    assert "/v1/alerts/destinations" in body
    assert "deep_link" in body
    # manifests pane (§4.5) + audit export (§4.6) + §5.9 context links
    assert "manifestsPane" in body
    assert "manifest.get" in body
    assert "manifest.diff" in body
    assert "/v1/records/export" in body
    # §5.2 reversibility coverage + §5.1/D30 stale-data mutation rule
    assert "covText" in body
    assert "revPill" in body
    assert "staleGate" in body
    assert "reversibility_coverage" in body
    # §6.6 embedded diagnostics consumption (pull-gated actuate reads)
    assert "cluster.diagnostics" in body
    assert "cluster.health" in body
    assert "actions_by_reversibility" in body
    # §5.11/D35 accessibility & responsive
    assert "min-height:44px" in body
    assert ":focus-visible" in body
    assert "max-width: 767px" in body
    assert "data-label" in body
    assert "aria-hidden" in body
    # §5.7 PERSUADE track selection (config-priced, pre-paywall)
    assert "/v1/billing/tracks" in body
    assert "Choose a track" in body
    assert "metered_tiers" in body
    assert "flat_bands" in body
    # §5.8 dunning — grace/suspension banners in the Billing view
    assert "/v1/billing/dunning" in body
    assert "Dunning suspension" in body
    assert "grace remaining" in body
    # §7.4 effective-scope visibility + §7.8 degraded-ingest banner
    assert "actuate scope" in body
    assert "degraded-banner" in body
    # §7.4 rotation + rotate-on-leave
    assert "/rotate" in body
    assert "revoke-all" in body
    assert "rotate-on-leave" in body
    assert "overlap_until" in body
    # §7.7 reconciliation card
    assert "/v1/billing/reconciliation" in body
    assert "Reconciliation" in body


def test_console_security_headers(plane) -> None:  # type: ignore[no-untyped-def]
    client, _ = plane
    r = client.get("/console")
    csp = r.headers["content-security-policy"]
    assert "default-src 'none'" in csp
    assert "connect-src 'self'" in csp
    assert "frame-ancestors 'none'" in csp
    assert r.headers["x-frame-options"] == "DENY"
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["cache-control"] == "no-store"


def test_console_served_unauthenticated(plane) -> None:  # type: ignore[no-untyped-def]
    """The shell itself is not gated — the JS boots against /v1/auth/me and
    renders the login view when no session exists."""
    client, _ = plane
    assert client.get("/console").status_code == 200
    # and the API gate the shell depends on still denies without a session
    assert client.get("/v1/auth/me").status_code == 401


def test_health_ok(plane) -> None:  # type: ignore[no-untyped-def]
    client, _ = plane
    r = client.get("/v1/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"
    assert r.json()["store"] == "SQLitePlaneStore"


def test_health_degraded_on_store_failure(plane) -> None:  # type: ignore[no-untyped-def]
    client, store = plane

    def _boom(**kwargs):  # type: ignore[no-untyped-def]
        raise ConnectionError("db gone")

    store.list_pull_clusters = _boom  # type: ignore[method-assign]
    r = client.get("/v1/health")
    assert r.status_code == 503
    assert r.json()["status"] == "degraded"
