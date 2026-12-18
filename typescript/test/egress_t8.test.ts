import assert from "node:assert/strict";
import {
  AgentNativeTSRegistry,
  EgressClient,
  EgressQueue,
  EGRESS_STATE_ABORTED,
  EGRESS_STATE_COMMIT_CONFIRMED,
  EGRESS_STATE_FLUSHED,
  EGRESS_STATE_PENDING,
} from "../src/index.ts";
import type { ActionDefinition, ExecuteResult } from "../src/index.ts";

function must<T>(v: T | undefined): T {
  if (v === undefined) {
    throw new Error("expected defined value");
  }
  return v;
}

function makeAction(name: string): ActionDefinition<Record<string, unknown>, unknown> {
  return {
    name,
    description: `${name} test action`,
    method: "POST",
    path: `/t8/${name}`,
    inputSchema: { type: "object", properties: { amount: { type: "number" } } },
    handler: async (input) => ({ ok: true, got: input }),
  };
}

function testQueueLifecycleAndEnvelope(): void {
  const q = new EgressQueue();
  const uuid = must(q.appendRecordPending({
    orgId: "org_t8",
    idempotencyKey: "key-1",
    payload: { action_name: "charge" },
  }));
  assert.notEqual(uuid, "key-1");
  assert.equal(q.confirmCommit(uuid, 42), true);

  const events = q.claimBatch("w1", 100, { limit: 10 });
  assert.equal(events.length, 1);
  const ev = events[0];
  assert.equal(ev.eventUuid, uuid);
  assert.equal(ev.kind, "record.committed");
  assert.equal(ev.state, EGRESS_STATE_COMMIT_CONFIRMED);
  assert.equal(ev.orgId, "org_t8");
  assert.equal(ev.clusterInstanceId, q.instanceId);
  assert.equal(ev.recordSeq, 42);
  assert.equal(ev.idempotencyKey, "key-1");
  assert.ok(ev.schemaVersion.startsWith("agent-sdk-egress/"));

  assert.equal(q.ackBatch("w1", 100, [uuid]), 1);
  // Double-ack is a no-op (duplicate flush safety).
  assert.equal(q.ackBatch("w1", 100, [uuid]), 0);
  q.close();
}

function testCapacityFullStopNewAndGapMarker(): void {
  const q = new EgressQueue({ maxPending: 2 });
  assert.ok(q.appendRecordPending({ orgId: "o", idempotencyKey: "a", payload: {} }));
  assert.ok(q.appendRecordPending({ orgId: "o", idempotencyKey: "b", payload: {} }));
  assert.equal(
    q.appendRecordPending({ orgId: "o", idempotencyKey: "c", payload: {} }),
    undefined
  );
  assert.equal(q.stats().droppedTotal, 1);
  assert.equal(q.stats().depth, 2);

  const marker = must(q.flushPendingGapMarker("o"));
  const byUuid = new Map(q.claimBatch("w", 1, { limit: 10 }).map((e) => [e.eventUuid, e]));
  assert.equal(byUuid.get(marker)?.kind, "gap.marker");
  assert.equal(byUuid.get(marker)?.state, EGRESS_STATE_COMMIT_CONFIRMED);
  assert.equal(byUuid.get(marker)?.payload.dropped_since_last_marker, 1);
  q.close();
}

function testClaimFencingRejectsStaleWorkers(): void {
  const q = new EgressQueue();
  const u1 = must(q.appendRecordPending({ orgId: "o", idempotencyKey: "a", payload: {} }));
  q.claimBatch("worker-a", 11, { limit: 10, leaseMs: 60_000 });
  assert.equal(q.claimBatch("worker-b", 22, { limit: 10 }).length, 0);
  assert.equal(q.ackBatch("worker-b", 22, [u1]), 0);
  assert.equal(q.releaseBatch("worker-b", 22, [u1]), 0);
  assert.equal(q.ackBatch("worker-a", 11, [u1]), 1);
  q.close();
}

function testReconcileConfirmsCommittedAbortsMissing(): void {
  const q = new EgressQueue();
  const done = must(q.appendRecordPending({ orgId: "o", idempotencyKey: "done", payload: {} }));
  const lost = must(q.appendRecordPending({ orgId: "o", idempotencyKey: "lost", payload: {} }));

  const counts = q.reconcilePending(
    (orgId, key) => (key === "done" ? { status: "COMMITTED", recordSeq: 99 } : undefined),
    { minAgeMs: 0 }
  );
  assert.deepEqual(counts, { confirmed: 1, aborted: 1, skipped: 0 });
  const byUuid = new Map(q.claimBatch("w", 1, { limit: 10 }).map((e) => [e.eventUuid, e]));
  assert.equal(byUuid.get(done)?.state, EGRESS_STATE_COMMIT_CONFIRMED);
  assert.equal(byUuid.get(done)?.recordSeq, 99);
  assert.equal(byUuid.get(lost)?.state, EGRESS_STATE_ABORTED);
  q.close();
}

