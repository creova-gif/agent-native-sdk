"""Operator sessions + RBAC — bootstrap, login/lockout, session expiry,
must_rotate gate, role enforcement, and admin-surface auth (spec §3,
T-16..T-19)."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi.testclient import TestClient

from conftest import BOOTSTRAP, batch, event, mint_key

ADMIN = {"X-Admin-Token": BOOTSTRAP}
OWNER_EMAIL = "owner@acme.dev"
def _bootstrap(client: TestClient, email: str = OWNER_EMAIL) -> str:
    r = client.post("/v1/auth/bootstrap", json={"email": email}, headers=ADMIN)
    assert r.status_code == 200, r.text
    return str(r.json()["secret"])


def _rotate(client: TestClient, secret: str) -> str:
    r = client.post("/v1/auth/rotate", json={"secret": secret})
    assert r.status_code == 200, r.text
    return str(r.json()["secret"])


def _owner_session(client: TestClient) -> str:
    """Bootstrap the first owner, rotate past must_rotate, leave the
    session cookie live; return the rotated owner secret."""
    client.cookies.clear()
    return _rotate(client, _bootstrap(client))


def _mint_user(client: TestClient, email: str, role: str) -> str:
    r = client.post("/v1/auth/users", json={"email": email, "role": role})
    assert r.status_code == 200, r.text
    return str(r.json()["secret"])


def _login(client: TestClient, email: str, secret: str) -> Any:
    client.cookies.clear()
    return client.post("/v1/auth/login", json={"email": email, "secret": secret})


def _active_session(
    client: TestClient, owner_secret: str, email: str, role: str
) -> str:
    """As the owner, mint a user; log in and rotate them so their session
    is fully live. Returns their rotated secret."""
    assert _login(client, OWNER_EMAIL, owner_secret).status_code == 200
    secret = _mint_user(client, email, role)
    assert _login(client, email, secret).status_code == 200
    return _rotate(client, secret)


def _bump_all_sessions(
    store: Any, *, last_active_at: str | None = None, expires_at: str | None = None
) -> None:
    conn: sqlite3.Connection = store._conn
    if last_active_at is not None:
        conn.execute("UPDATE sessions SET last_active_at = ?", (last_active_at,))
    if expires_at is not None:
        conn.execute("UPDATE sessions SET expires_at = ?", (expires_at,))
    conn.commit()


def _ago(**kwargs: Any) -> str:
    return (datetime.now(UTC) - timedelta(**kwargs)).isoformat()


def _audit_actions(store: Any) -> list[str]:
    conn: sqlite3.Connection = store._conn
    rows = conn.execute("SELECT action FROM operator_audit ORDER BY rowid").fetchall()
    return [r[0] for r in rows]


def test_bootstrap_requires_admin_token(plane: tuple[TestClient, Any]) -> None:
    client, _store = plane
    r = client.post("/v1/auth/bootstrap", json={"email": OWNER_EMAIL})
    assert r.status_code == 401
    assert r.json()["error_code"] == "ADMIN_AUTH_REQUIRED"


def test_bootstrap_single_use(plane: tuple[TestClient, Any]) -> None:
    client, _store = plane
    secret = _bootstrap(client)
    assert secret.startswith("ans_op_")
    r = client.post(
        "/v1/auth/bootstrap", json={"email": "second@acme.dev"}, headers=ADMIN
    )
    assert r.status_code == 409
    assert r.json()["error_code"] == "BOOTSTRAP_ALREADY_USED"


def test_must_rotate_gates_all_surfaces(plane: tuple[TestClient, Any]) -> None:
    """An unrotated admin-held credential authorizes nothing — not reads,
    not mutations (T-17). /me + /rotate are the only escape hatches."""
    client, _store = plane
    _bootstrap(client)  # session cookie live, must_rotate=1
    r = client.get("/v1/auth/me")
    assert r.status_code == 200
    assert r.json()["operator"]["must_rotate"] is True
    for method, url, kw in (
        ("GET", "/v1/clusters", {}),
        ("POST", "/v1/keys", {"json": {"org_id": "o"}}),
        (
            "POST",
            "/v1/pull/clusters",
            {"json": {"endpoint_url": "https://x.dev", "org_id": "o"}},
        ),
    ):
        r = client.request(method, url, **kw)
        assert r.status_code == 403, (url, r.text)
        assert r.json()["error_code"] == "PASSWORD_ROTATION_REQUIRED"


def test_rotate_reissues_session_and_secret(plane: tuple[TestClient, Any]) -> None:
    client, _store = plane
    secret = _bootstrap(client)
    r = client.post("/v1/auth/rotate", json={"secret": "wrong-secret"})
    assert r.status_code == 401
    new_secret = _rotate(client, secret)
    assert new_secret != secret
    assert _login(client, OWNER_EMAIL, secret).status_code == 401
    assert _login(client, OWNER_EMAIL, new_secret).status_code == 200


def test_login_failures_lock_after_five(plane: tuple[TestClient, Any]) -> None:
    client, _store = plane
    _owner_session(client)
    secret = _mint_user(client, "op@acme.dev", "operator")
    for _ in range(5):
        r = _login(client, "op@acme.dev", "bad-secret")
        assert r.status_code == 401
        assert r.json()["error_code"] == "AUTH_FAILED"
    # lockout binds even the CORRECT secret
    r = _login(client, "op@acme.dev", secret)
    assert r.status_code == 429
    assert r.json()["error_code"] == "AUTH_LOCKED"
    assert int(r.headers["retry-after"]) > 0
    # same generic envelope for unknown emails — no membership oracle
    r = _login(client, "ghost@acme.dev", "bad-secret")
    assert r.status_code == 401
    assert r.json()["error_code"] == "AUTH_FAILED"


def test_session_expiry(plane: tuple[TestClient, Any]) -> None:
    client, store = plane
    _owner_session(client)
    _bump_all_sessions(store, last_active_at=_ago(hours=13))
    r = client.get("/v1/auth/me")
    assert r.status_code == 401
    assert r.json()["error_code"] == "SESSION_EXPIRED"
    _bump_all_sessions(
        store,
        last_active_at=datetime.now(UTC).isoformat(),
        expires_at=_ago(seconds=1),
    )
    r = client.get("/v1/auth/me")
    assert r.status_code == 401
    assert r.json()["error_code"] == "SESSION_EXPIRED"


def test_rbac_matrix(plane: tuple[TestClient, Any]) -> None:
    client, _store = plane
    owner_secret = _owner_session(client)
    auditor_secret = _active_session(client, owner_secret, "aud@acme.dev", "auditor")
    operator_secret = _active_session(client, owner_secret, "op@acme.dev", "operator")

    # auditor: read yes, mutations no, user-admin no
    assert _login(client, "aud@acme.dev", auditor_secret).status_code == 200
    assert client.get("/v1/clusters").status_code == 200
    r = client.post("/v1/keys", json={"org_id": "o"})
    assert r.status_code == 403
    assert r.json()["error_code"] == "INSUFFICIENT_ROLE"
    assert (
        client.post(
            "/v1/auth/users", json={"email": "x@acme.dev", "role": "operator"}
        ).status_code
        == 403
    )

    # operator: mutations yes, user-admin no
    assert _login(client, "op@acme.dev", operator_secret).status_code == 200
    assert client.get("/v1/clusters").status_code == 200
    assert client.post("/v1/keys", json={"org_id": "o"}).status_code == 200
    assert (
        client.post(
            "/v1/auth/users", json={"email": "y@acme.dev", "role": "auditor"}
        ).status_code
        == 403
    )

    # owner: everything, including user admin
    assert _login(client, OWNER_EMAIL, owner_secret).status_code == 200
    assert client.get("/v1/auth/users").status_code == 200


def test_disable_and_role_change_revoke_sessions(
    plane: tuple[TestClient, Any],
) -> None:
    client, store = plane
    owner_secret = _owner_session(client)
    op_secret = _active_session(client, owner_secret, "op2@acme.dev", "operator")
    op_id = client.get("/v1/auth/me").json()["operator"]["operator_id"]

    # owner disables → the target's live session dies; login refused
    assert _login(client, OWNER_EMAIL, owner_secret).status_code == 200
    r = client.post(f"/v1/auth/users/{op_id}/disable")
    assert r.status_code == 200
    assert r.json()["revoked_sessions"] >= 1
    assert _login(client, "op2@acme.dev", op_secret).status_code == 401

    # re-enable, re-login, then a role change kills the live session
    assert _login(client, OWNER_EMAIL, owner_secret).status_code == 200
    assert client.post(f"/v1/auth/users/{op_id}/enable").status_code == 200
    assert _login(client, "op2@acme.dev", op_secret).status_code == 200
    op_cookie = client.cookies.get("ans_session")
    assert op_cookie is not None
    assert client.get("/v1/auth/me").status_code == 200
    assert _login(client, OWNER_EMAIL, owner_secret).status_code == 200
    client.post(f"/v1/auth/users/{op_id}/role", json={"role": "auditor"})
    r = client.get("/v1/auth/me", cookies={"ans_session": op_cookie})
    assert r.status_code == 401  # the role change revoked that session
    assert r.json()["error_code"] == "SESSION_REQUIRED"

    actions = _audit_actions(store)
    assert "operator.create" in actions
    assert "operator.disable" in actions
    assert "operator.enable" in actions
    assert "session.revoke_all" in actions


def test_logout_revokes_session(plane: tuple[TestClient, Any]) -> None:
    client, _store = plane
    _owner_session(client)
    assert client.get("/v1/auth/me").status_code == 200
    assert client.post("/v1/auth/logout").status_code == 200
    r = client.get("/v1/auth/me")
    assert r.status_code == 401
    assert r.json()["error_code"] == "SESSION_REQUIRED"


def test_session_read_sees_all_orgs(plane: tuple[TestClient, Any]) -> None:
    """Sessions read tenant-wide; org keys stay org-bound."""
    client, _store = plane
    key_a = mint_key(client, org_id="org-a", scopes=["ingest-read", "ingest-write"])
    key_b = mint_key(client, org_id="org-b", scopes=["ingest-read", "ingest-write"])
    for key, org in ((key_a, "org-a"), (key_b, "org-b")):
        r = client.post(
            "/v1/ingest/events",
            json=batch([event(f"ev-{org}", org_id=org)]),
            headers={"Authorization": f"Bearer {key}"},
        )
        assert r.status_code == 200, r.text
    _owner_session(client)
    r = client.get("/v1/orgs")
    assert {o["org_id"] for o in r.json()["orgs"]} == {"org-a", "org-b"}
    r = client.get("/v1/records?org_id=org-b")
    assert r.status_code == 200
    assert len(r.json()["records"]) == 1
    # org key stays bound — org-a's key cannot read org-b
    r = client.get("/v1/records?org_id=org-b", headers={"Authorization": f"Bearer {key_a}"})
    assert r.status_code == 403
    assert r.json()["error_code"] == "ORG_SCOPE_MISMATCH"


def test_admin_token_still_works_for_machines(plane: tuple[TestClient, Any]) -> None:
    client, _store = plane
    secret = mint_key(client)
    r = client.post(
        "/v1/ingest/events",
        json=batch([event("e-auth-1")]),
        headers={"Authorization": f"Bearer {secret}"},
    )
    assert r.status_code == 200
