import asyncio
import base64
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs

import httpx

from tests.offline_loop import OfflineAsyncCase
from harness.core.config import Config
from harness.integrations import models
from harness.integrations.native_accounts import (
    BROWSER_CALLBACK_PATH,
    CLIENT_ID,
    CODEX_MODELS_URL,
    CODEX_RESPONSES_URL,
    DEVICE_CODE_URL,
    DEVICE_TOKEN_URL,
    DEVICE_VERIFY_URL,
    DPAPI_PREFIX,
    NATIVE_BASE_URL,
    OAUTH_AUTHORIZE_URL,
    OAUTH_REDIRECT_URI,
    OAUTH_TOKEN_URL,
    OPENCODE_BASE,
    OPENCODE_CATALOG_URL,
    OPENCODE_CONSOLE_MODELS_URL,
    OPENCODE_GO_BASE,
    OPENCODE_GO_CATALOG_URL,
    NativeAccountService,
    NativeAccountTransport,
    _parse_codex_sse,
    set_native_service_for_test,
    validate_accounts_url,
)


def _fake_jwt(account_id: str) -> str:
    header = base64.urlsafe_b64encode(json.dumps({"alg": "none"}).encode()).rstrip(b"=").decode()
    payload = base64.urlsafe_b64encode(
        json.dumps({"https://api.openai.com/auth": {"chatgpt_account_id": account_id}}).encode()
    ).rstrip(b"=").decode()
    return f"{header}.{payload}.sig"


