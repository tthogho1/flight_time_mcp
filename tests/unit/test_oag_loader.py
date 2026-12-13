"""単体テスト: OagLoader（docs/tests/unit/oag-loader.md）。"""

import inspect
import logging
from collections.abc import Iterator
from datetime import date
from pathlib import Path
from unittest.mock import MagicMock

import duckdb
import pytest

from flight_time_mcp.data import sql
from flight_time_mcp.data.oag import FlightsBuildStats, OagLoader
from flight_time_mcp.data.oag_schema import EXPECTED_OAG_COLUMN_COUNT, OAG_COLUMNS
from flight_time_mcp.data.store import DataStore
from flight_time_mcp.errors import DataLoadError
from tests.conftest import DUMMY_OAG_URI
from tests.fixtures.make_fixtures import (
    OAG_BASE,
    oag_row,
    write_oag_parquet,
    write_parquet_columns,
)

S3_URI = DUMMY_OAG_URI


@pytest.fixture
def cur() -> Iterator[duckdb.DuckDBPyConnection]:
    store = DataStore()
    with store.loading_cursor() as c:
        yield c


@pytest.fixture
def loader() -> OagLoader:
    return OagLoader("ap-northeast-1")


@pytest.fixture
def mock_cur() -> MagicMock:
    """DuckDB カーソルのモック。S3 の設定で実行された SQL を記録する（ネットワークには出ない）。"""
    return MagicMock(name="cursor", spec=duckdb.DuckDBPyConnection)


def _executed(mock_cur: MagicMock) -> list[tuple]:
    return [c.args for c in mock_cur.execute.call_args_list]


def _flights(cur, columns: str = "*", where: str = "", order: str = "") -> list[tuple]:
    sql = f"SELECT {columns} FROM flights"  # noqa: S608
    if where:
        sql += f" WHERE {where}"
    if order:
        sql += f" ORDER BY {order}"
    return cur.execute(sql).fetchall()


def _flight_numbers(cur) -> set[str]:
    return {r[0] for r in _flights(cur, "flight_number")}


def _count_flights(cur) -> int:
    try:
        return cur.execute("SELECT count(*) FROM flights").fetchone()[0]
    except duckdb.CatalogException:
        return 0


def _load(loader, cur, tmp_path: Path, rows) -> FlightsBuildStats:
    path = write_oag_parquet(tmp_path / "oag.parquet", rows)
    return loader.load_flights(cur, str(path))


def _rows_dropped_records(caplog) -> list[logging.LogRecord]:
    return [r for r in caplog.records if getattr(r, "event", None) == "rows_dropped"]


# --------------------------------------------------------------------------
# 3-1. prepare_source
# --------------------------------------------------------------------------


def test_ut_oag_001_ローカルパスはそのまま返す(loader, tmp_path, mock_cur):
    path = write_oag_parquet(tmp_path / "a.parquet", [])
    result = loader.prepare_source(mock_cur, str(path))
    assert result == str(path)
    mock_cur.execute.assert_not_called()


@pytest.mark.parametrize("case", ["a", "b", "c", "d"])
def test_ut_oag_002_ローカルパスが存在しない(loader, tmp_path, mock_cur, case):
    uri = {
        "a": str(tmp_path / "none.parquet"),
        "b": str(tmp_path),
        "c": "",
        "d": "http://example.com/a.parquet",
    }[case]
    with pytest.raises(DataLoadError) as exc_info:
        loader.prepare_source(mock_cur, uri)
    message = str(exc_info.value)
    assert "OAG file not found" in message
    assert uri in message
    mock_cur.execute.assert_not_called()


def test_ut_oag_003_s3_は_httpfs_で直接読む設定をして_uri_を返す(loader, mock_cur):
    result = loader.prepare_source(mock_cur, S3_URI)
    assert result == S3_URI
    assert _executed(mock_cur) == [
        (sql.DISABLE_EXTENSION_AUTOINSTALL,),
        ("LOAD httpfs",),
        ("LOAD aws",),
        ("SET http_timeout = 10",),
        ("SET http_retries = 2",),
        (sql.CREATE_S3_SECRET, {"region": "ap-northeast-1"}),
    ]


