"""単体テスト: DataLoader（docs/tests/unit/data-store-and-loader.md 3-3）。"""

import logging
import tempfile
from datetime import date
from pathlib import Path
from unittest.mock import MagicMock

import duckdb
import pytest

from flight_time_mcp.data import sql
from flight_time_mcp.data.loader import DataLoader
from flight_time_mcp.data.master import LocationMasterLoader
from flight_time_mcp.data.oag import FlightsBuildStats, OagLoader
from flight_time_mcp.data.store import DataStore, LoadStats, StoreState
from flight_time_mcp.errors import DataLoadError
from tests.conftest import make_test_settings
from tests.fixtures.make_fixtures import (
    OAG_COLUMNS,
    edit_csv,
    oag_row,
    write_oag_parquet,
    write_parquet_columns,
)


def _events(caplog, event: str) -> list[logging.LogRecord]:
    return [r for r in caplog.records if getattr(r, "event", None) == event]


def _run(settings, store=None, **kwargs) -> tuple[DataStore, LoadStats]:
    store = store or DataStore()
    stats = DataLoader(settings, **kwargs).run(store)
    return store, stats


def _assert_not_ready(store: DataStore) -> None:
    assert store.is_ready is False
    assert store.snapshot().state == StoreState.LOADING


@pytest.fixture
def main_settings(oag_main_path, fx_master_dir):
    return make_test_settings(oag_parquet_uri=str(oag_main_path), locations_dir=fx_master_dir)


def test_ut_loader_001_読み込みの成功(main_settings):
    store, stats = _run(main_settings)
    assert stats.data_date == date(2023, 1, 5)
    assert stats.flight_rows == 15
    assert stats.location_rows == 17
    snap = store.snapshot()
    assert snap.state == StoreState.READY
    assert snap.data_date == date(2023, 1, 5)
    assert snap.flight_rows == 15
    assert snap.location_rows == 17
    with store.cursor() as cur:
        assert cur.execute("SELECT count(*) FROM flights").fetchone()[0] == 15
        assert cur.execute("SELECT count(*) FROM airports").fetchone()[0] == 17
        assert cur.execute("SELECT count(*) FROM cities").fetchone()[0] == 15
        assert cur.execute("SELECT count(*) FROM flights WHERE flight_number = 'JL9001'").fetchone()[0] == 0


def test_ut_loader_002_完了ログ_data_loaded(main_settings, caplog):
    caplog.set_level(logging.INFO)
    _, stats = _run(main_settings)
    records = _events(caplog, "data_loaded")
    assert len(records) == 1
    record = records[0]
    assert record.levelno == logging.INFO
    assert record.data_date == "2023-01-05"
    assert record.raw_rows == 32
    assert record.flight_rows == 15
    assert record.location_rows == 17
    assert isinstance(record.elapsed_ms, int)
    assert record.elapsed_ms >= 0
    assert record.elapsed_ms == stats.elapsed_ms


@pytest.mark.parametrize("case", ["success", "failure"])
def test_ut_loader_003_一時ファイルを作らない(main_settings, tmp_path, monkeypatch, case):
    # Python 側（tempfile）で一時ファイルを作らないことだけを確認する。
    # DuckDB（C++）が内部で使う一時領域は tempfile を通らないので、このテストでは検出できない
    tmp_root = tmp_path / "tmp"
    tmp_root.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_root))
    if case == "success":
        _run(main_settings)
    else:
        oag = MagicMock(spec=OagLoader)

        oag.prepare_source.side_effect = DataLoadError("boom")
        with pytest.raises(DataLoadError):
            _run(main_settings, oag=oag)
    assert list(tmp_root.iterdir()) == []


def _insert_min_flight(cur) -> None:
    cur.execute(sql.DDL_FLIGHTS)
    cur.execute(
        "INSERT INTO flights VALUES ('JL', '1', '', 'JL1', 'HND', 'TYO', NULL, 'LHR', 'LON', NULL,"
        " 600, 900, 0, 600, 0, []::VARCHAR[], '789', NULL, []::VARCHAR[], DATE '2023-01-05')"
    )


