"""Flight list for a route (F-01) and flight time (F-02)."""

from flight_time_mcp import messages
from flight_time_mcp.data import sql
from flight_time_mcp.data.store import DataStore, fetch_dicts
from flight_time_mcp.models import AirportPairStat, FlightTimeResult, ResultStatus, SearchFlightsResult
from flight_time_mcp.services.locations import LocationResolver
from flight_time_mcp.services.mapping import row_to_flight
from flight_time_mcp.services.resolution import resolve_route


class FlightService:
    def __init__(self, store: DataStore, resolver: LocationResolver) -> None:
        self._store = store
        self._resolver = resolver

    def search_flights(
        self, origin: str, destination: str, include_stops: bool, carrier: str | None, limit: int
    ) -> SearchFlightsResult:
        route = resolve_route(self._resolver, origin, destination, self._store.data_date)
        if not route.is_resolved:
            return SearchFlightsResult(**route.unresolved_fields())

        params = {
            "origins": route.origin_airports,
            "destinations": route.destination_airports,
            "include_stops": include_stops,
            "carrier": carrier.upper() if carrier else None,
            "limit": limit,
        }
        with self._store.cursor() as cur:
            rows = fetch_dicts(cur, sql.SEARCH_FLIGHTS, params)
        return SearchFlightsResult(
            status=ResultStatus.OK,
            note=messages.N001_NO_NONSTOP if not rows and not include_stops else "",
            total_count=rows[0]["total_count"] if rows else 0,
            flights=[row_to_flight(r) for r in rows],
            **route.result_fields(),
        )

    def get_flight_time(self, origin: str, destination: str) -> FlightTimeResult:
        route = resolve_route(self._resolver, origin, destination, self._store.data_date)
        if not route.is_resolved:
            return FlightTimeResult(**route.unresolved_fields())

        params = {"origins": route.origin_airports, "destinations": route.destination_airports}
        with self._store.cursor() as cur:
            total = fetch_dicts(cur, sql.FLIGHT_TIME_TOTAL, params)[0]
            if not total["nonstop_flight_count"]:
                return FlightTimeResult(
                    status=ResultStatus.OK, note=messages.N001_NO_NONSTOP, **route.result_fields()
                )
            pairs = fetch_dicts(cur, sql.FLIGHT_TIME_BY_PAIR, params)
            fastest = fetch_dicts(cur, sql.FASTEST_FLIGHT, params)

        return FlightTimeResult(
            status=ResultStatus.OK,
            nonstop_flight_count=total["nonstop_flight_count"],
            min_duration_minutes=total["min_duration_minutes"],
            max_duration_minutes=total["max_duration_minutes"],
            median_duration_minutes=total["median_duration_minutes"],
            fastest_flight=row_to_flight(fastest[0]),
            by_airport_pair=[AirportPairStat(**p) for p in pairs],
            **route.result_fields(),
        )