class NativeAccountsTests(OfflineAsyncCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.tmp.name) / "model-accounts"
        set_native_service_for_test(None)

    async def asyncTearDown(self):
        set_native_service_for_test(None)
        from harness.workspace.files import _retry_sharing_violation
        _retry_sharing_violation(self.tmp.cleanup)

    async def _wait_until(self, predicate, timeout=3.0):
        async with asyncio.timeout(timeout):
            while not predicate():
                await asyncio.sleep(0.01)

    async def test_chatgpt_device_flow_persistence_catalog_refresh_and_disconnect(self):
        polls = []
        catalog_calls = []
        token_exchanges = []
        access_token = _fake_jwt("acct_12345")
        models_payload = [
            {"slug": "gpt-6.1-sol", "visibility": "list", "supported_in_api": True},
            {"slug": "gpt-6.2-alt", "visibility": "list", "supported_in_api": True},
            {"slug": "gpt-6.1-sol", "visibility": "list", "supported_in_api": True},
            {"slug": "bad/slug", "visibility": "list", "supported_in_api": True},
            {"slug": "hidden-model", "visibility": "hide", "supported_in_api": True},
            {"slug": "disabled-model", "visibility": "list", "supported_in_api": False},
        ]

        def handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            if url == DEVICE_CODE_URL:
                self.assertEqual(json.loads(request.content), {"client_id": CLIENT_ID})
                return httpx.Response(200, json={
                    "user_code": "CODE-9876",
                    "device_auth_id": "dev-id-1",
                    "interval": 1,
                })
            if url == DEVICE_TOKEN_URL:
                polls.append(json.loads(request.content))
                if len(polls) == 1:
                    return httpx.Response(404, json={"error": "pending"})
                return httpx.Response(200, json={
                    "authorization_code": "auth-code-1",
                    "code_challenge": "chal-1",
                    "code_verifier": "verif-1",
                })
            if url == OAUTH_TOKEN_URL:
                form = parse_qs(request.content.decode())
                token_exchanges.append(form)
                return httpx.Response(200, json={
                    "access_token": access_token,
                    "refresh_token": "refresh-secret-value",
                    "expires_in": 3600,
                })
            if url.startswith(CODEX_MODELS_URL):
                catalog_calls.append(dict(request.headers))
                return httpx.Response(200, json={"models": list(models_payload)})
            raise AssertionError(f"Unexpected URL: {url}")

        def factory(timeout=20):
            return httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=timeout)

        service = NativeAccountService(self.data_dir, http_factory=factory, poll_interval=0.01)
        started = await service.connect("gpt-6.1-sol")
        self.assertTrue(started["available"])
        self.assertTrue(started["chatgpt"]["pending"])
        self.assertEqual(started["chatgpt"]["model"], "gpt-6.1-sol")

        await self._wait_until(lambda: "code" in service.status()["chatgpt"])
        pending_status = service.status()
        self.assertEqual(pending_status["chatgpt"]["code"], "CODE-9876")
        self.assertEqual(pending_status["chatgpt"]["url"], DEVICE_VERIFY_URL)

        await self._wait_until(lambda: not service.status()["chatgpt"]["pending"])
        connected = service.status()
        self.assertTrue(connected["chatgpt"]["connected"])
        self.assertEqual(len(polls), 2)
        self.assertEqual(polls[0], {"device_auth_id": "dev-id-1", "user_code": "CODE-9876"})
        self.assertEqual(token_exchanges[0]["grant_type"], ["authorization_code"])
        self.assertEqual(token_exchanges[0]["code"], ["auth-code-1"])
        self.assertEqual(token_exchanges[0]["redirect_uri"], [OAUTH_REDIRECT_URI])
        self.assertEqual(token_exchanges[0]["client_id"], [CLIENT_ID])
        self.assertEqual(token_exchanges[0]["code_verifier"], ["verif-1"])
        self.assertNotIn("refresh-secret-value", json.dumps(connected))
        self.assertNotIn(access_token, json.dumps(connected))

        auth_file = self.data_dir / "chatgpt.auth"
        self.assertTrue(auth_file.exists())
        raw = auth_file.read_bytes()
        if os.name == "nt" and raw.startswith(DPAPI_PREFIX):
            self.assertNotIn(b"refresh-secret-value", raw)
        if os.name != "nt":
            self.assertEqual(auth_file.stat().st_mode & 0o777, 0o600)

        reloaded = NativeAccountService(self.data_dir, http_factory=factory, poll_interval=0.01)
        self.assertTrue(reloaded.status()["chatgpt"]["connected"])
        self.assertEqual(reloaded.status()["chatgpt"]["model"], "gpt-6.1-sol")

        discovered = await reloaded.model_ids()
        self.assertEqual(discovered, ("gpt-6.1-sol", "gpt-6.2-alt"))
        self.assertEqual(catalog_calls[0]["authorization"], f"Bearer {access_token}")
        self.assertEqual(catalog_calls[0]["chatgpt-account-id"], "acct_12345")
        self.assertEqual(reloaded.status()["chatgpt"]["count"], 2)

        models_payload.pop(1)
        self.assertEqual(await reloaded.model_ids(), ("gpt-6.1-sol", "gpt-6.2-alt"))
        self.assertEqual(len(catalog_calls), 1)
        self.assertEqual(await reloaded.model_ids(refresh=True), ("gpt-6.1-sol",))
        self.assertEqual(len(catalog_calls), 2)

        disconnected = await reloaded.disconnect()
        self.assertFalse(disconnected["chatgpt"]["connected"])
        self.assertEqual(disconnected["chatgpt"]["model"], "")
        self.assertFalse(auth_file.exists())
        self.assertFalse((self.data_dir / "chatgpt-model.json").exists())
        self.assertEqual(await reloaded.model_ids(), ())

    async def test_chatgpt_cancel_clears_pending_and_prevents_persistence(self):
        def handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            if url == DEVICE_CODE_URL:
                return httpx.Response(200, json={
                    "user_code": "WAIT-0001",
                    "device_auth_id": "dev-id-cancel",
                    "interval": 5,
                })
            if url == DEVICE_TOKEN_URL:
                return httpx.Response(404, json={"error": "pending"})
            raise AssertionError(f"Unexpected URL: {url}")

        service = NativeAccountService(
            self.data_dir,
            http_factory=lambda timeout=20: httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=timeout),
            poll_interval=0.2,
        )
        await service.connect("gpt-6.1-sol")
        await self._wait_until(lambda: "code" in service.status()["chatgpt"])
        cancelled = await service.cancel()
        self.assertFalse(cancelled["chatgpt"]["pending"])
        self.assertNotIn("code", cancelled["chatgpt"])
        self.assertNotIn("error", cancelled["chatgpt"])
        self.assertFalse((self.data_dir / "chatgpt.auth").exists())

    async def test_opencode_connect_and_disconnect(self):
        key = "sk-opencode-test-key-12345"

        def handler(request: httpx.Request) -> httpx.Response:
            self.assertEqual(request.headers["authorization"], f"Bearer {key}")
            url = str(request.url)
            if url == OPENCODE_CONSOLE_MODELS_URL:
                return httpx.Response(200, json={
                    "opencode": {"models": {"coder-pro": {}}},
                    "opencode-go": {"models": {"go-fast": {}}},
                })
            if url == OPENCODE_CATALOG_URL:
                return httpx.Response(200, json={"data": [
                    {
                        "id": "coder-pro",
                        "type": "chat",
                        "api": {"chat-completions": {"base_url": OPENCODE_BASE}},
                        "capabilities": {"tools": {"supported": True}},
                        "cost": {"text": {"input": {"price": 1.0}}},
                    },
                    {
                        "id": "denied-model",
                        "type": "chat",
                        "api": {"chat-completions": {"base_url": OPENCODE_BASE}},
                        "capabilities": {"tools": {"supported": True}},
                        "cost": {"text": {"input": {"price": 1.0}}},
                    },
                ]})
            if url == OPENCODE_GO_CATALOG_URL:
                return httpx.Response(200, json={"data": [
                    {
                        "id": "go-fast",
                        "type": "chat",
                        "api": {"chat-completions": {"base_url": OPENCODE_GO_BASE}},
                        "capabilities": {"tools": {"supported": True}},
                        "cost": {"text": {}},
                    }
                ]})
            raise AssertionError(f"Unexpected URL: {url}")

        service = NativeAccountService(
            self.data_dir,
            http_factory=lambda timeout=20: httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=timeout),
        )
        connected = await service.connect_opencode(key)
        self.assertEqual(connected["opencode"], {"connected": True, "count": 2})
        self.assertNotIn(key, json.dumps(connected))
        auth_file = self.data_dir / "opencode.auth"
        self.assertTrue(auth_file.exists())
        raw = auth_file.read_bytes()
        if os.name == "nt" and raw.startswith(DPAPI_PREFIX):
            self.assertNotIn(key.encode(), raw)
        self.assertEqual(service.opencode_models(), {
            "credits-coder-pro": "coder-pro",
            "go-go-fast": "go-fast",
        })

        disconnected = service.disconnect_opencode()
        self.assertEqual(disconnected["opencode"], {"connected": False, "count": 0})
        self.assertFalse(auth_file.exists())

    async def test_validation_rejects_bad_models_keys_and_urls(self):
        service = NativeAccountService(self.data_dir)
        for bad_model in ("", "gpt/6", "../auth", "bad model", None):
            with self.assertRaises(ValueError):
                await service.connect(bad_model)
        for bad_key in ("", "   ", "short", "has space key", "non-ascii-\u2603", None):
            with self.assertRaises(ValueError):
                await service.connect_opencode(bad_key)
        for bad_url in (
            "",
            "https://evil.example",
            "https://127.0.0.1:4000",
            "http://192.168.1.5:4000",
            "http://user:pass@127.0.0.1:4000",
            "http://127.0.0.1:4000?foo=bar",
            "http://127.0.0.1:4000#frag",
            "http://127.0.0.1:4000/extra",
            "http://127.0.0.1",
            "http://localhost",
        ):
            with self.assertRaises(ValueError):
                validate_accounts_url(bad_url)
        self.assertEqual(validate_accounts_url("http://127.0.0.1:4000"), "http://127.0.0.1:4000")
        self.assertEqual(validate_accounts_url("http://localhost:8788/"), "http://localhost:8788")

    async def test_manage_accounts_flag_gating_and_integration(self):
        def handler(request: httpx.Request) -> httpx.Response:
            if str(request.url) == DEVICE_CODE_URL:
                return httpx.Response(200, json={
                    "user_code": "FLAG-1234",
                    "device_auth_id": "dev-flag",
                    "interval": 5,
                })
            return httpx.Response(404, json={"error": "pending"})

        service = NativeAccountService(
            self.data_dir,
            http_factory=lambda timeout=20: httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=timeout),
            poll_interval=0.2,
        )
        set_native_service_for_test(service)
        config = Config(root=Path("."), data_dir=Path("."))

        with patch("harness.integrations.models.SOCKET") as socket:
            socket.is_socket.return_value = False
            with patch.dict(os.environ, {"HARNESS_NATIVE_ACCOUNTS": "", "HARNESS_ACCOUNTS_URL": ""}, clear=False):
                default_status = await models.manage_accounts("GET", "", None)
                self.assertEqual(default_status, {
                    "available": False,
                    "chatgpt": {"connected": False, "model": ""},
                    "opencode": {"connected": False, "count": 0},
                })
                with self.assertRaises(ValueError):
                    await models.manage_accounts("POST", "/chatgpt", {"action": "connect", "model": "gpt-6.1-sol"})

            with patch.dict(os.environ, {"HARNESS_NATIVE_ACCOUNTS": "1", "HARNESS_ACCOUNTS_URL": ""}, clear=False):
                status = await models.manage_accounts("GET", "", None)
                self.assertTrue(status["available"])
                started = await models.manage_accounts("POST", "/chatgpt", {"action": "connect", "model": "gpt-6.1-sol"})
                self.assertTrue(started["chatgpt"]["pending"])
                self.assertEqual(started["chatgpt"]["model"], "gpt-6.1-sol")
                await self._wait_until(lambda: "code" in service.status()["chatgpt"])
                self.assertEqual(
                    (await models.manage_accounts("GET", "", None))["chatgpt"]["url"],
                    DEVICE_VERIFY_URL,
                )
                cancelled = await models.manage_accounts("POST", "/chatgpt", {"action": "cancel"})
                self.assertFalse(cancelled["chatgpt"]["pending"])
                selected = models.selected_config(config, "litellm:account/chatgpt-gpt-6.1-sol")
                self.assertEqual(selected.litellm_base_url, "native://model-accounts/v1")

            with patch.dict(os.environ, {"HARNESS_ACCOUNTS_URL": "https://evil.example"}, clear=False):
                with self.assertRaises(ValueError):
                    await models.manage_accounts("GET", "", None)

    async def test_parse_codex_sse_completed_and_errors(self):
        completed_obj = {"id": "resp_1", "object": "response", "model": "gpt-6.1-sol", "output": []}
        sse_ok = (
            "event: response.created\n"
            "data: {\"type\": \"response.created\"}\n\n"
            "event: response.completed\n"
            f"data: {json.dumps({'type': 'response.completed', 'response': completed_obj})}\n\n"
            "data: [DONE]\n"
        )
        result, err = _parse_codex_sse(sse_ok)
        self.assertEqual(result, completed_obj)
        self.assertIsNone(err)

        sse_reconstructed = (
            'data: {"type": "response.output_item.done", "output_index": 1, "item": {"id": "it_1", "type": "message"}}\n'
            'data: {"type": "response.output_item.done", "output_index": 0, "item": {"id": "it_0", "type": "function_call"}}\n'
            'data: {"type": "response.completed", "response": {"id": "resp_2", "status": "completed", "output": []}}\n'
        )
        result, err = _parse_codex_sse(sse_reconstructed)
        self.assertIsNone(err)
        self.assertEqual([item["id"] for item in result["output"]], ["it_0", "it_1"])

        sse_failed = 'data: {"type": "response.failed", "response": {"error": {"message": "Rate limited"}}}\n'
        result, err = _parse_codex_sse(sse_failed)
        self.assertIsNone(result)
        self.assertEqual(err, "Rate limited")

        sse_empty = "data: [DONE]\n"
        result, err = _parse_codex_sse(sse_empty)
        self.assertIsNone(result)
        self.assertIn("without a completed response", err)

    async def test_native_transport_responses_errors_and_opencode(self):
        access_token = _fake_jwt("acct_native_99")
        captured = []

        def handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            if url == CODEX_RESPONSES_URL:
                payload = json.loads(request.content.decode())
                captured.append((dict(request.headers), payload))
                if payload["model"] == "err-429":
                    return httpx.Response(429, json={"error": {"message": "secret upstream detail"}})
                if payload["model"] == "err-sse":
                    return httpx.Response(
                        200,
                        text='data: {"type": "response.failed", "response": {"error": {"message": "Quota hit"}}}\n',
                        headers={"content-type": "text/event-stream"},
                    )
                completed = {
                    "id": "resp_live",
                    "object": "response",
                    "created_at": 1700000000,
                    "status": "completed",
                    "model": payload["model"],
                    "output": [
                        {
                            "id": "msg_1",
                            "type": "message",
                            "status": "completed",
                            "role": "assistant",
                            "content": [{"type": "output_text", "text": "Native reply OK", "annotations": []}],
                        }
                    ],
                    "usage": {
                        "input_tokens": 12,
                        "input_tokens_details": {"cached_tokens": 0},
                        "output_tokens": 4,
                        "output_tokens_details": {"reasoning_tokens": 0},
                        "total_tokens": 16,
                    },
                }
                return httpx.Response(
                    200,
                    text=f"data: {json.dumps({'type': 'response.completed', 'response': completed})}\n\n",
                    headers={"content-type": "text/event-stream"},
                )
            if url == OPENCODE_BASE + "/chat/completions":
                payload = json.loads(request.content.decode())
                captured.append((dict(request.headers), payload))
                return httpx.Response(200, json={"id": "chat_1", "model": payload["model"], "choices": []})
            raise AssertionError(f"Unexpected URL: {url}")

        service = NativeAccountService(
            self.data_dir,
            http_factory=lambda timeout=20: httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=timeout),
        )
        service._write_record(
            service._auth_path,
            {"access_token": access_token, "refresh_token": "r", "expires_at": 9999999999, "account_id": "acct_native_99"},
            encrypt=True,
        )
        service._write_record(
            service._opencode_path,
            {"key": "oc-secret-key", "models": {"credits-vendor-m1": "vendor/m1"}},
            encrypt=True,
        )
        set_native_service_for_test(service)

        transport = NativeAccountTransport(lambda: service)
        async with httpx.AsyncClient(transport=transport) as client:
            resp = await client.post(
                "http://localhost/v1/responses",
                json={"model": "chatgpt-gpt-6.1-sol", "input": "Ping", "max_output_tokens": 100, "temperature": 0.2},
            )
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(resp.json()["model"], "gpt-6.1-sol")
            hdrs, body = captured[0]
            self.assertEqual(hdrs["authorization"], f"Bearer {access_token}")
            self.assertEqual(hdrs["chatgpt-account-id"], "acct_native_99")
            self.assertEqual(hdrs["originator"], "codex_cli_rs")
            self.assertTrue(body["stream"])
            self.assertFalse(body["store"])
            self.assertNotIn("max_output_tokens", body)
            self.assertNotIn("temperature", body)

            err_429 = await client.post("http://localhost/v1/responses", json={"model": "chatgpt-err-429", "input": "Ping"})
            self.assertEqual(err_429.status_code, 429)
            self.assertNotIn("secret upstream detail", err_429.text)

            err_sse = await client.post("http://localhost/v1/responses", json={"model": "chatgpt-err-sse", "input": "Ping"})
            self.assertEqual(err_sse.status_code, 502)
            self.assertIn("Quota hit", err_sse.text)

            oc_resp = await client.post(
                "http://localhost/v1/chat/completions",
                json={"model": "opencode-credits-vendor-m1", "messages": [{"role": "user", "content": "Hi"}]},
            )
            self.assertEqual(oc_resp.status_code, 200)
            self.assertEqual(oc_resp.json()["model"], "vendor/m1")
            self.assertEqual(captured[-1][0]["authorization"], "Bearer oc-secret-key")

        from harness.agents.runner import run_assistant
        with patch("harness.integrations.models.SOCKET") as socket:
            socket.is_socket.return_value = False
            with patch.dict(os.environ, {"HARNESS_NATIVE_ACCOUNTS": "1", "HARNESS_ACCOUNTS_URL": ""}, clear=False):
                cfg = models.selected_config(Config(root=Path("."), data_dir=Path(".")), "litellm:account/chatgpt-gpt-6.1-sol")
                self.assertEqual(cfg.litellm_base_url, NATIVE_BASE_URL)
                reply = await run_assistant(cfg, "Hello native", "context")
                self.assertEqual(reply, "Native reply OK")

class BrowserOAuthLoopbackTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.tmp.name) / "model-accounts"

    async def asyncTearDown(self):
        from harness.workspace.files import _retry_sharing_violation
        _retry_sharing_violation(self.tmp.cleanup)

    async def _wait_until(self, predicate, timeout=3.0):
        async with asyncio.timeout(timeout):
            while not predicate():
                await asyncio.sleep(0.01)

    async def test_browser_oauth_pkce_callback_and_cancel(self):
        import socket
        from urllib.parse import urlsplit

        access_token = _fake_jwt("acct_browser_1")
        token_exchanges = []

        def handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            if url == OAUTH_TOKEN_URL:
                token_exchanges.append(parse_qs(request.content.decode()))
                return httpx.Response(200, json={
                    "access_token": access_token,
                    "refresh_token": "refresh-browser",
                    "expires_in": 3600,
                })
            if url.startswith(CODEX_MODELS_URL):
                return httpx.Response(200, json={
                    "models": [{"slug": "gpt-6.1-sol", "visibility": "list", "supported_in_api": True}]
                })
            raise AssertionError(f"Unexpected URL: {url}")

        service = NativeAccountService(
            self.data_dir,
            http_factory=lambda timeout=20: httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=timeout),
            enable_browser_oauth=True,
            callback_port=0,
        )
        started = await service.connect("gpt-6.1-sol")
        chatgpt = started["chatgpt"]
        self.assertTrue(chatgpt["pending"])
        self.assertEqual(chatgpt["flow"], "browser")
        self.assertTrue(chatgpt["url"].startswith(OAUTH_AUTHORIZE_URL + "?"))
        params = parse_qs(urlsplit(chatgpt["url"]).query)
        redirect_uri = params["redirect_uri"][0]
        state = params["state"][0]
        port = urlsplit(redirect_uri).port
        self.assertEqual(urlsplit(redirect_uri).path, BROWSER_CALLBACK_PATH)
        self.assertEqual(params["code_challenge_method"][0], "S256")

        async def raw_get(path: str) -> tuple[int, str]:
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            writer.write(f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\n\r\n".encode("ascii"))
            await writer.drain()
            data = await reader.read()
            writer.close()
            await writer.wait_closed()
            text = data.decode("utf-8", errors="replace")
            status_code = int(text.splitlines()[0].split(" ")[1])
            return status_code, text

        bad_code, _ = await raw_get(f"{BROWSER_CALLBACK_PATH}?code=auth-abc&state=wrong-state")
        self.assertEqual(bad_code, 400)
        self.assertEqual(token_exchanges, [])

        ok_code, ok_body = await raw_get(f"{BROWSER_CALLBACK_PATH}?code=auth-abc&state={state}")
        self.assertEqual(ok_code, 200)
        self.assertIn("ChatGPT Connected", ok_body)

        await self._wait_until(lambda: not service.status()["chatgpt"]["pending"])
        connected = service.status()["chatgpt"]
        self.assertTrue(connected["connected"])
        self.assertEqual(connected["count"], 1)
        self.assertEqual(token_exchanges[0]["code"], ["auth-abc"])
        self.assertEqual(token_exchanges[0]["redirect_uri"], [redirect_uri])
        self.assertTrue(token_exchanges[0]["code_verifier"][0])
        self.assertIsNone(service._callback_server)

        cancel_service = NativeAccountService(
            self.data_dir / "cancel",
            http_factory=lambda timeout=20: httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=timeout),
            enable_browser_oauth=True,
            callback_port=0,
        )
        await cancel_service.connect("gpt-6.1-sol")
        self.assertIsNotNone(cancel_service._callback_server)
        await cancel_service.cancel()
        self.assertIsNone(cancel_service._callback_server)

        blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        blocker.bind(("127.0.0.1", 0))
        blocker.listen(1)
        busy_port = blocker.getsockname()[1]
        try:
            def device_handler(request: httpx.Request) -> httpx.Response:
                if str(request.url) == DEVICE_CODE_URL:
                    return httpx.Response(200, json={"user_code": "FALL-BACK", "device_auth_id": "d-1", "interval": 5})
                return httpx.Response(404, json={"error": "pending"})

            fallback_service = NativeAccountService(
                self.data_dir / "fallback",
                http_factory=lambda timeout=20: httpx.AsyncClient(transport=httpx.MockTransport(device_handler), timeout=timeout),
                enable_browser_oauth=True,
                callback_port=busy_port,
                poll_interval=0.2,
            )
            await fallback_service.connect("gpt-6.1-sol")
            await self._wait_until(lambda: "code" in fallback_service.status()["chatgpt"])
            fb_status = fallback_service.status()["chatgpt"]
            self.assertEqual(fb_status["flow"], "device")
            self.assertEqual(fb_status["code"], "FALL-BACK")
            await fallback_service.cancel()
        finally:
            blocker.close()


if __name__ == "__main__":
    unittest.main()
