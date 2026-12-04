"""結合テストの共通ヘルパー（アプリの起動、MCP クライアント、ログ取得、サブプロセス）。

アプリはテストごとに create_app() で新しく作る（session_manager.run() は 1 インスタンスにつき 1 回）。
anyio のタスクグループを跨がないよう、lifespan・クライアントはすべてテスト本体の中で async with で扱う。
"""

import asyncio
import contextlib
import io
import json
import logging
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx2
import pytest
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from starlette.applications import Starlette

from flight_time_mcp.app import create_app
from flight_time_mcp.config import Settings
from flight_time_mcp.data import oag as oag_module
from flight_time_mcp.data.loader import DataLoader
from flight_time_mcp.data.oag import OagLoader
from flight_time_mcp.data.store import DataStore, StoreState
from flight_time_mcp.logging_setup import configure_logging
from tests.conftest import make_test_settings
from tests.fixtures.make_integration_fixtures import API_KEY

ROOT = Path(__file__).resolve().parent.parent.parent
SRC = ROOT / "src"

BASE_URL = "http://testserver"
MCP_HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
UUID4 = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
TIMESTAMP = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$")

_LIBRARY_LOGGERS = ("mcp", "botocore", "boto3", "s3transfer", "urllib3", "uvicorn", "httpx")


def tool_error_text(tool: str, message: str) -> str:
    """ToolError の content テキスト（SDK が先頭に付ける前置き込み。詳細設計 2-5）。"""
    return f"Error executing tool {tool}: {message}"


def settings_for(oag: Path | str, locations: Path | str, **overrides: Any) -> Settings:
    """環境変数に依存しない Settings（API キーは固定のテスト用の値）。"""
    values: dict[str, Any] = {
        "mcp_api_key": API_KEY,
        "oag_parquet_uri": str(oag),
        "locations_dir": Path(locations),
        "log_level": "INFO",
    }
    values.update(overrides)
    return make_test_settings(**values)


# ---------------------------------------------------------------------------
# ログの取得
# ---------------------------------------------------------------------------


class LogCapture:
    """configure_logging の出力先を StringIO にして、1 行 1 JSON のログを取り出す。"""

    def __init__(self) -> None:
        self._buffer = io.StringIO()
        self._saved: tuple[list[logging.Handler], int, dict[str, int]] | None = None

    def _save_state(self) -> None:
        if self._saved is None:
            root = logging.getLogger()
            self._saved = (
                list(root.handlers),
                root.level,
                {name: logging.getLogger(name).level for name in _LIBRARY_LOGGERS},
            )

    def configure(self, level: str = "INFO") -> LogCapture:
        self._save_state()
        with contextlib.redirect_stdout(self._buffer):
            configure_logging(level)
        return self

    @contextlib.contextmanager
    def redirect(self) -> Iterator[None]:
        """標準出力をこのバッファへ向ける（main() 内の configure_logging の出力先になる）。"""
        self._save_state()
        with contextlib.redirect_stdout(self._buffer):
            yield

    def restore(self) -> None:
        if self._saved is None:
            return
        handlers, level, library_levels = self._saved
        root = logging.getLogger()
        root.handlers[:] = handlers
        root.setLevel(level)
        for name, library_level in library_levels.items():
            logging.getLogger(name).setLevel(library_level)
        self._saved = None

    @property
    def text(self) -> str:
        return self._buffer.getvalue()

    def clear(self) -> None:
        self._buffer.seek(0)
        self._buffer.truncate(0)

    def lines(self) -> list[dict[str, Any]]:
        """全行を JSON として解析する（JSON でない行があればここで失敗する）。"""
        return [json.loads(line) for line in self.text.splitlines() if line.strip()]

    def events(self, event: str) -> list[dict[str, Any]]:
        return [line for line in self.lines() if line.get("event") == event]

    def levels(self) -> list[str]:
        return [line["level"] for line in self.lines()]


# ---------------------------------------------------------------------------
# 待機
# ---------------------------------------------------------------------------


async def wait_for(predicate: Callable[[], bool], *, timeout: float = 10.0, what: str = "condition") -> None:
    """0.05 秒間隔でポーリングする（固定 sleep は使わない）。"""
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError(f"timed out waiting for {what}")
        await asyncio.sleep(0.05)


