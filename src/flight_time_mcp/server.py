"""MCP tool definitions (basic design 3-2, 3-3, detailed design 2-5).

Tool functions only declare the input schema and call ToolRuntime.call (business logic lives in services/).
Each tool packs its arguments into one dict (args) used for both logging and the service call.
So service method parameter names must match the tool parameter names.
"""

import logging
import time
from collections.abc import Callable
from typing import Annotated, Any

import anyio.to_thread
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from flight_time_mcp import messages
from flight_time_mcp.data.store import DataStore
from flight_time_mcp.errors import DataNotReadyError, InvalidArgumentError
from flight_time_mcp.logging_setup import request_id_var
from flight_time_mcp.models import (
    FindConnectionsResult,
    FlightTimeResult,
    ResultBase,
    SearchFlightsResult,
    SearchLocationsResult,
)
from flight_time_mcp.services.connections import ConnectionService
from flight_time_mcp.services.flights import FlightService
from flight_time_mcp.services.locations import LocationResolver

logger = logging.getLogger(__name__)

SEARCH_FLIGHTS = "search_flights"
GET_FLIGHT_TIME = "get_flight_time"
SEARCH_LOCATIONS = "search_locations"
FIND_CONNECTIONS = "find_connections"

# Log tool_call at WARNING when it takes longer than this (requirement 5-2-2)
SLOW_THRESHOLD_MS = {
    SEARCH_FLIGHTS: 1000,
    GET_FLIGHT_TIME: 1000,
    SEARCH_LOCATIONS: 1000,
    FIND_CONNECTIONS: 3000,
}

_COMMON = (
    " Schedule data is a single-day snapshot (2023-01-05 by default; see data_date in the result), "
    "so dates cannot be specified. Times are local times at each airport. "
    "Locations can be IATA airport codes (HND), IATA city codes (TYO, covers all airports in the city), "
    "or names in English or Japanese (Tokyo, 東京, 羽田, Heathrow). "
    "If status is 'ambiguous_location', retry with one of the candidate codes; "
    "if 'location_not_found', use search_locations."
)

INSTRUCTIONS = (
    "Flight schedule lookup based on a single-day OAG schedule snapshot. "
    "Use search_flights to list flights on a route, get_flight_time for nonstop flight durations, "
    "find_connections when there is no nonstop flight, and search_locations to look up airport/city codes."
)

DESCRIPTIONS = {
    SEARCH_FLIGHTS: (
        "List flights between two locations (operating flights only; codeshare duplicates, trains, buses "
        "and cargo are excluded). By default only nonstop flights are returned; set include_stops=true to "
        "include same-flight-number flights with intermediate stops. If there are no nonstop flights, "
        "use find_connections." + _COMMON
    ),
    GET_FLIGHT_TIME: (
        "Get nonstop flight duration statistics (min / max / median minutes), the fastest flight and a "
        "per-airport-pair breakdown between two locations. If there are no nonstop flights, "
        "use find_connections." + _COMMON
    ),
    SEARCH_LOCATIONS: (
        "Look up airports and cities by IATA code or by name (English or Japanese). Returns candidates "
        "with their codes, names and the airports that belong to each city."
        " Schedule data is a single-day snapshot (2023-01-05 by default; see data_date in the result), "
        "so dates cannot be specified. Use the returned codes as origin/destination in the other tools."
    ),
    FIND_CONNECTIONS: (
        "Find one-stop itineraries (two nonstop flights with a connection at an intermediate airport), "
        "sorted by total travel time. The schedule is treated as repeating daily, so a connection may "
        "continue on the next day." + _COMMON
    ),
}

Location = Annotated[
    str,
    Field(min_length=1, max_length=100, description="Airport code, city code, or place name (EN/JA)"),
]


