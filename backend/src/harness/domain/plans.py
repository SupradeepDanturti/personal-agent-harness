from __future__ import annotations

import base64
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import os
from typing import Any
from uuid import uuid4

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
)

ENTITLEMENT_PREFIX = "HCLOUD1"
PRODUCT_ID = "personal-agent-harness"
ENTITLED_TIERS = frozenset({"cloud_pro", "enterprise"})
DEFAULT_ENTITLEMENT_PUBLIC_KEY = "Lv41anpRbt9AoGRmTNvd9fdyQrXAqdR-2GNLxEYdPi8"

PLAN_TIERS: dict[str, dict[str, Any]] = {
    "local_free": {
        "id": "local_free",
        "name": "Local Open-Core",
        "priceLabel": "$0/mo",
        "monthlyPriceUsd": 0,
        "summary": "Local Docker/Python runtime, SQLite persistence, DAG workflows, MCP, BYO models",
        "features": [
            "Local Docker and Python runtime",
            "SQLite durable state with backup drills",
            "Parallel DAG workflows and local schedules",
            "MCP tools and bring-your-own models",
        ],
    },
    "cloud_pro": {
        "id": "cloud_pro",
        "name": "Harness Cloud Pro",
        "priceLabel": "$19/mo",
        "monthlyPriceUsd": 19,
        "summary": "Always-on 24/7 Cloudflare Durable Objects runtime, 1-click managed OAuth, encrypted R2 backups, mobile push approvals, all Playbooks",
        "features": [
            "Always-on 24/7 Cloudflare Durable Objects runtime",
            "1-click managed OAuth connectors",
            "Encrypted R2 backups and point-in-time restore",
            "Mobile push approvals and all Playbooks",
        ],
    },
    "enterprise": {
        "id": "enterprise",
        "name": "Safe Agent Harness Enterprise",
        "priceLabel": "Custom",
        "monthlyPriceUsd": None,
        "summary": "Dedicated tenant, SSO/Access JWT, audit exports, custom MCP integrations",
        "features": [
            "Dedicated single-tenant cloud isolation",
            "SSO and Cloudflare Access JWT enforcement",
            "Structured compliance audit exports",
            "Custom MCP connector integrations and SLA",
        ],
    },
}


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(value: str, label: str) -> bytes:
    if not isinstance(value, str) or not value or not value.isascii():
        raise ValueError(f"Invalid {label}")
    padded = value + "=" * (-len(value) % 4)
    try:
        return base64.urlsafe_b64decode(padded.encode("ascii"))
    except Exception:
        raise ValueError(f"Invalid {label}") from None


def _parse_iso_utc(value: Any, field: str) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Invalid entitlement {field}")
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        raise ValueError(f"Invalid entitlement {field}") from None
    if parsed.tzinfo is None:
        raise ValueError(f"Entitlement {field} must include timezone")
    return parsed.astimezone(timezone.utc)


def _utc_iso(value: datetime | None = None) -> str:
    current = (value or datetime.now(timezone.utc)).astimezone(timezone.utc)
    return current.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _mask_email(email: str) -> str:
    local, sep, domain = email.partition("@")
    if not sep:
        return "***"
    if len(local) <= 1:
        masked_local = f"{local}***"
    elif len(local) == 2:
        masked_local = f"{local[0]}***"
    else:
        masked_local = f"{local[0]}***{local[-1]}"
    return f"{masked_local}@{domain}"


def generate_entitlement_keypair() -> dict[str, str]:
    private_key = Ed25519PrivateKey.generate()
    private_bytes = private_key.private_bytes(Encoding.Raw, PrivateFormat.Raw, NoEncryption())
    public_bytes = private_key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    return {
        "privateKey": _b64url_encode(private_bytes),
        "publicKey": _b64url_encode(public_bytes),
    }


