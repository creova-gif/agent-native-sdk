"""Alert triage + webhook/email delivery (spec §5.3 + §7.3 + §7.8).

Alerts are *derived* — conditions are evaluated over plane data (gap
markers, quarantine backlog, approval TTL, pull loss, stale clusters,
ingest outage, billing failures) and land in ``alerts`` with a dedup
key. Delivery to operator-configured destinations is fire-and-forget
with bounded retry; every alert carries the console surface it resolves
to (§5.3). Destination schemes: ``https:`` webhooks, ``mailto:`` email
via the ``PLANE_SMTP_*`` env config (§7.8 notification path).

SSRF rules (§7.3): https-only; DNS resolve-check at registration AND at
send time; RFC1918/loopback/link-local/multicast/unspecified blocked
unless ``ALLOW_PRIVATE_WEBHOOKS=true`` (customer-VPC self-hosts).
"""

from __future__ import annotations

import asyncio
import ipaddress
import os
import smtplib
import socket
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from email.message import EmailMessage
from email.utils import parseaddr
from typing import Annotated, Any
from urllib.parse import urlparse

import httpx
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from agent_native_control_plane.auth import require_owner
from agent_native_control_plane.billing import RECONCILIATION_THRESHOLD
from agent_native_control_plane.errors import typed_error
from agent_native_control_plane.pull import require_admin
from agent_native_control_plane.read import require_read_key
from agent_native_control_plane.store import (
    AlertRow,
    OperatorRow,
    OrgKeyRow,
    PlaneStore,
)

# condition → console surface (spec §5.3 destination table)
DEEP_LINKS = {
    "gap_marker": "egress",
    "quarantine_backlog": "egress",
    "approval_ttl": "approvals",
    "pull_loss": "cluster",
    "stale_cluster": "cluster",
    "ingest_outage": "cluster",
    "billing_failure": "billing",
    "billing_reconciliation": "billing",
}

STALE_CLUSTER_SECONDS = 3600
# §7.8 — an ingest gap past this fires ``ingest_outage``, the condition
# the customer-notification path (mailto: destinations) keys on.
INGEST_OUTAGE_SECONDS = 900
APPROVAL_TTL_SECONDS = 120
MAX_WEBHOOK_ATTEMPTS = 3


@dataclass(frozen=True)
class SmtpConfig:
    """§7.8 notification channel — stdlib-only SMTP client config for
    ``mailto:`` destinations. Absent ``PLANE_SMTP_HOST`` disables the
    channel entirely (mailto deliveries are skipped, never faked)."""

    host: str
    port: int
    sender: str
    username: str
    password: str
    starttls: bool


def smtp_from_env() -> SmtpConfig | None:
    host = os.environ.get("PLANE_SMTP_HOST", "")
    if not host:
        return None
    sender = os.environ.get("PLANE_SMTP_FROM", "")
    if "@" not in parseaddr(sender)[1]:
        return None
    return SmtpConfig(
        host=host,
        port=int(os.environ.get("PLANE_SMTP_PORT") or "587"),
        sender=sender,
        username=os.environ.get("PLANE_SMTP_USER", ""),
        password=os.environ.get("PLANE_SMTP_PASSWORD", ""),
        starttls=os.environ.get(
            "PLANE_SMTP_STARTTLS", "true"
        ).lower() == "true",
    )


def _utcnow() -> str:
    return datetime.now(UTC).isoformat()


def _allow_private() -> bool:
    return os.environ.get("ALLOW_PRIVATE_WEBHOOKS", "").lower() == "true"


def _ip_blocked(ip: str) -> bool:
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return True
    if _allow_private():
        return False
    return (
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_unspecified
        or addr.is_reserved
    )


