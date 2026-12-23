import assert from "node:assert/strict";
import { DatabaseSync } from "node:sqlite";
import { describe, it } from "node:test";
import {
  base64UrlEncode,
  generateEntitlementKeypair,
  signEntitlement,
  verifyEntitlement,
  verifyHmacSignature,
} from "../src/entitlements.ts";
import { WorkspaceDurableObject } from "../src/workspace_do.ts";
import { createWorker, deriveWorkspaceId } from "../src/index.ts";

const TEXT_ENCODER = new TextEncoder();

async function hmacHex(body, secret) {
  const key = await crypto.subtle.importKey(
    "raw",
    TEXT_ENCODER.encode(secret),
    { name: "HMAC", hash: "SHA-256" },
    false,
    ["sign"],
  );
  const sig = new Uint8Array(
    await crypto.subtle.sign({ name: "HMAC", hash: "SHA-256" }, key, TEXT_ENCODER.encode(body)),
  );
  let hex = "";
  for (let i = 0; i < sig.length; i += 1) {
    hex += sig[i].toString(16).padStart(2, "0");
  }
  return hex;
}

async function generateRsaJwtKeypair(kid = "rsa-key-1") {
  const kp = await crypto.subtle.generateKey(
    {
      name: "RSASSA-PKCS1-v1_5",
      modulusLength: 2048,
      publicExponent: new Uint8Array([1, 0, 1]),
      hash: "SHA-256",
    },
    true,
    ["sign", "verify"],
  );
  const publicJwk = await crypto.subtle.exportKey("jwk", kp.publicKey);
  return {
    kid,
    privateKey: kp.privateKey,
    publicJwk: { ...publicJwk, kid, alg: "RS256", use: "sig" },
  };
}

async function generateEs256JwtKeypair(kid = "ec-key-1") {
  const kp = await crypto.subtle.generateKey(
    {
      name: "ECDSA",
      namedCurve: "P-256",
    },
    true,
    ["sign", "verify"],
  );
  const publicJwk = await crypto.subtle.exportKey("jwk", kp.publicKey);
  return {
    kid,
    privateKey: kp.privateKey,
    publicJwk: { ...publicJwk, kid, alg: "ES256", use: "sig" },
  };
}

async function signJwtRs256(payload, privateKey, kid = "rsa-key-1", headerExtra = {}) {
  const header = { alg: "RS256", typ: "JWT", kid, ...headerExtra };
  const h = base64UrlEncode(TEXT_ENCODER.encode(JSON.stringify(header)));
  const p = base64UrlEncode(TEXT_ENCODER.encode(JSON.stringify(payload)));
  const sig = new Uint8Array(
    await crypto.subtle.sign(
      { name: "RSASSA-PKCS1-v1_5" },
      privateKey,
      TEXT_ENCODER.encode(`${h}.${p}`),
    ),
  );
  return `${h}.${p}.${base64UrlEncode(sig)}`;
}

async function signJwtEs256(payload, privateKey, kid = "ec-key-1") {
  const header = { alg: "ES256", typ: "JWT", kid };
  const h = base64UrlEncode(TEXT_ENCODER.encode(JSON.stringify(header)));
  const p = base64UrlEncode(TEXT_ENCODER.encode(JSON.stringify(payload)));
  const sig = new Uint8Array(
    await crypto.subtle.sign(
      { name: "ECDSA", hash: "SHA-256" },
      privateKey,
      TEXT_ENCODER.encode(`${h}.${p}`),
    ),
  );
  return `${h}.${p}.${base64UrlEncode(sig)}`;
}

function makeFakeJwt(payload, header = { alg: "RS256", typ: "JWT", kid: "rsa-key-1" }) {
  const h = base64UrlEncode(TEXT_ENCODER.encode(JSON.stringify(header)));
  const p = base64UrlEncode(TEXT_ENCODER.encode(JSON.stringify(payload)));
  return `${h}.${p}.signature`;
}

function createSqliteDoHarness(env = {}) {
  const db = new DatabaseSync(":memory:");
  let scheduledAlarm = null;
  const sql = {
    exec(query, ...bindings) {
      const trimmed = query.trimStart().toUpperCase();
      if (trimmed.startsWith("SELECT")) {
        const rows = db.prepare(query).all(...bindings);
        return { toArray: () => rows.map((row) => ({ ...row })) };
      }
      db.prepare(query).run(...bindings);
      return { toArray: () => [] };
    },
  };
  const state = {
    storage: {
      sql,
      async setAlarm(ms) {
        scheduledAlarm = ms;
      },
      async getAlarm() {
        return scheduledAlarm;
      },
      async deleteAlarm() {
        scheduledAlarm = null;
      },
    },
  };
  const instance = new WorkspaceDurableObject(state, env);
  return {
    instance,
    db,
    getScheduledAlarm: () => scheduledAlarm,
  };
}

