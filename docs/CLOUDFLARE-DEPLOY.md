# Cloudflare Deployment Guide

This guide deploys the Phase 2 Cloudflare Worker (`cloudflare/src/index.ts`) and SQLite-backed Durable Object (`WorkspaceDurableObject`). It runs 100% on the **Cloudflare Workers Free plan** using SQLite-backed Durable Objects; R2 object storage and Browser Run are strictly optional upgrades. Local Docker remains the default runtime; nothing in this package runs during local startup.

## Architecture summary

- Worker entry: `cloudflare/src/index.ts`
- Compatibility date: `2026-12-23`
- Observability: Workers logs and traces enabled in `cloudflare/wrangler.toml` (`[observability]` and `[observability.traces]`)
- SQLite Durable Object binding: `WORKSPACES` -> `WorkspaceDurableObject` (migration tag `v1`, `new_sqlite_classes = ["WorkspaceDurableObject"]`)
- Optional R2 bucket binding (not declared in `wrangler.toml` by default): `ARTIFACTS` -> when absent, artifacts up to 512 KiB are stored inline in the workspace Durable Object `artifact_blobs` SQLite table and purged with privacy revisions
- Optional Browser Run upgrade: can be attached later for hosted browser execution without changing the core Worker schema
- Routes:
  - `GET /health` -> liveness check
  - `POST /webhooks/billing` -> HMAC-SHA256 verified billing webhook with timestamp replay protection (`X-Webhook-Timestamp` or JSON `timestamp` within 300 seconds) and Durable Object idempotency deduplication
  - `/api/me/*` -> Access JWT gated route that resolves directly to the caller's `sub`-derived workspace Durable Object (`ws_<sha256(sub)[0..24]>`)
  - `/api/workspaces/:workspaceId/*` -> Access JWT gated proxy enforcing strict `sub`-pinned 1-user-1-DO tenant isolation (`403` if `workspaceId` does not match the caller's derived workspace ID)

## Required Worker secrets

Configure secrets with Wrangler (never commit values to `cloudflare/wrangler.toml`):

```sh
cd cloudflare
wrangler secret put ACCESS_AUD
wrangler secret put ACCESS_ISSUER
wrangler secret put BILLING_WEBHOOK_SECRET
wrangler secret put ENTITLEMENT_SIGNING_KEY
```

| Secret | Purpose |
| --- | --- |
| `ACCESS_AUD` | Cloudflare Access application audience tag (`aud` claim) required on `/api/me/*` and `/api/workspaces/:workspaceId/*`. |
| `ACCESS_ISSUER` | Cloudflare Access team domain issuer (`https://<team>.cloudflareaccess.com`) matching the JWT `iss` claim and used to fetch JWKS from `/cdn-cgi/access/certs`. |
| `BILLING_WEBHOOK_SECRET` | Shared HMAC-SHA256 signing secret configured in Lemon Squeezy or Polar for `POST /webhooks/billing`. |
| `ENTITLEMENT_SIGNING_KEY` | Base64url-encoded Ed25519 private key used to mint `HCLOUD1` tokens (accepts either the 32-byte raw seed produced by `plans.py` or a 48-byte PKCS#8 DER key). |

Optional non-secret variables (set in `[vars]` or via dashboard if needed):

- `ENTITLEMENT_PUBLIC_KEY`: override default public key (`Lv41anpRbt9AoGRmTNvd9fdyQrXAqdR-2GNLxEYdPi8`).
- `DEFAULT_WORKSPACE_ID`: fallback workspace ID when a webhook omits `custom_data.workspace_id`.

## 1. Deploy Free-tier (SQLite Durable Objects, no R2 required)

`cloudflare/wrangler.toml` declares migration tag `v1` with `new_sqlite_classes = ["WorkspaceDurableObject"]`, observability logs/traces, and no mandatory R2 bucket. On first deploy, Wrangler provisions the SQLite-backed Durable Object namespace automatically:

```sh
cd cloudflare
wrangler deploy
```

When `ARTIFACTS` is unbound, small artifacts (<= 512 KiB) staged with `dataBase64` are stored inside the workspace DO `artifact_blobs` table and automatically wiped when `purgePrivacyRevision` runs.

## 2. Optional: attach R2 for large artifacts

If you need artifacts larger than 512 KiB, create a private R2 bucket and add the binding back to `cloudflare/wrangler.toml`:

```sh
wrangler r2 bucket create personal-agent-harness-artifacts
```

```toml
[[r2_buckets]]
binding = "ARTIFACTS"
bucket_name = "personal-agent-harness-artifacts"
```

Keep the bucket private. Artifacts are exposed only through published manifests stored in the workspace Durable Object SQLite database, gated by the current privacy revision.

## 3. Configure Cloudflare Access and JWKS verification

1. Create a Self-hosted Access application protecting `https://<your-worker-domain>/api/me/*` and `https://<your-worker-domain>/api/workspaces/*`.
2. Copy the application Audience (AUD) tag into `ACCESS_AUD` and your team domain (`https://<team>.cloudflareaccess.com`) into `ACCESS_ISSUER`.
3. By default, `createDefaultAccessJwtVerifier` fetches the JWKS from `${ACCESS_ISSUER}/cdn-cgi/access/certs`, caches keys in memory for 10 minutes, refreshes once on an unknown `kid`, and verifies cryptographic signatures using WebCrypto `RS256` (`RSASSA-PKCS1-v1_5` + SHA-256) or `ES256` (`ECDSA` P-256 + SHA-256).
4. Tokens with `alg: "none"`, unsupported algorithms, missing/unknown `kid`, invalid signatures, mismatched `iss`/`aud`, expired `exp`, future `nbf`, or empty `sub` are rejected with `401`.
5. The Worker strips caller-supplied `x-harness-user`, `x-harness-email`, `x-harness-subject`, `x-harness-workspace`, and `cf-access-authenticated-user-email` headers before routing and forwards only server-derived identity headers to the caller's `sub`-derived Durable Object.
6. For offline unit tests, pass an injectable `fetchJwks` callback into `createWorker({ fetchJwks })`.

## 4. Wire billing webhooks (Lemon Squeezy / Polar)

1. Point your webhook endpoint to `https://<your-worker-domain>/webhooks/billing`.
2. Store the webhook signing secret in `BILLING_WEBHOOK_SECRET`.
3. Accepted signature headers:
   - `X-Signature`: raw lowercase/uppercase hex HMAC-SHA256 digest (Lemon Squeezy)
   - `X-Hub-Signature-256`: `sha256=<hex>` HMAC-SHA256 digest
4. Replay protection:
   - If `X-Webhook-Timestamp` or a JSON `timestamp` field is supplied, it must be within 300 seconds of the current Worker clock (otherwise `401`).
   - Each webhook derives a stable event ID from top-level `id`, `X-Event-Id`, or the SHA-256 digest of the raw body and claims `billing_webhook:<eventId>` via Durable Object `POST /idempotency/claim`. Replays return `200 { "ok": true, "duplicate": true }` without mutating entitlements.
5. Pass `workspace_id` in `meta.custom_data.workspace_id` (or `workspaceId` in flat payloads). To target a user's Access-pinned workspace, set it to their derived `ws_<sha256(sub)[0..24]>` ID.
6. Event mapping:
   - `subscription_created`, `subscription_updated`, `subscription_resumed`, `order_created` -> `cloud_pro` (or `enterprise` if explicitly supplied)
   - `subscription_cancelled`, `subscription_expired`, `subscription_paused` -> `local_free`

## 5. `HCLOUD1` Ed25519 key alignment with `plans.py`

Both the Python local runtime (`backend/src/harness/domain/plans.py`) and the Cloudflare Worker (`cloudflare/src/entitlements.ts`) produce and verify identical tokens:

- Format: `HCLOUD1.<base64url-payload>.<base64url-64byte-signature>`
- Payload JSON: UTF-8 compact sorted-key JSON with keys `email`, `entitlementId`, optional `expiresAt`, `issuedAt`, `product` (`"personal-agent-harness"`), and `tier` (`"cloud_pro"` or `"enterprise"`).
- Timestamps: UTC ISO-8601 without fractional seconds (`YYYY-MM-DDTHH:MM:SSZ`).
- Public key: base64url-encoded 32-byte raw Ed25519 public key without padding.
- Private key: `plans.py` uses a base64url-encoded 32-byte raw Ed25519 seed; `cloudflare/src/entitlements.ts` accepts both that 32-byte raw seed and a full PKCS#8 DER Ed25519 key.

To share one keypair across hosted minting and local verification:

1. Generate the keypair once using either `generate_entitlement_keypair()` in Python or `generateEntitlementKeypair()` in `cloudflare/src/entitlements.ts`.
2. Put `privateKey` into the Worker secret `ENTITLEMENT_SIGNING_KEY`.
3. Set `HARNESS_ENTITLEMENT_PUBLIC_KEY` (local Python) and `ENTITLEMENT_PUBLIC_KEY` (Worker, if overriding the compiled default) to `publicKey`.

## Local verification

```sh
node --test cloudflare/tests/run_tests.mjs
frontend/node_modules/.bin/tsc --noEmit -p cloudflare/tsconfig.json
```
