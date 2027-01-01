"""Self-correcting validation and domain error builders with schema-driven retry synthesis."""

from __future__ import annotations

import copy
from typing import Any, Final

from pydantic import BaseModel

from agent_native_sdk.models import ActionSpec, AgentActionError, AgentErrorResponse, FieldErrorHint
from agent_native_sdk.security import redact_sensitive_data, redact_sensitive_text

_IGNORED_LOC_PREFIXES: Final[frozenset[str]] = frozenset({"body", "query", "path"})
_CONSTRAINT_KEYS: Final[tuple[str, ...]] = (
    "minimum",
    "maximum",
    "exclusiveMinimum",
    "exclusiveMaximum",
    "minLength",
    "maxLength",
    "pattern",
)


def _without_key(mapping: dict[str, Any], excluded: str) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, val in mapping.items():
        if key != excluded:
            result[key] = val
    return result


def _resolve_ref_step(current: dict[str, Any], defs: Any) -> dict[str, Any] | None:
    if not isinstance(defs, dict):
        return None
    ref_name = str(current["$ref"]).split("/")[-1]
    target = defs.get(ref_name)
    if not isinstance(target, dict):
        return None
    return {**target, **_without_key(current, "$ref")}


def _pick_non_null_branch(branches: list[Any]) -> dict[str, Any] | None:
    for branch in branches:
        if isinstance(branch, dict) and branch.get("type") != "null":
            return dict(branch)
    return None


def _strip_any_of_siblings(current: dict[str, Any]) -> dict[str, Any]:
    siblings: dict[str, Any] = {}
    for key, val in current.items():
        if key == "anyOf" or (key == "default" and val is None):
            continue
        siblings[key] = val
    return siblings


def _resolve_any_of_step(current: dict[str, Any]) -> dict[str, Any] | None:
    branches = current.get("anyOf")
    if not isinstance(branches, list):
        return None
    chosen = _pick_non_null_branch(branches)
    if chosen is None:
        return None
    return {**_strip_any_of_siblings(current), **chosen}


def _step_schema_node(current: dict[str, Any], defs: Any) -> dict[str, Any] | None:
    if "$ref" in current:
        return _resolve_ref_step(current, defs)
    if "anyOf" in current:
        return _resolve_any_of_step(current)
    return None


def _resolve_schema_node(node: dict[str, Any], root_schema: dict[str, Any]) -> dict[str, Any]:
    current = dict(node)
    defs = root_schema.get("$defs", {})
    for _ in range(5):
        stepped = _step_schema_node(current, defs)
        if stepped is None:
            break
        current = stepped
    return current


def _step_array_schema(current: dict[str, Any], root_schema: dict[str, Any]) -> dict[str, Any] | None:
    items = current.get("items", {})
    if not isinstance(items, dict):
        return None
    return _resolve_schema_node(items, root_schema)


def _step_object_property_schema(
    current: dict[str, Any],
    part: str,
    root_schema: dict[str, Any],
) -> dict[str, Any] | None:
    props = current.get("properties", {})
    if not isinstance(props, dict):
        return None
    prop = props.get(part, {})
    if not isinstance(prop, dict):
        return None
    return _resolve_schema_node(prop, root_schema)


def _step_schema_part(
    current: dict[str, Any],
    part: str,
    root_schema: dict[str, Any],
) -> dict[str, Any] | None:
    if part.isdigit():
        return _step_array_schema(current, root_schema)
    return _step_object_property_schema(current, part, root_schema)


def _extract_schema_at_path(root_schema: dict[str, Any], loc_parts: list[str]) -> dict[str, Any]:
    if not loc_parts:
        return {}
    current = _resolve_schema_node(root_schema, root_schema)
    for part in loc_parts:
        stepped = _step_schema_part(current, part, root_schema)
        if stepped is None:
            return {}
        current = stepped
    return current


def _extract_property_schema(root_schema: dict[str, Any], field_name: str) -> dict[str, Any]:
    return _extract_schema_at_path(root_schema, [field_name])


