"""結合テスト: MCP クライアント経由の 4 ツール呼び出し（docs/tests/integration/mcp-tools-over-http.md）。

対象ケース: IT-MCP-001〜033
"""

import asyncio
import datetime
import json
import re
import socket
import threading
import time

import httpx2
import jsonschema
import pytest
import uvicorn
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from flight_time_mcp.app import create_app
from tests.fixtures.make_integration_fixtures import API_KEY
from tests.integration.helpers import (
    BASE_URL,
    MCP_HEADERS,
    UUID4,
    FakeS3,
    mcp_env,
    port_is_listening,
    raw_tool,
    rpc,
    running_app,
    settings_for,
    tool_error_text,
    wait_health,
)

MSG_N001 = (
    "No nonstop flights found for this route. "
    "Try find_connections, or search_flights with include_stops=true."
)
MSG_N002 = "Nonstop flights exist for this route. Use search_flights to list them."
MSG_N005 = 'Location "Portland" is ambiguous. Choose one of the candidates and retry with its code.'
TOOLS = {"search_flights", "get_flight_time", "search_locations", "find_connections"}
FLIGHT_FIELDS = {
    "carrier",
    "flight_number",
    "origin_airport",
    "origin_terminal",
    "destination_airport",
    "destination_terminal",
    "departure_time",
    "arrival_time",
    "arrival_day_offset",
    "duration_minutes",
    "stops",
    "via_airports",
    "aircraft",
    "distance_miles",
    "codeshares",
}
TYO_LON_FLIGHTS = ["JL43", "NH205", "NH207", "BA6", "NH201"]

# TYO→SIN の乗り継ぎ R1〜R6（1 区間目, 2 区間目）
R1 = ("CX501", "SQ891")
R2 = ("CX501", "SQ893")
R3 = ("CX505", "SQ895")
R4 = ("CX507", "SQ897")
R5 = ("CX507", "SQ895")
R6 = ("NH203", "SQ893")


@pytest.fixture
def tool_settings(ds_oag_path, ds_loc_dir):
    return settings_for(ds_oag_path, ds_loc_dir)


def _codes(items: list[dict]) -> list[str]:
    return [item["code"] for item in items]


def _numbers(sc: dict) -> list[str]:
    return [f["flight_number"] for f in sc["flights"]]


def _pairs(sc: dict) -> list[tuple[str, str]]:
    return [(r["first_leg"]["flight_number"], r["second_leg"]["flight_number"]) for r in sc["routes"]]


def _property(schema: dict, name: str) -> dict:
    """入力スキーマの項目。anyOf（null 許可）なら null 以外の側を返す。"""
    prop = schema["properties"][name]
    if "anyOf" in prop:
        branch = next(b for b in prop["anyOf"] if b.get("type") != "null")
        return {**prop, **branch}
    return prop


# ---------------------------------------------------------------------------
# IT-MCP-001〜004: プロトコル
# ---------------------------------------------------------------------------


async def test_it_mcp_001_initializeとtools_list(tool_settings):
    async with mcp_env(tool_settings) as env:
        init = await env.session.initialize()
        tools = {t.name: t for t in (await env.session.list_tools()).tools}

    assert init.server_info.name == "flight-time-mcp"
    assert set(tools) == TOOLS

    for name, tool in tools.items():
        properties = tool.output_schema["properties"]
        assert {"status", "data_date", "note"} <= set(properties), name

    for name in ("search_flights", "get_flight_time", "find_connections"):
        schema = tools[name].input_schema
        for field in ("origin", "destination"):
            assert _property(schema, field)["minLength"] == 1
            assert _property(schema, field)["maxLength"] == 100
    schema = tools["search_locations"].input_schema
    assert (_property(schema, "query")["minLength"], _property(schema, "query")["maxLength"]) == (1, 100)

    flights = tools["search_flights"].input_schema
    limit = _property(flights, "limit")
    assert (limit["minimum"], limit["maximum"], limit["default"]) == (1, 200, 50)
    pattern = _property(flights, "carrier")["pattern"]
    assert re.fullmatch(pattern, "JL")
    assert not re.fullmatch(pattern, "J")
    assert not re.fullmatch(pattern, "JL1")

    limit = _property(tools["search_locations"].input_schema, "limit")
    assert (limit["minimum"], limit["maximum"], limit["default"]) == (1, 50, 10)
    connections = tools["find_connections"].input_schema
    limit = _property(connections, "limit")
    assert (limit["minimum"], limit["maximum"], limit["default"]) == (1, 50, 10)
    low = _property(connections, "min_connection_minutes")
    assert (low["minimum"], low["maximum"], low["default"]) == (0, 1440, 60)
    high = _property(connections, "max_connection_minutes")
    assert (high["minimum"], high["maximum"], high["default"]) == (0, 1440, 360)

    for name, tool in tools.items():
        description = tool.description
        assert sum(ch.isascii() for ch in description) / len(description) > 0.9, name  # 英語
        assert "2023-01-05" in description, name
        assert "cannot be specified" in description, name  # 日付は指定できない
        assert "code" in description.lower(), name  # コードで指定できる
        assert "japanese" in description.lower(), name  # 日本語・英語の名前で指定できる
    for name in ("search_flights", "get_flight_time"):
        assert "find_connections" in tools[name].description


