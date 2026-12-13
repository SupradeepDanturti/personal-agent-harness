import asyncio
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from device_login import DeviceLogin


class FakeAuthenticator:
    gate = None
    failure = False

    def __init__(self, auth_file):
        self.auth_file = auth_file

    def _request_device_code(self):
        if self.failure:
            raise RuntimeError("sensitive-token")
        return {"user_code": "SAFE-CODE"}

    async def poll(self, device):
        if self.gate:
            await self.gate.wait()
        return {"authorization_code": "secret"}

    def _exchange_code_for_tokens(self, authorization):
        return {"access_token": "secret", "refresh_token": "refresh"}

    def _build_auth_record(self, tokens):
        return {**tokens, "expires_at": time.time() + 3600}


class DeviceLoginTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.environment = patch.dict(os.environ, {"CHATGPT_TOKEN_DIR": self.temporary.name})
        self.environment.start()
        self.authenticator = patch("device_login.Authenticator", FakeAuthenticator)
        self.authenticator.start()
        FakeAuthenticator.gate = None
        FakeAuthenticator.failure = False
        self.login = DeviceLogin()
        self.poll = patch('device_login.wait_for_approval', self.login._authenticator.poll)
        self.poll.start()

    async def asyncTearDown(self):
        await self.login.disconnect()
        self.poll.stop()
        self.authenticator.stop()
        self.environment.stop()
        self.temporary.cleanup()

    async def wait_until(self, predicate):
        async with asyncio.timeout(3):
            while not predicate():
                await asyncio.sleep(0.01)

    async def test_login_persists_credentials_and_model(self):
        result = await self.login.connect("gpt-5.4")
        self.assertTrue(result["pending"])
        await self.wait_until(lambda: not self.login.status()["pending"])
        self.assertTrue(self.login.status()["connected"])
        self.assertEqual(DeviceLogin().status()["model"], "gpt-5.4")
        self.assertNotIn("secret", json.dumps(self.login.status()))
        auth = Path(self.temporary.name) / "auth.json"
        self.assertEqual(json.loads(auth.read_text())["refresh_token"], "refresh")
        if os.name != "nt":
            self.assertEqual(auth.stat().st_mode & 0o777, 0o600)

    async def test_cancel_prevents_late_persistence(self):
        gate = asyncio.Event()
        FakeAuthenticator.gate = gate
        await self.login.connect("gpt-5.4")
        await self.wait_until(lambda: "code" in self.login.status())
        self.assertEqual(self.login.status()["url"], "https://auth.openai.com/codex/device")
        await self.login.cancel()
        gate.set()
        await asyncio.sleep(0.05)
        self.assertFalse((Path(self.temporary.name) / "auth.json").exists())
        self.assertFalse(self.login.status()["pending"])
        self.assertNotIn("code", self.login.status())

    async def test_failure_does_not_expose_exception(self):
        FakeAuthenticator.failure = True
        await self.login.connect("gpt-5.4")
        await self.wait_until(lambda: not self.login.status()["pending"])
        self.assertIn("error", self.login.status())
        self.assertNotIn("sensitive-token", json.dumps(self.login.status()))

    async def test_expiry_clears_device_code(self):
        gate = asyncio.Event()
        FakeAuthenticator.gate = gate
        with patch("device_login.DEVICE_CODE_TIMEOUT_SECONDS", 0.05):
            await self.login.connect("gpt-5.4")
            await self.wait_until(lambda: not self.login.status()["pending"])
        gate.set()
        self.assertIn("expired", self.login.status()["error"])
        self.assertNotIn("code", self.login.status())
        self.assertFalse(self.login.status()["connected"])

    async def test_disconnect_removes_persisted_state(self):
        await self.login.connect("gpt-5.4")
        await self.wait_until(lambda: not self.login.status()["pending"])
        self.assertEqual(await self.login.disconnect(), {"connected": False, "pending": False, "model": ""})
        self.assertFalse((Path(self.temporary.name) / "auth.json").exists())
        self.assertFalse((Path(self.temporary.name) / "model.json").exists())

    async def test_invalid_models_are_rejected(self):
        for model in ("", "chatgpt/gpt-5", "../auth", None):
            with self.assertRaises(ValueError):
                await self.login.connect(model)


if __name__ == "__main__":
    unittest.main()
