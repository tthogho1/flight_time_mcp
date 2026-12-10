"""Load the location master CSVs (detailed design 4-3, basic design 5-2 FILE-02)."""

from pathlib import Path

import duckdb

from flight_time_mcp.data import sql
from flight_time_mcp.data.store import fetch_scalar
from flight_time_mcp.errors import DataLoadError

MASTER_FILES = ("cities.csv", "airports.csv", "aliases.csv")


class LocationMasterLoader:
    def load(self, cur: duckdb.DuckDBPyConnection, directory: Path) -> int:
        """Load the three CSVs and build indexes. Returns the number of airports."""
        missing = [name for name in MASTER_FILES if not (directory / name).is_file()]
        if missing:
            raise DataLoadError(f"location master files not found in {directory}: {', '.join(missing)}")

        for ddl in (sql.DDL_CITIES, sql.DDL_AIRPORTS, sql.DDL_LOCATION_ALIASES):
            cur.execute(ddl)
        try:
            cur.execute(sql.INSERT_CITIES, {"path": str(directory / "cities.csv")})
            cur.execute(sql.INSERT_AIRPORTS, {"path": str(directory / "airports.csv")})
            cur.execute(sql.INSERT_LOCATION_ALIASES, {"path": str(directory / "aliases.csv")})
        except duckdb.Error as e:
            raise DataLoadError(f"invalid location master in {directory}: {e}") from e
        for statement in sql.INDEXES_MASTER:
            cur.execute(statement)
        return fetch_scalar(cur, sql.COUNT_AIRPORTS)