async def test_it_mcp_002_実ソケットでの接続(logs, capfd, tool_settings):
    logs.configure("INFO")
    app = create_app(tool_settings, exit_on_load_failure=False)
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, log_config=None, access_log=False))
    thread = threading.Thread(target=lambda: asyncio.run(server.serve(sockets=[sock])), daemon=True)
    thread.start()
    auth = {"Authorization": f"Bearer {API_KEY}"}
    try:
        async with httpx2.AsyncClient(base_url=f"http://127.0.0.1:{port}", headers=auth) as client:
            await wait_health(client)
            async with (
                streamable_http_client(f"http://127.0.0.1:{port}/mcp", http_client=client) as (read, write),
                ClientSession(read, write) as session,
            ):
                await session.initialize()
                listed = await session.list_tools()
                result = await session.call_tool("search_locations", {"query": "羽田"})
    finally:
        server.should_exit = True
        thread.join(timeout=15)
        sock.close()

    assert {t.name for t in listed.tools} == TOOLS
    assert result.is_error is False
    assert result.structured_content["status"] == "ok"
    assert [(c["code"], c["type"]) for c in result.structured_content["candidates"]] == [("HND", "airport")]
    assert not thread.is_alive()
    assert not port_is_listening(port)
    assert logs.lines() is not None  # 標準出力は JSON Lines だけ
    assert "HTTP/1.1" not in capfd.readouterr().out  # uvicorn のアクセスログがない


async def test_it_mcp_003_ステートレス動作(tool_settings):
    request = {"name": "search_locations", "arguments": {"query": "TYO"}}
    async with running_app(tool_settings) as env:
        first = await rpc(env.client, "tools/call", request)  # initialize なし
        auth = {"Authorization": f"Bearer {API_KEY}"}
        transport = httpx2.ASGITransport(app=env.app)
        async with httpx2.AsyncClient(transport=transport, base_url=BASE_URL, headers=auth) as other:
            second = await rpc(other, "tools/call", request)

    for response in (first, second):
        assert response.status_code == 200
        result = response.json()["result"]
        assert result["isError"] is False
        assert result["structuredContent"]["status"] == "ok"
        assert "mcp-session-id" not in response.headers
    assert first.json()["result"] == second.json()["result"]


async def test_it_mcp_004_json応答とcontentの一致(tool_settings):
    async with running_app(tool_settings) as env:
        response, result = await raw_tool(
            env.client, "search_flights", {"origin": "東京", "destination": "ロンドン"}
        )

    assert response.headers["content-type"].startswith("application/json")
    assert not response.headers["content-type"].startswith("text/event-stream")
    assert result["content"][0]["type"] == "text"
    assert json.loads(result["content"][0]["text"]) == result["structuredContent"]
    sc = result["structuredContent"]
    assert sc["data_date"] == "2023-01-05"
    assert sc["origin"]["name_ja"] == "東京"
    assert sc["destination"]["name_ja"] == "ロンドン"


# ---------------------------------------------------------------------------
# IT-MCP-005〜011: search_flights
# ---------------------------------------------------------------------------


async def test_it_mcp_005_search_flightsの基本(tool_settings):
    async with mcp_env(tool_settings) as env:
        result = await env.call("search_flights", origin="東京", destination="ロンドン")

    assert result.is_error is False
    sc = result.sc
    assert sc["status"] == "ok"
    assert sc["data_date"] == "2023-01-05"
    assert sc["note"] == ""
    origin, destination = sc["origin"], sc["destination"]
    assert (origin["type"], origin["code"], origin["name_ja"]) == ("city", "TYO", "東京")
    assert set(origin["airports"]) == {"HND", "NRT"}
    assert (destination["type"], destination["code"], destination["name_ja"]) == ("city", "LON", "ロンドン")
    assert origin["candidates"] == []
    assert destination["candidates"] == []
    assert sc["total_count"] == 5
    assert _numbers(sc) == TYO_LON_FLIGHTS
    expected = {
        "carrier": "JL",
        "flight_number": "JL43",
        "origin_airport": "HND",
        "destination_airport": "LHR",
        "departure_time": "09:35",
        "arrival_time": "15:00",
        "arrival_day_offset": 0,
        "duration_minutes": 865,
        "stops": 0,
        "via_airports": [],
        "codeshares": ["BA4603", "LA8911"],
    }
    assert sc["flights"][0].items() >= expected.items()
    assert not [n for n in _numbers(sc) if n.startswith("JL900")]


async def test_it_mcp_006_include_stopsの切り替え(tool_settings):
    async with mcp_env(tool_settings) as env:
        default = await env.call("search_flights", origin="TYO", destination="LON")
        with_stops = await env.call("search_flights", origin="TYO", destination="LON", include_stops=True)

    assert default.sc["total_count"] == 5
    assert all(f["stops"] == 0 for f in default.sc["flights"])
    assert with_stops.sc["total_count"] == 6
    extra = with_stops.sc["flights"][-1]  # 出発時刻順で最後
    assert extra["flight_number"] == "NH203"
    assert extra["origin_airport"] == "NRT"
    assert extra["destination_airport"] == "LHR"
    assert extra["stops"] == 1
    assert extra["via_airports"] == ["HKG"]
    assert extra["duration_minutes"] == 960
    assert extra["arrival_time"] == "19:00"
    assert _numbers(with_stops.sc)[:5] == TYO_LON_FLIGHTS


