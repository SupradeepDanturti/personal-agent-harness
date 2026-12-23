import type { EntitledTier, EntitlementPayload, VerifiedEntitlement } from "./types.ts";

export const ENTITLEMENT_PREFIX = "HCLOUD1";
export const PRODUCT_ID = "personal-agent-harness";
export const DEFAULT_ENTITLEMENT_PUBLIC_KEY = "Lv41anpRbt9AoGRmTNvd9fdyQrXAqdR-2GNLxEYdPi8";

const ENTITLED_TIERS: ReadonlySet<string> = new Set<EntitledTier>(["cloud_pro", "enterprise"]);
const ED25519_PKCS8_PREFIX = new Uint8Array([
  0x30, 0x2e, 0x02, 0x01, 0x00, 0x30, 0x05, 0x06,
  0x03, 0x2b, 0x65, 0x70, 0x04, 0x22, 0x04, 0x20,
]);
const TEXT_ENCODER = new TextEncoder();
const TEXT_DECODER = new TextDecoder("utf-8", { fatal: true });

export interface SignEntitlementInput {
  tier: EntitledTier;
  email: string;
  entitlementId?: string;
  issuedAt?: string;
  expiresAt?: string | null;
}

export interface EntitlementKeypair {
  privateKey: string;
  pkcs8PrivateKey: string;
  publicKey: string;
}

export function base64UrlEncode(bytes: Uint8Array): string {
  let binary = "";
  for (let i = 0; i < bytes.length; i += 1) {
    binary += String.fromCharCode(bytes[i]);
  }
  return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

export function base64UrlDecode(value: string, label = "base64url value"): Uint8Array {
  if (typeof value !== "string" || value.length === 0 || !/^[A-Za-z0-9_-]+=*$/.test(value)) {
    throw new Error(`Invalid ${label}`);
  }
  const normalized = value.replace(/-/g, "+").replace(/_/g, "/");
  const remainder = normalized.length % 4;
  if (remainder === 1) {
    throw new Error(`Invalid ${label}`);
  }
  const padded = remainder === 0 ? normalized : normalized + "=".repeat(4 - remainder);
  let binary: string;
  try {
    binary = atob(padded);
  } catch {
    throw new Error(`Invalid ${label}`);
  }
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i += 1) {
    bytes[i] = binary.charCodeAt(i);
  }
  return bytes;
}

function toArrayBuffer(bytes: Uint8Array): ArrayBuffer {
  const copy = new Uint8Array(bytes.byteLength);
  copy.set(bytes);
  return copy.buffer;
}

function parseIsoUtc(value: unknown, field: string): Date {
  if (typeof value !== "string" || value.trim().length === 0) {
    throw new Error(`Invalid entitlement ${field}`);
  }
  const trimmed = value.trim();
  if (!/(?:Z|[+-]\d{2}:\d{2})$/i.test(trimmed)) {
    throw new Error(`Entitlement ${field} must include timezone`);
  }
  const ms = Date.parse(trimmed);
  if (!Number.isFinite(ms)) {
    throw new Error(`Invalid entitlement ${field}`);
  }
  return new Date(ms);
}

export function formatUtcIso(value?: string | Date): string {
  const date = value instanceof Date ? value : value ? new Date(value) : new Date();
  if (!Number.isFinite(date.getTime())) {
    throw new Error("Invalid timestamp");
  }
  return date.toISOString().replace(/\.\d{3}Z$/, "Z");
}

function randomEntitlementId(): string {
  const bytes = new Uint8Array(8);
  crypto.getRandomValues(bytes);
  let hex = "";
  for (let i = 0; i < bytes.length; i += 1) {
    hex += bytes[i].toString(16).padStart(2, "0");
  }
  return `ent_${hex}`;
}

export function canonicalEntitlementJson(payload: EntitlementPayload): string {
  const sorted: Record<string, string> = {
    email: payload.email,
    entitlementId: payload.entitlementId,
  };
  if (payload.expiresAt !== undefined) {
    sorted.expiresAt = payload.expiresAt;
  }
  sorted.issuedAt = payload.issuedAt;
  sorted.product = payload.product;
  sorted.tier = payload.tier;
  return JSON.stringify(sorted);
}

function normalizePrivateKeyToPkcs8(privateKeyB64: string): Uint8Array {
  const decoded = base64UrlDecode(privateKeyB64, "entitlement signing key");
  if (decoded.byteLength === 32) {
    const wrapped = new Uint8Array(ED25519_PKCS8_PREFIX.byteLength + 32);
    wrapped.set(ED25519_PKCS8_PREFIX, 0);
    wrapped.set(decoded, ED25519_PKCS8_PREFIX.byteLength);
    return wrapped;
  }
  if (decoded.byteLength >= 48) {
    return decoded;
  }
  throw new Error("Invalid entitlement signing key");
}