def test_ut_oag_004_s3_の認証は認証情報チェーンでリージョンはパラメーターで渡す():
    assert "PROVIDER credential_chain" in sql.CREATE_S3_SECRET
    assert f"SECRET {sql.S3_SECRET_NAME} " in sql.CREATE_S3_SECRET
    assert "REGION $region" in sql.CREATE_S3_SECRET
    assert sql.DISABLE_EXTENSION_AUTOINSTALL == "SET autoinstall_known_extensions = false"
    assert sql.S3_EXTENSIONS == ("httpfs", "aws")
    assert sql.LOAD_S3_EXTENSIONS == ("LOAD httpfs", "LOAD aws")
    assert sql.INSTALL_S3_EXTENSIONS == ("INSTALL httpfs", "INSTALL aws")


@pytest.mark.parametrize(
    ("failing_sql", "expected"),
    [
        ("LOAD httpfs", "failed to load the DuckDB httpfs/aws extensions"),
        ("LOAD aws", "failed to load the DuckDB httpfs/aws extensions"),
        ("SET http_timeout = 10", "failed to configure S3 access"),
        (sql.CREATE_S3_SECRET, "failed to configure S3 access"),
    ],
    ids=["a-httpfs", "b-aws", "c-option", "d-secret"],
)
def test_ut_oag_005_s3_の設定に失敗(loader, mock_cur, failing_sql, expected):
    error = duckdb.IOException("boom")

    def execute(statement, *args):
        if statement == failing_sql:
            raise error

    mock_cur.execute.side_effect = execute
    with pytest.raises(DataLoadError) as exc_info:
        loader.prepare_source(mock_cur, S3_URI)
    assert expected in str(exc_info.value)
    assert exc_info.value.__cause__ is error


@pytest.mark.parametrize("uri", ["s3://", "s3://bucket", "s3://bucket/", "s3:///key"])
def test_ut_oag_006_s3_の_uri_が不正(loader, mock_cur, uri):
    with pytest.raises(DataLoadError) as exc_info:
        loader.prepare_source(mock_cur, uri)
    assert "invalid S3 URI" in str(exc_info.value)
    assert uri in str(exc_info.value)
    mock_cur.execute.assert_not_called()


def _failing_cursor(mock_cur: MagicMock, failing: set[str]) -> MagicMock:
    """failing に含まれる SQL を実行したら duckdb.IOException を送出するカーソル。"""

    def execute(statement, *args):
        if statement in failing:
            raise duckdb.IOException(f"cannot run {statement}")

    mock_cur.execute.side_effect = execute
    return mock_cur


def _installed_events(caplog) -> list[logging.LogRecord]:
    return [r for r in caplog.records if getattr(r, "event", None) == "duckdb_extension_installed"]


@pytest.mark.parametrize("explicit", [False, True], ids=["default", "explicit-false"])
def test_ut_oag_062_install_extensions_false_では_install_しない(mock_cur, caplog, explicit):
    loader = (
        OagLoader("ap-northeast-1", install_extensions=False) if explicit else OagLoader("ap-northeast-1")
    )
    _failing_cursor(mock_cur, {"LOAD httpfs"})
    with pytest.raises(DataLoadError) as exc_info:
        loader.prepare_source(mock_cur, S3_URI)
    message = str(exc_info.value)
    assert "failed to load the DuckDB httpfs/aws extensions" in message
    assert "INSTALL httpfs; INSTALL aws;" in message
    assert "DUCKDB_INSTALL_EXTENSIONS=true" in message
    assert not any(args[0].startswith("INSTALL") for args in _executed(mock_cur))
    assert _installed_events(caplog) == []


