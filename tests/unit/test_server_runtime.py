"""単体テスト: ToolRuntime（docs/tests/unit/server-tool-runtime.md 3-1〜3-3）。"""

import asyncio
import copy
import logging
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import Mock

import duckdb
import pytest
from mcp.server.mcpserver.exceptions import ToolError

from flight_time_mcp import server
from flight_time_mcp.errors import (
    AppError,
    DataLoadError,
    DataNotReadyError,
    InvalidArgumentError,
)
from flight_time_mcp.logging_setup import JsonFormatter, request_id_var
from flight_time_mcp.models import (
    FindConnectionsResult,
    FlightTimeResult,
    ResultBase,
    ResultStatus,
    SearchFlightsResult,
    SearchLocationsResult,
)
from flight_time_mcp.server import ToolRuntime
from tests.unit.server_helpers import (
    ARGS,
    DATA_DATE,
    connections_result,
    loc,
    locations_result,
    make_candidate,
    make_flight,
    search_result,
    time_result,
)

E003 = "Flight data is still loading. Please retry in a few seconds."


class Stub:
    """受け取ったキーワード引数・スレッド ID・request_id を記録し、結果を返す（または例外を送出する）。"""

    def __init__(self, result=None, exc: BaseException | None = None, delay: float = 0.0) -> None:
        self.result = result if result is not None else search_result(2, 5)
        self.exc = exc
        self.delay = delay
        self.calls: list[dict] = []
        self.thread_ids: list[int] = []
        self.request_ids: list[str | None] = []

    def __call__(self, **kwargs):
        self.calls.append(kwargs)
        self.thread_ids.append(threading.get_ident())
        self.request_ids.append(request_id_var.get())
        if self.delay:
            time.sleep(self.delay)
        if self.exc is not None:
            raise self.exc
        return self.result


@pytest.fixture
def runtime() -> ToolRuntime:
    return ToolRuntime(Mock(), Mock(), Mock(), Mock())


@contextmanager
def request_id(value: str | None) -> Iterator[None]:
    token = request_id_var.set(value)
    try:
        yield
    finally:
        request_id_var.reset(token)


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch):
    """time.perf_counter を固定する。clock(ms) で「開始 0 から duration_ms == ms」になる終了時刻を設定する。

    duration_ms は int(秒 * 1000)（切り捨て）。浮動小数点の誤差で 1 ずれないよう、終了時刻は
    ms + 0.5 ミリ秒にする。
    """

    def _set(ms: int) -> None:
        values = iter([0.0, (ms + 0.5) / 1000, (ms + 0.5) / 1000])
        monkeypatch.setattr(server, "time", SimpleNamespace(perf_counter=lambda: next(values)))

    return _set


def _records(caplog, event: str) -> list[logging.LogRecord]:
    return [r for r in caplog.records if getattr(r, "event", None) == event]


@pytest.fixture(autouse=True)
def _caplog_level(caplog):
    caplog.set_level(logging.INFO, logger="flight_time_mcp.server")


# --------------------------------------------------------------------------
# 3-1. ToolRuntime.call（正常系）
# --------------------------------------------------------------------------


async def test_ut_rt_001_成功時は結果をそのまま返し引数を展開して渡す(runtime):
    expected = search_result(2, 5)
    stub = Stub(expected)
    result = await runtime.call("search_flights", dict(ARGS), stub)
    assert result is expected
    assert stub.calls == [
        {"origin": "東京", "destination": "LHR", "include_stops": False, "carrier": None, "limit": 50}
    ]


async def test_ut_rt_002_サービスはイベントループとは別のスレッドで実行される(runtime):
    stub = Stub()
    loop_thread = threading.get_ident()
    await runtime.call("search_flights", dict(ARGS), stub)
    assert stub.thread_ids
    assert stub.thread_ids[0] != loop_thread


async def test_ut_rt_003_request_id_が別スレッドへ引き継がれる(runtime):
    stub = Stub()
    with request_id("req-123"):
        await runtime.call("search_flights", dict(ARGS), stub)
    assert stub.request_ids == ["req-123"]
    assert request_id_var.get() is None


async def test_ut_rt_004_成功時のログ_tool_call(runtime, caplog, clock):
    clock(12)
    await runtime.call("search_flights", dict(ARGS), Stub(search_result(2, 5)))
    records = _records(caplog, "tool_call")
    assert len(records) == 1
    r = records[0]
    assert r.levelno == logging.INFO
    assert r.tool == "search_flights"
    assert r.arguments == ARGS
    assert r.arguments["carrier"] is None
    assert r.arguments["origin"] == "東京"
    assert r.status == "ok"
    assert r.result_count == 2
    assert r.duration_ms == 12
    assert r.slow is False
    assert _records(caplog, "tool_error") == []


