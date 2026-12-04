"""総合テスト: 区間の便一覧・飛行時間（docs/tests/system/route-lookup.md）。

対象ケース: ST-ROUTE-001〜022（要件 F-01 / F-02 / 4-0）。実データ（S3）と本物の地点マスタを使う。
実行: pytest -m aws tests/system
"""

import re

import pytest

from tests.system.helpers import (
    DATA_DATE,
    FLIGHT_FIELDS,
    TIME_PATTERN,
    candidate_codes,
    flight_numbers,
    mcp_session,
)

pytestmark = pytest.mark.aws

TYO_LHR = {"JL41", "JL43"}
NON_PASSENGER_AIRCRAFT = {"TRN", "BUS", "LCH", "TRS"}


def _by_number(sc):
    return {f["flight_number"]: f for f in sc["flights"]}


def _identity(flight):
    return (
        flight["flight_number"],
        flight["origin_airport"],
        flight["destination_airport"],
        flight["departure_time"],
    )


# ---------------------------------------------------------------------------
# F-01 区間の便一覧
# ---------------------------------------------------------------------------


async def test_st_route_001_東京からLHRの直行便一覧(real_server):
    """F-01。受け入れ条件: search_flights(東京, LHR) で JL41・JL43。"""
    async with mcp_session(real_server) as c:
        sc = await c.ok("search_flights", origin="東京", destination="LHR")
        tools = {t.name: t for t in await c.list_tools()}

    assert sc["status"] == "ok"
    assert sc["total_count"] == 2
    assert set(flight_numbers(sc)) == TYO_LHR
    flights = _by_number(sc)
    assert (flights["JL41"]["departure_time"], flights["JL41"]["arrival_time"]) == ("01:00", "06:25")
    assert (flights["JL43"]["departure_time"], flights["JL43"]["arrival_time"]) == ("09:35", "15:00")
    assert flights["JL41"]["duration_minutes"] == 865
    assert flights["JL43"]["duration_minutes"] == 865
    assert sc["data_date"] == DATA_DATE
    # 「代表的な 1 日のダイヤ」であることは、結果の data_date の説明とツールの説明で示される
    assert "single-day" in tools["search_flights"].description
    assert sc["origin"]["code"] == "TYO"
    assert sc["origin"]["name_ja"] == "東京"
    assert set(sc["origin"]["airports"]) == {"HND", "NRT"}
    assert all(f["carrier"] == "JL" for f in sc["flights"])  # コードシェア先（BA など）の行はない


async def test_st_route_002_便ごとの出力項目と現地時刻(real_server):
    """F-01, 4-0 時刻。"""
    async with mcp_session(real_server) as c:
        sc = await c.ok("search_flights", origin="東京", destination="LHR")

    jl43 = _by_number(sc)["JL43"]
    assert set(jl43) >= FLIGHT_FIELDS  # ターミナルが null でも項目は存在する
    assert jl43["carrier"] == "JL"
    assert jl43["flight_number"] == "JL43"
    assert jl43["destination_airport"] == "LHR"
    assert jl43["departure_time"] == "09:35"
    assert jl43["arrival_time"] == "15:00"
    assert jl43["duration_minutes"] == 865
    assert jl43["stops"] == 0
    assert jl43["via_airports"] == []
    assert isinstance(jl43["codeshares"], list)
    assert re.match(TIME_PATTERN, jl43["departure_time"])
    assert re.match(TIME_PATTERN, jl43["arrival_time"])
    # 日本（UTC+9）発 09:35 + 865 分 = 24:00（日本時間）= 15:00（英国時間, UTC+0）
    departure = int(jl43["departure_time"][:2]) * 60 + int(jl43["departure_time"][3:])
    arrival = int(jl43["arrival_time"][:2]) * 60 + int(jl43["arrival_time"][3:])
    assert (departure + jl43["duration_minutes"] - 9 * 60 - arrival) % 1440 == 0


