"""AgentNativeSDK control plane — ingestion API + fleet/org/records read path.

MVP slice (T11b.1, ADR-010): the ``agent-sdk-egress/1`` ingestion spine —
per-org keyed ingest with ``event_uuid`` dedupe and forward-only event
state transitions (PENDING -> COMMIT_CONFIRMED | ABORTED), org-key
mint/revoke, and the quarantine-aware read path. UI, operator sessions,
pull path, and billing are deferred EXP-A components.
"""

__version__ = "0.1.0"
