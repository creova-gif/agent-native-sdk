/**
 * EXP-A / T8 (TS mirror): egress outbox contract for AgentNativeTSRegistry.
 *
 * Mirrors the Python `agent_native_sdk.egress` contract: durable-envelope
 * events (`event_uuid` independent of `idempotency_key`, `schema_version`,
 * immutable `cluster_instance_id`, `org_id`, backend-issued `record_seq`,
 * `occurred_at`), the `PENDING -> COMMIT_CONFIRMED -> FLUSHED` state machine
 * plus `ABORTED` tombstones, best-effort append semantics (never throws into
 * the request path), bounded capacity with stop-new + coalesced `gap.marker`
 * events, and `claim_batch`/`ack_batch`/`release_batch` fencing for
 * multi-worker flushers.
 *
 * Durability tier: the TS registry's record store is in-memory
 * (`store_backend: "in_memory"`), so this queue is in-memory too — the same
 * tier. The Python/FastAPI deployment path uses the SQLite WAL sidecar
 * (`sdk_egress_queue.db`) for cross-restart durability.
 */

export const EGRESS_SCHEMA_VERSION = "agent-sdk-egress/1";

export const EGRESS_STATE_PENDING = "PENDING";
export const EGRESS_STATE_COMMIT_CONFIRMED = "COMMIT_CONFIRMED";
export const EGRESS_STATE_FLUSHED = "FLUSHED";
export const EGRESS_STATE_ABORTED = "ABORTED";

const KIND_RECORD_COMMITTED = "record.committed";
const KIND_APPROVAL_GRANTED = "approval.granted";
const KIND_GAP_MARKER = "gap.marker";
const TRANSITIONABLE_STATES = new Set([
  EGRESS_STATE_PENDING,
  EGRESS_STATE_COMMIT_CONFIRMED,
  EGRESS_STATE_ABORTED,
  EGRESS_STATE_FLUSHED,
]);
const DELIVERABLE_STATES = new Set([
  EGRESS_STATE_PENDING,
  EGRESS_STATE_COMMIT_CONFIRMED,
  EGRESS_STATE_ABORTED,
]);

export type EgressState =
  | typeof EGRESS_STATE_PENDING
  | typeof EGRESS_STATE_COMMIT_CONFIRMED
  | typeof EGRESS_STATE_FLUSHED
  | typeof EGRESS_STATE_ABORTED;

export interface EgressEvent {
  seq: number;
  eventUuid: string;
  schemaVersion: string;
  kind: string;
  state: EgressState;
  orgId: string;
  clusterInstanceId: string;
  clusterId: string;
  occurredAt: string;
  idempotencyKey?: string;
  recordSeq?: number;
  payload: Record<string, unknown>;
  claimOwner?: string;
  fencingToken: number;
  claimExpiresAtMs?: number;
  attempts: number;
  flushedAt?: string;
  createdAt: string;
}

export interface EgressWireEvent {
  event_uuid: string;
  schema_version: string;
  kind: string;
  state: EgressState;
  org_id: string;
  cluster_instance_id: string;
  cluster_id: string;
  idempotency_key?: string;
  record_seq?: number;
  occurred_at: string;
  payload: Record<string, unknown>;
}

export interface EgressFlushPayload {
  schema_version: string;
  cluster_instance_id: string;
  batch_id: string;
  events: EgressWireEvent[];
}

export interface EgressQueueOptions {
  maxPending?: number;
  instanceId?: string;
  /** Display cluster identity stamped on every event (D25); "default" fallback. */
  clusterId?: string;
}

export interface EgressClaimOptions {
  limit?: number;
  leaseMs?: number;
}

export interface EgressReconcileOptions {
  minAgeMs?: number;
  limit?: number;
}

export interface EgressStats {
  depth: number;
  maxPending: number;
  droppedTotal: number;
  appendLostTotal: number;
  flushedTotal: number;
  gapDropsPending: number;
}

export interface EgressRecordLookup {
  (orgId: string, idempotencyKey: string): { status?: string; recordSeq?: number } | undefined;
}

function toWire(event: EgressEvent): EgressWireEvent {
  const wire: EgressWireEvent = {
    event_uuid: event.eventUuid,
    schema_version: event.schemaVersion,
    kind: event.kind,
    state: event.state,
    org_id: event.orgId,
    cluster_instance_id: event.clusterInstanceId,
    cluster_id: event.clusterId,
    occurred_at: event.occurredAt,
    payload: event.payload,
  };
  if (event.idempotencyKey !== undefined) {
    wire.idempotency_key = event.idempotencyKey;
  }
  if (event.recordSeq !== undefined) {
    wire.record_seq = event.recordSeq;
  }
  return wire;
}