def test_ut_loader_004_処理の順序と引数の受け渡し():
    calls: list[str] = []
    seen: dict[str, object] = {}
    oag = MagicMock(spec=OagLoader)
    master = MagicMock(spec=LocationMasterLoader)

    def prepare_source(cur, uri):
        calls.append("oag.prepare_source")
        seen["prepare_cur"] = cur
        return "s3://b/k"

    def load_flights(cur, path):
        calls.append("oag.load_flights")
        seen["flights_cur"] = cur
        _insert_min_flight(cur)
        return FlightsBuildStats(32, 21, 15)

    def master_load(cur, directory):
        calls.append("master.load")
        seen["master_cur"] = cur
        cur.execute(sql.DDL_CITIES)
        cur.execute(sql.DDL_AIRPORTS)
        return 17

    oag.prepare_source.side_effect = prepare_source
    oag.load_flights.side_effect = load_flights
    master.load.side_effect = master_load
    settings = make_test_settings(oag_parquet_uri="s3://b/k", locations_dir=Path("/m"))

    _, stats = _run(settings, oag=oag, master=master)

    assert calls == ["oag.prepare_source", "oag.load_flights", "master.load"]
    assert oag.prepare_source.call_args.args[1] == "s3://b/k"
    assert seen["prepare_cur"] is seen["flights_cur"]
    lf_args = oag.load_flights.call_args.args
    assert lf_args[0] is seen["flights_cur"]
    assert lf_args[1] == "s3://b/k"
    ml_args = master.load.call_args.args
    assert ml_args[0] is seen["flights_cur"]
    assert seen["master_cur"] is seen["flights_cur"]
    assert ml_args[1] == Path("/m")
    assert stats.flight_rows == 15
    assert stats.location_rows == 17


def test_ut_loader_005_oag_ファイルがない(tmp_path, fx_master_dir, caplog):
    caplog.set_level(logging.INFO)
    settings = make_test_settings(oag_parquet_uri=str(tmp_path / "none.parquet"), locations_dir=fx_master_dir)
    store = DataStore()
    with pytest.raises(DataLoadError, match="OAG file not found"):
        DataLoader(settings).run(store)
    _assert_not_ready(store)
    assert _events(caplog, "data_loaded") == []


def test_ut_loader_006_oag_の列数が不正(tmp_path, fx_master_dir):
    values = [oag_row()[c] for c in OAG_COLUMNS][:52]
    path = write_parquet_columns(tmp_path / "bad.parquet", [f"_COL_{i}" for i in range(52)], [values])
    settings = make_test_settings(oag_parquet_uri=str(path), locations_dir=fx_master_dir)
    store = DataStore()
    with pytest.raises(DataLoadError, match="unexpected OAG column count: 52"):
        DataLoader(settings).run(store)
    assert store.is_ready is False


def test_ut_loader_007_データの制約違反は_dataloaderror_に変換される(tmp_path, fx_master_dir):
    path = write_oag_parquet(tmp_path / "dup.parquet", [{"FLTNO": "0043"}, {"FLTNO": "43"}])
    settings = make_test_settings(oag_parquet_uri=str(path), locations_dir=fx_master_dir)
    store = DataStore()
    with pytest.raises(DataLoadError, match="failed to load data") as exc_info:
        DataLoader(settings).run(store)
    assert isinstance(exc_info.value.__cause__, duckdb.Error)
    assert store.is_ready is False


@pytest.mark.parametrize("case", ["a", "b"])
def test_ut_loader_008_除外後の便が0件(tmp_path, fx_master_dir, case):
    rows = [{"SERVICE": "F"}] if case == "a" else []
    path = write_oag_parquet(tmp_path / "none.parquet", rows)
    settings = make_test_settings(oag_parquet_uri=str(path), locations_dir=fx_master_dir)
    store = DataStore()
    with pytest.raises(DataLoadError, match="no flights after filtering"):
        DataLoader(settings).run(store)
    assert store.is_ready is False


def test_ut_loader_009_os_のエラーは_dataloaderror_に変換される(main_settings):
    error = PermissionError("denied")
    oag = MagicMock(spec=OagLoader)
    oag.prepare_source.side_effect = error
    with pytest.raises(DataLoadError, match="failed to load data") as exc_info:
        _run(main_settings, oag=oag)
    assert exc_info.value.__cause__ is error


def test_ut_loader_010_dataloaderror_は二重に包まれない(main_settings):
    error = DataLoadError("boom")
    oag = MagicMock(spec=OagLoader)
    oag.prepare_source.side_effect = error
    with pytest.raises(DataLoadError) as exc_info:
        _run(main_settings, oag=oag)
    assert exc_info.value is error
    assert str(exc_info.value) == "boom"