function createNamespace() {
  const objects = new Map();
  const capturedRequests = [];
  const deletedKeys = [];
  const artifacts = {
    async put() {},
    async get() {
      return null;
    },
    async delete(keys) {
      const list = Array.isArray(keys) ? keys : [keys];
      deletedKeys.push(...list);
    },
  };
  const namespace = {
    idFromName(name) {
      return name;
    },
    get(id) {
      const key = String(id);
      if (!objects.has(key)) {
        objects.set(key, createSqliteDoHarness({ ARTIFACTS: artifacts }));
      }
      const entry = objects.get(key);
      return {
        async fetch(input, init) {
          const req = input instanceof Request ? input : new Request(input, init);
          capturedRequests.push({
            workspaceId: key,
            url: req.url,
            method: req.method,
            headers: Object.fromEntries(req.headers.entries()),
          });
          return entry.instance.fetch(req);
        },
      };
    },
  };
  return { namespace, objects, capturedRequests, deletedKeys, artifacts };
}

describe("HMAC webhook signatures", () => {
  it("accepts valid raw hex and sha256= prefix signatures", async () => {
    const secret = "whsec_test_secret_123";
    const body = JSON.stringify({ event: "subscription_created", workspaceId: "ws-1" });
    const hex = await hmacHex(body, secret);
    assert.equal(await verifyHmacSignature(body, hex, secret), true);
    assert.equal(await verifyHmacSignature(body, `sha256=${hex}`, secret), true);
    assert.equal(await verifyHmacSignature(body, `SHA256=${hex.toUpperCase()}`, secret), true);
  });

  it("rejects tampered body, wrong secret, and missing header", async () => {
    const secret = "whsec_test_secret_123";
    const body = JSON.stringify({ event: "subscription_created", workspaceId: "ws-1" });
    const hex = await hmacHex(body, secret);
    assert.equal(await verifyHmacSignature(`${body} `, hex, secret), false);
    assert.equal(await verifyHmacSignature(body, hex, "wrong_secret"), false);
    assert.equal(await verifyHmacSignature(body, null, secret), false);
    assert.equal(await verifyHmacSignature(body, "sha256=deadbeef", secret), false);
  });
});

describe("Ed25519 HCLOUD1 entitlements", () => {
  it("roundtrips with both raw 32-byte key and PKCS#8 private key", async () => {
    const kp = await generateEntitlementKeypair();
    const tokenRaw = await signEntitlement(kp.privateKey, {
      tier: "cloud_pro",
      email: "Owner@Example.com",
      entitlementId: "ent_roundtrip_1",
      issuedAt: "2026-12-01T00:00:00Z",
      expiresAt: "2027-01-01T00:00:00Z",
    });
    assert.match(tokenRaw, /^HCLOUD1\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+$/);
    const verifiedRaw = await verifyEntitlement(tokenRaw, kp.publicKey, "2026-12-15T00:00:00Z");
    assert.deepEqual(verifiedRaw, {
      product: "personal-agent-harness",
      tier: "cloud_pro",
      email: "owner@example.com",
      entitlementId: "ent_roundtrip_1",
      issuedAt: "2026-12-01T00:00:00Z",
      expiresAt: "2027-01-01T00:00:00Z",
    });

    const tokenPkcs8 = await signEntitlement(kp.pkcs8PrivateKey, {
      tier: "enterprise",
      email: "admin@example.com",
      entitlementId: "ent_roundtrip_2",
      issuedAt: "2026-12-01T00:00:00Z",
    });
    const verifiedPkcs8 = await verifyEntitlement(tokenPkcs8, kp.publicKey, "2026-12-15T00:00:00Z");
    assert.equal(verifiedPkcs8.tier, "enterprise");
    assert.equal(verifiedPkcs8.expiresAt, null);
  });

  it("rejects tampered payload, expired token, and wrong product", async () => {
    const kp = await generateEntitlementKeypair();
    const token = await signEntitlement(kp.privateKey, {
      tier: "cloud_pro",
      email: "owner@example.com",
      entitlementId: "ent_1",
      issuedAt: "2026-01-01T00:00:00Z",
      expiresAt: "2026-02-01T00:00:00Z",
    });
    const [prefix, , sig] = token.split(".");
    const tamperedPayload = base64UrlEncode(
      TEXT_ENCODER.encode(
        JSON.stringify({
          email: "owner@example.com",
          entitlementId: "ent_1",
          expiresAt: "2099-01-01T00:00:00Z",
          issuedAt: "2026-01-01T00:00:00Z",
          product: "personal-agent-harness",
          tier: "enterprise",
        }),
      ),
    );
    await assert.rejects(
      () => verifyEntitlement(`${prefix}.${tamperedPayload}.${sig}`, kp.publicKey, "2026-01-15T00:00:00Z"),
      /signature/i,
    );
    await assert.rejects(
      () => verifyEntitlement(token, kp.publicKey, "2026-02-01T00:00:00Z"),
      /expired/i,
    );

    const wrongProductPayload = base64UrlEncode(
      TEXT_ENCODER.encode(
        JSON.stringify({
          email: "owner@example.com",
          entitlementId: "ent_2",
          issuedAt: "2026-01-01T00:00:00Z",
          product: "other-product",
          tier: "cloud_pro",
        }),
      ),
    );
    const pkcs8Bytes = Uint8Array.from(
      atob(kp.pkcs8PrivateKey.replace(/-/g, "+").replace(/_/g, "/")),
      (c) => c.charCodeAt(0),
    );
    const signingKey = await crypto.subtle.importKey("pkcs8", pkcs8Bytes, { name: "Ed25519" }, false, ["sign"]);
    const wrongSig = new Uint8Array(
      await crypto.subtle.sign(
        { name: "Ed25519" },
        signingKey,
        TEXT_ENCODER.encode(`HCLOUD1.${wrongProductPayload}`),
      ),
    );
    const wrongProductToken = `HCLOUD1.${wrongProductPayload}.${base64UrlEncode(wrongSig)}`;
    await assert.rejects(
      () => verifyEntitlement(wrongProductToken, kp.publicKey, "2026-01-15T00:00:00Z"),
      /different product/i,
    );
  });
});

