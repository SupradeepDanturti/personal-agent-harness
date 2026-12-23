from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import unittest

from harness.application.runtime import Runtime
from harness.core.config import Config
from harness.domain.plans import (
    PLAN_TIERS,
    PlanManager,
    generate_entitlement_keypair,
    sign_entitlement,
    verify_entitlement,
)
from harness.persistence.store import LocalStore
from tests.offline_loop import OfflineAsyncCase, RetryTemporaryDirectory


class PlansTests(OfflineAsyncCase):
    async def asyncSetUp(self):
        self.tmp = RetryTemporaryDirectory(dir=Path.cwd())
        self.root = Path(self.tmp.name)
        self.config = Config(
            root=self.root,
            data_dir=self.root / ".assistant",
            port=8787,
            token="x" * 32,
            encryption_secret="y" * 32,
            api_key="synthetic-key",
        )
        self.keys = generate_entitlement_keypair()
        self.store = LocalStore(":memory:")
        self.runtime = Runtime(self.config, store=self.store)
        self.runtime.plans.public_key = self.keys["publicKey"]

    async def asyncTearDown(self):
        await self.runtime.close()
        self.tmp.cleanup()

    async def test_sign_and_verify_entitlement_tokens(self):
        future = (datetime.now(timezone.utc) + timedelta(days=30)).replace(microsecond=0).isoformat().replace("+00:00", "Z")
        token = sign_entitlement(
            self.keys["privateKey"],
            tier="cloud_pro",
            email="Owner@Example.com",
            entitlement_id="ent_demo_1",
            expires_at=future,
        )
        self.assertTrue(token.startswith("HCLOUD1."))
        claims = verify_entitlement(token, self.keys["publicKey"])
        self.assertEqual(claims["product"], "personal-agent-harness")
        self.assertEqual(claims["tier"], "cloud_pro")
        self.assertEqual(claims["email"], "owner@example.com")
        self.assertEqual(claims["entitlementId"], "ent_demo_1")
        self.assertEqual(claims["expiresAt"], future)

        other_keys = generate_entitlement_keypair()
        with self.assertRaisesRegex(ValueError, "signature"):
            verify_entitlement(token, other_keys["publicKey"])

        parts = token.split(".")
        tampered = f"{parts[0]}.{parts[1]}A.{parts[2]}"
        with self.assertRaisesRegex(ValueError, "Invalid"):
            verify_entitlement(tampered, self.keys["publicKey"])

        expired_at = (datetime.now(timezone.utc) - timedelta(minutes=5)).replace(microsecond=0).isoformat().replace("+00:00", "Z")
        expired_token = sign_entitlement(
            self.keys["privateKey"],
            tier="enterprise",
            email="team@example.com",
            expires_at=expired_at,
        )
        with self.assertRaisesRegex(ValueError, "expired"):
            verify_entitlement(expired_token, self.keys["publicKey"])

    async def test_billing_routes_activate_usage_and_deactivate(self):
        self.store.save_memory({"text": "Use concise morning briefs.", "source": "user", "provenance": "explicit"})
        await self.runtime.launch_playbook("morning-executive-brief", {})

        initial = await self.runtime.dispatch("GET", "/api/billing/status")
        self.assertEqual(initial.status_code, 200)
        status = json.loads(initial.body)
        self.assertEqual(status["activeTier"], "local_free")
        self.assertEqual(status["activePlan"]["name"], PLAN_TIERS["local_free"]["name"])
        self.assertIsNone(status["entitlement"])
        self.assertEqual(len(status["plans"]), 3)
        self.assertEqual(status["usage"]["workflows"], 1)
        self.assertEqual(status["usage"]["memories"], 1)
        self.assertEqual(status["cloudReadiness"]["adapterContractDoc"], "docs/CLOUDFLARE-ADAPTERS.md")
        self.assertFalse(status["cloudReadiness"]["containerMode"])

        token = sign_entitlement(
            self.keys["privateKey"],
            tier="cloud_pro",
            email="alice@example.com",
            entitlement_id="ent_cloud_pro_1",
        )
        activated = await self.runtime.dispatch("POST", "/api/billing/entitlement", {"token": token})
        self.assertEqual(activated.status_code, 200)
        act_data = json.loads(activated.body)
        self.assertEqual(act_data["activeTier"], "cloud_pro")
        self.assertEqual(act_data["activePlan"]["priceLabel"], "$19/mo")
        self.assertEqual(act_data["entitlement"]["email"], "a***e@example.com")
        self.assertEqual(act_data["entitlement"]["entitlementId"], "ent_cloud_pro_1")
        self.assertFalse(act_data["entitlement"]["expired"])

        settings_keys = [row[0] for row in self.store.db.execute("SELECT key FROM settings").fetchall()]
        self.assertFalse(any("entitlement" in key.lower() or "token" in key.lower() for key in settings_keys))

        removed = await self.runtime.dispatch("DELETE", "/api/billing/entitlement")
        self.assertEqual(removed.status_code, 200)
        rem_data = json.loads(removed.body)
        self.assertEqual(rem_data["activeTier"], "local_free")
        self.assertIsNone(rem_data["entitlement"])

    async def test_expired_and_invalid_tokens_rejected_by_route(self):
        bad = await self.runtime.dispatch("POST", "/api/billing/entitlement", {"token": "not-a-token"})
        self.assertEqual(bad.status_code, 400)

        expired_at = (datetime.now(timezone.utc) - timedelta(seconds=30)).replace(microsecond=0).isoformat().replace("+00:00", "Z")
        expired = sign_entitlement(
            self.keys["privateKey"],
            tier="cloud_pro",
            email="bob@example.com",
            expires_at=expired_at,
        )
        resp = await self.runtime.dispatch("POST", "/api/billing/entitlement", {"token": expired})
        self.assertEqual(resp.status_code, 409)

    async def test_entitlement_persists_across_store_reopen_and_handles_expiry(self):
        db_path = self.root / "billing.sqlite"
        now = datetime(2026, 5, 1, 12, 0, tzinfo=timezone.utc)
        expires = (now + timedelta(days=7)).isoformat().replace("+00:00", "Z")
        token = sign_entitlement(
            self.keys["privateKey"],
            tier="enterprise",
            email="secops@corp.example",
            entitlement_id="ent_corp_7",
            issued_at=now.isoformat().replace("+00:00", "Z"),
            expires_at=expires,
        )
        store = LocalStore(str(db_path))
        try:
            manager = PlanManager(store, self.config, public_key=self.keys["publicKey"])
            activated = manager.activate(token, now=now)
            self.assertEqual(activated["activeTier"], "enterprise")
        finally:
            store.close()

        reopened = LocalStore(str(db_path))
        try:
            manager = PlanManager(reopened, self.config, public_key=self.keys["publicKey"])
            active = manager.status(now=now + timedelta(days=1))
            self.assertEqual(active["activeTier"], "enterprise")
            self.assertFalse(active["entitlement"]["expired"])

            lapsed = manager.status(now=now + timedelta(days=8))
            self.assertEqual(lapsed["activeTier"], "local_free")
            self.assertTrue(lapsed["entitlement"]["expired"])
        finally:
            reopened.close()


if __name__ == "__main__":
    unittest.main()
