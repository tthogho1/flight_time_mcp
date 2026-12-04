"""単体テスト: build_mcp のツール定義（docs/tests/unit/server-tool-runtime.md 3-4）。"""

import inspect
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from flight_time_mcp.server import DESCRIPTIONS, build_mcp
from flight_time_mcp.services.connections import ConnectionService
from flight_time_mcp.services.flights import FlightService
from flight_time_mcp.services.locations import LocationResolver
from tests.unit.server_helpers import connections_result, locations_result, search_result, time_result

TOOLS = {"search_flights", "get_flight_time", "search_locations", "find_connections"}
COMMON_WORDS = [
    "single-day",
    "local times",
    "IATA",
    "ambiguous_location",
    "location_not_found",
    "search_locations",
]


@pytest.fixture
def runtime() -> Mock:
    rt = Mock()
    rt.call = AsyncMock(return_value=search_result(1, 1))
    return rt


@pytest.fixture
async def tools(runtime):
    mcp = build_mcp(runtime)
    return {t.name: t for t in await mcp.list_tools()}


def _prop(tool, name: str) -> dict[str, Any]:
    """プロパティを anyOf（null 許容）も含めて平坦な辞書にする。"""
    prop = dict(tool.input_schema["properties"][name])
    for branch in prop.get("anyOf", []):
        if branch.get("type") != "null":
            for k, v in branch.items():
                prop.setdefault(k, v)
    return prop


def _is_required(tool, name: str) -> bool:
    return name in tool.input_schema.get("required", [])


# --------------------------------------------------------------------------
# UT-RT-030 / 031 / 032 / 033
# --------------------------------------------------------------------------


async def test_ut_rt_030_4つのツールが登録される(tools):
    assert set(tools) == TOOLS
    assert len(tools) == 4
    for name, tool in tools.items():
        assert tool.description
        assert tool.description == DESCRIPTIONS[name]
    for name in ("search_flights", "get_flight_time", "find_connections"):
        for word in COMMON_WORDS:
            assert word in tools[name].description, (name, word)
    assert "find_connections" in tools["search_flights"].description
    assert "find_connections" in tools["get_flight_time"].description


@pytest.mark.parametrize("tool_name", ["search_flights", "get_flight_time", "find_connections"])
async def test_ut_rt_031_location_引数のスキーマ(tools, tool_name):
    tool = tools[tool_name]
    for field in ("origin", "destination"):
        prop = _prop(tool, field)
        assert prop["type"] == "string"
        assert prop["minLength"] == 1
        assert prop["maxLength"] == 100
        assert _is_required(tool, field)
        assert prop.get("description")


async def test_ut_rt_031_search_flights_のスキーマ(tools):
    tool = tools["search_flights"]
    stops = _prop(tool, "include_stops")
    assert stops["type"] == "boolean"
    assert stops["default"] is False
    assert not _is_required(tool, "include_stops")
    assert stops.get("description")

    carrier = _prop(tool, "carrier")
    types = {b.get("type") for b in tool.input_schema["properties"]["carrier"].get("anyOf", [carrier])}
    assert types == {"string", "null"}
    assert carrier["pattern"] == "^[A-Za-z0-9]{2}$"
    assert carrier["default"] is None
    assert not _is_required(tool, "carrier")
    assert carrier.get("description")

    limit = _prop(tool, "limit")
    assert limit["type"] == "integer"
    assert (limit["minimum"], limit["maximum"], limit["default"]) == (1, 200, 50)
    assert not _is_required(tool, "limit")
    assert limit.get("description")


async def test_ut_rt_031_search_locations_のスキーマ(tools):
    tool = tools["search_locations"]
    query = _prop(tool, "query")
    assert query["type"] == "string"
    assert (query["minLength"], query["maxLength"]) == (1, 100)
    assert _is_required(tool, "query")
    assert query.get("description")
    limit = _prop(tool, "limit")
    assert limit["type"] == "integer"
    assert (limit["minimum"], limit["maximum"], limit["default"]) == (1, 50, 10)
    assert not _is_required(tool, "limit")
    assert limit.get("description")


