from __future__ import annotations

import hmac
import inspect
import json
import time
from collections import OrderedDict, deque
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Callable
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from harness.core.config import Config, load_config, container_hosts

MAX_REQUEST_BYTES = 64 * 1024
PUBLIC_PATHS = frozenset(("/health", "/oauth/google/callback"))
AUTH_RATE_LIMIT_MAX = 10
AUTH_RATE_LIMIT_WINDOW_SECONDS = 60.0
AUTH_RATE_LIMIT_MAX_KEYS = 1024
CONTENT_SECURITY_POLICY = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob:; font-src 'self' data:; connect-src 'self'; "
    "frame-ancestors 'none'; base-uri 'none'"
)
SECURITY_HEADERS = (
    (b"x-content-type-options", b"nosniff"),
    (b"x-frame-options", b"DENY"),
    (b"referrer-policy", b"no-referrer"),
    (b"cache-control", b"no-store"),
    (b"content-security-policy", CONTENT_SECURITY_POLICY.encode("ascii")),
)
MUTATING_METHODS = frozenset(("POST", "PUT", "PATCH", "DELETE"))


class AuthRateLimiter:
    def __init__(
        self,
        max_attempts: int = AUTH_RATE_LIMIT_MAX,
        window_seconds: float = AUTH_RATE_LIMIT_WINDOW_SECONDS,
        max_keys: int = AUTH_RATE_LIMIT_MAX_KEYS,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.max_attempts = max_attempts
        self.window_seconds = window_seconds
        self.max_keys = max_keys
        self._clock = clock or time.monotonic
        self._attempts: OrderedDict[str, deque[float]] = OrderedDict()

    def _prune(self, key: str, now: float) -> deque[float] | None:
        bucket = self._attempts.get(key)
        if bucket is None:
            return None
        cutoff = now - self.window_seconds
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()
        if not bucket:
            del self._attempts[key]
            return None
        return bucket

    def is_limited(self, key: str) -> bool:
        now = self._clock()
        bucket = self._prune(key, now)
        return bucket is not None and len(bucket) >= self.max_attempts

    def record_failure(self, key: str) -> bool:
        now = self._clock()
        bucket = self._prune(key, now)
        if bucket is None:
            if len(self._attempts) >= self.max_keys:
                self._attempts.popitem(last=False)
            bucket = deque()
            self._attempts[key] = bucket
        else:
            self._attempts.move_to_end(key)
        bucket.append(now)
        return len(bucket) >= self.max_attempts

    def reset(self, key: str) -> None:
        self._attempts.pop(key, None)


class RequestGuards:
    def __init__(self, app: ASGIApp, port: int, allowed_hosts: tuple[str, ...] = ()):
        self.app = app
        self.loopback_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        self.allowed_hosts = self.loopback_hosts | set(container_hosts(','.join(allowed_hosts)))

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = {k.lower(): v for k, v in scope.get("headers", [])}
        host = headers.get(b"host", b"").decode("latin-1").lower().rstrip(".")
        if host not in self.allowed_hosts:
            await self._respond(send, 400, b'{"detail":"Invalid Host header"}', "application/json")
            return
        req_path = scope.get("path", "")
        method = scope.get("method", "").upper()
        if req_path.startswith("/api/browser/manual/") and host not in self.loopback_hosts:
            await self._respond(send, 403, b'{"error":"Manual browser control requires a loopback address"}', "application/json")
            return
        if method in MUTATING_METHODS and (req_path == "/api" or req_path.startswith("/api/")):
            origin_raw = headers.get(b"origin")
            if origin_raw is not None:
                origin = origin_raw.decode("latin-1").strip()
                parsed = urlsplit(origin)
                if parsed.scheme.lower() not in ("http", "https") or parsed.netloc.lower() != host:
                    await self._respond(send, 403, b'{"error":"Cross-origin mutation rejected"}', "application/json")
                    return
        length = headers.get(b"content-length")
        if length:
            try:
                too_large = int(length) > MAX_REQUEST_BYTES
            except ValueError:
                too_large = True
            if too_large:
                await self._respond(send, 413, b'{"detail":"Request body too large"}', "application/json")
                return

        if scope.get("method") in ("GET", "HEAD", "OPTIONS") and not headers.get(b"transfer-encoding"):
            async def safe_send(message: Message) -> None:
                if message["type"] == "http.response.start":
                    response_headers = list(message.get("headers", []))
                    present = {k.lower() for k, _ in response_headers}
                    for key, value in SECURITY_HEADERS:
                        if key not in present:
                            response_headers.append((key, value))
                    message = {**message, "headers": response_headers}
                await send(message)
            await self.app(scope, receive, safe_send)
            return

        parts: list[bytes] = []
        total = 0
        while True:
            message = await receive()
            if message["type"] != "http.request":
                break
            part = message.get("body", b"")
            total += len(part)
            if total > MAX_REQUEST_BYTES:
                await self._respond(send, 413, b'{"detail":"Request body too large"}', "application/json")
                return
            parts.append(part)
            if not message.get("more_body", False):
                break

        buffered = b"".join(parts)
        delivered = False

        async def limited_receive() -> Message:
            nonlocal delivered
            if not delivered:
                delivered = True
                return {"type": "http.request", "body": buffered, "more_body": False}
            return {"type": "http.request", "body": b"", "more_body": False}

        async def guarded_send(message: Message) -> None:
            if message["type"] == "http.response.start":
                response_headers = list(message.get("headers", []))
                present = {k.lower() for k, _ in response_headers}
                for key, value in SECURITY_HEADERS:
                    if key not in present:
                        response_headers.append((key, value))
                message = {**message, "headers": response_headers}
            await send(message)

        await self.app(scope, limited_receive, guarded_send)

    @staticmethod
    async def _respond(send: Send, status: int, body: bytes, media_type: str) -> None:
        await send({"type": "http.response.start", "status": status,
                    "headers": [(b"content-type", media_type.encode()),
                                (b"content-length", str(len(body)).encode()),
                                *SECURITY_HEADERS]})
        await send({"type": "http.response.body", "body": body})


def _response(value) -> Response:
    response = value if isinstance(value, Response) else JSONResponse(value)
    response.headers.setdefault("Cache-Control", "no-store")
    return response


def create_app(config: Config | None = None, runtime_factory: Callable | None = None) -> FastAPI:
    config = config or load_config()
    if runtime_factory is None:
        from harness.application.runtime import Runtime
        runtime_factory = Runtime

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        store = None
        runtime = None
        try:
            from harness.persistence.store import LocalStore
            store = LocalStore(config.database_path)
            store.claim_runtime_ownership()
            runtime = runtime_factory(config, store=store)
            app.state.runtime = runtime
            result = runtime.start()
            if inspect.isawaitable(result):
                await result
            yield
        finally:
            try:
                if runtime is not None:
                    close = runtime.close()
                    if inspect.isawaitable(close):
                        await close
            finally:
                if store is not None:
                    store.close()
                app.state.runtime = None

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    if config.allowed_hosts and not config.container_mode:
        raise ValueError('Additional allowed hosts require container mode')
    app.add_middleware(RequestGuards, port=config.port, allowed_hosts=config.allowed_hosts)
    auth_limiter = AuthRateLimiter()

    @app.get("/health")
    async def health():
        return {"ok": True, "backend": "python", "runtime": "local"}

    @app.api_route("/oauth/google/callback", methods=["GET"])
    async def google_callback(request: Request):
        runtime = getattr(request.app.state, "runtime", None)
        if runtime is None:
            return _response(JSONResponse({"error": "Service unavailable"}, status_code=503))
        return _response(await runtime.dispatch("GET", request.url.path, {}, dict(request.query_params)))

    @app.api_route("/api/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"])
    @app.api_route("/api", methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"])
    async def api(request: Request, path: str = ""):
        client_ip = request.client.host if request.client and request.client.host else "unknown"
        if auth_limiter.is_limited(client_ip):
            return _response(JSONResponse({"error": "Too many failed authentication attempts"}, status_code=429))
        if not _authorized(request, config.token):
            auth_limiter.record_failure(client_ip)
            return _response(JSONResponse({"error": "Unauthorized"}, status_code=401,
                                          headers={"WWW-Authenticate": "Bearer"}))
        auth_limiter.reset(client_ip)
        runtime = getattr(request.app.state, "runtime", None)
        if runtime is None:
            return _response(JSONResponse({"error": "Service unavailable"}, status_code=503))
        try:
            raw = await request.body() if request.method in ("POST", "PUT", "PATCH") else b""
            body = json.loads(raw) if raw else {}
        except Exception:
            return _response(JSONResponse({"error": "Invalid JSON body"}, status_code=400))
        if not isinstance(body, dict):
            return _response(JSONResponse({"error": "JSON body must be an object"}, status_code=400))
        return _response(await runtime.dispatch(request.method, request.url.path, body,
                                                 dict(request.query_params)))

    if config.serve_frontend:
        from harness.api.frontend import mount_frontend
        mount_frontend(app, config.frontend_dir or config.root / "frontend" / "dist")

    return app


def _authorized(request: Request, token: str) -> bool:
    value = request.headers.get("authorization", "")
    prefix, separator, supplied = value.partition(" ")
    return bool(token and separator and prefix.lower() == "bearer" and
                hmac.compare_digest(supplied.encode("utf-8"), token.encode("utf-8")))


def main() -> None:
    import uvicorn
    config = load_config()
    uvicorn.run(create_app(config), host=config.listen_host, port=config.port,
                reload=False, workers=1, access_log=False, proxy_headers=False)


if __name__ == "__main__":
    main()
