"""共有フィクスチャ。"""

import shutil
from collections.abc import Callable
from datetime import date
from pathlib import Path

import pytest

from flight_time_mcp.config import Settings
from flight_time_mcp.data.loader import DataLoader
from flight_time_mcp.data.master import LocationMasterLoader
from flight_time_mcp.data.store import DataStore, LoadStats
from tests.fixtures.make_fixtures import write_fx_master, write_oag_main, write_oag_parquet

DATA_DATE = date(2023, 1, 5)


@pytest.fixture(scope="session")
def fx_master_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """FX-MASTER（読み取り専用。変更するテストは copy_master を使う）。"""
    return write_fx_master(tmp_path_factory.mktemp("fx_master"))


@pytest.fixture(scope="session")
def oag_main_path(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """FX-OAG-MAIN（32 行。読み取り専用）。"""
    return write_oag_main(tmp_path_factory.mktemp("fx_oag") / "oag_main.parquet")


@pytest.fixture
def copy_master(fx_master_dir: Path, tmp_path: Path) -> Callable[[], Path]:
    """FX-MASTER のコピーをテストごとに作る。"""
    counter = 0

    def _copy() -> Path:
        nonlocal counter
        counter += 1
        dest = tmp_path / f"master_copy_{counter}"
        shutil.copytree(fx_master_dir, dest)
        return dest

    return _copy


@pytest.fixture
def master_store(fx_master_dir: Path) -> DataStore:
    """FX-MASTER を読み込み済みの READY な DataStore（data_date は 2023-01-05）。"""
    store = DataStore()
    with store.loading_cursor() as cur:
        rows = LocationMasterLoader().load(cur, fx_master_dir)
    store.mark_ready(LoadStats(data_date=DATA_DATE, flight_rows=0, location_rows=rows, elapsed_ms=0))
    return store


# テスト用のダミーの OAG の場所（実在のバケットではない。OAG_PARQUET_URI は必須の設定）
DUMMY_OAG_URI = "s3://example-bucket/oag/data.parquet"


def make_test_settings(**overrides: object) -> Settings:
    """環境変数に依存しない Settings。"""
    values: dict[str, object] = {"mcp_api_key": "k" * 32, "oag_parquet_uri": DUMMY_OAG_URI}
    values.update(overrides)
    return Settings(**values)  # type: ignore[arg-type]


@pytest.fixture
def ready_store(tmp_path: Path, fx_master_dir: Path, oag_main_path: Path) -> Callable[..., DataStore]:
    """ready_store(rows=None): rows が None なら FX-OAG-MAIN、あれば FX-OAG-BASE に上書きした Parquet を
    FX-MASTER と一緒に DataLoader で読み込んだ DataStore を返す（テストごとに新しいストア）。"""
    counter = 0

    def _make(rows: list[dict[str, str | None]] | None = None) -> DataStore:
        nonlocal counter
        counter += 1
        path = oag_main_path if rows is None else write_oag_parquet(tmp_path / f"oag_{counter}.parquet", rows)
        settings = make_test_settings(oag_parquet_uri=str(path), locations_dir=fx_master_dir)
        store = DataStore()
        DataLoader(settings).run(store)
        return store

    return _make
