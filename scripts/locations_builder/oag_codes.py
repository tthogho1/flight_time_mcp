"""OAG データから、収録対象の空港・都市と出発便数を取り出す（B-01 の手順 1・2）。

サーバーと同じ OagLoader を使い、除外条件を共通にする。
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
    """空港コード → 都市コード・国・出発便数。組が複数あれば出現回数の多いものを使う。"""
    store = DataStore()
    loader = OagLoader(aws_region)
    with tempfile.TemporaryDirectory(prefix="flight-time-mcp-b01-") as workdir, store.loading_cursor() as cur:
        codes = loader.extract_location_codes(cur, loader.fetch(oag_uri, Path(workdir)))

    airports: dict[str, OagAirport] = {}
    for row in codes.airport_city_pairs:  # airport_code 順、出現回数の多い順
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
