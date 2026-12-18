"""``create_app`` — the plane's FastAPI factory.

``PLANE_DSN`` selects the Postgres store (production); otherwise a local
SQLite file (dev/self-host-lite). ``PLANE_BOOTSTRAP_TOKEN`` guards the
key-admin endpoints. ``PLANE_QUARANTINE_SECONDS`` (default 300) bounds how
long a PENDING event may sit before the read path reports it quarantined.
A ``Content-Length`` cap (default 5MB) backs §7.6's payload cap — a
``--max-http-buffer``-style limit belongs to the deploy layer too.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

from agent_native_control_plane.actuate import Actuator, create_actuate_router
from agent_native_control_plane.admin import create_admin_router
from agent_native_control_plane.alerts import Alerter, create_alerts_router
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
from agent_native_control_plane.pull import (
    AdminAuthRequired,
    PullPoller,
    admin_auth_error,
    create_pull_router,
)
from agent_native_control_plane.read import create_read_router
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


def create_app(store: PlaneStore | None = None) -> FastAPI:
    plane_store = store or store_from_env()
    quarantine_seconds = float(
        os.environ.get("PLANE_QUARANTINE_SECONDS", str(DEFAULT_QUARANTINE_SECONDS))
    )
    bootstrap_token = os.environ.get("PLANE_BOOTSTRAP_TOKEN", "")
    # §5.1/D30 — expected ingest cadence; a cluster whose last event is
    # older than this renders stale and gates mutation affordances.
    fresh_seconds = float(os.environ.get("PLANE_FRESH_SECONDS", "900"))

    pull_interval = float(os.environ.get("PLANE_PULL_INTERVAL_SECONDS", "0"))
    # §7.6 — per-org ingest rate cap (events/min). In-memory fixed
    # window: correct for the single-process self-host artifact; a
    # multi-replica hosted deploy must move this to the store.
    ingest_rate_per_min = int(
        os.environ.get(
            "PLANE_INGEST_RATE_PER_MIN", str(DEFAULT_INGEST_RATE_PER_MIN)
        )
    )
    puller = PullPoller(plane_store)
    actuator = Actuator(plane_store)
    alerter = Alerter(plane_store)
    poll_task: asyncio.Task[None] | None = None

    @asynccontextmanager
    async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
        nonlocal poll_task
        plane_store.open()
        if pull_interval > 0:
            poll_task = asyncio.create_task(puller.run_forever(pull_interval))
        yield
        await puller.stop()
        if poll_task is not None:
            await poll_task
        await puller.aclose()
        await actuator.aclose()
        await alerter.aclose()
        plane_store.close()

    app = FastAPI(title="agent-native-control-plane", lifespan=_lifespan)
    app.state.store = plane_store
    app.state.quarantine_seconds = quarantine_seconds
    app.state.bootstrap_token = bootstrap_token
    app.state.puller = puller
    app.state.actuator = actuator
    app.state.alerter = alerter
    app.state.fresh_seconds = fresh_seconds
    app.state.ingest_rate_per_min = ingest_rate_per_min
    app.state.ingest_windows = {}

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
    app.include_router(create_console_router())
    return app


__all__ = ["create_app", "store_from_env"]
