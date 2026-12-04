"""Shared FastAPI APIRoute schema inspector and zero-decorator OpenAPI route importer."""

from __future__ import annotations

import inspect
import re
from collections.abc import Callable
from dataclasses import replace
from typing import TYPE_CHECKING, Annotated, Any, TypeGuard, get_args, get_origin, get_type_hints

from fastapi import FastAPI
from fastapi.routing import APIRoute
from pydantic import BaseModel, PydanticSchemaGenerationError, PydanticUserError, TypeAdapter
from pydantic.fields import FieldInfo

from agent_native_sdk.decorators import get_action_spec
from agent_native_sdk.errors import build_example_payload_from_schema
from agent_native_sdk.models import ActionSpec

if TYPE_CHECKING:
    from agent_native_sdk.sdk import AgentNativeSDK

_PATH_PARAM_RE = re.compile(r"\{([a-zA-Z_][a-zA-Z0-9_]*)(?::[^}]+)?\}")
_SLUG_NON_ALNUM_RE = re.compile(r"[^a-zA-Z0-9]+")
_SKIPPED_PARAM_NAMES = frozenset({"self", "cls", "request", "response", "background_tasks"})
_SKIPPED_TYPE_NAMES = frozenset(
    {"Request", "Response", "BackgroundTasks", "WebSocket", "HTTPConnection", "SecurityScopes"}
)
_DEPENDENCY_TYPE_NAMES = frozenset({"Depends", "Security"})
_MULTIPART_MARKER_NAMES = frozenset({"File", "Form"})


def _safe_type_hints(endpoint: Callable[..., Any]) -> dict[str, Any]:
    try:
        return get_type_hints(endpoint, include_extras=True)
    except (NameError, TypeError, AttributeError):
        return {}


def _unwrap_annotation(ann: Any) -> tuple[Any, tuple[Any, ...]]:
    if get_origin(ann) is Annotated:
        args = get_args(ann)
        return args[0], args[1:]
    return ann, ()


def _is_dependency_marker(obj: Any) -> bool:
    return hasattr(obj, "dependency") or type(obj).__name__ in _DEPENDENCY_TYPE_NAMES


def _has_dependency_extra(extras: tuple[Any, ...]) -> bool:
    return any(_is_dependency_marker(meta) for meta in extras)


def _class_hierarchy_names(tp: Any) -> set[str]:
    candidate = get_origin(tp) or tp
    if not isinstance(candidate, type):
        return set()
    return {cls.__name__ for cls in inspect.getmro(candidate)}


def _should_skip_param(
    param_name: str,
    param: inspect.Parameter,
    base_ann: Any,
    extras: tuple[Any, ...],
) -> bool:
    if param.kind in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD):
        return True
    if param_name in _SKIPPED_PARAM_NAMES or bool(_class_hierarchy_names(base_ann) & _SKIPPED_TYPE_NAMES):
        return True
    return _is_dependency_marker(param.default) or _has_dependency_extra(extras)


def _is_multipart_marker(obj: Any) -> bool:
    return type(obj).__name__ in _MULTIPART_MARKER_NAMES


def _param_uses_multipart(
    param: inspect.Parameter,
    base_ann: Any,
    extras: tuple[Any, ...],
) -> bool:
    if _is_multipart_marker(param.default) or "UploadFile" in _class_hierarchy_names(base_ann):
        return True
    return any(_is_multipart_marker(meta) for meta in extras)


def _route_uses_multipart(endpoint: Callable[..., Any], hints: dict[str, Any]) -> bool:
    for name, param in inspect.signature(endpoint).parameters.items():
        base_ann, extras = _unwrap_annotation(hints.get(name, param.annotation))
        if _param_uses_multipart(param, base_ann, extras):
            return True
    return False


def _is_param_required(param: inspect.Parameter) -> bool:
    if param.default is inspect.Parameter.empty:
        return True
    if isinstance(param.default, FieldInfo):
        return bool(param.default.is_required())
    return False


def _fallback_adapter(target: Any) -> tuple[TypeAdapter[Any], dict[str, Any]]:
    try:
        adapter: TypeAdapter[Any] = TypeAdapter(target)
        return adapter, adapter.json_schema()
    except (PydanticSchemaGenerationError, PydanticUserError, TypeError):
        return TypeAdapter(str), {"type": "string"}


def _build_param_adapter(ann: Any, base_ann: Any) -> tuple[TypeAdapter[Any], dict[str, Any]]:
    target = str if ann is inspect.Parameter.empty else ann
    try:
        adapter: TypeAdapter[Any] = TypeAdapter(target)
        return adapter, adapter.json_schema()
    except (PydanticSchemaGenerationError, PydanticUserError, TypeError):
        fallback_target = str if base_ann is inspect.Parameter.empty else base_ann
        return _fallback_adapter(fallback_target)


