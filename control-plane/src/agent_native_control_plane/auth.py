"""Operator sessions + RBAC (D36, spec §3; threat model T-16..T-19).

Server-side sessions only — the browser never holds a bearer token.
``ans_session`` is a random opaque cookie (``ans_sess_…``), stored
hash+salt at rest, resolved via an indexed prefix + constant-time
compare (same construction as org keys). Idle 12h (sliding
``last_active_at``), absolute 7d (``expires_at``); sessions invalidate
on logout, disable, role change, secret rotation, and "log out all" —
privilege changes always reissue the cookie (T-16 fixation).

Operators authenticate with a copy-once ``ans_op_…`` secret. An
owner-minted credential is an invite credential — ``must_rotate`` forces
``POST /v1/auth/rotate`` before anything else, so a secret an admin once
saw never authorizes real work. The bootstrap path is single-use by
construction: it only runs while zero operators exist.

RBAC (enforced server-side, T-18): ``owner`` > ``operator`` > ``auditor``.
Read surfaces accept any live session; mutation surfaces (keys, pull
admin, actuate) accept ``owner``/``operator``; operator management is
``owner``-only. ``X-Admin-Token`` remains the machine bootstrap path.
"""

from __future__ import annotations

import hmac
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, Field

from agent_native_control_plane.errors import typed_error
from agent_native_control_plane.keys import hash_secret
from agent_native_control_plane.store import (
    OperatorRow,
    PlaneStore,
    SessionRow,
)

SESSION_COOKIE = "ans_session"
SESSION_PREFIX = "ans_sess_"
OPERATOR_PREFIX = "ans_op_"
TOKEN_PREFIX_LEN = 20
SESSION_IDLE_SECONDS = 12 * 3600
SESSION_ABSOLUTE_SECONDS = 7 * 24 * 3600
LOGIN_MAX_FAILURES = 5
LOGIN_LOCK_SECONDS = 15 * 60

ROLE_OWNER = "owner"
ROLE_OPERATOR = "operator"
ROLE_AUDITOR = "auditor"
ROLES = (ROLE_OWNER, ROLE_OPERATOR, ROLE_AUDITOR)


class OperatorAuthRequired(Exception):
    """No valid session — rendered ``SESSION_REQUIRED`` (401)."""


class SessionExpired(Exception):
    """Session existed but lapsed — rendered ``SESSION_EXPIRED`` (401)."""


class InsufficientRole(Exception):
    """Role floor unmet — rendered ``INSUFFICIENT_ROLE`` (403)."""


class RotationRequired(Exception):
    """``must_rotate`` set — rendered ``PASSWORD_ROTATION_REQUIRED`` (403)."""


def operator_auth_error(_request: Request, exc: Exception) -> object:
    if isinstance(exc, InsufficientRole):
        return typed_error(
            403, "INSUFFICIENT_ROLE",
            "This surface requires an owner or operator role.",
            retryable=False,
        )
    if isinstance(exc, RotationRequired):
        return typed_error(
            403, "PASSWORD_ROTATION_REQUIRED",
            "Rotate the minted operator credential before continuing — "
            "an admin-held secret must not authorize real work.",
            retryable=False,
        )
    if isinstance(exc, SessionExpired):
        return typed_error(
            401, "SESSION_EXPIRED",
            "The session expired (idle 12h or absolute 7d) — log in again.",
            retryable=True,
        )
    return typed_error(
        401, "SESSION_REQUIRED",
        "A valid operator session is required (POST /v1/auth/login).",
        retryable=False,
    )


def _now() -> datetime:
    return datetime.now(UTC)


def _new_operator_secret() -> str:
    return OPERATOR_PREFIX + secrets.token_hex(20)


def _new_session_token() -> str:
    return SESSION_PREFIX + secrets.token_hex(20)


def resolve_session(store: PlaneStore, token: str) -> tuple[SessionRow, OperatorRow] | None:
    """Resolve a presented session token to (session, operator) or None.

    Prefix-indexed lookup + constant-time compare; the token is never
    stored — only its salted hash.
    """
    if not token.startswith(SESSION_PREFIX) or len(token) <= TOKEN_PREFIX_LEN:
        return None
    session = store.find_session_by_prefix(token[:TOKEN_PREFIX_LEN])
    if session is None or session.revoked_at is not None:
        return None
    if not hmac.compare_digest(session.token_hash, hash_secret(token, session.salt)):
        return None
    operator = store.get_operator(session.operator_id)
    if operator is None or operator.disabled_at is not None:
        return None
    return session, operator


def _parse(ts: str) -> datetime:
    return datetime.fromisoformat(ts)


