"""総合テスト: 乗り継ぎルート探索（docs/tests/system/connections.md）。

対象ケース: ST-CONN-001〜015（要件 O-01 / 4-0）。実データ（S3）と本物の地点マスタを使う。
実行: pytest -m aws tests/system
"""

import re

import pytest

from tests.integration.helpers import tool_error_text
from tests.system.helpers import (
    DATA_DATE,
    FLIGHT_FIELDS,
    TIME_PATTERN,
    candidate_codes,
    flight_numbers,
    mcp_session,
)

pytestmark = pytest.mark.aws

ROUTE_FIELDS = {
    "first_leg",
    "second_leg",
    "connection_airport",
    "connection_minutes",
    "total_duration_minutes",
    "departure_time",
    "arrival_time",
    "arrival_day_offset",
}


def _minutes(hhmm: str) -> int:
    return int(hhmm[:2]) * 60 + int(hhmm[3:])


def _assert_best_route(route):
    """ST-CONN-001 の先頭ルート: JL43（東京→LHR）→ LHR で 90 分 → TP1361、総所要 1120 分。"""
    assert route["first_leg"]["flight_number"] == "JL43"
    assert route["first_leg"]["destination_airport"] == "LHR"
    assert route["connection_airport"] == "LHR"
    assert route["connection_minutes"] == 90
    assert route["second_leg"]["flight_number"] == "TP1361"
    assert route["total_duration_minutes"] == 1120


async def test_st_conn_001_東京からリスボンで乗り継ぎ案が返る(real_server):
    """O-01。実データ: 直行便なし、乗り継ぎ 9 件、最短は JL43 → LHR 90 分 → TP1361（1120 分）。"""
    async with mcp_session(real_server) as c:
        sc = await c.ok("find_connections", origin="東京", destination="リスボン")

    assert sc["status"] == "ok"
    assert sc["total_count"] == 9
    assert sc["data_date"] == DATA_DATE
    _assert_best_route(sc["routes"][0])
    assert (sc["origin"]["code"], sc["origin"]["name_ja"]) == ("TYO", "東京")
    assert (sc["destination"]["code"], sc["destination"]["name_ja"]) == ("LIS", "リスボン")


async def test_st_conn_002_総所要時間の短い順に並ぶ(real_server):
    """O-01。"""
    async with mcp_session(real_server) as c:
        sc = await c.ok("find_connections", origin="東京", destination="リスボン", limit=50)

    keys = [(r["total_duration_minutes"], r["connection_minutes"]) for r in sc["routes"]]
    assert keys == sorted(keys)
    assert sc["routes"][0]["total_duration_minutes"] == 1120


async def test_st_conn_003_総所要時間_乗り継ぎ時間の計算が正しい(real_server):
    """O-01（前提: 時刻の計算）。"""
    async with mcp_session(real_server) as c:
        sc = await c.ok("find_connections", origin="東京", destination="リスボン", limit=10)

    assert sc["routes"]
    for route in sc["routes"]:
        first, second = route["first_leg"], route["second_leg"]
        assert (
            route["total_duration_minutes"]
            == first["duration_minutes"] + route["connection_minutes"] + second["duration_minutes"]
        )
        # 乗り継ぎ時間 = 2 区間目の出発時刻 - 1 区間目の到着時刻（現地時刻、最短 60 分以上）
        expected = (_minutes(second["departure_time"]) - _minutes(first["arrival_time"])) % 1440
        while expected < 60:
            expected += 1440
        assert route["connection_minutes"] == expected
        assert route["departure_time"] == first["departure_time"]
        assert route["arrival_time"] == second["arrival_time"]
    best = sc["routes"][0]
    assert (
        best["first_leg"]["duration_minutes"],
        best["connection_minutes"],
        best["second_leg"]["duration_minutes"],
    ) == (865, 90, 165)
    assert best["total_duration_minutes"] == 865 + 90 + 165


