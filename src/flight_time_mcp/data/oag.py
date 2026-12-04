"""OAG スケジュールデータの取得と変換（詳細設計 4-2、6-2）。

サーバーの起動時と、地点マスタ作成スクリプト（B-01）の両方から使う。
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

# S3 が応答しないまま起動が止まらないようにする（要件 5-2-2: 起動 60 秒以内）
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
        """除外条件には合ったが、時刻などが不正で落とした行の数。"""
        return self.filtered_rows - self.inserted_rows


@dataclass(frozen=True)
class OagLocationCodes:
    """地点マスタ作成（B-01）用の抽出結果。"""

    airport_city_pairs: list[dict[str, Any]]  # 除外前の全行。airport_code 順、出現回数の多い順
    departure_counts: dict[str, int]  # 除外後の空港ごとの出発便数


class OagLoader:
    def __init__(self, aws_region: str) -> None:
        self._aws_region = aws_region

    def fetch(self, uri: str, workdir: Path) -> Path:
        """OAG データを手元のファイルとして用意する。s3:// ならダウンロード、それ以外はローカルパス。"""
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
        """Parquet を読み込んで flights を作り、索引を張る（サーバーの起動時用）。"""
        self._load_raw(cur, path)
        stats = self._build_flights(cur)
        cur.execute(sql.DROP_OAG_RAW)
        for statement in sql.INDEXES_FLIGHTS:
            cur.execute(statement)
        return stats

    def extract_location_codes(self, cur: duckdb.DuckDBPyConnection, path: Path) -> OagLocationCodes:
        """Parquet から、地点マスタに必要な空港・都市の対応と出発便数を取り出す（B-01 用）。"""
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
        """Parquet を oag_raw に読み込み、列名を割り当てる。"""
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
        """oag_raw から flights を作る（除外条件と型変換）。"""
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