async def test_it_mcp_007_carrierとlimit(tool_settings):
    async with mcp_env(tool_settings) as env:
        carrier = await env.call("search_flights", origin="TYO", destination="LON", carrier="jl")
        limited = await env.call("search_flights", origin="TYO", destination="LON", limit=2)
        one = await env.call("search_flights", origin="TYO", destination="LON", limit=1)
        wide = await env.call("search_flights", origin="TYO", destination="LON", limit=200)

    assert carrier.sc["total_count"] == 1
    assert _numbers(carrier.sc) == ["JL43"]
    assert _numbers(limited.sc) == ["JL43", "NH205"]
    assert limited.sc["total_count"] == 5
    assert len(one.sc["flights"]) == 1
    assert len(wide.sc["flights"]) == 5
    assert one.is_error is False
    assert wide.is_error is False


async def test_it_mcp_008_search_flightsの入力不正(tool_settings):
    base = {"origin": "TYO", "destination": "LHR"}
    invalid = {
        "a": ({**base, "limit": 0}, "limit"),
        "b": ({**base, "limit": 201}, "limit"),
        "c": ({**base, "carrier": "J"}, "carrier"),
        "d": ({**base, "carrier": "JL1"}, "carrier"),
        "e": ({"destination": "LHR"}, "origin"),
        "f": ({**base, "limit": "abc"}, "limit"),
        "g": ({**base, "origin": ""}, "origin"),
        "h": ({**base, "origin": "   "}, "origin"),
        "i": ({**base, "origin": "a" * 101}, "origin"),
    }
    async with running_app(tool_settings) as env:
        for case, (arguments, field) in invalid.items():
            response, result = await raw_tool(env.client, "search_flights", arguments)
            text = result["content"][0]["text"]
            assert response.status_code == 200, case
            assert result["isError"] is True, case
            assert field in text, case
            for internal in ("SELECT", "Traceback"):
                assert internal not in text, case
            # ファイルパス形式（foo.py / /a/b.py）だけを検出する（pydantic のエラー URL には当たらない）
            assert not re.search(r"\.py\b", text), case
            if case == "h":
                assert text == tool_error_text("search_flights", '"origin" must not be empty.')

        _, result = await raw_tool(env.client, "search_flights", {**base, "origin": "a" * 100})
        assert result["isError"] is False  # 長さ 100 は受理される
        assert result["structuredContent"]["status"] == "location_not_found"


async def test_it_mcp_009_直行便がない区間(tool_settings):
    async with mcp_env(tool_settings) as env:
        nonstop = await env.call("search_flights", origin="TYO", destination="SIN")
        with_stops = await env.call("search_flights", origin="TYO", destination="SIN", include_stops=True)

    for result in (nonstop, with_stops):
        assert result.is_error is False
        assert result.sc["status"] == "ok"
        assert result.sc["total_count"] == 0
        assert result.sc["flights"] == []
    assert nonstop.sc["note"] == MSG_N001
    assert MSG_N001 not in with_stops.sc["note"]


async def test_it_mcp_010_地点が見つからない(tool_settings):
    async with mcp_env(tool_settings) as env:
        origin_missing = await env.call("search_flights", origin="Atlantis", destination="LHR")
        destination_missing = await env.call("search_flights", origin="TYO", destination="Atlantis")
        flight_time = await env.call("get_flight_time", origin="ZZZ", destination="LHR")

    for result in (origin_missing, destination_missing, flight_time):
        assert result.is_error is False
        assert result.sc["status"] == "location_not_found"

    assert origin_missing.sc["flights"] == []
    missing = origin_missing.sc["origin"]
    assert (missing["type"], missing["code"], missing["input"]) == (None, None, "Atlantis")
    assert origin_missing.sc["destination"]["code"] == "LHR"
    assert origin_missing.sc["note"] == 'Location not found: "Atlantis". Use search_locations to look it up.'

    assert destination_missing.sc["flights"] == []
    missing = destination_missing.sc["destination"]
    assert (missing["type"], missing["code"], missing["input"]) == (None, None, "Atlantis")
    assert destination_missing.sc["origin"]["code"] == "TYO"
    assert "Atlantis" in destination_missing.sc["note"]

    sc = flight_time.sc
    assert sc["origin"]["input"] == "ZZZ"
    assert (sc["origin"]["type"], sc["origin"]["code"]) == (None, None)
    for key in ("min_duration_minutes", "max_duration_minutes", "median_duration_minutes", "fastest_flight"):
        assert sc[key] is None
    assert sc["note"] == 'Location not found: "ZZZ". Use search_locations to look it up.'