def validate_webhook_url(url: str) -> str | None:
    """§7.3 SSRF check at registration — returns an error string or None.
    ``mailto:`` destinations skip network checks: delivery goes through
    the configured SMTP relay, not a direct socket (§7.8)."""
    parsed = urlparse(url)
    if parsed.scheme == "mailto":
        _, addr = parseaddr(parsed.path)
        if (parsed.params or parsed.query or parsed.fragment
                or not addr or addr != parsed.path or "@" not in addr):
            return "mailto: destination must be a bare email address"
        return None
    if parsed.scheme != "https":
        return "destinations must be https:// or mailto: (SSRF rule §7.3)"
    host = parsed.hostname
    if not host:
        return "webhook destination has no hostname"
    try:
        infos = socket.getaddrinfo(host, parsed.port or 443,
                                   proto=socket.IPPROTO_TCP)
    except socket.gaierror:
        return f"hostname '{host}' does not resolve"
    for info in infos:
        if _ip_blocked(str(info[4][0])):
            return (
                f"hostname '{host}' resolves to a blocked address "
                "(RFC1918/loopback/link-local/multicast); set "
                "ALLOW_PRIVATE_WEBHOOKS=true for customer-VPC self-hosts"
            )
    return None


def _blocked_at_send(url: str) -> bool:
    """Re-resolve at send time (rebind defense — §7.3)."""
    host = urlparse(url).hostname or ""
    try:
        infos = socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)
    except socket.gaierror:
        return True
    return any(_ip_blocked(str(i[4][0])) for i in infos)


def _fire(store: PlaneStore, fired: list[AlertRow], condition: str,
          org: str | None, cluster: str | None, detail: str,
          now: str, now_ts: float) -> None:
    row = store.upsert_alert(
        alert_id=f"al_{uuid.uuid4().hex[:16]}",
        condition=condition,
        dedup_key=f"{condition}:{cluster or ''}:{org or ''}",
        org_id=org, cluster_id=cluster, detail=detail,
        deep_link=DEEP_LINKS[condition],
        fired_at=now, now_ts=now_ts,
    )
    if row is not None:
        fired.append(row)


def _eval_clusters(store: PlaneStore, fired: list[AlertRow],
                   now: str, now_ts: float) -> None:
    quarantine_before = datetime.fromtimestamp(now_ts, UTC).isoformat()
    for c in store.list_clusters(
            org_id=None, quarantine_before=quarantine_before):
        if c.gap_markers:
            _fire(store, fired, "gap_marker", None, c.cluster_id,
                  f"{c.gap_markers} gap marker(s); delivery gaps are explicit",
                  now, now_ts)
        if c.pending_quarantined:
            _fire(store, fired, "quarantine_backlog", None, c.cluster_id,
                  f"{c.pending_quarantined} event(s) pending in quarantine",
                  now, now_ts)
        if not c.last_event_at:
            _fire(store, fired, "stale_cluster", None, c.cluster_id,
                  "cluster registered but no events received", now, now_ts)
            continue
        try:
            last = datetime.fromisoformat(
                c.last_event_at.replace("Z", "+00:00")).timestamp()
        except ValueError:
            last = now_ts
        if now_ts - last > INGEST_OUTAGE_SECONDS:
            _fire(store, fired, "ingest_outage", None, c.cluster_id,
                  "no events for over 15 minutes; the customer-"
                  "notification threshold (§7.8)", now, now_ts)
        if now_ts - last > STALE_CLUSTER_SECONDS:
            _fire(store, fired, "stale_cluster", None, c.cluster_id,
                  "no events for over an hour; cluster may be offline",
                  now, now_ts)


def _eval_approvals(store: PlaneStore, fired: list[AlertRow],
                    now: str, now_ts: float) -> None:
    for a in store.list_approvals(org_id=None, now=now_ts):
        if a.state == "pending" and a.expires_at - now_ts < APPROVAL_TTL_SECONDS:
            _fire(store, fired, "approval_ttl", a.org_id, a.cluster_id,
                  f"approval for '{a.action_name}' expires in "
                  f"{int(a.expires_at - now_ts)}s", now, now_ts)


