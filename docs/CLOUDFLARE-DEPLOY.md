# Cloudflare Deployment Guide

This guide deploys the Phase 2 Cloudflare Worker (`cloudflare/src/index.ts`), SQLite-backed Durable Object (`WorkspaceDurableObject`), private R2 artifact bucket, and billing webhook handler. Local Docker remains the default runtime; nothing in this package runs during local startup.

## Architecture summary

- Worker entry: `cloudflare/src/index.ts`
- SQLite Durable Object binding: `WORKSPACES` -> `WorkspaceDurableObject` (migration tag `v1`, `new_sqlite_classes = ["WorkspaceDurableObject"]`)
- Private R2 bucket binding: `ARTIFACTS` -> `personal-agent-harness-artifacts`
- Routes:
  - `GET /health` -> liveness check
  - `POST /webhooks/billing` -> HMAC-SHA256 verified billing webhook that activates/deactivates workspace entitlements and optionally mints `HCLOUD1` tokens
  - `/api/workspaces/:workspaceId/*` -> Access JWT gated proxy to the workspace Durable Object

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
| `ACCESS_AUD` | Cloudflare Access application audience tag (`aud` claim) required on `/api/workspaces/:workspaceId/*`. |
| `ACCESS_ISSUER` | Cloudflare Access team domain issuer (`https://<team>.cloudflareaccess.com`) matching the JWT `iss` claim. |
| `BILLING_WEBHOOK_SECRET` | Shared HMAC-SHA256 signing secret configured in Lemon Squeezy or Polar for `POST /webhooks/billing`. |
| `ENTITLEMENT_SIGNING_KEY` | Base64url-encoded Ed25519 private key used to mint `HCLOUD1` tokens (accepts either the 32-byte raw seed produced by `plans.py` or a 48-byte PKCS#8 DER key). |

Optional non-secret variables (set in `[vars]` or via dashboard if needed):

- `ENTITLEMENT_PUBLIC_KEY`: override default public key (`Lv41anpRbt9AoGRmTNvd9fdyQrXAqdR-2GNLxEYdPi8`).
- `DEFAULT_WORKSPACE_ID`: fallback workspace ID when a webhook omits `custom_data.workspace_id`.

## 1. Create the R2 bucket

```sh
wrangler r2 bucket create personal-agent-harness-artifacts
```

Keep the bucket private. Artifacts are exposed only through published manifests stored in the workspace Durable Object SQLite database, gated by the current privacy revision.

## 2. Deploy the Worker and Durable Object migration

`cloudflare/wrangler.toml` declares migration tag `v1` with `new_sqlite_classes = ["WorkspaceDurableObject"]`. On first deploy, Wrangler creates the SQLite-backed Durable Object namespace automatically:

```sh
cd cloudflare
wrangler deploy
```

## 3. Configure Cloudflare Access

1. Create a Self-hosted Access application protecting `https://<your-worker-domain>/api/workspaces/*`.
2. Copy the application Audience (AUD) tag into `ACCESS_AUD` and your team domain (`https://<team>.cloudflareaccess.com`) into `ACCESS_ISSUER`.
3. The Worker strips caller-supplied `x-harness-user`, `x-harness-email`, `x-harness-subject`, `x-harness-workspace`, and `cf-access-authenticated-user-email` headers before routing, validates `Cf-Access-Jwt-Assertion` structure, issuer, audience, and expiry claims, and forwards only server-derived identity headers to the Durable Object.
4. Before production cutover, wire full JWKS signature verification (against `https://<team>.cloudflareaccess.com/cdn-cgi/access/certs`) into `createWorker({ verifyAccessJwt })` or enable strict edge validation behind Access.

## 4. Wire billing webhooks (Lemon Squeezy / Polar)

1. Point your webhook endpoint to `https://<your-worker-domain>/webhooks/billing`.
2. Store the webhook signing secret in `BILLING_WEBHOOK_SECRET`.
3. Accepted signature headers:
   - `X-Signature`: raw lowercase/uppercase hex HMAC-SHA256 digest (Lemon Squeezy)
   - `X-Hub-Signature-256`: `sha256=<hex>` HMAC-SHA256 digest
4. Pass `workspace_id` in `meta.custom_data.workspace_id` (or `workspaceId` in flat payloads).
5. Event mapping:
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
