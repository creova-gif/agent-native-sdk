"""Dual-track billing (T11b.6, spec §4.9/§4.10/§7.7, ADR-015).

**Flat track** (primary revenue wedge, gate TD-3a): offline-validatable
Ed25519-signed license keys — ``ans_lic_<b64url(payload)>.<b64url(sig)>``
where ``payload`` is canonical JSON::

    {"license_id", "org_id" | "*", "seats", "clusters",
     "track": "flat", "issued_at", "expires_at"}

The plane verifies against ``PLANE_LICENSE_PUBLIC_KEY`` (urlsafe-base64,
raw 32-byte Ed25519 public key) — no phone-home, no Stripe on this
track. License state is derived from ``expires_at`` at read time:
``active`` → 14-day ``grace`` window → ``expired`` (spec §9.1).

**Metered track**: usage derives from ``ingest_events`` — ``event_uuid``
dedupe upstream makes counts honest by construction (spec §7.7).
``POST /v1/billing/stripe-webhook`` verifies the raw-body ``v1``
signature (HMAC-SHA256, 300s timestamp tolerance) and dedupes on event
id; the route 503s with a typed envelope when
``PLANE_STRIPE_WEBHOOK_SECRET`` is unset.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import os
import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from agent_native_control_plane.auth import (
    ROLE_OWNER,
    InsufficientRole,
    RotationRequired,
    _admin_token,
    operator_from_request,
)
from agent_native_control_plane.errors import typed_error
from agent_native_control_plane.models import (
    BillingEventInfo,
    BillingTier,
    BillingTracks,
    DunningInfo,
    LicenseInfo,
    ReconciliationLine,
    ReconciliationReport,
    UsageLine,
    UsagePeriod,
)
from agent_native_control_plane.store import LicenseRow, PlaneStore

_ENV_LICENSE_PUBKEY = "PLANE_LICENSE_PUBLIC_KEY"
_ENV_STRIPE_SECRET = "PLANE_STRIPE_WEBHOOK_SECRET"
_ENV_PRICE_STARTER = "PLANE_PRICE_METERED_STARTER_CENTS"
_ENV_PRICE_GROWTH = "PLANE_PRICE_METERED_GROWTH_CENTS"
_ENV_PRICE_SCALE = "PLANE_PRICE_METERED_SCALE_CENTS"
_ENV_FLAT_BANDS = "PLANE_PRICE_FLAT_BANDS"
_ENV_TRIAL_DAYS = "PLANE_TRIAL_DAYS"
_ENV_REFUND_DAYS = "PLANE_REFUND_WINDOW_DAYS"
_ENV_BENCH_URL = "PLANE_PROOF_BENCHMARK_URL"
_ENV_EVAL_URL = "PLANE_PROOF_EVAL_URL"
LICENSE_PREFIX = "ans_lic_"
GRACE_SECONDS = 14 * 86400
_STRIPE_TOLERANCE_SECONDS = 300


def _utcnow() -> str:
    return datetime.now(UTC).isoformat()


def _parse(ts: str) -> datetime:
    return datetime.fromisoformat(ts)


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _b64d(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


class LicenseVerificationUnavailable(RuntimeError):
    """No ``PLANE_LICENSE_PUBLIC_KEY`` configured — licenses cannot be
    verified. Rendered as a typed 503; never a silent skip."""


class LicenseInvalid(ValueError):
    """Malformed, mis-signed, or wrongly-shaped license key."""


class StripeWebhookNotConfigured(RuntimeError):
    """Metered webhook ingress needs ``PLANE_STRIPE_WEBHOOK_SECRET``."""


def _canonical(payload: dict[str, Any]) -> bytes:
    return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()


_LICENSE_FIELDS = {
    "license_id": str,
    "org_id": str,
    "seats": int,
    "clusters": int,
    "track": str,
    "issued_at": str,
    "expires_at": str,
}


def parse_license_key(key: str) -> tuple[dict[str, Any], bytes]:
    """Split ``ans_lic_<payload>.<sig>`` and shape-check the payload.

    Signature validity is ``verify_license_key``'s job — this only
    guarantees the fields the entitlement reads are present and typed."""
    if not key.startswith(LICENSE_PREFIX) or "." not in key:
        raise LicenseInvalid("not an ans_lic_ license key")
    body = key[len(LICENSE_PREFIX):]
    payload_b64, sig_b64 = body.split(".", 1)
    try:
        payload = json.loads(_b64d(payload_b64))
        signature = _b64d(sig_b64)
    except (ValueError, binascii.Error) as exc:
        raise LicenseInvalid("license key is not well-formed") from exc
    if not isinstance(payload, dict) or len(signature) != 64:
        raise LicenseInvalid("license payload or signature malformed")
    for field_name, kind in _LICENSE_FIELDS.items():
        if not isinstance(payload.get(field_name), kind):
            raise LicenseInvalid(f"license field {field_name} missing or mistyped")
    if payload["track"] != "flat":
        raise LicenseInvalid("not a flat-track license")
    if payload["seats"] < 1 or payload["clusters"] < 1:
        raise LicenseInvalid("entitlement caps must be positive")
    try:
        _parse(payload["expires_at"])
        _parse(payload["issued_at"])
    except ValueError as exc:
        raise LicenseInvalid("license timestamps malformed") from exc
    return payload, signature


def _license_public_key() -> Ed25519PublicKey:
    raw = os.environ.get(_ENV_LICENSE_PUBKEY, "")
    if not raw:
        raise LicenseVerificationUnavailable
    try:
        key_bytes = _b64d(raw)
        if len(key_bytes) != 32:
            raise ValueError("bad length")
        return Ed25519PublicKey.from_public_bytes(key_bytes)
    except (ValueError, binascii.Error) as exc:
        raise LicenseVerificationUnavailable from exc


def verify_license_key(key: str) -> dict[str, Any]:
    """Full verification — shape + Ed25519 signature. Returns the
    entitlement payload; raises ``LicenseInvalid`` /
    ``LicenseVerificationUnavailable``."""
    payload, signature = parse_license_key(key)
    try:
        _license_public_key().verify(signature, _canonical(payload))
    except LicenseVerificationUnavailable:
        raise
    except Exception as exc:
        raise LicenseInvalid("license signature invalid") from exc
    return payload


def issue_license(
    private_key_b64: str,
    *,
    license_id: str | None = None,
    org_id: str = "*",
    seats: int,
    clusters: int,
    expires_at: str,
    issued_at: str | None = None,
) -> str:
    """Issuer-side mint — signs a flat entitlement and returns the
    installable ``ans_lic_`` key. Used by the vendor provisioning flow
    and tests; the plane itself only ever verifies."""
    private = Ed25519PrivateKey.from_private_bytes(_b64d(private_key_b64))
    payload = {
        "license_id": license_id or f"lic_{uuid.uuid4().hex[:12]}",
        "org_id": org_id,
        "seats": seats,
        "clusters": clusters,
        "track": "flat",
        "issued_at": issued_at or _utcnow(),
        "expires_at": expires_at,
    }
    signature = private.sign(_canonical(payload))
    return f"{LICENSE_PREFIX}{_b64e(_canonical(payload))}.{_b64e(signature)}"


def generate_issuer_keypair() -> tuple[str, str]:
    """Fresh Ed25519 ``(private_b64, public_b64)`` — provisioning tool."""
    private = Ed25519PrivateKey.generate()
    priv_bytes = private.private_bytes_raw()
    pub_bytes = private.public_key().public_bytes_raw()
    return _b64e(priv_bytes), _b64e(pub_bytes)


def license_state(row: LicenseRow, *, now: datetime | None = None) -> str:
    """Derived state — active / grace (14d past expiry) / expired."""
    now = now or datetime.now(UTC)
    expiry = _parse(row.expires_at)
    if now < expiry:
        return "active"
    if now < expiry + timedelta(seconds=GRACE_SECONDS):
        return "grace"
    return "expired"


class BillingAuthRequired(Exception):
    """Raised by ``require_billing_actor`` — rendered as the
    ``BILLING_AUTH_REQUIRED`` typed envelope."""


async def require_billing_actor(request: Request) -> str:
    """Billing is owner-scope (spec §3 RBAC) — ``X-Admin-Token``
    bootstrap path or an owner session; operator/auditor sessions are
    ``INSUFFICIENT_ROLE``."""
    if request.headers.get("x-admin-token") is not None:
        actor = _admin_token(request)
        if actor is None:
            raise BillingAuthRequired
        return actor
    resolved = operator_from_request(request)
    if resolved is not None:
        _session, operator = resolved
        if operator.must_rotate:
            raise RotationRequired
        if operator.role != ROLE_OWNER:
            raise InsufficientRole
        return operator.email
    raise BillingAuthRequired


def billing_auth_error(_request: Request, _exc: BillingAuthRequired) -> object:
    return typed_error(
        401, "BILLING_AUTH_REQUIRED",
        "Owner session or X-Admin-Token bootstrap credential is required.",
        retryable=False,
    )


class _InstallLicenseBody(BaseModel):
    license_key: str = Field(min_length=8, max_length=8192)


def _license_info(row: LicenseRow | None, store: PlaneStore) -> LicenseInfo:
    if row is None:
        return LicenseInfo(state="none")
    seats_used = sum(
        1 for op in store.list_operators() if op.disabled_at is None
    )
    clusters_used = len(
        store.list_clusters(org_id=None, quarantine_before="9999-12-31T23:59:59+00:00")
    )
    return LicenseInfo(
        license_id=row.license_id,
        org_scope=row.org_scope,
        seats=row.seats,
        clusters=row.clusters,
        expires_at=row.expires_at,
        installed_at=row.installed_at,
        installed_by=row.installed_by,
        state=license_state(row),
        seats_used=seats_used,
        clusters_used=clusters_used,
    )


def _install_impl(store: PlaneStore, body: _InstallLicenseBody, actor: str) -> object:
    try:
        payload = verify_license_key(body.license_key)
    except LicenseVerificationUnavailable:
        return typed_error(
            503, "LICENSE_VERIFICATION_UNAVAILABLE",
            f"{_ENV_LICENSE_PUBKEY} is not configured — install a "
            "verifier key before accepting licenses.",
            retryable=True,
        )
    except LicenseInvalid as exc:
        return typed_error(
            422, "LICENSE_INVALID", str(exc), retryable=False,
        )
    row = store.install_license(
        license_id=payload["license_id"],
        org_scope=payload["org_id"],
        seats=payload["seats"],
        clusters=payload["clusters"],
        expires_at=payload["expires_at"],
        payload_json=_canonical(payload).decode(),
        signature=body.license_key.rsplit(".", 1)[-1],
        actor=actor,
    )
    if row is None:
        return typed_error(
            409, "LICENSE_ALREADY_INSTALLED",
            "This license id is already installed.", retryable=False,
        )
    return _license_info(row, store)


RECONCILIATION_THRESHOLD = 0.005  # §7.7 — >0.5% discrepancy alerts


def _month_window(month: str | None) -> tuple[datetime, datetime] | None:
    now = datetime.now(UTC)
    if month is None:
        start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    else:
        try:
            start = datetime.strptime(month, "%Y-%m").replace(tzinfo=UTC)
        except ValueError:
            return None
    if start.month == 12:
        end = start.replace(year=start.year + 1, month=1)
    else:
        end = start.replace(month=start.month + 1)
    return start, end


def _usage_impl(store: PlaneStore, month: str | None) -> object:
    window = _month_window(month)
    if window is None:
        return typed_error(
            422, "USAGE_PERIOD_INVALID",
            "month must be YYYY-MM.", retryable=False,
        )
    start, end = window
    return UsagePeriod(
        month=start.strftime("%Y-%m"),
        rows=[
            UsageLine(
                org_id=r.org_id,
                events_total=r.events_total,
                committed_records=r.committed_records,
            )
            for r in store.billing_usage(
                start=start.isoformat(), end=end.isoformat(),
            )
        ],
    )


def _reconciliation_impl(store: PlaneStore, month: str | None) -> object:
    """§7.7 daily cross-check, derived at read — under-counts are
    customer-visible line items, never silently corrected (§4.8/DD-4a)."""
    window = _month_window(month)
    if window is None:
        return typed_error(
            422, "USAGE_PERIOD_INVALID",
            "month must be YYYY-MM.", retryable=False,
        )
    start, end = window
    lines = [
        ReconciliationLine(
            org_id=r.org_id,
            events_total=r.events_total,
            committed_records=r.committed_records,
            gap_markers=r.gap_markers,
            pending_quarantined=r.pending_quarantined,
            discrepancy_ratio=(
                (r.gap_markers + r.pending_quarantined)
                / (r.events_total + r.gap_markers)
                if r.events_total + r.gap_markers
                else 0.0
            ),
            flagged=(
                (r.gap_markers + r.pending_quarantined)
                > RECONCILIATION_THRESHOLD * (r.events_total + r.gap_markers)
            ),
        )
        for r in store.billing_reconciliation(
            start=start.isoformat(), end=end.isoformat(),
            quarantine_before=datetime.now(UTC).isoformat(),
        )
    ]
    return ReconciliationReport(
        month=start.strftime("%Y-%m"),
        threshold=RECONCILIATION_THRESHOLD,
        rows=lines,
    )


_DUNNING_GRACE_SECONDS = 14 * 86400
_DUNNING_RETENTION_SECONDS = 90 * 86400


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, UTC).isoformat()


def _event_org(event: dict[str, Any]) -> str | None:
    """Convention: the Stripe object's ``metadata.org_id`` binds the
    event to a plane org (documented in §5.8/ADR)."""
    obj = event.get("data") or {}
    meta = (obj.get("object") or {}).get("metadata") or {}
    oid = meta.get("org_id")
    return oid if isinstance(oid, str) and oid else None


def _event_ts(event: dict[str, Any], received_at: str) -> float:
    try:
        return float(event["created"])
    except (KeyError, TypeError, ValueError):
        try:
            return datetime.fromisoformat(
                received_at.replace("Z", "+00:00")).timestamp()
        except ValueError:
            return 0.0


def dunning_state(
    store: PlaneStore, org_id: str, *, now_ts: float | None = None,
) -> DunningInfo | None:
    """Derive one org's dunning state from retained billing events
    (§5.8): payment_failed → 14d grace → suspended (read-only ingest,
    control-actuate suspended, data retained 90d from suspension);
    invoice.paid clears a grace; subscription.deleted suspends
    immediately with the same 90d retention clock."""
    now = now_ts if now_ts is not None else datetime.now(UTC).timestamp()
    last_fail: float | None = None
    last_paid: float | None = None
    cancelled: float | None = None
    for row in store.list_billing_events(limit=500):
        try:
            ev = json.loads(row.payload_json)
        except ValueError:
            continue
        if not isinstance(ev, dict) or _event_org(ev) != org_id:
            continue
        ts = _event_ts(ev, row.received_at)
        if row.event_type == "invoice.payment_failed":
            last_fail = ts if last_fail is None else max(last_fail, ts)
        elif row.event_type == "invoice.paid":
            last_paid = ts if last_paid is None else max(last_paid, ts)
        elif row.event_type == "customer.subscription.deleted":
            cancelled = ts if cancelled is None else max(cancelled, ts)
    if cancelled is not None:
        return DunningInfo(
            org_id=org_id, state="suspended", since=_iso(cancelled),
            retention_until=_iso(cancelled + _DUNNING_RETENTION_SECONDS))
    if last_fail is not None and (last_paid is None or last_paid < last_fail):
        grace_end = last_fail + _DUNNING_GRACE_SECONDS
        if now <= grace_end:
            return DunningInfo(
                org_id=org_id, state="grace", since=_iso(last_fail),
                grace_until=_iso(grace_end))
        return DunningInfo(
            org_id=org_id, state="suspended", since=_iso(grace_end),
            grace_until=_iso(grace_end),
            retention_until=_iso(grace_end + _DUNNING_RETENTION_SECONDS))
    return None


def _dunning_impl(store: PlaneStore) -> object:
    orgs: set[str] = set()
    for row in store.list_billing_events(limit=500):
        try:
            ev = json.loads(row.payload_json)
        except ValueError:
            continue
        if isinstance(ev, dict):
            oid = _event_org(ev)
            if oid:
                orgs.add(oid)
    return [d for o in sorted(orgs)
            if (d := dunning_state(store, o)) is not None]


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, ""))
    except ValueError:
        return default


def _flat_bands() -> list[BillingTier]:
    """`PLANE_PRICE_FLAT_BANDS="1-5:59000,6-20:149000,21+:299000"` →
    annual cluster-band tiers. Absent/malformed → unpriced band."""
    raw = os.environ.get(_ENV_FLAT_BANDS, "").strip()
    if not raw:
        return []
    bands: list[BillingTier] = []
    for part in raw.split(","):
        label, sep, price = part.partition(":")
        if not sep or not label.strip():
            continue
        try:
            cents = int(price.strip())
        except ValueError:
            continue
        bands.append(BillingTier(
            name=f"{label.strip()} clusters", price_cents=cents, period="year"))
    return bands


def _tracks_impl() -> object:
    """PERSUADE track options (spec §5.7) — every price is a billing-
    config value (env), never hardcoded in the console."""
    return BillingTracks(
        metered_tiers=[
            BillingTier(name="starter",
                        price_cents=_env_int(_ENV_PRICE_STARTER, 14900)),
            BillingTier(name="growth",
                        price_cents=_env_int(_ENV_PRICE_GROWTH, 29900)),
            BillingTier(name="scale",
                        price_cents=_env_int(_ENV_PRICE_SCALE, 49900)),
        ],
        flat_bands=_flat_bands(),
        trial_days=_env_int(_ENV_TRIAL_DAYS, 14),
        refund_window_days=_env_int(_ENV_REFUND_DAYS, 14),
        benchmark_url=os.environ.get(_ENV_BENCH_URL) or None,
        eval_report_url=os.environ.get(_ENV_EVAL_URL) or None,
    )


async def _stripe_webhook_impl(request: Request) -> object:
    secret = os.environ.get(_ENV_STRIPE_SECRET, "")
    if not secret:
        return typed_error(
            503, "WEBHOOK_NOT_CONFIGURED",
            f"{_ENV_STRIPE_SECRET} is not configured — metered webhook "
            "ingress is off on this deployment.",
            retryable=True,
        )
    body = await request.body()
    header = request.headers.get("stripe-signature", "")
    parts = [kv.split("=", 1) for kv in header.split(",") if "=" in kv]
    timestamps = [v for k, v in parts if k == "t"]
    signatures = [v for k, v in parts if k == "v1"]
    if not timestamps or not signatures:
        return typed_error(
            400, "WEBHOOK_SIGNATURE_MISSING",
            "Stripe-Signature header missing t=/v1= parts.",
            retryable=False,
        )
    try:
        age = abs(datetime.now(UTC).timestamp() - float(timestamps[0]))
    except ValueError:
        age = float("inf")
    if age > _STRIPE_TOLERANCE_SECONDS:
        return typed_error(
            400, "WEBHOOK_TIMESTAMP_STALE",
            "Stripe-Signature timestamp outside the 300s tolerance.",
            retryable=False,
        )
    signed = f"{timestamps[0]}.".encode() + body
    expected = hmac.new(secret.encode(), signed, hashlib.sha256).hexdigest()
    if not any(hmac.compare_digest(expected, s) for s in signatures):
        return typed_error(
            400, "WEBHOOK_SIGNATURE_INVALID",
            "Stripe-Signature v1 mismatch.", retryable=False,
        )
    try:
        event = json.loads(body)
    except ValueError:
        return typed_error(
            400, "WEBHOOK_PAYLOAD_INVALID",
            "Webhook body is not JSON.", retryable=False,
        )
    event_id = event.get("id")
    if not isinstance(event_id, str) or not event_id:
        return typed_error(
            400, "WEBHOOK_PAYLOAD_INVALID",
            "Webhook event has no id.", retryable=False,
        )
    store: PlaneStore = request.app.state.store
    inserted = store.put_billing_event(
        event_id=event_id,
        provider="stripe",
        event_type=str(event.get("type", "unknown")),
        livemode=int(bool(event.get("livemode"))),
        payload_json=json.dumps(event, sort_keys=True, separators=(",", ":")),
    )
    return {"received": True, "deduped": not inserted}



def _read_routes(router: APIRouter) -> None:
    """Usage / reconciliation read routes — split out of
    ``create_billing_router`` to keep route complexity within limits."""

    @router.get("/v1/billing/usage")
    async def usage(
        request: Request,
        _actor: Annotated[str, Depends(require_billing_actor)],
        month: str | None = None,
    ) -> object:
        return _usage_impl(request.app.state.store, month)

    @router.get("/v1/billing/reconciliation")
    async def reconciliation(
        request: Request,
        _actor: Annotated[str, Depends(require_billing_actor)],
        month: str | None = None,
    ) -> object:
        return _reconciliation_impl(request.app.state.store, month)


def create_billing_router() -> APIRouter:
    router = APIRouter()

    @router.post("/v1/billing/license")
    async def install(
        body: _InstallLicenseBody, request: Request,
        actor: Annotated[str, Depends(require_billing_actor)],
    ) -> object:
        return _install_impl(request.app.state.store, body, actor)

    @router.get("/v1/billing/license")
    async def get_license(
        request: Request,
        _actor: Annotated[str, Depends(require_billing_actor)],
    ) -> object:
        store: PlaneStore = request.app.state.store
        return _license_info(store.get_license(), store)

    @router.delete("/v1/billing/license")
    async def uninstall(
        request: Request,
        actor: Annotated[str, Depends(require_billing_actor)],
    ) -> object:
        store: PlaneStore = request.app.state.store
        row = store.get_license()
        if row is None:
            return typed_error(
                404, "LICENSE_NOT_FOUND", "No license is installed.",
                retryable=False,
            )
        store.revoke_license(row.license_id, actor=actor)
        return {"uninstalled": row.license_id}

    @router.get("/v1/billing/tracks")
    async def tracks(
        request: Request,
        _actor: Annotated[str, Depends(require_billing_actor)],
    ) -> object:
        return _tracks_impl()

    @router.get("/v1/billing/dunning")
    async def dunning(
        request: Request,
        _actor: Annotated[str, Depends(require_billing_actor)],
    ) -> object:
        return _dunning_impl(request.app.state.store)

    @router.get("/v1/billing/events")
    async def events(
        request: Request,
        _actor: Annotated[str, Depends(require_billing_actor)],
        limit: int = 100,
    ) -> object:
        store: PlaneStore = request.app.state.store
        return [
            BillingEventInfo(
                event_id=e.event_id,
                provider=e.provider,
                event_type=e.event_type,
                livemode=bool(e.livemode),
                received_at=e.received_at,
            )
            for e in store.list_billing_events(limit=max(1, min(limit, 500)))
        ]

    @router.post("/v1/billing/stripe-webhook")
    async def stripe_webhook(request: Request) -> object:
        return await _stripe_webhook_impl(request)

    _read_routes(router)
    return router


__all__ = [
    "BillingAuthRequired",
    "GRACE_SECONDS",
    "LICENSE_PREFIX",
    "LicenseInvalid",
    "LicenseVerificationUnavailable",
    "StripeWebhookNotConfigured",
    "billing_auth_error",
    "create_billing_router",
    "generate_issuer_keypair",
    "issue_license",
    "license_state",
    "require_billing_actor",
    "verify_license_key",
]
