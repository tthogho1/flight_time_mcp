"""server-tool-runtime の仕様書 2 のヘルパー（最小の結果モデル）。"""

from datetime import date

from flight_time_mcp.models import (
    FindConnectionsResult,
    Flight,
    FlightTimeResult,
    LocationCandidate,
    LocationType,
    MatchType,
    ResolvedLocation,
    ResultStatus,
    Route,
    SearchFlightsResult,
    SearchLocationsResult,
)

DATA_DATE = date(2023, 1, 5)

ARGS = {"origin": "東京", "destination": "LHR", "include_stops": False, "carrier": None, "limit": 50}


def make_flight() -> Flight:
    return Flight(
        carrier="JL",
        flight_number="JL43",
        origin_airport="HND",
        origin_terminal="3",
        destination_airport="LHR",
        destination_terminal="2",
        departure_time="22:25",
        arrival_time="03:55",
        arrival_day_offset=1,
        duration_minutes=870,
        stops=0,
        via_airports=[],
        aircraft="789",
        distance_miles=5959,
        codeshares=[],
    )


def loc(input: str) -> ResolvedLocation:
    return ResolvedLocation(input=input)


def search_result(n: int, total: int, status: ResultStatus = ResultStatus.OK) -> SearchFlightsResult:
    return SearchFlightsResult(
        status=status,
        data_date=DATA_DATE,
        origin=loc("TYO"),
        destination=loc("LON"),
        total_count=total,
        flights=[make_flight()] * n,
    )


def time_result(n: int) -> FlightTimeResult:
    return FlightTimeResult(
        status=ResultStatus.OK,
        data_date=DATA_DATE,
        origin=loc("TYO"),
        destination=loc("LON"),
        nonstop_flight_count=n,
    )


def make_candidate() -> LocationCandidate:
    return LocationCandidate(
        type=LocationType.CITY,
        code="TYO",
        city_code="TYO",
        name_en="Tokyo",
        name_ja="東京",
        country="JP",
        airports=["HND", "NRT"],
        departure_flight_count=160,
        match=MatchType.EXACT,
    )


def locations_result(n: int) -> SearchLocationsResult:
    return SearchLocationsResult(
        status=ResultStatus.OK, data_date=DATA_DATE, candidates=[make_candidate()] * n
    )


def make_route() -> Route:
    flight = make_flight()
    return Route(
        first_leg=flight,
        second_leg=flight,
        connection_airport="SIN",
        connection_minutes=90,
        total_duration_minutes=970,
        departure_time="10:00",
        arrival_time="03:30",
        arrival_day_offset=1,
    )


def connections_result(n: int, total: int) -> FindConnectionsResult:
    return FindConnectionsResult(
        status=ResultStatus.OK,
        data_date=DATA_DATE,
        origin=loc("HND"),
        destination=loc("SYD"),
        total_count=total,
        routes=[make_route()] * n,
    )