async def test_st_route_003_出発時刻順の並び(real_server):
    """F-01。"""
    async with mcp_session(real_server) as c:
        seoul = await c.ok("search_flights", origin="TYO", destination="Seoul", limit=50)
        london = await c.ok("search_flights", origin="東京", destination="LHR")

    assert len(seoul["flights"]) == 13
    keys = [(f["departure_time"], f["duration_minutes"]) for f in seoul["flights"]]
    assert keys == sorted(keys)
    numbers = flight_numbers(london)
    assert numbers.index("JL41") < numbers.index("JL43")


async def test_st_route_004_翌日着の便で到着日のずれが出る(real_server):
    """F-01, 4-0 時刻。実データ: TYO→SYD の JL51 18:25→06:20、QF26 22:00→09:50（どちらも +1）。"""
    async with mcp_session(real_server) as c:
        sydney = await c.ok("search_flights", origin="TYO", destination="SYD", limit=200)
        london = await c.ok("search_flights", origin="東京", destination="LHR")

    flights = _by_number(sydney)
    overnight = [f for f in sydney["flights"] if f["arrival_time"] < f["departure_time"]]
    assert overnight
    assert all(f["arrival_day_offset"] == 1 for f in overnight)
    for number, (departure, arrival) in {"JL51": ("18:25", "06:20"), "QF26": ("22:00", "09:50")}.items():
        assert flights[number]["departure_time"] == departure
        assert flights[number]["arrival_time"] == arrival
        assert flights[number]["arrival_day_offset"] == 1
    assert all(f["arrival_day_offset"] == 0 for f in london["flights"])
    assert all(-1 <= f["arrival_day_offset"] <= 2 for f in sydney["flights"])


async def test_st_route_005_既定は直行便のみ_経由便を含める指定(real_server):
    """F-01。"""
    async with mcp_session(real_server) as c:
        nonstop = await c.ok("search_flights", origin="TYO", destination="Seoul", limit=200)
        with_stops = await c.ok(
            "search_flights", origin="TYO", destination="Seoul", include_stops=True, limit=200
        )

    assert nonstop["total_count"] == 13
    assert all(f["stops"] == 0 for f in nonstop["flights"])
    assert with_stops["total_count"] >= nonstop["total_count"]
    assert {_identity(f) for f in with_stops["flights"]} >= {_identity(f) for f in nonstop["flights"]}
    for flight in with_stops["flights"]:
        if flight["stops"] >= 1:
            assert flight["via_airports"]


async def test_st_route_006_航空会社コードでの絞り込み(real_server):
    """F-01。"""
    async with mcp_session(real_server) as c:
        jl = await c.ok("search_flights", origin="東京", destination="LHR", carrier="JL")
        zz = await c.ok("search_flights", origin="東京", destination="LHR", carrier="ZZ")
        too_long = await c.error("search_flights", origin="東京", destination="LHR", carrier="JAL")

    assert set(flight_numbers(jl)) == TYO_LHR
    assert zz["status"] == "ok"
    assert zz["total_count"] == 0
    assert zz["flights"] == []
    assert "carrier" in too_long


async def test_st_route_007_最大件数で結果を切る_総件数は保つ(real_server):
    """F-01。"""
    async with mcp_session(real_server) as c:
        full = await c.ok("search_flights", origin="TYO", destination="Seoul", limit=50)
        five = await c.ok("search_flights", origin="TYO", destination="Seoul", limit=5)
        one = await c.ok("search_flights", origin="TYO", destination="Seoul", limit=1)
        default = await c.ok("search_flights", origin="TYO", destination="Seoul")

    assert len(five["flights"]) == 5
    assert five["total_count"] == 13
    assert five["flights"] == full["flights"][:5]
    assert len(one["flights"]) == 1
    assert one["total_count"] == 13
    assert len(default["flights"]) == 13
    assert default["total_count"] == 13


async def test_st_route_008_最大件数の範囲外はエラー(real_server):
    """F-01。limit の範囲は 1〜200。"""
    async with mcp_session(real_server) as c:
        zero = await c.error("search_flights", origin="東京", destination="LHR", limit=0)
        over = await c.error("search_flights", origin="東京", destination="LHR", limit=201)
        edge = await c.ok("search_flights", origin="東京", destination="LHR", limit=200)

    assert "limit" in zero
    assert "greater than or equal to 1" in zero
    assert "limit" in over
    assert "less than or equal to 200" in over
    assert len(edge["flights"]) == 2