class ToolRuntime:
    """Shared tool-call handling (thread execution, timing, logging, exception mapping)."""

    def __init__(
        self,
        store: DataStore,
        resolver: LocationResolver,
        flight_service: FlightService,
        connection_service: ConnectionService,
    ) -> None:
        self.store = store
        self.resolver = resolver
        self.flight_service = flight_service
        self.connection_service = connection_service

    async def call[R: ResultBase](self, tool: str, args: dict[str, Any], fn: Callable[..., R]) -> R:
        """Run fn(**args) in a thread. args is also logged as-is."""
        started = time.perf_counter()
        try:
            # Keep DuckDB work off the event loop. contextvars (request_id) carry over
            result = await anyio.to_thread.run_sync(lambda: fn(**args))
        except InvalidArgumentError as e:
            self._log(tool, args, started, status="invalid_argument", message=str(e))
            raise ToolError(str(e)) from e
        except DataNotReadyError as e:
            self._log(tool, args, started, status="not_ready", level=logging.WARNING)
            raise ToolError(messages.E003_NOT_READY) from e
        except Exception as e:
            logger.exception(
                "unexpected error in tool",
                extra={
                    "event": "tool_error",
                    "tool": tool,
                    "arguments": args,
                    "error_code": "internal_error",
                },
            )
            raise ToolError(messages.E999_INTERNAL.format(request_id=request_id_var.get())) from e
        self._log(tool, args, started, status=result.status.value, result_count=result.result_count())
        return result

    @staticmethod
    def _log(
        tool: str,
        args: dict[str, Any],
        started: float,
        *,
        status: str,
        result_count: int = 0,
        message: str | None = None,
        level: int = logging.INFO,
    ) -> None:
        duration_ms = int((time.perf_counter() - started) * 1000)
        slow = duration_ms > SLOW_THRESHOLD_MS.get(tool, 1000)
        extra = {
            "event": "tool_call",
            "tool": tool,
            "arguments": args,
            "status": status,
            "result_count": result_count,
            "duration_ms": duration_ms,
            "slow": slow,
        }
        if message:
            extra["detail"] = message
        logger.log(logging.WARNING if slow else level, "tool call completed", extra=extra)


def build_mcp(runtime: ToolRuntime) -> MCPServer:
    mcp = MCPServer("flight-time-mcp", instructions=INSTRUCTIONS)

    @mcp.tool(name=SEARCH_FLIGHTS, description=DESCRIPTIONS[SEARCH_FLIGHTS])
    async def search_flights(
        origin: Location,
        destination: Location,
        include_stops: Annotated[
            bool, Field(description="Include flights with intermediate stops (same flight number)")
        ] = False,
        carrier: Annotated[
            str | None, Field(pattern=r"^[A-Za-z0-9]{2}$", description="Filter by carrier IATA code, e.g. JL")
        ] = None,
        limit: Annotated[int, Field(ge=1, le=200, description="Maximum number of flights")] = 50,
    ) -> SearchFlightsResult:
        args = {
            "origin": origin,
            "destination": destination,
            "include_stops": include_stops,
            "carrier": carrier,
            "limit": limit,
        }
        return await runtime.call(SEARCH_FLIGHTS, args, runtime.flight_service.search_flights)

    @mcp.tool(name=GET_FLIGHT_TIME, description=DESCRIPTIONS[GET_FLIGHT_TIME])
    async def get_flight_time(origin: Location, destination: Location) -> FlightTimeResult:
        args = {"origin": origin, "destination": destination}
        return await runtime.call(GET_FLIGHT_TIME, args, runtime.flight_service.get_flight_time)

    @mcp.tool(name=SEARCH_LOCATIONS, description=DESCRIPTIONS[SEARCH_LOCATIONS])
    async def search_locations(
        query: Annotated[
            str, Field(min_length=1, max_length=100, description="IATA code or place name (EN/JA)")
        ],
        limit: Annotated[int, Field(ge=1, le=50, description="Maximum number of candidates")] = 10,
    ) -> SearchLocationsResult:
        args = {"query": query, "limit": limit}
        return await runtime.call(SEARCH_LOCATIONS, args, runtime.resolver.search_locations)

    @mcp.tool(name=FIND_CONNECTIONS, description=DESCRIPTIONS[FIND_CONNECTIONS])
    async def find_connections(
        origin: Location,
        destination: Location,
        min_connection_minutes: Annotated[
            int, Field(ge=0, le=1440, description="Minimum connection time in minutes")
        ] = 60,
        max_connection_minutes: Annotated[
            int, Field(ge=0, le=1440, description="Maximum connection time in minutes")
        ] = 360,
        limit: Annotated[int, Field(ge=1, le=50, description="Maximum number of routes")] = 10,
    ) -> FindConnectionsResult:
        args = {
            "origin": origin,
            "destination": destination,
            "min_connection_minutes": min_connection_minutes,
            "max_connection_minutes": max_connection_minutes,
            "limit": limit,
        }
        return await runtime.call(FIND_CONNECTIONS, args, runtime.connection_service.find_connections)

    return mcp
