"""Fetch and transform the OAG schedule data (detailed design 4-2, 6-2).

Used both at server startup and by the location master build script (B-01).
"""

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import boto3
import duckdb
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from flight_time_mcp.data import sql
from flight_time_mcp.data.oag_schema import EXPECTED_OAG_COLUMN_COUNT
from flight_time_mcp.data.store import fetch_dicts, fetch_scalar
from flight_time_mcp.errors import DataLoadError

logger = logging.getLogger(__name__)

# Keep startup from hanging if S3 doesn't respond (requirement 5-2-2: start within 60 seconds)
_S3_CONFIG = Config(
    retries={"mode": "standard", "max_attempts": 3},
    connect_timeout=5,
    read_timeout=20,
)


@dataclass(frozen=True)
class FlightsBuildStats:
    raw_rows: int
    filtered_rows: int
    inserted_rows: int

    @property
    def dropped_rows(self) -> int:
        """Rows that passed the filters but were dropped for invalid values such as times."""
        return self.filtered_rows - self.inserted_rows


@dataclass(frozen=True)
class OagLocationCodes:
    """Extraction result for the location master build (B-01)."""

    airport_city_pairs: list[dict[str, Any]]  # All rows pre-filter; by airport_code, most frequent first
    departure_counts: dict[str, int]  # Departures per airport after filtering


class OagLoader:
    def __init__(self, aws_region: str) -> None:
        self._aws_region = aws_region

    def fetch(self, uri: str, workdir: Path) -> Path:
        """Make the OAG data available as a local file: download if s3://, otherwise use the local path."""
        if not uri.startswith("s3://"):
            path = Path(uri)
            if not path.is_file():
                raise DataLoadError(f"OAG file not found: {uri}")
            return path

        parsed = urlparse(uri)
        bucket, key = parsed.netloc, parsed.path.lstrip("/")
        if not bucket or not key:
            raise DataLoadError(f"invalid S3 URI: {uri}")
        dest = workdir / "oag.parquet"
        client = boto3.client("s3", region_name=self._aws_region, config=_S3_CONFIG)
        try:
            client.download_file(bucket, key, str(dest))
        except (BotoCoreError, ClientError) as e:
            raise DataLoadError(f"failed to download OAG data from {uri}: {e}") from e
        return dest

    def load_flights(self, cur: duckdb.DuckDBPyConnection, path: Path) -> FlightsBuildStats:
        """Read the Parquet, build flights and its indexes (for server startup)."""
        self._load_raw(cur, path)
        stats = self._build_flights(cur)
        cur.execute(sql.DROP_OAG_RAW)
        for statement in sql.INDEXES_FLIGHTS:
            cur.execute(statement)
        return stats

    def extract_location_codes(self, cur: duckdb.DuckDBPyConnection, path: Path) -> OagLocationCodes:
        """Extract the airport-city mapping and departure counts the location master needs (for B-01)."""
        self._load_raw(cur, path)
        self._build_flights(cur)
        codes = OagLocationCodes(
            airport_city_pairs=fetch_dicts(cur, sql.OAG_AIRPORT_CITY_PAIRS),
            departure_counts={
                r["airport_code"]: r["departure_flight_count"]
                for r in fetch_dicts(cur, sql.FLIGHT_COUNTS_BY_AIRPORT)
            },
        )
        cur.execute(sql.DROP_OAG_RAW)
        return codes

    @staticmethod
    def _load_raw(cur: duckdb.DuckDBPyConnection, path: Path) -> None:
        """Read the Parquet into oag_raw and assign column names."""
        params = {"path": str(path)}
        try:
            column_count = fetch_scalar(cur, sql.COUNT_PARQUET_COLUMNS, params)
        except duckdb.Error as e:
            raise DataLoadError(f"failed to read OAG parquet schema: {e}") from e
        if column_count != EXPECTED_OAG_COLUMN_COUNT:
            raise DataLoadError(
                f"unexpected OAG column count: {column_count} (expected {EXPECTED_OAG_COLUMN_COUNT})"
            )
        cur.execute(sql.LOAD_OAG_RAW, params)

    @staticmethod
    def _build_flights(cur: duckdb.DuckDBPyConnection) -> FlightsBuildStats:
        """Build flights from oag_raw (filters and type conversion)."""
        cur.execute(sql.DDL_FLIGHTS)
        raw_rows = fetch_scalar(cur, sql.COUNT_OAG_RAW)
        filtered_rows = fetch_scalar(cur, sql.COUNT_OAG_FILTERED)
        cur.execute(sql.INSERT_FLIGHTS)
        stats = FlightsBuildStats(
            raw_rows=raw_rows, filtered_rows=filtered_rows, inserted_rows=fetch_scalar(cur, sql.COUNT_FLIGHTS)
        )
        if stats.dropped_rows > 0:
            logger.warning(
                "rows with invalid time fields were dropped",
                extra={"event": "rows_dropped", "dropped_rows": stats.dropped_rows},
            )
        return stats
