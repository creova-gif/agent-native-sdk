from __future__ import annotations

import copy
from typing import Any

from pydantic import BaseModel

from agent_native_sdk.models import ActionSpec, AgentActionError, AgentErrorResponse, FieldErrorHint


def _resolve_schema_node(node: dict[str, Any], root_schema: dict[str, Any]) -> dict[str, Any]:
    current = dict(node)
    defs = root_schema.get("$defs", {})
    for _ in range(5):
        if "$ref" in current:
            ref_name = str(current["$ref"]).split("/")[-1]
            if isinstance(defs, dict) and isinstance(defs.get(ref_name), dict):
                siblings = {k: v for k, v in current.items() if k != "$ref"}
                current = {**defs[ref_name], **siblings}
                continue
            break
        if "anyOf" in current and isinstance(current["anyOf"], list):
            chosen: dict[str, Any] | None = None
            for branch in current["anyOf"]:
                if isinstance(branch, dict) and branch.get("type") != "null":
                    chosen = dict(branch)
                    break
            if chosen is not None:
                siblings = {
                    k: v
                    for k, v in current.items()
                    if k != "anyOf" and not (k == "default" and v is None)
                }
                current = {**siblings, **chosen}
                continue
        break
    return current


def _extract_schema_at_path(root_schema: dict[str, Any], loc_parts: list[str]) -> dict[str, Any]:
    if not loc_parts:
        return {}
    current = _resolve_schema_node(root_schema, root_schema)
    for part in loc_parts:
        if part.isdigit():
            items = current.get("items", {})
            if not isinstance(items, dict):
                return {}
            current = _resolve_schema_node(items, root_schema)
        else:
            props = current.get("properties", {})
            if not isinstance(props, dict):
                return {}
            prop = props.get(part, {})
            if not isinstance(prop, dict):
                return {}
            current = _resolve_schema_node(prop, root_schema)
    return current


def _extract_property_schema(root_schema: dict[str, Any], field_name: str) -> dict[str, Any]:
    return _extract_schema_at_path(root_schema, [field_name])


def _synthesize_field_example(
    prop_schema: dict[str, Any],
    field_name: str,
    root_schema: dict[str, Any] | None = None,
    depth: int = 0,
) -> Any:
    eff_root = root_schema if root_schema is not None else prop_schema
    resolved = _resolve_schema_node(prop_schema, eff_root)
    if "examples" in resolved and isinstance(resolved["examples"], list) and resolved["examples"]:
        return copy.deepcopy(resolved["examples"][0])
    if "default" in resolved and resolved["default"] is not None:
        return copy.deepcopy(resolved["default"])
    if "enum" in resolved and isinstance(resolved["enum"], list) and resolved["enum"]:
        return copy.deepcopy(resolved["enum"][0])

    schema_type = resolved.get("type", "object" if "properties" in resolved else "string")
    if schema_type == "integer":
        minimum = resolved.get("minimum")
        exclusive_min = resolved.get("exclusiveMinimum")
        if isinstance(minimum, int):
            return minimum
        if isinstance(exclusive_min, int):
            return exclusive_min + 1
        return 1
    if schema_type == "number":
        minimum = resolved.get("minimum")
        exclusive_min = resolved.get("exclusiveMinimum")
        if isinstance(minimum, (int, float)):
            return float(minimum)
        if isinstance(exclusive_min, (int, float)):
            return float(exclusive_min) + 1.0
        return 100.0
    if schema_type == "boolean":
        return True
    if schema_type == "array":
        min_items = resolved.get("minItems")
        items_schema = resolved.get("items")
        if isinstance(min_items, int) and min_items > 0 and isinstance(items_schema, dict) and depth < 5:
            item_val = _synthesize_field_example(items_schema, field_name, eff_root, depth + 1)
            return [copy.deepcopy(item_val) for _ in range(min_items)]
        return []
    if schema_type == "object":
        if depth >= 5:
            return {}
        props = resolved.get("properties", {})
        if not isinstance(props, dict):
            return {}
        nested: dict[str, Any] = {}
        for sub_name, sub_raw in props.items():
            if isinstance(sub_raw, dict):
                sub_schema = _resolve_schema_node(sub_raw, eff_root)
                nested[sub_name] = _synthesize_field_example(sub_schema, sub_name, eff_root, depth + 1)
        return nested
    if "email" in field_name.lower() or resolved.get("format") == "email":
        return "agent@example.com"
    return f"sample_{field_name}"


