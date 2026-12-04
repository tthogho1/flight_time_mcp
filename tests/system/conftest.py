"""総合テストの共通フィクスチャ。

real_server: 実データ（S3）と同梱の地点マスタで python -m flight_time_mcp を 1 回だけ起動し、
セッション内の全テストで共有する（S3 の読み込みは約 4 秒かかるため）。aws マーカーのテストだけが使う。
"""

import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.fixtures.make_integration_fixtures import write_ds_loc, write_ds_oag
from tests.system.helpers import RealServer, start_real_server


@pytest.fixture(scope="session")
def real_server(tmp_path_factory: pytest.TempPathFactory) -> Iterator[RealServer]:
    server, started = start_real_server(tmp_path_factory.mktemp("real_server"))
    process = server.process
    try:
        process.wait_ready(server.port, timeout=120.0)
        server.startup_seconds = time.monotonic() - started
        yield server
    finally:
        if process.proc.poll() is None:
            process.terminate()
        process.__exit__(None, None, None)


@pytest.fixture(scope="session")
def small_oag_path(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """小さな OAG データ（S3 に接続しない起動確認用）。"""
    return write_ds_oag(tmp_path_factory.mktemp("sys_oag") / "oag_small.parquet")


@pytest.fixture(scope="session")
def small_loc_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """小さな地点マスタ（読み取り専用）。"""
    return write_ds_loc(tmp_path_factory.mktemp("sys_loc") / "locations")
