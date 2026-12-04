"""middleware の仕様書 2 のヘルパー（ASGI の scope・呼び出し・内側のアプリ）。"""

import asyncio
import json
from collections.abc import Iterable
from typing import Any

from flight_time_mcp.logging_setup import request_id_var

KEY = "k" * 32


def _headers(headers: Iterable[tuple[str, str]] | None) -> list[tuple[bytes, bytes]]:
    # ASGI サーバーと同じく、名前は小文字のバイト列、値は UTF-8 のバイト列で渡す
    return [(k.lower().encode("latin-1"), v.encode("utf-8")) for k, v in (headers or [])]


def http_scope(
    method: str = "POST", path: str = "/mcp", headers: Iterable[tuple[str, str]] | None = None
) -> dict[str, Any]:
    return {"type": "http", "method": method, "path": path, "headers": _headers(headers)}


def websocket_scope(path: str = "/x", headers: Iterable[tuple[str, str]] | None = None) -> dict[str, Any]:
    return {"type": "websocket", "path": path, "headers": _headers(headers)}


def lifespan_scope() -> dict[str, Any]:
    return {"type": "lifespan"}


async def call_asgi(app, scope: dict[str, Any], body: bytes = b"") -> list[dict[str, Any]]:
    """app を呼び、send されたメッセージのリストを返す。"""
    messages: list[dict[str, Any]] = []
    events = {
        "http": [{"type": "http.request", "body": body, "more_body": False}],
        "websocket": [{"type": "websocket.connect"}],
        "lifespan": [{"type": "lifespan.startup"}],
    }[scope["type"]]
    queue = list(events)

    async def receive() -> dict[str, Any]:
        if queue:
            return queue.pop(0)
        return {"type": "http.disconnect"}

    async def send(message: dict[str, Any]) -> None:
        messages.append(message)

    await app(scope, receive, send)
    return messages


def status_of(messages: list[dict[str, Any]]) -> int:
    return next(m["status"] for m in messages if m["type"] == "http.response.start")


def headers_of(messages: list[dict[str, Any]]) -> list[tuple[str, str]]:
    start = next(m for m in messages if m["type"] == "http.response.start")
    return [(k.decode("latin-1").lower(), v.decode("latin-1")) for k, v in start["headers"]]


def header_values(messages: list[dict[str, Any]], name: str) -> list[str]:
    return [v for k, v in headers_of(messages) if k == name.lower()]


def body_of(messages: list[dict[str, Any]]) -> bytes:
    return b"".join(m.get("body", b"") for m in messages if m["type"] == "http.response.body")


def json_body(messages: list[dict[str, Any]]) -> Any:
    return json.loads(body_of(messages))


class Inner:
    """内側のダミー ASGI アプリ。呼び出しとそのときの request_id_var を記録する。"""

    def __init__(
        self,
        status: int = 200,
        headers: list[tuple[str, str]] | None = None,
        raises: bool = False,
        delay: float = 0.0,
    ) -> None:
        self.status = status
        self.headers = headers or []
        self.raises = raises
        self.delay = delay
        self.calls: list[tuple[str, str | None]] = []
        self.late_request_ids: list[str | None] = []

    @property
    def call_count(self) -> int:
        return len(self.calls)

    async def __call__(self, scope, receive, send) -> None:
        self.calls.append((scope["type"], request_id_var.get()))
        if self.raises:
            raise RuntimeError("boom")
        if scope["type"] != "http":
            return
        if self.delay:
            await asyncio.sleep(self.delay)
        self.late_request_ids.append(request_id_var.get())
        await send(
            {
                "type": "http.response.start",
                "status": self.status,
                "headers": [(k.lower().encode(), v.encode()) for k, v in self.headers],
            }
        )
        await send({"type": "http.response.body", "body": b"ok"})