def build_example_payload_from_schema(
    input_schema: dict[str, Any],
    explicit_example: dict[str, Any] | None = None,
) -> dict[str, Any]:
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


def build_action_error_response(
    exc: AgentActionError,
    spec: ActionSpec | None = None,
) -> AgentErrorResponse:
    return AgentErrorResponse(
        error_code=exc.error_code,
        message=exc.message,
        action_name=spec.name if spec else None,
        field_hints=exc.field_hints,
        retry_example=exc.retry_example or (spec.example_payload if spec else None),
        recovery_suggestion=exc.recovery_suggestion,
    )


def _merge_raw_into_example(target: dict[str, Any], raw: dict[str, Any]) -> None:
    for key, val in raw.items():
        if key in target:
            if isinstance(target[key], dict) and isinstance(val, dict):
                _merge_raw_into_example(target[key], val)
            else:
                target[key] = copy.deepcopy(val)


def _lookup_nested_example(base_example: dict[str, Any], loc_parts: list[str]) -> Any:
    current: Any = base_example
    for part in loc_parts:
        if part.isdigit():
            idx = int(part)
            if isinstance(current, list) and idx < len(current):
                current = current[idx]
            else:
                return None
        elif isinstance(current, dict) and part in current:
            current = current[part]
        else:
            return None
    return copy.deepcopy(current)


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

    has_digits = any(part.isdigit() for part in loc_parts[1:])
    if not has_digits:
        cursor = retry_example
        for idx, part in enumerate(loc_parts[:-1]):
            if not isinstance(cursor.get(part), dict):
                prefix_schema = _extract_schema_at_path(input_schema, loc_parts[: idx + 1])
                synthesized = _synthesize_field_example(prefix_schema, part, input_schema, idx + 1)
                cursor[part] = synthesized if isinstance(synthesized, dict) else {}
            cursor = cursor[part]
        cursor[loc_parts[-1]] = copy.deepcopy(example_val)
        return

    current: Any = retry_example
    for idx, part in enumerate(loc_parts[:-1]):
        next_part = loc_parts[idx + 1]
        if part.isdigit():
            arr_idx = int(part)
            assert isinstance(current, list)
            while len(current) <= arr_idx:
                elem_schema = _extract_schema_at_path(input_schema, loc_parts[: idx + 1])
                elem_val = _synthesize_field_example(elem_schema, part, input_schema, idx + 1)
                current.append(elem_val if not next_part.isdigit() and isinstance(elem_val, dict) else {})
            if not next_part.isdigit() and not isinstance(current[arr_idx], dict):
                elem_schema = _extract_schema_at_path(input_schema, loc_parts[: idx + 1])
                elem_val = _synthesize_field_example(elem_schema, part, input_schema, idx + 1)
                current[arr_idx] = elem_val if isinstance(elem_val, dict) else {}
            current = current[arr_idx]
        elif next_part.isdigit():
            if not isinstance(current.get(part), list):
                current[part] = []
            current = current[part]
        else:
            if not isinstance(current.get(part), dict):
                prefix_schema = _extract_schema_at_path(input_schema, loc_parts[: idx + 1])
                synthesized = _synthesize_field_example(prefix_schema, part, input_schema, idx + 1)
                current[part] = synthesized if isinstance(synthesized, dict) else {}
            current = current[part]

    leaf = loc_parts[-1]
    if leaf.isdigit() and isinstance(current, list):
        leaf_idx = int(leaf)
        while len(current) <= leaf_idx:
            current.append(copy.deepcopy(example_val))
        current[leaf_idx] = copy.deepcopy(example_val)
    elif isinstance(current, dict):
        current[leaf] = copy.deepcopy(example_val)


