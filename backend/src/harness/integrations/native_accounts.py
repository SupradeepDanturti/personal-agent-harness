import asyncio
import base64
import ctypes
from ctypes import wintypes
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import time
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx


DEVICE_CODE_URL = "https://auth.openai.com/api/accounts/deviceauth/usercode"
DEVICE_TOKEN_URL = "https://auth.openai.com/api/accounts/deviceauth/token"
OAUTH_TOKEN_URL = "https://auth.openai.com/oauth/token"
OAUTH_AUTHORIZE_URL = "https://auth.openai.com/oauth/authorize"
DEVICE_VERIFY_URL = "https://auth.openai.com/codex/device"
OAUTH_REDIRECT_URI = "https://auth.openai.com/deviceauth/callback"
BROWSER_CALLBACK_HOST = "127.0.0.1"
BROWSER_CALLBACK_PORT = 1455
BROWSER_CALLBACK_PATH = "/auth/callback"
BROWSER_OAUTH_SCOPE = "openid profile email offline_access"
CODEX_MODELS_URL = "https://chatgpt.com/backend-api/codex/models"
CODEX_RESPONSES_URL = "https://chatgpt.com/backend-api/codex/responses"
NATIVE_BASE_URL = "native://model-accounts/v1"
CODEX_CLIENT_VERSION = "0.177.3"
CLIENT_ID = "app_EMoamEEZ73f0CkXaXp7hrann"

OPENCODE_CONSOLE_MODELS_URL = "https://opencode.ai/console/api/v1/models"
OPENCODE_CATALOG_URL = "https://opencode.ai/inference/v1/models"
OPENCODE_BASE = "https://opencode.ai/inference/openai/v1"
OPENCODE_GO_CATALOG_URL = "https://opencode.ai/inference/go/v1/models"
OPENCODE_GO_BASE = "https://opencode.ai/inference/go/openai/v1"

DEVICE_CODE_POLL_SLEEP_SECONDS = 5
DEVICE_CODE_TIMEOUT_SECONDS = 900
CATALOG_CACHE_SECONDS = 180
CATALOG_RETRY_SECONDS = 15
CATALOG_STALE_SECONDS = 600

MODEL_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
OPENCODE_KEY_RE = re.compile(r"^[!-~]{8,2048}$")
OPENCODE_MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,170}$")

DPAPI_PREFIX = b"DPAPI1:"
CRYPTPROTECT_UI_FORBIDDEN = 0x01


class _DataBlob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _make_blob(data: bytes) -> tuple[_DataBlob, ctypes.Array]:
    buffer = ctypes.create_string_buffer(data, len(data))
    blob = _DataBlob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char)))
    return blob, buffer


def _dpapi_protect(data: bytes) -> bytes | None:
    if os.name != "nt":
        return None
    try:
        crypt32 = ctypes.windll.crypt32
        kernel32 = ctypes.windll.kernel32
        crypt32.CryptProtectData.argtypes = [
            ctypes.POINTER(_DataBlob),
            wintypes.LPCWSTR,
            ctypes.POINTER(_DataBlob),
            ctypes.c_void_p,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(_DataBlob),
        ]
        crypt32.CryptProtectData.restype = wintypes.BOOL
        kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        kernel32.LocalFree.restype = ctypes.c_void_p

        in_blob, _keep = _make_blob(data)
        out_blob = _DataBlob()
        ok = crypt32.CryptProtectData(
            ctypes.byref(in_blob),
            None,
            None,
            None,
            None,
            CRYPTPROTECT_UI_FORBIDDEN,
            ctypes.byref(out_blob),
        )
        if not ok:
            return None
        try:
            return ctypes.string_at(out_blob.pbData, out_blob.cbData)
        finally:
            kernel32.LocalFree(out_blob.pbData)
    except Exception:
        return None