async def test_it_mcp_011_地点が1つに決まらない(tool_settings):
    async with mcp_env(tool_settings) as env:
        flights = await env.call("search_flights", origin="Portland", destination="LHR")
        routes = await env.call("find_connections", origin="Portland", destination="LHR")

    assert flights.sc["flights"] == []
    assert routes.sc["routes"] == []
    for result in (flights, routes):
        assert result.is_error is False
        assert result.sc["status"] == "ambiguous_location"
        origin = result.sc["origin"]
        assert origin["code"] is None
        assert sorted(_codes(origin["candidates"])) == ["PDX", "PWM"]
        assert all(c["type"] == "city" and c["match"] == "exact" for c in origin["candidates"])
        assert len(origin["candidates"]) <= 10
        assert result.sc["note"] == MSG_N005


# ---------------------------------------------------------------------------
# IT-MCP-012〜014: get_flight_time
# ---------------------------------------------------------------------------


async def test_it_mcp_012_get_flight_timeの集計(tool_settings):
    async with mcp_env(tool_settings) as env:
        result = await env.call("get_flight_time", origin="東京", destination="ロンドン")

    sc = result.sc
    assert sc["status"] == "ok"
    assert sc["nonstop_flight_count"] == 5  # 経由便 NH203（stops=1）は含まれない
    assert sc["min_duration_minutes"] == 865
    assert sc["max_duration_minutes"] == 870
    assert sc["median_duration_minutes"] == 865
    assert sc["fastest_flight"]["flight_number"] == "JL43"
    first, second = sc["by_airport_pair"]  # 便数の多い順
    assert first == {
        "origin_airport": "HND",
        "destination_airport": "LHR",
        "nonstop_flight_count": 3,
        "min_duration_minutes": 865,
        "max_duration_minutes": 870,
        "median_duration_minutes": 865,
    }
    assert second == {
        "origin_airport": "NRT",
        "destination_airport": "LHR",
        "nonstop_flight_count": 2,
        "min_duration_minutes": 865,
        "max_duration_minutes": 870,
        "median_duration_minutes": 868,  # 867.5 の四捨五入
    }


async def test_it_mcp_013_get_flight_timeで直行便が0件(tool_settings):
    async with mcp_env(tool_settings) as env:
        result = await env.call("get_flight_time", origin="TYO", destination="SIN")

    sc = result.sc
    assert result.is_error is False
    assert sc["status"] == "ok"
    assert sc["nonstop_flight_count"] == 0
    for key in ("min_duration_minutes", "max_duration_minutes", "median_duration_minutes", "fastest_flight"):
        assert sc[key] is None
    assert sc["by_airport_pair"] == []
    assert sc["note"] == MSG_N001


async def test_it_mcp_014_get_flight_timeの空港どうしの指定(tool_settings):
    async with mcp_env(tool_settings) as env:
        result = await env.call("get_flight_time", origin="HND", destination="LHR")

    sc = result.sc
    assert (sc["origin"]["type"], sc["origin"]["airports"]) == ("airport", ["HND"])
    assert sc["destination"]["type"] == "airport"
    assert sc["nonstop_flight_count"] == 3
    assert (sc["min_duration_minutes"], sc["max_duration_minutes"], sc["median_duration_minutes"]) == (
        865,
        870,
        865,
    )
    assert len(sc["by_airport_pair"]) == 1
    pair = sc["by_airport_pair"][0]
    assert (pair["origin_airport"], pair["destination_airport"], pair["nonstop_flight_count"]) == (
        "HND",
        "LHR",
        3,
    )


# ---------------------------------------------------------------------------
# IT-MCP-015〜018: search_locations
# ---------------------------------------------------------------------------


async def test_it_mcp_015_search_locationsのコード照合(tool_settings):
    async with mcp_env(tool_settings) as env:
        tyo = await env.call("search_locations", query="TYO")
        hnd = await env.call("search_locations", query="hnd")
        full_width = await env.call("search_locations", query="ＨＮＤ")
        hou = await env.call("search_locations", query="HOU")
        unknown = await env.call("search_locations", query="xyz")

    assert len(tyo.sc["candidates"]) == 1
    city = tyo.sc["candidates"][0]
    assert (city["type"], city["code"], city["city_code"]) == ("city", "TYO", "TYO")
    assert (city["match"], city["country"]) == ("code", "JP")
    assert set(city["airports"]) == {"HND", "NRT"}

    for result in (hnd, full_width):
        assert len(result.sc["candidates"]) == 1
        airport = result.sc["candidates"][0]
        assert (airport["type"], airport["code"], airport["city_code"]) == ("airport", "HND", "TYO")
        assert airport["airports"] == ["HND"]
        assert (airport["match"], airport["departure_flight_count"]) == ("code", 9)

    assert len(hou.sc["candidates"]) == 1
    houston = hou.sc["candidates"][0]
    assert (houston["type"], houston["code"]) == ("city", "HOU")  # 都市コードが空港コードより優先
    assert set(houston["airports"]) == {"IAH", "HOU"}

    assert unknown.is_error is False
    assert unknown.sc["status"] == "ok"
    assert unknown.sc["candidates"] == []


