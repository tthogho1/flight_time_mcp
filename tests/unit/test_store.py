"""単体テスト: DataStore / fetch_dicts / fetch_scalar / 例外クラス（data-store-and-loader.md 3-1, 3-2）。"""

import dataclasses
from concurrent.futures import ThreadPoolExecutor
from datetime import date

import duckdb
import pytest

from flight_time_mcp.data.store import (
    DataStore,
    LoadStats,
    StoreState,
    fetch_dicts,
    fetch_scalar,
)
from flight_time_mcp.errors import (
    AppError,
    DataLoadError,
    DataNotReadyError,
    InvalidArgumentError,
)

STATS = LoadStats(data_date=date(2023, 1, 5), flight_rows=15, location_rows=17, elapsed_ms=10)


def _ready_store_with_t(rows: int = 1) -> DataStore:
    store = DataStore()
    with store.loading_cursor() as cur:
        cur.execute("CREATE TABLE t (a INTEGER)")
        for i in range(1, rows + 1):
            cur.execute("INSERT INTO t VALUES (?)", [i])
    store.mark_ready(STATS)
    return store


@pytest.fixture
def ab_store() -> DataStore:
    """t(a INTEGER, b VARCHAR) に (1,'x')、(2,'y') を入れた LOADING のストア。"""
    store = DataStore()
    with store.loading_cursor() as cur:
        cur.execute("CREATE TABLE t (a INTEGER, b VARCHAR)")
        cur.execute("INSERT INTO t VALUES (1, 'x'), (2, 'y')")
    return store


def test_ut_store_001_初期状態():
    store = DataStore()
    snap = store.snapshot()
    assert snap.state == StoreState.LOADING
    assert snap.data_date is None
    assert snap.flight_rows == 0
    assert snap.location_rows == 0
    assert store.is_ready is False
    assert store.data_date is None


def test_ut_store_002_loading_中は_cursor_が使えない():
    store = DataStore()
    executed = False
    with pytest.raises(DataNotReadyError), store.cursor():
        executed = True
    assert executed is False


def test_ut_store_003_loading_中は_loading_cursor_が使える():
    store = DataStore()
    with store.loading_cursor() as cur:
        cur.execute("CREATE TABLE t (a INTEGER)")
        cur.execute("INSERT INTO t VALUES (1)")
        assert cur.execute("SELECT a FROM t").fetchall() == [(1,)]


def test_ut_store_004_mark_ready_で_ready_になる():
    store = DataStore()
    store.mark_ready(STATS)
    snap = store.snapshot()
    assert snap.state == StoreState.READY
    assert snap.data_date == date(2023, 1, 5)
    assert snap.flight_rows == 15
    assert snap.location_rows == 17
    assert store.is_ready is True
    assert store.data_date == date(2023, 1, 5)


def test_ut_store_005_ready_後は_cursor_で読み込み済みのテーブルを検索できる():
    store = _ready_store_with_t(1)
    with store.cursor() as cur:
        assert cur.execute("SELECT a FROM t").fetchall() == [(1,)]


def test_ut_store_006_ready_後は_loading_cursor_が使えない():
    store = DataStore()
    store.mark_ready(STATS)
    with pytest.raises(RuntimeError, match="read-only"), store.loading_cursor():
        pass


def test_ut_store_007_mark_failed_で_failed_になり検索できない():
    store = DataStore()
    store.mark_failed()
    snap = store.snapshot()
    assert snap.state == StoreState.FAILED
    assert snap.data_date is None
    assert snap.flight_rows == 0
    assert snap.location_rows == 0
    assert store.is_ready is False
    with pytest.raises(DataNotReadyError), store.cursor():
        pass


def test_ut_store_008_ready_から_failed_へ遷移できる():
    store = DataStore()
    store.mark_ready(STATS)
    store.mark_failed()
    snap = store.snapshot()
    assert snap.state == StoreState.FAILED
    assert snap.data_date is None
    assert snap.flight_rows == 0
    assert snap.location_rows == 0
    assert store.is_ready is False


def test_ut_store_009_failed_では_loading_cursor_が拒否されない():
    store = DataStore()
    store.mark_failed()
    with store.loading_cursor() as cur:
        cur.execute("SELECT 1")


def test_ut_store_010_snapshot_は不変():
    store = DataStore()
    before = store.snapshot()
    with pytest.raises(dataclasses.FrozenInstanceError):
        before.state = StoreState.READY  # type: ignore[misc]
    store.mark_ready(STATS)
    assert before.state == StoreState.LOADING
    after = store.snapshot()
    assert after is not before
    assert after.state == StoreState.READY


