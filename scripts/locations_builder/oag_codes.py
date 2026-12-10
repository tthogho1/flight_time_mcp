"""Extract the airports, cities and departure counts to include from the OAG data (B-01 steps 1-2).

Uses the same OagLoader as the server so the exclusion rules match.
"""

import tempfile
from dataclasses import dataclass
from pathlib import Path

from flight_time_mcp.data.oag import OagLoader
from flight_time_mcp.data.store import DataStore


@dataclass(frozen=True)
class OagAirport:
    airport_code: str
    city_code: str
    country: str
    departure_flight_count: int


def extract_oag_codes(oag_uri: str, aws_region: str) -> dict[str, OagAirport]:
    """Airport code -> city code, country, departures. If several pairs exist, use the most frequent."""
    store = DataStore()
    loader = OagLoader(aws_region)
    with tempfile.TemporaryDirectory(prefix="flight-time-mcp-b01-") as workdir, store.loading_cursor() as cur:
        codes = loader.extract_location_codes(cur, loader.fetch(oag_uri, Path(workdir)))

    airports: dict[str, OagAirport] = {}
    for row in codes.airport_city_pairs:  # ordered by airport_code, then most frequent first
        code = row["airport_code"]
        if code in airports:
            continue
        airports[code] = OagAirport(
            airport_code=code,
            city_code=row["city_code"],
            country=row["country"],
            departure_flight_count=codes.departure_counts.get(code, 0),
        )
    return airports
