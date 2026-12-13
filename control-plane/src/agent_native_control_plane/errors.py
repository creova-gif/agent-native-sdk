"""Typed error envelope — slimmer sibling of the SDK's AgentErrorResponse.

Consumers here are the egress sidecar (which only needs 2xx vs not) and the
plane UI; the agent self-correction fields (field_hints, retry_example)
stay an SDK-side concern. Codes mirror the spec: SCHEMA_VERSION_UNSUPPORTED,
ORG_SCOPE_MISMATCH, BATCH_TOO_LARGE, PAYLOAD_TOO_LARGE, MISSING_INGEST_KEY,
INVALID_INGEST_KEY, INGEST_SCOPE_MISSING, BOOTSTRAP_REQUIRED, KEY_NOT_FOUND,
VALIDATION_FAILED.
"""

from __future__ import annotations

from fastapi.responses import JSONResponse


def typed_error(
    status_code: int,
    error_code: str,
    message: str,
    *,
    retryable: bool = True,
    hint: str | None = None,
    retry_after_seconds: int | None = None,
) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        headers=(
            {"Retry-After": str(retry_after_seconds)}
            if retry_after_seconds is not None
            else None
        ),
        content={
            "status": "error",
            "error_code": error_code,
            "message": message,
            "retryable": retryable,
            "hint": hint,
        },
    )


__all__ = ["typed_error"]