def _explicit_schema_example(resolved: dict[str, Any]) -> tuple[bool, Any]:
    examples = resolved.get("examples")
    if isinstance(examples, list) and examples:
        return True, copy.deepcopy(examples[0])
    if "default" in resolved and resolved["default"] is not None:
        return True, copy.deepcopy(resolved["default"])
    enum_vals = resolved.get("enum")
    if isinstance(enum_vals, list) and enum_vals:
        return True, copy.deepcopy(enum_vals[0])
    return False, None


def _synthesize_integer(resolved: dict[str, Any]) -> int:
    minimum = resolved.get("minimum")
    if isinstance(minimum, int):
        return minimum
    exclusive_min = resolved.get("exclusiveMinimum")
    if isinstance(exclusive_min, int):
        return exclusive_min + 1
    return 1


def _synthesize_number(resolved: dict[str, Any]) -> float:
    minimum = resolved.get("minimum")
    if isinstance(minimum, (int, float)):
        return float(minimum)
    exclusive_min = resolved.get("exclusiveMinimum")
    if isinstance(exclusive_min, (int, float)):
        return float(exclusive_min) + 1.0
    return 100.0


def _synthesize_scalar_or_none(schema_type: Any, resolved: dict[str, Any]) -> tuple[bool, Any]:
    if schema_type == "integer":
        return True, _synthesize_integer(resolved)
    if schema_type == "number":
        return True, _synthesize_number(resolved)
    if schema_type == "boolean":
        return True, True
    return False, None


def _synthesize_array(
    resolved: dict[str, Any],
    field_name: str,
    eff_root: dict[str, Any],
    depth: int,
) -> list[Any]:
    min_items = resolved.get("minItems")
    items_schema = resolved.get("items")
    if isinstance(min_items, int) and min_items > 0 and isinstance(items_schema, dict) and depth < 5:
        item_val = _synthesize_field_example(items_schema, field_name, eff_root, depth + 1)
        return [copy.deepcopy(item_val) for _ in range(min_items)]
    return []


def _synthesize_object_props(
    props: dict[str, Any],
    eff_root: dict[str, Any],
    depth: int,
) -> dict[str, Any]:
    nested: dict[str, Any] = {}
    for sub_name, sub_raw in props.items():
        if isinstance(sub_raw, dict):
            sub_schema = _resolve_schema_node(sub_raw, eff_root)
            nested[sub_name] = _synthesize_field_example(sub_schema, sub_name, eff_root, depth + 1)
    return nested


def _synthesize_object(
    resolved: dict[str, Any],
    eff_root: dict[str, Any],
    depth: int,
) -> dict[str, Any]:
    if depth >= 5:
        return {}
    props = resolved.get("properties", {})
    if not isinstance(props, dict):
        return {}
    return _synthesize_object_props(props, eff_root, depth)


def _synthesize_string(resolved: dict[str, Any], field_name: str) -> str:
    if "email" in field_name.lower() or resolved.get("format") == "email":
        return "agent@example.com"
    return f"sample_{field_name}"


def _infer_schema_type(resolved: dict[str, Any]) -> Any:
    if "type" in resolved:
        return resolved["type"]
    return "object" if "properties" in resolved else "string"


def _synthesize_by_type(
    schema_type: Any,
    resolved: dict[str, Any],
    field_name: str,
    eff_root: dict[str, Any],
    depth: int,
) -> Any:
    matched, scalar_val = _synthesize_scalar_or_none(schema_type, resolved)
    if matched:
        return scalar_val
    if schema_type == "array":
        return _synthesize_array(resolved, field_name, eff_root, depth)
    if schema_type == "object":
        return _synthesize_object(resolved, eff_root, depth)
    return _synthesize_string(resolved, field_name)


def _synthesize_field_example(
    prop_schema: dict[str, Any],
    field_name: str,
    root_schema: dict[str, Any] | None = None,
    depth: int = 0,
) -> Any:
    eff_root = prop_schema if root_schema is None else root_schema
    resolved = _resolve_schema_node(prop_schema, eff_root)
    has_explicit, explicit_val = _explicit_schema_example(resolved)
    if has_explicit:
        return explicit_val
    schema_type = _infer_schema_type(resolved)
    return _synthesize_by_type(schema_type, resolved, field_name, eff_root, depth)