describe("WorkspaceDurableObject authority contracts", () => {
  it("enforces compare-and-set lease fencing and reclaim after expiry", () => {
    const { instance } = createSqliteDoHarness();
    const first = instance.claimLease({
      name: "runtime",
      ownerId: "runner-a",
      ttlSeconds: 30,
      nowIso: "2026-12-23T12:00:00Z",
    });
    assert.equal(first.ok, true);
    assert.equal(first.lease.generation, 1);

    const contested = instance.claimLease({
      name: "runtime",
      ownerId: "runner-b",
      ttlSeconds: 30,
      nowIso: "2026-12-23T12:00:10Z",
    });
    assert.equal(contested.ok, false);
    assert.equal(contested.error, "lease_held");

    const renewed = instance.renewLease({
      name: "runtime",
      ownerId: "runner-a",
      generation: first.lease.generation,
      fencingToken: first.lease.fencingToken,
      ttlSeconds: 30,
      nowIso: "2026-12-23T12:00:15Z",
    });
    assert.equal(renewed.ok, true);

    const staleRenew = instance.renewLease({
      name: "runtime",
      ownerId: "runner-a",
      generation: 1,
      fencingToken: "fence_wrong",
      ttlSeconds: 30,
      nowIso: "2026-12-23T12:00:20Z",
    });
    assert.equal(staleRenew.ok, false);
    assert.equal(staleRenew.error, "stale_lease");

    const reclaimed = instance.claimLease({
      name: "runtime",
      ownerId: "runner-b",
      ttlSeconds: 30,
      nowIso: "2026-12-23T12:01:00Z",
    });
    assert.equal(reclaimed.ok, true);
    assert.equal(reclaimed.lease.generation, 2);
    assert.notEqual(reclaimed.lease.fencingToken, first.lease.fencingToken);

    const oldOwnerRenew = instance.renewLease({
      name: "runtime",
      ownerId: "runner-a",
      generation: first.lease.generation,
      fencingToken: first.lease.fencingToken,
      ttlSeconds: 30,
      nowIso: "2026-12-23T12:01:05Z",
    });
    assert.equal(oldOwnerRenew.ok, false);
    assert.equal(oldOwnerRenew.error, "stale_lease");

    const oldOwnerRelease = instance.releaseLease({
      name: "runtime",
      ownerId: "runner-a",
      generation: first.lease.generation,
      fencingToken: first.lease.fencingToken,
    });
    assert.equal(oldOwnerRelease.ok, false);
    assert.equal(oldOwnerRelease.error, "stale_lease");

    const validRelease = instance.releaseLease({
      name: "runtime",
      ownerId: "runner-b",
      generation: reclaimed.lease.generation,
      fencingToken: reclaimed.lease.fencingToken,
    });
    assert.equal(validRelease.ok, true);
    assert.equal(instance.getLease("runtime"), null);
  });

  it("enforces single-claim approval dispatch and keeps uncertain outcomes blocked until reconciled", () => {
    const { instance } = createSqliteDoHarness();
    const created = instance.createApproval({
      id: "apr_1",
      digest: "sha256:abc",
      binding: "gmail.send:msg1",
      expiresAt: "2026-12-23T13:00:00Z",
      nowIso: "2026-12-23T12:00:00Z",
    });
    assert.equal(created.ok, true);

    const conflict = instance.createApproval({
      id: "apr_1",
      digest: "sha256:different",
      binding: "gmail.send:msg1",
      expiresAt: "2026-12-23T13:00:00Z",
      nowIso: "2026-12-23T12:00:00Z",
    });
    assert.equal(conflict.ok, false);
    assert.equal(conflict.error, "approval_conflict");

    const claimBeforeApprove = instance.claimApprovalDispatch({
      id: "apr_1",
      nowIso: "2026-12-23T12:01:00Z",
    });
    assert.equal(claimBeforeApprove.ok, false);
    assert.equal(claimBeforeApprove.error, "not_approved");

    const decided = instance.decideApproval({
      id: "apr_1",
      decision: "approved",
      decidedBy: "owner@example.com",
      digest: "sha256:abc",
      nowIso: "2026-12-23T12:02:00Z",
    });
    assert.equal(decided.ok, true);
    assert.equal(decided.approval.status, "approved");

    const firstClaim = instance.claimApprovalDispatch({
      id: "apr_1",
      receiptId: "rcpt_100",
      nowIso: "2026-12-23T12:03:00Z",
    });
    assert.equal(firstClaim.ok, true);
    assert.equal(firstClaim.approval.status, "dispatching");
    assert.equal(firstClaim.approval.receiptId, "rcpt_100");

    const duplicateClaim = instance.claimApprovalDispatch({
      id: "apr_1",
      nowIso: "2026-12-23T12:03:01Z",
    });
    assert.equal(duplicateClaim.ok, false);
    assert.equal(duplicateClaim.error, "already_claimed");

    const uncertain = instance.markApprovalUncertain({
      id: "apr_1",
      note: "worker lost connection after dispatch boundary",
      nowIso: "2026-12-23T12:04:00Z",
    });
    assert.equal(uncertain.ok, true);
    assert.equal(uncertain.approval.status, "uncertain");

    const claimWhileUncertain = instance.claimApprovalDispatch({
      id: "apr_1",
      nowIso: "2026-12-23T12:05:00Z",
    });
    assert.equal(claimWhileUncertain.ok, false);
    assert.equal(claimWhileUncertain.error, "uncertain_outcome");

    const reconciled = instance.reconcileApproval({
      id: "apr_1",
      outcome: "completed",
      result: { providerMessageId: "gmail_99" },
      note: "confirmed delivered in sent folder",
      nowIso: "2026-12-23T12:06:00Z",
    });
    assert.equal(reconciled.ok, true);
    assert.equal(reconciled.approval.status, "completed");
    assert.equal(JSON.parse(reconciled.approval.resultJson).providerMessageId, "gmail_99");
  });

  it("deduplicates alarm wakeups and coalesces missed ticks", async () => {
    const { instance, getScheduledAlarm } = createSqliteDoHarness();
    const { nextAlarmAt } = await instance.upsertSchedule({
      id: "sch_1",
      name: "hourly-digest",
      kind: "interval",
      intervalSeconds: 3600,
      nextDueAt: "2026-12-23T10:00:00Z",
      payload: { task: "digest" },
      nowIso: "2026-12-23T09:00:00Z",
    });
    assert.equal(nextAlarmAt, "2026-12-23T10:00:00.000Z");
    assert.equal(getScheduledAlarm(), Date.parse("2026-12-23T10:00:00.000Z"));

    const coalesced = await instance.handleAlarm("2026-12-23T13:15:00Z");
    assert.equal(coalesced.processed, 1);
    assert.equal(coalesced.createdOccurrences.length, 1);
    assert.equal(coalesced.createdOccurrences[0].dueAt, "2026-12-23T13:00:00.000Z");
    assert.equal(coalesced.nextAlarmAt, "2026-12-23T14:00:00.000Z");

    const repeated = await instance.handleAlarm("2026-12-23T13:20:00Z");
    assert.equal(repeated.processed, 0);
    assert.equal(repeated.createdOccurrences.length, 0);
    assert.equal(instance.listOccurrences("sch_1").length, 1);
    assert.equal(instance.listTasks().length, 1);

    await instance.upsertSchedule({
      id: "sch_once",
      name: "one-shot",
      kind: "once",
      nextDueAt: "2026-12-23T13:30:00Z",
      nowIso: "2026-12-23T13:21:00Z",
    });
    const onceRun = await instance.handleAlarm("2026-12-23T13:31:00Z");
    assert.equal(onceRun.processed, 1);
    assert.equal(onceRun.createdOccurrences[0].scheduleId, "sch_once");
    const onceRecord = instance.listSchedules().find((s) => s.id === "sch_once");
    assert.equal(onceRecord.enabled, false);
    assert.equal(onceRun.nextAlarmAt, "2026-12-23T14:00:00.000Z");
  });

  it("rejects stale artifact publish after privacy revision purge", async () => {
    const deletedKeys = [];
    const { instance } = createSqliteDoHarness({
      ARTIFACTS: {
        async put() {},
        async get() {
          return null;
        },
        async delete(keys) {
          deletedKeys.push(...(Array.isArray(keys) ? keys : [keys]));
        },
      },
    });
    const stagedA = instance.stageArtifact({
      id: "art_a",
      objectKey: "ws-1/art_a/v1",
      checksum: "sha256:aaa",
      byteSize: 120,
      nowIso: "2026-12-23T12:00:00Z",
    });
    assert.equal(stagedA.privacyRevision, 1);
    assert.equal(instance.getArtifact("art_a"), null);

    const publishedA = instance.publishArtifact({
      id: "art_a",
      checksum: "sha256:aaa",
      expectedPrivacyRevision: 1,
      nowIso: "2026-12-23T12:01:00Z",
    });
    assert.equal(publishedA.ok, true);
    assert.equal(instance.getArtifact("art_a")?.state, "published");

    instance.stageArtifact({
      id: "art_b",
      objectKey: "ws-1/art_b/v1",
      checksum: "sha256:bbb",
      byteSize: 64,
      nowIso: "2026-12-23T12:02:00Z",
    });

    const purge = await instance.purgePrivacyRevision("2026-12-23T12:03:00Z");
    assert.equal(purge.privacyRevision, 2);
    assert.deepEqual(purge.purgedKeys.sort(), ["ws-1/art_a/v1", "ws-1/art_b/v1"]);
    assert.deepEqual(deletedKeys.sort(), ["ws-1/art_a/v1", "ws-1/art_b/v1"]);
    assert.equal(instance.getArtifact("art_a"), null);

    const stalePublish = instance.publishArtifact({
      id: "art_b",
      checksum: "sha256:bbb",
      expectedPrivacyRevision: 1,
      nowIso: "2026-12-23T12:04:00Z",
    });
    assert.equal(stalePublish.ok, false);
    assert.equal(stalePublish.error, "artifact_purged");

    const stagedC = instance.stageArtifact({
      id: "art_c",
      objectKey: "ws-1/art_c/v1",
      checksum: "sha256:ccc",
      byteSize: 32,
      nowIso: "2026-12-23T12:05:00Z",
    });
    assert.equal(stagedC.privacyRevision, 2);
    const staleExpected = instance.publishArtifact({
      id: "art_c",
      checksum: "sha256:ccc",
      expectedPrivacyRevision: 1,
      nowIso: "2026-12-23T12:05:30Z",
    });
    assert.equal(staleExpected.ok, false);
    assert.equal(staleExpected.error, "stale_privacy_revision");

    const publishedC = instance.publishArtifact({
      id: "art_c",
      checksum: "sha256:ccc",
      expectedPrivacyRevision: 2,
      nowIso: "2026-12-23T12:06:00Z",
    });
    assert.equal(publishedC.ok, true);
    assert.equal(instance.getArtifact("art_c")?.id, "art_c");
  });

  it("supports R2-free SQLite inline artifact storage fallback and enforces 512 KiB limit", async () => {
    const { instance, db } = createSqliteDoHarness();
    const payloadBytes = TEXT_ENCODER.encode("hello free-tier sqlite artifact");
    const dataBase64 = btoa(String.fromCharCode(...payloadBytes));

    const staged = instance.stageArtifact({
      id: "art_inline_1",
      objectKey: "ws-free/art_inline_1",
      checksum: "sha256:inline1",
      contentType: "text/plain",
      byteSize: payloadBytes.byteLength,
      dataBase64,
      nowIso: "2026-12-23T12:00:00Z",
    });
    assert.equal(staged.state, "staged");
    assert.equal(instance.getArtifact("art_inline_1"), null);

    const published = instance.publishArtifact({
      id: "art_inline_1",
      checksum: "sha256:inline1",
      expectedPrivacyRevision: 1,
      nowIso: "2026-12-23T12:01:00Z",
    });
    assert.equal(published.ok, true);

    const fetched = instance.getArtifact("art_inline_1");
    assert.equal(fetched?.state, "published");
    assert.equal(fetched?.dataBase64, dataBase64);

    const oversized = new Uint8Array(512 * 1024 + 1);
    let oversizedBase64 = "";
    const chunk = 0x8000;
    for (let i = 0; i < oversized.length; i += chunk) {
      oversizedBase64 += String.fromCharCode(...oversized.subarray(i, i + chunk));
    }
    oversizedBase64 = btoa(oversizedBase64);
    assert.throws(
      () =>
        instance.stageArtifact({
          id: "art_too_big",
          objectKey: "ws-free/art_too_big",
          checksum: "sha256:big",
          byteSize: oversized.byteLength,
          dataBase64: oversizedBase64,
          nowIso: "2026-12-23T12:01:30Z",
        }),
      /512 KiB/,
    );

    const purge = await instance.purgePrivacyRevision("2026-12-23T12:02:00Z");
    assert.equal(purge.privacyRevision, 2);
    assert.equal(instance.getArtifact("art_inline_1"), null);
    const remainingBlobs = db.prepare("SELECT COUNT(*) AS count FROM artifact_blobs").get();
    assert.equal(remainingBlobs.count, 0);
  });

  it("claims idempotency keys via method and POST /idempotency/claim route", async () => {
    const { instance } = createSqliteDoHarness();
    const first = instance.claimIdempotencyKey("evt_1", "2026-12-23T12:00:00Z");
    assert.deepEqual(first, { claimed: true, key: "evt_1" });
    const duplicate = instance.claimIdempotencyKey("evt_1", "2026-12-23T12:00:05Z");
    assert.deepEqual(duplicate, { claimed: false, key: "evt_1" });

    const routeFirst = await instance.fetch(
      new Request("https://workspace.internal/idempotency/claim", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ key: "evt_route_1", nowIso: "2026-12-23T12:00:10Z" }),
      }),
    );
    assert.equal(routeFirst.status, 200);
    assert.deepEqual(await routeFirst.json(), { claimed: true, key: "evt_route_1" });

    const routeDup = await instance.fetch(
      new Request("https://workspace.internal/idempotency/claim", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ key: "evt_route_1", nowIso: "2026-12-23T12:00:11Z" }),
      }),
    );
    assert.equal(routeDup.status, 200);
    assert.deepEqual(await routeDup.json(), { claimed: false, key: "evt_route_1" });
  });
});

