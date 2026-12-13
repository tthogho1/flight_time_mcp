"""総合テストの共通ヘルパー（実サーバーへの接続・ログの読み取り・結果の取り出し）。

実データのサーバーは python -m flight_time_mcp のサブプロセスとして 1 回だけ起動し（conftest.py の
real_server）、各テストは本物の HTTP + MCP クライアントで接続する。
"""

import asyncio
import json
import os
import secrets
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

import httpx2
import pytest
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from tests.integration.helpers import ServerProcess, ToolResult, free_port, server_env

AWS_ENV = {key: value for key, value in os.environ.items() if key.startswith("AWS_")}
# 実データの場所（必須の設定で、リポジトリには書かない）。-m aws で実行するときに設定する
REAL_OAG_URI = os.environ.get("OAG_PARQUET_URI", "")

DATA_DATE = "2023-01-05"
FLIGHT_ROWS = 46444

FLIGHT_FIELDS = {
    "carrier",
    "flight_number",
    "origin_airport",
    "origin_terminal",
    "destination_airport",
    "destination_terminal",
    "departure_time",
    "arrival_time",
    "arrival_day_offset",
    "duration_minutes",
    "stops",
    "via_airports",
    "aircraft",
    "distance_miles",
    "codeshares",
}
CANDIDATE_FIELDS = {
    "type",
    "code",
    "city_code",
    "name_en",
    "name_ja",
    "country",
    "airports",
    "departure_flight_count",
    "match",
}
TIME_PATTERN = r"^([01]\d|2[0-3]):[0-5]\d$"


@dataclass
class RealServer:
    """起動済みの実サーバー（実データ）。"""

    port: int
    api_key: str
    process: ServerProcess
    startup_seconds: float = 0.0

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    @property
    def mcp_url(self) -> str:
        return f"{self.base_url}/mcp"

    @property
    def auth(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.api_key}"}

    @property
    def wrong_key(self) -> str:
        """正しいキーと 1 文字だけ違うキー。"""
        last = "A" if self.api_key[-1] != "A" else "B"
        return self.api_key[:-1] + last

    def log_lines(self) -> list[dict[str, Any]]:
        return self.process.stdout_lines()

    def events(self, event: str) -> list[dict[str, Any]]:
        return [line for line in self.log_lines() if line.get("event") == event]

    def http(self, *, authorized: bool = True, timeout: float = 30.0) -> httpx2.AsyncClient:
        """base_url 付きの HTTP クライアント（authorized=False なら Authorization なし）。"""
        return httpx2.AsyncClient(
            base_url=self.base_url, headers=self.auth if authorized else {}, timeout=timeout
        )


def start_real_server(directory, extra_env: dict[str, str | None] | None = None) -> tuple[RealServer, float]:
    """実データ設定のサーバーを起動する（ポートは空きポート、API キーはここで生成する）。

    /health が 200 になるのを待たずに戻る。戻り値の 2 つ目は起動時刻（time.monotonic）。
    """
    extra_env = extra_env or {}
    if not REAL_OAG_URI and "OAG_PARQUET_URI" not in extra_env:
        pytest.skip("set OAG_PARQUET_URI to the real OAG data (s3://<bucket>/<key>) to run the -m aws tests")
    api_key = secrets.token_urlsafe(36)  # 48 文字
    port = free_port()
    overrides: dict[str, str | None] = {
        **AWS_ENV,
        "OAG_PARQUET_URI": REAL_OAG_URI,
        "MCP_API_KEY": api_key,
        "PORT": str(port),
    }
    overrides.update(extra_env)
    started = time.monotonic()
    process = ServerProcess(server_env(**overrides), directory)
    return RealServer(port=port, api_key=api_key, process=process, startup_seconds=0.0), started


class Client:
    """MCP クライアントセッションの薄いラッパー。"""

    def __init__(self, session: ClientSession) -> None:
        self.session = session

    async def call(self, name: str, **arguments: Any) -> ToolResult:
        result = await self.session.call_tool(name, arguments)
        text = result.content[0].text if result.content else ""
        return ToolResult(is_error=bool(result.is_error), sc=result.structured_content, text=text)

    async def ok(self, name: str, **arguments: Any) -> dict[str, Any]:
        """エラーでない呼び出しの structuredContent を返す（エラーなら失敗にする）。"""
        result = await self.call(name, **arguments)
        assert not result.is_error, result.text
        assert result.sc is not None
        return result.sc

    async def error(self, name: str, **arguments: Any) -> str:
        """isError の呼び出しの本文を返す（エラーでなければ失敗にする）。"""
        result = await self.call(name, **arguments)
        assert result.is_error, f"expected isError for {arguments}: {result.sc}"
        assert result.sc is None or (not result.sc.get("flights") and not result.sc.get("routes"))
        return result.text

    async def list_tools(self):
        return (await self.session.list_tools()).tools


@asynccontextmanager
async def mcp_session(server: RealServer, *, headers: dict[str, str] | None = None) -> AsyncIterator[Client]:
    """正しい API キーで MCP クライアントを接続する（async with の中でだけ使う）。"""
    async with (
        httpx2.AsyncClient(headers=headers or server.auth, timeout=60.0) as http,
        streamable_http_client(server.mcp_url, http_client=http) as (read, write),
        ClientSession(read, write) as session,
    ):
        await session.initialize()
        yield Client(session)


async def wait_until(
    predicate: Callable[[], bool], *, timeout: float = 10.0, what: str = "condition"
) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError(f"timed out waiting for {what}")
        await asyncio.sleep(0.05)


def flight_numbers(sc: dict[str, Any]) -> list[str]:
    return [f["flight_number"] for f in sc["flights"]]


def candidate_codes(candidates: list[dict[str, Any]]) -> set[str]:
    return {c["code"] for c in candidates}


def json_text_equals_structured(text: str, sc: dict[str, Any]) -> bool:
    return json.loads(text) == sc
