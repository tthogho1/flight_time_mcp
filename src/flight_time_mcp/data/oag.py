"""Fetch and transform the OAG schedule data (detailed design 4-2, 6-2).

Used both at server startup and by the location master build script (B-01).
"""

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import duckdb

from flight_time_mcp.data import sql
from flight_time_mcp.data.oag_schema import EXPECTED_OAG_COLUMN_COUNT
from flight_time_mcp.data.store import fetch_dicts, fetch_scalar
from flight_time_mcp.errors import DataLoadError

logger = logging.getLogger(__name__)

S3_SCHEME = "s3://"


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
    def __init__(self, aws_region: str, *, install_extensions: bool = False) -> None:
        self._aws_region = aws_region
        # Development only (DUCKDB_INSTALL_EXTENSIONS): install a missing extension instead of failing
        self._install_extensions = install_extensions

    def prepare_source(self, cur: duckdb.DuckDBPyConnection, uri: str) -> str:
        """Make the OAG data readable by read_parquet on this cursor and return the path to read.

        For s3:// the httpfs extension reads the object directly from S3 (no download to a local file).
        Otherwise the URI is a local path (for tests).
        """
        if not uri.startswith(S3_SCHEME):
            if not Path(uri).is_file():
                raise DataLoadError(f"OAG file not found: {uri}")
            return uri

        bucket, _, key = uri.removeprefix(S3_SCHEME).partition("/")
        if not bucket or not key:
            raise DataLoadError(f"invalid S3 URI: {uri}")
        self._load_extensions(cur)
        try:
            for statement in sql.SET_S3_HTTP_OPTIONS:
                cur.execute(statement)
            cur.execute(sql.CREATE_S3_SECRET, {"region": self._aws_region})
        except duckdb.Error as e:
            raise DataLoadError(f"failed to configure S3 access: {e}") from e
        return uri

    def _load_extensions(self, cur: duckdb.DuckDBPyConnection) -> None:
        """LOAD httpfs and aws. Never downloads them implicitly (autoinstall is off).

        With install_extensions (development only), a missing extension is installed explicitly
        and loaded again.
        """
        try:
            cur.execute(sql.DISABLE_EXTENSION_AUTOINSTALL)
        except duckdb.Error as e:
            raise DataLoadError(f"failed to configure DuckDB extensions: {e}") from e
        for name, load, install in zip(
            sql.S3_EXTENSIONS, sql.LOAD_S3_EXTENSIONS, sql.INSTALL_S3_EXTENSIONS, strict=True
        ):
            error = _try_execute(cur, load)
            if error is None:
                continue
            if not self._install_extensions:
                names = "/".join(sql.S3_EXTENSIONS)
                raise DataLoadError(
                    f"failed to load the DuckDB {names} extensions; install them first "
                    f"({' '.join(f'{statement};' for statement in sql.INSTALL_S3_EXTENSIONS)}) "
                    f"or set DUCKDB_INSTALL_EXTENSIONS=true for local development: {error}"
                ) from error
            self._install_and_load(cur, name, install, load)

    @staticmethod
    def _install_and_load(cur: duckdb.DuckDBPyConnection, name: str, install: str, load: str) -> None:
        try:
            cur.execute(install)
            cur.execute(load)
        except duckdb.Error as e:
            raise DataLoadError(f"failed to install the DuckDB {name} extension: {e}") from e
        logger.warning(
            "installed a missing DuckDB extension",
            extra={"event": "duckdb_extension_installed", "extension": name},
        )

    def load_flights(self, cur: duckdb.DuckDBPyConnection, source: str) -> FlightsBuildStats:
        """Read the Parquet, build flights and its indexes (for server startup).

        source is what prepare_source returned: an s3:// URI or a local path.
        """
        self._load_raw(cur, source)
        stats = self._build_flights(cur)
        cur.execute(sql.DROP_OAG_RAW)
        for statement in sql.INDEXES_FLIGHTS:
            cur.execute(statement)
        return stats

    def extract_location_codes(self, cur: duckdb.DuckDBPyConnection, source: str) -> OagLocationCodes:
        """Extract the airport-city mapping and departure counts the location master needs (for B-01)."""
        self._load_raw(cur, source)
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
    def _load_raw(cur: duckdb.DuckDBPyConnection, source: str) -> None:
        """Read the Parquet into oag_raw and assign column names."""
        params = {"path": source}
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


def _try_execute(cur: duckdb.DuckDBPyConnection, statement: str) -> duckdb.Error | None:
    """Run one statement and return the DuckDB error instead of raising it (None on success)."""
    try:
        cur.execute(statement)
    except duckdb.Error as e:
        return e
    return None
