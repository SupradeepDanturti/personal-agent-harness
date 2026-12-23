import type {
  ApprovalRecord,
  ApprovalStatus,
  ArtifactRecord,
  ArtifactState,
  DurableObjectStateLike,
  EntitlementRecord,
  Env,
  LeaseRecord,
  PlanTier,
  ScheduleKind,
  ScheduleOccurrenceRecord,
  ScheduleRecord,
  SqlStorageLike,
} from "./types.ts";

function nowUtc(nowIso?: string): Date {
  const date = nowIso ? new Date(nowIso) : new Date();
  if (!Number.isFinite(date.getTime())) {
    throw new Error("Invalid timestamp");
  }
  return date;
}

function isoUtc(date: Date): string {
  return date.toISOString();
}

function randomToken(prefix: string): string {
  const bytes = new Uint8Array(12);
  crypto.getRandomValues(bytes);
  let hex = "";
  for (let i = 0; i < bytes.length; i += 1) {
    hex += bytes[i].toString(16).padStart(2, "0");
  }
  return `${prefix}_${hex}`;
}

const MAX_INLINE_ARTIFACT_BYTES = 512 * 1024;

function decodedBase64ByteLength(value: string): number {
  const trimmed = value.trim();
  if (trimmed.length === 0) {
    return 0;
  }
  const normalized = trimmed.replace(/\s+/g, "");
  if (!/^[A-Za-z0-9+/]+={0,2}$/.test(normalized) || normalized.length % 4 !== 0) {
    throw new Error("Invalid artifact dataBase64");
  }
  const padding = normalized.endsWith("==") ? 2 : normalized.endsWith("=") ? 1 : 0;
  return (normalized.length * 3) / 4 - padding;
}

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json; charset=utf-8" },
  });
}

function rowToLease(row: Record<string, unknown>): LeaseRecord {
  return {
    name: String(row.name),
    ownerId: String(row.owner_id),
    generation: Number(row.generation),
    fencingToken: String(row.fencing_token),
    expiresAt: String(row.expires_at),
    updatedAt: String(row.updated_at),
  };
}

function rowToApproval(row: Record<string, unknown>): ApprovalRecord {
  return {
    id: String(row.id),
    digest: String(row.digest),
    binding: String(row.binding),
    expiresAt: String(row.expires_at),
    status: String(row.status) as ApprovalStatus,
    decision: row.decision === null || row.decision === undefined ? null : String(row.decision),
    decidedBy: row.decided_by === null || row.decided_by === undefined ? null : String(row.decided_by),
    dispatchClaimedAt:
      row.dispatch_claimed_at === null || row.dispatch_claimed_at === undefined
        ? null
        : String(row.dispatch_claimed_at),
    receiptId: row.receipt_id === null || row.receipt_id === undefined ? null : String(row.receipt_id),
    resultJson: row.result_json === null || row.result_json === undefined ? null : String(row.result_json),
    reconciliationNote:
      row.reconciliation_note === null || row.reconciliation_note === undefined
        ? null
        : String(row.reconciliation_note),
    updatedAt: String(row.updated_at),
  };
}

function rowToSchedule(row: Record<string, unknown>): ScheduleRecord {
  return {
    id: String(row.id),
    name: String(row.name),
    kind: String(row.kind) as ScheduleKind,
    intervalSeconds:
      row.interval_seconds === null || row.interval_seconds === undefined
        ? null
        : Number(row.interval_seconds),
    timezone: String(row.timezone),
    nextDueAt: String(row.next_due_at),
    lastDueAt: row.last_due_at === null || row.last_due_at === undefined ? null : String(row.last_due_at),
    enabled: Number(row.enabled) === 1,
    payloadJson: String(row.payload_json),
    updatedAt: String(row.updated_at),
  };
}

function rowToArtifact(row: Record<string, unknown>): ArtifactRecord {
  return {
    id: String(row.id),
    objectKey: String(row.object_key),
    checksum: String(row.checksum),
    contentType: String(row.content_type),
    byteSize: Number(row.byte_size),
    privacyRevision: Number(row.privacy_revision),
    state: String(row.state) as ArtifactState,
    createdAt: String(row.created_at),
    updatedAt: String(row.updated_at),
  };
}

function rowToEntitlement(row: Record<string, unknown>): EntitlementRecord {
  return {
    id: Number(row.id),
    tier: String(row.tier) as PlanTier,
    email: String(row.email),
    entitlementId: String(row.entitlement_id),
    issuedAt: String(row.issued_at),
    expiresAt: row.expires_at === null || row.expires_at === undefined ? null : String(row.expires_at),
    tokenDigest: String(row.token_digest),
    updatedAt: String(row.updated_at),
  };
}

export class WorkspaceDurableObject {
  private readonly state: DurableObjectStateLike;
  private readonly sql: SqlStorageLike;
  private readonly env?: Partial<Env>;

  constructor(state: DurableObjectStateLike, env?: Partial<Env>) {
    this.state = state;
    this.sql = state.storage.sql;
    this.env = env;
    this.initSchema();
  }

  private runTx<T>(fn: () => T): T {
    if (typeof this.state.storage.transactionSync === "function") {
      return this.state.storage.transactionSync(fn);
    }
    return fn();
  }