def _record_scalar_param(
    spec: ActionSpec,
    param_name: str,
    param: inspect.Parameter,
    ann: Any,
    base_ann: Any,
    extra_props: dict[str, Any],
    extra_required: list[str],
) -> None:
    adapter, prop_schema = _build_param_adapter(ann, base_ann)
    extra_props[param_name] = prop_schema
    if param_name in spec.path_params:
        spec.param_validators[param_name] = adapter
        extra_required.append(param_name)
        return
    required = _is_param_required(param)
    spec.query_params.add(param_name)
    spec.param_validators[param_name] = (adapter, required)
    if required:
        extra_required.append(param_name)


def _extract_endpoint_parameters(
    endpoint: Callable[..., Any],
    hints: dict[str, Any],
    spec: ActionSpec,
) -> tuple[dict[str, Any], list[str]]:
    extra_props: dict[str, Any] = {}
    extra_required: list[str] = []
    for param_name, param in inspect.signature(endpoint).parameters.items():
        ann = hints.get(param_name, param.annotation)
        base_ann, extras = _unwrap_annotation(ann)
        if _should_skip_param(param_name, param, base_ann, extras):
            continue
        if isinstance(base_ann, type) and issubclass(base_ann, BaseModel):
            spec.input_model = base_ann
        else:
            _record_scalar_param(spec, param_name, param, ann, base_ann, extra_props, extra_required)
    return extra_props, extra_required


def _ensure_undeclared_path_params(
    spec: ActionSpec,
    extra_props: dict[str, Any],
    extra_required: list[str],
) -> None:
    for path_param in sorted(spec.path_params):
        if path_param not in extra_props:
            extra_props[path_param] = {"type": "string"}
            extra_required.append(path_param)


def _compose_input_schema(
    input_model: type[BaseModel] | None,
    extra_props: dict[str, Any],
    extra_required: list[str],
) -> dict[str, Any]:
    if input_model is None:
        return {"type": "object", "properties": extra_props, "required": extra_required}
    schema = dict(input_model.model_json_schema())
    if not extra_props:
        return schema
    props = dict(schema.get("properties", {}))
    props.update(extra_props)
    schema["properties"] = props
    reqs = list(schema.get("required", []))
    for req_name in extra_required:
        if req_name not in reqs:
            reqs.append(req_name)
    schema["required"] = reqs
    return schema


def _resolve_output_model(route: APIRoute, hints: dict[str, Any]) -> type[BaseModel] | None:
    resp_model = route.response_model
    if isinstance(resp_model, type) and issubclass(resp_model, BaseModel):
        return resp_model
    ret_base, _ = _unwrap_annotation(hints.get("return"))
    if isinstance(ret_base, type) and issubclass(ret_base, BaseModel):
        return ret_base
    return None


def inspect_api_route(route: APIRoute, base_spec: ActionSpec) -> ActionSpec:
    """Populate a copied ActionSpec with normalized path, Pydantic/TypeAdapter validators, and JSON schemas."""
    normalized_path = getattr(route, "path_format", None) or route.path
    path_param_names = set(_PATH_PARAM_RE.findall(normalized_path))
    spec = replace(
        base_spec,
        tags=list(base_spec.tags),
        side_effects=list(base_spec.side_effects),
        path=normalized_path,
        input_model=None,
        output_model=None,
        output_schema=None,
        query_params=set(),
        path_params=path_param_names,
        param_validators={},
    )
    hints = _safe_type_hints(route.endpoint)
    extra_props, extra_required = _extract_endpoint_parameters(route.endpoint, hints, spec)
    _ensure_undeclared_path_params(spec, extra_props, extra_required)
    spec.input_schema = _compose_input_schema(spec.input_model, extra_props, extra_required)
    output_model = _resolve_output_model(route, hints)
    if output_model is not None:
        spec.output_model = output_model
        spec.output_schema = output_model.model_json_schema()
    if spec.example_payload is None:
        spec.example_payload = build_example_payload_from_schema(spec.input_schema)
    return spec


def _route_path_format(route: APIRoute) -> str:
    return str(getattr(route, "path_format", None) or route.path)


def _matches_tag_filter(route: APIRoute, allowed_tags: set[str] | None) -> bool:
    if allowed_tags is None:
        return True
    route_tags = {str(tag) for tag in (route.tags or [])}
    return bool(route_tags & allowed_tags)


