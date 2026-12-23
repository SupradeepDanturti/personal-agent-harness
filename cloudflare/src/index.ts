import {
  base64UrlDecode,
  formatUtcIso,
  sha256Hex,
  signEntitlement,
  verifyHmacSignature,
} from "./entitlements.ts";
import type { AccessClaims, BillingWebhookEvent, Env, PlanTier } from "./types.ts";
import { WorkspaceDurableObject } from "./workspace_do.ts";

export { WorkspaceDurableObject };

export const STRIPPED_IDENTITY_HEADERS = [
  "x-harness-user",
  "x-harness-email",
  "x-harness-subject",
  "x-harness-workspace",
  "cf-access-authenticated-user-email",
] as const;

const BILLING_EVENT_TIERS: Readonly<Record<string, PlanTier>> = {
  subscription_created: "cloud_pro",
  subscription_updated: "cloud_pro",
  subscription_resumed: "cloud_pro",
  order_created: "cloud_pro",
  subscription_cancelled: "local_free",
  subscription_expired: "local_free",
  subscription_paused: "local_free",
};

const WORKSPACE_ID_PATTERN = /^[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}$/;
const TEXT_ENCODER = new TextEncoder();
const TEXT_DECODER = new TextDecoder("utf-8", { fatal: true });
const JWKS_CACHE_TTL_MS = 10 * 60 * 1000;
const WEBHOOK_MAX_SKEW_SECONDS = 300;

export interface JwkKey extends JsonWebKey {
  kid?: string;
  alg?: string;
  use?: string;
}

export interface JwksDocument {
  keys: JwkKey[];
}

export type JwksFetcher = (url: string) => Promise<JwksDocument>;

export type AccessJwtVerifier = (token: string, env: Env) => Promise<AccessClaims | null>;

export interface WorkerOptions {
  verifyAccessJwt?: AccessJwtVerifier;
  fetchJwks?: JwksFetcher;
  now?: () => Date;
}

function toArrayBuffer(bytes: Uint8Array): ArrayBuffer {
  const copy = new Uint8Array(bytes.byteLength);
  copy.set(bytes);
  return copy.buffer;
}

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json; charset=utf-8" },
  });
}

function stripIdentityHeaders(source: Headers): Headers {
  const sanitized = new Headers(source);
  for (const name of STRIPPED_IDENTITY_HEADERS) {
    sanitized.delete(name);
  }
  return sanitized;
}

function decodeJwtSegment(segment: string): Record<string, unknown> | null {
  try {
    const bytes = base64UrlDecode(segment, "jwt segment");
    const parsed = JSON.parse(TEXT_DECODER.decode(bytes));
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      return null;
    }
    return parsed as Record<string, unknown>;
  } catch {
    return null;
  }
}

export async function deriveWorkspaceId(sub: string): Promise<string> {
  const digest = await sha256Hex(sub.trim());
  return `ws_${digest.slice(0, 24)}`;
}

async function defaultFetchJwks(url: string): Promise<JwksDocument> {
  const response = await fetch(url);
  if (!response.ok) {
    throw new Error(`JWKS fetch failed with status ${response.status}`);
  }
  const parsed = (await response.json()) as unknown;
  if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
    throw new Error("Invalid JWKS response");
  }
  const keys = (parsed as { keys?: unknown }).keys;
  if (!Array.isArray(keys)) {
    throw new Error("Invalid JWKS keys array");
  }
  return { keys: keys as JwkKey[] };
}