export class EgressQueue {
  readonly instanceId: string;
  readonly clusterId: string;
  private readonly maxPending: number;
  private readonly events = new Map<string, EgressEvent>();
  private seqCounter = 0;
  private droppedTotal = 0;
  private appendLostTotal = 0;
  private flushedTotal = 0;
  private gapDropsPending = 0;
  private closed = false;

  constructor(options: EgressQueueOptions = {}) {
    this.maxPending = Math.max(1, options.maxPending ?? 50_000);
    this.instanceId = options.instanceId ?? crypto.randomUUID().replace(/-/g, "");
    this.clusterId = options.clusterId ?? "default";
  }

  ping(): boolean {
    return !this.closed;
  }

  close(): void {
    this.closed = true;
  }

  depth(): number {
    let n = 0;
    for (const event of this.events.values()) {
      if (event.state !== EGRESS_STATE_FLUSHED) {
        n += 1;
      }
    }
    return n;
  }

  stats(): EgressStats {
    return {
      depth: this.depth(),
      maxPending: this.maxPending,
      droppedTotal: this.droppedTotal,
      appendLostTotal: this.appendLostTotal,
      flushedTotal: this.flushedTotal,
      gapDropsPending: this.gapDropsPending,
    };
  }

  append(
    kind: string,
    opts: {
      orgId: string;
      payload?: Record<string, unknown>;
      idempotencyKey?: string;
      recordSeq?: number;
      occurredAt?: string;
      state?: EgressState;
    }
  ): string | undefined {
    if (this.closed) {
      return undefined;
    }
    if (kind !== KIND_GAP_MARKER && this.depth() >= this.maxPending) {
      this.droppedTotal += 1;
      this.gapDropsPending += 1;
      return undefined;
    }
    const eventUuid = crypto.randomUUID().replace(/-/g, "");
    const now = new Date().toISOString();
    this.seqCounter += 1;
    const event: EgressEvent = {
      seq: this.seqCounter,
      eventUuid,
      schemaVersion: EGRESS_SCHEMA_VERSION,
      kind,
      state: opts.state ?? EGRESS_STATE_PENDING,
      orgId: opts.orgId,
      clusterInstanceId: this.instanceId,
      clusterId: this.clusterId,
      occurredAt: opts.occurredAt ?? now,
      payload: opts.payload ?? {},
      fencingToken: 0,
      attempts: 0,
      createdAt: now,
    };
    if (opts.idempotencyKey !== undefined) {
      event.idempotencyKey = opts.idempotencyKey;
    }
    if (opts.recordSeq !== undefined) {
      event.recordSeq = opts.recordSeq;
    }
    this.events.set(eventUuid, event);
    return eventUuid;
  }

  appendRecordPending(opts: {
    orgId: string;
    idempotencyKey: string;
    payload: Record<string, unknown>;
    occurredAt?: string;
  }): string | undefined {
    return this.append(KIND_RECORD_COMMITTED, {
      orgId: opts.orgId,
      idempotencyKey: opts.idempotencyKey,
      payload: opts.payload,
      occurredAt: opts.occurredAt,
      state: EGRESS_STATE_PENDING,
    });
  }

  appendApprovalGranted(opts: {
    orgId: string;
    payload: Record<string, unknown>;
    occurredAt?: string;
  }): string | undefined {
    // Settled grant event — COMMIT_CONFIRMED immediately: the approval row is
    // a fact the moment it lands, with no pending/commit lifecycle to guard.
    return this.append(KIND_APPROVAL_GRANTED, {
      orgId: opts.orgId,
      payload: opts.payload,
      occurredAt: opts.occurredAt,
      state: EGRESS_STATE_COMMIT_CONFIRMED,
    });
  }

  private transition(eventUuid: string, newState: EgressState, recordSeq?: number): boolean {
    if (this.closed) {
      return false;
    }
    const event = this.events.get(eventUuid);
    if (event === undefined || !TRANSITIONABLE_STATES.has(event.state)) {
      return false;
    }
    event.state = newState;
    if (recordSeq !== undefined && event.recordSeq === undefined) {
      event.recordSeq = recordSeq;
    }
    // Re-arm delivery if the row was already FLUSHED so the plane sees the
    // corrected marker state.
    event.flushedAt = undefined;
    event.claimOwner = undefined;
    event.claimExpiresAtMs = undefined;
    return true;
  }