async def wait_health(client: httpx2.AsyncClient, status: int = 200, *, timeout: float = 10.0) -> Any:
    """GET /health が status になるまでポーリングする（最大 timeout 秒）。"""
    deadline = time.monotonic() + timeout
    while True:
        response = await client.get("/health")
        if response.status_code == status:
            return response
        if time.monotonic() > deadline:
            raise AssertionError(f"/health did not reach {status} (last: {response.status_code})")
        await asyncio.sleep(0.05)


# ---------------------------------------------------------------------------
# アプリの起動（ASGI トランスポート）
# ---------------------------------------------------------------------------


@dataclass
class ToolResult:
    is_error: bool
    sc: dict[str, Any] | None
    text: str


@dataclass
class AppEnv:
    app: Starlette
    store: DataStore
    settings: Settings
    client: httpx2.AsyncClient  # 正しい API キー付き
    anon: httpx2.AsyncClient  # Authorization なし
    session: ClientSession | None = field(default=None)

    async def call(self, name: str, **arguments: Any) -> ToolResult:
        """MCP クライアント（ClientSession）で tools/call を実行する。"""
        assert self.session is not None, "use mcp_env() to get an MCP session"
        result = await self.session.call_tool(name, arguments)
        text = result.content[0].text if result.content else ""
        return ToolResult(is_error=bool(result.is_error), sc=result.structured_content, text=text)


@asynccontextmanager
async def running_app(
    settings: Settings,
    *,
    store: DataStore | None = None,
    loader: DataLoader | None = None,
    exit_on_load_failure: bool = False,
    wait: str = "ready",
) -> AsyncIterator[AppEnv]:
    """create_app で作ったアプリの lifespan を実行し、ASGI トランスポートのクライアントを渡す。

    wait: "ready"（/health が 200 になるまで）/ "settled"（READY か FAILED になるまで）/ "none"。
    """
    store = store or DataStore(memory_limit=settings.duckdb_memory_limit)
    app = create_app(settings, store=store, loader=loader, exit_on_load_failure=exit_on_load_failure)
    transport = httpx2.ASGITransport(app=app)
    auth = {"Authorization": f"Bearer {settings.mcp_api_key.get_secret_value()}"}
    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(transport=transport, base_url=BASE_URL, headers=auth) as client,
        httpx2.AsyncClient(transport=transport, base_url=BASE_URL) as anon,
    ):
        env = AppEnv(app=app, store=store, settings=settings, client=client, anon=anon)
        if wait == "ready":
            await wait_health(anon, 200)
        elif wait == "settled":
            await wait_for(lambda: store.snapshot().state is not StoreState.LOADING, what="store to settle")
        yield env


@asynccontextmanager
async def mcp_env(settings: Settings, **kwargs: Any) -> AsyncIterator[AppEnv]:
    """running_app に MCP クライアント（streamable_http_client ＋ ClientSession）を足したもの。"""
    async with (
        running_app(settings, **kwargs) as env,
        streamable_http_client(f"{BASE_URL}/mcp", http_client=env.client) as (read, write),
        ClientSession(read, write) as session,
    ):
        await session.initialize()
        env.session = session
        yield env


async def rpc(
    client: httpx2.AsyncClient,
    method: str,
    params: dict[str, Any] | None = None,
    *,
    rpc_id: int | None = 1,
    headers: dict[str, str] | None = None,
) -> httpx2.Response:
    """生の HTTP で JSON-RPC を POST /mcp に送る（rpc_id=None なら通知）。"""
    payload: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
    if params is not None:
        payload["params"] = params
    if rpc_id is not None:
        payload["id"] = rpc_id
    return await client.post("/mcp", json=payload, headers={**MCP_HEADERS, **(headers or {})})


async def raw_tool(
    client: httpx2.AsyncClient,
    name: str,
    arguments: dict[str, Any],
    *,
    headers: dict[str, str] | None = None,
) -> tuple[httpx2.Response, dict[str, Any]]:
    """生の HTTP で tools/call を送り、(応答, result) を返す。"""
    response = await rpc(client, "tools/call", {"name": name, "arguments": arguments}, headers=headers)
    assert response.status_code == 200, response.text
    return response, response.json()["result"]


# ---------------------------------------------------------------------------
# 読み込みの停止・S3 のスタブ
# ---------------------------------------------------------------------------