async def test_ut_rt_031_find_connections_のスキーマ(tools):
    tool = tools["find_connections"]
    expected = {
        "min_connection_minutes": (0, 1440, 60),
        "max_connection_minutes": (0, 1440, 360),
        "limit": (1, 50, 10),
    }
    for name, (low, high, default) in expected.items():
        prop = _prop(tool, name)
        assert prop["type"] == "integer"
        assert (prop["minimum"], prop["maximum"], prop["default"]) == (low, high, default)
        assert not _is_required(tool, name)
        assert prop.get("description")


async def test_ut_rt_032_出力スキーマ(tools):
    common = {"status", "data_date", "note"}
    specific = {
        "search_flights": {"flights", "total_count"},
        "get_flight_time": {
            "nonstop_flight_count",
            "min_duration_minutes",
            "max_duration_minutes",
            "median_duration_minutes",
            "fastest_flight",
            "by_airport_pair",
        },
        "search_locations": {"candidates"},
        "find_connections": {"routes", "total_count"},
    }
    for name, tool in tools.items():
        schema = tool.output_schema
        assert schema, name
        props = set(schema["properties"])
        assert common <= props, name
        assert specific[name] <= props, name
        assert "Resolution" not in schema.get("$defs", {}), name


async def test_ut_rt_033_ツールの引数名とサービスのメソッドの引数名が一致する(tools):
    pairs = {
        "search_flights": FlightService.search_flights,
        "get_flight_time": FlightService.get_flight_time,
        "search_locations": LocationResolver.search_locations,
        "find_connections": ConnectionService.find_connections,
    }
    for name, method in pairs.items():
        method_args = set(inspect.signature(method).parameters) - {"self"}
        assert set(tools[name].input_schema["properties"]) == method_args, name


# --------------------------------------------------------------------------
# UT-RT-034 / 035 / 036
# --------------------------------------------------------------------------


async def test_ut_rt_034_search_flights_既定値(runtime):
    mcp = build_mcp(runtime)
    result = await mcp.call_tool("search_flights", {"origin": "TYO", "destination": "LON"})
    runtime.call.assert_awaited_once_with(
        "search_flights",
        {"origin": "TYO", "destination": "LON", "include_stops": False, "carrier": None, "limit": 50},
        runtime.flight_service.search_flights,
    )
    assert result.is_error is False
    assert result.structured_content["status"] == "ok"
    assert result.structured_content["total_count"] == 1


async def test_ut_rt_034_search_flights_指定値(runtime):
    mcp = build_mcp(runtime)
    args = {"origin": "東京", "destination": "LHR", "include_stops": True, "carrier": "JL", "limit": 10}
    await mcp.call_tool("search_flights", dict(args))
    runtime.call.assert_awaited_once_with("search_flights", args, runtime.flight_service.search_flights)


async def test_ut_rt_034_get_flight_time(runtime):
    runtime.call.return_value = time_result(3)
    mcp = build_mcp(runtime)
    result = await mcp.call_tool("get_flight_time", {"origin": "TYO", "destination": "LON"})
    runtime.call.assert_awaited_once_with(
        "get_flight_time",
        {"origin": "TYO", "destination": "LON"},
        runtime.flight_service.get_flight_time,
    )
    assert result.structured_content["nonstop_flight_count"] == 3


async def test_ut_rt_034_search_locations(runtime):
    runtime.call.return_value = locations_result(2)
    mcp = build_mcp(runtime)
    result = await mcp.call_tool("search_locations", {"query": "tokyo"})
    runtime.call.assert_awaited_once_with(
        "search_locations", {"query": "tokyo", "limit": 10}, runtime.resolver.search_locations
    )
    assert len(result.structured_content["candidates"]) == 2


async def test_ut_rt_034_find_connections(runtime):
    runtime.call.return_value = connections_result(1, 4)
    mcp = build_mcp(runtime)
    result = await mcp.call_tool("find_connections", {"origin": "HND", "destination": "SYD"})
    runtime.call.assert_awaited_once_with(
        "find_connections",
        {
            "origin": "HND",
            "destination": "SYD",
            "min_connection_minutes": 60,
            "max_connection_minutes": 360,
            "limit": 10,
        },
        runtime.connection_service.find_connections,
    )
    assert result.structured_content["total_count"] == 4