async def test_st_conn_004_既定の乗り継ぎ時間と最大件数10(real_server):
    """O-01（Q-04）。既定: 最短 60・最長 360・最大 10。東京→パリは実データで 23 件（直行便もある）。"""
    async with mcp_session(real_server) as c:
        lisbon = await c.ok("find_connections", origin="東京", destination="リスボン")
        paris = await c.ok("find_connections", origin="東京", destination="パリ")

    assert lisbon["routes"]
    assert all(60 <= r["connection_minutes"] <= 360 for r in lisbon["routes"])
    assert len(paris["routes"]) <= 10
    assert paris["total_count"] > 10
    assert paris["total_count"] == 23
    assert "Nonstop flights exist" in paris["note"]  # 直行便があることの案内


async def test_st_conn_005_乗り継ぎ時間の範囲を指定して絞る(real_server):
    """O-01。"""
    async with mcp_session(real_server) as c:
        narrow = await c.ok(
            "find_connections",
            origin="東京",
            destination="リスボン",
            min_connection_minutes=120,
            max_connection_minutes=240,
            limit=50,
        )
        wide = await c.ok(
            "find_connections",
            origin="東京",
            destination="リスボン",
            min_connection_minutes=0,
            max_connection_minutes=1440,
            limit=50,
        )
        exact = await c.ok(
            "find_connections",
            origin="東京",
            destination="リスボン",
            min_connection_minutes=90,
            max_connection_minutes=90,
            limit=50,
        )

    assert all(120 <= r["connection_minutes"] <= 240 for r in narrow["routes"])
    assert not [r for r in narrow["routes"] if r["connection_minutes"] == 90]
    assert narrow["total_count"] < 9
    assert wide["total_count"] >= 9
    assert exact["routes"]
    assert all(r["connection_minutes"] == 90 for r in exact["routes"])
    assert any(
        (r["first_leg"]["flight_number"], r["connection_airport"], r["second_leg"]["flight_number"])
        == ("JL43", "LHR", "TP1361")
        for r in exact["routes"]
    )


async def test_st_conn_006_最大件数で結果を切る_総件数は保つ(real_server):
    """O-01。"""
    async with mcp_session(real_server) as c:
        full = await c.ok("find_connections", origin="東京", destination="リスボン", limit=50)
        three = await c.ok("find_connections", origin="東京", destination="リスボン", limit=3)
        one = await c.ok("find_connections", origin="東京", destination="リスボン", limit=1)

    assert len(three["routes"]) == 3
    assert three["total_count"] == 9
    assert three["routes"] == full["routes"][:3]
    assert len(one["routes"]) == 1
    assert one["total_count"] == 9
    _assert_best_route(one["routes"][0])
    assert len(full["routes"]) == 9
    assert full["total_count"] == 9


async def test_st_conn_007_ルートごとの出力項目(real_server):
    """O-01。"""
    async with mcp_session(real_server) as c:
        sc = await c.ok("find_connections", origin="東京", destination="リスボン")

    route = sc["routes"][0]
    assert set(route) >= ROUTE_FIELDS
    assert set(route["first_leg"]) >= FLIGHT_FIELDS
    assert set(route["second_leg"]) >= FLIGHT_FIELDS
    assert isinstance(route["connection_minutes"], int)
    assert isinstance(route["total_duration_minutes"], int)
    assert isinstance(route["arrival_day_offset"], int)
    for value in (
        route["departure_time"],
        route["arrival_time"],
        route["first_leg"]["departure_time"],
        route["first_leg"]["arrival_time"],
        route["second_leg"]["departure_time"],
        route["second_leg"]["arrival_time"],
    ):
        assert re.match(TIME_PATTERN, value), value