describe("Worker edge router", () => {
  it("verifies RS256 and ES256 JWKS signatures and rejects forged, wrong-kid, and alg=none JWTs", async () => {
    const rsaKey = await generateRsaJwtKeypair("rsa-primary");
    const otherRsaKey = await generateRsaJwtKeypair("rsa-forged");
    const ecKey = await generateEs256JwtKeypair("ec-primary");
    let jwksFetchCount = 0;
    const { namespace, capturedRequests } = createNamespace();
    const worker = createWorker({
      now: () => new Date("2026-12-23T12:00:00Z"),
      fetchJwks: async (url) => {
        jwksFetchCount += 1;
        assert.equal(url, "https://example.cloudflareaccess.com/cdn-cgi/access/certs");
        return { keys: [rsaKey.publicJwk, ecKey.publicJwk] };
      },
    });
    const env = {
      WORKSPACES: namespace,
      ACCESS_ISSUER: "https://example.cloudflareaccess.com",
      ACCESS_AUD: "aud_harness_1",
      BILLING_WEBHOOK_SECRET: "whsec_edge",
    };

    const health = await worker.fetch(new Request("https://cloud.example.com/health"), env);
    assert.equal(health.status, 200);
    assert.deepEqual(await health.json(), { ok: true, service: "personal-agent-harness-cloud" });

    const missingJwt = await worker.fetch(
      new Request("https://cloud.example.com/api/me/entitlement"),
      env,
    );
    assert.equal(missingJwt.status, 401);

    const baseClaims = {
      iss: env.ACCESS_ISSUER,
      aud: env.ACCESS_AUD,
      sub: "sub_verified_42",
      email: "verified@example.com",
      exp: Math.floor(Date.parse("2026-12-23T13:00:00Z") / 1000),
    };
    const ownWorkspaceId = await deriveWorkspaceId(baseClaims.sub);

    const validRs256Jwt = await signJwtRs256(baseClaims, rsaKey.privateKey, rsaKey.kid);
    const authed = await worker.fetch(
      new Request(`https://cloud.example.com/api/workspaces/${ownWorkspaceId}/entitlement`, {
        headers: {
          "cf-access-jwt-assertion": validRs256Jwt,
          "x-harness-user": "spoofed-admin",
          "x-harness-email": "spoofed@evil.test",
          "x-harness-subject": "spoofed-sub",
          "x-harness-workspace": "other-workspace",
          "cf-access-authenticated-user-email": "spoofed@evil.test",
        },
      }),
      env,
    );
    assert.equal(authed.status, 200);
    assert.equal((await authed.json()).activeTier, "local_free");
    assert.equal(jwksFetchCount, 1);

    const forwarded = capturedRequests.at(-1);
    assert.equal(forwarded.workspaceId, ownWorkspaceId);
    assert.equal(forwarded.headers["x-harness-user"], undefined);
    assert.equal(forwarded.headers["cf-access-authenticated-user-email"], undefined);
    assert.equal(forwarded.headers["x-harness-workspace"], ownWorkspaceId);
    assert.equal(forwarded.headers["x-harness-subject"], "sub_verified_42");
    assert.equal(forwarded.headers["x-harness-email"], "verified@example.com");

    const validEs256Jwt = await signJwtEs256(baseClaims, ecKey.privateKey, ecKey.kid);
    const meResponse = await worker.fetch(
      new Request("https://cloud.example.com/api/me/entitlement", {
        headers: { "cf-access-jwt-assertion": validEs256Jwt },
      }),
      env,
    );
    assert.equal(meResponse.status, 200);
    assert.equal(jwksFetchCount, 1);
    assert.equal(capturedRequests.at(-1).workspaceId, ownWorkspaceId);

    const forgedJwt = await signJwtRs256(baseClaims, otherRsaKey.privateKey, rsaKey.kid);
    const forgedRes = await worker.fetch(
      new Request("https://cloud.example.com/api/me/entitlement", {
        headers: { "cf-access-jwt-assertion": forgedJwt },
      }),
      env,
    );
    assert.equal(forgedRes.status, 401);

    const wrongKidJwt = await signJwtRs256(baseClaims, rsaKey.privateKey, "unknown-kid");
    const wrongKidRes = await worker.fetch(
      new Request("https://cloud.example.com/api/me/entitlement", {
        headers: { "cf-access-jwt-assertion": wrongKidJwt },
      }),
      env,
    );
    assert.equal(wrongKidRes.status, 401);
    assert.equal(jwksFetchCount, 2);

    const algNoneJwt = makeFakeJwt(baseClaims, { alg: "none", typ: "JWT", kid: rsaKey.kid });
    const algNoneRes = await worker.fetch(
      new Request("https://cloud.example.com/api/me/entitlement", {
        headers: { "cf-access-jwt-assertion": algNoneJwt },
      }),
      env,
    );
    assert.equal(algNoneRes.status, 401);
  });

  it("enforces strict sub-pinned workspace tenant isolation", async () => {
    const rsaKey = await generateRsaJwtKeypair("rsa-tenant");
    const { namespace } = createNamespace();
    const worker = createWorker({
      now: () => new Date("2026-12-23T12:00:00Z"),
      fetchJwks: async () => ({ keys: [rsaKey.publicJwk] }),
    });
    const env = {
      WORKSPACES: namespace,
      ACCESS_ISSUER: "https://example.cloudflareaccess.com",
      ACCESS_AUD: "aud_harness_1",
    };

    const aliceJwt = await signJwtRs256(
      {
        iss: env.ACCESS_ISSUER,
        aud: env.ACCESS_AUD,
        sub: "user_alice",
        email: "alice@example.com",
        exp: Math.floor(Date.parse("2026-12-23T13:00:00Z") / 1000),
      },
      rsaKey.privateKey,
      rsaKey.kid,
    );
    const aliceWs = await deriveWorkspaceId("user_alice");
    const bobWs = await deriveWorkspaceId("user_bob");

    const ownRes = await worker.fetch(
      new Request(`https://cloud.example.com/api/workspaces/${aliceWs}/entitlement`, {
        headers: { "cf-access-jwt-assertion": aliceJwt },
      }),
      env,
    );
    assert.equal(ownRes.status, 200);

    const crossRes = await worker.fetch(
      new Request(`https://cloud.example.com/api/workspaces/${bobWs}/entitlement`, {
        headers: { "cf-access-jwt-assertion": aliceJwt },
      }),
      env,
    );
    assert.equal(crossRes.status, 403);
    assert.equal((await crossRes.json()).error, "Forbidden workspace access");

    const meRes = await worker.fetch(
      new Request("https://cloud.example.com/api/me/entitlement", {
        headers: { "cf-access-jwt-assertion": aliceJwt },
      }),
      env,
    );
    assert.equal(meRes.status, 200);
  });

  it("handles POST /webhooks/billing with HCLOUD1 minting, replay protection, and cancellation", async () => {
    const kp = await generateEntitlementKeypair();
    const rsaKey = await generateRsaJwtKeypair("rsa-billing");
    const { namespace } = createNamespace();
    const nowIso = "2026-12-23T12:00:00Z";
    const nowSec = Math.floor(Date.parse(nowIso) / 1000);
    const worker = createWorker({
      now: () => new Date(nowIso),
      fetchJwks: async () => ({ keys: [rsaKey.publicJwk] }),
    });
    const env = {
      WORKSPACES: namespace,
      ACCESS_ISSUER: "https://example.cloudflareaccess.com",
      ACCESS_AUD: "aud_harness_1",
      BILLING_WEBHOOK_SECRET: "whsec_billing_99",
      ENTITLEMENT_SIGNING_KEY: kp.privateKey,
      ENTITLEMENT_PUBLIC_KEY: kp.publicKey,
    };

    const buyerWorkspaceId = await deriveWorkspaceId("sub_buyer");
    const createPayload = JSON.stringify({
      id: "evt_create_77",
      meta: {
        event_name: "subscription_created",
        custom_data: { workspace_id: buyerWorkspaceId },
      },
      data: {
        id: "sub_77",
        attributes: {
          user_email: "buyer@example.com",
          renews_at: "2027-01-23T12:00:00Z",
        },
      },
    });

    const badWebhook = await worker.fetch(
      new Request("https://cloud.example.com/webhooks/billing", {
        method: "POST",
        headers: {
          "content-type": "application/json",
          "x-signature": "0".repeat(64),
        },
        body: createPayload,
      }),
      env,
    );
    assert.equal(badWebhook.status, 401);

    const goodSig = await hmacHex(createPayload, env.BILLING_WEBHOOK_SECRET);
    const staleRes = await worker.fetch(
      new Request("https://cloud.example.com/webhooks/billing", {
        method: "POST",
        headers: {
          "content-type": "application/json",
          "x-signature": goodSig,
          "x-webhook-timestamp": String(nowSec - 301),
        },
        body: createPayload,
      }),
      env,
    );
    assert.equal(staleRes.status, 401);

    const futureRes = await worker.fetch(
      new Request("https://cloud.example.com/webhooks/billing", {
        method: "POST",
        headers: {
          "content-type": "application/json",
          "x-signature": goodSig,
          "x-webhook-timestamp": String(nowSec + 301),
        },
        body: createPayload,
      }),
      env,
    );
    assert.equal(futureRes.status, 401);

    const created = await worker.fetch(
      new Request("https://cloud.example.com/webhooks/billing", {
        method: "POST",
        headers: {
          "content-type": "application/json",
          "x-signature": goodSig,
          "x-webhook-timestamp": String(nowSec),
        },
        body: createPayload,
      }),
      env,
    );
    assert.equal(created.status, 200);
    const createdJson = await created.json();
    assert.equal(createdJson.tier, "cloud_pro");
    assert.equal(createdJson.tokenMinted, true);
    const verified = await verifyEntitlement(createdJson.token, kp.publicKey, "2026-12-24T00:00:00Z");
    assert.equal(verified.tier, "cloud_pro");
    assert.equal(verified.email, "buyer@example.com");

    const replay = await worker.fetch(
      new Request("https://cloud.example.com/webhooks/billing", {
        method: "POST",
        headers: {
          "content-type": "application/json",
          "x-signature": goodSig,
          "x-webhook-timestamp": String(nowSec),
        },
        body: createPayload,
      }),
      env,
    );
    assert.equal(replay.status, 200);
    assert.deepEqual(await replay.json(), { ok: true, duplicate: true });

    const validJwt = await signJwtRs256(
      {
        iss: env.ACCESS_ISSUER,
        aud: env.ACCESS_AUD,
        sub: "sub_buyer",
        email: "buyer@example.com",
        exp: Math.floor(Date.parse("2026-12-23T13:00:00Z") / 1000),
      },
      rsaKey.privateKey,
      rsaKey.kid,
    );
    const statusAfterCreate = await worker.fetch(
      new Request(`https://cloud.example.com/api/workspaces/${buyerWorkspaceId}/entitlement`, {
        headers: { "cf-access-jwt-assertion": validJwt },
      }),
      env,
    );
    const statusAfterCreateJson = await statusAfterCreate.json();
    assert.equal(statusAfterCreateJson.activeTier, "cloud_pro");

    const cancelPayload = JSON.stringify({
      id: "evt_cancel_77",
      meta: {
        event_name: "subscription_cancelled",
        custom_data: { workspace_id: buyerWorkspaceId },
      },
      data: { id: "sub_77" },
    });
    const cancelSig = await hmacHex(cancelPayload, env.BILLING_WEBHOOK_SECRET);
    const cancelled = await worker.fetch(
      new Request("https://cloud.example.com/webhooks/billing", {
        method: "POST",
        headers: {
          "content-type": "application/json",
          "x-hub-signature-256": `sha256=${cancelSig}`,
        },
        body: cancelPayload,
      }),
      env,
    );
    assert.equal(cancelled.status, 200);
    const cancelledJson = await cancelled.json();
    assert.equal(cancelledJson.tier, "local_free");

    const statusAfterCancel = await worker.fetch(
      new Request("https://cloud.example.com/api/me/entitlement", {
        headers: { "cf-access-jwt-assertion": validJwt },
      }),
      env,
    );
    const statusAfterCancelJson = await statusAfterCancel.json();
    assert.equal(statusAfterCancelJson.activeTier, "local_free");

    const bodyTsPayload = JSON.stringify({
      id: "evt_stale_body_ts",
      timestamp: nowSec - 600,
      meta: {
        event_name: "subscription_created",
        custom_data: { workspace_id: buyerWorkspaceId },
      },
      data: {
        id: "sub_78",
        attributes: { user_email: "buyer@example.com" },
      },
    });
    const bodyTsSig = await hmacHex(bodyTsPayload, env.BILLING_WEBHOOK_SECRET);
    const bodyTsRes = await worker.fetch(
      new Request("https://cloud.example.com/webhooks/billing", {
        method: "POST",
        headers: {
          "content-type": "application/json",
          "x-signature": bodyTsSig,
        },
        body: bodyTsPayload,
      }),
      env,
    );
    assert.equal(bodyTsRes.status, 401);
  });
});
