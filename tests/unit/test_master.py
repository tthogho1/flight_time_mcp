"""単体テスト: LocationMasterLoader（docs/tests/unit/data-store-and-loader.md 3-4）。"""

from collections.abc import Iterator

import duckdb
import pytest

from flight_time_mcp.data.master import LocationMasterLoader
from flight_time_mcp.data.store import DataStore
from flight_time_mcp.errors import DataLoadError
from tests.fixtures.make_fixtures import FX_ALIASES, FX_CITIES, edit_csv, write_master


@pytest.fixture
def cur() -> Iterator[duckdb.DuckDBPyConnection]:
    store = DataStore()
    with store.loading_cursor() as c:
        yield c


def _count(cur, table: str) -> int:
    return cur.execute(f"SELECT count(*) FROM {table}").fetchone()[0]  # noqa: S608


def test_ut_master_001_3つのcsvを読み込む(cur, fx_master_dir):
    result = LocationMasterLoader().load(cur, fx_master_dir)
    assert result == 17
    assert _count(cur, "cities") == 15
    assert _count(cur, "airports") == 17
    assert _count(cur, "location_aliases") == len(FX_ALIASES)
    row = cur.execute(
        "SELECT city_code, country, name_ja, departure_flight_count FROM airports WHERE airport_code = 'HND'"
    ).fetchone()
    assert row == ("TYO", "JP", "羽田空港", 100)
    assert isinstance(row[3], int)


def test_ut_master_002_空文字はnullにする(cur, tmp_path):
    directory = write_master(
        tmp_path / "m",
        cities=[("TYO", "JP", "", "東京")],
        airports=[("HND", "TYO", "JP", "Haneda", "", 1)],
    )
    LocationMasterLoader().load(cur, directory)
    assert cur.execute("SELECT name_en, name_ja FROM cities WHERE city_code = 'TYO'").fetchone() == (
        None,
        "東京",
    )
    assert cur.execute("SELECT name_en, name_ja FROM airports WHERE airport_code = 'HND'").fetchone() == (
        "Haneda",
        None,
    )


def test_ut_master_003_索引を作る(cur, fx_master_dir):
    LocationMasterLoader().load(cur, fx_master_dir)
    names = {r[0] for r in cur.execute("SELECT index_name FROM duckdb_indexes()").fetchall()}
    assert {"idx_airports_city_code", "idx_location_aliases_alias_norm"} <= names


@pytest.mark.parametrize("case", ["a", "b", "c", "d", "e", "f"])
def test_ut_master_004_csvファイルが欠けている(cur, copy_master, tmp_path, case):
    directory = copy_master()
    if case == "a":
        (directory / "cities.csv").unlink()
        missing = ["cities.csv"]
    elif case == "b":
        (directory / "airports.csv").unlink()
        missing = ["airports.csv"]
    elif case == "c":
        (directory / "aliases.csv").unlink()
        missing = ["aliases.csv"]
    elif case == "d":
        directory = tmp_path / "empty_dir"
        directory.mkdir()
        missing = ["cities.csv", "airports.csv", "aliases.csv"]
    elif case == "e":
        directory = tmp_path / "does_not_exist"
        missing = ["cities.csv", "airports.csv", "aliases.csv"]
    else:
        (directory / "cities.csv").unlink()
        (directory / "cities.csv").mkdir()
        missing = ["cities.csv"]
    with pytest.raises(DataLoadError) as exc_info:
        LocationMasterLoader().load(cur, directory)
    message = str(exc_info.value)
    for name in missing:
        assert name in message
    if len(missing) > 1:
        assert ", ".join(missing) in message
    with pytest.raises(duckdb.CatalogException):
        cur.execute("SELECT * FROM cities")


def _set(rows: list[list[str]], index: int, column: str, value: str, header_row: int = 0) -> list[list[str]]:
    col = rows[header_row].index(column)
    rows[index][col] = value
    return rows


def _dup_last(rows: list[list[str]], index: int) -> list[list[str]]:
    rows.append(list(rows[index]))
    return rows


