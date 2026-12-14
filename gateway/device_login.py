import asyncio
import json
import os
import re
import time
from pathlib import Path

import httpx
from litellm.llms.chatgpt.authenticator import (
    Authenticator, CHATGPT_DEVICE_TOKEN_URL, DEVICE_CODE_POLL_SLEEP_SECONDS, DEVICE_CODE_TIMEOUT_SECONDS,
)


async def wait_for_approval(device):
    interval = max(int(device.get('interval', 5)), DEVICE_CODE_POLL_SLEEP_SECONDS)
    payload = {key: device[key] for key in ('device_auth_id', 'user_code')}
    async with httpx.AsyncClient(trust_env=False, timeout=20) as client:
        while True:
            await asyncio.sleep(interval)
            response = await client.post(CHATGPT_DEVICE_TOKEN_URL, json=payload)
            if response.status_code in (403, 404):
                continue
            response.raise_for_status()
            data = response.json()
            return {key: data[key] for key in ('authorization_code', 'code_challenge', 'code_verifier')}


class DeviceLogin:
    def __init__(self):
        self._directory = Path(os.environ.get("CHATGPT_TOKEN_DIR", "/tokens"))
        self._auth_path = self._directory / os.environ.get("CHATGPT_AUTH_FILE", "auth.json")
        self._model_path = self._directory / "model.json"
        self._authenticator = Authenticator(auth_file=str(self._auth_path))
        self._task = None
        self._generation = 0
        self._catalog_lock = asyncio.Lock()
        self._models = ()
        self._checked = None
        self._retry_at = 0
        self._catalog_error = None
        self._code = None
        self._error = None
        self._model = self._read(self._model_path).get("model", "")
        if not isinstance(self._model, str):
            self._model = ""

    @staticmethod
    def _read(path):
        try:
            value = json.loads(path.read_text())
            return value if isinstance(value, dict) else {}
        except (OSError, ValueError):
            return {}

    def refresh_due(self):
        expiry = self._read(self._auth_path).get("expires_at")
        return not isinstance(expiry, (int, float)) or expiry < time.time() + 600

    async def _fetch_models(self):
        token = await asyncio.to_thread(self._authenticator.get_access_token)
        headers = {"Authorization": "Bearer " + token}
        account_id = self._authenticator.get_account_id(token)
        if account_id:
            headers["ChatGPT-Account-Id"] = account_id
        async with httpx.AsyncClient(timeout=7, trust_env=False, follow_redirects=False) as client:
            response = await client.get("https://chatgpt.com/backend-api/codex/models",
                                        params={"client_version": "0.177.3"}, headers=headers)
            response.raise_for_status()
            entries = response.json()["models"]
        if not isinstance(entries, list):
            raise ValueError("Invalid account catalog")
        return tuple(dict.fromkeys(item["slug"] for item in entries
                     if isinstance(item, dict) and item.get("visibility") == "list"
                     and item.get("supported_in_api") is True and isinstance(item.get("slug"), str)
                     and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}", item["slug"])))

    async def model_ids(self, refresh=False):
        async with self._catalog_lock:
            if not self.status()["connected"]:
                return ()
            now = time.monotonic()
            if not refresh and now < self._retry_at:
                return self._models
            try:
                self._models = await self._fetch_models()
                self._checked = now
                self._catalog_error = None if self._models else "No eligible models are available on this account."
                self._retry_at = now + 180
            except Exception as exc:
                denied = isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code in (401, 403)
                if denied or self._checked is None or now - self._checked > 600:
                    self._models = ()
                self._retry_at = now + 15
                self._catalog_error = ("Reconnect ChatGPT to load models." if denied else
                                       "Could not update ChatGPT models. Try refreshing the list.")
            return self._models

    def status(self):
        auth = self._read(self._auth_path)
        token = auth.get("access_token")
        expiry = auth.get("expires_at")
        valid = isinstance(expiry, (int, float)) and expiry > time.time() + 60
        connected = bool(token and (valid or auth.get("refresh_token")))
        pending = self._task is not None and not self._task.done()
        result = {"connected": connected, "model": self._model, "pending": pending}
        if connected:
            result["count"] = len(self._models)
            if self._catalog_error:
                result["error"] = self._catalog_error
        if pending and self._code:
            result.update(code=self._code, url="https://auth.openai.com/codex/device")
        if self._error:
            result["error"] = self._error
        return result

    def _write(self, path, value):
        self._directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        temporary = path.with_suffix(".tmp")
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(descriptor, "w") as stream:
                json.dump(value, stream)
            os.chmod(temporary, 0o600)
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)

    async def connect(self, model):
        if not isinstance(model, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", model):
            raise ValueError("Invalid ChatGPT model")
        await self.cancel()
        self._model = model
        self._error = None
        self._write(self._model_path, {"model": model})
        if not self.status()["connected"]:
            self._task = asyncio.create_task(self._login(self._generation))
        return self.status()

    async def _login(self, generation):
        try:
            async with asyncio.timeout(DEVICE_CODE_TIMEOUT_SECONDS):
                device = await asyncio.to_thread(self._authenticator._request_device_code)
                if generation != self._generation:
                    return
                self._code = device["user_code"]
                authorization = await wait_for_approval(device)
                if generation != self._generation:
                    return
                tokens = await asyncio.to_thread(self._authenticator._exchange_code_for_tokens, authorization)
                if generation != self._generation:
                    return
                record = self._authenticator._build_auth_record(tokens)
                self._write(self._auth_path, record)
        except asyncio.CancelledError:
            raise
        except TimeoutError:
            if generation == self._generation:
                self._error = "Device authorization expired. Start again."
        except Exception:
            if generation == self._generation:
                self._error = "ChatGPT sign-in failed. Start again."
        finally:
            if generation == self._generation:
                self._code = None

    async def cancel(self):
        self._generation += 1
        task, self._task = self._task, None
        self._code = None
        self._error = None
        if task:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        return self.status()

    async def disconnect(self):
        await self.cancel()
        self._models = ()
        self._checked = None
        self._retry_at = 0
        self._catalog_error = None
        self._auth_path.unlink(missing_ok=True)
        self._model_path.unlink(missing_ok=True)
        self._model = ""
        return self.status()