async def test_it_mcp_016_search_locationsの名前照合(tool_settings):
    async with mcp_env(tool_settings) as env:
        results = {
            query: await env.call("search_locations", query=query)
            for query in ("東京", "Tokyo", "成田", "tok", "kyo", "京", "new")
        }

    for query in ("東京", "Tokyo"):
        candidates = results[query].sc["candidates"]
        assert [(c["code"], c["type"], c["match"]) for c in candidates] == [("TYO", "city", "exact")]

    narita = results["成田"].sc["candidates"]
    assert [(c["code"], c["type"], c["match"], c["city_code"]) for c in narita] == [
        ("NRT", "airport", "exact", "TYO")
    ]

    prefix = results["tok"].sc["candidates"]
    assert [(c["code"], c["match"]) for c in prefix] == [("TYO", "prefix")]
    partial = results["kyo"].sc["candidates"]
    assert [(c["code"], c["match"]) for c in partial] == [("TYO", "partial")]

    assert results["京"].sc["status"] == "ok"
    assert results["京"].sc["candidates"] == []  # 部分一致は 2 文字以上のみ

    new = results["new"].sc["candidates"]
    assert {c["code"] for c in new} == {"NYC", "DEL"}
    assert all(c["match"] == "prefix" for c in new)


async def test_it_mcp_017_手作業の別名の優先(tool_settings):
    async with mcp_env(tool_settings) as env:
        japanese = await env.call("search_locations", query="ロンドン")
        english = await env.call("search_locations", query="London")
        flights = await env.call("search_flights", origin="ロンドン", destination="東京")

    assert _codes(japanese.sc["candidates"]) == ["LON"]  # YXU が外される
    assert sorted(_codes(english.sc["candidates"])) == ["LON", "YXU"]
    assert flights.sc["status"] == "ok"  # あいまい扱いにならない
    assert flights.sc["origin"]["code"] == "LON"
    assert flights.sc["flights"] == []
    assert flights.sc["note"] == MSG_N001


async def test_it_mcp_018_search_locationsの入力境界(tool_settings):
    async with mcp_env(tool_settings) as env:
        one = await env.call("search_locations", query="port", limit=1)
        fifty = await env.call("search_locations", query="port", limit=50)
        default = await env.call("search_locations", query="port")
        zero = await env.call("search_locations", query="port", limit=0)
        over = await env.call("search_locations", query="port", limit=51)
        empty = await env.call("search_locations", query="")
        blank = await env.call("search_locations", query="　")
        too_long = await env.call("search_locations", query="a" * 101)

    assert _codes(one.sc["candidates"]) == ["PDX"]  # 同じ種類なら出発便数の多い順、さらにコード順
    for result in (fifty, default):
        assert _codes(result.sc["candidates"]) == ["PDX", "PWM"]
        assert all(c["match"] == "prefix" for c in result.sc["candidates"])
    for result, field in ((zero, "limit"), (over, "limit"), (too_long, "query"), (empty, "query")):
        assert result.is_error is True
        assert field in result.text
    assert blank.is_error is True
    # 全角空白は正規化されて空と判定される
    assert blank.text == tool_error_text("search_locations", '"query" must not be empty.')
    assert "query" in empty.text  # 空文字は入力スキーマ（min_length=1）で SDK が先に拒否する


# ---------------------------------------------------------------------------
# IT-MCP-019〜025: find_connections
# ---------------------------------------------------------------------------


async def test_it_mcp_019_find_connectionsの基本(tool_settings):
    async with mcp_env(tool_settings) as env:
        result = await env.call("find_connections", origin="TYO", destination="SIN")

    sc = result.sc
    assert sc["status"] == "ok"
    assert sc["total_count"] == 6
    assert len(sc["routes"]) == 6
    assert _pairs(sc) == [R1, R3, R6, R4, R5, R2]
    assert [r["total_duration_minutes"] for r in sc["routes"]] == [570, 575, 630, 690, 755, 870]

    r1, r3, _r6, r4, _r5, _r2 = sc["routes"]
    assert (r1["first_leg"]["origin_airport"], r1["first_leg"]["destination_airport"]) == ("HND", "HKG")
    assert (r1["second_leg"]["origin_airport"], r1["second_leg"]["destination_airport"]) == ("HKG", "SIN")
    assert r1["connection_airport"] == "HKG"
    assert r1["connection_minutes"] == 60
    assert r1["first_leg"]["duration_minutes"] + 60 + r1["second_leg"]["duration_minutes"] == 570
    assert (r1["departure_time"], r1["arrival_time"], r1["arrival_day_offset"]) == ("08:00", "16:30", 0)
    assert (r3["connection_minutes"], r3["total_duration_minutes"], r3["arrival_day_offset"]) == (60, 575, 1)
    assert (r4["connection_minutes"], r4["arrival_day_offset"]) == (180, 1)

    for route in sc["routes"]:
        total = route["first_leg"]["duration_minutes"] + route["connection_minutes"]
        assert route["total_duration_minutes"] == total + route["second_leg"]["duration_minutes"]
        for leg in ("first_leg", "second_leg"):
            assert set(route[leg]) == FLIGHT_FIELDS
            assert route[leg]["stops"] == 0