export async function generateEntitlementKeypair(): Promise<EntitlementKeypair> {
  const keypair = (await crypto.subtle.generateKey(
    { name: "Ed25519" },
    true,
    ["sign", "verify"],
  )) as CryptoKeyPair;
  const pkcs8Bytes = new Uint8Array(await crypto.subtle.exportKey("pkcs8", keypair.privateKey));
  const rawPublicBytes = new Uint8Array(await crypto.subtle.exportKey("raw", keypair.publicKey));
  const rawPrivateBytes =
    pkcs8Bytes.byteLength === 48 ? pkcs8Bytes.slice(16) : pkcs8Bytes;
  return {
    privateKey: base64UrlEncode(rawPrivateBytes),
    pkcs8PrivateKey: base64UrlEncode(pkcs8Bytes),
    publicKey: base64UrlEncode(rawPublicBytes),
  };
}

export async function signEntitlement(
  pkcs8PrivateKeyB64: string,
  input: SignEntitlementInput,
): Promise<string> {
  if (!ENTITLED_TIERS.has(input.tier)) {
    throw new Error("Entitlement tier must be cloud_pro or enterprise");
  }
  const email = typeof input.email === "string" ? input.email.trim().toLowerCase() : "";
  if (!email.includes("@") || email.length > 254) {
    throw new Error("Valid entitlement email required");
  }
  const entitlementId =
    typeof input.entitlementId === "string" && input.entitlementId.trim().length > 0
      ? input.entitlementId.trim()
      : randomEntitlementId();
  if (entitlementId.length > 128) {
    throw new Error("Invalid entitlementId");
  }
  const issuedAt = input.issuedAt
    ? formatUtcIso(parseIsoUtc(input.issuedAt, "issuedAt"))
    : formatUtcIso();
  const payload: EntitlementPayload = {
    product: PRODUCT_ID,
    tier: input.tier,
    email,
    entitlementId,
    issuedAt,
  };
  if (input.expiresAt !== undefined && input.expiresAt !== null) {
    payload.expiresAt = formatUtcIso(parseIsoUtc(input.expiresAt, "expiresAt"));
  }
  const pkcs8 = normalizePrivateKeyToPkcs8(pkcs8PrivateKeyB64);
  const cryptoKey = await crypto.subtle.importKey(
    "pkcs8",
    toArrayBuffer(pkcs8),
    { name: "Ed25519" },
    false,
    ["sign"],
  );
  const payloadBytes = TEXT_ENCODER.encode(canonicalEntitlementJson(payload));
  const payloadB64 = base64UrlEncode(payloadBytes);
  const signingInput = TEXT_ENCODER.encode(`${ENTITLEMENT_PREFIX}.${payloadB64}`);
  const signature = new Uint8Array(
    await crypto.subtle.sign({ name: "Ed25519" }, cryptoKey, toArrayBuffer(signingInput)),
  );
  return `${ENTITLEMENT_PREFIX}.${payloadB64}.${base64UrlEncode(signature)}`;
}