def test_ut_oag_063_httpfs_の_load_失敗で_install_して再_load(mock_cur, caplog):
    caplog.set_level(logging.WARNING)
    calls: list[str] = []
    loaded: set[str] = set()

    def execute(statement, *args):
        calls.append(statement)
        if statement == "INSTALL httpfs":
            loaded.add("httpfs")
        if statement == "LOAD httpfs" and "httpfs" not in loaded:
            raise duckdb.IOException("httpfs is not installed")

    mock_cur.execute.side_effect = execute
    result = OagLoader("ap-northeast-1", install_extensions=True).prepare_source(mock_cur, S3_URI)
    assert result == S3_URI
    assert calls[:5] == [
        sql.DISABLE_EXTENSION_AUTOINSTALL,
        "LOAD httpfs",
        "INSTALL httpfs",
        "LOAD httpfs",
        "LOAD aws",
    ]
    events = _installed_events(caplog)
    assert [(r.levelname, r.extension) for r in events] == [("WARNING", "httpfs")]


def test_ut_oag_064_両方の_load_失敗で両方_install(mock_cur, caplog):
    caplog.set_level(logging.WARNING)
    calls: list[str] = []
    installed: set[str] = set()

    def execute(statement, *args):
        calls.append(statement)
        if statement.startswith("INSTALL "):
            installed.add(statement.removeprefix("INSTALL "))
        if statement.startswith("LOAD ") and statement.removeprefix("LOAD ") not in installed:
            raise duckdb.IOException("not installed")

    mock_cur.execute.side_effect = execute
    assert OagLoader("ap-northeast-1", install_extensions=True).prepare_source(mock_cur, S3_URI) == S3_URI
    assert [c for c in calls if c.startswith("INSTALL")] == ["INSTALL httpfs", "INSTALL aws"]
    assert [r.extension for r in _installed_events(caplog)] == ["httpfs", "aws"]


def test_ut_oag_065_load_が成功すれば_install_しない(mock_cur, caplog):
    caplog.set_level(logging.WARNING)
    OagLoader("ap-northeast-1", install_extensions=True).prepare_source(mock_cur, S3_URI)
    assert not any(args[0].startswith("INSTALL") for args in _executed(mock_cur))
    assert _installed_events(caplog) == []


@pytest.mark.parametrize(
    ("name", "failing"),
    [
        ("httpfs", {"LOAD httpfs", "INSTALL httpfs"}),
        ("aws", {"LOAD aws", "INSTALL aws"}),
        ("httpfs", {"LOAD httpfs"}),  # INSTALL は成功しても、再 LOAD に失敗
        ("aws", {"LOAD aws"}),
    ],
    ids=["a-install-httpfs", "b-install-aws", "c-reload-httpfs", "d-reload-aws"],
)
def test_ut_oag_066_install_または再_load_の失敗(mock_cur, caplog, name, failing):
    caplog.set_level(logging.WARNING)
    errors: list[Exception] = []

    def execute(statement, *args):
        if statement in failing:
            error = duckdb.IOException(f"cannot run {statement}")
            errors.append(error)
            raise error

    mock_cur.execute.side_effect = execute
    with pytest.raises(DataLoadError) as exc_info:
        OagLoader("ap-northeast-1", install_extensions=True).prepare_source(mock_cur, S3_URI)
    assert f"failed to install the DuckDB {name} extension" in str(exc_info.value)
    assert exc_info.value.__cause__ is errors[-1]
    assert _installed_events(caplog) == []


def test_ut_oag_067_install_extensions_はキーワード専用で既定は_false():
    parameter = inspect.signature(OagLoader).parameters["install_extensions"]
    assert parameter.kind is inspect.Parameter.KEYWORD_ONLY
    assert parameter.default is False
    with pytest.raises(TypeError):
        OagLoader("ap-northeast-1", True)  # type: ignore[misc]


# --------------------------------------------------------------------------
# 3-2. 読み込み（列の割り当てと列数チェック）
# --------------------------------------------------------------------------