async def test_it_mcp_020_乗り継ぎ時間の境界値(tool_settings):
    async with mcp_env(tool_settings) as env:
        base = {"origin": "TYO", "destination": "SIN", "limit": 50}
        default = await env.call("find_connections", **base)
        min_61 = await env.call("find_connections", **base, min_connection_minutes=61)
        max_359 = await env.call("find_connections", **base, max_connection_minutes=359)
        wide = await env.call(
            "find_connections", **base, min_connection_minutes=60, max_connection_minutes=1440
        )
        exact = await env.call(
            "find_connections", **base, min_connection_minutes=60, max_connection_minutes=60
        )

    assert {R1, R2} <= set(_pairs(default.sc))  # 60 分ちょうどと 360 分ちょうど
    assert R1 not in _pairs(min_61.sc)
    assert R3 not in _pairs(min_61.sc)
    assert R6 in _pairs(min_61.sc)
    assert R2 not in _pairs(max_359.sc)
    assert R1 in _pairs(max_359.sc)

    next_day = next(r for r in wide.sc["routes"] if _pairs({"routes": [r]}) == [("CX505", "SQ897")])
    assert next_day["connection_minutes"] == 1440
    assert next_day["arrival_day_offset"] == 2
    assert all(r["connection_minutes"] <= 1440 for r in wide.sc["routes"])

    assert set(_pairs(exact.sc)) == {R1, R3}

    for result in (default, min_61, max_359, wide, exact):
        assert ("CX503", "SQ893") not in _pairs(result.sc)


async def test_it_mcp_021_乗り継ぎの除外規則(tool_settings):
    async with mcp_env(tool_settings) as env:
        sin = await env.call("find_connections", origin="TYO", destination="SIN", limit=50)
        lon = await env.call("find_connections", origin="TYO", destination="LON", limit=50)

    numbers = {n for pair in _pairs(sin.sc) for n in pair}
    assert not {"JL707", "SQ899"} & numbers  # 経由便は区間に使われない
    assert all(first != second for first, second in _pairs(sin.sc))  # 同じ便名の組み合わせがない

    assert all(first != second for first, second in _pairs(lon.sc))
    assert not any(pair == ("JL1", "NH201") for pair in _pairs(lon.sc))  # 乗り継ぎ空港 NRT が出発地側
    for route in lon.sc["routes"]:
        assert route["first_leg"]["stops"] == 0
        assert route["second_leg"]["stops"] == 0

    for result, ends in ((sin, {"HND", "NRT", "SIN"}), (lon, {"HND", "NRT", "LHR", "LGW"})):
        assert all(r["connection_airport"] not in ends for r in result.sc["routes"])


async def test_it_mcp_022_乗り継ぎのnote(tool_settings):
    async with mcp_env(tool_settings) as env:
        tyo_lon = await env.call("find_connections", origin="TYO", destination="LON")
        lon_sin = await env.call("find_connections", origin="LON", destination="SIN")
        narrow = await env.call(
            "find_connections",
            origin="LON",
            destination="SIN",
            min_connection_minutes=30,
            max_connection_minutes=120,
        )
        tyo_sin = await env.call("find_connections", origin="TYO", destination="SIN")

    assert tyo_lon.is_error is False
    assert tyo_lon.sc["status"] == "ok"
    assert tyo_lon.sc["total_count"] == 2
    assert _pairs(tyo_lon.sc) == [("CX501", "BA27"), ("CX501", "NH203")]
    assert [(r["connection_minutes"], r["total_duration_minutes"]) for r in tyo_lon.sc["routes"]] == [
        (180, 1230),
        (330, 1380),
    ]
    assert tyo_lon.sc["note"] == MSG_N002

    assert lon_sin.sc["total_count"] == 0
    assert lon_sin.sc["routes"] == []
    assert lon_sin.sc["note"] == (
        "No connections found within 60-360 minutes. Try widening the connection window."
    )
    assert narrow.sc["note"].startswith("No connections found within 30-120 minutes.")
    assert tyo_sin.sc["note"] == ""


async def test_it_mcp_023_find_connectionsの入力不正と空港の重なり(tool_settings):
    def args(**overrides):
        return {"origin": "TYO", "destination": "SIN", **overrides}

    invalid = {
        "c": (args(min_connection_minutes=-1), "min_connection_minutes"),
        "d": (args(min_connection_minutes=1441), "min_connection_minutes"),
        "e": (args(max_connection_minutes=1441), "max_connection_minutes"),
        "f": (args(limit=0), "limit"),
        "g": (args(limit=51), "limit"),
    }
    overlapping = {
        "h": (args(destination="HND"), "HND"),
        "i": (args(origin="HND", destination="HND"), "HND"),
    }
    async with running_app(tool_settings) as env:
        response, result = await raw_tool(
            env.client,
            "find_connections",
            args(min_connection_minutes=100, max_connection_minutes=99),
        )
        assert response.status_code == 200
        assert result["isError"] is True
        assert result["content"][0]["text"] == tool_error_text(
            "find_connections",
            "min_connection_minutes (100) must be less than or equal to max_connection_minutes (99).",
        )

        response, result = await raw_tool(
            env.client,
            "find_connections",
            args(min_connection_minutes=100, max_connection_minutes=100),
        )
        assert response.status_code == 200
        assert result["isError"] is False

        for case, (arguments, field) in invalid.items():
            response, result = await raw_tool(env.client, "find_connections", arguments)
            assert response.status_code == 200, case
            assert result["isError"] is True, case
            assert field in result["content"][0]["text"], case

        for case, (arguments, code) in overlapping.items():
            response, result = await raw_tool(env.client, "find_connections", arguments)
            text = result["content"][0]["text"]
            assert response.status_code == 200, case
            assert result["isError"] is True, case
            assert text.startswith(
                tool_error_text(
                    "find_connections", "Origin and destination resolve to overlapping airports ("
                )
            ), case
            assert code in text, case

        response, result = await raw_tool(env.client, "find_connections", args(destination="NYC"))
        assert response.status_code == 200
        assert result["isError"] is False
        assert result["structuredContent"]["status"] == "ok"