@pytest.mark.parametrize(
    "status", [ResultStatus.OK, ResultStatus.LOCATION_NOT_FOUND, ResultStatus.AMBIGUOUS_LOCATION]
)
async def test_ut_rt_005_結果の_status_がログに出る(runtime, caplog, status):
    stub = Stub(search_result(0, 0, status=status))
    await runtime.call("search_flights", dict(ARGS), stub)
    records = _records(caplog, "tool_call")
    assert len(records) == 1
    assert records[0].status == status.value
    assert records[0].levelno == logging.INFO
    assert records[0].result_count == 0


def test_ut_rt_006_result_count_の算出():
    f = make_flight()
    assert SearchFlightsResult(
        status=ResultStatus.OK, data_date=DATA_DATE, origin=loc("a"), destination=loc("b"),
        total_count=5, flights=[f, f],
    ).result_count() == 2  # fmt: skip
    assert SearchFlightsResult(
        status=ResultStatus.OK, data_date=DATA_DATE, origin=loc("a"), destination=loc("b"),
        total_count=0, flights=[],
    ).result_count() == 0  # fmt: skip
    assert time_result(7).result_count() == 7
    assert time_result(0).result_count() == 0
    assert locations_result(3).result_count() == 3
    assert isinstance(locations_result(3), SearchLocationsResult)
    assert connections_result(4, 9).result_count() == 4
    assert connections_result(0, 0).result_count() == 0
    assert isinstance(connections_result(0, 0), FindConnectionsResult)
    assert isinstance(time_result(0), FlightTimeResult)
    assert ResultBase(status=ResultStatus.OK, data_date=DATA_DATE).result_count() == 0
    assert make_candidate().code == "TYO"


async def test_ut_rt_007_引数辞書は変更されない(runtime):
    # 成功
    args = dict(ARGS)
    before = copy.deepcopy(args)
    await runtime.call("search_flights", args, Stub())
    assert args == before
    assert list(args) == list(before)
    # InvalidArgumentError
    args = dict(ARGS)
    with pytest.raises(ToolError):
        await runtime.call("search_flights", args, Stub(exc=InvalidArgumentError("bad")))
    assert args == before
    assert list(args) == list(before)
    # 想定外の例外
    args = dict(ARGS)
    with pytest.raises(ToolError):
        await runtime.call("search_flights", args, Stub(exc=RuntimeError("boom")))
    assert args == before
    assert list(args) == list(before)


async def test_ut_rt_008_同時に呼んでもリクエスト_id_が混ざらない(runtime):
    stub_a, stub_b = Stub(delay=0.05), Stub(delay=0.05)

    async def run(value: str, stub: Stub) -> None:
        request_id_var.set(value)
        await runtime.call("search_flights", dict(ARGS), stub)

    await asyncio.gather(run("req-A", stub_a), run("req-B", stub_b))
    assert stub_a.request_ids == ["req-A"]
    assert stub_b.request_ids == ["req-B"]


# --------------------------------------------------------------------------
# 3-2. ToolRuntime.call（例外の変換）
# --------------------------------------------------------------------------


async def test_ut_rt_010_invalidargumenterror_は_toolerror_になる(runtime, caplog):
    message = "min_connection_minutes (100) must be less than or equal to max_connection_minutes (90)."
    error = InvalidArgumentError(message)
    with pytest.raises(ToolError) as exc_info:
        await runtime.call("find_connections", dict(ARGS), Stub(exc=error))
    assert str(exc_info.value) == message
    assert exc_info.value.__cause__ is error
    records = _records(caplog, "tool_call")
    assert len(records) == 1
    r = records[0]
    assert r.levelno == logging.INFO
    assert r.status == "invalid_argument"
    assert r.result_count == 0
    assert r.detail == message
    assert _records(caplog, "tool_error") == []


async def test_ut_rt_011_datanotreadyerror_は_msg_e003_の_toolerror_になる(runtime, caplog):
    stub = Stub(exc=DataNotReadyError("data is not loaded yet"))
    with pytest.raises(ToolError) as exc_info:
        await runtime.call("search_flights", dict(ARGS), stub)
    assert str(exc_info.value) == E003
    assert "data is not loaded yet" not in str(exc_info.value)
    records = _records(caplog, "tool_call")
    assert len(records) == 1
    assert records[0].levelno == logging.WARNING
    assert records[0].status == "not_ready"