async def test_st_route_009_コードシェア販売便が別の便として並ばない(real_server):
    """F-01, 4-0 対象とする便。"""
    async with mcp_session(real_server) as c:
        sc = await c.ok("search_flights", origin="東京", destination="LHR")

    assert set(flight_numbers(sc)) == TYO_LHR
    for flight in sc["flights"]:
        assert flight["carrier"] == "JL"
        assert isinstance(flight["codeshares"], list)
        assert all(isinstance(name, str) for name in flight["codeshares"])
        assert flight["flight_number"] not in flight["codeshares"]


async def test_st_route_010_陸上交通と貨物の便が混ざらない(real_server):
    """F-01, 4-0 対象とする便。FRA→CGN は元データに陸上輸送だけがあり、0 件になる。"""
    async with mcp_session(real_server) as c:
        results = [
            await c.ok("search_flights", origin=o, destination=d, limit=200)
            for o, d in [("TYO", "Seoul"), ("東京", "LHR"), ("FRA", "CGN")]
        ]

    for sc in results:
        for flight in sc["flights"]:
            assert flight["aircraft"] not in NON_PASSENGER_AIRCRAFT
            assert not re.fullmatch(r"\d{2}F|M\dF", flight["aircraft"]), flight  # 貨物機（…F）
    frankfurt = results[2]
    assert frankfurt["status"] == "ok"
    assert frankfurt["flights"] == []
    assert frankfurt["total_count"] == 0


async def test_st_route_011_地点を名前で指定しても同じ結果(real_server):
    """F-01, 4-0 地点の指定。"""
    async with mcp_session(real_server) as c:
        for origin in ("TYO", "東京", "Tokyo", "tyo"):
            sc = await c.ok("search_flights", origin=origin, destination="LHR")
            assert set(flight_numbers(sc)) == TYO_LHR, origin
            assert sc["total_count"] == 2, origin
        heathrow = await c.ok("search_flights", origin="東京", destination="Heathrow")
        assert set(flight_numbers(heathrow)) == TYO_LHR

        totals = 0
        for origin, code in [("羽田", "HND"), ("成田", "NRT"), ("Narita", "NRT")]:
            sc = await c.ok("search_flights", origin=origin, destination="LHR")
            assert sc["origin"]["code"] == code, origin
            assert sc["origin"]["type"] == "airport", origin
            assert sc["origin"]["airports"] == [code], origin
            assert all(f["origin_airport"] == code for f in sc["flights"]), origin
            if origin != "Narita":
                totals += sc["total_count"]
    assert totals == 2  # HND 発と NRT 発の合計が東京発の 2 便


async def test_st_route_012_表記ゆれ_大文字小文字_全角_空白を吸収(real_server):
    """4-0 地点の指定・照合。"""
    async with mcp_session(real_server) as c:
        for origin in ("TOKYO", "tokyo", "ｔｏｋｙｏ", "ＴＹＯ", " Tokyo ", " 東京 "):
            sc = await c.ok("search_flights", origin=origin, destination="LHR")
            assert sc["origin"]["code"] == "TYO", origin
            assert sc["origin"]["name_ja"] == "東京", origin
            assert set(flight_numbers(sc)) == TYO_LHR, origin


async def test_st_route_013_都市コード指定は都市内の全空港を対象にする(real_server):
    """F-01, 4-0 地点の指定。"""
    async with mcp_session(real_server) as c:
        city = await c.ok("search_flights", origin="TYO", destination="Seoul", limit=200)
        hnd = await c.ok("search_flights", origin="HND", destination="Seoul", limit=200)
        nrt = await c.ok("search_flights", origin="NRT", destination="Seoul", limit=200)

    assert city["total_count"] == 13
    assert {f["origin_airport"] for f in city["flights"]} >= {"HND", "NRT"}
    assert hnd["total_count"] + nrt["total_count"] == city["total_count"]
    assert set(city["origin"]["airports"]) >= {"HND", "NRT"}