class BlockingOag(OagLoader):
    """fetch で threading.Event を待たせて、読み込み（LOADING）を意図的に止める。"""

    def __init__(self, aws_region: str, release: threading.Event) -> None:
        super().__init__(aws_region)
        self.release = release

    def fetch(self, uri: str, workdir: Path) -> Path:
        self.release.wait(timeout=30)
        return super().fetch(uri, workdir)


def blocking_loader(settings: Settings, release: threading.Event) -> DataLoader:
    return DataLoader(settings, oag=BlockingOag(settings.aws_region, release))


class FakeS3:
    """boto3.client("s3", ...) の代わり。download_file の呼び出しを記録し、error があればそれを投げる。"""

    def __init__(self, *, source: Path | None = None, error: Exception | None = None) -> None:
        self.source = source
        self.error = error
        self.client_calls: list[tuple[str, dict[str, Any]]] = []
        self.downloads: list[tuple[str, str]] = []

    def client(self, service: str, **kwargs: Any) -> FakeS3:
        self.client_calls.append((service, kwargs))
        return self

    def download_file(self, bucket: str, key: str, filename: str) -> None:
        self.downloads.append((bucket, key))
        if self.error is not None:
            raise self.error
        assert self.source is not None
        shutil.copy(self.source, filename)

    def install(self, monkeypatch: pytest.MonkeyPatch) -> FakeS3:
        monkeypatch.setattr(oag_module.boto3, "client", self.client)
        return self


# ---------------------------------------------------------------------------
# サブプロセス（python -m flight_time_mcp）
# ---------------------------------------------------------------------------

_PASS_ENV = ("PATH", "HOME", "LANG", "LC_ALL", "VIRTUAL_ENV", "TMPDIR", "SYSTEMROOT")


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def server_env(**overrides: str | None) -> dict[str, str]:
    """サブプロセス用の環境変数を明示的に組み立てる（実環境の MCP_API_KEY などは引き継がない）。"""
    env = {key: os.environ[key] for key in _PASS_ENV if key in os.environ}
    env["PYTHONPATH"] = os.pathsep.join([str(SRC), str(ROOT)])
    env["HOST"] = "127.0.0.1"
    for key, value in overrides.items():
        if value is None:
            env.pop(key, None)
        else:
            env[key] = value
    return env


class ServerProcess:
    """python -m flight_time_mcp。標準出力・標準エラーはファイルへ（読み取り待ちで詰まらないように）。"""

    def __init__(self, env: dict[str, str], directory: Path) -> None:
        self.out_path = directory / "stdout.log"
        self.err_path = directory / "stderr.log"
        self._out = self.out_path.open("wb")
        self._err = self.err_path.open("wb")
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "flight_time_mcp"],
            env=env,
            cwd=ROOT,
            stdout=self._out,
            stderr=self._err,
        )

    def __enter__(self) -> ServerProcess:
        return self

    def __exit__(self, *_exc: object) -> None:
        if self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait(timeout=10)
        self._out.close()
        self._err.close()

    @property
    def stdout(self) -> str:
        return self.out_path.read_text(encoding="utf-8")

    @property
    def stderr(self) -> str:
        return self.err_path.read_text(encoding="utf-8")

    def stdout_lines(self) -> list[dict[str, Any]]:
        return [json.loads(line) for line in self.stdout.splitlines() if line.strip()]

    def wait_ready(self, port: int, *, timeout: float = 60.0) -> None:
        """/health が 200 になるまで待つ。プロセスが先に終了したら失敗にする。"""
        deadline = time.monotonic() + timeout
        with httpx2.Client(base_url=f"http://127.0.0.1:{port}", timeout=2.0) as client:
            while time.monotonic() < deadline:
                if self.proc.poll() is not None:
                    raise AssertionError(f"server exited early: {self.proc.returncode}\n{self.stderr}")
                with contextlib.suppress(httpx2.HTTPError):
                    if client.get("/health").status_code == 200:
                        return
                time.sleep(0.1)
        raise AssertionError("server did not become ready in time")

    def terminate(self, *, timeout: float = 10.0) -> int:
        self.proc.terminate()
        return self.proc.wait(timeout=timeout)


def port_is_listening(port: int) -> bool:
    with socket.socket() as sock:
        sock.settimeout(1.0)
        return sock.connect_ex(("127.0.0.1", port)) == 0