def build_example_payload_from_schema(
    input_schema: dict[str, Any],
    explicit_example: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Synthesize a deterministic valid request payload example from JSON Schema."""
    if explicit_example:
        return copy.deepcopy(explicit_example)
    resolved_root = _resolve_schema_node(input_schema, input_schema)
    props = resolved_root.get("properties", {})
    if not isinstance(props, dict):
        return {}
    example: dict[str, Any] = {}
    for field_name in props:
        prop_schema = _extract_property_schema(input_schema, field_name)
        example[field_name] = _synthesize_field_example(prop_schema, field_name, input_schema, 0)
    return example


def _scrub_field_hint(hint: FieldErrorHint, payload: Any) -> FieldErrorHint:
    return hint.model_copy(
        update={
            "issue": redact_sensitive_text(hint.issue, payload),
            "suggested_fix": redact_sensitive_text(hint.suggested_fix, payload),
            "example_value": redact_sensitive_data(hint.example_value),
        }
    )


def build_action_error_response(
    exc: AgentActionError,
    spec: ActionSpec | None = None,
    payload: dict[str, Any] | None = None,
) -> AgentErrorResponse:
    """Convert an AgentActionError into a structured AgentErrorResponse.

    ``payload`` is the request's submitted body; app-authored error text and
    examples are scrubbed against its sensitive values so echoed payloads can
    never carry secrets into an error response body.
    """
    fallback_example = spec.example_payload if spec else None
    return AgentErrorResponse(
        error_code=exc.error_code,
        message=redact_sensitive_text(exc.message, payload),
        action_name=spec.name if spec else None,
        field_hints=[_scrub_field_hint(h, payload) for h in exc.field_hints],
        retry_example=redact_sensitive_data(exc.retry_example or fallback_example),
        recovery_suggestion=(
            redact_sensitive_text(exc.recovery_suggestion, payload)
            if exc.recovery_suggestion is not None
            else None
        ),
    )


def _merge_raw_entry(target: dict[str, Any], key: str, val: Any) -> None:
    if isinstance(target[key], dict) and isinstance(val, dict):
        _merge_raw_into_example(target[key], val)
    else:
        target[key] = copy.deepcopy(val)


def _merge_raw_into_example(target: dict[str, Any], raw: dict[str, Any]) -> None:
    for key, val in raw.items():
        if key in target:
            _merge_raw_entry(target, key, val)


def _step_example_lookup(current: Any, part: str) -> tuple[bool, Any]:
    if part.isdigit():
        idx = int(part)
        if isinstance(current, list) and idx < len(current):
            return True, current[idx]
        return False, None
    if isinstance(current, dict) and part in current:
        return True, current[part]
    return False, None


def _lookup_nested_example(base_example: dict[str, Any], loc_parts: list[str]) -> Any:
    current: Any = base_example
    for part in loc_parts:
        found, next_val = _step_example_lookup(current, part)
        if not found:
            return None
        current = next_val
    return copy.deepcopy(current)


def _synthesize_dict_at(
    input_schema: dict[str, Any],
    prefix_parts: list[str],
    part: str,
    depth: int,
) -> dict[str, Any]:
    prefix_schema = _extract_schema_at_path(input_schema, prefix_parts)
    synthesized = _synthesize_field_example(prefix_schema, part, input_schema, depth)
    return synthesized if isinstance(synthesized, dict) else {}


def _advance_array_cursor(
    current: list[Any],
    arr_idx: int,
    next_is_digit: bool,
    input_schema: dict[str, Any],
    prefix_parts: list[str],
    part: str,
    depth: int,
) -> Any:
    while len(current) <= arr_idx:
        elem = [] if next_is_digit else _synthesize_dict_at(input_schema, prefix_parts, part, depth)
        current.append(elem)
    if not next_is_digit and not isinstance(current[arr_idx], dict):
        current[arr_idx] = _synthesize_dict_at(input_schema, prefix_parts, part, depth)
    return current[arr_idx]


def _advance_dict_cursor(
    current: dict[str, Any],
    part: str,
    next_is_digit: bool,
    input_schema: dict[str, Any],
    prefix_parts: list[str],
    depth: int,
) -> Any:
    if next_is_digit:
        if not isinstance(current.get(part), list):
            current[part] = []
        return current[part]
    if not isinstance(current.get(part), dict):
        current[part] = _synthesize_dict_at(input_schema, prefix_parts, part, depth)
    return current[part]


def _advance_retry_cursor(
    current: Any,
    idx: int,
    loc_parts: list[str],
    input_schema: dict[str, Any],
) -> Any:
    part = loc_parts[idx]
    next_is_digit = loc_parts[idx + 1].isdigit()
    prefix = loc_parts[: idx + 1]
    if part.isdigit():
        assert isinstance(current, list)
        return _advance_array_cursor(current, int(part), next_is_digit, input_schema, prefix, part, idx + 1)
    assert isinstance(current, dict)
    return _advance_dict_cursor(current, part, next_is_digit, input_schema, prefix, idx + 1)


def _assign_retry_leaf(current: Any, leaf: str, example_val: Any) -> None:
    if leaf.isdigit() and isinstance(current, list):
        leaf_idx = int(leaf)
        while len(current) <= leaf_idx:
            current.append(copy.deepcopy(example_val))
        current[leaf_idx] = copy.deepcopy(example_val)
    elif isinstance(current, dict):
        current[leaf] = copy.deepcopy(example_val)


def _set_nested_retry_value(
    retry_example: dict[str, Any],
    loc_parts: list[str],
    example_val: Any,
    input_schema: dict[str, Any],
) -> None:
    if not loc_parts or loc_parts[0] not in retry_example:
        return
    if len(loc_parts) == 1:
        retry_example[loc_parts[0]] = copy.deepcopy(example_val)
        return
    current: Any = retry_example
    for idx in range(len(loc_parts) - 1):
        current = _advance_retry_cursor(current, idx, loc_parts, input_schema)
    _assign_retry_leaf(current, loc_parts[-1], example_val)


def _resolve_spec_input_schema(spec: ActionSpec | None) -> dict[str, Any]:
    if spec is None:
        return {}
    if spec.input_schema:
        return spec.input_schema
    if spec.input_model is not None and issubclass(spec.input_model, BaseModel):
        return spec.input_model.model_json_schema()
    return {}


def _filter_loc_parts(loc: Any) -> list[str]:
    parts: list[str] = []
    for raw_part in loc:
        text = str(raw_part)
        if text not in _IGNORED_LOC_PREFIXES:
            parts.append(text)
    return parts


def _resolve_leaf_field(loc_parts: list[str], field_name: str) -> str:
    leaf = field_name
    for part in loc_parts:
        if not part.isdigit():
            leaf = part
    return leaf


def _parse_expected_ctx(expected_raw: str) -> list[str]:
    values: list[str] = []
    for item in expected_raw.replace(" or ", ",").split(","):
        cleaned = item.strip().strip("'\"")
        if cleaned:
            values.append(cleaned)
    return values


def _extract_allowed_values(prop_schema: dict[str, Any], err: dict[str, Any]) -> list[Any] | None:
    enum_vals = prop_schema.get("enum")
    if isinstance(enum_vals, list):
        return list(enum_vals)
    ctx = err.get("ctx")
    if isinstance(ctx, dict) and "expected" in ctx:
        return _parse_expected_ctx(str(ctx["expected"]))
    return None


def _extract_constraints(prop_schema: dict[str, Any]) -> dict[str, Any]:
    constraints: dict[str, Any] = {}
    for key in _CONSTRAINT_KEYS:
        if key in prop_schema:
            constraints[key] = prop_schema[key]
    return constraints


def _resolve_hint_example(
    base_example: dict[str, Any],
    loc_parts: list[str],
    prop_schema: dict[str, Any],
    leaf_field: str,
    input_schema: dict[str, Any],
) -> Any:
    if loc_parts:
        nested = _lookup_nested_example(base_example, loc_parts)
        if nested is not None:
            return nested
    return _synthesize_field_example(prop_schema, leaf_field, input_schema, 0)


def _format_suggested_fix(
    field_name: str,
    msg: str,
    err_type: str,
    expected_type: str,
    allowed_values: list[Any] | None,
    constraints: dict[str, Any],
    example_val: Any,
) -> str:
    if allowed_values:
        return f"Set '{field_name}' to one of {allowed_values} (e.g., {example_val!r})."
    if constraints:
        return f"Provide a '{field_name}' of type '{expected_type}' satisfying {constraints} (e.g., {example_val!r})."
    if err_type == "missing":
        return f"Include required field '{field_name}' of type '{expected_type}' (e.g., {example_val!r})."
    return f"Fix '{field_name}': {msg}. Expected type '{expected_type}' (e.g., {example_val!r})."


def _build_single_field_hint(
    err: dict[str, Any],
    input_schema: dict[str, Any],
    base_example: dict[str, Any],
    retry_example: dict[str, Any],
) -> FieldErrorHint:
    loc_parts = _filter_loc_parts(err.get("loc", ()))
    field_name = ".".join(loc_parts) if loc_parts else "payload"
    leaf_field = _resolve_leaf_field(loc_parts, field_name)
    msg = str(err.get("msg", "Invalid value"))
    err_type = str(err.get("type", "validation_error"))
    prop_schema = _extract_schema_at_path(input_schema, loc_parts)
    expected_type = str(prop_schema.get("type", err_type))
    allowed_values = _extract_allowed_values(prop_schema, err)
    constraints = _extract_constraints(prop_schema)
    example_val = _resolve_hint_example(base_example, loc_parts, prop_schema, leaf_field, input_schema)
    _set_nested_retry_value(retry_example, loc_parts, example_val, input_schema)
    suggested_fix = _format_suggested_fix(
        field_name, msg, err_type, expected_type, allowed_values, constraints, example_val
    )
    return FieldErrorHint(
        field=field_name,
        issue=msg,
        expected_type=expected_type,
        allowed_values=allowed_values,
        constraints=constraints,
        suggested_fix=suggested_fix,
        example_value=example_val,
    )


def _format_validation_summary(action_name: str | None, count: int) -> str:
    if action_name:
        return (
            f"Validation failed for action '{action_name}' on {count} field(s). "
            "Review field_hints and retry_example to self-correct immediately."
        )
    return f"Request validation failed on {count} field(s)."


def build_validation_error_response(
    errors: list[dict[str, Any]],
    spec: ActionSpec | None = None,
    raw_body: dict[str, Any] | None = None,
) -> AgentErrorResponse:
    """Build a self-correcting AgentErrorResponse with field_hints and merged retry_example."""
    input_schema = _resolve_spec_input_schema(spec)
    base_example = build_example_payload_from_schema(input_schema, spec.example_payload if spec else None)
    retry_example = copy.deepcopy(base_example)
    if isinstance(raw_body, dict):
        _merge_raw_into_example(retry_example, raw_body)
    # The merged caller payload is echoed back to the same caller, but error
    # bodies flow into agent traces/logs — sensitive keys must not echo raw.
    retry_example = redact_sensitive_data(retry_example)
    field_hints = [_build_single_field_hint(err, input_schema, base_example, retry_example) for err in errors]
    action_name = spec.name if spec else None
    return AgentErrorResponse(
        error_code="SCHEMA_VALIDATION_FAILED",
        message=_format_validation_summary(action_name, len(field_hints)),
        action_name=action_name,
        field_hints=field_hints,
        retry_example=retry_example or None,
        recovery_suggestion="Copy retry_example or apply each field_hints[i].suggested_fix and resubmit the request.",
    )


# --- T0.5 agent-ready error contract -------------------------------------
# Every rejection path carries fix/hint + recovery classification. side_effects
# is evidence-based: 'none' only for pre-dispatch rejections (4xx), 'unknown'
# for handler exceptions/timeouts where partial application cannot be ruled out.

_ERROR_FIX_HINTS: Final[dict[str, tuple[str, str]]] = {
    "INVALID_JSON_BODY": (
        "Send a single valid JSON object as the request body.",
        "Check Content-Type: application/json and body syntax.",
    ),
    "PAYLOAD_TOO_LARGE": (
        "Reduce the request body below the configured max_body_bytes limit.",
        "Split the mutation into smaller requests or raise max_body_bytes.",
    ),
    "CONSOLE_DISABLED": (
        "Initialize AgentNativeSDK with enable_console=True to enable /mcp/console.",
        "The governance console is opt-in for production safety.",
    ),
    "RATE_LIMIT_EXCEEDED": (
        "Wait for the rate-limit window to reset, then retry.",
        "Respect Retry-After / X-RateLimit-Reset headers with backoff.",
    ),
    "ACTION_TIMEOUT": (
        "Retry with a smaller payload or increase action_timeout_seconds.",
        "The handler may still be running — the Idempotency-Key keeps retries safe.",
    ),
    "DRY_RUN_REQUIRED": (
        "Send X-Dry-Run: true to preview the action, then retry the live call.",
        "This action requires a dry-run approval before live execution.",
    ),
    "IDEMPOTENCY_KEY_PAYLOAD_MISMATCH": (
        "Reuse the original payload for this Idempotency-Key or mint a new key.",
        "An Idempotency-Key is bound to its first request payload.",
    ),
    "IDEMPOTENCY_KEY_ALREADY_ROLLED_BACK": (
        "Mint a fresh Idempotency-Key before retrying the mutation.",
        "Rolled-back keys are terminal and cannot be reused.",
    ),
    "IDEMPOTENCY_KEY_IN_FLIGHT": (
        "Wait for the in-flight execution to settle, then retry with the same key.",
        "The same Idempotency-Key is already executing on another worker.",
    ),
    "GLOBAL_ROLLBACK_DISABLED": (
        "Enable enable_global_rollback=True or use per-transaction rollback.",
        "Global rollback is disabled by gateway configuration.",
    ),
    "TENANT_MISMATCH": (
        "Use credentials scoped to the target org_id.",
        "The authenticated org does not match the requested tenant.",
    ),
    "AUTHENTICATION_REQUIRED": (
        "Supply a valid Authorization: Bearer <token> or X-API-Key header.",
        "Check credential validity, expiry, and tenant binding.",
    ),
    "INVALID_AUTH_TOKEN": (
        "Provide a valid Bearer token or API key.",
        "Check token expiry, signature, and allowed algorithms.",
    ),
    "DRY_RUN_FAILED": (
        "Inspect the action's dry_run_fn output and retry the preview.",
        "Dry-run simulation raised an exception before producing a preview.",
    ),
    "SNAPSHOT_FAILED": (
        "Retry the request; snapshot capture is best-effort.",
        "Pre-state snapshot capture failed for this action.",
    ),
    "INTERNAL_ACTION_ERROR": (
        "Retry once; if persistent, correlate via trace_id in server logs.",
        "Unhandled exception in the action handler.",
    ),
}

_TERMINAL_ERROR_CODES: Final[frozenset[str]] = frozenset(
    {
        "IDEMPOTENCY_KEY_ALREADY_ROLLED_BACK",
        "TENANT_MISMATCH",
        "GLOBAL_ROLLBACK_DISABLED",
        "CONSOLE_DISABLED",
    }
)


def _apply_recovery_fields(
    err: AgentErrorResponse,
    status_code: int,
    retry_after_seconds: int | None,
) -> None:
    fix_hint = _ERROR_FIX_HINTS.get(err.error_code)
    if err.fix is None and fix_hint is not None:
        err.fix, err.hint = fix_hint
    if err.retryable is None:
        err.retryable = err.error_code not in _TERMINAL_ERROR_CODES
    if err.retry_after_seconds is None:
        err.retry_after_seconds = retry_after_seconds
    if err.side_effects is None:
        err.side_effects = "none" if status_code < 500 else "unknown"


def _apply_5xx_correlation(err: AgentErrorResponse, status_code: int, trace_id: str | None) -> None:
    if status_code < 500:
        return
    if err.trace_id is None:
        err.trace_id = trace_id
    if err.request_id is None:
        err.request_id = trace_id


def apply_error_contract(
    err: AgentErrorResponse,
    status_code: int,
    *,
    trace_id: str | None = None,
    retry_after_seconds: int | None = None,
    transaction_id: str | None = None,
) -> AgentErrorResponse:
    """Fill the agent-ready recovery contract on any rejection path (T0.5).

    Only sets fields that are still ``None`` — builders may override with
    evidence-derived values (e.g. rate-limit retry_after). 4xx rejections are
    pre-dispatch so ``side_effects='none'`` is evidence-backed; 5xx/timeouts
    get ``'unknown'`` plus ``trace_id``/``request_id`` correlation.
    """
    _apply_recovery_fields(err, status_code, retry_after_seconds)
    _apply_5xx_correlation(err, status_code, trace_id)
    if err.transaction_id is None:
        err.transaction_id = transaction_id
    return err
