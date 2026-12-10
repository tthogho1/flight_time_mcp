"""One-stop connection search (O-01, basic design 3-3, detailed design 1-7, 4-4 SQL-C01)."""

from typing import Any

from flight_time_mcp import messages
from flight_time_mcp.data import sql
from flight_time_mcp.data.store import DataStore, fetch_dicts, fetch_scalar
from flight_time_mcp.errors import InvalidArgumentError
from flight_time_mcp.models import FindConnectionsResult, ResultStatus, Route
from flight_time_mcp.services.locations import LocationResolver
from flight_time_mcp.services.mapping import row_to_flight
from flight_time_mcp.services.resolution import resolve_route


class ConnectionService:
    def __init__(self, store: DataStore, resolver: LocationResolver) -> None:
        self._store = store
        self._resolver = resolver

    def find_connections(
        self,
        origin: str,
        destination: str,
        min_connection_minutes: int,
        max_connection_minutes: int,
        limit: int,
    ) -> FindConnectionsResult:
        if min_connection_minutes > max_connection_minutes:
            raise InvalidArgumentError(
                messages.E002_CONNECTION_RANGE.format(min=min_connection_minutes, max=max_connection_minutes)
            )

        route = resolve_route(self._resolver, origin, destination, self._store.data_date)
        if not route.is_resolved:
            return FindConnectionsResult(**route.unresolved_fields())

        overlap = sorted(set(route.origin_airports) & set(route.destination_airports))
        if overlap:
            raise InvalidArgumentError(messages.E004_OVERLAPPING.format(airports=", ".join(overlap)))

        route_params = {"origins": route.origin_airports, "destinations": route.destination_airports}
        search_params = {
            **route_params,
            "min_connection": min_connection_minutes,
            "max_connection": max_connection_minutes,
            "limit": limit,
        }
        with self._store.cursor() as cur:
            rows = fetch_dicts(cur, sql.FIND_CONNECTIONS, search_params)
            nonstop_count = fetch_scalar(cur, sql.FLIGHT_TIME_TOTAL, route_params)

        if nonstop_count:
            note = messages.N002_NONSTOP_EXISTS
        elif not rows:
            note = messages.N003_NO_CONNECTIONS.format(min=min_connection_minutes, max=max_connection_minutes)
        else:
            note = ""
        return FindConnectionsResult(
            status=ResultStatus.OK,
            note=note,
            total_count=rows[0]["total_count"] if rows else 0,
            routes=[_to_route(r) for r in rows],
            **route.result_fields(),
        )


def _to_route(row: dict[str, Any]) -> Route:
    first = row_to_flight(row, prefix="l1_")
    second = row_to_flight(row, prefix="l2_")
    return Route(
        first_leg=first,
        second_leg=second,
        connection_airport=first.destination_airport,
        connection_minutes=row["connection_minutes"],
        total_duration_minutes=row["total_duration_minutes"],
        departure_time=first.departure_time,
        arrival_time=second.arrival_time,
        arrival_day_offset=row["route_day_offset"],
    )