async def test_ut_rt_012_想定外の例外は_msg_e999_になり内部の詳細は返さない(runtime, caplog):
    error = RuntimeError("secret: /app/data/locations path, SELECT * FROM flights")
    with request_id("req-123"), pytest.raises(ToolError) as exc_info:
        await runtime.call("search_flights", dict(ARGS), Stub(exc=error))
    message = str(exc_info.value)
    assert message == "Internal error. request_id=req-123"
    assert "secret" not in message
    assert "/app/data" not in message
    assert "SELECT" not in message
    assert exc_info.value.__cause__ is error
    records = _records(caplog, "tool_error")
    assert len(records) == 1
    r = records[0]
    assert r.levelno == logging.ERROR
    assert r.tool == "search_flights"
    assert r.arguments == ARGS
    assert r.error_code == "internal_error"
    assert r.exc_info
    formatted = JsonFormatter().format(r)
    assert "RuntimeError" in formatted
    assert "secret: /app/data/locations path" in formatted
    assert _records(caplog, "tool_call") == []


@pytest.mark.parametrize(
    "error",
    [
        ValueError("x"),
        KeyError("k"),
        DataLoadError("x"),
        duckdb.Error("x"),
        AppError("x"),
        ZeroDivisionError(),
    ],
    ids=["ValueError", "KeyError", "DataLoadError", "duckdb.Error", "AppError", "ZeroDivisionError"],
)
async def test_ut_rt_013_想定外の例外の種類ごとの変換(runtime, caplog, error):
    with request_id("req-9"), pytest.raises(ToolError) as exc_info:
        await runtime.call("search_flights", dict(ARGS), Stub(exc=error))
    assert str(exc_info.value) == "Internal error. request_id=req-9"
    records = _records(caplog, "tool_error")
    assert len(records) == 1
    assert records[0].levelno == logging.ERROR


async def test_ut_rt_014_request_id_が未設定のとき(runtime):
    assert request_id_var.get() is None
    with pytest.raises(ToolError) as exc_info:
        await runtime.call("search_flights", dict(ARGS), Stub(exc=RuntimeError("boom")))
    assert str(exc_info.value) == "Internal error. request_id=None"


async def test_ut_rt_015_キャンセルはエラーとして扱わない(runtime, caplog):
    caplog.set_level(logging.ERROR, logger="flight_time_mcp.server")
    stub = Stub(delay=0.3)
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(runtime.call("search_flights", dict(ARGS), stub), timeout=0.05)
    assert [r for r in caplog.records if r.levelno >= logging.ERROR] == []


# --------------------------------------------------------------------------
# 3-3. 遅いツール呼び出しの判定
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("tool", "ms", "slow", "level"),
    [
        ("search_flights", 500, False, logging.INFO),
        ("search_flights", 1000, False, logging.INFO),
        ("search_flights", 1002, True, logging.WARNING),
        ("get_flight_time", 1500, True, logging.WARNING),
        ("search_locations", 1002, True, logging.WARNING),
        ("find_connections", 1500, False, logging.INFO),
        ("find_connections", 3000, False, logging.INFO),
        ("find_connections", 3002, True, logging.WARNING),
        ("other_tool", 1002, True, logging.WARNING),
    ],
)
async def test_ut_rt_020_処理時間の閾値(runtime, caplog, clock, tool, ms, slow, level):
    clock(ms)
    await runtime.call(tool, dict(ARGS), Stub())
    records = _records(caplog, "tool_call")
    assert len(records) == 1
    assert records[0].duration_ms == ms
    assert records[0].slow is slow
    assert records[0].levelno == level


@pytest.mark.parametrize(
    ("error", "status"),
    [(InvalidArgumentError("bad"), "invalid_argument"), (DataNotReadyError("nr"), "not_ready")],
)
async def test_ut_rt_021_エラー時の_slow_とレベル(runtime, caplog, clock, error, status):
    clock(2000)
    with pytest.raises(ToolError):
        await runtime.call("search_flights", dict(ARGS), Stub(exc=error))
    records = _records(caplog, "tool_call")
    assert len(records) == 1
    assert records[0].levelno == logging.WARNING
    assert records[0].status == status
    assert records[0].slow is True


def test_ut_rt_022_定数():
    assert server.SEARCH_FLIGHTS == "search_flights"
    assert server.GET_FLIGHT_TIME == "get_flight_time"
    assert server.SEARCH_LOCATIONS == "search_locations"
    assert server.FIND_CONNECTIONS == "find_connections"
    assert server.SLOW_THRESHOLD_MS == {
        "search_flights": 1000,
        "get_flight_time": 1000,
        "search_locations": 1000,
        "find_connections": 3000,
    }