  private initSchema(): void {
    this.sql.exec(
      "CREATE TABLE IF NOT EXISTS tasks (" +
        "id TEXT PRIMARY KEY," +
        "kind TEXT NOT NULL," +
        "source_key TEXT UNIQUE," +
        "status TEXT NOT NULL," +
        "payload_json TEXT NOT NULL," +
        "created_at TEXT NOT NULL," +
        "updated_at TEXT NOT NULL" +
      ")",
    );
    this.sql.exec(
      "CREATE TABLE IF NOT EXISTS approvals (" +
        "id TEXT PRIMARY KEY," +
        "digest TEXT NOT NULL," +
        "binding TEXT NOT NULL," +
        "expires_at TEXT NOT NULL," +
        "status TEXT NOT NULL," +
        "decision TEXT," +
        "decided_by TEXT," +
        "dispatch_claimed_at TEXT," +
        "receipt_id TEXT," +
        "result_json TEXT," +
        "reconciliation_note TEXT," +
        "updated_at TEXT NOT NULL" +
      ")",
    );
    this.sql.exec(
      "CREATE TABLE IF NOT EXISTS schedules (" +
        "id TEXT PRIMARY KEY," +
        "name TEXT NOT NULL," +
        "kind TEXT NOT NULL," +
        "interval_seconds INTEGER," +
        "timezone TEXT NOT NULL," +
        "next_due_at TEXT NOT NULL," +
        "last_due_at TEXT," +
        "enabled INTEGER NOT NULL," +
        "payload_json TEXT NOT NULL," +
        "updated_at TEXT NOT NULL" +
      ")",
    );
    this.sql.exec(
      "CREATE TABLE IF NOT EXISTS schedule_occurrences (" +
        "occurrence_key TEXT PRIMARY KEY," +
        "schedule_id TEXT NOT NULL," +
        "due_at TEXT NOT NULL," +
        "task_id TEXT NOT NULL," +
        "created_at TEXT NOT NULL" +
      ")",
    );
    this.sql.exec(
      "CREATE TABLE IF NOT EXISTS artifacts (" +
        "id TEXT PRIMARY KEY," +
        "object_key TEXT NOT NULL," +
        "checksum TEXT NOT NULL," +
        "content_type TEXT NOT NULL," +
        "byte_size INTEGER NOT NULL," +
        "privacy_revision INTEGER NOT NULL," +
        "state TEXT NOT NULL," +
        "created_at TEXT NOT NULL," +
        "updated_at TEXT NOT NULL" +
      ")",
    );
    this.sql.exec(
      "CREATE TABLE IF NOT EXISTS leases (" +
        "name TEXT PRIMARY KEY," +
        "owner_id TEXT NOT NULL," +
        "generation INTEGER NOT NULL," +
        "fencing_token TEXT NOT NULL," +
        "expires_at TEXT NOT NULL," +
        "updated_at TEXT NOT NULL" +
      ")",
    );
    this.sql.exec(
      "CREATE TABLE IF NOT EXISTS entitlements (" +
        "id INTEGER PRIMARY KEY CHECK (id = 1)," +
        "tier TEXT NOT NULL," +
        "email TEXT NOT NULL," +
        "entitlement_id TEXT NOT NULL," +
        "issued_at TEXT NOT NULL," +
        "expires_at TEXT," +
        "token_digest TEXT NOT NULL," +
        "updated_at TEXT NOT NULL" +
      ")",
    );
    this.sql.exec(
      "CREATE TABLE IF NOT EXISTS artifact_blobs (" +
        "artifact_id TEXT PRIMARY KEY," +
        "data_base64 TEXT NOT NULL," +
        "updated_at TEXT NOT NULL" +
      ")",
    );
    this.sql.exec(
      "CREATE TABLE IF NOT EXISTS idempotency_keys (" +
        "key TEXT PRIMARY KEY," +
        "scope TEXT NOT NULL," +
        "response_json TEXT NOT NULL," +
        "created_at TEXT NOT NULL" +
      ")",
    );
    this.sql.exec(
      "CREATE TABLE IF NOT EXISTS meta (" +
        "key TEXT PRIMARY KEY," +
        "value TEXT NOT NULL," +
        "updated_at TEXT NOT NULL" +
      ")",
    );
    const existing = this.sql
      .exec("SELECT value FROM meta WHERE key = ?", "privacy_revision")
      .toArray();
    if (existing.length === 0) {
      this.sql.exec(
        "INSERT INTO meta (key, value, updated_at) VALUES (?, ?, ?)",
        "privacy_revision",
        "1",
        isoUtc(new Date()),
      );
    }
  }

  getPrivacyRevision(): number {
    const rows = this.sql
      .exec("SELECT value FROM meta WHERE key = ?", "privacy_revision")
      .toArray();
    if (rows.length === 0) {
      return 1;
    }
    const parsed = Number.parseInt(String(rows[0].value), 10);
    return Number.isFinite(parsed) && parsed > 0 ? parsed : 1;
  }

  getLease(name: string): LeaseRecord | null {
    const rows = this.sql.exec("SELECT * FROM leases WHERE name = ?", name).toArray();
    return rows.length === 0 ? null : rowToLease(rows[0]);
  }

