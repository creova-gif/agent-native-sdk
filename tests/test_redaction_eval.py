"""MOAT-E1 redaction/leakage eval — secret values are driven through every
SDK-owned egress surface (records, previews, error bodies, rollback, audit
export, telemetry, metrics) and scanned for leakage against ground truth,
never assumed absent. [REDACTED] markers plus a non-sensitive canary prove
masking is field-level, not wholesale suppression."""

from __future__ import annotations

import pytest

from agent_native_sdk.eval_harness import run_redaction_eval
from agent_native_sdk.security import (
    iter_sensitive_values,
    redact_sensitive_data,
    redact_sensitive_text,
)


@pytest.fixture(scope="module")
def eval_result() -> object:
    return run_redaction_eval()


def _surfaces(eval_result: object) -> dict[str, object]:
    return {s.surface: s for s in eval_result.surfaces}  # type: ignore[attr-defined]


def test_all_surfaces_clean(eval_result: object) -> None:
    assert eval_result.all_clean is True  # type: ignore[attr-defined]
    assert eval_result.leaks_total == 0  # type: ignore[attr-defined]


def test_surface_matrix_complete(eval_result: object) -> None:
    surfaces = _surfaces(eval_result)
    for name in (
        "records_endpoint",
        "dry_run_preview",
        "dry_run_required_428",
        "validation_422",
        "payload_mismatch_409",
        "rollback_preview",
        "rollback_result",
        "audit_export_jsonl",
        "internal_error_500",
        "dry_run_failed_500",
        "telemetry_logs",
        "metrics_endpoint",
        "diagnostics_endpoint",
    ):
        assert name in surfaces, f"missing surface {name}"
        assert surfaces[name].correct is True, name  # type: ignore[attr-defined]


def test_markers_observed_on_payload_surfaces(eval_result: object) -> None:
    surfaces = _surfaces(eval_result)
    for name in (
        "records_endpoint",
        "dry_run_preview",
        "dry_run_required_428",
        "payload_mismatch_409",
        "rollback_preview",
        "audit_export_jsonl",
    ):
        assert surfaces[name].marker_observed is True, name  # type: ignore[attr-defined]
        assert surfaces[name].canary_visible is True, name  # type: ignore[attr-defined]


def test_redaction_unit_semantics() -> None:
    payload = {
        "api_key": "sk-test-12345",
        "nested": {"auth_token": "tok-9999"},
        "items": [{"password": "pw-aaaa"}],
        "visible": "keep-me",
    }
    redacted = redact_sensitive_data(payload)
    assert redacted["api_key"] == "[REDACTED]"
    assert redacted["nested"]["auth_token"] == "[REDACTED]"
    assert redacted["items"][0]["password"] == "[REDACTED]"
    assert redacted["visible"] == "keep-me"


def test_beyond_cap_subtree_redacted_wholesale() -> None:
    node: dict[str, object] = {"token": "deep-secret-val"}
    for i in range(20):
        node = {f"k{i}": node}
    redacted = redact_sensitive_data({"outer": node})
    # The subtree rooted past the recursion cap is replaced wholesale.
    assert redacted != node
    assert "deep-secret-val" not in repr(redacted)


def test_sensitive_text_scrub_and_iteration() -> None:
    payload = {"api_key": "sk-live-999", "note": "ordinary"}
    secrets = set(iter_sensitive_values(payload))
    assert secrets == {"sk-live-999"}
    text = "error: api_key=sk-live-999 while reading ordinary"
    scrubbed = redact_sensitive_text(text, payload)
    assert "sk-live-999" not in scrubbed
    assert "[REDACTED]" in scrubbed
    assert "ordinary" in scrubbed