def test_ut_oag_010_53列のparquetを読み込む(loader, cur, tmp_path):
    path = write_oag_parquet(
        tmp_path / "a.parquet",
        [{"CARRIER": "JL", "FLTNO": "0001", "DEPAPT": "HND", "ARRAPT": "LHR"}],
    )
    loader.load_flights(cur, str(path))
    assert _flights(cur, "carrier, origin_airport, destination_airport") == [("JL", "HND", "LHR")]
    assert len(OAG_COLUMNS) == 53
    assert EXPECTED_OAG_COLUMN_COUNT == 53


def _base_values() -> list[str | None]:
    return [oag_row()[c] for c in OAG_COLUMNS]


@pytest.mark.parametrize(
    ("case", "count"),
    [("a", 52), ("b", 54), ("c", 1), ("d", 0)],
)
def test_ut_oag_011_列数が53でない(loader, cur, tmp_path, case, count):
    values = _base_values()
    if case == "a":
        names, row = [f"_COL_{i}" for i in range(52)], values[:52]
    elif case == "b":
        names, row = [f"_COL_{i}" for i in range(54)], [*values, "x"]
    elif case == "c":
        names, row = ["_COL_0"], values[:1]
    else:
        names, row = list(OAG_COLUMNS), values
    path = write_parquet_columns(tmp_path / "bad.parquet", names, [row])
    with pytest.raises(DataLoadError) as exc_info:
        loader.load_flights(cur, str(path))
    message = str(exc_info.value)
    assert f"unexpected OAG column count: {count}" in message
    assert "expected 53" in message
    assert _count_flights(cur) == 0


@pytest.mark.parametrize("content", [b"not parquet", b""], ids=["text", "empty"])
def test_ut_oag_012_parquetとして読めないファイル(loader, cur, tmp_path, content):
    path = tmp_path / "broken.parquet"
    path.write_bytes(content)
    with pytest.raises(DataLoadError, match="failed to read OAG parquet schema") as exc_info:
        loader.load_flights(cur, str(path))
    assert isinstance(exc_info.value.__cause__, duckdb.Error)


# --------------------------------------------------------------------------
# 3-3. 除外条件
# --------------------------------------------------------------------------


def test_ut_oag_020_service_旅客便のコードは残す(loader, cur, tmp_path):
    rows = [{"FLTNO": f"000{i + 1}", "SERVICE": s} for i, s in enumerate(["J", "S", "G", "Q", "C"])]
    stats = _load(loader, cur, tmp_path, rows)
    assert _count_flights(cur) == 5
    assert _flight_numbers(cur) == {"JL1", "JL2", "JL3", "JL4", "JL5"}
    assert stats.dropped_rows == 0


@pytest.mark.parametrize("service", ["F", "A", "M", "U", "V", "X", "", "j"])
def test_ut_oag_021_service_貨物陸上交通その他は除外する(loader, cur, tmp_path, caplog, service):
    caplog.set_level(logging.INFO)
    stats = _load(loader, cur, tmp_path, [{"SERVICE": service}])
    assert _count_flights(cur) == 0
    assert stats.filtered_rows == 0
    assert stats.dropped_rows == 0
    assert _rows_dropped_records(caplog) == []


def test_ut_oag_022_operating_販売のみを除外し運航側と空欄は残す(loader, cur, tmp_path):
    rows = [
        {"FLTNO": "0001", "OPERATING": "N"},
        {"FLTNO": "0002", "OPERATING": "O"},
        {"FLTNO": "0003", "OPERATING": ""},
    ]
    _load(loader, cur, tmp_path, rows)
    assert _flight_numbers(cur) == {"JL2", "JL3"}
    assert _count_flights(cur) == 2


@pytest.mark.parametrize(
    ("genacft", "kept"),
    [
        ("TRN", False),
        ("BUS", False),
        ("LCH", False),
        ("TRS", False),
        ("789", True),
        ("77W", True),
        ("388", True),
    ],
)
def test_ut_oag_023_genacft_列車バス等を除外する(loader, cur, tmp_path, genacft, kept):
    _load(loader, cur, tmp_path, [{"GENACFT": genacft}])
    assert _count_flights(cur) == (1 if kept else 0)