  claimLease(input: {
    name: string;
    ownerId: string;
    ttlSeconds: number;
    nowIso?: string;
  }): { ok: true; lease: LeaseRecord } | { ok: false; error: string; lease: LeaseRecord } {
    const now = nowUtc(input.nowIso);
    const ttlMs = Math.max(1, Math.floor(input.ttlSeconds)) * 1000;
    const expiresAt = isoUtc(new Date(now.getTime() + ttlMs));
    const updatedAt = isoUtc(now);
    return this.runTx(() => {
      const existing = this.getLease(input.name);
      if (existing && Date.parse(existing.expiresAt) > now.getTime()) {
        return { ok: false, error: "lease_held", lease: existing };
      }
      const nextGeneration = existing ? existing.generation + 1 : 1;
      const fencingToken = randomToken(`fence_${nextGeneration}`);
      this.sql.exec(
        "INSERT INTO leases (name, owner_id, generation, fencing_token, expires_at, updated_at) " +
          "VALUES (?, ?, ?, ?, ?, ?) " +
          "ON CONFLICT(name) DO UPDATE SET " +
          "owner_id = excluded.owner_id, " +
          "generation = excluded.generation, " +
          "fencing_token = excluded.fencing_token, " +
          "expires_at = excluded.expires_at, " +
          "updated_at = excluded.updated_at",
        input.name,
        input.ownerId,
        nextGeneration,
        fencingToken,
        expiresAt,
        updatedAt,
      );
      return {
        ok: true,
        lease: {
          name: input.name,
          ownerId: input.ownerId,
          generation: nextGeneration,
          fencingToken,
          expiresAt,
          updatedAt,
        },
      };
    });
  }

  renewLease(input: {
    name: string;
    ownerId: string;
    generation: number;
    fencingToken: string;
    ttlSeconds: number;
    nowIso?: string;
  }): { ok: true; lease: LeaseRecord } | { ok: false; error: string; lease: LeaseRecord | null } {
    const now = nowUtc(input.nowIso);
    const ttlMs = Math.max(1, Math.floor(input.ttlSeconds)) * 1000;
    const expiresAt = isoUtc(new Date(now.getTime() + ttlMs));
    const updatedAt = isoUtc(now);
    return this.runTx(() => {
      const existing = this.getLease(input.name);
      if (!existing) {
        return { ok: false, error: "lease_not_found", lease: null };
      }
      if (
        existing.ownerId !== input.ownerId ||
        existing.generation !== input.generation ||
        existing.fencingToken !== input.fencingToken
      ) {
        return { ok: false, error: "stale_lease", lease: existing };
      }
      if (Date.parse(existing.expiresAt) <= now.getTime()) {
        return { ok: false, error: "lease_expired", lease: existing };
      }
      this.sql.exec(
        "UPDATE leases SET expires_at = ?, updated_at = ? WHERE name = ? AND generation = ? AND fencing_token = ?",
        expiresAt,
        updatedAt,
        input.name,
        input.generation,
        input.fencingToken,
      );
      return {
        ok: true,
        lease: { ...existing, expiresAt, updatedAt },
      };
    });
  }

  releaseLease(input: {
    name: string;
    ownerId: string;
    generation: number;
    fencingToken: string;
  }): { ok: true } | { ok: false; error: string; lease: LeaseRecord | null } {
    return this.runTx(() => {
      const existing = this.getLease(input.name);
      if (!existing) {
        return { ok: false, error: "lease_not_found", lease: null };
      }
      if (
        existing.ownerId !== input.ownerId ||
        existing.generation !== input.generation ||
        existing.fencingToken !== input.fencingToken
      ) {
        return { ok: false, error: "stale_lease", lease: existing };
      }
      this.sql.exec(
        "DELETE FROM leases WHERE name = ? AND generation = ? AND fencing_token = ?",
        input.name,
        input.generation,
        input.fencingToken,
      );
      return { ok: true };
    });
  }

  getApproval(id: string): ApprovalRecord | null {
    const rows = this.sql.exec("SELECT * FROM approvals WHERE id = ?", id).toArray();
    return rows.length === 0 ? null : rowToApproval(rows[0]);
  }

  createApproval(input: {
    id: string;
    digest: string;
    binding: string;
    expiresAt: string;
    nowIso?: string;
  }): { ok: true; approval: ApprovalRecord } | { ok: false; error: string; approval: ApprovalRecord } {
    const now = isoUtc(nowUtc(input.nowIso));
    const expiresDate = nowUtc(input.expiresAt);
    return this.runTx(() => {
      const existing = this.getApproval(input.id);
      if (existing) {
        if (existing.digest === input.digest && existing.binding === input.binding) {
          return { ok: true, approval: existing };
        }
        return { ok: false, error: "approval_conflict", approval: existing };
      }
      const approval: ApprovalRecord = {
        id: input.id,
        digest: input.digest,
        binding: input.binding,
        expiresAt: isoUtc(expiresDate),
        status: "pending",
        decision: null,
        decidedBy: null,
        dispatchClaimedAt: null,
        receiptId: null,
        resultJson: null,
        reconciliationNote: null,
        updatedAt: now,
      };
      this.sql.exec(
        "INSERT INTO approvals (" +
          "id, digest, binding, expires_at, status, decision, decided_by, " +
          "dispatch_claimed_at, receipt_id, result_json, reconciliation_note, updated_at" +
        ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        approval.id,
        approval.digest,
        approval.binding,
        approval.expiresAt,
        approval.status,
        approval.decision,
        approval.decidedBy,
        approval.dispatchClaimedAt,
        approval.receiptId,
        approval.resultJson,
        approval.reconciliationNote,
        approval.updatedAt,
      );
      return { ok: true, approval };
    });
  }