export async function verifyEntitlement(
  token: string,
  rawPublicKeyB64?: string,
  nowIso?: string,
): Promise<VerifiedEntitlement> {
  if (typeof token !== "string") {
    throw new Error("Entitlement token is required");
  }
  const stripped = token.trim();
  if (!stripped || stripped.length > 4096) {
    throw new Error("Invalid entitlement token format");
  }
  const parts = stripped.split(".");
  if (parts.length !== 3 || parts[0] !== ENTITLEMENT_PREFIX) {
    throw new Error("Invalid entitlement token format");
  }
  const [prefix, payloadB64, signatureB64] = parts;
  const signature = base64UrlDecode(signatureB64, "entitlement signature");
  if (signature.byteLength !== 64) {
    throw new Error("Invalid entitlement signature length");
  }
  const payloadBytes = base64UrlDecode(payloadB64, "entitlement payload");
  const resolvedKey = rawPublicKeyB64 && rawPublicKeyB64.trim().length > 0
    ? rawPublicKeyB64.trim()
    : DEFAULT_ENTITLEMENT_PUBLIC_KEY;
  const publicBytes = base64UrlDecode(resolvedKey, "entitlement public key");
  if (publicBytes.byteLength !== 32) {
    throw new Error("Invalid entitlement public key");
  }
  const publicKey = await crypto.subtle.importKey(
    "raw",
    toArrayBuffer(publicBytes),
    { name: "Ed25519" },
    false,
    ["verify"],
  );
  const signingInput = TEXT_ENCODER.encode(`${prefix}.${payloadB64}`);
  const valid = await crypto.subtle.verify(
    { name: "Ed25519" },
    publicKey,
    toArrayBuffer(signature),
    toArrayBuffer(signingInput),
  );
  if (!valid) {
    throw new Error("Invalid entitlement token signature");
  }
  let parsed: unknown;
  try {
    parsed = JSON.parse(TEXT_DECODER.decode(payloadBytes));
  } catch {
    throw new Error("Invalid entitlement payload JSON");
  }
  if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
    throw new Error("Invalid entitlement payload");
  }
  const record = parsed as Record<string, unknown>;
  if (record.product !== PRODUCT_ID) {
    throw new Error("Entitlement token is for a different product");
  }
  const tier = record.tier;
  if (typeof tier !== "string" || !ENTITLED_TIERS.has(tier)) {
    throw new Error("Unsupported entitlement tier");
  }
  const email = typeof record.email === "string" ? record.email.trim().toLowerCase() : "";
  if (!email.includes("@") || email.length > 254) {
    throw new Error("Entitlement token missing valid email");
  }
  const entitlementId =
    typeof record.entitlementId === "string" ? record.entitlementId.trim() : "";
  if (!entitlementId || entitlementId.length > 128) {
    throw new Error("Entitlement token missing entitlementId");
  }
  const issuedDate = parseIsoUtc(record.issuedAt, "issuedAt");
  let expiresAt: string | null = null;
  if (record.expiresAt !== undefined && record.expiresAt !== null) {
    const expiresDate = parseIsoUtc(record.expiresAt, "expiresAt");
    const nowDate = nowIso ? parseIsoUtc(nowIso, "now") : new Date();
    if (expiresDate.getTime() <= nowDate.getTime()) {
      throw new Error("Entitlement token has expired");
    }
    expiresAt = formatUtcIso(expiresDate);
  }
  return {
    product: PRODUCT_ID,
    tier: tier as EntitledTier,
    email,
    entitlementId,
    issuedAt: formatUtcIso(issuedDate),
    expiresAt,
  };
}

function hexToBytes(hex: string): Uint8Array | null {
  if (hex.length === 0 || hex.length % 2 !== 0 || !/^[0-9a-fA-F]+$/.test(hex)) {
    return null;
  }
  const bytes = new Uint8Array(hex.length / 2);
  for (let i = 0; i < hex.length; i += 2) {
    bytes[i / 2] = parseInt(hex.slice(i, i + 2), 16);
  }
  return bytes;
}

export function constantTimeEqual(a: Uint8Array, b: Uint8Array): boolean {
  if (a.byteLength !== b.byteLength) {
    return false;
  }
  let diff = 0;
  for (let i = 0; i < a.byteLength; i += 1) {
    diff |= a[i] ^ b[i];
  }
  return diff === 0;
}

export async function verifyHmacSignature(
  rawBody: string | Uint8Array,
  signatureHeader: string | null | undefined,
  secret: string,
): Promise<boolean> {
  if (typeof secret !== "string" || secret.length === 0) {
    return false;
  }
  if (typeof signatureHeader !== "string" || signatureHeader.trim().length === 0) {
    return false;
  }
  const trimmed = signatureHeader.trim();
  const hex = /^sha256=/i.test(trimmed) ? trimmed.slice(7) : trimmed;
  const expected = hexToBytes(hex);
  if (!expected || expected.byteLength !== 32) {
    return false;
  }
  const bodyBytes = typeof rawBody === "string" ? TEXT_ENCODER.encode(rawBody) : rawBody;
  const key = await crypto.subtle.importKey(
    "raw",
    toArrayBuffer(TEXT_ENCODER.encode(secret)),
    { name: "HMAC", hash: "SHA-256" },
    false,
    ["sign"],
  );
  const actual = new Uint8Array(
    await crypto.subtle.sign({ name: "HMAC", hash: "SHA-256" }, key, toArrayBuffer(bodyBytes)),
  );
  return constantTimeEqual(actual, expected);
}

export async function sha256Hex(input: string | Uint8Array): Promise<string> {
  const bytes = typeof input === "string" ? TEXT_ENCODER.encode(input) : input;
  const digest = new Uint8Array(await crypto.subtle.digest("SHA-256", toArrayBuffer(bytes)));
  let hex = "";
  for (let i = 0; i < digest.length; i += 1) {
    hex += digest[i].toString(16).padStart(2, "0");
  }
  return hex;
}
