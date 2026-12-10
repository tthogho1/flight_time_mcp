"""Convert DB rows to result models (detailed design 2-5)."""

from collections.abc import Mapping
from typing import Any

from flight_time_mcp.models import Flight

MINUTES_PER_DAY = 1440


def minutes_to_hhmm(minutes: int) -> str:
    """Convert minutes since midnight to HH:MM (e.g. 575 -> 09:35)."""
    if not 0 <= minutes < MINUTES_PER_DAY:
        raise ValueError(f"minutes out of range: {minutes}")
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def row_to_flight(row: Mapping[str, Any], prefix: str = "") -> Flight:
    """Convert a row with FLIGHT_COLUMNS to a Flight. prefix is for the connection SQL's l1_ / l2_ columns."""

    def col(name: str) -> Any:
        return row[f"{prefix}{name}"]

    return Flight(
        carrier=col("carrier"),
        flight_number=col("flight_number"),
        origin_airport=col("origin_airport"),
        origin_terminal=col("origin_terminal"),
        destination_airport=col("destination_airport"),
        destination_terminal=col("destination_terminal"),
        departure_time=minutes_to_hhmm(col("departure_minute")),
        arrival_time=minutes_to_hhmm(col("arrival_minute")),
        arrival_day_offset=col("arrival_day_offset"),
        duration_minutes=col("duration_minutes"),
        stops=col("stops"),
        via_airports=list(col("via_airports")),
        aircraft=col("aircraft"),
        distance_miles=col("distance_miles"),
        codeshares=list(col("codeshares")),
    )
