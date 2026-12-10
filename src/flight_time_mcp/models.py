"""Tool result models and enums (basic design 3-3, detailed design 2-2, 5-2)."""

from datetime import date
from enum import StrEnum

from pydantic import BaseModel, Field


class ResultStatus(StrEnum):
    OK = "ok"
    LOCATION_NOT_FOUND = "location_not_found"
    AMBIGUOUS_LOCATION = "ambiguous_location"


class LocationType(StrEnum):
    AIRPORT = "airport"
    CITY = "city"


class MatchType(StrEnum):
    CODE = "code"
    EXACT = "exact"
    PREFIX = "prefix"
    PARTIAL = "partial"

    @property
    def rank(self) -> int:
        return _MATCH_RANK[self]


_MATCH_RANK = {MatchType.CODE: 1, MatchType.EXACT: 2, MatchType.PREFIX: 3, MatchType.PARTIAL: 4}


class Flight(BaseModel):
    carrier: str = Field(description="Operating carrier IATA code")
    flight_number: str = Field(description="Carrier code + flight number + suffix, e.g. JL43")
    origin_airport: str
    origin_terminal: str | None
    destination_airport: str
    destination_terminal: str | None
    departure_time: str = Field(description="Local time at origin, HH:MM")
    arrival_time: str = Field(description="Local time at destination, HH:MM")
    arrival_day_offset: int = Field(description="Arrival day relative to departure day (-1..2)")
    duration_minutes: int = Field(description="Scheduled elapsed time in minutes (includes stops)")
    stops: int
    via_airports: list[str]
    aircraft: str = Field(description="Aircraft IATA type code")
    distance_miles: int | None
    codeshares: list[str] = Field(description="Marketing codeshare flight numbers")


class LocationCandidate(BaseModel):
    type: LocationType
    code: str
    city_code: str
    name_en: str | None
    name_ja: str | None
    country: str
    airports: list[str]
    departure_flight_count: int
    match: MatchType


class ResolvedLocation(BaseModel):
    input: str
    type: LocationType | None = None
    code: str | None = None
    name_en: str | None = None
    name_ja: str | None = None
    airports: list[str] = Field(default_factory=list)
    candidates: list[LocationCandidate] = Field(default_factory=list)


class AirportPairStat(BaseModel):
    origin_airport: str
    destination_airport: str
    nonstop_flight_count: int
    min_duration_minutes: int
    max_duration_minutes: int
    median_duration_minutes: int


class Route(BaseModel):
    first_leg: Flight
    second_leg: Flight
    connection_airport: str
    connection_minutes: int
    total_duration_minutes: int
    departure_time: str
    arrival_time: str
    arrival_day_offset: int


class ResultBase(BaseModel):
    status: ResultStatus
    data_date: date = Field(description="Date of the single-day schedule snapshot")
    note: str = ""

    def result_count(self) -> int:
        """Number of results to log. Overridden by result models that hold a list."""
        return 0


class RouteResultBase(ResultBase):
    origin: ResolvedLocation
    destination: ResolvedLocation


class SearchFlightsResult(RouteResultBase):
    total_count: int = 0
    flights: list[Flight] = Field(default_factory=list)

    def result_count(self) -> int:
        return len(self.flights)


class FlightTimeResult(RouteResultBase):
    nonstop_flight_count: int = 0
    min_duration_minutes: int | None = None
    max_duration_minutes: int | None = None
    median_duration_minutes: int | None = None
    fastest_flight: Flight | None = None
    by_airport_pair: list[AirportPairStat] = Field(default_factory=list)

    def result_count(self) -> int:
        return self.nonstop_flight_count


class SearchLocationsResult(ResultBase):
    candidates: list[LocationCandidate] = Field(default_factory=list)

    def result_count(self) -> int:
        return len(self.candidates)


class FindConnectionsResult(RouteResultBase):
    total_count: int = 0
    routes: list[Route] = Field(default_factory=list)

    def result_count(self) -> int:
        return len(self.routes)


class Resolution(BaseModel):
    """Location resolution result (internal; not included in tool output)."""

    status: ResultStatus
    location: ResolvedLocation
