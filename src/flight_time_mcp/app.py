"""Assemble the Starlette app (basic design 3-2, detailed design 1-1, 2-5)."""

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
    """Create the app. store and loader can be swapped out in tests."""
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
        # Disable Host header validation (basic design 3-2). Behind CloudFront/ALB the Host is the ALB domain,
        # so leaving it on would make every request 421. Authentication is done by API key
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )

    async def load_data() -> None:
        try:
            # If shut down while loading, exit without waiting for the thread (threads can't be stopped,
            # so loading runs on in the background, but it doesn't block process exit)
            await anyio.to_thread.run_sync(loader.run, store, abandon_on_cancel=True)
        except Exception:
            store.mark_failed()
            logger.critical(
                "failed to load data; shutting down",
                exc_info=True,
                extra={"event": "data_load_failed", "error_code": "data_load_failed"},
            )
            if exit_on_load_failure:
                # Stop uvicorn cleanly so ECS replaces the task
                os.kill(os.getpid(), signal.SIGTERM)

    @contextlib.asynccontextmanager
    async def lifespan(_app: Starlette) -> AsyncIterator[None]:
        async with mcp.session_manager.run():  # can only be called once per instance
            task = asyncio.create_task(load_data())
            try:
                yield
            finally:
                task.cancel()

    return Starlette(
        routes=[
            Route(HEALTH_PATH, make_health_endpoint(store), methods=["GET"]),
            # GET /mcp (server-sent SSE stream) is not offered (see OpenAPI). The MCP SDK keeps a GET stream
            # open even in stateless JSON mode, so return 405 here first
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
