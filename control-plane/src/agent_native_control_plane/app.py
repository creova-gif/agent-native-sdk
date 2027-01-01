"""``create_app`` — the plane's FastAPI factory.

``PLANE_DSN`` selects the Postgres store (production); otherwise a local
SQLite file (dev/self-host-lite). ``PLANE_BOOTSTRAP_TOKEN`` guards the
key-admin endpoints. ``PLANE_SMTP_*`` (host/port/from/user/password/
starttls) enables ``mailto:`` alert destinations — the §7.8
customer-notification channel. ``PLANE_QUARANTINE_SECONDS`` (default
300) bounds how
long a PENDING event may sit before the read path reports it quarantined.
A ``Content-Length`` cap (default 5MB) backs §7.6's payload cap — a
``--max-http-buffer``-style limit belongs to the deploy layer too.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

from agent_native_control_plane.actuate import Actuator, create_actuate_router
from agent_native_control_plane.admin import create_admin_router
from agent_native_control_plane.alerts import (
    Alerter,
    create_alerts_router,
    smtp_from_env,
)
from agent_native_control_plane.auth import (
    InsufficientRole,
    OperatorAuthRequired,
    RotationRequired,
    SessionExpired,
    create_auth_router,
    operator_auth_error,
)
from agent_native_control_plane.billing import (
    BillingAuthRequired,
    billing_auth_error,
    create_billing_router,
)
from agent_native_control_plane.console import create_console_router
from agent_native_control_plane.errors import typed_error
from agent_native_control_plane.ingest import create_ingest_router
from agent_native_control_plane.pilot import create_pilot_router
from agent_native_control_plane.pull import (
    AdminAuthRequired,
    PullPoller,
    admin_auth_error,
    create_pull_router,
)
from agent_native_control_plane.read import create_read_router
from agent_native_control_plane.status import create_status_router
from agent_native_control_plane.store import PlaneStore

DEFAULT_QUARANTINE_SECONDS = 300.0
MAX_BODY_BYTES = 5 * 1024 * 1024
DEFAULT_INGEST_RATE_PER_MIN = 10_000


def store_from_env() -> PlaneStore:
    dsn = os.environ.get("PLANE_DSN")
    if dsn:
        from agent_native_control_plane.store import PostgresPlaneStore

        return PostgresPlaneStore(dsn)
    from agent_native_control_plane.store import SQLitePlaneStore

    return SQLitePlaneStore(os.environ.get("PLANE_SQLITE_PATH", "control_plane.db"))


def _cutoff(days: float) -> str:
    return (datetime.now(UTC) - timedelta(days=days)).isoformat()


@dataclass(frozen=True)
class _PlaneConfig:
    quarantine_seconds: float
    bootstrap_token: str
    fresh_seconds: float
    pull_interval: float
    ingest_rate_per_min: int
    retention_days: float
    audit_retention_days: float
    pilot_rate_per_min: int
    pilot_cors_origin: str | None
    audit_signing_key: str | None


def config_from_env() -> _PlaneConfig:
    return _PlaneConfig(
        quarantine_seconds=float(
            os.environ.get(
                "PLANE_QUARANTINE_SECONDS", str(DEFAULT_QUARANTINE_SECONDS)
            )
        ),
        bootstrap_token=os.environ.get("PLANE_BOOTSTRAP_TOKEN", ""),
        # §5.1/D30 — expected ingest cadence; a cluster whose last event
        # is older than this renders stale and gates mutation affordances.
        fresh_seconds=float(os.environ.get("PLANE_FRESH_SECONDS", "900")),
        pull_interval=float(
            os.environ.get("PLANE_PULL_INTERVAL_SECONDS", "0")
        ),
        # §7.6 — per-org ingest rate cap (events/min). In-memory fixed
        # window: correct for the single-process self-host artifact; a
        # multi-replica hosted deploy must move this to the store.
        ingest_rate_per_min=int(
            os.environ.get(
                "PLANE_INGEST_RATE_PER_MIN", str(DEFAULT_INGEST_RATE_PER_MIN)
            )
        ),
        # §7.2 retention — governance metadata 13mo, operator audit
        # 24mo; ≤0 disables that window's sweep.
        retention_days=float(os.environ.get("PLANE_RETENTION_DAYS", "395")),
        audit_retention_days=float(
            os.environ.get("PLANE_AUDIT_RETENTION_DAYS", "731")
        ),
        # Unauthenticated pilot-intake cap (requests/min per client IP).
        # 0 disables the cap; CORS origin None leaves the endpoint
        # same-origin only (no preflight headers emitted).
        pilot_rate_per_min=int(
            os.environ.get("PLANE_PILOT_RATE_PER_MIN", "5")
        ),
        pilot_cors_origin=os.environ.get("PLANE_PILOT_CORS_ORIGIN"),
        # §4.6/D11 — when set, export manifests carry an hmac-sha256
        # signature block over the canonical manifest (authenticity on
        # top of the integrity chain). Unset keeps unsigned exports.
        audit_signing_key=os.environ.get("PLANE_AUDIT_SIGNING_KEY"),
    )


async def _retention_sweep(
    store: PlaneStore, cfg: _PlaneConfig
) -> None:
    """§7.2 — prune governance metadata + operator audit past their
    windows. Runs once at open, then daily."""
    while True:
        if cfg.retention_days > 0:
            store.prune_events(before=_cutoff(cfg.retention_days))
        if cfg.audit_retention_days > 0:
            store.prune_operator_audit(
                before=_cutoff(cfg.audit_retention_days)
            )
        await asyncio.sleep(86400)


def _start_sweep(
    store: PlaneStore, cfg: _PlaneConfig
) -> asyncio.Task[None] | None:
    if cfg.retention_days <= 0 and cfg.audit_retention_days <= 0:
        return None
    return asyncio.create_task(_retention_sweep(store, cfg))


async def _stop_sweep(sweep: asyncio.Task[None] | None) -> None:
    if sweep is None:
        return
    sweep.cancel()
    with suppress(asyncio.CancelledError):
        await sweep


def create_app(store: PlaneStore | None = None) -> FastAPI:
    plane_store = store or store_from_env()
    cfg = config_from_env()
    puller = PullPoller(plane_store)
    actuator = Actuator(plane_store)
    alerter = Alerter(plane_store, smtp=smtp_from_env())
    poll_task: asyncio.Task[None] | None = None

    @asynccontextmanager
    async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
        nonlocal poll_task
        plane_store.open()
        sweep = _start_sweep(plane_store, cfg)
        if cfg.pull_interval > 0:
            poll_task = asyncio.create_task(
                puller.run_forever(cfg.pull_interval)
            )
        yield
        await _stop_sweep(sweep)
        await puller.stop()
        if poll_task is not None:
            await poll_task
        await puller.aclose()
        await actuator.aclose()
        await alerter.aclose()
        plane_store.close()

    app = FastAPI(title="agent-native-control-plane", lifespan=_lifespan)
    app.state.store = plane_store
    app.state.quarantine_seconds = cfg.quarantine_seconds
    app.state.bootstrap_token = cfg.bootstrap_token
    app.state.puller = puller
    app.state.actuator = actuator
    app.state.alerter = alerter
    app.state.fresh_seconds = cfg.fresh_seconds
    app.state.ingest_rate_per_min = cfg.ingest_rate_per_min
    app.state.ingest_windows = {}
    app.state.pilot_rate_per_min = cfg.pilot_rate_per_min
    app.state.audit_signing_key = cfg.audit_signing_key
    app.state.pilot_windows = {}
    app.state.pilot_cors_origin = cfg.pilot_cors_origin

    @app.middleware("http")
    async def _body_cap(request: Request, call_next):  # type: ignore[no-untyped-def]
        length = request.headers.get("content-length")
        if length and length.isdigit() and int(length) > MAX_BODY_BYTES:
            return typed_error(
                413, "PAYLOAD_TOO_LARGE",
                f"request body exceeds {MAX_BODY_BYTES} bytes.",
                retryable=False,
            )
        return await call_next(request)

    @app.get("/v1/health")
    async def health() -> Response:
        store_name = type(plane_store).__name__
        try:
            plane_store.list_pull_clusters()  # cheap store liveness probe
        except Exception as exc:  # store down — the healthcheck must say so
            return JSONResponse(
                status_code=503,
                content={
                    "status": "degraded",
                    "store": store_name,
                    "error": f"{type(exc).__name__}",
                },
            )
        return JSONResponse(
            status_code=200, content={"status": "ok", "store": store_name}
        )

    app.add_exception_handler(AdminAuthRequired, admin_auth_error)  # type: ignore[arg-type]
    app.add_exception_handler(BillingAuthRequired, billing_auth_error)  # type: ignore[arg-type]
    for exc in (OperatorAuthRequired, SessionExpired, InsufficientRole, RotationRequired):
        app.add_exception_handler(exc, operator_auth_error)  # type: ignore[arg-type]

    app.include_router(create_auth_router())
    app.include_router(create_billing_router())
    app.include_router(create_ingest_router())
    app.include_router(create_read_router())
    app.include_router(create_admin_router())
    app.include_router(create_pull_router())
    app.include_router(create_actuate_router())
    app.include_router(create_alerts_router())
    app.include_router(create_status_router())
    app.include_router(create_pilot_router())
    app.include_router(create_console_router())
    return app


__all__ = ["create_app", "store_from_env"]