def _dpapi_unprotect(data: bytes) -> bytes:
    if os.name != "nt":
        raise ValueError("DPAPI decryption is only available on Windows.")
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(_DataBlob),
        ctypes.POINTER(wintypes.LPWSTR),
        ctypes.POINTER(_DataBlob),
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(_DataBlob),
    ]
    crypt32.CryptUnprotectData.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p

    in_blob, _keep = _make_blob(data)
    out_blob = _DataBlob()
    ok = crypt32.CryptUnprotectData(
        ctypes.byref(in_blob),
        None,
        None,
        None,
        None,
        CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise ValueError("Could not decrypt stored account credentials.")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(out_blob.pbData)


def _default_http_factory(timeout: float = 20):
    return httpx.AsyncClient(trust_env=False, timeout=timeout, follow_redirects=False)


def _extract_account_id(token: str) -> str | None:
    if not isinstance(token, str):
        return None
    parts = token.split(".")
    if len(parts) != 3:
        return None
    try:
        segment = parts[1]
        padded = segment + "=" * (-len(segment) % 4)
        claims = json.loads(base64.urlsafe_b64decode(padded))
        if not isinstance(claims, dict):
            return None
        auth_claim = claims.get("https://api.openai.com/auth")
        if isinstance(auth_claim, dict):
            account_id = auth_claim.get("chatgpt_account_id")
            if isinstance(account_id, str) and account_id:
                return account_id
    except Exception:
        return None
    return None


def compatible_opencode_models(catalog: dict, base: str = OPENCODE_BASE) -> list[str]:
    result = []
    for model in catalog.get("data", []):
        if not isinstance(model, dict):
            continue
        api = model.get("api", {}).get("chat-completions", {})
        tools = model.get("capabilities", {}).get("tools", {})
        prices = model.get("cost", {}).get("text", {})
        paid = any(prices.get(kind, {}).get("price", 0) > 0 for kind in ("input", "output"))
        if (
            model.get("type") == "chat"
            and tools.get("supported") is True
            and api.get("base_url") == base
            and (paid or base == OPENCODE_GO_BASE)
            and isinstance(model.get("id"), str)
        ):
            result.append(model["id"])
    return sorted(result)


def validate_accounts_url(raw: str) -> str:
    if not isinstance(raw, str):
        raise ValueError("HARNESS_ACCOUNTS_URL must be a loopback http:// URL with an explicit port.")
    value = raw.strip()
    if not value:
        raise ValueError("HARNESS_ACCOUNTS_URL must be a loopback http:// URL with an explicit port.")
    parts = urlsplit(value)
    if (
        parts.scheme != "http"
        or parts.hostname not in ("127.0.0.1", "localhost")
        or parts.username is not None
        or parts.password is not None
        or parts.query
        or parts.fragment
        or parts.path not in ("", "/")
    ):
        raise ValueError("HARNESS_ACCOUNTS_URL must be a loopback http://127.0.0.1:<port> or http://localhost:<port> URL without credentials, query, or fragment.")
    try:
        port = parts.port
    except ValueError:
        raise ValueError("HARNESS_ACCOUNTS_URL must specify a valid port.") from None
    if port is None or not 1 <= port <= 65535:
        raise ValueError("HARNESS_ACCOUNTS_URL must specify an explicit port between 1 and 65535.")
    return f"http://{parts.hostname}:{port}"


def native_accounts_enabled() -> bool:
    return os.environ.get("HARNESS_NATIVE_ACCOUNTS", "").strip().lower() in ("1", "true", "yes")


def _pkce_pair() -> tuple[str, str]:
    """Generate an RFC 7636 S256 PKCE verifier and challenge pair."""
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def _http_html_response(status: int, reason: str, title: str, message: str) -> bytes:
    body = (
        "<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">"
        f"<title>{title}</title></head>"
        "<body style=\"font-family:system-ui,sans-serif;max-width:480px;margin:15vh auto;padding:0 24px;line-height:1.5\">"
        f"<h1>{title}</h1><p>{message}</p></body></html>"
    ).encode("utf-8")
    header = (
        f"HTTP/1.1 {status} {reason}\r\n"
        "Content-Type: text/html; charset=utf-8\r\n"
        f"Content-Length: {len(body)}\r\n"
        "Connection: close\r\n\r\n"
    ).encode("ascii")
    return header + body


class NativeAccountService:
    def __init__(
        self,
        data_dir: str | Path,
        *,
        http_factory=None,
        poll_interval: float | None = None,
        device_timeout: float | None = None,
        enable_browser_oauth: bool | None = None,
        callback_host: str = BROWSER_CALLBACK_HOST,
        callback_port: int = BROWSER_CALLBACK_PORT,
    ):
        self._directory = Path(data_dir)
        self._auth_path = self._directory / "chatgpt.auth"
        self._model_path = self._directory / "chatgpt-model.json"
        self._opencode_path = self._directory / "opencode.auth"
        self._http_factory = http_factory or _default_http_factory
        self._poll_interval = poll_interval
        self._device_timeout = DEVICE_CODE_TIMEOUT_SECONDS if device_timeout is None else device_timeout
        self._enable_browser_oauth = (http_factory is None) if enable_browser_oauth is None else bool(enable_browser_oauth)
        self._callback_host = callback_host
        self._callback_port = callback_port
        self._task: asyncio.Task | None = None
        self._generation = 0
        self._catalog_lock = asyncio.Lock()
        self._refresh_lock = asyncio.Lock()
        self._models: tuple[str, ...] = ()
        self._checked: float | None = None
        self._retry_at = 0.0
        self._catalog_error: str | None = None
        self._code: str | None = None
        self._flow = ""
        self._auth_url = ""
        self._callback_server: asyncio.AbstractServer | None = None
        self._callback_future: asyncio.Future | None = None
        self._error: str | None = None
        model = self._read_record(self._model_path).get("model", "")
        self._model = model if isinstance(model, str) else ""

    def _write_record(self, path: Path, value: dict, *, encrypt: bool = False) -> None:
        self._directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        raw = json.dumps(value).encode("utf-8")
        if encrypt:
            protected = _dpapi_protect(raw)
            if protected is not None:
                raw = DPAPI_PREFIX + base64.b64encode(protected)
        temporary = path.with_suffix(path.suffix + ".tmp")
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(raw)
            os.chmod(temporary, 0o600)
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)

    def _read_record(self, path: Path) -> dict:
        try:
            raw = path.read_bytes()
            if raw.startswith(DPAPI_PREFIX):
                raw = _dpapi_unprotect(base64.b64decode(raw[len(DPAPI_PREFIX):]))
            value = json.loads(raw.decode("utf-8"))
            return value if isinstance(value, dict) else {}
        except (OSError, ValueError):
            return {}

    def _build_auth_record(self, tokens: dict, existing: dict | None = None) -> dict:
        access_token = tokens.get("access_token")
        if not isinstance(access_token, str) or not access_token:
            raise ValueError("Token response did not contain an access token.")
        refresh_token = tokens.get("refresh_token")
        if not isinstance(refresh_token, str) or not refresh_token:
            refresh_token = (existing or {}).get("refresh_token", "")
        id_token = tokens.get("id_token")
        if not isinstance(id_token, str):
            id_token = (existing or {}).get("id_token", "")
        expires_in = tokens.get("expires_in", 3600)
        duration = float(expires_in) if isinstance(expires_in, (int, float)) and expires_in > 0 else 3600.0
        account_id = _extract_account_id(access_token) or _extract_account_id(id_token)
        if not account_id and existing:
            prev_account = existing.get("account_id")
            if isinstance(prev_account, str) and prev_account:
                account_id = prev_account
        record = {
            "access_token": access_token,
            "refresh_token": refresh_token,
            "expires_at": time.time() + duration,
        }
        if id_token:
            record["id_token"] = id_token
        if account_id:
            record["account_id"] = account_id
        return record

    def _is_chatgpt_connected(self, auth: dict) -> bool:
        token = auth.get("access_token")
        expiry = auth.get("expires_at")
        valid = isinstance(expiry, (int, float)) and expiry > time.time() + 60
        return bool(token and (valid or auth.get("refresh_token")))

    def opencode_models(self) -> dict[str, str]:
        stored = self._read_record(self._opencode_path)
        models = stored.get("models")
        if not stored.get("key") or not isinstance(models, dict):
            return {}
        return {alias: name for alias, name in models.items() if isinstance(alias, str) and isinstance(name, str)}

    def status(self) -> dict:
        auth = self._read_record(self._auth_path)
        connected = self._is_chatgpt_connected(auth)
        pending = self._task is not None and not self._task.done()
        chatgpt: dict = {"connected": connected, "model": self._model, "pending": pending}
        if connected:
            chatgpt["count"] = len(self._models)
            if self._catalog_error:
                chatgpt["error"] = self._catalog_error
        if pending:
            if self._flow == "browser" and self._auth_url:
                chatgpt["flow"] = "browser"
                chatgpt["url"] = self._auth_url
            elif self._code:
                chatgpt["flow"] = "device"
                chatgpt["code"] = self._code
                chatgpt["url"] = DEVICE_VERIFY_URL
        if self._error:
            chatgpt["error"] = self._error
        stored_opencode = self._read_record(self._opencode_path)
        opencode_models = stored_opencode.get("models", {})
        opencode = {
            "connected": bool(stored_opencode.get("key")),
            "count": len(opencode_models) if isinstance(opencode_models, dict) else 0,
        }
        return {"available": True, "chatgpt": chatgpt, "opencode": opencode}

    async def _request_device_code(self) -> dict:
        async with self._http_factory(timeout=20) as client:
            response = await client.post(DEVICE_CODE_URL, json={"client_id": CLIENT_ID})
            response.raise_for_status()
            device = response.json()
        if not isinstance(device, dict) or not device.get("user_code") or not device.get("device_auth_id"):
            raise ValueError("Invalid device authorization response.")
        return device

    async def _wait_for_approval(self, device: dict, generation: int) -> dict | None:
        raw_interval = device.get("interval", DEVICE_CODE_POLL_SLEEP_SECONDS)
        if self._poll_interval is not None:
            interval = self._poll_interval
        else:
            interval = max(int(raw_interval), DEVICE_CODE_POLL_SLEEP_SECONDS)
        payload = {"device_auth_id": device["device_auth_id"], "user_code": device["user_code"]}
        async with self._http_factory(timeout=20) as client:
            while True:
                await asyncio.sleep(interval)
                if generation != self._generation:
                    return None
                response = await client.post(DEVICE_TOKEN_URL, json=payload)
                if response.status_code in (403, 404):
                    continue
                response.raise_for_status()
                data = response.json()
                if not isinstance(data, dict) or not data.get("authorization_code") or not data.get("code_verifier"):
                    raise ValueError("Invalid device token response.")
                return {
                    key: data[key]
                    for key in ("authorization_code", "code_challenge", "code_verifier")
                    if key in data
                }

    async def _exchange_code_for_tokens(self, authorization: dict) -> dict:
        form = {
            "grant_type": "authorization_code",
            "code": authorization["authorization_code"],
            "redirect_uri": authorization.get("redirect_uri") or OAUTH_REDIRECT_URI,
            "client_id": CLIENT_ID,
            "code_verifier": authorization["code_verifier"],
        }
        async with self._http_factory(timeout=20) as client:
            response = await client.post(
                OAUTH_TOKEN_URL,
                data=form,
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
            response.raise_for_status()
            tokens = response.json()
        if not isinstance(tokens, dict):
            raise ValueError("Invalid OAuth token response.")
        return tokens

    async def _get_access_token(self) -> tuple[str, str | None]:
        auth = self._read_record(self._auth_path)
        token = auth.get("access_token")
        expiry = auth.get("expires_at")
        if isinstance(token, str) and token and isinstance(expiry, (int, float)) and expiry > time.time() + 60:
            return token, _extract_account_id(token) or auth.get("account_id")
        refresh_token = auth.get("refresh_token")
        if not isinstance(refresh_token, str) or not refresh_token:
            raise ValueError("Reconnect ChatGPT to load models.")
        async with self._refresh_lock:
            latest = self._read_record(self._auth_path)
            latest_token = latest.get("access_token")
            latest_expiry = latest.get("expires_at")
            if isinstance(latest_token, str) and latest_token and isinstance(latest_expiry, (int, float)) and latest_expiry > time.time() + 60:
                return latest_token, _extract_account_id(latest_token) or latest.get("account_id")
            form = {
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
                "client_id": CLIENT_ID,
            }
            async with self._http_factory(timeout=20) as client:
                response = await client.post(
                    OAUTH_TOKEN_URL,
                    data=form,
                    headers={"Content-Type": "application/x-www-form-urlencoded"},
                )
                response.raise_for_status()
                tokens = response.json()
            if not isinstance(tokens, dict):
                raise ValueError("Invalid OAuth refresh response.")
            record = self._build_auth_record(tokens, existing=latest or auth)
            self._write_record(self._auth_path, record, encrypt=True)
            return record["access_token"], record.get("account_id")

    async def _fetch_models(self) -> tuple[str, ...]:
        token, account_id = await self._get_access_token()
        headers = {"Authorization": "Bearer " + token}
        if account_id:
            headers["ChatGPT-Account-Id"] = account_id
        async with self._http_factory(timeout=7) as client:
            response = await client.get(
                CODEX_MODELS_URL,
                params={"client_version": CODEX_CLIENT_VERSION},
                headers=headers,
            )
            response.raise_for_status()
            entries = response.json().get("models")
        if not isinstance(entries, list):
            raise ValueError("Invalid account catalog")
        return tuple(
            dict.fromkeys(
                item["slug"]
                for item in entries
                if isinstance(item, dict)
                and item.get("visibility") == "list"
                and item.get("supported_in_api") is True
                and isinstance(item.get("slug"), str)
                and MODEL_ID_RE.fullmatch(item["slug"])
            )
        )

    async def model_ids(self, refresh: bool = False) -> tuple[str, ...]:
        async with self._catalog_lock:
            if not self._is_chatgpt_connected(self._read_record(self._auth_path)):
                return ()
            now = time.monotonic()
            if not refresh and now < self._retry_at:
                return self._models
            try:
                self._models = await self._fetch_models()
                self._checked = now
                self._catalog_error = None if self._models else "No eligible models are available on this account."
                self._retry_at = now + CATALOG_CACHE_SECONDS
            except Exception as exc:
                denied = isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code in (401, 403)
                if denied or self._checked is None or now - self._checked > CATALOG_STALE_SECONDS:
                    self._models = ()
                self._retry_at = now + CATALOG_RETRY_SECONDS
                self._catalog_error = (
                    "Reconnect ChatGPT to load models."
                    if denied
                    else "Could not update ChatGPT models. Try refreshing the list."
                )
            return self._models

    async def _close_callback_server(self) -> None:
        server, self._callback_server = self._callback_server, None
        future, self._callback_future = self._callback_future, None
        if future is not None and not future.done():
            future.cancel()
        if server is not None:
            server.close()
            try:
                await server.wait_closed()
            except Exception:
                pass

    async def _start_browser_oauth(self, generation: int) -> bool:
        loop = asyncio.get_running_loop()
        verifier, challenge = _pkce_pair()
        expected_state = secrets.token_urlsafe(24)
        callback_future: asyncio.Future = loop.create_future()
        redirect_holder: dict[str, str] = {}

        async def handle_callback(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            try:
                raw_line = await asyncio.wait_for(reader.readline(), timeout=10)
                while True:
                    header_line = await asyncio.wait_for(reader.readline(), timeout=10)
                    if not header_line or header_line in (b"\r\n", b"\n"):
                        break
                parts = raw_line.decode("ascii", errors="ignore").strip().split(" ")
                if len(parts) < 2 or parts[0] != "GET":
                    writer.write(_http_html_response(405, "Method Not Allowed", "Invalid Request", "Unsupported request method."))
                    await writer.drain()
                    return
                parsed = urlsplit(parts[1])
                if parsed.path != BROWSER_CALLBACK_PATH:
                    writer.write(_http_html_response(404, "Not Found", "Not Found", "Callback path not found."))
                    await writer.drain()
                    return
                params = parse_qs(parsed.query, keep_blank_values=True)
                supplied_state = (params.get("state") or [""])[0]
                if not hmac.compare_digest(supplied_state.encode("utf-8"), expected_state.encode("utf-8")):
                    writer.write(_http_html_response(400, "Bad Request", "Sign-in Rejected", "Security state mismatch. Return to Personal Harness and try again."))
                    await writer.drain()
                    return
                if params.get("error"):
                    if not callback_future.done():
                        callback_future.set_exception(ValueError("ChatGPT sign-in was cancelled or denied."))
                    writer.write(_http_html_response(400, "Bad Request", "Sign-in Cancelled", "You can close this tab and return to Personal Harness."))
                    await writer.drain()
                    return
                code = (params.get("code") or [""])[0].strip()
                if not code:
                    writer.write(_http_html_response(400, "Bad Request", "Missing Code", "Authorization code was missing. Return to Personal Harness and try again."))
                    await writer.drain()
                    return
                if not callback_future.done():
                    callback_future.set_result(
                        {
                            "authorization_code": code,
                            "code_verifier": verifier,
                            "redirect_uri": redirect_holder["uri"],
                        }
                    )
                writer.write(
                    _http_html_response(
                        200,
                        "OK",
                        "ChatGPT Connected",
                        "ChatGPT is connected. You can close this tab and return to Personal Harness.",
                    )
                )
                await writer.drain()
            except Exception:
                pass
            finally:
                try:
                    writer.close()
                    await writer.wait_closed()
                except Exception:
                    pass

        try:
            server = await asyncio.start_server(handle_callback, self._callback_host, self._callback_port)
        except OSError:
            return False
        bound_port = server.sockets[0].getsockname()[1]
        redirect_uri = f"http://localhost:{bound_port}{BROWSER_CALLBACK_PATH}"
        redirect_holder["uri"] = redirect_uri
        auth_url = OAUTH_AUTHORIZE_URL + "?" + urlencode(
            {
                "response_type": "code",
                "client_id": CLIENT_ID,
                "redirect_uri": redirect_uri,
                "scope": BROWSER_OAUTH_SCOPE,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "id_token_add_organizations": "true",
                "codex_cli_simplified_flow": "true",
                "state": expected_state,
            }
        )
        self._callback_server = server
        self._callback_future = callback_future
        self._flow = "browser"
        self._auth_url = auth_url
        self._code = None
        self._task = asyncio.create_task(self._run_browser_oauth(generation, callback_future))
        return True

    async def _run_browser_oauth(self, generation: int, callback_future: asyncio.Future) -> None:
        try:
            authorization = await asyncio.wait_for(callback_future, timeout=self._device_timeout)
            if generation != self._generation:
                return
            tokens = await self._exchange_code_for_tokens(authorization)
            if generation != self._generation:
                return
            record = self._build_auth_record(tokens)
            self._write_record(self._auth_path, record, encrypt=True)
            await self.model_ids(refresh=True)
        except asyncio.CancelledError:
            raise
        except TimeoutError:
            if generation == self._generation:
                self._error = "Sign-in timed out. Start again."
        except Exception:
            if generation == self._generation:
                self._error = "ChatGPT sign-in failed. Start again."
        finally:
            if generation == self._generation:
                self._flow = ""
                self._auth_url = ""
                await self._close_callback_server()

    async def connect(self, model: str = "gpt-6.1-sol") -> dict:
        if not isinstance(model, str) or not MODEL_ID_RE.fullmatch(model):
            raise ValueError("Invalid ChatGPT model")
        await self.cancel()
        self._model = model
        self._error = None
        self._write_record(self._model_path, {"model": model})
        if not self._is_chatgpt_connected(self._read_record(self._auth_path)):
            started_browser = False
            if self._enable_browser_oauth:
                started_browser = await self._start_browser_oauth(self._generation)
            if not started_browser:
                self._flow = "device"
                self._task = asyncio.create_task(self._login(self._generation))
        return self.status()

    async def _login(self, generation: int) -> None:
        try:
            async with asyncio.timeout(self._device_timeout):
                device = await self._request_device_code()
                if generation != self._generation:
                    return
                self._code = device["user_code"]
                authorization = await self._wait_for_approval(device, generation)
                if authorization is None or generation != self._generation:
                    return
                tokens = await self._exchange_code_for_tokens(authorization)
                if generation != self._generation:
                    return
                record = self._build_auth_record(tokens)
                self._write_record(self._auth_path, record, encrypt=True)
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
                self._flow = ""

    async def cancel(self) -> dict:
        self._generation += 1
        task, self._task = self._task, None
        self._code = None
        self._flow = ""
        self._auth_url = ""
        self._error = None
        await self._close_callback_server()
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        return self.status()

    async def disconnect(self) -> dict:
        await self.cancel()
        self._models = ()
        self._checked = None
        self._retry_at = 0.0
        self._catalog_error = None
        self._auth_path.unlink(missing_ok=True)
        self._model_path.unlink(missing_ok=True)
        self._model = ""
        return self.status()

    async def connect_opencode(self, key: str) -> dict:
        if not isinstance(key, str):
            raise ValueError("Enter a valid OpenCode Console API key.")
        cleaned = key.strip()
        if not OPENCODE_KEY_RE.fullmatch(cleaned):
            raise ValueError("Enter a valid OpenCode Console API key.")
        headers = {"Authorization": "Bearer " + cleaned}
        try:
            async with self._http_factory(timeout=12) as client:
                auth = await client.get(OPENCODE_CONSOLE_MODELS_URL, headers=headers)
                auth.raise_for_status()
                providers = auth.json()
                models: dict[str, str] = {}
                for provider, endpoint, base in (
                    ("opencode", OPENCODE_CATALOG_URL, OPENCODE_BASE),
                    ("opencode-go", OPENCODE_GO_CATALOG_URL, OPENCODE_GO_BASE),
                ):
                    allowed = providers.get(provider, {}).get("models", {}) if isinstance(providers, dict) else {}
                    if not allowed:
                        continue
                    result = await client.get(endpoint, headers=headers)
                    result.raise_for_status()
                    for name in compatible_opencode_models(result.json(), base):
                        if name in allowed and OPENCODE_MODEL_RE.fullmatch(name):
                            alias = ("go-" if provider == "opencode-go" else "credits-") + name.replace("/", "-")
                            if alias in models:
                                raise ValueError("Duplicate OpenCode model alias.")
                            models[alias] = name
        except ValueError:
            raise
        except Exception:
            raise ValueError("Could not verify OpenCode access. Check your Console key and model permissions.") from None
        if not models:
            raise ValueError("No compatible OpenCode models were found for this key.")
        self._write_record(self._opencode_path, {"key": cleaned, "models": models}, encrypt=True)
        return self.status()

    def disconnect_opencode(self) -> dict:
        self._opencode_path.unlink(missing_ok=True)
        return self.status()


_native_service: NativeAccountService | None = None


def _default_native_dir() -> Path:
    explicit = os.environ.get("HARNESS_DATA_DIR", "").strip()
    if explicit:
        return Path(explicit).resolve() / "model-accounts"
    root = Path(os.environ.get("HARNESS_ROOT", "").strip() or Path.cwd()).resolve()
    data = os.environ.get("ASSISTANT_DATA_DIR", "").strip() or ".assistant"
    return (root / data).resolve() / "model-accounts"


def _parse_codex_sse(raw_text: str) -> tuple[dict | None, str | None]:
    """Extract the completed response object or failure message from a Codex SSE stream."""
    done_items: list[tuple[int, dict]] = []
    for line in raw_text.splitlines():
        stripped = line.strip()
        if not stripped.startswith("data:"):
            continue
        payload_text = stripped[5:].strip()
        if not payload_text or payload_text == "[DONE]":
            continue
        try:
            event = json.loads(payload_text)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        event_type = event.get("type")
        if event_type == "response.output_item.done":
            item = event.get("item")
            if isinstance(item, dict):
                raw_index = event.get("output_index", len(done_items))
                order = raw_index if isinstance(raw_index, int) else len(done_items)
                done_items.append((order, item))
        if event_type in ("response.completed", "response.done"):
            response_obj = event.get("response")
            if isinstance(response_obj, dict):
                if not response_obj.get("output") and done_items:
                    ordered = [item for _, item in sorted(done_items, key=lambda pair: pair[0])]
                    return {**response_obj, "output": ordered}, None
                return response_obj, None
        if event_type == "response.failed":
            response_obj = event.get("response")
            error_obj = response_obj.get("error") if isinstance(response_obj, dict) else None
            message = error_obj.get("message") if isinstance(error_obj, dict) else None
            return None, str(message or "Provider request failed.")[:240]
        if event_type == "error":
            error_obj = event.get("error")
            message = (
                error_obj.get("message")
                if isinstance(error_obj, dict)
                else event.get("message")
            )
            return None, str(message or "Provider request failed.")[:240]
    return None, "Provider stream ended without a completed response."


class NativeAccountTransport(httpx.AsyncBaseTransport):
    """Route OpenAI client requests directly to connected native ChatGPT or OpenCode accounts."""

    def __init__(self, service_getter=None):
        self._service_getter = service_getter or get_native_service

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        raw_body = await request.aread()
        try:
            data = json.loads(raw_body.decode("utf-8")) if raw_body else {}
        except (UnicodeDecodeError, ValueError):
            return httpx.Response(400, request=request, json={"error": {"message": "Invalid JSON request body."}})
        if not isinstance(data, dict):
            return httpx.Response(400, request=request, json={"error": {"message": "Invalid JSON request body."}})
        service = self._service_getter()
        path = request.url.path
        if path.endswith("/responses"):
            return await self._handle_responses(service, request, data)
        if path.endswith("/chat/completions"):
            return await self._handle_chat_completions(service, request, data)
        return httpx.Response(404, request=request, json={"error": {"message": "Unsupported native account endpoint."}})

    async def _handle_responses(
        self, service: NativeAccountService, request: httpx.Request, data: dict
    ) -> httpx.Response:
        raw_model = str(data.get("model") or "").strip()
        model = raw_model.removeprefix("chatgpt-")
        if not model:
            return httpx.Response(400, request=request, json={"error": {"message": "Model is required."}})
        try:
            token, account_id = await service._get_access_token()
        except ValueError as error:
            return httpx.Response(401, request=request, json={"error": {"message": str(error)}})
        instructions = data.get("instructions")
        if not isinstance(instructions, str) or not instructions.strip():
            instructions = "You are a helpful assistant."
        raw_input = data.get("input")
        if isinstance(raw_input, str):
            formatted_input = [{"role": "user", "content": [{"type": "input_text", "text": raw_input}]}]
        elif isinstance(raw_input, list):
            formatted_input = raw_input
        else:
            formatted_input = []
        payload: dict = {
            "model": model,
            "instructions": instructions,
            "input": formatted_input,
            "store": False,
            "stream": True,
        }
        for field in ("tools", "tool_choice", "parallel_tool_calls", "include", "reasoning"):
            if field in data and data[field] is not None:
                payload[field] = data[field]
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "text/event-stream",
            "Content-Type": "application/json",
            "originator": "codex_cli_rs",
        }
        if account_id:
            headers["ChatGPT-Account-Id"] = account_id
        try:
            async with service._http_factory(timeout=165) as client:
                upstream = await client.post(CODEX_RESPONSES_URL, headers=headers, json=payload)
        except httpx.TimeoutException:
            return httpx.Response(408, request=request, json={"error": {"message": "Provider request timed out."}})
        except Exception:
            return httpx.Response(503, request=request, json={"error": {"message": "Provider temporarily unavailable."}})
        if upstream.status_code >= 400:
            return httpx.Response(
                upstream.status_code,
                request=request,
                json={"error": {"message": "Provider request failed."}},
            )
        completed, error_message = _parse_codex_sse(upstream.text)
        if completed is not None:
            return httpx.Response(200, request=request, json=completed)
        return httpx.Response(502, request=request, json={"error": {"message": error_message or "Provider request failed."}})

    async def _handle_chat_completions(
        self, service: NativeAccountService, request: httpx.Request, data: dict
    ) -> httpx.Response:
        raw_model = str(data.get("model") or "").strip()
        alias = raw_model.removeprefix("opencode-")
        record = service._read_record(service._opencode_path)
        key = record.get("key") if isinstance(record, dict) else None
        models_map = record.get("models") if isinstance(record, dict) else None
        target_model = models_map.get(alias) if isinstance(models_map, dict) else None
        if not isinstance(key, str) or not key or not isinstance(target_model, str) or not target_model:
            return httpx.Response(401, request=request, json={"error": {"message": "Connect OpenCode first."}})
        base = OPENCODE_GO_BASE if alias.startswith("go-") else OPENCODE_BASE
        payload = {**data, "model": target_model}
        try:
            async with service._http_factory(timeout=110) as client:
                upstream = await client.post(
                    base.rstrip("/") + "/chat/completions",
                    headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                    json=payload,
                )
        except httpx.TimeoutException:
            return httpx.Response(408, request=request, json={"error": {"message": "Provider request timed out."}})
        except Exception:
            return httpx.Response(503, request=request, json={"error": {"message": "Provider temporarily unavailable."}})
        if upstream.status_code >= 400:
            return httpx.Response(
                upstream.status_code,
                request=request,
                json={"error": {"message": "Provider request failed."}},
            )
        try:
            return httpx.Response(upstream.status_code, request=request, json=upstream.json())
        except ValueError:
            return httpx.Response(502, request=request, json={"error": {"message": "Provider returned invalid JSON."}})


def native_account_transport() -> NativeAccountTransport:
    """Return an HTTPX transport backed by the configured native account service."""
    return NativeAccountTransport(get_native_service)


def get_native_service() -> NativeAccountService:
    global _native_service
    if _native_service is None:
        _native_service = NativeAccountService(_default_native_dir())
    return _native_service


def set_native_service_for_test(service: NativeAccountService | None) -> None:
    global _native_service
    _native_service = service