  confirmCommit(eventUuid: string, recordSeq?: number): boolean {
    return this.transition(eventUuid, EGRESS_STATE_COMMIT_CONFIRMED, recordSeq);
  }

  abortEvent(eventUuid: string): boolean {
    return this.transition(eventUuid, EGRESS_STATE_ABORTED);
  }

  flushPendingGapMarker(orgId = ""): string | undefined {
    if (this.closed || this.gapDropsPending <= 0) {
      return undefined;
    }
    const pending = this.gapDropsPending;
    const droppedTotal = this.droppedTotal;
    const eventUuid = this.append(KIND_GAP_MARKER, {
      orgId,
      payload: {
        reason: "egress_buffer_full",
        dropped_since_last_marker: pending,
        dropped_total: droppedTotal,
      },
      state: EGRESS_STATE_COMMIT_CONFIRMED,
    });
    if (eventUuid === undefined) {
      return undefined;
    }
    this.gapDropsPending = 0;
    return eventUuid;
  }

  claimBatch(
    workerId: string,
    fencingToken: number,
    opts: EgressClaimOptions = {}
  ): EgressEvent[] {
    if (this.closed) {
      return [];
    }
    const limit = Math.max(1, opts.limit ?? 500);
    const leaseMs = Math.max(0, opts.leaseMs ?? 60_000);
    const now = Date.now();
    const leaseUntil = now + leaseMs;
    const claimable = Array.from(this.events.values())
      .filter(
        (e) =>
          DELIVERABLE_STATES.has(e.state) &&
          (e.claimExpiresAtMs === undefined || e.claimExpiresAtMs < now)
      )
      .sort((a, b) => a.seq - b.seq)
      .slice(0, limit);
    for (const event of claimable) {
      event.claimOwner = workerId;
      event.fencingToken = fencingToken;
      event.claimExpiresAtMs = leaseUntil;
      event.attempts += 1;
    }
    return claimable;
  }

  private claimScopedUpdate(
    workerId: string,
    fencingToken: number,
    eventUuids: string[],
    apply: (event: EgressEvent) => void
  ): number {
    let total = 0;
    for (const uuid of eventUuids) {
      const event = this.events.get(uuid);
      if (
        event !== undefined &&
        event.state !== EGRESS_STATE_FLUSHED &&
        event.claimOwner === workerId &&
        event.fencingToken === fencingToken
      ) {
        apply(event);
        total += 1;
      }
    }
    return total;
  }

  ackBatch(workerId: string, fencingToken: number, eventUuids: string[]): number {
    if (this.closed || eventUuids.length === 0) {
      return 0;
    }
    const acked = this.claimScopedUpdate(workerId, fencingToken, eventUuids, (event) => {
      event.state = EGRESS_STATE_FLUSHED;
      event.flushedAt = new Date().toISOString();
      event.claimOwner = undefined;
      event.claimExpiresAtMs = undefined;
    });
    this.flushedTotal += acked;
    return acked;
  }

  releaseBatch(workerId: string, fencingToken: number, eventUuids: string[]): number {
    if (this.closed || eventUuids.length === 0) {
      return 0;
    }
    return this.claimScopedUpdate(workerId, fencingToken, eventUuids, (event) => {
      event.claimOwner = undefined;
      event.claimExpiresAtMs = undefined;
    });
  }

  reconcilePending(
    recordLookup: EgressRecordLookup,
    opts: EgressReconcileOptions = {}
  ): { confirmed: number; aborted: number; skipped: number } {
    const counts = { confirmed: 0, aborted: 0, skipped: 0 };
    if (this.closed) {
      return counts;
    }
    const minAgeMs = Math.max(0, opts.minAgeMs ?? 0);
    const limit = Math.max(1, opts.limit ?? 1000);
    const cutoff = Date.now() - minAgeMs;
    const pending = Array.from(this.events.values())
      .filter((e) => e.state === EGRESS_STATE_PENDING && e.idempotencyKey !== undefined)
      .sort((a, b) => a.seq - b.seq)
      .slice(0, limit);
    for (const event of pending) {
      const createdMs = Date.parse(event.createdAt);
      if (!Number.isNaN(createdMs) && createdMs > cutoff) {
        counts.skipped += 1;
        continue;
      }
      const outcome = this.resolvePendingRow(event, recordLookup);
      counts[outcome] += 1;
    }
    return counts;
  }

