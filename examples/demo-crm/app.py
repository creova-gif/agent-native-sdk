from __future__ import annotations

import os

from agent_native_sdk.demo_crm import CRMDatabase, create_crm_app


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _env_bool(name: str) -> bool:
    raw = os.environ.get(name, "")
    return raw.strip().lower() in ("true", "1", "yes", "on")


app, sdk, db = create_crm_app(
    sdk_db_path=os.environ.get("AGENT_SDK_DB_PATH", ":memory:"),
    base_url=os.environ.get("AGENT_SDK_BASE_URL", "http://localhost:8000"),
    max_body_bytes=_env_int("AGENT_SDK_MAX_BODY_BYTES", 1_048_576),
    enable_global_rollback=_env_bool("AGENT_SDK_ENABLE_GLOBAL_ROLLBACK"),
)

__all__ = ["CRMDatabase", "app", "create_crm_app", "db", "sdk"]
