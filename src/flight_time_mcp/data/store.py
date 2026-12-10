"""Holds the DuckDB connection and its state (detailed design 2-5)."""

import logging
import threading
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from typing import Any

import duckdb

from flight_time_mcp.data import sql as sql_module
from flight_time_mcp.errors import DataNotReadyError

logger = logging.getLogger(__name__)

# SQL text -> constant name (sql_id in DEBUG logs; log levels per detailed design 3-3)
_SQL_IDS: dict[str, str] = {
    value: name for name, value in vars(sql_module).items() if name.isupper() and isinstance(value, str)
}


class StoreState(StrEnum):
    LOADING = "LOADING"
    READY = "READY"
    FAILED = "FAILED"


@dataclass(frozen=True)
class LoadStats:
    """Summary of the load result."""

    data_date: date
    flight_rows: int
    location_rows: int
    elapsed_ms: int


@dataclass(frozen=True)
class StoreSnapshot:
    """State at a point in time. Replaced whole in one assignment, so readers always see it consistently."""

    state: StoreState
    data_date: date | None = None
    flight_rows: int = 0
    location_rows: int = 0


class DataStore:
    """Holds the in-memory DuckDB and hands out a cursor per request.

    A DuckDB connection can't be shared across threads, so queries must always use a cursor from cursor().
    """

    def __init__(self, memory_limit: str = "512MB", threads: int = 2) -> None:
        self._conn = duckdb.connect(":memory:", config={"memory_limit": memory_limit, "threads": threads})
        self._lock = threading.Lock()
        self._snapshot = StoreSnapshot(state=StoreState.LOADING)

    def snapshot(self) -> StoreSnapshot:
        return self._snapshot

    @property
    def is_ready(self) -> bool:
        return self._snapshot.state is StoreState.READY

    @property
    def data_date(self) -> date | None:
        return self._snapshot.data_date

    @contextmanager
    def loading_cursor(self) -> Iterator[duckdb.DuckDBPyConnection]:
        """Cursor for the loader (DataLoader) only. Unavailable once READY (tables are read-only)."""
        if self.is_ready:
            raise RuntimeError("data is already loaded; tables are read-only")
        with self._new_cursor() as cur:
            yield cur

    @contextmanager
    def cursor(self) -> Iterator[duckdb.DuckDBPyConnection]:
        """Cursor for queries. Raises DataNotReadyError if not READY."""
        if not self.is_ready:
            raise DataNotReadyError("data is not loaded yet")
        with self._new_cursor() as cur:
            yield cur

    @contextmanager
    def _new_cursor(self) -> Iterator[duckdb.DuckDBPyConnection]:
        with self._lock:
            cur = self._conn.cursor()
        try:
            yield cur
        finally:
            cur.close()

    def mark_ready(self, stats: LoadStats) -> None:
        self._snapshot = StoreSnapshot(
            state=StoreState.READY,
            data_date=stats.data_date,
            flight_rows=stats.flight_rows,
            location_rows=stats.location_rows,
        )

    def mark_failed(self) -> None:
        self._snapshot = StoreSnapshot(state=StoreState.FAILED)


def fetch_dicts(
    cur: duckdb.DuckDBPyConnection, sql: str, params: Mapping[str, Any] | None = None
) -> list[dict[str, Any]]:
    """Run SQL and return rows as a list of column-name -> value dicts."""
    started = time.perf_counter()
    cur.execute(sql, dict(params) if params else None)
    columns = [d[0] for d in cur.description]
    rows = [dict(zip(columns, row, strict=True)) for row in cur.fetchall()]
    _log_sql(sql, params, len(rows), started)
    return rows


def fetch_scalar(cur: duckdb.DuckDBPyConnection, sql: str, params: Mapping[str, Any] | None = None) -> Any:
    """Return a single-row, single-column result."""
    started = time.perf_counter()
    row = cur.execute(sql, dict(params) if params else None).fetchone()
    _log_sql(sql, params, 0 if row is None else 1, started)
    return None if row is None else row[0]


def _log_sql(sql: str, params: Mapping[str, Any] | None, row_count: int, started: float) -> None:
    if not logger.isEnabledFor(logging.DEBUG):
        return
    logger.debug(
        "sql executed",
        extra={
            "event": "sql_executed",
            "sql_id": _SQL_IDS.get(sql, "unknown"),
            "params": dict(params) if params else {},
            "row_count": row_count,
            "duration_ms": int((time.perf_counter() - started) * 1000),
        },
    )