  decideApproval(input: {
    id: string;
    decision: "approved" | "rejected";
    decidedBy: string;
    digest?: string;
    nowIso?: string;
  }): { ok: true; approval: ApprovalRecord } | { ok: false; error: string; approval: ApprovalRecord | null } {
    const now = nowUtc(input.nowIso);
    const updatedAt = isoUtc(now);
    return this.runTx(() => {
      const existing = this.getApproval(input.id);
      if (!existing) {
        return { ok: false, error: "not_found", approval: null };
      }
      if (input.digest && existing.digest !== input.digest) {
        return { ok: false, error: "digest_mismatch", approval: existing };
      }
      if (existing.status === input.decision && existing.decision === input.decision) {
        return { ok: true, approval: existing };
      }
      if (existing.status !== "pending") {
        return { ok: false, error: "already_decided", approval: existing };
      }
      if (Date.parse(existing.expiresAt) <= now.getTime()) {
        return { ok: false, error: "expired", approval: existing };
      }
      this.sql.exec(
        "UPDATE approvals SET status = ?, decision = ?, decided_by = ?, updated_at = ? WHERE id = ? AND status = 'pending'",
        input.decision,
        input.decision,
        input.decidedBy,
        updatedAt,
        input.id,
      );
      const updated = this.getApproval(input.id) as ApprovalRecord;
      return { ok: true, approval: updated };
    });
  }

  claimApprovalDispatch(input: {
    id: string;
    receiptId?: string;
    nowIso?: string;
  }): { ok: true; approval: ApprovalRecord } | { ok: false; error: string; approval: ApprovalRecord | null } {
    const now = nowUtc(input.nowIso);
    const updatedAt = isoUtc(now);
    return this.runTx(() => {
      const existing = this.getApproval(input.id);
      if (!existing) {
        return { ok: false, error: "not_found", approval: null };
      }
      if (existing.status === "uncertain") {
        return { ok: false, error: "uncertain_outcome", approval: existing };
      }
      if (existing.dispatchClaimedAt !== null || existing.status === "dispatching" || existing.status === "completed") {
        return { ok: false, error: "already_claimed", approval: existing };
      }
      if (existing.status !== "approved") {
        return { ok: false, error: "not_approved", approval: existing };
      }
      if (Date.parse(existing.expiresAt) <= now.getTime()) {
        return { ok: false, error: "expired", approval: existing };
      }
      const receiptId = input.receiptId && input.receiptId.trim().length > 0
        ? input.receiptId.trim()
        : `rcpt_${existing.id}`;
      this.sql.exec(
        "UPDATE approvals SET status = 'dispatching', dispatch_claimed_at = ?, receipt_id = ?, updated_at = ? " +
          "WHERE id = ? AND status = 'approved' AND dispatch_claimed_at IS NULL",
        updatedAt,
        receiptId,
        updatedAt,
        input.id,
      );
      const updated = this.getApproval(input.id) as ApprovalRecord;
      return { ok: true, approval: updated };
    });
  }

  markApprovalUncertain(input: {
    id: string;
    note: string;
    nowIso?: string;
  }): { ok: true; approval: ApprovalRecord } | { ok: false; error: string; approval: ApprovalRecord | null } {
    const updatedAt = isoUtc(nowUtc(input.nowIso));
    return this.runTx(() => {
      const existing = this.getApproval(input.id);
      if (!existing) {
        return { ok: false, error: "not_found", approval: null };
      }
      if (existing.status !== "dispatching" && existing.status !== "uncertain") {
        return { ok: false, error: "invalid_state", approval: existing };
      }
      this.sql.exec(
        "UPDATE approvals SET status = 'uncertain', reconciliation_note = ?, updated_at = ? WHERE id = ?",
        input.note,
        updatedAt,
        input.id,
      );
      return { ok: true, approval: this.getApproval(input.id) as ApprovalRecord };
    });
  }

  reconcileApproval(input: {
    id: string;
    outcome: "completed" | "failed_undispatched" | "rejected";
    receiptId?: string;
    result?: unknown;
    note: string;
    nowIso?: string;
  }): { ok: true; approval: ApprovalRecord } | { ok: false; error: string; approval: ApprovalRecord | null } {
    const updatedAt = isoUtc(nowUtc(input.nowIso));
    return this.runTx(() => {
      const existing = this.getApproval(input.id);
      if (!existing) {
        return { ok: false, error: "not_found", approval: null };
      }
      if (existing.status !== "dispatching" && existing.status !== "uncertain") {
        return { ok: false, error: "invalid_state", approval: existing };
      }
      const receiptId = input.receiptId ?? existing.receiptId;
      const resultJson = input.result !== undefined ? JSON.stringify(input.result) : existing.resultJson;
      this.sql.exec(
        "UPDATE approvals SET status = ?, receipt_id = ?, result_json = ?, reconciliation_note = ?, updated_at = ? " +
          "WHERE id = ?",
        input.outcome,
        receiptId,
        resultJson,
        input.note,
        updatedAt,
        input.id,
      );
      return { ok: true, approval: this.getApproval(input.id) as ApprovalRecord };
    });
  }

  listSchedules(): ScheduleRecord[] {
    return this.sql
      .exec("SELECT * FROM schedules ORDER BY next_due_at ASC, id ASC")
      .toArray()
      .map(rowToSchedule);
  }

  listOccurrences(scheduleId?: string): ScheduleOccurrenceRecord[] {
    const rows = scheduleId
      ? this.sql
          .exec(
            "SELECT * FROM schedule_occurrences WHERE schedule_id = ? ORDER BY due_at ASC",
            scheduleId,
          )
          .toArray()
      : this.sql
          .exec("SELECT * FROM schedule_occurrences ORDER BY due_at ASC")
          .toArray();
    return rows.map((row) => ({
      occurrenceKey: String(row.occurrence_key),
      scheduleId: String(row.schedule_id),
      dueAt: String(row.due_at),
      taskId: String(row.task_id),
      createdAt: String(row.created_at),
    }));
  }

  listTasks(): Record<string, unknown>[] {
    return this.sql.exec("SELECT * FROM tasks ORDER BY created_at ASC, id ASC").toArray();
  }

