"""Pull leg — hosted-assist + self-host topology (D12, spec §6.2, §7.4).

The plane polls ``GET /v1/records?org_id&since_seq&limit`` on a
customer-reachable plane instance and re-ingests each record through the
same ``insert_event_batch`` dedupe path the push endpoint uses — event_uuid
idempotency makes re-polls no-ops, and the ``since_seq`` watermark is
forward-only so a stale poll can never rewind the sync position.

Pull credentials are bearer secrets the plane must *present*, so they are
stored AES-256-GCM-encrypted under ``PLANE_PULL_MASTER_KEY`` (urlsafe-base64
32 bytes) — the spec's KMS-encrypted-at-rest option (§7.4). Registration,
suspend, resume, and deregistration write operator_audit rows (§6.5).
Pull endpoints are operator-registered customer addresses — private/VPC
addresses are the expected case here, not an SSRF threat.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import os
import uuid
from contextlib import suppress
from datetime import UTC, datetime
from typing import Annotated, Any
from urllib.parse import urlparse

import httpx
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from agent_native_control_plane.auth import (
    ROLE_AUDITOR,
    InsufficientRole,
    RotationRequired,
    _admin_token,
    operator_from_request,
)
from agent_native_control_plane.errors import typed_error
from agent_native_control_plane.models import (
    EGRESS_SCHEMA_VERSION,
    IngestEvent,
    PollStats,
    PullClusterInfo,
    RecordsPage,
)
from agent_native_control_plane.store import PlaneStore, PullClusterRow

_ENV_MASTER_KEY = "PLANE_PULL_MASTER_KEY"
DEFAULT_PAGE_LIMIT = 500
POLL_BATCH_PREFIX = "pull:"


class PullSecretsUnavailable(RuntimeError):
    """No ``PLANE_PULL_MASTER_KEY`` configured — credentials cannot be
    stored or decrypted; pull registration is unavailable, not degraded."""


def _master_key() -> bytes:
    raw = os.environ.get(_ENV_MASTER_KEY, "")
    if not raw:
        raise PullSecretsUnavailable(
            f"{_ENV_MASTER_KEY} is not set — generate one with "
            "`python -c \"import secrets, base64; "
            "print(base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())\"`"
        )
    try:
        key = base64.urlsafe_b64decode(raw)
    except binascii.Error as exc:
        raise PullSecretsUnavailable(
            f"{_ENV_MASTER_KEY} is not valid urlsafe base64."
        ) from exc
    if len(key) != 32:
        raise PullSecretsUnavailable(
            f"{_ENV_MASTER_KEY} must decode to 32 bytes, got {len(key)}."
        )
    return key


def encrypt_secret(secret: str) -> tuple[str, str]:
    """``(secret_enc, nonce)`` — both urlsafe-base64."""
    aes = AESGCM(_master_key())
    nonce = os.urandom(12)
    enc = aes.encrypt(nonce, secret.encode("utf-8"), None)
    return (
        base64.urlsafe_b64encode(enc).decode(),
        base64.urlsafe_b64encode(nonce).decode(),
    )


def decrypt_secret(secret_enc: str, nonce: str) -> str:
    aes = AESGCM(_master_key())
    return aes.decrypt(
        base64.urlsafe_b64decode(nonce),
        base64.urlsafe_b64decode(secret_enc),
        None,
    ).decode("utf-8")


def _utcnow() -> str:
    return datetime.now(UTC).isoformat()


def _to_ingest_event(record: dict[str, Any]) -> IngestEvent:
    """A pulled ``PlaneRecord`` re-serializes as an ingest event — dedupe
    by event_uuid makes resync idempotent."""
    return IngestEvent(
        event_uuid=record["event_uuid"],
        schema_version=EGRESS_SCHEMA_VERSION,
        kind=record["kind"],
        state=record["state"],
        org_id=record["org_id"],
        cluster_instance_id=record["cluster_instance_id"],
        cluster_id=record["cluster_id"],
        occurred_at=record["occurred_at"],
        idempotency_key=record.get("idempotency_key"),
        record_seq=record.get("record_seq"),
        payload=record.get("payload") or {},
    )


class PullPoller:
    """Watermark-resuming puller — one instance per hosted plane.

    ``http`` is injectable so tests can bind an ``ASGITransport`` client
    to a second plane app without a real listener.
    """

    def __init__(
        self,
        store: PlaneStore,
        *,
        http: httpx.AsyncClient | None = None,
        page_limit: int = DEFAULT_PAGE_LIMIT,
    ) -> None:
        self._store = store
        self._http = http
        self._page_limit = page_limit
        self._stopped = asyncio.Event()

    async def aclose(self) -> None:
        if self._http is not None:
            await self._http.aclose()

    async def stop(self) -> None:
        self._stopped.set()

    async def _client(self) -> httpx.AsyncClient:
        if self._http is None:
            self._http = httpx.AsyncClient(timeout=10.0)
        return self._http

    async def poll_cluster(self, reg: PullClusterRow) -> PollStats:
        if reg.status != "active":
            return PollStats(
                cluster_id=reg.cluster_id, pages=0, events_ingested=0,
                events_deduped=0, watermark=reg.since_seq,
                status=reg.status, error=None,
            )
        cred = self._store.get_pull_credential(reg.cred_id)
        if cred is None:
            self._store.set_pull_status(
                reg.cluster_id, status="error", actor="pull-poller"
            )
            self._store.report_pull(
                cluster_id=reg.cluster_id, watermark=None,
                polled_at=_utcnow(), last_error="pull credential revoked",
            )
            return PollStats(
                cluster_id=reg.cluster_id, pages=0, events_ingested=0,
                events_deduped=0, watermark=reg.since_seq,
                status="error", error="pull credential revoked",
            )
        secret = decrypt_secret(cred.secret_enc, cred.nonce)
        http = await self._client()
        since = reg.since_seq
        pages = ingested = deduped = 0
        while True:
            try:
                resp = await http.get(
                    f"{reg.endpoint_url}/v1/records",
                    params={
                        "org_id": reg.org_id,
                        "since_seq": since,
                        "limit": self._page_limit,
                    },
                    headers={"authorization": f"Bearer {secret}"},
                )
            except httpx.HTTPError as exc:
                self._store.report_pull(
                    cluster_id=reg.cluster_id, watermark=None,
                    polled_at=_utcnow(),
                    last_error=f"transport: {exc.__class__.__name__}",
                )
                return PollStats(
                    cluster_id=reg.cluster_id, pages=pages,
                    events_ingested=ingested, events_deduped=deduped,
                    watermark=since, status="error",
                    error=f"transport: {exc.__class__.__name__}",
                )
            if resp.status_code == 401:
                self._store.set_pull_status(
                    reg.cluster_id, status="error", actor="pull-poller"
                )
                self._store.report_pull(
                    cluster_id=reg.cluster_id, watermark=None,
                    polled_at=_utcnow(), last_error="pull auth rejected (401)",
                )
                return PollStats(
                    cluster_id=reg.cluster_id, pages=pages,
                    events_ingested=ingested, events_deduped=deduped,
                    watermark=since, status="error",
                    error="pull auth rejected (401)",
                )
            if resp.status_code != 200:
                self._store.report_pull(
                    cluster_id=reg.cluster_id, watermark=None,
                    polled_at=_utcnow(),
                    last_error=f"records endpoint returned {resp.status_code}",
                )
                return PollStats(
                    cluster_id=reg.cluster_id, pages=pages,
                    events_ingested=ingested, events_deduped=deduped,
                    watermark=since, status="error",
                    error=f"records endpoint returned {resp.status_code}",
                )
            page = RecordsPage(**resp.json())
            if not page.records:
                break
            stats = self._store.insert_event_batch(
                batch_id=f"{POLL_BATCH_PREFIX}{reg.cluster_id}:{uuid.uuid4().hex[:12]}",
                cluster_instance_id=reg.cluster_id,
                events=[_to_ingest_event(r.model_dump()) for r in page.records],
            )
            ingested += stats.inserted + stats.transitioned
            deduped += stats.deduped
            seqs = [r.record_seq for r in page.records if r.record_seq is not None]
            watermark = page.next_since_seq if page.next_since_seq is not None else (
                max(seqs) if seqs else None
            )
            if watermark is None:
                self._store.report_pull(
                    cluster_id=reg.cluster_id, watermark=None,
                    polled_at=_utcnow(),
                    last_error="records page carried no watermark",
                )
                return PollStats(
                    cluster_id=reg.cluster_id, pages=pages + 1,
                    events_ingested=ingested, events_deduped=deduped,
                    watermark=since, status="error",
                    error="records page carried no watermark",
                )
            self._store.report_pull(
                cluster_id=reg.cluster_id, watermark=watermark,
                polled_at=_utcnow(), last_error=None,
            )
            since = watermark
            pages += 1
            if len(page.records) < self._page_limit:
                break
        return PollStats(
            cluster_id=reg.cluster_id, pages=pages,
            events_ingested=ingested, events_deduped=deduped,
            watermark=since, status="ok", error=None,
        )

    async def run_once(self) -> list[PollStats]:
        out = []
        for reg in self._store.list_pull_clusters():
            out.append(await self.poll_cluster(reg))
        return out

    async def run_forever(self, interval_seconds: float) -> None:
        while not self._stopped.is_set():
            await self.run_once()
            with suppress(TimeoutError):
                await asyncio.wait_for(
                    self._stopped.wait(), timeout=interval_seconds
                )


class RegisterPullBody(BaseModel):
    cluster_id: str = Field(min_length=1, max_length=128)
    org_id: str = Field(min_length=1, max_length=128)
    endpoint_url: str = Field(min_length=1, max_length=512)
    secret: str = Field(min_length=8, max_length=256)
    actor: str = "bootstrap"


def _valid_endpoint(url: str) -> bool:
    parsed = urlparse(url)
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)


def _info(row: PullClusterRow) -> PullClusterInfo:
    return PullClusterInfo(
        cluster_id=row.cluster_id,
        org_id=row.org_id,
        endpoint_url=row.endpoint_url,
        status=row.status,
        since_seq=row.since_seq,
        last_polled_at=row.last_polled_at,
        last_error=row.last_error,
        created_at=row.created_at,
    )


class AdminAuthRequired(Exception):
    """Raised by the ``require_admin`` dependency — rendered as the
    ``ADMIN_AUTH_REQUIRED`` typed envelope by an app-level handler."""


async def require_admin(request: Request) -> str:
    """Mutation-surface auth — owner/operator session OR the bootstrap
    token (machine path). An auditor session is denied as
    ``INSUFFICIENT_ROLE`` (T-18), not treated as unauthenticated."""
    if request.headers.get("x-admin-token") is not None:
        # explicit bootstrap credential governs — a wrong one is never
        # rescued by an ambient session cookie
        actor = _admin_token(request)
        if actor is None:
            raise AdminAuthRequired
        return actor
    resolved = operator_from_request(request)
    if resolved is not None:
        _session, operator = resolved
        if operator.must_rotate:
            raise RotationRequired
        if operator.role == ROLE_AUDITOR:
            raise InsufficientRole
        return operator.email
    raise AdminAuthRequired


def admin_auth_error(_request: Request, _exc: AdminAuthRequired) -> object:
    return typed_error(
        401, "ADMIN_AUTH_REQUIRED",
        "X-Admin-Token bootstrap credential is required.",
        retryable=False,
    )


def _register_impl(store: PlaneStore, body: RegisterPullBody, actor: str) -> object:
    if not _valid_endpoint(body.endpoint_url):
        return typed_error(
            400, "PULL_ENDPOINT_INVALID",
            "endpoint_url must be an absolute http(s) URL.",
            retryable=False,
        )
    try:
        secret_enc, nonce = encrypt_secret(body.secret)
    except PullSecretsUnavailable as exc:
        return typed_error(503, "PULL_SECRETS_UNAVAILABLE", str(exc), retryable=True)
    cred_id = f"pc_{uuid.uuid4().hex[:12]}"
    store.put_pull_credential(
        cred_id=cred_id, org_id=body.org_id, secret_enc=secret_enc,
        nonce=nonce, actor=actor,
    )
    reg = store.register_pull_cluster(
        cluster_id=body.cluster_id, org_id=body.org_id,
        endpoint_url=body.endpoint_url.rstrip("/"),
        cred_id=cred_id, actor=actor,
    )
    if reg is None:
        store.revoke_pull_credential(cred_id, actor=actor)
        return typed_error(
            409, "PULL_CLUSTER_EXISTS",
            f"pull cluster '{body.cluster_id}' is already registered.",
            retryable=False,
        )
    return {"cluster": _info(reg), "cred_id": cred_id}


def _set_status_impl(store: PlaneStore, cluster_id: str, status: str, actor: str) -> object:
    ok = store.set_pull_status(cluster_id, status=status, actor=actor)
    if not ok:
        return typed_error(
            404, "PULL_CLUSTER_NOT_FOUND",
            f"pull cluster '{cluster_id}' is not registered.",
            retryable=False,
        )
    reg = store.get_pull_cluster(cluster_id)
    assert reg is not None
    return {"cluster": _info(reg)}


def _deregister_impl(store: PlaneStore, cluster_id: str, actor: str) -> object:
    reg = store.get_pull_cluster(cluster_id)
    if reg is None:
        return typed_error(
            404, "PULL_CLUSTER_NOT_FOUND",
            f"pull cluster '{cluster_id}' is not registered.",
            retryable=False,
        )
    store.revoke_pull_credential(reg.cred_id, actor=actor)
    store.delete_pull_cluster(cluster_id, actor=actor)
    return {"deleted": cluster_id}


def create_pull_router() -> APIRouter:
    router = APIRouter()

    @router.post("/v1/pull/clusters")
    async def register(
        request: Request,
        body: RegisterPullBody,
        actor: Annotated[str, Depends(require_admin)],
    ) -> object:
        return _register_impl(request.app.state.store, body, actor)

    @router.get("/v1/pull/clusters")
    async def list_clusters(
        request: Request,
        _actor: Annotated[str, Depends(require_admin)],
    ) -> object:
        store: PlaneStore = request.app.state.store
        return {"pull_clusters": [_info(r) for r in store.list_pull_clusters()]}

    @router.post("/v1/pull/clusters/{cluster_id}/poll")
    async def poll_now(
        request: Request,
        cluster_id: str,
        _actor: Annotated[str, Depends(require_admin)],
    ) -> object:
        store: PlaneStore = request.app.state.store
        reg = store.get_pull_cluster(cluster_id)
        if reg is None:
            return typed_error(
                404, "PULL_CLUSTER_NOT_FOUND",
                f"pull cluster '{cluster_id}' is not registered.",
                retryable=False,
            )
        poller: PullPoller = request.app.state.puller
        return await poller.poll_cluster(reg)

    @router.post("/v1/pull/clusters/{cluster_id}/suspend")
    async def suspend(
        request: Request,
        cluster_id: str,
        actor: Annotated[str, Depends(require_admin)],
    ) -> object:
        return _set_status_impl(
            request.app.state.store, cluster_id, "paused", actor
        )

    @router.post("/v1/pull/clusters/{cluster_id}/resume")
    async def resume(
        request: Request,
        cluster_id: str,
        actor: Annotated[str, Depends(require_admin)],
    ) -> object:
        return _set_status_impl(
            request.app.state.store, cluster_id, "active", actor
        )

    @router.delete("/v1/pull/clusters/{cluster_id}")
    async def deregister(
        request: Request,
        cluster_id: str,
        actor: Annotated[str, Depends(require_admin)],
    ) -> object:
        return _deregister_impl(request.app.state.store, cluster_id, actor)

    return router


__all__ = [
    "PullPoller",
    "PullSecretsUnavailable",
    "create_pull_router",
    "decrypt_secret",
    "encrypt_secret",
]