def build_validation_error_response(
    errors: list[dict[str, Any]],
    spec: ActionSpec | None = None,
    raw_body: dict[str, Any] | None = None,
) -> AgentErrorResponse:
    input_schema: dict[str, Any] = {}
    if spec is not None and spec.input_schema:
        input_schema = spec.input_schema
    elif spec is not None and spec.input_model is not None and issubclass(spec.input_model, BaseModel):
        input_schema = spec.input_model.model_json_schema()

    base_example = build_example_payload_from_schema(input_schema, spec.example_payload if spec else None)
    retry_example = copy.deepcopy(base_example)
    if isinstance(raw_body, dict):
        _merge_raw_into_example(retry_example, raw_body)

    field_hints: list[FieldErrorHint] = []
    for err in errors:
        loc = err.get("loc", ())
        loc_parts = [str(part) for part in loc if str(part) not in ("body", "query", "path")]
        field_name = ".".join(loc_parts) if loc_parts else "payload"
        non_digit_parts = [part for part in loc_parts if not part.isdigit()]
        leaf_field = non_digit_parts[-1] if non_digit_parts else field_name
        msg = str(err.get("msg", "Invalid value"))
        err_type = str(err.get("type", "validation_error"))

        prop_schema = _extract_schema_at_path(input_schema, loc_parts)
        expected_type = str(prop_schema.get("type", err_type))
        allowed_values: list[Any] | None = None
        if "enum" in prop_schema and isinstance(prop_schema["enum"], list):
            allowed_values = list(prop_schema["enum"])
        elif "ctx" in err and isinstance(err["ctx"], dict) and "expected" in err["ctx"]:
            expected_raw = str(err["ctx"]["expected"])
            allowed_values = [
                item.strip().strip("'\"") for item in expected_raw.replace(" or ", ",").split(",") if item.strip()
            ]

        constraints: dict[str, Any] = {}
        for constraint_key in (
            "minimum",
            "maximum",
            "exclusiveMinimum",
            "exclusiveMaximum",
            "minLength",
            "maxLength",
            "pattern",
        ):
            if constraint_key in prop_schema:
                constraints[constraint_key] = prop_schema[constraint_key]

        nested_default = _lookup_nested_example(base_example, loc_parts) if loc_parts else None
        example_val = (
            nested_default
            if nested_default is not None
            else _synthesize_field_example(prop_schema, leaf_field, input_schema, 0)
        )
        _set_nested_retry_value(retry_example, loc_parts, example_val, input_schema)

        if allowed_values:
            suggested_fix = f"Set '{field_name}' to one of {allowed_values} (e.g., {example_val!r})."
        elif constraints:
            suggested_fix = (
                f"Provide a '{field_name}' of type '{expected_type}' satisfying {constraints} (e.g., {example_val!r})."
            )
        elif err_type == "missing":
            suggested_fix = f"Include required field '{field_name}' of type '{expected_type}' (e.g., {example_val!r})."
        else:
            suggested_fix = f"Fix '{field_name}': {msg}. Expected type '{expected_type}' (e.g., {example_val!r})."

        field_hints.append(
            FieldErrorHint(
                field=field_name,
                issue=msg,
                expected_type=expected_type,
                allowed_values=allowed_values,
                constraints=constraints,
                suggested_fix=suggested_fix,
                example_value=example_val,
            )
        )

    action_name = spec.name if spec else None
    summary = (
        f"Validation failed for action '{action_name}' on {len(field_hints)} field(s). "
        "Review field_hints and retry_example to self-correct immediately."
        if action_name
        else f"Request validation failed on {len(field_hints)} field(s)."
    )

    return AgentErrorResponse(
        error_code="SCHEMA_VALIDATION_FAILED",
        message=summary,
        action_name=action_name,
        field_hints=field_hints,
        retry_example=retry_example if retry_example else None,
        recovery_suggestion=("Copy retry_example or apply each field_hints[i].suggested_fix and resubmit the request."),
    )