async def test_it_mcp_024_find_connectionsで地点が解決できない(tool_settings):
    async with mcp_env(tool_settings) as env:
        origin_missing = await env.call("find_connections", origin="Atlantis", destination="SIN")
        ambiguous = await env.call("find_connections", origin="Portland", destination="SIN")
        destination_missing = await env.call("find_connections", origin="TYO", destination="Atlantis")

    for result in (origin_missing, destination_missing):
        assert result.is_error is False
        assert result.sc["status"] == "location_not_found"
        assert result.sc["routes"] == []
        assert result.sc["total_count"] == 0
        assert result.sc["note"] == 'Location not found: "Atlantis". Use search_locations to look it up.'
    assert ambiguous.sc["status"] == "ambiguous_location"
    assert ambiguous.sc["routes"] == []
    assert sorted(_codes(ambiguous.sc["origin"]["candidates"])) == ["PDX", "PWM"]


async def test_it_mcp_025_find_connectionsのlimitとtotal_count(tool_settings):
    async with mcp_env(tool_settings) as env:
        two = await env.call("find_connections", origin="TYO", destination="SIN", limit=2)
        one = await env.call("find_connections", origin="TYO", destination="SIN", limit=1)
        fifty = await env.call("find_connections", origin="TYO", destination="SIN", limit=50)

    assert _pairs(two.sc) == [R1, R3]
    assert two.sc["total_count"] == 6
    assert _pairs(one.sc) == [R1]
    assert one.sc["total_count"] == 6
    assert len(fifty.sc["routes"]) == 6


# ---------------------------------------------------------------------------
# IT-MCP-026〜027: スキーマ・入力の安全性
# ---------------------------------------------------------------------------


async def test_it_mcp_026_すべての結果がoutput_schemaに適合する(tool_settings):
    calls = [
        ("search_flights", {"origin": "TYO", "destination": "LON"}),
        ("search_flights", {"origin": "TYO", "destination": "SIN"}),
        ("search_flights", {"origin": "Atlantis", "destination": "LHR"}),
        ("search_flights", {"origin": "Portland", "destination": "LHR"}),
        ("get_flight_time", {"origin": "TYO", "destination": "LON"}),
        ("get_flight_time", {"origin": "TYO", "destination": "SIN"}),
        ("get_flight_time", {"origin": "Atlantis", "destination": "LHR"}),
        ("get_flight_time", {"origin": "Portland", "destination": "LHR"}),
        ("search_locations", {"query": "東京"}),
        ("search_locations", {"query": "xyz"}),
        ("find_connections", {"origin": "TYO", "destination": "SIN"}),
        ("find_connections", {"origin": "LON", "destination": "SIN"}),
        ("find_connections", {"origin": "Atlantis", "destination": "SIN"}),
        ("find_connections", {"origin": "Portland", "destination": "SIN"}),
    ]
    async with mcp_env(tool_settings) as env:
        schemas = {t.name: t.output_schema for t in (await env.session.list_tools()).tools}
        results = [(name, await env.call(name, **arguments)) for name, arguments in calls]

    for name, result in results:
        assert result.is_error is False, name
        jsonschema.validate(result.sc, schemas[name])
        datetime.date.fromisoformat(result.sc["data_date"])
        assert result.sc["status"] in {"ok", "location_not_found", "ambiguous_location"}


async def test_it_mcp_027_sqlインジェクション(tool_settings):
    attacks = ["'; DROP TABLE flights; --", "' OR '1'='1", "%", "_", "TYO' OR origin_airport LIKE '%"]
    async with mcp_env(tool_settings) as env:
        before = await env.call("search_flights", origin="東京", destination="ロンドン")
        results = []
        for attack in attacks:
            locations = await env.call("search_locations", query=attack)
            assert locations.is_error is False
            assert locations.sc["candidates"] == []
            results.append(locations)
            for tool in ("search_flights", "get_flight_time", "find_connections"):
                result = await env.call(tool, origin=attack, destination="LHR")
                assert result.is_error is False
                assert result.sc["status"] == "location_not_found"
                results.append(result)
        bad_carrier = await env.call("search_flights", origin="TYO", destination="LON", carrier="J'")
        after = await env.call("search_flights", origin="東京", destination="ロンドン")
        with env.store.cursor() as cur:
            flight_rows = cur.execute("SELECT count(*) FROM flights").fetchone()[0]

    assert bad_carrier.is_error is True  # 入力不正
    for result in [*results, bad_carrier]:
        assert "Internal error" not in result.text
    assert after.sc == before.sc
    assert flight_rows == 23