def sign_entitlement(
    private_key_b64: str,
    *,
    tier: str,
    email: str,
    entitlement_id: str | None = None,
    issued_at: str | None = None,
    expires_at: str | None = None,
) -> str:
    if tier not in ENTITLED_TIERS:
        raise ValueError("Entitlement tier must be cloud_pro or enterprise")
    if not isinstance(email, str) or "@" not in email.strip() or len(email.strip()) > 254:
        raise ValueError("Valid entitlement email required")
    private_bytes = _b64url_decode(private_key_b64, "entitlement signing key")
    if len(private_bytes) != 32:
        raise ValueError("Invalid entitlement signing key")
    issued = _utc_iso(_parse_iso_utc(issued_at, "issuedAt")) if issued_at else _utc_iso()
    expires = _utc_iso(_parse_iso_utc(expires_at, "expiresAt")) if expires_at else None
    record_id = entitlement_id.strip() if isinstance(entitlement_id, str) and entitlement_id.strip() else f"ent_{uuid4().hex[:16]}"
    payload: dict[str, Any] = {
        "product": PRODUCT_ID,
        "tier": tier,
        "email": email.strip().lower(),
        "entitlementId": record_id,
        "issuedAt": issued,
    }
    if expires is not None:
        payload["expiresAt"] = expires
    payload_bytes = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")
    payload_b64 = _b64url_encode(payload_bytes)
    signing_input = f"{ENTITLEMENT_PREFIX}.{payload_b64}".encode("ascii")
    private_key = Ed25519PrivateKey.from_private_bytes(private_bytes)
    signature = private_key.sign(signing_input)
    return f"{ENTITLEMENT_PREFIX}.{payload_b64}.{_b64url_encode(signature)}"