def _admin_token(request: Request) -> str | None:
    """``X-Admin-Token`` bootstrap credential → ``"bootstrap"`` or None."""
    token = request.app.state.bootstrap_token
    if not token:
        return None
    presented = request.headers.get("x-admin-token", "")
    if presented and hmac.compare_digest(token, presented):
        return "bootstrap"
    return None


def _resolve_strict(request: Request) -> tuple[SessionRow, OperatorRow]:
    """Session cookie → (session, operator) or a typed raise.

    A lapsed session reports ``SESSION_EXPIRED`` (the UI's session-expired
    interstitial, spec §4.1); absent/forged reports ``SESSION_REQUIRED``."""
    store: PlaneStore = request.app.state.store
    token = request.cookies.get(SESSION_COOKIE)
    if token is None:
        raise OperatorAuthRequired
    resolved = resolve_session(store, token)
    if resolved is None:
        raise OperatorAuthRequired
    session, operator = resolved
    now = _now()
    if _parse(session.expires_at) <= now:
        raise SessionExpired
    if now - _parse(session.last_active_at) > timedelta(seconds=SESSION_IDLE_SECONDS):
        raise SessionExpired
    store.touch_session(session.session_id, last_active_at=now.isoformat())
    return session, operator


def operator_from_request(request: Request) -> tuple[SessionRow, OperatorRow] | None:
    """Non-raising variant — used where session auth is additive
    (``require_admin`` / ``require_read_key`` accept it or fall through)."""
    try:
        return _resolve_strict(request)
    except (OperatorAuthRequired, SessionExpired):
        return None


async def require_operator(request: Request) -> OperatorRow:
    _session, operator = _resolve_strict(request)
    if operator.must_rotate:
        raise RotationRequired
    return operator


async def require_operator_pre_rotate(request: Request) -> OperatorRow:
    """The rotate/logout/me escape hatch — skips the must_rotate gate."""
    return _resolve_strict(request)[1]


async def require_owner(request: Request) -> OperatorRow:
    operator = await require_operator(request)
    if operator.role != ROLE_OWNER:
        raise InsufficientRole
    return operator


def issue_session(request: Request, response: Response, operator_id: str) -> SessionRow:
    """Create a server-side session and set the cookie. ``Secure`` binds
    to the request scheme — https in production, plain for ASGI tests."""
    store: PlaneStore = request.app.state.store
    store.prune_sessions(before=_now().isoformat())
    token = _new_session_token()
    salt = secrets.token_hex(16)
    expires = (_now() + timedelta(seconds=SESSION_ABSOLUTE_SECONDS)).isoformat()
    session = store.create_session(
        session_id=f"ss_{uuid.uuid4().hex[:12]}",
        prefix=token[:TOKEN_PREFIX_LEN],
        operator_id=operator_id,
        token_hash=hash_secret(token, salt),
        salt=salt,
        expires_at=expires,
    )
    response.set_cookie(
        SESSION_COOKIE,
        token,
        httponly=True,
        secure=request.url.scheme == "https",
        samesite="lax",
        max_age=SESSION_ABSOLUTE_SECONDS,
        path="/",
    )
    return session


def clear_session_cookie(response: Response) -> None:
    response.delete_cookie(SESSION_COOKIE, path="/")


class _BootstrapBody(BaseModel):
    email: str = Field(min_length=3, max_length=320)