  private async rearmAlarm(): Promise<string | null> {
    const rows = this.sql
      .exec(
        "SELECT next_due_at FROM schedules WHERE enabled = 1 ORDER BY next_due_at ASC LIMIT 1",
      )
      .toArray();
    if (rows.length === 0) {
      if (typeof this.state.storage.deleteAlarm === "function") {
        await this.state.storage.deleteAlarm();
      }
      return null;
    }
    const nextAlarmAt = String(rows[0].next_due_at);
    if (typeof this.state.storage.setAlarm === "function") {
      await this.state.storage.setAlarm(Date.parse(nextAlarmAt));
    }
    return nextAlarmAt;
  }

  async upsertSchedule(input: {
    id: string;
    name: string;
    kind: ScheduleKind;
    intervalSeconds?: number | null;
    timezone?: string;
    nextDueAt: string;
    enabled?: boolean;
    payload?: unknown;
    nowIso?: string;
  }): Promise<{ schedule: ScheduleRecord; nextAlarmAt: string | null }> {
    const updatedAt = isoUtc(nowUtc(input.nowIso));
    const nextDueAt = isoUtc(nowUtc(input.nextDueAt));
    const intervalSeconds =
      input.kind === "interval"
        ? Math.max(1, Math.floor(input.intervalSeconds ?? 60))
        : input.intervalSeconds ?? null;
    const timezone = input.timezone && input.timezone.trim().length > 0 ? input.timezone.trim() : "UTC";
    const enabled = input.enabled === false ? 0 : 1;
    const payloadJson = JSON.stringify(input.payload ?? {});
    this.sql.exec(
      "INSERT INTO schedules (" +
        "id, name, kind, interval_seconds, timezone, next_due_at, last_due_at, enabled, payload_json, updated_at" +
      ") VALUES (?, ?, ?, ?, ?, ?, NULL, ?, ?, ?) " +
      "ON CONFLICT(id) DO UPDATE SET " +
        "name = excluded.name," +
        "kind = excluded.kind," +
        "interval_seconds = excluded.interval_seconds," +
        "timezone = excluded.timezone," +
        "next_due_at = excluded.next_due_at," +
        "enabled = excluded.enabled," +
        "payload_json = excluded.payload_json," +
        "updated_at = excluded.updated_at",
      input.id,
      input.name,
      input.kind,
      intervalSeconds,
      timezone,
      nextDueAt,
      enabled,
      payloadJson,
      updatedAt,
    );
    const nextAlarmAt = await this.rearmAlarm();
    const row = this.sql.exec("SELECT * FROM schedules WHERE id = ?", input.id).toArray()[0];
    return { schedule: rowToSchedule(row), nextAlarmAt };
  }

  async handleAlarm(nowIso?: string): Promise<{
    processed: number;
    createdOccurrences: ScheduleOccurrenceRecord[];
    nextAlarmAt: string | null;
  }> {
    const now = nowUtc(nowIso);
    const nowMs = now.getTime();
    const createdOccurrences: ScheduleOccurrenceRecord[] = [];
    let processed = 0;

    this.runTx(() => {
      const dueSchedules = this.sql
        .exec("SELECT * FROM schedules WHERE enabled = 1 ORDER BY next_due_at ASC, id ASC")
        .toArray()
        .map(rowToSchedule);

      for (const schedule of dueSchedules) {
        const dueMs = Date.parse(schedule.nextDueAt);
        if (!Number.isFinite(dueMs) || dueMs > nowMs) {
          continue;
        }
        processed += 1;

        let effectiveDueMs = dueMs;
        let nextDueAt: string | null = null;
        let nextEnabled = 1;

        if (schedule.kind === "once") {
          effectiveDueMs = dueMs;
          nextEnabled = 0;
          nextDueAt = schedule.nextDueAt;
        } else if (schedule.kind === "interval") {
          const stepMs = Math.max(1, schedule.intervalSeconds ?? 60) * 1000;
          const missedSteps = Math.floor((nowMs - dueMs) / stepMs);
          effectiveDueMs = dueMs + missedSteps * stepMs;
          nextDueAt = isoUtc(new Date(effectiveDueMs + stepMs));
        } else {
          const stepMs = 24 * 60 * 60 * 1000;
          const missedSteps = Math.floor((nowMs - dueMs) / stepMs);
          effectiveDueMs = dueMs + missedSteps * stepMs;
          nextDueAt = isoUtc(new Date(effectiveDueMs + stepMs));
        }

        const effectiveDueIso = isoUtc(new Date(effectiveDueMs));
        const occurrenceKey = `${schedule.id}:${effectiveDueIso}`;
        const existingOccurrence = this.sql
          .exec(
            "SELECT * FROM schedule_occurrences WHERE occurrence_key = ?",
            occurrenceKey,
          )
          .toArray();

        if (existingOccurrence.length === 0) {
          const taskId = `task_${schedule.id}_${effectiveDueMs}`;
          const createdAt = isoUtc(now);
          this.sql.exec(
            "INSERT OR IGNORE INTO tasks (id, kind, source_key, status, payload_json, created_at, updated_at) " +
              "VALUES (?, ?, ?, 'queued', ?, ?, ?)",
            taskId,
            "scheduled",
            occurrenceKey,
            schedule.payloadJson,
            createdAt,
            createdAt,
          );
          this.sql.exec(
            "INSERT OR IGNORE INTO schedule_occurrences (occurrence_key, schedule_id, due_at, task_id, created_at) " +
              "VALUES (?, ?, ?, ?, ?)",
            occurrenceKey,
            schedule.id,
            effectiveDueIso,
            taskId,
            createdAt,
          );
          createdOccurrences.push({
            occurrenceKey,
            scheduleId: schedule.id,
            dueAt: effectiveDueIso,
            taskId,
            createdAt,
          });
        }

        this.sql.exec(
          "UPDATE schedules SET last_due_at = ?, next_due_at = ?, enabled = ?, updated_at = ? WHERE id = ?",
          effectiveDueIso,
          nextDueAt,
          nextEnabled,
          isoUtc(now),
          schedule.id,
        );
      }
    });

    const nextAlarmAt = await this.rearmAlarm();
    return { processed, createdOccurrences, nextAlarmAt };
  }