_INVALID_MASTER_CASES = {
    "a": ("cities.csv", lambda r: _set(r, 1, "country", "JPN")),
    "b": ("cities.csv", lambda r: _set(r, 1, "country", "J")),
    "c": ("cities.csv", lambda r: _set(r, 1, "city_code", "tyo")),
    "d1": ("cities.csv", lambda r: _set(r, 1, "city_code", "TY")),
    "d2": ("cities.csv", lambda r: _set(r, 1, "city_code", "TYO1")),
    "e": ("cities.csv", lambda r: _dup_last(r, 1)),
    "f": ("airports.csv", lambda r: _dup_last(r, 1)),
    "g": ("airports.csv", lambda r: _set(r, 1, "departure_flight_count", "abc")),
    "h": ("airports.csv", lambda r: _set(r, 1, "departure_flight_count", "-1")),
    "i": ("aliases.csv", lambda r: _set(r, 1, "kind", "station")),
    "j": ("aliases.csv", lambda r: _set(r, 1, "source", "google")),
    "k": ("aliases.csv", lambda r: _dup_last(r, 1)),
    "l": ("aliases.csv", lambda r: _set(r, 1, "alias_norm", "")),
}


@pytest.mark.parametrize("case", list(_INVALID_MASTER_CASES))
def test_ut_master_005_制約に違反する内容(cur, copy_master, case):
    directory = copy_master()
    filename, transform = _INVALID_MASTER_CASES[case]
    edit_csv(directory / filename, transform)
    with pytest.raises(DataLoadError) as exc_info:
        LocationMasterLoader().load(cur, directory)
    message = str(exc_info.value)
    assert "invalid location master" in message
    assert str(directory) in message
    assert isinstance(exc_info.value.__cause__, duckdb.Error)


def test_ut_master_006_必要な列がないcsv_a_name_ja列なし(cur, copy_master):
    directory = copy_master()

    def drop_name_ja(rows: list[list[str]]) -> list[list[str]]:
        idx = rows[0].index("name_ja")
        return [[v for i, v in enumerate(r) if i != idx] for r in rows]

    edit_csv(directory / "airports.csv", drop_name_ja)
    with pytest.raises(DataLoadError):
        LocationMasterLoader().load(cur, directory)


def test_ut_master_006_必要な列がないcsv_b_ヘッダー行なし(cur, copy_master):
    directory = copy_master()
    edit_csv(directory / "aliases.csv", lambda rows: rows[1:])
    with pytest.raises(DataLoadError):
        LocationMasterLoader().load(cur, directory)


def test_ut_master_006_必要な列がないcsv_c_空ファイル(cur, copy_master):
    directory = copy_master()
    (directory / "cities.csv").write_bytes(b"")
    with pytest.raises(DataLoadError):
        LocationMasterLoader().load(cur, directory)


def test_ut_master_007_引用符カンマ日本語を含む値(cur, tmp_path):
    directory = write_master(
        tmp_path / "m",
        cities=[("TYO", "JP", "Tokyo", "東京")],
        airports=[("HND", "TYO", "JP", 'Foo, "Bar" Airport', "ジョン・F・ケネディ国際空港", 1)],
        aliases=[("o'hare", "O'Hare", "airport", "HND", "manual")],
    )
    LocationMasterLoader().load(cur, directory)
    assert cur.execute("SELECT name_en, name_ja FROM airports").fetchone() == (
        'Foo, "Bar" Airport',
        "ジョン・F・ケネディ国際空港",
    )
    assert cur.execute("SELECT alias FROM location_aliases").fetchone() == ("O'Hare",)


def test_ut_master_008_ヘッダーだけのcsv(cur, tmp_path):
    directory = write_master(tmp_path / "m")
    assert LocationMasterLoader().load(cur, directory) == 0
    assert _count(cur, "cities") == 0
    assert _count(cur, "airports") == 0
    assert _count(cur, "location_aliases") == 0


def test_ut_master_009_外部キー制約を付けない(cur, tmp_path):
    directory = write_master(
        tmp_path / "m",
        cities=[(c[0], c[1], c[2], c[3]) for c in FX_CITIES[:1]],
        airports=[("AAA", "XXX", "US", "Orphan Airport", "", 1)],
        aliases=[("orphan", "orphan", "city", "ZZZ", "manual")],
    )
    assert LocationMasterLoader().load(cur, directory) == 1
    assert cur.execute("SELECT city_code FROM airports WHERE airport_code = 'AAA'").fetchone() == ("XXX",)
    assert cur.execute("SELECT code FROM location_aliases WHERE alias_norm = 'orphan'").fetchone() == ("ZZZ",)
