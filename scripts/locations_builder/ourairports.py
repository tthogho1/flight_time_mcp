"""OurAirports airport data (public domain, detailed design 6-5)."""

import csv
import io
from dataclasses import dataclass

from locations_builder.http import new_client, with_retry

OURAIRPORTS_URL = "https://davidmegginson.github.io/ourairports-data/airports.csv"

# Priority when several entries share an IATA code (lower wins)
_TYPE_PRIORITY = {"large_airport": 0, "medium_airport": 1, "small_airport": 2}
_OTHER_PRIORITY = 3
_CLOSED_PRIORITY = 9


@dataclass(frozen=True)
class OurAirport:
    iata: str
    name: str
    municipality: str
    country: str
    type: str


def fetch_ourairports() -> dict[str, OurAirport]:
    """IATA code -> airport. Duplicate codes are reduced to one by priority."""
    with new_client(timeout_seconds=60) as client:
        response = with_retry(lambda: client.get(OURAIRPORTS_URL), "OurAirports")
    return parse_ourairports(response.text)


def parse_ourairports(text: str) -> dict[str, OurAirport]:
    best: dict[str, tuple[int, OurAirport]] = {}
    for row in csv.DictReader(io.StringIO(text)):
        iata = (row.get("iata_code") or "").strip().upper()
        if len(iata) != 3:
            continue
        airport = OurAirport(
            iata=iata,
            name=(row.get("name") or "").strip(),
            municipality=(row.get("municipality") or "").strip(),
            country=(row.get("iso_country") or "").strip(),
            type=(row.get("type") or "").strip(),
        )
        if airport.type == "closed":
            priority = _CLOSED_PRIORITY
        else:
            priority = _TYPE_PRIORITY.get(airport.type, _OTHER_PRIORITY)
        if iata not in best or priority < best[iata][0]:
            best[iata] = (priority, airport)
    return {code: airport for code, (_, airport) in best.items()}