async def test_st_conn_008_乗り継ぎは1回_同じ空港_別の便名のみ(real_server):
    """O-01（前提: 1 回まで、空港コードで同一性判定）。"""
    async with mcp_session(real_server) as c:
        sc = await c.ok(
            "find_connections",
            origin="東京",
            destination="リスボン",
            min_connection_minutes=0,
            max_connection_minutes=1440,
            limit=50,
        )

    assert sc["routes"]
    for route in sc["routes"]:
        first, second = route["first_leg"], route["second_leg"]
        assert first["stops"] == 0
        assert second["stops"] == 0
        assert first["destination_airport"] == second["origin_airport"] == route["connection_airport"]
        assert route["connection_airport"] not in {"HND", "NRT", "LIS"}
        assert first["origin_airport"] in {"HND", "NRT"}
        assert second["destination_airport"] == "LIS"
        assert first["flight_number"] != second["flight_number"]


async def test_st_conn_009_夜到着_翌朝出発の乗り継ぎと日のずれ(real_server):
    """O-01（前提: 日付またぎ）。実データ: 60〜1440 分で 41 ルート、360 分超 32、翌日つなぎ 19。"""
    async with mcp_session(real_server) as c:
        wide = await c.ok(
            "find_connections",
            origin="東京",
            destination="リスボン",
            min_connection_minutes=60,
            max_connection_minutes=1440,
            limit=50,
        )
        default = await c.ok("find_connections", origin="東京", destination="リスボン", limit=50)

    routes = wide["routes"]
    assert wide["total_count"] == 41
    assert len(routes) == 41
    assert sum(1 for r in routes if r["connection_minutes"] > 360) == 32

    next_day = [
        r
        for r in routes
        if _minutes(r["second_leg"]["departure_time"]) < _minutes(r["first_leg"]["arrival_time"])
    ]
    assert len(next_day) == 19
    for route in routes:
        assert route["connection_minutes"] <= 1440
        first, second = route["first_leg"], route["second_leg"]
        extra_days = (_minutes(first["arrival_time"]) + route["connection_minutes"]) // 1440
        assert (
            route["arrival_day_offset"]
            == first["arrival_day_offset"] + extra_days + second["arrival_day_offset"]
        )
    for route in next_day:
        assert route["arrival_day_offset"] >= 1
    # 既定の最長 360 分のままでは、360 分を超える翌日つなぎのルートは出ない
    assert all(r["connection_minutes"] <= 360 for r in default["routes"])
    assert default["total_count"] < wide["total_count"]


async def test_st_conn_010_地点名で指定しても同じ結果(real_server):
    """O-01, 4-0 地点の指定。"""
    pairs = [("TYO", "LIS"), ("東京", "リスボン"), ("Tokyo", "Lisbon"), ("tyo", "lis")]
    async with mcp_session(real_server) as c:
        results = [await c.ok("find_connections", origin=o, destination=d, limit=50) for o, d in pairs]

    for (origin, destination), sc in zip(pairs, results, strict=True):
        assert sc["total_count"] == 9, (origin, destination)
        _assert_best_route(sc["routes"][0])
        assert sc["routes"] == results[0]["routes"], (origin, destination)


async def test_st_conn_011_範囲外_大小逆転の入力はエラー(real_server):
    """O-01。最短・最長は 0〜1440、最長は最短以上、最大件数は 1〜50。"""
    base = {"origin": "東京", "destination": "リスボン"}
    async with mcp_session(real_server) as c:
        min_negative = await c.error("find_connections", **base, min_connection_minutes=-1)
        min_over = await c.error("find_connections", **base, min_connection_minutes=1441)
        max_over = await c.error("find_connections", **base, max_connection_minutes=1441)
        reversed_range = await c.error(
            "find_connections", **base, min_connection_minutes=300, max_connection_minutes=100
        )
        limit_zero = await c.error("find_connections", **base, limit=0)
        limit_over = await c.error("find_connections", **base, limit=51)
        boundaries = [
            await c.call("find_connections", **base, min_connection_minutes=0, max_connection_minutes=0),
            await c.call(
                "find_connections", **base, min_connection_minutes=1440, max_connection_minutes=1440
            ),
            await c.call("find_connections", **base, limit=1),
            await c.call("find_connections", **base, limit=50),
        ]

    assert "min_connection_minutes" in min_negative
    assert "greater than or equal to 0" in min_negative
    assert "min_connection_minutes" in min_over
    assert "less than or equal to 1440" in min_over
    assert "max_connection_minutes" in max_over
    assert "less than or equal to 1440" in max_over
    assert reversed_range == tool_error_text(
        "find_connections",
        "min_connection_minutes (300) must be less than or equal to max_connection_minutes (100).",
    )
    assert "limit" in limit_zero
    assert "greater than or equal to 1" in limit_zero
    assert "limit" in limit_over
    assert "less than or equal to 50" in limit_over
    for result in boundaries:
        assert not result.is_error, result.text
        assert result.sc["status"] == "ok"