def _eval_pull(store: PlaneStore, fired: list[AlertRow],
               now: str, now_ts: float) -> None:
    for p in store.list_pull_clusters():
        if p.status != "active" or p.last_error:
            _fire(store, fired, "pull_loss", p.org_id, p.cluster_id,
                  f"pull status {p.status}"
                  + (f": {p.last_error}" if p.last_error else ""),
                  now, now_ts)


def _eval_billing(store: PlaneStore, fired: list[AlertRow],
                  now: str, now_ts: float) -> None:
    for ev in store.list_billing_events(limit=100):
        if "failed" not in ev.event_type:
            continue
        try:
            at = datetime.fromisoformat(
                ev.received_at.replace("Z", "+00:00")).timestamp()
        except ValueError:
            at = now_ts
        if now_ts - at < 86400:
            _fire(store, fired, "billing_failure", None, None,
                  f"billing event {ev.event_type} ({ev.event_id})",
                  now, now_ts)


def _eval_reconciliation(store: PlaneStore, fired: list[AlertRow],
                         now: str, now_ts: float) -> None:
    """§7.7 — trailing-24h ingest-vs-expected cross-check. Gap markers
    are SDK-reported losses; pending-quarantined events are held
    unbilled. Under-counts alert; they are never corrected (DD-4a)."""
    start = datetime.fromtimestamp(now_ts - 86400, UTC).isoformat()
    end = datetime.fromtimestamp(now_ts, UTC).isoformat()
    for r in store.billing_reconciliation(
        start=start, end=end, quarantine_before=now
    ):
        under = r.gap_markers + r.pending_quarantined
        expected = r.events_total + r.gap_markers
        if expected and under > RECONCILIATION_THRESHOLD * expected:
            _fire(store, fired, "billing_reconciliation", r.org_id, None,
                  f"{under} unaccounted event(s) in 24h: "
                  f"{under / expected:.1%} of expected volume "
                  "(threshold 0.5%)", now, now_ts)


def evaluate_alerts(store: PlaneStore, *, now_ts: float) -> list[AlertRow]:
    """Derive alert conditions from plane data; insert new firings.

    Conditions (all honest derivations — nothing synthetic):
    - ``gap_marker`` / ``quarantine_backlog`` per cluster (→ Egress view)
    - ``approval_ttl`` — a pending approval inside 120 s of expiry
    - ``pull_loss`` — pull cluster not ``active`` or carrying last_error
    - ``ingest_outage`` — last event older than 15 minutes (§7.8
      customer-notification threshold; ``stale_cluster`` still fires at
      the one-hour mark for fleet triage)
    - ``stale_cluster`` — last event older than one hour
    - ``billing_failure`` — a billing webhook event_type containing
      ``failed`` in the last 24 h
    - ``billing_reconciliation`` — trailing-24h under-count >0.5%
      (§7.7, gap markers + pending quarantine)
    """
    fired: list[AlertRow] = []
    now = _utcnow()
    _eval_clusters(store, fired, now, now_ts)
    _eval_approvals(store, fired, now, now_ts)
    _eval_pull(store, fired, now, now_ts)
    _eval_billing(store, fired, now, now_ts)
    _eval_reconciliation(store, fired, now, now_ts)
    return fired