# ---------------------------------------------------------------------------
# IT-MCP-028〜031: HTTP 層・JSON-RPC
# ---------------------------------------------------------------------------


async def test_it_mcp_028_json_rpcの形式不正(tool_settings):
    async with running_app(tool_settings) as env:
        client = env.client
        invalid_json = await client.post("/mcp", content=b"{not json", headers=MCP_HEADERS)
        no_version = await client.post("/mcp", json={"id": 1, "method": "tools/list"}, headers=MCP_HEADERS)
        unknown_method = await rpc(client, "unknown/method", rpc_id=1)
        unknown_tool = await rpc(client, "tools/call", {"name": "no_such_tool", "arguments": {}})
        bad_accept = await client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            headers={**MCP_HEADERS, "Accept": "text/plain"},
        )
        listing = await rpc(client, "tools/list")

    for response in (invalid_json, no_version):
        assert response.status_code == 400
        assert response.json()["error"]["code"] in (-32700, -32600, -32602)  # MCP SDK 2.3 は -32602
    assert unknown_method.json()["error"]["code"] == -32601
    body = unknown_tool.json()
    assert "error" in body or body["result"]["isError"] is True
    assert bad_accept.status_code == 406

    for response in (invalid_json, no_version, unknown_method, unknown_tool, bad_accept):
        assert UUID4.match(response.headers["X-Request-ID"])
        for internal in ("Traceback", "/Users/"):
            assert internal not in response.text
        assert not re.search(r"\.py\b", response.text)  # ソースファイル名（pydantic の URL は対象外）

    assert listing.status_code == 200
    assert {t["name"] for t in listing.json()["result"]["tools"]} == TOOLS


async def test_it_mcp_029_get_mcpが405(tool_settings):
    async with running_app(tool_settings) as env:
        stream_headers = {"Accept": "text/event-stream"}
        with_key = await env.client.get("/mcp", headers=stream_headers, timeout=5.0)
        without_key = await env.anon.get("/mcp", headers=stream_headers, timeout=5.0)
        listing = await rpc(env.client, "tools/list")

    assert with_key.status_code == 405
    assert with_key.headers["Allow"] == "POST"
    assert with_key.json() == {"code": "method_not_allowed", "message": "Use POST for MCP requests"}
    assert without_key.status_code == 401  # 認証が先
    assert listing.status_code == 200
    assert {t["name"] for t in listing.json()["result"]["tools"]} == TOOLS


async def test_it_mcp_030_通知とping(tool_settings):
    async with running_app(tool_settings) as env:
        notification = await rpc(env.client, "notifications/initialized", rpc_id=None)
        ping = await rpc(env.client, "ping", rpc_id=7)

    assert notification.status_code == 202
    assert notification.content == b""
    assert ping.status_code == 200
    assert ping.json()["result"] == {}


async def test_it_mcp_031_alb相当のhostヘッダー(tool_settings):
    hosts = ["internal-flight-time-mcp-123.ap-northeast-1.elb.amazonaws.com", "localhost"]
    async with running_app(tool_settings) as env:
        responses = [await rpc(env.client, "tools/list", headers={"Host": host}) for host in hosts]

    for response in responses:
        assert response.status_code == 200  # 421 にならない
        assert {t["name"] for t in response.json()["result"]["tools"]} == TOOLS


# ---------------------------------------------------------------------------
# IT-MCP-032〜033
# ---------------------------------------------------------------------------

_CONCURRENT_CALLS = [
    ("search_flights", {"origin": "東京", "destination": "ロンドン"}),
    ("get_flight_time", {"origin": "東京", "destination": "ロンドン"}),
    ("search_locations", {"query": "東京"}),
    ("find_connections", {"origin": "TYO", "destination": "SIN"}),
]


async def test_it_mcp_032_並行呼び出し(tool_settings):
    async with running_app(tool_settings) as env:
        baseline = {}
        for name, arguments in _CONCURRENT_CALLS:
            _, result = await raw_tool(env.client, name, arguments)
            baseline[name] = result["structuredContent"]

        calls = [call for _ in range(10) for call in _CONCURRENT_CALLS]
        started = time.perf_counter()
        responses = await asyncio.gather(*(raw_tool(env.client, name, args) for name, args in calls))
        elapsed = time.perf_counter() - started

    assert len(responses) == 40
    for (name, _), (_, result) in zip(calls, responses, strict=True):
        assert result["isError"] is False
        assert result["structuredContent"] == baseline[name]
    assert elapsed < 10


async def test_it_mcp_033_リクエスト処理中に外部へアクセスしない(
    monkeypatch, network_guard, ds_oag_path, ds_loc_dir
):
    fake = FakeS3(source=ds_oag_path).install(monkeypatch)
    settings = settings_for("s3://test-bucket/oag/data.parquet", ds_loc_dir)
    async with mcp_env(settings) as env:
        s3_calls = len(fake.downloads) + len(fake.client_calls)
        attempts = len(network_guard.attempts)

        results = [await env.call(name, **arguments) for name, arguments in _CONCURRENT_CALLS]

        assert len(fake.downloads) + len(fake.client_calls) == s3_calls
        assert len(network_guard.attempts) == attempts
    for result in results:
        assert result.is_error is False
        assert result.sc["status"] == "ok"