  private resolvePendingRow(
    event: EgressEvent,
    recordLookup: EgressRecordLookup
  ): "confirmed" | "aborted" | "skipped" {
    let record: { status?: string; recordSeq?: number } | undefined;
    try {
      record = recordLookup(event.orgId, event.idempotencyKey as string);
    } catch {
      return "skipped";
    }
    if (record !== undefined) {
      const seq = record.recordSeq;
      return this.confirmCommit(event.eventUuid, seq) ? "confirmed" : "skipped";
    }
    return this.abortEvent(event.eventUuid) ? "aborted" : "skipped";
  }
}

export interface FlushResult {
  claimed: number;
  acked: number;
  released: number;
  statusCode?: number;
  error?: string;
}

export type EgressTransport = (
  url: string,
  payload: EgressFlushPayload,
  headers: Record<string, string>
) => Promise<[number, string]>;

const defaultTransport: EgressTransport = async (url, payload, headers) => {
  const resp = await fetch(url, {
    method: "POST",
    headers: { "content-type": "application/json", ...headers },
    body: JSON.stringify(payload),
  });
  return [resp.status, (await resp.text()).slice(0, 512)];
};

export interface EgressClientOptions {
  headers?: Record<string, string>;
  batchSize?: number;
  workerId?: string;
  leaseMs?: number;
  transport?: EgressTransport;
}

export class EgressClient {
  private readonly queue: EgressQueue;
  private readonly endpoint: string;
  private readonly headers: Record<string, string>;
  private readonly batchSize: number;
  private readonly workerId: string;
  private readonly leaseMs: number;
  private readonly transport: EgressTransport;
  private fenceCounter = Date.now() * 1000 + (process.pid % 4096) * 2 ** 20;

  constructor(queue: EgressQueue, endpoint: string, options: EgressClientOptions = {}) {
    this.queue = queue;
    this.endpoint = endpoint;
    this.headers = options.headers ?? {};
    this.batchSize = Math.max(1, options.batchSize ?? 500);
    this.workerId = options.workerId ?? `egress-${process.pid}-${crypto.randomUUID().slice(0, 6)}`;
    this.leaseMs = options.leaseMs ?? 60_000;
    this.transport = options.transport ?? defaultTransport;
  }

  private nextFence(): number {
    this.fenceCounter += 1;
    return this.fenceCounter;
  }

  async flushOnce(): Promise<FlushResult> {
    this.queue.flushPendingGapMarker("");
    const fence = this.nextFence();
    const events = this.queue.claimBatch(this.workerId, fence, {
      limit: this.batchSize,
      leaseMs: this.leaseMs,
    });
    if (events.length === 0) {
      return { claimed: 0, acked: 0, released: 0 };
    }
    const payload: EgressFlushPayload = {
      schema_version: EGRESS_SCHEMA_VERSION,
      cluster_instance_id: this.queue.instanceId,
      batch_id: crypto.randomUUID().replace(/-/g, ""),
      events: events.map(toWire),
    };
    const uuids = events.map((e) => e.eventUuid);
    let status: number;
    try {
      [status] = await this.transport(this.endpoint, payload, this.headers);
    } catch (err) {
      const released = this.queue.releaseBatch(this.workerId, fence, uuids);
      return { claimed: events.length, acked: 0, released, error: String(err).slice(0, 256) };
    }
    if (status >= 200 && status < 300) {
      const acked = this.queue.ackBatch(this.workerId, fence, uuids);
      return { claimed: events.length, acked, released: 0, statusCode: status };
    }
    const released = this.queue.releaseBatch(this.workerId, fence, uuids);
    return { claimed: events.length, acked: 0, released, statusCode: status };
  }

  async flushAll(maxRounds = 100): Promise<FlushResult> {
    const total: FlushResult = { claimed: 0, acked: 0, released: 0 };
    for (let i = 0; i < maxRounds; i += 1) {
      const res = await this.flushOnce();
      total.claimed += res.claimed;
      total.acked += res.acked;
      total.released += res.released;
      if (res.error !== undefined) {
        total.error = res.error;
        total.statusCode = res.statusCode;
        break;
      }
      if (res.claimed === 0) {
        break;
      }
    }
    return total;
  }
}
