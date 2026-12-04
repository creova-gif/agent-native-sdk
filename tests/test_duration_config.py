"""T0.6: duration-string / timedelta config acceptance on AgentNativeSDK."""

from __future__ import annotations

from datetime import timedelta

import pytest

from agent_native_sdk import AgentNativeSDK


def test_duration_strings_accepted() -> None:
    sdk = AgentNativeSDK(
        app_name="Dur",
        dry_run_ttl_seconds="15m",
        in_flight_ttl_seconds="90s",
        action_timeout_seconds="500ms",
    )
    assert sdk.dry_run_ttl_seconds == 900.0
    assert sdk.in_flight_ttl_seconds == 90.0
    assert sdk.action_timeout_seconds == 0.5


def test_timedelta_and_numeric_string_accepted() -> None:
    sdk = AgentNativeSDK(
        app_name="Dur",
        dry_run_ttl_seconds=timedelta(hours=1),
        in_flight_ttl_seconds="120",
    )
    assert sdk.dry_run_ttl_seconds == 3600.0
    assert sdk.in_flight_ttl_seconds == 120.0


def test_invalid_duration_rejected() -> None:
    with pytest.raises(ValueError, match="Invalid duration"):
        AgentNativeSDK(app_name="Dur", dry_run_ttl_seconds="soon")
    with pytest.raises(ValueError, match="must be > 0"):
        AgentNativeSDK(app_name="Dur", in_flight_ttl_seconds="0s")
    with pytest.raises(ValueError, match="must be a positive duration"):
        AgentNativeSDK(app_name="Dur", action_timeout_seconds=True)  # type: ignore[arg-type]