class Alerter:
    """Delivers open, undelivered alerts to enabled destinations (§7.3).

    Bounded retry — 3 attempts with exponential backoff; each alert is
    delivered once per destination (dedup is structural: ``delivered_at``).
    Re-resolves DNS at send time (rebind defense)."""

    def __init__(self, store: PlaneStore, *,
                 http: httpx.AsyncClient | None = None,
                 smtp: SmtpConfig | None = None) -> None:
        self._store = store
        self._http = http
        self._smtp = smtp

    async def _client(self) -> httpx.AsyncClient:
        if self._http is None:
            self._http = httpx.AsyncClient(timeout=10.0)
        return self._http

    async def aclose(self) -> None:
        if self._http is not None:
            await self._http.aclose()

    async def deliver(self) -> None:
        store = self._store
        dests = [d for d in store.list_destinations() if d.enabled]
        if not dests:
            return
        pending = [a for a in store.list_alerts(state="open")
                   if a.delivered_at is None]
        if not pending:
            return
        client = await self._client()
        for alert in pending:
            body = {
                "alert_id": alert.alert_id,
                "condition": alert.condition,
                "org_id": alert.org_id,
                "cluster_id": alert.cluster_id,
                "detail": alert.detail,
                "deep_link": alert.deep_link,
                "fired_at": alert.fired_at,
            }
            for dest in dests:
                if dest.url.startswith("mailto:"):
                    await self._send_email(dest.url[7:], body)
                    continue
                if _blocked_at_send(dest.url):
                    continue
                for attempt in range(MAX_WEBHOOK_ATTEMPTS):
                    try:
                        r = await client.post(dest.url, json=body)
                        if r.status_code < 500:
                            break
                    except httpx.HTTPError:
                        pass
                    await asyncio.sleep(2 ** attempt)
            store.mark_alert_delivered(alert.alert_id)

    async def _send_email(self, address: str, body: dict[str, Any]) -> None:
        """§7.8 — mailto: delivery through the configured SMTP relay.
        Skipped silently when unconfigured; failures do not block
        webhook destinations (delivery is best-effort by contract)."""
        cfg = self._smtp
        if cfg is None:
            return
        msg = EmailMessage()
        target = body["cluster_id"] or body["org_id"] or "plane"
        msg["Subject"] = (
            f"[agent-native plane] {body['condition']}: {target}")
        msg["From"] = cfg.sender
        msg["To"] = address
        msg.set_content(
            f"condition: {body['condition']}\n"
            f"org_id: {body['org_id']}\ncluster_id: {body['cluster_id']}\n"
            f"detail: {body['detail']}\nfired_at: {body['fired_at']}\n"
            f"console surface: {body['deep_link']}\n"
        )
        await asyncio.to_thread(self._smtp_send, cfg, msg)

    @staticmethod
    def _smtp_send(cfg: SmtpConfig, msg: EmailMessage) -> None:
        try:
            with smtplib.SMTP(cfg.host, cfg.port, timeout=15) as s:
                if cfg.starttls:
                    s.starttls()
                if cfg.username:
                    s.login(cfg.username, cfg.password)
                s.send_message(msg)
        except (OSError, smtplib.SMTPException):
            pass


class DestinationBody(BaseModel):
    url: str = Field(min_length=8, max_length=2048)


class DeleteOrgBody(BaseModel):
    org_id: str = Field(min_length=1, max_length=128)
    confirm: str = Field(min_length=1, max_length=128)


def _alert_payload(a: AlertRow) -> dict[str, Any]:
    return {
        "alert_id": a.alert_id, "condition": a.condition,
        "org_id": a.org_id, "cluster_id": a.cluster_id,
        "detail": a.detail, "state": a.state,
        "deep_link": a.deep_link, "fired_at": a.fired_at,
        "acked_at": a.acked_at, "delivered_at": a.delivered_at,
    }


def create_alerts_router() -> APIRouter:
    router = APIRouter()
    router.get("/v1/alerts")(_list_alerts)
    router.post("/v1/alerts/{alert_id}/ack")(_ack_alert)
    router.get("/v1/alerts/destinations")(_list_destinations)
    router.post("/v1/alerts/destinations")(_add_destination)
    router.delete("/v1/alerts/destinations/{dest_id}")(_delete_destination)
    router.post("/v1/alerts/destinations/{dest_id}/toggle")(_toggle_destination)
    router.post("/v1/admin/delete-org-data")(_delete_org_data)
    return router