def test_ut_store_011_カーソルは別々に払い出され終了時に閉じられる():
    store = _ready_store_with_t()
    # (a)
    with store.cursor() as c1:
        pass
    with store.cursor() as c2:
        pass
    assert c1 is not c2
    with pytest.raises(duckdb.Error):
        c1.execute("SELECT 1")
    # (b)
    with store.cursor() as d1, store.cursor() as d2:
        assert d1 is not d2
    # (c)
    captured = {}
    with pytest.raises(ValueError, match="boom"), store.cursor() as c3:
        captured["c"] = c3
        raise ValueError("boom")
    with pytest.raises(duckdb.Error):
        captured["c"].execute("SELECT 1")


def test_ut_store_011_loading_cursor_も別々に払い出され閉じられる():
    store = DataStore()
    with store.loading_cursor() as c1:
        pass
    with store.loading_cursor() as c2:
        pass
    assert c1 is not c2
    with pytest.raises(duckdb.Error):
        c1.execute("SELECT 1")
    with store.loading_cursor() as d1, store.loading_cursor() as d2:
        assert d1 is not d2


def test_ut_store_012_複数スレッドが別々のカーソルで同時に検索できる():
    store = _ready_store_with_t(100)

    def work() -> list[tuple]:
        results = []
        for _ in range(20):
            with store.cursor() as cur:
                results.append(cur.execute("SELECT sum(a) FROM t").fetchone())
        return results

    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [pool.submit(work) for _ in range(8)]
        all_results = [f.result() for f in futures]  # 例外があればここで再送出される
    assert all(r == (5050,) for results in all_results for r in results)
    assert sum(len(r) for r in all_results) == 160


def test_ut_store_013_duckdb_の設定値():
    default = DataStore()
    with default.loading_cursor() as cur:
        assert int(cur.execute("SELECT current_setting('threads')").fetchone()[0]) == 2
        default_limit = cur.execute("SELECT current_setting('memory_limit')").fetchone()[0]
    custom = DataStore(memory_limit="256MB", threads=1)
    with custom.loading_cursor() as cur:
        assert int(cur.execute("SELECT current_setting('threads')").fetchone()[0]) == 1
        custom_limit = cur.execute("SELECT current_setting('memory_limit')").fetchone()[0]
    assert custom_limit != default_limit


def test_ut_store_014_アプリの例外クラス():
    for cls in (InvalidArgumentError, DataNotReadyError, DataLoadError):
        assert issubclass(cls, AppError)
    assert InvalidArgumentError.error_code == "invalid_argument"
    assert DataNotReadyError.error_code == "not_ready"
    assert DataLoadError.error_code == "data_load_failed"
    assert AppError.error_code == "internal_error"
    assert str(DataLoadError("x")) == "x"


def test_ut_store_020_fetch_dicts_行を辞書で返す(ab_store):
    with ab_store.loading_cursor() as cur:
        assert fetch_dicts(cur, "SELECT a, b FROM t ORDER BY a") == [
            {"a": 1, "b": "x"},
            {"a": 2, "b": "y"},
        ]
        assert fetch_dicts(cur, "SELECT a AS id FROM t WHERE a = $a", {"a": 2}) == [{"id": 2}]


def test_ut_store_021_fetch_dicts_0行とパラメータなし(ab_store):
    with ab_store.loading_cursor() as cur:
        assert fetch_dicts(cur, "SELECT a FROM t WHERE a > 100") == []
        assert fetch_dicts(cur, "SELECT a FROM t WHERE a > 100", None) == []
        assert fetch_dicts(cur, "SELECT a FROM t WHERE a > 100", {}) == []


def test_ut_store_022_fetch_scalar_1行1列の値(ab_store):
    with ab_store.loading_cursor() as cur:
        assert fetch_scalar(cur, "SELECT count(*) FROM t") == 2
        assert fetch_scalar(cur, "SELECT b FROM t WHERE a = $a", {"a": 2}) == "y"
        assert fetch_scalar(cur, "SELECT b FROM t WHERE a = $a", {"a": 99}) is None


@pytest.mark.parametrize("value", ["x' OR '1'='1", "x'; DROP TABLE t; --"])
def test_ut_store_023_パラメータは値として束縛される(ab_store, value):
    with ab_store.loading_cursor() as cur:
        assert fetch_dicts(cur, "SELECT a FROM t WHERE b = $b", {"b": value}) == []
        assert fetch_scalar(cur, "SELECT count(*) FROM t") == 2
