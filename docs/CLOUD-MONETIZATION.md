# Playbooks, Plan Tiers & Cloud Monetization

Personal Agent Harness ships as a local-first open-core workspace with curated 1-click Agent Playbooks and an offline-verifiable entitlement foundation for managed 24/7 hosting.

## 1-Click Agent Playbooks

Playbooks expose pre-built multi-agent DAG workflows and recurring monitors through `GET /api/playbooks` and `POST /api/playbooks/{id}/launch`:

| Playbook ID | Name | Category | Tier | Kind | Safety Boundary |
| --- | --- | --- | --- | --- | --- |
| `morning-executive-brief` | Morning Executive Brief | `daily` | `free` | `workflow` | Read-only synthesis |
| `deep-competitor-research` | Deep Competitor Research | `research` | `free` | `workflow` | Read-only + Markdown report |
| `inbox-triage-drafter` | Inbox Triage & Draft Plan | `communication` | `cloud_pro` | `workflow` | Approval required for sends |
| `spreadsheet-health-audit` | Spreadsheet & Portfolio Audit | `finance` | `cloud_pro` | `workflow` | Bounded read-only audit |
| `change-only-web-monitor` | Change-Only Web Monitor | `automation` | `cloud_pro` | `schedule` | Changes-only inbox delivery |

Workflow playbooks compile into validated specialist + verifier + synthesizer DAGs (`harness.agents.workflows.research_workflow`). Schedule playbooks create durable interval schedules with selective `changes`-only inbox delivery. Every launch accepts optional `prompt`, `modelId` (or `model`), and `intervalMinutes` (for schedule playbooks) overrides and records a `playbook.launched` audit event.

## Plan Tiers

| Tier ID | Name | Pricing | Highlights |
| --- | --- | --- | --- |
| `local_free` | Local Open-Core | \$0/mo | Local Docker/Python runtime, SQLite persistence, DAG workflows, MCP, bring-your-own models |
| `cloud_pro` | Harness Cloud Pro | \$19/mo | Always-on 24/7 Cloudflare Durable Objects runtime, 1-click managed OAuth, encrypted R2 backups, mobile push approvals, all Playbooks |
| `enterprise` | Safe Agent Harness Enterprise | Custom | Dedicated single-tenant isolation, SSO/Cloudflare Access JWT, compliance audit exports, custom MCP integrations |

## Ed25519 Entitlement Token Format

Entitlements are verified completely offline using Ed25519 signatures so local and self-hosted workspaces never need to phone home during startup or routine requests.

Token layout:

```text
HCLOUD1.<base64url-payload>.<base64url-64byte-sig>
```

1. `<base64url-payload>` is unpadded URL-safe Base64 of canonical UTF-8 JSON (`sort_keys=True`, compact separators) containing:
   - `product`: must equal `"personal-agent-harness"`
   - `tier`: `"cloud_pro"` or `"enterprise"`
   - `email`: subscriber email
   - `entitlementId`: stable billing entitlement identifier
   - `issuedAt`: ISO-8601 UTC timestamp
   - `expiresAt` (optional): ISO-8601 UTC expiry timestamp
2. `<base64url-64byte-sig>` is the raw 64-byte Ed25519 signature over the ASCII bytes of `HCLOUD1.<base64url-payload>`.
3. Verification checks the signature against `HARNESS_ENTITLEMENT_PUBLIC_KEY` (or the compiled public key), validates product/tier/claims, and rejects expired tokens.
4. Activated entitlement metadata and the SHA-256 token digest are stored in the dedicated `workspace_entitlements` SQLite table—never in the `settings` table and never storing raw signing secrets in workspace state.

### Billing API Endpoints

- `GET /api/billing/status` — returns `activeTier`, `activePlan`, masked `entitlement` metadata, all `plans`, live workspace `usage` counters (`workflows`, `schedules`, `memories`, `connections`), and `cloudReadiness`.
- `POST /api/billing/entitlement` — verifies and activates an `HCLOUD1` token (`{"token": "HCLOUD1...."}`).
- `DELETE /api/billing/entitlement` — removes the stored entitlement and reverts to `local_free`.

## Connecting Stripe / Polar Webhooks to Cloudflare Workers + Durable Objects

When deploying Harness Cloud Pro on top of the adapter contracts in [CLOUDFLARE-ADAPTERS.md](CLOUDFLARE-ADAPTERS.md):

1. **Webhook Verification Edge Worker**: Receive `checkout.session.completed`, `customer.subscription.updated`, and `customer.subscription.deleted` (Stripe) or `subscription.active` / `subscription.revoked` (Polar) webhooks at a dedicated billing Worker route. Verify the webhook HMAC signature using the provider signing secret stored in Cloudflare Workers Secrets.
2. **Offline Token Minting**: Store the Ed25519 private signing key exclusively inside the billing Worker secret store (never inside tenant workspaces). On active subscription events, mint an `HCLOUD1` token with `expiresAt` aligned to the current billing period plus a short grace window.
3. **Durable Object Provisioning & Renewal**: Push the entitlement update into the tenant's workspace Durable Object over a private service binding authenticated with an internal audience claim (per [CLOUDFLARE-ADAPTERS.md](CLOUDFLARE-ADAPTERS.md#keys-and-authenticated-callbacks)). On renewal, mint a fresh `HCLOUD1` token; on cancellation or expiry, let `expiresAt` lapse or issue a deactivation command so the workspace cleanly falls back to `local_free` without data loss.
4. **R2 Backup & Access Cutover**: Provision the tenant's R2 bucket prefix, Access JWT policy, and Durable Object alarm schedule before lifting external dispatch gates, keeping local Docker export/restore parity at every step.

## Zero-Friction Local Bootstrap

Run the local setup wizard to verify prerequisites and generate `HARNESS_TOKEN` and `CREDENTIAL_KEY` without overwriting existing secrets:

```sh
python scripts/setup_wizard.py
```

For Docker deployments:

```sh
python scripts/setup_wizard.py --target docker
```