async def test_st_conn_012_地点が決まらない_見つからない(real_server):
    """O-01, 4-0 同名の地点。"""
    async with mcp_session(real_server) as c:
        ambiguous = await c.call("find_connections", origin="Portland", destination="リスボン")
        missing = await c.call("find_connections", origin="東京", destination="zzzzqqq")
        london = await c.call("find_connections", origin="東京", destination="ロンドン")

    assert not ambiguous.is_error
    assert ambiguous.sc["status"] == "ambiguous_location"
    assert candidate_codes(ambiguous.sc["origin"]["candidates"]) >= {"PDX", "PWM"}
    assert ambiguous.sc["routes"] == []
    assert "code" in ambiguous.sc["note"]
    assert not missing.is_error
    assert missing.sc["status"] == "location_not_found"
    assert "search_locations" in missing.sc["note"]
    assert not london.is_error
    assert london.sc["status"] == "ok"
    assert london.sc["destination"]["code"] == "LON"


async def test_st_conn_013_直行便がある区間でも探索する(real_server):
    """O-01。"""
    async with mcp_session(real_server) as c:
        sc = await c.ok("find_connections", origin="東京", destination="LHR", limit=50)

    assert sc["status"] == "ok"
    assert "Nonstop flights exist" in sc["note"]
    assert "search_flights" in sc["note"]
    for route in sc["routes"]:
        assert route["first_leg"]["stops"] == 0
        assert route["second_leg"]["stops"] == 0
        assert route["connection_airport"] not in {"HND", "NRT", "LHR"}
        assert route["first_leg"]["destination_airport"] == route["second_leg"]["origin_airport"]


async def test_st_conn_014_条件に合うルートが0件(real_server):
    """O-01。東京→リスボンを 1〜1 分で探すと 0 件。OKA→リスボンも既定条件で 0 件。"""
    async with mcp_session(real_server) as c:
        tight = await c.call(
            "find_connections",
            origin="東京",
            destination="リスボン",
            min_connection_minutes=1,
            max_connection_minutes=1,
        )
        okinawa = await c.call("find_connections", origin="OKA", destination="リスボン")

    for result in (tight, okinawa):
        assert not result.is_error
        assert result.sc["status"] == "ok"
        assert result.sc["routes"] == []
        assert result.sc["total_count"] == 0
        assert "No connections found" in result.sc["note"]


async def test_st_conn_015_直行便がない区間での案内から乗り継ぎ探索までの通し(real_server):
    """F-01, F-02, O-01。"""
    async with mcp_session(real_server) as c:
        locations = await c.ok("search_locations", query="リスボン")
        flight_time = await c.ok("get_flight_time", origin="東京", destination="リスボン")
        connections = await c.ok("find_connections", origin="東京", destination="リスボン")
        flights = await c.ok("search_flights", origin="東京", destination="LHR")

    assert "LIS" in candidate_codes(locations["candidates"])
    assert flight_time["nonstop_flight_count"] == 0
    assert "find_connections" in flight_time["note"]
    best = connections["routes"][0]
    _assert_best_route(best)
    assert "JL43" in flight_numbers(flights)
    jl43 = next(f for f in flights["flights"] if f["flight_number"] == "JL43")
    assert (jl43["departure_time"], jl43["duration_minutes"]) == ("09:35", 865)
    assert jl43 == best["first_leg"]
