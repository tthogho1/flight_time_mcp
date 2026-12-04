"""Starlette アプリの組み立て（基本設計 3-2、詳細設計 1-1・2-5）。"""

import asyncio
import contextlib
import logging
import os
import signal
from collections.abc import AsyncIterator

import anyio.to_thread
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Mount, Route

from flight_time_mcp.config import Settings
from flight_time_mcp.data.loader import DataLoader
from flight_time_mcp.data.store import DataStore
from flight_time_mcp.health import make_health_endpoint
from flight_time_mcp.middleware import (
    HEALTH_PATH,
    ApiKeyAuthMiddleware,
    ReadinessMiddleware,
    RequestContextMiddleware,
)
from flight_time_mcp.server import ToolRuntime, build_mcp
from flight_time_mcp.services.connections import ConnectionService
from flight_time_mcp.services.flights import FlightService
from flight_time_mcp.services.locations import LocationResolver

logger = logging.getLogger(__name__)

MCP_PATH = "/mcp"


async def _method_not_allowed(_request: Request) -> Response:
    return JSONResponse(
        {"code": "method_not_allowed", "message": "Use POST for MCP requests"},
        status_code=405,
        headers={"Allow": "POST"},
    )


def create_app(
    settings: Settings,
    *,
    store: DataStore | None = None,
    loader: DataLoader | None = None,
    exit_on_load_failure: bool = True,
) -> Starlette:
    """アプリを作る。store・loader はテストで差し替えられるようにしている。"""
    store = store or DataStore(memory_limit=settings.duckdb_memory_limit)
    loader = loader or DataLoader(settings)

    resolver = LocationResolver(store)
    runtime = ToolRuntime(
        store=store,
        resolver=resolver,
        flight_service=FlightService(store, resolver),
        connection_service=ConnectionService(store, resolver),
    )
    mcp = build_mcp(runtime)
    mcp_app = mcp.streamable_http_app(
        streamable_http_path=MCP_PATH,
        stateless_http=True,
        json_response=True,
        # Host ヘッダーの検証を外す（基本設計 3-2）。CloudFront・ALB 経由では Host が ALB のドメインになり、
        # 有効のままだと全リクエストが 421 になる。認証は API キーで行う
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )

    async def load_data() -> None:
        try:
            # 読み込み中にシャットダウンされたら、スレッドの終了を待たずに抜ける（スレッドは止められないため、
            # 読み込みは裏で最後まで走るが、プロセスの終了を妨げない）
            await anyio.to_thread.run_sync(loader.run, store, abandon_on_cancel=True)
        except Exception:
            store.mark_failed()
            logger.critical(
                "failed to load data; shutting down",
                exc_info=True,
                extra={"event": "data_load_failed", "error_code": "data_load_failed"},
            )
            if exit_on_load_failure:
                # uvicorn を正常に止めて ECS にタスクを入れ替えさせる
                os.kill(os.getpid(), signal.SIGTERM)

    @contextlib.asynccontextmanager
    async def lifespan(_app: Starlette) -> AsyncIterator[None]:
        async with mcp.session_manager.run():  # 1 インスタンスにつき 1 回しか呼べない
            task = asyncio.create_task(load_data())
            try:
                yield
            finally:
                task.cancel()

    return Starlette(
        routes=[
            Route(HEALTH_PATH, make_health_endpoint(store), methods=["GET"]),
            # GET /mcp（サーバーからの SSE ストリーム）は提供しない（OpenAPI）。MCP SDK はステートレス・
            # JSON 応答モードでも GET でストリームを開いたままにするため、ここで先に 405 を返す
            Route(MCP_PATH, _method_not_allowed, methods=["GET"]),
            Mount("/", app=mcp_app),
        ],
        middleware=[
            Middleware(RequestContextMiddleware),
            Middleware(ApiKeyAuthMiddleware, api_key=settings.mcp_api_key.get_secret_value()),
            Middleware(ReadinessMiddleware, store=store),
        ],
        lifespan=lifespan,
    )