def test_ut_oag_024_出発空港と到着空港が同じ行を除外する(loader, cur, tmp_path):
    rows = [
        {"FLTNO": "0001", "DEPAPT": "HND", "ARRAPT": "HND", "DEPCITY": "TYO", "ARRCITY": "TYO"},
        {"FLTNO": "0002", "DEPAPT": "HND", "ARRAPT": "LHR"},
    ]
    _load(loader, cur, tmp_path, rows)
    assert _flights(cur, "flight_number, origin_airport, destination_airport") == [("JL2", "HND", "LHR")]


def test_ut_oag_025_除外対象の列がnullの行(loader, cur, tmp_path):
    rows = [
        {"FLTNO": "0001", "SERVICE": None},
        {"FLTNO": "0002", "OPERATING": None},
        {"FLTNO": "0003", "GENACFT": None},
    ]
    _load(loader, cur, tmp_path, rows)
    assert _count_flights(cur) == 0


# --------------------------------------------------------------------------
# 3-4. 時刻・所要時間・日のずれ
# --------------------------------------------------------------------------


def test_ut_oag_030_出発到着時刻を分に変換する(loader, cur, tmp_path):
    cases = [
        ("0000", "2359", 0, 1439),
        ("0001", "0100", 1, 60),
        ("1000", "1500", 600, 900),
        ("2225", "0355", 1345, 235),
    ]
    rows = [{"FLTNO": f"000{i + 1}", "DEPTIM": d, "ARRTIM": a} for i, (d, a, _, _) in enumerate(cases)]
    _load(loader, cur, tmp_path, rows)
    got = {r[0]: (r[1], r[2]) for r in _flights(cur, "flight_no, departure_minute, arrival_minute")}
    for i, (_, _, dep, arr) in enumerate(cases):
        assert got[str(i + 1)] == (dep, arr)


def test_ut_oag_031_所要時間を分に変換する(loader, cur, tmp_path):
    cases = [
        ("00001", 1),
        ("00059", 59),
        ("00100", 60),
        ("00930", 570),
        ("01430", 870),
        ("01435", 875),
        ("10030", 6030),
    ]
    rows = [{"FLTNO": f"{i + 1:04d}", "ELPTIM": e} for i, (e, _) in enumerate(cases)]
    _load(loader, cur, tmp_path, rows)
    got = dict(_flights(cur, "flight_no, duration_minutes"))
    for i, (_, minutes) in enumerate(cases):
        assert got[str(i + 1)] == minutes


def test_ut_oag_032_arrday_の変換(loader, cur, tmp_path):
    cases = [("", 0), (None, 0), ("1", 1), ("2", 2), ("P", -1)]
    rows = [{"FLTNO": f"000{i + 1}", "ARRDAY": a} for i, (a, _) in enumerate(cases)]
    _load(loader, cur, tmp_path, rows)
    got = dict(_flights(cur, "flight_no, arrival_day_offset"))
    for i, (_, offset) in enumerate(cases):
        assert got[str(i + 1)] == offset


@pytest.mark.parametrize(
    "override",
    [
        {"DEPTIM": "ABCD"},
        {"DEPTIM": "2400"},
        {"ARRTIM": "2460"},
        {"ARRTIM": "XX99"},
        {"ELPTIM": "00000"},
        {"ELPTIM": "ABCDE"},
        {"ARRDAY": "3"},
        {"ARRDAY": "X"},
        {"DEPTIM": ""},
        {"DEPTIM": None},
    ],
    ids=list("abcdefghij"),
)
def test_ut_oag_033_不正な時刻等の行は落とす(loader, cur, tmp_path, override):
    stats = _load(loader, cur, tmp_path, [{"FLTNO": "0100", **override}])
    assert _count_flights(cur) == 0
    assert stats.filtered_rows == 1
    assert stats.inserted_rows == 0
    assert stats.dropped_rows == 1