_BAD_CASES = [
    ("search_flights", {"origin": "TYO", "destination": "LON", "limit": 0}),
    ("search_flights", {"origin": "TYO", "destination": "LON", "limit": 201}),
    ("search_flights", {"origin": "TYO", "destination": "LON", "carrier": "J"}),
    ("search_flights", {"origin": "TYO", "destination": "LON", "carrier": "JLX"}),
    ("search_flights", {"origin": "TYO", "destination": "LON", "carrier": "J-"}),
    ("search_flights", {"origin": "TYO", "destination": "LON", "carrier": ""}),
    ("search_flights", {"origin": "", "destination": "LON"}),
    ("search_flights", {"origin": "a" * 101, "destination": "LON"}),
    ("search_flights", {"origin": "TYO", "destination": "LON", "limit": "abc"}),
    ("search_flights", {"origin": "TYO", "destination": "LON", "include_stops": "maybe"}),
    ("search_flights", {"destination": "LON"}),
    ("search_locations", {"query": ""}),
    ("search_locations", {"query": "tokyo", "limit": 0}),
    ("search_locations", {"query": "tokyo", "limit": 51}),
    ("find_connections", {"origin": "HND", "destination": "SYD", "min_connection_minutes": -1}),
    ("find_connections", {"origin": "HND", "destination": "SYD", "min_connection_minutes": 1441}),
    ("find_connections", {"origin": "HND", "destination": "SYD", "max_connection_minutes": -1}),
    ("find_connections", {"origin": "HND", "destination": "SYD", "max_connection_minutes": 1441}),
    ("find_connections", {"origin": "HND", "destination": "SYD", "limit": 0}),
    ("find_connections", {"origin": "HND", "destination": "SYD", "limit": 51}),
]


@pytest.mark.parametrize(
    ("tool", "args"), _BAD_CASES, ids=[f"{t}-{i}" for i, (t, _) in enumerate(_BAD_CASES)]
)
async def test_ut_rt_035_入力スキーマに違反する呼び出しはサービスに届かない(runtime, tool, args):
    mcp = build_mcp(runtime)
    with pytest.raises(ToolError):
        await mcp.call_tool(tool, args)
    runtime.call.assert_not_awaited()


_HS = {"origin": "HND", "destination": "SYD"}

_GOOD_CASES = [
    ("search_flights", {"origin": "TYO", "destination": "LON", "limit": 1}, "limit", 1),
    ("search_flights", {"origin": "TYO", "destination": "LON", "limit": 200}, "limit", 200),
    ("search_flights", {"origin": "TYO", "destination": "LON", "carrier": "jl"}, "carrier", "jl"),
    ("search_flights", {"origin": "TYO", "destination": "LON", "carrier": "9W"}, "carrier", "9W"),
    ("search_flights", {"origin": "TYO", "destination": "LON", "carrier": None}, "carrier", None),
    ("search_flights", {"origin": "a" * 100, "destination": "LON"}, "origin", "a" * 100),
    ("search_locations", {"query": "a"}, "query", "a"),
    ("search_locations", {"query": "tokyo", "limit": 1}, "limit", 1),
    ("search_locations", {"query": "tokyo", "limit": 50}, "limit", 50),
    ("find_connections", {**_HS, "min_connection_minutes": 0}, "min_connection_minutes", 0),
    ("find_connections", {**_HS, "max_connection_minutes": 1440}, "max_connection_minutes", 1440),
    ("find_connections", {**_HS, "limit": 1}, "limit", 1),
    ("find_connections", {**_HS, "limit": 50}, "limit", 50),
]


@pytest.mark.parametrize(
    ("tool", "args", "key", "value"),
    _GOOD_CASES,
    ids=[f"{t}-{i}" for i, (t, *_rest) in enumerate(_GOOD_CASES)],
)
async def test_ut_rt_036_入力スキーマの境界(runtime, tool, args, key, value):
    runtime.call.return_value = {
        "search_flights": search_result(1, 1),
        "search_locations": locations_result(1),
        "find_connections": connections_result(1, 1),
    }[tool]
    mcp = build_mcp(runtime)
    await mcp.call_tool(tool, dict(args))
    runtime.call.assert_awaited_once()
    passed = runtime.call.await_args.args[1]
    assert passed[key] == value
    assert runtime.call.await_args.args[0] == tool