async function testClientFlushAckRelease(): Promise<void> {
  const q = new EgressQueue();
  const u = must(q.appendRecordPending({ orgId: "o", idempotencyKey: "k", payload: {} }));
  const seen: unknown[] = [];
  const client = new EgressClient(q, "https://plane.example/ingest", {
    transport: async (_url, payload) => {
      seen.push(payload);
      return [200, "ok"];
    },
  });
  const res = await client.flushOnce();
  assert.equal(res.acked, 1);
  const body = seen[0] as { cluster_instance_id: string; events: { event_uuid: string }[] };
  assert.equal(body.cluster_instance_id, q.instanceId);
  assert.equal(body.events[0].event_uuid, u);

  // Failure path: transport throws -> released back to pool.
  const q2 = new EgressQueue();
  const u2 = must(q2.appendRecordPending({ orgId: "o", idempotencyKey: "k2", payload: {} }));
  const failing = new EgressClient(q2, "https://plane.example/ingest", {
    transport: async () => {
      throw new Error("plane down");
    },
  });
  const res2 = await failing.flushOnce();
  assert.ok(res2.error !== undefined && res2.released === 1);
  q.close();
  q2.close();
}

async function testDryRunEmitsApprovalGranted(): Promise<void> {
  const queue = new EgressQueue();
  const sdk = new AgentNativeTSRegistry({ appName: "T8-Approval", egressQueue: queue });
  sdk.registerAction({
    ...makeAction("refund_charge"),
    requireDryRun: true,
  });

  const dry = await sdk.execute("refund_charge", { amount: 7 }, {
    orgId: "org_t8",
    dryRun: true,
  });
  assert.equal(dry.status, 200);

  const grants = queue.claimBatch("t", 1, { limit: 10 })
    .filter((e) => e.kind === "approval.granted");
  assert.equal(grants.length, 1);
  const grant = grants[0];
  assert.equal(grant.state, EGRESS_STATE_COMMIT_CONFIRMED);
  assert.equal(grant.payload.action_name, "refund_charge");
  assert.equal(grant.payload.method, "POST");
  assert.equal(grant.payload.path, "/t8/refund_charge");
  assert.equal(typeof grant.payload.request_fingerprint, "string");
  assert.ok((grant.payload.expires_at as number) > 0);

  const live = await sdk.execute("refund_charge", { amount: 7 }, {
    orgId: "org_t8",
    idempotencyKey: "refund-1",
  });
  assert.equal(live.status, 200);

  const committed = queue.claimBatch("t2", 2, { limit: 10 })
    .filter((e) => e.kind === "record.committed" && e.state === EGRESS_STATE_COMMIT_CONFIRMED);
  assert.equal(committed.length, 1);
  assert.equal(
    committed[0].payload.request_fingerprint,
    grant.payload.request_fingerprint
  );
  // §5.2 — class + confidence stamp onto the record payload for the plane's
  // coverage-by-class rollup (never a flat %). refund_charge has no rollback
  // or readOnly → irreversible / 0.0.
  assert.equal(committed[0].payload.reversibility, "irreversible");
  assert.equal(committed[0].payload.rollback_confidence, 0.0);
  queue.close();
}

async function testRegistryEmitsConfirmedEvent(): Promise<void> {
  const queue = new EgressQueue();
  const sdk = new AgentNativeTSRegistry({ appName: "T8", egressQueue: queue });
  sdk.registerAction(makeAction("charge_card"));

  const res: ExecuteResult = await sdk.execute("charge_card", { amount: 10 }, {
    orgId: "org_t8",
    idempotencyKey: "charge-1",
  });
  assert.equal(res.status, 200);

  const events = queue.claimBatch("t", 1, { limit: 10 });
  assert.equal(events.length, 1);
  const ev = events[0];
  assert.equal(ev.kind, "record.committed");
  assert.equal(ev.state, EGRESS_STATE_COMMIT_CONFIRMED);
  assert.equal(ev.orgId, "org_t8");
  assert.equal(ev.idempotencyKey, "charge-1");
  assert.ok(ev.recordSeq !== undefined && ev.recordSeq > 0);
  assert.equal(ev.payload.action_name, "charge_card");
  assert.equal(ev.payload.method, "POST");
  assert.equal(ev.payload.path, "/t8/charge_card");

  // Keyless mutation emits nothing.
  const res2 = await sdk.execute("charge_card", { amount: 1 }, { orgId: "org_t8" });
  assert.equal(res2.status, 200);
  assert.equal(queue.claimBatch("t2", 2, { limit: 10 }).length, 0);

  const stats = sdk.getEgressStats();
  assert.ok(stats !== undefined && stats.depth === 1); // first event still unflushed
  queue.close();
}

export async function runEgressT8Suites(): Promise<void> {
  testQueueLifecycleAndEnvelope();
  testCapacityFullStopNewAndGapMarker();
  testClaimFencingRejectsStaleWorkers();
  testReconcileConfirmsCommittedAbortsMissing();
  await testClientFlushAckRelease();
  await testRegistryEmitsConfirmedEvent();
  await testDryRunEmitsApprovalGranted();
  console.log("T8 egress outbox suites passed.");
}