def test_ut_oag_034_境界値は落とされない(loader, cur, tmp_path, oag_main_path):
    loader.load_flights(cur, str(oag_main_path))
    cols = "departure_minute, arrival_minute, arrival_day_offset, duration_minutes"
    m08 = _flights(cur, cols, "flight_number = 'JL72' AND destination_airport = 'HNL'")
    m09 = _flights(cur, cols, "flight_number = 'JL0' AND destination_airport = 'HNL'")
    m10 = _flights(cur, cols, "flight_number = 'JL1' AND destination_airport = 'HNL'")
    assert m08 == [(360, 1080, -1, 420)]
    assert [(r[0], r[1], r[2]) for r in m09] == [(0, 1439, 2)]
    assert [(r[0], r[1], r[3]) for r in m10] == [(1439, 0, 1)]


# --------------------------------------------------------------------------
# 3-5. 項目の変換
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("fltno", "suffix", "flight_no", "flight_suffix", "flight_number"),
    [
        ("0043", None, "43", "", "JL43"),
        ("0043", "", "43", "", "JL43"),
        ("0043", "A", "43", "A", "JL43A"),
        ("0000", "", "0", "", "JL0"),
        ("0100", "", "100", "", "JL100"),
        ("1234", "", "1234", "", "JL1234"),
        ("9", "", "9", "", "JL9"),
    ],
)
def test_ut_oag_040_便名の組み立て(
    loader, cur, tmp_path, fltno, suffix, flight_no, flight_suffix, flight_number
):
    _load(loader, cur, tmp_path, [{"CARRIER": "JL", "FLTNO": fltno, "FLTSUFFX": suffix}])
    assert _flights(cur, "flight_no, flight_suffix, flight_number") == [
        (flight_no, flight_suffix, flight_number)
    ]


def test_ut_oag_041_同じ便名で区間が違う行は主キーで区別される(loader, cur, tmp_path):
    rows = [
        {"FLTNO": "0031", "DEPAPT": "HND", "DEPCITY": "TYO", "ARRAPT": "SIN", "ARRCITY": "SIN"},
        {"FLTNO": "0031", "DEPAPT": "SIN", "DEPCITY": "SIN", "ARRAPT": "SYD", "ARRCITY": "SYD"},
    ]
    _load(loader, cur, tmp_path, rows)
    assert _count_flights(cur) == 2


def test_ut_oag_042_ターミナルの空文字はnullにする(loader, cur, tmp_path, oag_main_path):
    loader.load_flights(cur, str(oag_main_path))
    cols = "origin_terminal, destination_terminal"
    assert _flights(cur, cols, "flight_number = 'JL43'") == [("3", "2")]
    assert _flights(cur, cols, "flight_number = 'NH211'") == [(None, "2")]
    assert _flights(cur, cols, "flight_number = 'BA8' AND origin_airport = 'NRT'") == [(None, None)]


@pytest.mark.parametrize(
    ("intapt", "expected"),
    [
        ("", []),
        (None, []),
        ("ANC", ["ANC"]),
        ("ANC SEA", ["ANC", "SEA"]),
        ("ANCSEA", ["ANC", "SEA"]),
        ("AB", []),
    ],
)
def test_ut_oag_043_経由地の抽出(loader, cur, tmp_path, intapt, expected):
    _load(loader, cur, tmp_path, [{"INTAPT": intapt}])
    assert _flights(cur, "via_airports") == [(expected,)]


def test_ut_oag_043_main_の経由地(loader, cur, oag_main_path):
    loader.load_flights(cur, str(oag_main_path))
    assert _flights(cur, "via_airports", "flight_number = 'JL401'") == [(["ANC"],)]
    assert _flights(cur, "via_airports", "flight_number = 'JL403'") == [(["ANC", "SEA"],)]