async function verifyJwtSignature(
  alg: string,
  jwk: JwkKey,
  signingInput: string,
  signatureB64: string,
): Promise<boolean> {
  let signature: Uint8Array;
  try {
    signature = base64UrlDecode(signatureB64, "jwt signature");
  } catch {
    return false;
  }
  const data = TEXT_ENCODER.encode(signingInput);
  if (alg === "RS256") {
    if (jwk.kty !== "RSA" || (jwk.alg !== undefined && jwk.alg !== "RS256")) {
      return false;
    }
    const key = await crypto.subtle.importKey(
      "jwk",
      jwk,
      { name: "RSASSA-PKCS1-v1_5", hash: "SHA-256" },
      false,
      ["verify"],
    );
    return crypto.subtle.verify(
      { name: "RSASSA-PKCS1-v1_5" },
      key,
      toArrayBuffer(signature),
      toArrayBuffer(data),
    );
  }
  if (alg === "ES256") {
    if (
      jwk.kty !== "EC" ||
      jwk.crv !== "P-256" ||
      (jwk.alg !== undefined && jwk.alg !== "ES256")
    ) {
      return false;
    }
    const key = await crypto.subtle.importKey(
      "jwk",
      jwk,
      { name: "ECDSA", namedCurve: "P-256" },
      false,
      ["verify"],
    );
    return crypto.subtle.verify(
      { name: "ECDSA", hash: "SHA-256" },
      key,
      toArrayBuffer(signature),
      toArrayBuffer(data),
    );
  }
  return false;
}

export function createDefaultAccessJwtVerifier(
  nowFn: () => Date = () => new Date(),
  fetchJwks: JwksFetcher = defaultFetchJwks,
): AccessJwtVerifier {
  const cache = new Map<string, { keys: JwkKey[]; fetchedAtMs: number }>();

  async function loadKeys(jwksUrl: string, forceRefresh: boolean): Promise<JwkKey[]> {
    const nowMs = nowFn().getTime();
    const cached = cache.get(jwksUrl);
    if (!forceRefresh && cached && nowMs - cached.fetchedAtMs < JWKS_CACHE_TTL_MS) {
      return cached.keys;
    }
    const doc = await fetchJwks(jwksUrl);
    if (!doc || !Array.isArray(doc.keys)) {
      return [];
    }
    cache.set(jwksUrl, { keys: doc.keys, fetchedAtMs: nowMs });
    return doc.keys;
  }

  return async (token: string, env: Env): Promise<AccessClaims | null> => {
    if (!env.ACCESS_ISSUER || !env.ACCESS_AUD) {
      return null;
    }
    const issuerBase = env.ACCESS_ISSUER.trim().replace(/\/$/, "");
    if (!issuerBase) {
      return null;
    }
    const parts = token.trim().split(".");
    if (parts.length !== 3 || parts.some((part) => part.length === 0)) {
      return null;
    }
    const header = decodeJwtSegment(parts[0]);
    const payload = decodeJwtSegment(parts[1]);
    if (!header || !payload) {
      return null;
    }
    const alg = typeof header.alg === "string" ? header.alg : "";
    if (alg !== "RS256" && alg !== "ES256") {
      return null;
    }
    const kid = typeof header.kid === "string" ? header.kid.trim() : "";
    if (!kid) {
      return null;
    }
    const iss = typeof payload.iss === "string" ? payload.iss.trim().replace(/\/$/, "") : "";
    const sub = payload.sub;
    const aud = payload.aud;
    const exp = payload.exp;
    const nbf = payload.nbf;
    const email = typeof payload.email === "string" ? payload.email.trim().toLowerCase() : "";
    if (iss !== issuerBase) {
      return null;
    }
    if (typeof sub !== "string" || sub.trim().length === 0) {
      return null;
    }
    const audMatches = Array.isArray(aud)
      ? aud.includes(env.ACCESS_AUD)
      : typeof aud === "string" && aud === env.ACCESS_AUD;
    if (!audMatches) {
      return null;
    }
    const nowSeconds = Math.floor(nowFn().getTime() / 1000);
    if (typeof exp !== "number" || !Number.isFinite(exp) || exp <= nowSeconds) {
      return null;
    }
    if (nbf !== undefined && (typeof nbf !== "number" || !Number.isFinite(nbf) || nbf > nowSeconds)) {
      return null;
    }
    const jwksUrl = `${issuerBase}/cdn-cgi/access/certs`;
    let keys: JwkKey[];
    try {
      keys = await loadKeys(jwksUrl, false);
    } catch {
      return null;
    }
    let jwk = keys.find((entry) => entry.kid === kid);
    if (!jwk) {
      try {
        keys = await loadKeys(jwksUrl, true);
      } catch {
        return null;
      }
      jwk = keys.find((entry) => entry.kid === kid);
    }
    if (!jwk) {
      return null;
    }
    let signatureValid = false;
    try {
      signatureValid = await verifyJwtSignature(alg, jwk, `${parts[0]}.${parts[1]}`, parts[2]);
    } catch {
      return null;
    }
    if (!signatureValid) {
      return null;
    }
    return {
      sub: sub.trim(),
      email,
      iss: payload.iss as string,
      aud: aud as string | string[],
      exp,
      nbf: typeof nbf === "number" ? nbf : undefined,
    };
  };
}

