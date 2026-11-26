from __future__ import annotations

from collections.abc import Callable
from typing import Any, TypeVar

from agent_native_sdk.models import (
    ActionSpec,
    DryRunCallback,
    RollbackCallback,
    SnapshotCallback,
)

AGENT_ACTION_ATTR = "__agent_action_spec__"

F = TypeVar("F", bound=Callable[..., Any])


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
        )
        setattr(func, AGENT_ACTION_ATTR, spec)
        return func

    return decorator


def get_action_spec(func: Callable[..., Any]) -> ActionSpec | None:
    spec = getattr(func, AGENT_ACTION_ATTR, None)
    if isinstance(spec, ActionSpec):
        return spec
    return None