@pytest.mark.parametrize(
    ("dup", "expected"),
    [
        ("", []),
        (None, []),
        ("BA:0007", ["BA7"]),
        ("BA:0007/AA:6003", ["BA7", "AA6003"]),
        ("QF:0000", ["QF0"]),
        ("BA:0007/AA:6003/QF:0100", ["BA7", "AA6003", "QF100"]),
    ],
)
def test_ut_oag_044_コードシェアの変換(loader, cur, tmp_path, dup, expected):
    _load(loader, cur, tmp_path, [{"DUPCARFL": dup}])
    assert _flights(cur, "codeshares") == [(expected,)]


def test_ut_oag_044_main_のコードシェア(loader, cur, oag_main_path):
    loader.load_flights(cur, str(oag_main_path))
    assert _flights(cur, "codeshares", "flight_number = 'JL43'") == [(["BA7", "AA6003"],)]
    assert _flights(cur, "codeshares", "flight_number = 'NH211'") == [([],)]


def test_ut_oag_045_その他の項目(loader, cur, oag_main_path):
    loader.load_flights(cur, str(oag_main_path))
    cols = "origin_city, destination_city, aircraft, distance_miles, stops, flight_date"
    assert _flights(cur, cols, "flight_number = 'JL43'") == [("TYO", "LON", "789", 5959, 0, date(2023, 1, 5))]
    m02 = _flights(cur, "aircraft, distance_miles", "flight_number = 'NH211'")
    assert m02 == [("77W", None)]
    m04 = _flights(cur, "stops, distance_miles", "flight_number = 'JL401'")
    assert m04 == [(1, 6500)]


# --------------------------------------------------------------------------
# 3-6. 件数・ログ・後始末
# --------------------------------------------------------------------------


def test_ut_oag_050_読み込みの集計(loader, cur, oag_main_path):
    stats = loader.load_flights(cur, str(oag_main_path))
    assert stats == FlightsBuildStats(raw_rows=32, filtered_rows=21, inserted_rows=15)
    assert stats.dropped_rows == 6
    assert _count_flights(cur) == 15
    numbers = _flight_numbers(cur)
    forbidden = {f"JL{n}" for n in [*range(9001, 9012), *range(9101, 9107)]} | {"BA7"}
    assert numbers.isdisjoint(forbidden)


def test_ut_oag_051_落とした行があればwarningを出す(loader, cur, oag_main_path, caplog):
    caplog.set_level(logging.INFO)
    loader.load_flights(cur, str(oag_main_path))
    records = _rows_dropped_records(caplog)
    assert len(records) == 1
    assert records[0].levelno == logging.WARNING
    assert records[0].dropped_rows == 6


@pytest.mark.parametrize("case", ["five_valid", "x01_only"])
def test_ut_oag_052_落とした行がなければ_rows_dropped_を出さない(loader, cur, tmp_path, caplog, case):
    caplog.set_level(logging.INFO)
    if case == "five_valid":
        rows = [{"FLTNO": f"000{i + 1}", "SERVICE": s} for i, s in enumerate(["J", "S", "G", "Q", "C"])]
    else:
        rows = [{"FLTNO": "9001", "SERVICE": "F"}]
    stats = _load(loader, cur, tmp_path, rows)
    assert _rows_dropped_records(caplog) == []
    assert stats.dropped_rows == 0


def test_ut_oag_053_読み込み後の後始末(loader, cur, oag_main_path):
    loader.load_flights(cur, str(oag_main_path))
    with pytest.raises(duckdb.CatalogException):
        cur.execute("SELECT count(*) FROM oag_raw")
    index_sql = "SELECT index_name FROM duckdb_indexes() WHERE table_name = 'flights'"
    names = {r[0] for r in cur.execute(index_sql).fetchall()}
    assert {"idx_flights_origin_dest", "idx_flights_destination"} <= names


def test_ut_oag_054_主キーが重複する行(loader, cur, tmp_path):
    rows = [{"FLTNO": "0043"}, {"FLTNO": "43"}]
    with pytest.raises(duckdb.Error):
        _load(loader, cur, tmp_path, rows)


