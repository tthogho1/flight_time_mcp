"""HTTP middleware (detailed design 1-2).

Written as plain ASGI rather than BaseHTTPMiddleware, which works poorly with streaming responses
(detailed design 3-4).
"""

import hmac
import logging
import time
import uuid

from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from flight_time_mcp.data.store import DataStore
from flight_time_mcp.logging_setup import request_id_var

logger = logging.getLogger(__name__)

HEALTH_PATH = "/health"


class RequestContextMiddleware:
    """Assign a request ID, attach it to logs, and return it in the X-Request-ID header."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request_id = str(uuid.uuid4())
        token = request_id_var.set(request_id)
        started = time.perf_counter()
        status_code = 500

        async def send_with_request_id(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = message["status"]
                MutableHeaders(scope=message).append("X-Request-ID", request_id)
            await send(message)

        try:
            await self.app(scope, receive, send_with_request_id)
        finally:
            path = scope.get("path", "")
            logger.log(
                logging.DEBUG if path == HEALTH_PATH else logging.INFO,
                "http request completed",
                extra={
                    "event": "http_request",
                    "method": scope.get("method"),
                    "path": path,
                    "status_code": status_code,
                    "duration_ms": int((time.perf_counter() - started) * 1000),
                    "cf_id": Headers(scope=scope).get("x-amz-cf-id"),
                },
            )
            request_id_var.reset(token)


class ApiKeyAuthMiddleware:
    """Verify Authorization: Bearer <API key>. /health is exempt."""

    def __init__(self, app: ASGIApp, api_key: str) -> None:
        self.app = app
        self._expected = api_key.encode()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "websocket":
            # WebSocket isn't offered. Reject it here so routes added later can't bypass authentication
            await send({"type": "websocket.close", "code": 1008})
            return
        if scope["type"] != "http" or scope.get("path") == HEALTH_PATH:
            # lifespan and /health are not authenticated
            await self.app(scope, receive, send)
            return

        authorization = Headers(scope=scope).get("authorization", "")
        # Accept only "Bearer <key>" (one space). Any extra whitespace or characters fail authentication
        scheme, _, token = authorization.partition(" ")
        if scheme.lower() == "bearer" and hmac.compare_digest(token.encode(), self._expected):
            await self.app(scope, receive, send)
            return

        logger.warning(
            "authentication failed",
            extra={
                "event": "auth_failed",
                "reason": "missing" if not authorization else "invalid",
                "path": scope.get("path"),
            },
        )
        response = JSONResponse(
            {"code": "unauthorized", "message": "Invalid or missing API key"},
            status_code=401,
            headers={"WWW-Authenticate": "Bearer"},
        )
        await response(scope, receive, send)


class ReadinessMiddleware:
    """Return 503 until data loading finishes. /health is exempt."""

    def __init__(self, app: ASGIApp, store: DataStore) -> None:
        self.app = app
        self._store = store

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope.get("path") == HEALTH_PATH or self._store.is_ready:
            await self.app(scope, receive, send)
            return
        response = JSONResponse({"code": "not_ready", "message": "Data is still loading"}, status_code=503)
        await response(scope, receive, send)