def test_ut_loader_011_想定外の例外はそのまま伝える(main_settings):
    oag = MagicMock(spec=OagLoader)
    oag.prepare_source.return_value = "/x/oag.parquet"
    oag.load_flights.side_effect = ValueError("bug")
    with pytest.raises(ValueError, match="bug") as exc_info:
        _run(main_settings, oag=oag)
    assert not isinstance(exc_info.value, DataLoadError)


@pytest.mark.parametrize("case", ["a", "b", "c"])
def test_ut_loader_012_地点マスタのcsvがない_不正(oag_main_path, copy_master, tmp_path, case):
    if case == "a":
        directory = tmp_path / "no_such_dir"
    else:
        directory = copy_master()
        if case == "b":
            (directory / "aliases.csv").unlink()
        else:

            def break_country(rows: list[list[str]]) -> list[list[str]]:
                rows[1][rows[0].index("country")] = "JPN"
                return rows

            edit_csv(directory / "airports.csv", break_country)
    settings = make_test_settings(oag_parquet_uri=str(oag_main_path), locations_dir=directory)
    store = DataStore()
    with pytest.raises(DataLoadError) as exc_info:
        DataLoader(settings).run(store)
    assert store.is_ready is False
    message = str(exc_info.value)
    if case == "a":
        for name in ("cities.csv", "airports.csv", "aliases.csv"):
            assert name in message
    elif case == "b":
        assert "aliases.csv" in message


def test_ut_loader_013_地点マスタにないコードは警告で起動は続ける(oag_main_path, copy_master, caplog):
    caplog.set_level(logging.INFO)
    directory = copy_master()
    edit_csv(directory / "airports.csv", lambda rows: [r for r in rows if r[0] != "SYD"])
    settings = make_test_settings(oag_parquet_uri=str(oag_main_path), locations_dir=directory)
    store, _ = _run(settings)
    assert store.is_ready is True
    records = _events(caplog, "master_mismatch")
    assert len(records) == 1
    assert records[0].levelno == logging.WARNING
    assert records[0].missing == {
        "origin_airports": 0,
        "destination_airports": 1,
        "origin_cities": 0,
        "destination_cities": 0,
    }


def test_ut_loader_014_地点マスタと整合していれば警告を出さない(main_settings, caplog):
    caplog.set_level(logging.WARNING)
    _run(main_settings)
    assert _events(caplog, "master_mismatch") == []
    assert _events(caplog, "data_date_range") == []


def test_ut_loader_015_データの日付が複数あるとき(tmp_path, fx_master_dir, caplog):
    caplog.set_level(logging.INFO)
    path = write_oag_parquet(
        tmp_path / "two_dates.parquet",
        [
            {"FLTNO": "0001", "FLIGHT_DATE": "2023-01-05"},
            {"FLTNO": "0002", "FLIGHT_DATE": "2023-01-06"},
        ],
    )
    settings = make_test_settings(oag_parquet_uri=str(path), locations_dir=fx_master_dir)
    _, stats = _run(settings)
    assert stats.data_date == date(2023, 1, 6)
    records = _events(caplog, "data_date_range")
    assert len(records) == 1
    assert records[0].levelno == logging.WARNING
    assert records[0].min == "2023-01-05"
    assert records[0].max == "2023-01-06"


def test_ut_loader_016_ready_の後に再実行する(main_settings):
    store, _ = _run(main_settings)
    with pytest.raises(RuntimeError):
        DataLoader(main_settings).run(store)
    assert store.snapshot().state == StoreState.READY
    with store.cursor() as cur:
        assert cur.execute("SELECT count(*) FROM flights").fetchone()[0] == 15


@pytest.mark.parametrize("install", [False, True], ids=["a-default", "b-true"])
def test_ut_loader_017_既定の_oagloader_にはリージョンとinstall_extensionsが渡される(monkeypatch, install):
    factory = MagicMock(name="OagLoader")
    monkeypatch.setattr("flight_time_mcp.data.loader.OagLoader", factory)
    settings = make_test_settings(aws_region="us-east-1", duckdb_install_extensions=install)
    DataLoader(settings)
    factory.assert_called_once_with("us-east-1", install_extensions=install)