def verify_entitlement(
    token: str,
    public_key_b64: str | None = None,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    if not isinstance(token, str):
        raise ValueError("Entitlement token is required")
    stripped = token.strip()
    if not stripped or len(stripped) > 4096:
        raise ValueError("Invalid entitlement token format")
    parts = stripped.split(".")
    if len(parts) != 3 or parts[0] != ENTITLEMENT_PREFIX:
        raise ValueError("Invalid entitlement token format")
    prefix, payload_b64, signature_b64 = parts
    signature = _b64url_decode(signature_b64, "entitlement signature")
    if len(signature) != 64:
        raise ValueError("Invalid entitlement signature length")
    payload_bytes = _b64url_decode(payload_b64, "entitlement payload")
    resolved_key = public_key_b64 or os.environ.get("HARNESS_ENTITLEMENT_PUBLIC_KEY") or DEFAULT_ENTITLEMENT_PUBLIC_KEY
    public_bytes = _b64url_decode(resolved_key, "entitlement public key")
    if len(public_bytes) != 32:
        raise ValueError("Invalid entitlement public key")
    public_key = Ed25519PublicKey.from_public_bytes(public_bytes)
    try:
        public_key.verify(signature, f"{prefix}.{payload_b64}".encode("ascii"))
    except InvalidSignature:
        raise ValueError("Invalid entitlement token signature") from None
    try:
        payload = json.loads(payload_bytes.decode("utf-8"))
    except Exception:
        raise ValueError("Invalid entitlement payload JSON") from None
    if not isinstance(payload, dict):
        raise ValueError("Invalid entitlement payload")
    if payload.get("product") != PRODUCT_ID:
        raise ValueError("Entitlement token is for a different product")
    tier = payload.get("tier")
    if tier not in ENTITLED_TIERS:
        raise ValueError("Unsupported entitlement tier")
    email = payload.get("email")
    if not isinstance(email, str) or "@" not in email.strip() or len(email.strip()) > 254:
        raise ValueError("Entitlement token missing valid email")
    entitlement_id = payload.get("entitlementId")
    if not isinstance(entitlement_id, str) or not entitlement_id.strip() or len(entitlement_id.strip()) > 128:
        raise ValueError("Entitlement token missing entitlementId")
    issued_dt = _parse_iso_utc(payload.get("issuedAt"), "issuedAt")
    expires_raw = payload.get("expiresAt")
    expires_iso = None
    if expires_raw is not None:
        expires_dt = _parse_iso_utc(expires_raw, "expiresAt")
        current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        if expires_dt <= current:
            raise ValueError("Entitlement token has expired")
        expires_iso = _utc_iso(expires_dt)
    return {
        "product": PRODUCT_ID,
        "tier": tier,
        "email": email.strip().lower(),
        "entitlementId": entitlement_id.strip(),
        "issuedAt": _utc_iso(issued_dt),
        "expiresAt": expires_iso,
    }


class PlanManager:
    def __init__(self, store, config, public_key: str | None = None):
        self.store = store
        self.config = config
        self.public_key = public_key
        self.store.db.execute(
            """CREATE TABLE IF NOT EXISTS workspace_entitlements (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                tier TEXT NOT NULL,
                email TEXT NOT NULL,
                entitlement_id TEXT NOT NULL,
                issued_at TEXT NOT NULL,
                expires_at TEXT,
                token_digest TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )"""
        )

    def _table_count(self, table: str) -> int:
        exists = self.store.db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            (table,),
        ).fetchone()
        if not exists:
            return 0
        return int(self.store.db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])

    def _connections_count(self) -> int:
        mcp_count = self._table_count("mcp_connections")
        configured_providers = sum(
            bool(value)
            for value in (
                self.config.google_client_id and self.config.google_client_secret,
                self.config.mastodon_base_url,
                self.config.shopify_store,
                self.config.homeassistant_base_url,
                self.config.litellm_base_url,
            )
        )
        return mcp_count + configured_providers

    def _stored_entitlement(self, now: datetime | None = None) -> tuple[str, dict[str, Any] | None]:
        row = self.store.db.execute("SELECT * FROM workspace_entitlements WHERE id = 1").fetchone()
        if not row:
            return "local_free", None
        current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        expired = False
        if row["expires_at"]:
            try:
                expired = _parse_iso_utc(row["expires_at"], "expiresAt") <= current
            except ValueError:
                expired = True
        active_tier = "local_free" if expired or row["tier"] not in PLAN_TIERS else row["tier"]
        metadata = {
            "tier": row["tier"],
            "email": _mask_email(row["email"]),
            "entitlementId": row["entitlement_id"],
            "issuedAt": row["issued_at"],
            "expiresAt": row["expires_at"],
            "tokenDigest": row["token_digest"],
            "expired": expired,
            "updatedAt": row["updated_at"],
        }
        return active_tier, metadata

    def _cloud_readiness(self) -> dict[str, Any]:
        dedicated_key = bool(
            self.config.encryption_secret and self.config.encryption_secret != self.config.token
        )
        backup_ready = bool(self.config.encryption_secret and str(self.config.database_path) != ":memory:")
        return {
            "containerMode": bool(self.config.container_mode),
            "allowedHostsConfigured": bool(self.config.allowed_hosts),
            "allowedHostsCount": len(self.config.allowed_hosts),
            "dedicatedCredentialKey": dedicated_key,
            "backupReady": backup_ready,
            "adapterContractDoc": "docs/CLOUDFLARE-ADAPTERS.md",
            "adapterContracts": {
                "storage": "durable-object-sqlite",
                "artifacts": "r2-staged-manifest",
                "scheduler": "durable-object-alarm",
                "identity": "cloudflare-access-jwt",
            },
            "readyForCloudCutover": bool(
                self.config.container_mode and self.config.allowed_hosts and backup_ready
            ),
        }

    def status(self, runtime=None, *, now: datetime | None = None) -> dict[str, Any]:
        active_tier, entitlement = self._stored_entitlement(now=now)
        usage = {
            "workflows": self._table_count("workflows"),
            "schedules": self._table_count("schedules"),
            "memories": self._table_count("memories"),
            "connections": self._connections_count(),
        }
        return {
            "activeTier": active_tier,
            "activePlan": deepcopy(PLAN_TIERS[active_tier]),
            "entitlement": entitlement,
            "plans": [deepcopy(PLAN_TIERS[key]) for key in ("local_free", "cloud_pro", "enterprise")],
            "usage": usage,
            "cloudReadiness": self._cloud_readiness(),
        }

    def activate(self, token: str, runtime=None, *, now: datetime | None = None) -> dict[str, Any]:
        claims = verify_entitlement(token, self.public_key, now=now)
        digest = hashlib.sha256(token.strip().encode("utf-8")).hexdigest()
        updated_at = _utc_iso(now)

        def work():
            self.store.db.execute(
                """INSERT INTO workspace_entitlements
                   (id, tier, email, entitlement_id, issued_at, expires_at, token_digest, updated_at)
                   VALUES (1, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(id) DO UPDATE SET
                       tier=excluded.tier,
                       email=excluded.email,
                       entitlement_id=excluded.entitlement_id,
                       issued_at=excluded.issued_at,
                       expires_at=excluded.expires_at,
                       token_digest=excluded.token_digest,
                       updated_at=excluded.updated_at""",
                (
                    claims["tier"],
                    claims["email"],
                    claims["entitlementId"],
                    claims["issuedAt"],
                    claims["expiresAt"],
                    digest,
                    updated_at,
                ),
            )
            self.store.append_event(
                "billing.entitlement-activated",
                {"tier": claims["tier"], "entitlementId": claims["entitlementId"]},
            )

        self.store._tx(work)
        return self.status(runtime, now=now)

    def deactivate(self, runtime=None) -> dict[str, Any]:
        def work():
            removed = self.store.db.execute("DELETE FROM workspace_entitlements WHERE id = 1").rowcount
            self.store.append_event("billing.entitlement-deactivated", {"removed": bool(removed)})

        self.store._tx(work)
        return self.status(runtime)
