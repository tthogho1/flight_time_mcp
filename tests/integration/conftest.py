"""結合テストの共通フィクスチャ（データセット・ネットワーク遮断・ログ取得）。"""

import socket
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.fixtures.make_integration_fixtures import (
    write_ds_loc,
    write_ds_loc_no_hkg,
    write_ds_oag,
    write_ds_oag_52cols,
)
from tests.integration.helpers import FakeS3, LogCapture

_LOCAL_HOSTS = {"127.0.0.1", "::1", "localhost"}


class NetworkGuard:
    """外部へのソケット接続の試行を記録する（ループバックと Unix ソケットは許可）。"""

    def __init__(self) -> None:
        self.attempts: list[object] = []


@pytest.fixture(autouse=True)
def network_guard(monkeypatch: pytest.MonkeyPatch) -> NetworkGuard:
    """意図しない外部通信をテスト失敗にする。"""
    guard = NetworkGuard()
    real_connect = socket.socket.connect
    real_connect_ex = socket.socket.connect_ex

    def is_local(sock: socket.socket, address: object) -> bool:
        if sock.family == socket.AF_UNIX:
            return True
        host = address[0] if isinstance(address, tuple) else address
        return host in _LOCAL_HOSTS

    def guarded_connect(self: socket.socket, address: object) -> None:
        if is_local(self, address):
            return real_connect(self, address)
        guard.attempts.append(address)
        raise OSError(f"network access is blocked in tests: {address!r}")

    def guarded_connect_ex(self: socket.socket, address: object) -> int:
        if is_local(self, address):
            return real_connect_ex(self, address)
        guard.attempts.append(address)
        raise OSError(f"network access is blocked in tests: {address!r}")

    monkeypatch.setattr(socket.socket, "connect", guarded_connect)
    monkeypatch.setattr(socket.socket, "connect_ex", guarded_connect_ex)
    return guard


@pytest.fixture
def logs() -> Iterator[LogCapture]:
    """JSON ログの取得（configure_logging の出力先を StringIO にする）。終了時に元へ戻す。"""
    capture = LogCapture()
    yield capture
    capture.restore()


@pytest.fixture(scope="session")
def ds_oag_path(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """DS-OAG（oag_small.parquet。除外・変換後 23 行、日付 2023-01-05）。"""
    return write_ds_oag(tmp_path_factory.mktemp("ds_oag") / "oag_small.parquet")


@pytest.fixture(scope="session")
def ds_oag_0106_path(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """日付だけ 2023-01-06 にした DS-OAG の派生データ。"""
    return write_ds_oag(tmp_path_factory.mktemp("ds_oag_0106") / "oag_0106.parquet", "2023-01-06")


@pytest.fixture(scope="session")
def ds_oag_52cols_path(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """列数不一致用（52 列）。"""
    return write_ds_oag_52cols(tmp_path_factory.mktemp("ds_oag_52") / "oag_52cols.parquet")


@pytest.fixture(scope="session")
def ds_loc_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """DS-LOC（地点マスタ 3 CSV。読み取り専用）。"""
    return write_ds_loc(tmp_path_factory.mktemp("ds_loc") / "locations")


@pytest.fixture(scope="session")
def ds_loc_no_hkg_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """HKG を除いた地点マスタ（master_mismatch 用）。"""
    return write_ds_loc_no_hkg(tmp_path_factory.mktemp("ds_loc_no_hkg") / "locations_no_hkg")


@pytest.fixture
def fake_s3() -> Iterator[Callable[..., FakeS3]]:
    """S3 互換の最小 HTTP サーバー（helpers.FakeS3）を作る。テストの終わりに止める。"""
    created: list[FakeS3] = []

    def factory(**kwargs: Any) -> FakeS3:
        fake = FakeS3(**kwargs)
        created.append(fake)
        return fake

    yield factory
    for fake in created:
        fake.close()