  async alarm(): Promise<void> {
    await this.handleAlarm();
  }

  stageArtifact(input: {
    id: string;
    objectKey: string;
    checksum: string;
    contentType?: string;
    byteSize: number;
    dataBase64?: string;
    nowIso?: string;
  }): ArtifactRecord {
    const now = isoUtc(nowUtc(input.nowIso));
    const privacyRevision = this.getPrivacyRevision();
    const contentType =
      input.contentType && input.contentType.trim().length > 0
        ? input.contentType.trim()
        : "application/octet-stream";
    let inlineData: string | null = null;
    let resolvedByteSize = Math.max(0, Math.floor(input.byteSize));
    if (typeof input.dataBase64 === "string" && input.dataBase64.length > 0) {
      const normalized = input.dataBase64.replace(/\s+/g, "");
      const decodedBytes = decodedBase64ByteLength(normalized);
      if (decodedBytes > MAX_INLINE_ARTIFACT_BYTES) {
        throw new Error("Inline artifact exceeds 512 KiB limit");
      }
      if (!this.env?.ARTIFACTS) {
        inlineData = normalized;
        if (resolvedByteSize === 0) {
          resolvedByteSize = decodedBytes;
        }
      }
    }
    this.sql.exec(
      "INSERT INTO artifacts (" +
        "id, object_key, checksum, content_type, byte_size, privacy_revision, state, created_at, updated_at" +
      ") VALUES (?, ?, ?, ?, ?, ?, 'staged', ?, ?) " +
      "ON CONFLICT(id) DO UPDATE SET " +
        "object_key = excluded.object_key," +
        "checksum = excluded.checksum," +
        "content_type = excluded.content_type," +
        "byte_size = excluded.byte_size," +
        "privacy_revision = excluded.privacy_revision," +
        "state = 'staged'," +
        "updated_at = excluded.updated_at",
      input.id,
      input.objectKey,
      input.checksum,
      contentType,
      resolvedByteSize,
      privacyRevision,
      now,
      now,
    );
    if (inlineData !== null) {
      this.sql.exec(
        "INSERT INTO artifact_blobs (artifact_id, data_base64, updated_at) VALUES (?, ?, ?) " +
          "ON CONFLICT(artifact_id) DO UPDATE SET " +
          "data_base64 = excluded.data_base64," +
          "updated_at = excluded.updated_at",
        input.id,
        inlineData,
        now,
      );
    }
    const row = this.sql.exec("SELECT * FROM artifacts WHERE id = ?", input.id).toArray()[0];
    return rowToArtifact(row);
  }

  publishArtifact(input: {
    id: string;
    checksum: string;
    expectedPrivacyRevision?: number;
    nowIso?: string;
  }): { ok: true; artifact: ArtifactRecord } | { ok: false; error: string; artifact: ArtifactRecord | null } {
    const now = isoUtc(nowUtc(input.nowIso));
    return this.runTx(() => {
      const rows = this.sql.exec("SELECT * FROM artifacts WHERE id = ?", input.id).toArray();
      if (rows.length === 0) {
        return { ok: false, error: "not_found", artifact: null };
      }
      const existing = rowToArtifact(rows[0]);
      if (existing.state === "purged") {
        return { ok: false, error: "artifact_purged", artifact: existing };
      }
      const currentRevision = this.getPrivacyRevision();
      if (
        existing.privacyRevision !== currentRevision ||
        (input.expectedPrivacyRevision !== undefined &&
          input.expectedPrivacyRevision !== currentRevision)
      ) {
        return { ok: false, error: "stale_privacy_revision", artifact: existing };
      }
      if (existing.checksum !== input.checksum) {
        return { ok: false, error: "checksum_mismatch", artifact: existing };
      }
      if (existing.state === "published") {
        return { ok: true, artifact: existing };
      }
      this.sql.exec(
        "UPDATE artifacts SET state = 'published', updated_at = ? WHERE id = ? AND privacy_revision = ?",
        now,
        input.id,
        currentRevision,
      );
      const updated = this.sql.exec("SELECT * FROM artifacts WHERE id = ?", input.id).toArray()[0];
      return { ok: true, artifact: rowToArtifact(updated) };
    });
  }

  getArtifact(id: string): ArtifactRecord | null {
    const rows = this.sql.exec("SELECT * FROM artifacts WHERE id = ?", id).toArray();
    if (rows.length === 0) {
      return null;
    }
    const artifact = rowToArtifact(rows[0]);
    if (artifact.state !== "published" || artifact.privacyRevision !== this.getPrivacyRevision()) {
      return null;
    }
    const blobRows = this.sql
      .exec("SELECT data_base64 FROM artifact_blobs WHERE artifact_id = ?", id)
      .toArray();
    if (blobRows.length > 0) {
      artifact.dataBase64 = String(blobRows[0].data_base64);
    }
    return artifact;
  }