async def _list_alerts(
    request: Request,
    key: Annotated[OrgKeyRow | OperatorRow | None, Depends(require_read_key)],
    state: str | None = None,
) -> dict[str, Any] | object:
    """Alert triage surface (spec §5.3) — evaluating conditions at read
    time is honest derivation (TTL/staleness are time-derived anyway)."""
    if key is None:
        return typed_error(
            401, "UNAUTHORIZED", "read access requires an operator "
            "session or an ingest-read key.", retryable=False)
    store: PlaneStore = request.app.state.store
    evaluate_alerts(store, now_ts=datetime.now(UTC).timestamp())
    alerter: Alerter = request.app.state.alerter
    asyncio.create_task(alerter.deliver())
    if state not in (None, "open", "acked"):
        return typed_error(400, "VALIDATION_FAILED",
                           "state must be open|acked.", retryable=False)
    return {"alerts": [_alert_payload(a)
                       for a in store.list_alerts(state=state)]}


async def _ack_alert(
    alert_id: str,
    request: Request,
    actor: Annotated[str, Depends(require_admin)],
) -> dict[str, Any] | object:
    store: PlaneStore = request.app.state.store
    if not store.ack_alert(alert_id, actor=actor):
        return typed_error(404, "ALERT_NOT_FOUND",
                           "no open alert with that id.", retryable=False)
    return {"alert_id": alert_id, "state": "acked"}


async def _list_destinations(
    request: Request,
    _owner: Annotated[OperatorRow, Depends(require_owner)],
) -> dict[str, Any]:
    store: PlaneStore = request.app.state.store
    return {"destinations": [
        {"dest_id": d.dest_id, "url": d.url, "enabled": d.enabled,
         "created_by": d.created_by, "created_at": d.created_at}
        for d in store.list_destinations()]}


async def _add_destination(
    body: DestinationBody,
    request: Request,
    owner: Annotated[OperatorRow, Depends(require_owner)],
) -> dict[str, Any] | object:
    err = validate_webhook_url(body.url)
    if err:
        return typed_error(422, "SSRF_BLOCKED", err, retryable=False)
    store: PlaneStore = request.app.state.store
    row = store.create_destination(
        dest_id=f"dest_{uuid.uuid4().hex[:12]}",
        url=body.url, actor=owner.email,
    )
    return {"dest_id": row.dest_id, "url": row.url, "enabled": row.enabled}


async def _delete_destination(
    dest_id: str,
    request: Request,
    owner: Annotated[OperatorRow, Depends(require_owner)],
) -> dict[str, Any] | object:
    store: PlaneStore = request.app.state.store
    if not store.delete_destination(dest_id, actor=owner.email):
        return typed_error(404, "DESTINATION_NOT_FOUND",
                           "no destination with that id.", retryable=False)
    return {"dest_id": dest_id, "deleted": True}


async def _toggle_destination(
    dest_id: str,
    request: Request,
    owner: Annotated[OperatorRow, Depends(require_owner)],
) -> dict[str, Any] | object:
    store: PlaneStore = request.app.state.store
    cur = next((d for d in store.list_destinations()
                if d.dest_id == dest_id), None)
    if cur is None:
        return typed_error(404, "DESTINATION_NOT_FOUND",
                           "no destination with that id.", retryable=False)
    store.set_destination_enabled(
        dest_id, enabled=0 if cur.enabled else 1, actor=owner.email)
    return {"dest_id": dest_id, "enabled": 0 if cur.enabled else 1}


async def _delete_org_data(
    body: DeleteOrgBody,
    request: Request,
    owner: Annotated[OperatorRow, Depends(require_owner)],
) -> dict[str, Any] | object:
    """Settings danger zone (§4.11/§7.2) — org-scoped tenant deletion.
    Requires ``confirm`` to equal the org id; writes an audit receipt."""
    if body.confirm != body.org_id:
        return typed_error(
            422, "CONFIRMATION_MISMATCH",
            "confirm must equal the org id to delete.", retryable=False)
    store: PlaneStore = request.app.state.store
    counts = store.delete_org_data(org_id=body.org_id, actor=owner.email)
    return {"org_id": body.org_id, "deleted": counts}


__all__ = [
    "Alerter",
    "create_alerts_router",
    "evaluate_alerts",
    "validate_webhook_url",
]
