export type PlanTier = "local_free" | "cloud_pro" | "enterprise";

export type EntitledTier = "cloud_pro" | "enterprise";

export interface EntitlementPayload {
  product: "personal-agent-harness";
  tier: EntitledTier;
  email: string;
  entitlementId: string;
  issuedAt: string;
  expiresAt?: string;
}

export interface VerifiedEntitlement {
  product: "personal-agent-harness";
  tier: EntitledTier;
  email: string;
  entitlementId: string;
  issuedAt: string;
  expiresAt: string | null;
}

export interface EntitlementRecord {
  id: number;
  tier: PlanTier;
  email: string;
  entitlementId: string;
  issuedAt: string;
  expiresAt: string | null;
  tokenDigest: string;
  updatedAt: string;
}

export interface LeaseRecord {
  name: string;
  ownerId: string;
  generation: number;
  fencingToken: string;
  expiresAt: string;
  updatedAt: string;
}

export type ApprovalStatus =
  | "pending"
  | "approved"
  | "rejected"
  | "dispatching"
  | "completed"
  | "failed_undispatched"
  | "uncertain";

export interface ApprovalRecord {
  id: string;
  digest: string;
  binding: string;
  expiresAt: string;
  status: ApprovalStatus;
  decision: string | null;
  decidedBy: string | null;
  dispatchClaimedAt: string | null;
  receiptId: string | null;
  resultJson: string | null;
  reconciliationNote: string | null;
  updatedAt: string;
}

export type ScheduleKind = "once" | "interval" | "cron";

export interface ScheduleRecord {
  id: string;
  name: string;
  kind: ScheduleKind;
  intervalSeconds: number | null;
  timezone: string;
  nextDueAt: string;
  lastDueAt: string | null;
  enabled: boolean;
  payloadJson: string;
  updatedAt: string;
}

export interface ScheduleOccurrenceRecord {
  occurrenceKey: string;
  scheduleId: string;
  dueAt: string;
  taskId: string;
  createdAt: string;
}

export type ArtifactState = "staged" | "published" | "purged";

export interface ArtifactRecord {
  id: string;
  objectKey: string;
  checksum: string;
  contentType: string;
  byteSize: number;
  privacyRevision: number;
  state: ArtifactState;
  dataBase64?: string | null;
  createdAt: string;
  updatedAt: string;
}

export interface BillingWebhookEvent {
  eventName: string;
  workspaceId: string;
  email: string;
  entitlementId?: string;
  tier?: PlanTier;
  expiresAt?: string | null;
  raw?: Record<string, unknown>;
}

export interface SqlCursorLike {
  toArray(): Record<string, unknown>[];
}

export interface SqlStorageLike {
  exec(query: string, ...bindings: unknown[]): SqlCursorLike;
}

export interface DurableStorageLike {
  sql: SqlStorageLike;
  setAlarm?(scheduledTime: number | Date): Promise<void>;
  getAlarm?(): Promise<number | null>;
  deleteAlarm?(): Promise<void>;
  transactionSync?<T>(callback: () => T): T;
}

export interface DurableObjectStateLike {
  storage: DurableStorageLike;
  id?: { toString(): string };
  blockConcurrencyWhile?<T>(callback: () => Promise<T>): Promise<T>;
}

export interface DurableObjectStubLike {
  fetch(input: Request | string, init?: RequestInit): Promise<Response>;
}

export interface DurableObjectNamespaceLike {
  idFromName(name: string): unknown;
  get(id: unknown): DurableObjectStubLike;
}

export interface R2ObjectLike {
  arrayBuffer(): Promise<ArrayBuffer>;
  text(): Promise<string>;
}

export interface R2BucketLike {
  put(key: string, value: unknown, options?: Record<string, unknown>): Promise<unknown>;
  get(key: string): Promise<R2ObjectLike | null>;
  delete(key: string | string[]): Promise<void>;
}

export interface AccessClaims {
  sub: string;
  email: string;
  iss: string;
  aud: string | string[];
  exp: number;
  nbf?: number;
}

export interface Env {
  WORKSPACES: DurableObjectNamespaceLike;
  ARTIFACTS?: R2BucketLike;
  ACCESS_AUD?: string;
  ACCESS_ISSUER?: string;
  BILLING_WEBHOOK_SECRET?: string;
  ENTITLEMENT_SIGNING_KEY?: string;
  ENTITLEMENT_PUBLIC_KEY?: string;
  DEFAULT_WORKSPACE_ID?: string;
}