  async purgePrivacyRevision(nowIso?: string): Promise<{ privacyRevision: number; purgedKeys: string[] }> {
    const now = isoUtc(nowUtc(nowIso));
    const result = this.runTx(() => {
      const nextRevision = this.getPrivacyRevision() + 1;
      this.sql.exec(
        "INSERT INTO meta (key, value, updated_at) VALUES ('privacy_revision', ?, ?) " +
          "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
        String(nextRevision),
        now,
      );
      const staleRows = this.sql
        .exec(
          "SELECT id, object_key FROM artifacts WHERE privacy_revision < ? AND state != 'purged'",
          nextRevision,
        )
        .toArray();
      const purgedKeys = staleRows.map((row) => String(row.object_key));
      for (const row of staleRows) {
        this.sql.exec("DELETE FROM artifact_blobs WHERE artifact_id = ?", String(row.id));
      }
      this.sql.exec(
        "UPDATE artifacts SET state = 'purged', updated_at = ? WHERE privacy_revision < ? AND state != 'purged'",
        now,
        nextRevision,
      );
      return { privacyRevision: nextRevision, purgedKeys };
    });
    if (this.env?.ARTIFACTS && result.purgedKeys.length > 0) {
      await this.env.ARTIFACTS.delete(result.purgedKeys);
    }
    return result;
  }

  setEntitlement(input: {
    tier: PlanTier;
    email: string;
    entitlementId: string;
    issuedAt: string;
    expiresAt?: string | null;
    tokenDigest: string;
    nowIso?: string;
  }): EntitlementRecord {
    const updatedAt = isoUtc(nowUtc(input.nowIso));
    const expiresAt = input.expiresAt ?? null;
    this.sql.exec(
      "INSERT INTO entitlements (" +
        "id, tier, email, entitlement_id, issued_at, expires_at, token_digest, updated_at" +
      ") VALUES (1, ?, ?, ?, ?, ?, ?, ?) " +
      "ON CONFLICT(id) DO UPDATE SET " +
        "tier = excluded.tier," +
        "email = excluded.email," +
        "entitlement_id = excluded.entitlement_id," +
        "issued_at = excluded.issued_at," +
        "expires_at = excluded.expires_at," +
        "token_digest = excluded.token_digest," +
        "updated_at = excluded.updated_at",
      input.tier,
      input.email.trim().toLowerCase(),
      input.entitlementId,
      input.issuedAt,
      expiresAt,
      input.tokenDigest,
      updatedAt,
    );
    const row = this.sql.exec("SELECT * FROM entitlements WHERE id = 1").toArray()[0];
    return rowToEntitlement(row);
  }

  claimIdempotencyKey(
    key: string,
    nowIso?: string,
    scope = "webhook",
  ): { claimed: boolean; key: string } {
    const trimmedKey = key.trim();
    if (!trimmedKey) {
      throw new Error("Idempotency key is required");
    }
    const createdAt = isoUtc(nowUtc(nowIso));
    return this.runTx(() => {
      const existing = this.sql
        .exec("SELECT key FROM idempotency_keys WHERE key = ?", trimmedKey)
        .toArray();
      if (existing.length > 0) {
        return { claimed: false, key: trimmedKey };
      }
      this.sql.exec(
        "INSERT OR IGNORE INTO idempotency_keys (key, scope, response_json, created_at) VALUES (?, ?, ?, ?)",
        trimmedKey,
        scope,
        "{}",
        createdAt,
      );
      return { claimed: true, key: trimmedKey };
    });
  }

  clearEntitlement(): void {
    this.sql.exec("DELETE FROM entitlements WHERE id = 1");
  }

  getEntitlement(nowIso?: string): { activeTier: PlanTier; record: EntitlementRecord | null } {
    const rows = this.sql.exec("SELECT * FROM entitlements WHERE id = 1").toArray();
    if (rows.length === 0) {
      return { activeTier: "local_free", record: null };
    }
    const record = rowToEntitlement(rows[0]);
    const now = nowUtc(nowIso);
    if (record.expiresAt && Date.parse(record.expiresAt) <= now.getTime()) {
      return { activeTier: "local_free", record };
    }
    return { activeTier: record.tier, record };
  }