async def test_st_route_014_ロンドンは英国のLONに決まる(real_server):
    """4-0 同名の地点。"""
    async with mcp_session(real_server) as c:
        for destination in ("ロンドン", "London"):
            sc = await c.ok("search_flights", origin="TYO", destination=destination)
            assert sc["status"] == "ok", destination
            assert sc["destination"]["code"] == "LON", destination
            assert sc["destination"]["candidates"] == [], destination
            assert set(flight_numbers(sc)) >= TYO_LHR, destination
        yxu = await c.ok("search_flights", origin="TYO", destination="YXU")
        yxu_location = await c.ok("search_locations", query="YXU")

    assert yxu["status"] == "ok"
    assert yxu["destination"]["code"] == "YXU"
    assert yxu["destination"]["type"] == "city"
    assert "YXU" in yxu["destination"]["airports"]
    assert yxu["destination"]["code"] != "LON"
    # 解決結果に国コードの項目はないため、同じ地点を地点検索で引いて国コード CA を確認する
    top = yxu_location["candidates"][0]
    assert (top["type"], top["code"], top["country"]) == ("city", "YXU", "CA")
    assert yxu["total_count"] == 0


async def test_st_route_015_Portlandは候補一覧を返し検索しない(real_server):
    """4-0 地点の指定・同名の地点。"""
    async with mcp_session(real_server) as c:
        ambiguous = await c.call("search_flights", origin="TYO", destination="Portland")
        retry = await c.ok("search_flights", origin="TYO", destination="PDX")

    assert not ambiguous.is_error
    sc = ambiguous.sc
    assert sc["status"] == "ambiguous_location"
    assert candidate_codes(sc["destination"]["candidates"]) >= {"PDX", "PWM"}
    assert sc["flights"] == []
    assert "code" in sc["note"]
    assert retry["status"] == "ok"
    assert retry["destination"]["code"] == "PDX"


async def test_st_route_016_地点が見つからない_入力が不正(real_server):
    """F-01。"""
    async with mcp_session(real_server) as c:
        missing = await c.call("search_flights", origin="zzzzqqq", destination="LHR")
        empty = await c.error("search_flights", origin="", destination="LHR")
        blank = await c.error("search_flights", origin="   ", destination="LHR")
        edge = await c.call("search_flights", origin="a" * 100, destination="LHR")
        too_long = await c.error("search_flights", origin="a" * 101, destination="LHR")
        no_destination = await c.error("search_flights", origin="TYO")

    assert not missing.is_error
    assert missing.sc["status"] == "location_not_found"
    assert "search_locations" in missing.sc["note"]
    assert "origin" in empty
    assert "origin" in blank
    assert not edge.is_error
    assert edge.sc["status"] == "location_not_found"
    assert "origin" in too_long
    assert "100" in too_long
    assert "destination" in no_destination


# ---------------------------------------------------------------------------
# F-02 区間の飛行時間
# ---------------------------------------------------------------------------


async def test_st_route_017_東京からLHRの飛行時間(real_server):
    """F-02。"""
    async with mcp_session(real_server) as c:
        sc = await c.ok("get_flight_time", origin="東京", destination="LHR")

    assert sc["nonstop_flight_count"] == 2
    assert sc["min_duration_minutes"] == 865
    assert sc["max_duration_minutes"] == 865
    assert sc["median_duration_minutes"] == 865
    assert sc["fastest_flight"]["flight_number"] == "JL41"
    assert sc["fastest_flight"]["departure_time"] == "01:00"
    assert sc["fastest_flight"]["arrival_time"] == "06:25"
    assert sc["data_date"] == DATA_DATE
    assert sum(p["nonstop_flight_count"] for p in sc["by_airport_pair"]) == 2


