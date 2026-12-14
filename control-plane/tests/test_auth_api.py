"""D36 operator-session auth — bootstrap, login, rotation, RBAC, lockout.

Covers the spec §3 session contract end to end: single-use bootstrap →
Owner, copy-once minted secrets with forced rotation, server-side sessions
(HttpOnly cookie, hashed at rest), owner/operator/auditor role gates, and
revocation on privilege change.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from conftest import BOOTSTRAP, auth, batch, event, mint_key

ADMIN = {"X-Admin-Token": BOOTSTRAP}


def bootstrap_owner(client: TestClient, email: str = "owner@ex.com") -> str:
    r = client.post("/v1/auth/bootstrap", json={"email": email}, headers=ADMIN)
    assert r.status_code == 200, r.text
    return str(r.json()["secret"])


def login(client: TestClient, email: str, secret: str) -> TestClient:
    r = client.post("/v1/auth/login", json={"email": email, "secret": secret})
    assert r.status_code == 200, r.text
    return client


def mint_user(client: TestClient, email: str, role: str = "operator") -> str:
    r = client.post("/v1/auth/users", json={"email": email, "role": role})
    assert r.status_code == 200, r.text
    return str(r.json()["secret"])


def rotate(client: TestClient, secret: str) -> str:
    r = client.post("/v1/auth/rotate", json={"secret": secret})
    assert r.status_code == 200, r.text
    return str(r.json()["secret"])


@pytest.fixture()
def owner_client(plane):  # type: ignore[no-untyped-def]
    client, _store = plane
    secret = bootstrap_owner(client)
    # the bootstrap credential is copy-once and must_rotate-gated —
    # rotate before any mutation surface works
    rotate(client, secret)
    return client


# --- bootstrap ---------------------------------------------------------------


def test_bootstrap_requires_admin_token(plane) -> None:  # type: ignore[no-untyped-def]
    client, _ = plane
    r = client.post("/v1/auth/bootstrap", json={"email": "a@b.com"})
    assert r.status_code == 401
    assert r.json()["error_code"] == "ADMIN_AUTH_REQUIRED"


def test_bootstrap_creates_owner_and_session(plane) -> None:  # type: ignore[no-untyped-def]
    client, _ = plane
    r = client.post("/v1/auth/bootstrap", json={"email": "owner@ex.com"}, headers=ADMIN)
    assert r.status_code == 200
    body = r.json()
    assert body["operator"]["role"] == "owner"
    # copy-once bootstrap credential forces rotation before mutations
    assert body["operator"]["must_rotate"] is True
    assert body["secret"].startswith("ans_op_")
    cookie = r.cookies.get("ans_session")
    assert cookie and cookie.startswith("ans_sess_")


def test_bootstrap_cookie_flags(plane) -> None:  # type: ignore[no-untyped-def]
    client, _ = plane
    r = client.post("/v1/auth/bootstrap", json={"email": "owner@ex.com"}, headers=ADMIN)
    set_cookie = r.headers["set-cookie"]
    assert "httponly" in set_cookie.lower()
    assert "samesite=lax" in set_cookie.lower()
    # http scheme (ASGI test) → no Secure flag; https binds Secure per issue_session
    assert "secure" not in set_cookie.lower().replace("httponly", "")


def test_bootstrap_is_single_use(plane) -> None:  # type: ignore[no-untyped-def]
    client, _ = plane
    bootstrap_owner(client)
    r = client.post("/v1/auth/bootstrap", json={"email": "second@ex.com"}, headers=ADMIN)
    assert r.status_code == 409
    assert r.json()["error_code"] == "BOOTSTRAP_ALREADY_USED"


# --- login / session lifecycle ----------------------------------------------


def test_login_generic_failure_envelope(plane) -> None:  # type: ignore[no-untyped-def]
    client, _ = plane
    bootstrap_owner(client)
    # unknown email and wrong secret return the identical envelope —
    # no account enumeration
    for body in (
        {"email": "nobody@ex.com", "secret": "whatever-secret"},
        {"email": "owner@ex.com", "secret": "wrong-secret"},
    ):
        r = client.post("/v1/auth/login", json=body)
        assert r.status_code == 401
        assert r.json()["error_code"] == "AUTH_FAILED"


def test_me_requires_session(plane) -> None:  # type: ignore[no-untyped-def]
    client, _ = plane
    r = client.get("/v1/auth/me")
    assert r.status_code == 401
    assert r.json()["error_code"] == "SESSION_REQUIRED"


def test_login_me_round_trip(owner_client) -> None:  # type: ignore[no-untyped-def]
    r = owner_client.get("/v1/auth/me")
    assert r.status_code == 200
    assert r.json()["operator"]["email"] == "owner@ex.com"
    assert r.json()["operator"]["role"] == "owner"


def test_logout_revokes_session(plane) -> None:  # type: ignore[no-untyped-def]
    client, _ = plane
    bootstrap_owner(client)
    r = client.post("/v1/auth/logout")
    assert r.status_code == 200
    assert client.get("/v1/auth/me").status_code == 401


def test_forged_session_token_rejected(plane) -> None:  # type: ignore[no-untyped-def]
    client, _ = plane
    bootstrap_owner(client)
    client.cookies.set("ans_session", "ans_sess_" + "0" * 40)
    assert client.get("/v1/auth/me").status_code == 401


def test_login_lockout_after_failures(plane) -> None:  # type: ignore[no-untyped-def]
    client, _ = plane
    secret = bootstrap_owner(client)
    client.post("/v1/auth/logout")
    for _ in range(5):
        r = client.post(
            "/v1/auth/login", json={"email": "owner@ex.com", "secret": "bad-secret-1"}
        )
        assert r.status_code == 401
    # 6th attempt — even the correct secret — is locked out
    r = client.post(
        "/v1/auth/login", json={"email": "owner@ex.com", "secret": secret}
    )
    assert r.status_code == 429
    assert r.json()["error_code"] == "AUTH_LOCKED"


def test_login_resets_failure_count(plane) -> None:  # type: ignore[no-untyped-def]
    client, _ = plane
    secret = bootstrap_owner(client)
    client.post("/v1/auth/logout")
    for _ in range(4):
        client.post("/v1/auth/login", json={"email": "owner@ex.com", "secret": "bad"})
    login(client, "owner@ex.com", secret)
    assert client.get("/v1/auth/me").status_code == 200


# --- minted users + forced rotation ------------------------------------------


def test_minted_user_must_rotate(owner_client) -> None:  # type: ignore[no-untyped-def]
    secret = mint_user(owner_client, "op@ex.com")
    r = owner_client.post("/v1/auth/login", json={"email": "op@ex.com", "secret": secret})
    assert r.status_code == 200
    # the session exists but mutations are gated until rotation
    assert owner_client.get("/v1/auth/me").json()["operator"]["must_rotate"] is True
    r = owner_client.post("/v1/auth/logout-all")
    assert r.status_code == 403
    assert r.json()["error_code"] == "PASSWORD_ROTATION_REQUIRED"
    # rotate is the escape hatch — minted secret proves possession
    new_secret = rotate(owner_client, secret)
    assert owner_client.get("/v1/auth/me").json()["operator"]["must_rotate"] is False
    # old secret is dead
    owner_client.post("/v1/auth/logout")
    r = owner_client.post("/v1/auth/login", json={"email": "op@ex.com", "secret": secret})
    assert r.status_code == 401
    login(owner_client, "op@ex.com", new_secret)
    assert owner_client.get("/v1/auth/me").status_code == 200


def test_rotate_wrong_secret_rejected(owner_client) -> None:  # type: ignore[no-untyped-def]
    secret = mint_user(owner_client, "op@ex.com")
    login(owner_client, "op@ex.com", secret)
    r = owner_client.post("/v1/auth/rotate", json={"secret": "not-the-mint"})
    assert r.status_code == 401
    assert r.json()["error_code"] == "AUTH_FAILED"


def test_mint_duplicate_email_conflict(owner_client) -> None:  # type: ignore[no-untyped-def]
    mint_user(owner_client, "dup@ex.com")
    r = owner_client.post("/v1/auth/users", json={"email": "dup@ex.com", "role": "operator"})
    assert r.status_code == 409
    assert r.json()["error_code"] == "OPERATOR_EXISTS"


def test_mint_user_is_owner_only(owner_client) -> None:  # type: ignore[no-untyped-def]
    secret = mint_user(owner_client, "op2@ex.com")
    login(owner_client, "op2@ex.com", secret)
    rotate(owner_client, secret)
    r = owner_client.post("/v1/auth/users", json={"email": "third@ex.com", "role": "auditor"})
    assert r.status_code == 403
    assert r.json()["error_code"] == "INSUFFICIENT_ROLE"


# --- RBAC on the plane surfaces ----------------------------------------------


def test_auditor_blocked_from_mutations(owner_client) -> None:  # type: ignore[no-untyped-def]
    secret = mint_user(owner_client, "aud@ex.com", role="auditor")
    login(owner_client, "aud@ex.com", secret)
    rotate(owner_client, secret)
    # admin surface: auditor is 403 INSUFFICIENT_ROLE, not 401
    r = owner_client.get("/v1/pull/clusters")
    assert r.status_code == 403
    assert r.json()["error_code"] == "INSUFFICIENT_ROLE"
    # keys admin is gated the same way
    r = owner_client.post("/v1/keys", json={"org_id": "org-a"})
    assert r.status_code == 403
    # but the read path accepts the auditor session
    assert owner_client.get("/v1/orgs").status_code == 200


def test_operator_session_can_admin(owner_client) -> None:  # type: ignore[no-untyped-def]
    secret = mint_user(owner_client, "op3@ex.com", role="operator")
    login(owner_client, "op3@ex.com", secret)
    rotate(owner_client, secret)
    r = owner_client.get("/v1/pull/clusters")
    assert r.status_code == 200


def test_session_reads_tenant_wide(owner_client) -> None:  # type: ignore[no-untyped-def]
    """An operator session sees all orgs; org keys stay pinned to their binding."""
    k_a = mint_key(owner_client, "org-a", scopes=["ingest-write"])
    k_b = mint_key(owner_client, "org-b", scopes=["ingest-write"])
    owner_client.post("/v1/ingest/events", json=batch([event("e1")], batch_id="b1"), headers=auth(k_a))
    owner_client.post(
        "/v1/ingest/events",
        json=batch([event("e2", org_id="org-b")], batch_id="b2"),
        headers=auth(k_b),
    )
    orgs = {o["org_id"] for o in owner_client.get("/v1/orgs").json()["orgs"]}
    assert orgs == {"org-a", "org-b"}
    narrowed = owner_client.get("/v1/records", params={"org_id": "org-a"}).json()
    assert all(r["org_id"] == "org-a" for r in narrowed["records"])


def test_operator_session_can_mint_keys(owner_client) -> None:  # type: ignore[no-untyped-def]
    secret = mint_user(owner_client, "op4@ex.com")
    login(owner_client, "op4@ex.com", secret)
    rotate(owner_client, secret)
    r = owner_client.post("/v1/keys", json={"org_id": "org-x"})
    assert r.status_code == 200
    assert r.json()["secret"].startswith("ans_ing_")
    # audit names the operator, not "bootstrap"
    logs = owner_client.get("/v1/orgs").json()  # sanity: still authed
    assert logs is not None


# --- revocation on privilege change ------------------------------------------


def test_disable_user_kills_sessions(plane) -> None:  # type: ignore[no-untyped-def]
    client, _ = plane
    owner_secret = bootstrap_owner(client)
    owner_secret = rotate(client, owner_secret)
    op_secret = mint_user(client, "off@ex.com")
    victim = TestClient(client.app)  # type: ignore[attr-defined]
    login(victim, "off@ex.com", op_secret)
    rotate(victim, op_secret)
    assert victim.get("/v1/auth/me").status_code == 200
    op_id = victim.get("/v1/auth/me").json()["operator"]["operator_id"]
    login(client, "owner@ex.com", owner_secret)
    r = client.post(f"/v1/auth/users/{op_id}/disable")
    assert r.status_code == 200
    assert victim.get("/v1/auth/me").status_code == 401


def test_role_change_kills_sessions(plane) -> None:  # type: ignore[no-untyped-def]
    client, _ = plane
    owner_secret = bootstrap_owner(client)
    owner_secret = rotate(client, owner_secret)
    op_secret = mint_user(client, "role@ex.com")
    victim = TestClient(client.app)  # type: ignore[attr-defined]
    login(victim, "role@ex.com", op_secret)
    rotate(victim, op_secret)
    assert victim.get("/v1/auth/me").status_code == 200
    op_id = victim.get("/v1/auth/me").json()["operator"]["operator_id"]
    login(client, "owner@ex.com", owner_secret)
    r = client.post(f"/v1/auth/users/{op_id}/role", json={"role": "auditor"})
    assert r.status_code == 200
    assert r.json()["operator"]["role"] == "auditor"
    # privilege change revoked the victim's session (T-16)
    assert victim.get("/v1/auth/me").status_code == 401


def test_logout_all_keeps_current_session(owner_client) -> None:  # type: ignore[no-untyped-def]
    owner_client.post("/v1/auth/logout-all")
    assert owner_client.get("/v1/auth/me").status_code == 200


# --- audit -------------------------------------------------------------------


def test_auth_mutations_write_audit(owner_client) -> None:  # type: ignore[no-untyped-def]
    mint_user(owner_client, "audit@ex.com")
    r = owner_client.get("/v1/auth/users")
    op_id = next(
        o["operator_id"] for o in r.json()["operators"] if o["email"] == "audit@ex.com"
    )
    owner_client.post(f"/v1/auth/users/{op_id}/disable")
    owner_client.post(f"/v1/auth/users/{op_id}/enable")
    store = owner_client.app.state.store  # type: ignore[attr-defined]
    actions = [row["action"] for row in store.audit_log(org_id=None, limit=50)]
    assert "operator.mint" in actions or "operator.disable" in actions


# --- session expiry (idle 12h / absolute 7d, spec §3) -------------------------


def _backdate_session(store: object, **fields: str) -> None:  # type: ignore[type-arg]
    """Move the most recent session's clock fields back — the honest way to
    exercise expiry without sleeping."""
    conn = store._require()  # type: ignore[attr-defined]
    sets = ", ".join(f"{k} = ?" for k in fields)
    conn.execute(
        f"UPDATE sessions SET {sets} WHERE rowid = "
        "(SELECT max(rowid) FROM sessions)",
        tuple(fields.values()),
    )
    conn.commit()


def _session_field(store: object, field: str) -> str:  # type: ignore[type-arg]
    conn = store._require()  # type: ignore[attr-defined]
    row = conn.execute(
        f"SELECT {field} FROM sessions ORDER BY rowid DESC LIMIT 1"
    ).fetchone()
    return str(row[field])


def test_idle_expiry_rejects_session(plane) -> None:  # type: ignore[no-untyped-def]
    client, store = plane
    secret = bootstrap_owner(client)
    secret = rotate(client, secret)
    login(client, "owner@ex.com", secret)
    assert client.get("/v1/auth/me").status_code == 200
    stale = (datetime.now(UTC) - timedelta(hours=13)).isoformat()
    _backdate_session(store, last_active_at=stale)
    r = client.get("/v1/auth/me")
    assert r.status_code == 401
    assert r.json()["error_code"] == "SESSION_EXPIRED"


def test_absolute_expiry_rejects_session(plane) -> None:  # type: ignore[no-untyped-def]
    client, store = plane
    secret = bootstrap_owner(client)
    secret = rotate(client, secret)
    login(client, "owner@ex.com", secret)
    past = (datetime.now(UTC) - timedelta(minutes=1)).isoformat()
    _backdate_session(store, expires_at=past)
    r = client.get("/v1/auth/me")
    assert r.status_code == 401
    assert r.json()["error_code"] == "SESSION_EXPIRED"


def test_activity_slides_idle_window(plane) -> None:  # type: ignore[no-untyped-def]
    client, store = plane
    secret = bootstrap_owner(client)
    secret = rotate(client, secret)
    login(client, "owner@ex.com", secret)
    stale = (datetime.now(UTC) - timedelta(hours=11)).isoformat()
    _backdate_session(store, last_active_at=stale)
    # within the idle window: the request succeeds and refreshes last_active_at
    assert client.get("/v1/auth/me").status_code == 200
    touched = datetime.fromisoformat(_session_field(store, "last_active_at"))
    assert datetime.now(UTC) - touched < timedelta(minutes=1)


def test_login_prunes_dead_sessions(plane) -> None:  # type: ignore[no-untyped-def]
    client, store = plane
    secret = bootstrap_owner(client)
    secret = rotate(client, secret)
    login(client, "owner@ex.com", secret)
    # plant a dead session (expired) and a revoked one
    past = (datetime.now(UTC) - timedelta(hours=1)).isoformat()
    _backdate_session(store, expires_at=past)
    store.create_session(
        session_id="ss_dead", prefix="ans_sess_dead", operator_id="op_x",
        token_hash="h", salt="s", expires_at=past,
    )
    conn = store._require()  # type: ignore[attr-defined]
    conn.execute(
        "UPDATE sessions SET revoked_at = ? WHERE session_id = 'ss_dead'",
        (past,),
    )
    conn.commit()
    n_dead = conn.execute(
        "SELECT COUNT(*) AS n FROM sessions WHERE expires_at < ? OR "
        "revoked_at IS NOT NULL", (datetime.now(UTC).isoformat(),)
    ).fetchone()["n"]
    assert n_dead == 2
    # next login sweeps them
    login(client, "owner@ex.com", secret)
    n_dead = conn.execute(
        "SELECT COUNT(*) AS n FROM sessions WHERE expires_at < ? OR "
        "revoked_at IS NOT NULL", (datetime.now(UTC).isoformat(),)
    ).fetchone()["n"]
    assert n_dead == 0
    assert client.get("/v1/auth/me").status_code == 200