  async fetch(request: Request): Promise<Response> {
    const url = new URL(request.url);
    const path = url.pathname;
    const method = request.method.toUpperCase();

    try {
      if (path === "/entitlement" && method === "GET") {
        return jsonResponse(this.getEntitlement(url.searchParams.get("now") ?? undefined));
      }
      if (path === "/entitlement" && method === "PUT") {
        const body = (await request.json()) as {
          tier: PlanTier;
          email: string;
          entitlementId: string;
          issuedAt: string;
          expiresAt?: string | null;
          tokenDigest: string;
        };
        const record = this.setEntitlement(body);
        return jsonResponse({ ok: true, activeTier: record.tier, record });
      }
      if (path === "/entitlement" && method === "DELETE") {
        this.clearEntitlement();
        return jsonResponse({ ok: true, activeTier: "local_free", record: null });
      }

      if (path === "/lease/claim" && method === "POST") {
        const body = (await request.json()) as {
          name: string;
          ownerId: string;
          ttlSeconds: number;
          nowIso?: string;
        };
        const result = this.claimLease(body);
        return jsonResponse(result, result.ok ? 200 : 409);
      }
      if (path === "/lease/renew" && method === "POST") {
        const body = (await request.json()) as {
          name: string;
          ownerId: string;
          generation: number;
          fencingToken: string;
          ttlSeconds: number;
          nowIso?: string;
        };
        const result = this.renewLease(body);
        return jsonResponse(result, result.ok ? 200 : 409);
      }
      if (path === "/lease/release" && method === "POST") {
        const body = (await request.json()) as {
          name: string;
          ownerId: string;
          generation: number;
          fencingToken: string;
        };
        const result = this.releaseLease(body);
        return jsonResponse(result, result.ok ? 200 : 409);
      }
      if (path.startsWith("/lease/") && method === "GET") {
        const name = decodeURIComponent(path.slice("/lease/".length));
        const lease = this.getLease(name);
        return lease ? jsonResponse({ ok: true, lease }) : jsonResponse({ ok: false, error: "not_found" }, 404);
      }

      if (path === "/approvals" && method === "POST") {
        const body = (await request.json()) as {
          id: string;
          digest: string;
          binding: string;
          expiresAt: string;
          nowIso?: string;
        };
        const result = this.createApproval(body);
        return jsonResponse(result, result.ok ? 201 : 409);
      }
      const approvalMatch = path.match(/^\/approvals\/([^/]+)(?:\/(decide|claim|uncertain|reconcile))?$/);
      if (approvalMatch) {
        const id = decodeURIComponent(approvalMatch[1]);
        const action = approvalMatch[2];
        if (!action && method === "GET") {
          const approval = this.getApproval(id);
          return approval
            ? jsonResponse({ ok: true, approval })
            : jsonResponse({ ok: false, error: "not_found" }, 404);
        }
        if (action === "decide" && method === "POST") {
          const body = (await request.json()) as {
            decision: "approved" | "rejected";
            decidedBy: string;
            digest?: string;
            nowIso?: string;
          };
          const result = this.decideApproval({ id, ...body });
          return jsonResponse(result, result.ok ? 200 : result.error === "not_found" ? 404 : 409);
        }
        if (action === "claim" && method === "POST") {
          const body = (await request.json()) as { receiptId?: string; nowIso?: string };
          const result = this.claimApprovalDispatch({ id, ...body });
          return jsonResponse(result, result.ok ? 200 : result.error === "not_found" ? 404 : 409);
        }
        if (action === "uncertain" && method === "POST") {
          const body = (await request.json()) as { note: string; nowIso?: string };
          const result = this.markApprovalUncertain({ id, ...body });
          return jsonResponse(result, result.ok ? 200 : result.error === "not_found" ? 404 : 409);
        }
        if (action === "reconcile" && method === "POST") {
          const body = (await request.json()) as {
            outcome: "completed" | "failed_undispatched" | "rejected";
            receiptId?: string;
            result?: unknown;
            note: string;
            nowIso?: string;
          };
          const result = this.reconcileApproval({ id, ...body });
          return jsonResponse(result, result.ok ? 200 : result.error === "not_found" ? 404 : 409);
        }
      }

      if (path === "/schedules" && method === "GET") {
        return jsonResponse({ ok: true, schedules: this.listSchedules() });
      }
      if (path === "/schedules" && method === "POST") {
        const body = (await request.json()) as {
          id: string;
          name: string;
          kind: ScheduleKind;
          intervalSeconds?: number | null;
          timezone?: string;
          nextDueAt: string;
          enabled?: boolean;
          payload?: unknown;
          nowIso?: string;
        };
        const result = await this.upsertSchedule(body);
        return jsonResponse({ ok: true, ...result });
      }
      if (path === "/schedules/alarm" && method === "POST") {
        const body = (await request.json().catch(() => ({}))) as { nowIso?: string };
        const result = await this.handleAlarm(body.nowIso);
        return jsonResponse({ ok: true, ...result });
      }

      if (path === "/idempotency/claim" && method === "POST") {
        const body = (await request.json()) as {
          key: string;
          nowIso?: string;
          scope?: string;
        };
        const result = this.claimIdempotencyKey(body.key, body.nowIso, body.scope);
        return jsonResponse(result);
      }

      if (path === "/artifacts/stage" && method === "POST") {
        const body = (await request.json()) as {
          id: string;
          objectKey: string;
          checksum: string;
          contentType?: string;
          byteSize: number;
          dataBase64?: string;
          nowIso?: string;
        };
        const artifact = this.stageArtifact(body);
        return jsonResponse({ ok: true, artifact }, 201);
      }
      if (path === "/artifacts/purge" && method === "POST") {
        const body = (await request.json().catch(() => ({}))) as { nowIso?: string };
        const result = await this.purgePrivacyRevision(body.nowIso);
        return jsonResponse({ ok: true, ...result });
      }
      const artifactPublishMatch = path.match(/^\/artifacts\/([^/]+)\/publish$/);
      if (artifactPublishMatch && method === "POST") {
        const id = decodeURIComponent(artifactPublishMatch[1]);
        const body = (await request.json()) as {
          checksum: string;
          expectedPrivacyRevision?: number;
          nowIso?: string;
        };
        const result = this.publishArtifact({ id, ...body });
        return jsonResponse(result, result.ok ? 200 : result.error === "not_found" ? 404 : 409);
      }
      if (path.startsWith("/artifacts/") && method === "GET") {
        const id = decodeURIComponent(path.slice("/artifacts/".length));
        const artifact = this.getArtifact(id);
        return artifact
          ? jsonResponse({ ok: true, artifact })
          : jsonResponse({ ok: false, error: "not_found" }, 404);
      }

      if (path === "/tasks" && method === "GET") {
        return jsonResponse({ ok: true, tasks: this.listTasks() });
      }

      return jsonResponse({ ok: false, error: "not_found" }, 404);
    } catch (error) {
      const message = error instanceof Error ? error.message : "internal_error";
      return jsonResponse({ ok: false, error: message }, 400);
    }
  }
}