async def test_st_route_018_TYOからSeoulの飛行時間の集計と内訳(real_server):
    """F-02。"""
    async with mcp_session(real_server) as c:
        sc = await c.ok("get_flight_time", origin="TYO", destination="Seoul")
        # 経由便を含めても、この結果は変わらない
        await c.ok("search_flights", origin="TYO", destination="Seoul", include_stops=True, limit=200)
        again = await c.ok("get_flight_time", origin="TYO", destination="Seoul")

    assert sc["nonstop_flight_count"] == 13
    assert (sc["min_duration_minutes"], sc["max_duration_minutes"], sc["median_duration_minutes"]) == (
        140,
        185,
        160,
    )
    pairs = sc["by_airport_pair"]
    assert pairs
    counts = [p["nonstop_flight_count"] for p in pairs]
    assert counts == sorted(counts, reverse=True)
    assert sum(counts) == 13
    assert min(p["min_duration_minutes"] for p in pairs) == sc["min_duration_minutes"]
    assert max(p["max_duration_minutes"] for p in pairs) == sc["max_duration_minutes"]
    assert again == sc


async def test_st_route_019_直行便がない区間の飛行時間(real_server):
    """F-02。"""
    async with mcp_session(real_server) as c:
        sc = await c.ok("get_flight_time", origin="東京", destination="リスボン")

    assert sc["status"] == "ok"
    assert sc["nonstop_flight_count"] == 0
    assert sc["min_duration_minutes"] is None
    assert sc["max_duration_minutes"] is None
    assert sc["median_duration_minutes"] is None
    assert sc["fastest_flight"] is None
    assert "find_connections" in sc["note"]


async def test_st_route_020_空港どうしの指定で内訳が1件(real_server):
    """F-02。HND→ICN に直行便がなければ、TYO→Seoul の内訳で最も便数の多い空港ペアにする。"""
    async with mcp_session(real_server) as c:
        sc = await c.ok("get_flight_time", origin="HND", destination="ICN")
        if sc["nonstop_flight_count"] == 0:
            city = await c.ok("get_flight_time", origin="TYO", destination="Seoul")
            top = city["by_airport_pair"][0]
            sc = await c.ok(
                "get_flight_time", origin=top["origin_airport"], destination=top["destination_airport"]
            )

    assert sc["nonstop_flight_count"] > 0
    assert len(sc["by_airport_pair"]) == 1
    pair = sc["by_airport_pair"][0]
    assert pair["nonstop_flight_count"] == sc["nonstop_flight_count"]
    assert pair["min_duration_minutes"] == sc["min_duration_minutes"]
    assert pair["max_duration_minutes"] == sc["max_duration_minutes"]
    assert pair["median_duration_minutes"] == sc["median_duration_minutes"]


async def test_st_route_021_地点名で指定した飛行時間(real_server):
    """F-02, 4-0 地点の指定。"""
    async with mcp_session(real_server) as c:
        for origin in ("Tokyo", "東京", "tyo"):
            sc = await c.ok("get_flight_time", origin=origin, destination="Seoul")
            assert sc["nonstop_flight_count"] == 13, origin
            assert (
                sc["min_duration_minutes"],
                sc["max_duration_minutes"],
                sc["median_duration_minutes"],
            ) == (140, 185, 160), origin
        london = await c.ok("get_flight_time", origin="東京", destination="ロンドン")

    assert london["nonstop_flight_count"] == 2
    assert london["min_duration_minutes"] == 865
    assert london["destination"]["code"] == "LON"


async def test_st_route_022_飛行時間でも地点が決まらない_見つからない(real_server):
    """F-02, 4-0 同名の地点。"""
    async with mcp_session(real_server) as c:
        ambiguous = await c.call("get_flight_time", origin="Portland", destination="TYO")
        missing = await c.call("get_flight_time", origin="zzzzqqq", destination="TYO")

    assert not ambiguous.is_error
    assert ambiguous.sc["status"] == "ambiguous_location"
    assert candidate_codes(ambiguous.sc["origin"]["candidates"]) >= {"PDX", "PWM"}
    assert ambiguous.sc["min_duration_minutes"] is None
    assert "code" in ambiguous.sc["note"]
    assert not missing.is_error
    assert missing.sc["status"] == "location_not_found"
    assert "search_locations" in missing.sc["note"]
