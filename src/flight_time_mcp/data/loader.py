"""Orchestrates data loading at startup (detailed design 1-1)."""

import logging
import tempfile
import time
from datetime import date
from pathlib import Path

import duckdb

from flight_time_mcp.config import Settings
from flight_time_mcp.data import sql
from flight_time_mcp.data.master import LocationMasterLoader
from flight_time_mcp.data.oag import OagLoader
from flight_time_mcp.data.store import DataStore, LoadStats
from flight_time_mcp.errors import DataLoadError

logger = logging.getLogger(__name__)


class DataLoader:
    def __init__(
        self,
        settings: Settings,
        oag: OagLoader | None = None,
        master: LocationMasterLoader | None = None,
    ) -> None:
        self._settings = settings
        self._oag = oag or OagLoader(settings.aws_region)
        self._master = master or LocationMasterLoader()

    def run(self, store: DataStore) -> LoadStats:
        """Load the OAG data and location master and mark the store READY. Raises DataLoadError on failure."""
        started = time.perf_counter()
        try:
            with (
                tempfile.TemporaryDirectory(prefix="flight-time-mcp-") as workdir,
                store.loading_cursor() as cur,
            ):
                path = self._oag.fetch(self._settings.oag_parquet_uri, Path(workdir))
                build = self._oag.load_flights(cur, path)
                location_rows = self._master.load(cur, self._settings.locations_dir)
                self._check_master(cur)
                data_date = self._data_date(cur)
        except DataLoadError:
            raise
        except (duckdb.Error, OSError) as e:
            raise DataLoadError(f"failed to load data: {e}") from e

        stats = LoadStats(
            data_date=data_date,
            flight_rows=build.inserted_rows,
            location_rows=location_rows,
            elapsed_ms=int((time.perf_counter() - started) * 1000),
        )
        store.mark_ready(stats)
        logger.info(
            "data loaded",
            extra={
                "event": "data_loaded",
                "data_date": stats.data_date.isoformat(),
                "raw_rows": build.raw_rows,
                "flight_rows": stats.flight_rows,
                "location_rows": stats.location_rows,
                "elapsed_ms": stats.elapsed_ms,
            },
        )
        return stats

    @staticmethod
    def _check_master(cur: duckdb.DuckDBPyConnection) -> None:
        row = cur.execute(sql.MASTER_MISMATCH).fetchone()
        missing = dict(
            zip(
                ("origin_airports", "destination_airports", "origin_cities", "destination_cities"),
                row,
                strict=True,
            )
        )
        if any(missing.values()):
            logger.warning(
                "flight codes missing from location master",
                extra={"event": "master_mismatch", "missing": missing},
            )

    @staticmethod
    def _data_date(cur: duckdb.DuckDBPyConnection) -> date:
        first, last = cur.execute(sql.DATA_DATE_RANGE).fetchone()
        if last is None:
            raise DataLoadError("no flights after filtering")
        if first != last:
            logger.warning(
                "flight data spans multiple dates",
                extra={"event": "data_date_range", "min": str(first), "max": str(last)},
            )
        return last
