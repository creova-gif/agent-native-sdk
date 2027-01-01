from __future__ import annotations

from collections.abc import Callable
from typing import Any, TypeVar

from agent_native_sdk.models import (
    ActionSpec,
    DryRunCallback,
    ReversibilityClass,
    RollbackCallback,
    SnapshotCallback,
)

AGENT_ACTION_ATTR = "__agent_action_spec__"

F = TypeVar("F", bound=Callable[..., Any])


def _resolve_reversibility(
    *,
    read_only: bool,
    has_rollback: bool,
    reversibility: ReversibilityClass | None,
) -> ReversibilityClass:
    """Derive the wire reversibility class; unsafe/unknown never defaults to 'reversible'."""
    if reversibility is not None:
        return reversibility
    if read_only:
        return "reversible"
    return "compensatable" if has_rollback else "irreversible"


def _resolve_rollback_confidence(
    *,
    reversibility: ReversibilityClass | None,
    read_only: bool,
    has_rollback: bool,
    rollback_confidence: float | None,
) -> float:
    if rollback_confidence is not None:
        confidence = float(rollback_confidence)
        if not 0.0 <= confidence <= 1.0:
            raise ValueError("rollback_confidence must be within [0.0, 1.0].")
        return confidence
    resolved = _resolve_reversibility(read_only=read_only, has_rollback=has_rollback, reversibility=reversibility)
    if resolved == "reversible":
        return 1.0
    return 0.5 if resolved == "compensatable" else 0.0


def agent_action(
    *,
    name: str | None = None,
    description: str | None = None,
    read_only: bool = False,
    destructive: bool = False,
    idempotent: bool = True,
    require_dry_run: bool = False,
    tags: list[str] | None = None,
    snapshot_fn: SnapshotCallback | None = None,
    rollback_fn: RollbackCallback | None = None,
    dry_run_fn: DryRunCallback | None = None,
    side_effects: list[str] | None = None,
    example_payload: dict[str, Any] | None = None,
    reversibility: ReversibilityClass | None = None,
    rollback_confidence: float | None = None,
    external_side_effect: bool | None = None,
    rate_limit_rps: float | None = None,
    rate_limit_burst: int | None = None,
) -> Callable[[F], F]:
    """Decorate a FastAPI route handler to expose it in /llms.txt and /mcp/tools.json
    with automatic X-Dry-Run previews, Idempotency-Key caching, and compensating rollbacks.
    """

    def decorator(func: F) -> F:
        action_name = name or func.__name__
        action_desc = (description or func.__doc__ or f"Execute {action_name}").strip()
        spec = ActionSpec(
            name=action_name,
            description=action_desc,
            read_only=read_only,
            destructive=destructive,
            idempotent=idempotent,
            require_dry_run=require_dry_run,
            tags=list(tags or []),
            snapshot_fn=snapshot_fn,
            rollback_fn=rollback_fn,
            dry_run_fn=dry_run_fn,
            side_effects=list(side_effects or []),
            example_payload=example_payload,
            reversibility=_resolve_reversibility(
                read_only=read_only,
                has_rollback=rollback_fn is not None,
                reversibility=reversibility,
            ),
            rollback_confidence=_resolve_rollback_confidence(
                reversibility=reversibility,
                read_only=read_only,
                has_rollback=rollback_fn is not None,
                rollback_confidence=rollback_confidence,
            ),
            external_side_effect=bool(external_side_effect) if external_side_effect is not None else False,
            rate_limit_rps=rate_limit_rps,
            rate_limit_burst=rate_limit_burst,
        )
        setattr(func, AGENT_ACTION_ATTR, spec)
        return func

    return decorator


def get_action_spec(func: Callable[..., Any]) -> ActionSpec | None:
    spec = getattr(func, AGENT_ACTION_ATTR, None)
    if isinstance(spec, ActionSpec):
        return spec
    return None