function parseWebhookTimestampSeconds(rawValue: unknown): number | null {
  if (typeof rawValue === "number") {
    if (!Number.isFinite(rawValue)) {
      return null;
    }
    return Math.abs(rawValue) > 1e12 ? rawValue / 1000 : rawValue;
  }
  if (typeof rawValue === "string") {
    const trimmed = rawValue.trim();
    if (!trimmed) {
      return null;
    }
    if (/^-?\d+(?:\.\d+)?$/.test(trimmed)) {
      const numeric = Number(trimmed);
      if (!Number.isFinite(numeric)) {
        return null;
      }
      return Math.abs(numeric) > 1e12 ? numeric / 1000 : numeric;
    }
    const parsedMs = Date.parse(trimmed);
    if (!Number.isFinite(parsedMs)) {
      return null;
    }
    return parsedMs / 1000;
  }
  return null;
}

function parseBillingWebhook(raw: unknown, env: Env): BillingWebhookEvent | null {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) {
    return null;
  }
  const obj = raw as Record<string, unknown>;
  const meta =
    obj.meta && typeof obj.meta === "object" && !Array.isArray(obj.meta)
      ? (obj.meta as Record<string, unknown>)
      : null;
  const data =
    obj.data && typeof obj.data === "object" && !Array.isArray(obj.data)
      ? (obj.data as Record<string, unknown>)
      : null;
  const attributes =
    data && data.attributes && typeof data.attributes === "object" && !Array.isArray(data.attributes)
      ? (data.attributes as Record<string, unknown>)
      : null;
  const customData =
    meta && meta.custom_data && typeof meta.custom_data === "object" && !Array.isArray(meta.custom_data)
      ? (meta.custom_data as Record<string, unknown>)
      : null;

  const eventNameRaw = meta?.event_name ?? obj.eventName ?? obj.event_name ?? obj.type;
  const eventName = typeof eventNameRaw === "string" ? eventNameRaw.trim().toLowerCase() : "";
  if (!eventName) {
    return null;
  }
  const workspaceIdRaw =
    customData?.workspace_id ??
    customData?.workspaceId ??
    obj.workspaceId ??
    obj.workspace_id ??
    env.DEFAULT_WORKSPACE_ID;
  const workspaceId = typeof workspaceIdRaw === "string" ? workspaceIdRaw.trim() : "";
  if (!WORKSPACE_ID_PATTERN.test(workspaceId)) {
    return null;
  }
  const emailRaw = attributes?.user_email ?? obj.email ?? "";
  const email = typeof emailRaw === "string" ? emailRaw.trim().toLowerCase() : "";
  const entitlementIdRaw = data?.id ?? obj.entitlementId ?? obj.entitlement_id;
  const entitlementId =
    entitlementIdRaw !== undefined && entitlementIdRaw !== null
      ? String(entitlementIdRaw).trim()
      : undefined;
  const expiresAtRaw = attributes?.renews_at ?? attributes?.ends_at ?? obj.expiresAt ?? obj.expires_at;
  const expiresAt = typeof expiresAtRaw === "string" && expiresAtRaw.trim().length > 0
    ? expiresAtRaw.trim()
    : null;
  const tierRaw = typeof obj.tier === "string" ? obj.tier.trim().toLowerCase() : "";
  const tier =
    tierRaw === "cloud_pro" || tierRaw === "enterprise" || tierRaw === "local_free"
      ? (tierRaw as PlanTier)
      : undefined;

  return {
    eventName,
    workspaceId,
    email,
    entitlementId,
    tier,
    expiresAt,
    raw: obj,
  };
}

