"""Public pilot-request intake (spec §7.8).

``POST /v1/pilot-requests`` is deliberately unauthenticated — the marketing
site posts to it — and is therefore the only public write surface on the
plane. It is rate-limited per client IP (in-memory fixed window, same
model as ``_rate_check`` in ``ingest``), field-bounded, and writes straight
to ``pilot_requests`` with no org/key materialization. CORS preflight is
emitted only when ``PLANE_PILOT_CORS_ORIGIN`` is configured, keeping the
default self-host deploy same-origin. ``GET /v1/pilot-requests`` is
owner/operator-gated via ``_admin_actor``.
"""

from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse, Response

from agent_native_control_plane.admin import _admin_actor
from agent_native_control_plane.errors import typed_error
from agent_native_control_plane.models import PilotRequestBody, PilotRequestInfo
from agent_native_control_plane.store import PilotRequestRow, PlaneStore

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _client_ip(request: Request) -> str:
    return request.client.host if request.client is not None else "unknown"


def _rate_check(request: Request) -> JSONResponse | None:
    limit: int = request.app.state.pilot_rate_per_min
    if limit <= 0:
        return None
    windows = request.app.state.pilot_windows
    now_ts = datetime.now(UTC).timestamp()
    start, used = windows.get(_client_ip(request), (now_ts, 0))
    if now_ts - start >= 60.0:
        start, used = now_ts, 0
    if used + 1 > limit:
        return typed_error(
            429, "PILOT_RATE_LIMITED",
            "Too many pilot requests from this address.",
            retryable=True,
            retry_after_seconds=int(60.0 - (now_ts - start)) + 1,
        )
    windows[_client_ip(request)] = (start, used + 1)
    return None


def _with_cors(request: Request, response: Response) -> Response:
    origin = request.app.state.pilot_cors_origin
    if origin:
        response.headers["Access-Control-Allow-Origin"] = origin
    return response


def _info(row: PilotRequestRow) -> PilotRequestInfo:
    return PilotRequestInfo(
        request_id=row.request_id,
        name=row.name,
        email=row.email,
        company=row.company,
        use_case=row.use_case,
        source=row.source,
        status=row.status,
        created_at=row.created_at,
    )


def create_pilot_router() -> APIRouter:
    router = APIRouter()

    @router.options("/v1/pilot-requests")
    async def pilot_preflight(request: Request) -> Response:
        origin = request.app.state.pilot_cors_origin
        if not origin:
            return Response(status_code=405)
        return Response(
            status_code=204,
            headers={
                "Access-Control-Allow-Origin": origin,
                "Access-Control-Allow-Methods": "POST, OPTIONS",
                "Access-Control-Allow-Headers": "content-type",
                "Access-Control-Max-Age": "600",
            },
        )

    @router.post("/v1/pilot-requests", status_code=201)
    async def submit_pilot_request(
        body: PilotRequestBody, request: Request
    ) -> object:
        limited = _rate_check(request)
        if limited is not None:
            return _with_cors(request, limited)
        email = body.email.strip()
        if not _EMAIL_RE.match(email):
            return _with_cors(
                request,
                typed_error(
                    422, "VALIDATION_FAILED",
                    "email must look like an email address.",
                    retryable=False,
                ),
            )
        store: PlaneStore = request.app.state.store
        row = store.create_pilot_request(
            request_id=f"pr_{uuid.uuid4().hex[:16]}",
            name=body.name.strip(),
            email=email,
            company=body.company.strip() if body.company else None,
            use_case=body.use_case.strip() if body.use_case else None,
            source=body.source.strip() if body.source else None,
            created_at=datetime.now(UTC).isoformat(),
        )
        return _with_cors(
            request,
            JSONResponse(
                status_code=201,
                content={"request_id": row.request_id, "status": "received"},
            ),
        )

    @router.get("/v1/pilot-requests")
    async def list_pilot_requests(
        request: Request,
        limit: Annotated[int, Query(ge=1, le=500)] = 100,
    ) -> dict[str, list[PilotRequestInfo]] | object:
        if _admin_actor(request) is None:
            return typed_error(
                401, "BOOTSTRAP_REQUIRED",
                "An operator session or X-Admin-Token is required.",
                retryable=False,
            )
        store: PlaneStore = request.app.state.store
        return {"pilot_requests": [_info(r) for r in store.list_pilot_requests(limit=limit)]}

    return router