def test_ut_oag_055_行が0件のparquet(loader, cur, tmp_path, caplog):
    caplog.set_level(logging.INFO)
    stats = _load(loader, cur, tmp_path, [])
    assert stats == FlightsBuildStats(raw_rows=0, filtered_rows=0, inserted_rows=0)
    assert stats.dropped_rows == 0
    assert _rows_dropped_records(caplog) == []


def test_ut_oag_056_特殊文字は値として扱われる(loader, cur, tmp_path):
    carrier = "J'; DROP TABLE flights; --"
    path = write_oag_parquet(
        tmp_path / "data'; DROP TABLE x; --.parquet", [{"CARRIER": carrier, "FLTNO": "0001"}]
    )
    loader.load_flights(cur, str(path))
    assert _flights(cur, "carrier") == [(carrier,)]
    assert _count_flights(cur) == 1


# --------------------------------------------------------------------------
# 3-7. extract_location_codes
# --------------------------------------------------------------------------


def _location_rows() -> list[dict[str, str | None]]:
    tyo = {"DEPCITY": "TYO", "DEPCTRY": "JP"}
    lon = {"ARRAPT": "LHR", "ARRCITY": "LON", "ARRCTRY": "GB"}
    return [
        {"FLTNO": "0001", "DEPAPT": "HND", **tyo, **lon},
        {"FLTNO": "0002", "DEPAPT": "HND", **tyo, **lon},
        {
            "FLTNO": "0003",
            "DEPAPT": "LHR",
            "DEPCITY": "LON",
            "DEPCTRY": "GB",
            "ARRAPT": "HND",
            "ARRCITY": "TYO",
            "ARRCTRY": "JP",
        },
        {
            "FLTNO": "0004",
            "DEPAPT": "LEJ",
            "DEPCITY": "LEJ",
            "DEPCTRY": "DE",
            "ARRAPT": "HND",
            "ARRCITY": "TYO",
            "ARRCTRY": "JP",
            "SERVICE": "F",
        },
        {"FLTNO": "0005", "DEPAPT": "NRT", **tyo, **lon},
        {"FLTNO": "0006", "DEPAPT": "NRT", **tyo, **lon},
        {"FLTNO": "0007", "DEPAPT": "NRT", "DEPCITY": "NRT", "DEPCTRY": "JP", **lon},
    ]


def test_ut_oag_060_地点マスタ用の抽出(loader, cur, tmp_path):
    path = write_oag_parquet(tmp_path / "loc.parquet", _location_rows())
    codes = loader.extract_location_codes(cur, str(path))
    assert codes.airport_city_pairs == [
        {"airport_code": "HND", "city_code": "TYO", "country": "JP", "n": 4},
        {"airport_code": "LEJ", "city_code": "LEJ", "country": "DE", "n": 1},
        {"airport_code": "LHR", "city_code": "LON", "country": "GB", "n": 6},
        {"airport_code": "NRT", "city_code": "TYO", "country": "JP", "n": 2},
        {"airport_code": "NRT", "city_code": "NRT", "country": "JP", "n": 1},
    ]
    assert codes.departure_counts == {"HND": 2, "LHR": 1, "NRT": 3}


def test_ut_oag_061_抽出後も生データを削除し列数チェックを共有する(loader, tmp_path):
    store_a = DataStore()
    with store_a.loading_cursor() as cur_a:
        path = write_oag_parquet(tmp_path / "loc.parquet", _location_rows())
        loader.extract_location_codes(cur_a, str(path))
        with pytest.raises(duckdb.CatalogException):
            cur_a.execute("SELECT count(*) FROM oag_raw")

    store_b = DataStore()
    with store_b.loading_cursor() as cur_b:
        values = [OAG_BASE[c] for c in OAG_COLUMNS][:52]
        bad = write_parquet_columns(tmp_path / "bad.parquet", [f"_COL_{i}" for i in range(52)], [values])
        with pytest.raises(DataLoadError, match="expected 53"):
            loader.extract_location_codes(cur_b, str(bad))
