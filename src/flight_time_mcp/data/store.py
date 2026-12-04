"""DuckDB 接続の保持と状態管理（詳細設計 2-5）。"""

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

# SQL 文 → 定数名（DEBUG ログの sql_id。詳細設計 3-3 のログレベル定義）
_SQL_IDS: dict[str, str] = {
    value: name for name, value in vars(sql_module).items() if name.isupper() and isinstance(value, str)
}


class StoreState(StrEnum):
    LOADING = "LOADING"
    READY = "READY"
    FAILED = "FAILED"


@dataclass(frozen=True)
class LoadStats:
    """読み込み結果の集計。"""

    data_date: date
    flight_rows: int
    location_rows: int
    elapsed_ms: int


@dataclass(frozen=True)
class StoreSnapshot:
    """ある時点の状態。1 回の代入で丸ごと入れ替えるため、読み手から一貫して見える。"""

    state: StoreState
    data_date: date | None = None
    flight_rows: int = 0
    location_rows: int = 0


class DataStore:
    """インメモリの DuckDB を保持し、リクエストごとにカーソルを払い出す。

    DuckDB の接続はスレッド間で共有できないため、検索は必ず cursor() で得たカーソルで行う。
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
        """読み込み処理（DataLoader）専用のカーソル。READY になった後は使えない（テーブルは読み取り専用）。"""
        if self.is_ready:
            raise RuntimeError("data is already loaded; tables are read-only")
        with self._new_cursor() as cur:
            yield cur

    @contextmanager
    def cursor(self) -> Iterator[duckdb.DuckDBPyConnection]:
        """検索用のカーソル。READY でなければ DataNotReadyError。"""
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
    """SQL を実行し、行を「列名 → 値」の辞書のリストで返す。"""
    started = time.perf_counter()
    cur.execute(sql, dict(params) if params else None)
    columns = [d[0] for d in cur.description]
    rows = [dict(zip(columns, row, strict=True)) for row in cur.fetchall()]
    _log_sql(sql, params, len(rows), started)
    return rows


def fetch_scalar(cur: duckdb.DuckDBPyConnection, sql: str, params: Mapping[str, Any] | None = None) -> Any:
    """1 行 1 列の結果を返す。"""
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
