# Customer notification — ingest outage

> Email template. Send to each affected org's operator contact once the
> outage exceeds 15 minutes (spec §7.8). Send a RESOLVED follow-up.

Subject: [AgentNative] Ingest delayed for your traffic — INC-<id>

Hello <org contact>,

We detected an interruption in event ingestion affecting your
organization(s) <org_id list> starting <UTC>.

Current status: <investigating / mitigating>
Impact: governance records are delayed by approximately <N> minutes.
Actions already taken by your agents are unaffected; events buffered at the
SDK egress will backfill automatically. Events in the gap window <start–end,
if any> are marked as disclosed gaps and will not be billed.

Next update: <UTC> or on resolution, whichever is first.
Reference: incident INC-<id>. Reply to this message with questions.

— <operator name>, control plane operations

---

Subject: [RESOLVED] Ingest restored — INC-<id>

Ingest resumed at <UTC>. All buffered events were ingested; <N> gap-marked
windows were disclosed in reconciliation. No action is required on your side.