async function forwardToWorkspace(
  request: Request,
  env: Env,
  workspaceId: string,
  suffix: string,
  url: URL,
  claims: AccessClaims,
): Promise<Response> {
  const sanitizedHeaders = stripIdentityHeaders(request.headers);
  sanitizedHeaders.set("x-harness-workspace", workspaceId);
  sanitizedHeaders.set("x-harness-subject", claims.sub);
  if (claims.email) {
    sanitizedHeaders.set("x-harness-email", claims.email);
  }
  const forwardUrl = new URL(`https://workspace.internal${suffix}${url.search}`);
  const method = request.method.toUpperCase();
  const init: RequestInit = {
    method,
    headers: sanitizedHeaders,
  };
  if (method !== "GET" && method !== "HEAD") {
    init.body = await request.arrayBuffer();
  }
  const stub = env.WORKSPACES.get(env.WORKSPACES.idFromName(workspaceId));
  return stub.fetch(new Request(forwardUrl.toString(), init));
}

export function createWorker(options: WorkerOptions = {}) {
  const nowFn = options.now ?? (() => new Date());
  const verifyAccessJwt =
    options.verifyAccessJwt ?? createDefaultAccessJwtVerifier(nowFn, options.fetchJwks);

  return {
    async fetch(request: Request, env: Env): Promise<Response> {
      const url = new URL(request.url);
      const path = url.pathname;
      const method = request.method.toUpperCase();

      if (path === "/health" && method === "GET") {
        return jsonResponse({ ok: true, service: "personal-agent-harness-cloud" });
      }

      if (path === "/webhooks/billing" && method === "POST") {
        if (!env.BILLING_WEBHOOK_SECRET) {
          return jsonResponse({ ok: false, error: "webhook_secret_unconfigured" }, 500);
        }
        const rawBody = await request.text();
        const sigHeader =
          request.headers.get("x-signature") ?? request.headers.get("x-hub-signature-256");
        const validSig = await verifyHmacSignature(
          rawBody,
          sigHeader,
          env.BILLING_WEBHOOK_SECRET,
        );
        if (!validSig) {
          return jsonResponse({ ok: false, error: "invalid_signature" }, 401);
        }
        let parsed: unknown;
        try {
          parsed = JSON.parse(rawBody);
        } catch {
          return jsonResponse({ ok: false, error: "invalid_json" }, 400);
        }
        const parsedRecord =
          parsed && typeof parsed === "object" && !Array.isArray(parsed)
            ? (parsed as Record<string, unknown>)
            : null;
        const headerTs = request.headers.get("x-webhook-timestamp");
        const bodyTs = parsedRecord?.timestamp;
        if (headerTs !== null || bodyTs !== undefined) {
          const tsSeconds = parseWebhookTimestampSeconds(headerTs !== null ? headerTs : bodyTs);
          const nowSeconds = Math.floor(nowFn().getTime() / 1000);
          if (tsSeconds === null || Math.abs(nowSeconds - tsSeconds) > WEBHOOK_MAX_SKEW_SECONDS) {
            return jsonResponse({ ok: false, error: "invalid_webhook_timestamp" }, 401);
          }
        }
        const event = parseBillingWebhook(parsed, env);
        if (!event) {
          return jsonResponse({ ok: false, error: "invalid_event" }, 400);
        }
        const mappedTier = BILLING_EVENT_TIERS[event.eventName];
        if (!mappedTier) {
          return jsonResponse({ ok: true, ignored: true, eventName: event.eventName });
        }
        const stub = env.WORKSPACES.get(env.WORKSPACES.idFromName(event.workspaceId));
        const eventIdRaw =
          (typeof parsedRecord?.id === "string" && parsedRecord.id.trim().length > 0
            ? parsedRecord.id.trim()
            : null) ??
          (request.headers.get("x-event-id")?.trim() || null) ??
          (await sha256Hex(rawBody));
        const claimRes = await stub.fetch(
          new Request("https://workspace.internal/idempotency/claim", {
            method: "POST",
            headers: { "content-type": "application/json" },
            body: JSON.stringify({
              key: `billing_webhook:${eventIdRaw}`,
              scope: "billing_webhook",
              nowIso: formatUtcIso(nowFn()),
            }),
          }),
        );
        if (!claimRes.ok) {
          return jsonResponse({ ok: false, error: "idempotency_check_failed" }, 502);
        }
        const claimBody = (await claimRes.json()) as { claimed?: boolean };
        if (claimBody.claimed === false) {
          return jsonResponse({ ok: true, duplicate: true });
        }
        if (mappedTier === "local_free") {
          const response = await stub.fetch(
            new Request("https://workspace.internal/entitlement", { method: "DELETE" }),
          );
          if (!response.ok) {
            return jsonResponse({ ok: false, error: "workspace_update_failed" }, 502);
          }
          return jsonResponse({
            ok: true,
            workspaceId: event.workspaceId,
            eventName: event.eventName,
            tier: "local_free",
            tokenMinted: false,
          });
        }
        const targetTier = event.tier === "enterprise" ? "enterprise" : "cloud_pro";
        const issuedAt = formatUtcIso(nowFn());
        const entitlementId = event.entitlementId || `ent_${Date.now().toString(36)}`;
        let token: string | null = null;
        let tokenDigest = await sha256Hex(`${event.workspaceId}:${entitlementId}:${issuedAt}`);
        if (env.ENTITLEMENT_SIGNING_KEY) {
          if (!event.email || !event.email.includes("@")) {
            return jsonResponse({ ok: false, error: "missing_email" }, 400);
          }
          token = await signEntitlement(env.ENTITLEMENT_SIGNING_KEY, {
            tier: targetTier,
            email: event.email,
            entitlementId,
            issuedAt,
            expiresAt: event.expiresAt ?? undefined,
          });
          tokenDigest = await sha256Hex(token);
        }
        const response = await stub.fetch(
          new Request("https://workspace.internal/entitlement", {
            method: "PUT",
            headers: { "content-type": "application/json" },
            body: JSON.stringify({
              tier: targetTier,
              email: event.email || "unknown@local",
              entitlementId,
              issuedAt,
              expiresAt: event.expiresAt ?? null,
              tokenDigest,
            }),
          }),
        );
        if (!response.ok) {
          return jsonResponse({ ok: false, error: "workspace_update_failed" }, 502);
        }
        return jsonResponse({
          ok: true,
          workspaceId: event.workspaceId,
          eventName: event.eventName,
          tier: targetTier,
          entitlementId,
          tokenMinted: token !== null,
          token,
        });
      }

      const meMatch = path.match(/^\/api\/me(\/.*)?$/);
      if (meMatch) {
        const accessJwt = request.headers.get("cf-access-jwt-assertion");
        if (!accessJwt || accessJwt.trim().length === 0) {
          return jsonResponse({ ok: false, error: "missing_access_jwt" }, 401);
        }
        const claims = await verifyAccessJwt(accessJwt.trim(), env);
        if (!claims) {
          return jsonResponse({ ok: false, error: "invalid_access_jwt" }, 401);
        }
        const workspaceId = await deriveWorkspaceId(claims.sub);
        const suffix = meMatch[1] || "/";
        return forwardToWorkspace(request, env, workspaceId, suffix, url, claims);
      }

      const workspaceMatch = path.match(/^\/api\/workspaces\/([^/]+)(\/.*)?$/);
      if (workspaceMatch) {
        const workspaceId = decodeURIComponent(workspaceMatch[1]);
        if (!WORKSPACE_ID_PATTERN.test(workspaceId)) {
          return jsonResponse({ ok: false, error: "invalid_workspace_id" }, 400);
        }
        const accessJwt = request.headers.get("cf-access-jwt-assertion");
        if (!accessJwt || accessJwt.trim().length === 0) {
          return jsonResponse({ ok: false, error: "missing_access_jwt" }, 401);
        }
        const claims = await verifyAccessJwt(accessJwt.trim(), env);
        if (!claims) {
          return jsonResponse({ ok: false, error: "invalid_access_jwt" }, 401);
        }
        const expectedWorkspaceId = await deriveWorkspaceId(claims.sub);
        if (workspaceId !== expectedWorkspaceId) {
          return jsonResponse({ ok: false, error: "Forbidden workspace access" }, 403);
        }
        const suffix = workspaceMatch[2] || "/";
        return forwardToWorkspace(request, env, workspaceId, suffix, url, claims);
      }

      return jsonResponse({ ok: false, error: "not_found" }, 404);
    },
  };
}

export default createWorker();