class _LoginBody(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    secret: str = Field(min_length=8)


class _RotateBody(BaseModel):
    secret: str = Field(min_length=8)


class _MintUserBody(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    role: str = Field(pattern="^(owner|operator|auditor)$")


class _RoleBody(BaseModel):
    role: str = Field(pattern="^(owner|operator|auditor)$")


def _operator_info(row: OperatorRow) -> dict[str, Any]:
    return {
        "operator_id": row.operator_id,
        "email": row.email,
        "role": row.role,
        "created_at": row.created_at,
        "last_login_at": row.last_login_at,
        "disabled_at": row.disabled_at,
        "must_rotate": bool(row.must_rotate),
    }


def _issue_operator_secret(
    store: PlaneStore, *, email: str, role: str, actor: str, must_rotate: int
) -> tuple[OperatorRow, str]:
    secret = _new_operator_secret()
    salt = secrets.token_hex(16)
    row = store.create_operator(
        operator_id=f"op_{uuid.uuid4().hex[:12]}",
        email=email,
        role=role,
        secret_hash=hash_secret(secret, salt),
        salt=salt,
        actor=actor,
        must_rotate=must_rotate,
    )
    return row, secret


def _verify_operator_secret(row: OperatorRow, secret: str) -> bool:
    return hmac.compare_digest(row.secret_hash, hash_secret(secret, row.salt))


def create_auth_router() -> APIRouter:
    router = APIRouter()

    @router.post("/v1/auth/bootstrap")
    async def bootstrap(
        request: Request, response: Response, body: _BootstrapBody
    ) -> object:
        """Create the first Owner — single-use (X-Admin-Token, only while
        zero operators exist). Spec §3 self-host bootstrap path."""
        actor = _admin_token(request)
        if actor is None:
            return typed_error(
                401, "ADMIN_AUTH_REQUIRED",
                "X-Admin-Token bootstrap credential is required.",
                retryable=False,
            )
        store: PlaneStore = request.app.state.store
        secret = _new_operator_secret()
        salt = secrets.token_hex(16)
        row = store.bootstrap_owner(
            operator_id=f"op_{uuid.uuid4().hex[:12]}",
            email=body.email,
            secret_hash=hash_secret(secret, salt),
            salt=salt,
            actor=actor,
        )
        if row is None:
            return typed_error(
                409, "BOOTSTRAP_ALREADY_USED",
                "Bootstrap already ran — owner-minted invites create "
                "additional operators.",
                retryable=False,
            )
        issue_session(request, response, row.operator_id)
        return {
            "operator": _operator_info(row),
            "secret": secret,
            "secret_warning": "Copy-once: this credential cannot be retrieved "
            "again and must be rotated on first login.",
        }

    @router.post("/v1/auth/login")
    async def login(
        request: Request, response: Response, body: _LoginBody
    ) -> object:
        store: PlaneStore = request.app.state.store
        row = store.get_operator_by_email(body.email)
        now = _now()
        if (
            row is not None
            and row.locked_until is not None
            and _parse(row.locked_until) > now
        ):
            retry_after = int((_parse(row.locked_until) - now).total_seconds())
            return typed_error(
                429, "AUTH_LOCKED",
                "Too many failed attempts — retry after the lock window.",
                retryable=True,
                retry_after_seconds=retry_after,
            )
        ok = (
            row is not None
            and row.disabled_at is None
            and _verify_operator_secret(row, body.secret)
        )
        if row is not None:
            attempts = 0 if ok else row.failed_attempts + 1
            locked_until = (
                (now + timedelta(seconds=LOGIN_LOCK_SECONDS)).isoformat()
                if attempts >= LOGIN_MAX_FAILURES
                else None
            )
            store.record_login_result(
                row.operator_id, at=now.isoformat(), ok=ok,
                failed_attempts=attempts, locked_until=locked_until,
            )
        if not ok or row is None:
            # generic envelope — never reveal whether the email exists
            return typed_error(
                401, "AUTH_FAILED",
                "Invalid credentials.",
                retryable=True,
            )
        issue_session(request, response, row.operator_id)
        return {"operator": _operator_info(row)}

    @router.post("/v1/auth/logout")
    async def logout(request: Request, response: Response) -> object:
        resolved = operator_from_request(request)
        if resolved is not None:
            session, _op = resolved
            request.app.state.store.revoke_session(
                session.session_id, revoked_at=_now().isoformat(),
                actor=_op.email,
            )
        clear_session_cookie(response)
        return {"logged_out": True}

    @router.get("/v1/auth/me")
    async def me(
        operator: Annotated[OperatorRow, Depends(require_operator_pre_rotate)],
    ) -> object:
        return {"operator": _operator_info(operator)}

    @router.post("/v1/auth/rotate")
    async def rotate(
        request: Request,
        response: Response,
        operator: Annotated[OperatorRow, Depends(require_operator_pre_rotate)],
        body: _RotateBody,
    ) -> object:
        """Self-service credential rotation — the only mutation surface
        allowed while ``must_rotate`` is set. Reissues the session (T-16)."""
        if not _verify_operator_secret(operator, body.secret):
            return typed_error(
                401, "AUTH_FAILED", "Invalid credentials.", retryable=True,
            )
        store: PlaneStore = request.app.state.store
        new_secret = _new_operator_secret()
        salt = secrets.token_hex(16)
        store.set_operator_secret(
            operator.operator_id,
            secret_hash=hash_secret(new_secret, salt),
            salt=salt,
            must_rotate=0,
            actor=operator.email,
        )
        # privilege change → all prior sessions die, fresh one issues
        store.revoke_sessions_for_operator(
            operator.operator_id, revoked_at=_now().isoformat(),
            actor=operator.email,
        )
        issue_session(request, response, operator.operator_id)
        return {
            "operator": _operator_info(
                store.get_operator(operator.operator_id) or operator
            ),
            "secret": new_secret,
            "secret_warning": "Copy-once: this credential cannot be "
            "retrieved again.",
        }

    @router.post("/v1/auth/logout-all")
    async def logout_all(
        request: Request,
        response: Response,
        operator: Annotated[OperatorRow, Depends(require_operator)],
    ) -> object:
        store: PlaneStore = request.app.state.store
        current = operator_from_request(request)
        revoked = store.revoke_sessions_for_operator(
            operator.operator_id, revoked_at=_now().isoformat(),
            actor=operator.email,
            except_session_id=current[0].session_id if current else None,
        )
        return {"revoked_sessions": revoked}

    @router.get("/v1/auth/users")
    async def list_users(
        request: Request,
        _owner: Annotated[OperatorRow, Depends(require_owner)],
    ) -> object:
        store: PlaneStore = request.app.state.store
        return {
            "operators": [_operator_info(r) for r in store.list_operators()]
        }

    @router.post("/v1/auth/users")
    async def mint_user(
        request: Request,
        owner: Annotated[OperatorRow, Depends(require_owner)],
        body: _MintUserBody,
    ) -> object:
        """Owner mints an operator credential — the invite path. The
        minted secret is email-bound to the created row and forces
        ``must_rotate`` on first login (T-17)."""
        store: PlaneStore = request.app.state.store
        if store.get_operator_by_email(body.email) is not None:
            return typed_error(
                409, "OPERATOR_EXISTS",
                "An operator already exists for that email.",
                retryable=False,
            )
        row, secret = _issue_operator_secret(
            store, email=body.email, role=body.role,
            actor=owner.email, must_rotate=1,
        )
        return {
            "operator": _operator_info(row),
            "secret": secret,
            "secret_warning": "Copy-once: hand this to the operator; they "
            "must rotate it on first login.",
        }

    def _find(request: Request, operator_id: str) -> OperatorRow | None:
        store: PlaneStore = request.app.state.store
        return store.get_operator(operator_id)

    @router.post("/v1/auth/users/{operator_id}/disable")
    async def disable_user(
        request: Request,
        owner: Annotated[OperatorRow, Depends(require_owner)],
        operator_id: str,
    ) -> object:
        target = _find(request, operator_id)
        if target is None:
            return typed_error(
                404, "OPERATOR_NOT_FOUND", "No such operator.", retryable=False
            )
        store: PlaneStore = request.app.state.store
        store.set_operator_disabled(
            operator_id, disabled_at=_now().isoformat(), actor=owner.email
        )
        revoked = store.revoke_sessions_for_operator(
            operator_id, revoked_at=_now().isoformat(), actor=owner.email
        )
        return {"operator": _operator_info(store.get_operator(operator_id) or target),
                "revoked_sessions": revoked}

    @router.post("/v1/auth/users/{operator_id}/enable")
    async def enable_user(
        request: Request,
        owner: Annotated[OperatorRow, Depends(require_owner)],
        operator_id: str,
    ) -> object:
        target = _find(request, operator_id)
        if target is None:
            return typed_error(
                404, "OPERATOR_NOT_FOUND", "No such operator.", retryable=False
            )
        request.app.state.store.set_operator_disabled(
            operator_id, disabled_at=None, actor=owner.email
        )
        return {
            "operator": _operator_info(
                request.app.state.store.get_operator(operator_id) or target
            )
        }

    @router.post("/v1/auth/users/{operator_id}/role")
    async def set_role(
        request: Request,
        owner: Annotated[OperatorRow, Depends(require_owner)],
        operator_id: str,
        body: _RoleBody,
    ) -> object:
        target = _find(request, operator_id)
        if target is None:
            return typed_error(
                404, "OPERATOR_NOT_FOUND", "No such operator.", retryable=False
            )
        # role change kills all sessions — T-16 re-authentication on
        # privilege change happens inside set_operator_role
        request.app.state.store.set_operator_role(
            operator_id, role=body.role, actor=owner.email
        )
        return {
            "operator": _operator_info(
                request.app.state.store.get_operator(operator_id) or target
            )
        }

    @router.post("/v1/auth/users/{operator_id}/logout-all")
    async def user_logout_all(
        request: Request,
        owner: Annotated[OperatorRow, Depends(require_owner)],
        operator_id: str,
    ) -> object:
        target = _find(request, operator_id)
        if target is None:
            return typed_error(
                404, "OPERATOR_NOT_FOUND", "No such operator.", retryable=False
            )
        revoked = request.app.state.store.revoke_sessions_for_operator(
            operator_id, revoked_at=_now().isoformat(), actor=owner.email
        )
        return {"revoked_sessions": revoked}

    return router


__all__ = [
    "InsufficientRole",
    "OperatorAuthRequired",
    "ROLE_AUDITOR",
    "ROLE_OPERATOR",
    "ROLE_OWNER",
    "RotationRequired",
    "SessionExpired",
    "SESSION_COOKIE",
    "create_auth_router",
    "operator_auth_error",
    "operator_from_request",
    "require_operator",
    "require_operator_pre_rotate",
    "require_owner",
]