def _is_eligible_api_route(
    route: Any,
    excluded_paths: set[str],
    allowed_tags: set[str] | None,
) -> TypeGuard[APIRoute]:
    if not isinstance(route, APIRoute) or not route.include_in_schema:
        return False
    path_fmt = _route_path_format(route)
    if path_fmt == "/llms.txt" or path_fmt.startswith("/mcp/") or path_fmt in excluded_paths:
        return False
    if get_action_spec(route.endpoint) is not None or not _matches_tag_filter(route, allowed_tags):
        return False
    return not _route_uses_multipart(route.endpoint, _safe_type_hints(route.endpoint))


def _eligible_http_methods(route: APIRoute) -> list[str]:
    raw_methods = {m.upper() for m in (route.methods or {"GET"})}
    primary = sorted(m for m in raw_methods if m not in ("HEAD", "OPTIONS"))
    if primary:
        return primary
    return ["HEAD"] if "HEAD" in raw_methods else []


def _disambiguate_name(
    route: APIRoute,
    method: str,
    multi_method: bool,
    taken_names: set[str],
) -> str:
    raw_base = _SLUG_NON_ALNUM_RE.sub("_", route.name or route.endpoint.__name__).strip("_") or "action"
    candidate = f"{method.lower()}_{raw_base}" if multi_method else raw_base
    if candidate not in taken_names:
        return candidate
    path_slug = _SLUG_NON_ALNUM_RE.sub("_", _route_path_format(route)).strip("_").lower() or "root"
    slugged = f"{candidate}_{path_slug}"
    if slugged not in taken_names:
        return slugged
    suffix = 2
    while f"{slugged}_{suffix}" in taken_names:
        suffix += 1
    return f"{slugged}_{suffix}"


def _build_imported_spec(route: APIRoute, method: str, action_name: str) -> ActionSpec:
    is_read_only = method in ("GET", "HEAD")
    is_delete = method == "DELETE"
    desc = (route.summary or route.description or f"Execute {action_name}").strip()
    raw_spec = ActionSpec(
        name=action_name,
        description=desc,
        read_only=is_read_only,
        destructive=is_delete,
        idempotent=method in ("GET", "HEAD", "PUT", "DELETE"),
        require_dry_run=is_delete,
        tags=[str(t) for t in (route.tags or [])],
        method=method,
        path=_route_path_format(route),
        reversibility="reversible" if is_read_only else "irreversible",
        rollback_confidence=1.0 if is_read_only else 0.0,
    )
    return inspect_api_route(route, raw_spec)


def _collect_existing_state(
    sdk: AgentNativeSDK,
    target_app: FastAPI,
) -> tuple[set[str], set[tuple[str, str]]]:
    taken_names: set[str] = set()
    existing_routes: set[tuple[str, str]] = set()
    for route in target_app.routes:
        if isinstance(route, APIRoute) and (dec_spec := get_action_spec(route.endpoint)) is not None:
            taken_names.add(dec_spec.name)
    for _route, imp_spec in sdk.imported_specs:
        taken_names.add(imp_spec.name)
        existing_routes.add((imp_spec.method.upper(), imp_spec.path))
    return taken_names, existing_routes


def _import_single_route(
    sdk: AgentNativeSDK,
    route: APIRoute,
    taken_names: set[str],
    existing_routes: set[tuple[str, str]],
) -> int:
    methods = _eligible_http_methods(route)
    path_fmt = _route_path_format(route)
    added = 0
    for method in methods:
        route_key = (method, path_fmt)
        if route_key in existing_routes:
            continue
        action_name = _disambiguate_name(route, method, len(methods) > 1, taken_names)
        taken_names.add(action_name)
        existing_routes.add(route_key)
        sdk.register_imported_route(route, _build_imported_spec(route, method, action_name))
        added += 1
    return added


def import_openapi_routes(
    sdk: AgentNativeSDK,
    app: FastAPI | None = None,
    *,
    include_tags: list[str] | None = None,
    exclude_paths: list[str] | None = None,
) -> int:
    """Auto-import undecorated FastAPI APIRoutes into AgentNativeSDK with HTTP-verb safety defaults."""
    target_app = app if app is not None else sdk.app
    if target_app is None:
        raise ValueError("FastAPI app must be provided or mounted on AgentNativeSDK before importing routes.")
    excluded_set = set(exclude_paths or [])
    allowed_tags = set(include_tags) if include_tags is not None else None
    taken_names, existing_routes = _collect_existing_state(sdk, target_app)
    imported_count = 0
    for route in target_app.routes:
        if _is_eligible_api_route(route, excluded_set, allowed_tags):
            imported_count += _import_single_route(sdk, route, taken_names, existing_routes)
    if sdk.app is not None:
        sdk.refresh_routes()
    return imported_count
