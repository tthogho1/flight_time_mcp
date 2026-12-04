"""総合テスト: 地点検索（docs/tests/system/location-search.md）。

対象ケース: ST-LOC-001〜013, 015（要件 F-03 / 4-0 / 4-3）。ST-LOC-014 は manual のため対象外。
実データ（S3）と同梱の地点マスタ（data/locations）を使う。実行: pytest -m aws tests/system
"""

import itertools

import pytest

from tests.system.helpers import CANDIDATE_FIELDS, DATA_DATE, candidate_codes, mcp_session

pytestmark = pytest.mark.aws

MATCH_RANK = {"code": 1, "exact": 2, "prefix": 3, "partial": 4}


def _top(sc):
    assert sc["candidates"], "no candidates"
    return sc["candidates"][0]


def _by_code(sc, code, type_=None):
    found = [c for c in sc["candidates"] if c["code"] == code and (type_ is None or c["type"] == type_)]
    assert found, f"{code} not in {[(c['type'], c['code']) for c in sc['candidates']]}"
    return found[0]


def _identity(candidate):
    keys = ("type", "code", "city_code", "name_en", "name_ja", "country", "airports")
    return {k: candidate[k] for k in keys}


async def test_st_loc_001_東京_Tokyo_tyoで都市TYOが出る(real_server):
    """F-03, 4-0 地点の指定。"""
    async with mcp_session(real_server) as c:
        results = {q: await c.ok("search_locations", query=q) for q in ("東京", "Tokyo", "tyo")}

    for query, sc in results.items():
        top = _top(sc)
        assert sc["status"] == "ok", query
        assert sc["data_date"] == DATA_DATE, query
        assert (top["type"], top["code"], top["country"]) == ("city", "TYO", "JP"), query
        assert set(top["airports"]) >= {"HND", "NRT"}, query
        assert top["name_en"] == "Tokyo", query
        assert top["name_ja"] == "東京", query
    # 同じ都市の空港は別の候補として並ばない
    separate = [
        c for c in results["東京"]["candidates"] if c["type"] == "airport" and c["code"] in ("HND", "NRT")
    ]
    assert separate == []


async def test_st_loc_002_羽田で空港HNDが出る(real_server):
    """F-03。"""
    async with mcp_session(real_server) as c:
        sc = await c.ok("search_locations", query="羽田")
        flights = await c.ok("search_flights", origin="羽田", destination="LHR")

    top = _top(sc)
    assert (top["type"], top["code"], top["city_code"]) == ("airport", "HND", "TYO")
    assert top["airports"] == ["HND"]
    assert flights["origin"]["code"] == "HND"
    assert flights["origin"]["airports"] == ["HND"]
    assert all(f["origin_airport"] == "HND" for f in flights["flights"])  # 成田発は含まれない


async def test_st_loc_003_成田_Naritaで空港NRTが出る(real_server):
    """F-03, 4-0 地点の指定。"""
    async with mcp_session(real_server) as c:
        results = {q: await c.ok("search_locations", query=q) for q in ("成田", "Narita")}

    for query, sc in results.items():
        top = _top(sc)
        assert (top["type"], top["code"], top["city_code"]) == ("airport", "NRT", "TYO"), query
        assert top["type"] != "city", query


async def test_st_loc_004_空港コード_都市コードで検索する(real_server):
    """F-03。"""
    async with mcp_session(real_server) as c:
        hnd = await c.ok("search_locations", query="HND")
        tyo = await c.ok("search_locations", query="TYO")
        lhr = await c.ok("search_locations", query="LHR")
        hou = await c.ok("search_locations", query="HOU")

    assert (_top(hnd)["type"], _top(hnd)["code"], _top(hnd)["match"]) == ("airport", "HND", "code")
    assert (_top(tyo)["type"], _top(tyo)["code"], _top(tyo)["match"]) == ("city", "TYO", "code")
    assert (_top(lhr)["type"], _top(lhr)["code"], _top(lhr)["city_code"]) == ("airport", "LHR", "LON")
    assert (_top(hou)["type"], _top(hou)["code"]) == ("city", "HOU")  # 都市コードが優先される
    assert set(_top(hou)["airports"]) >= {"IAH", "HOU"}


async def test_st_loc_005_ロンドン_LondonでLONが先頭に出る(real_server):
    """F-03, 4-0 同名の地点。"""
    async with mcp_session(real_server) as c:
        results = {q: await c.ok("search_locations", query=q) for q in ("ロンドン", "London")}
        yxu = await c.ok("search_locations", query="YXU")

    for query, sc in results.items():
        top = _top(sc)
        assert (top["type"], top["code"], top["country"]) == ("city", "LON", "GB"), query
        assert "LHR" in top["airports"], query
    assert (_top(yxu)["type"], _top(yxu)["code"], _top(yxu)["country"]) == ("city", "YXU", "CA")


async def test_st_loc_006_PortlandでPDXとPWMの両方が出る(real_server):
    """F-03, 4-0 同名の地点。"""
    async with mcp_session(real_server) as c:
        sc = await c.ok("search_locations", query="Portland", limit=50)

    assert sc["status"] == "ok"
    assert candidate_codes(sc["candidates"]) >= {"PDX", "PWM"}
    assert _by_code(sc, "PDX")["country"] == "US"
    assert _by_code(sc, "PWM")["country"] == "US"


async def test_st_loc_007_Jakartaで都市JKTが出る(real_server):
    """F-03。"""
    async with mcp_session(real_server) as c:
        sc = await c.ok("search_locations", query="Jakarta")

    jkt = _by_code(sc, "JKT", "city")
    assert set(jkt["airports"]) >= {"CGK", "HLP"}


async def test_st_loc_008_表記ゆれ_大文字小文字_全角_空白を吸収(real_server):
    """F-03, 4-0 地点の照合。"""
    english = ("Tokyo", "TOKYO", "tokyo", "ｔｏｋｙｏ", " Tokyo ")
    code = ("tyo", "ＴＹＯ")
    japanese = ("東京", " 東京 ")
    async with mcp_session(real_server) as c:
        results = {q: await c.ok("search_locations", query=q) for q in (*english, *code, *japanese)}

    # 同じ種類の入力どうしは、結果の内容が完全に同じ
    for group in (english, code, japanese):
        for query in group[1:]:
            assert results[query]["candidates"] == results[group[0]]["candidates"], query
    # すべて、先頭が都市 TYO で、「Tokyo」と同じ地点
    baseline = _identity(_top(results["Tokyo"]))
    for query, sc in results.items():
        assert _top(sc)["type"] == "city", query
        assert _top(sc)["code"] == "TYO", query
        assert _identity(_top(sc)) == baseline, query


async def test_st_loc_009_完全一致_前方一致_部分一致の順で探す(real_server):
    """F-03, 4-0 地点の照合。"""
    async with mcp_session(real_server) as c:
        prefix = await c.ok("search_locations", query="Heath", limit=50)
        full = await c.ok("search_locations", query="Heathrow", limit=50)
        partial = await c.ok("search_locations", query="eathrow", limit=50)

    lhr = _by_code(prefix, "LHR", "airport")
    assert lhr["match"] == "prefix"
    assert {c["match"] for c in prefix["candidates"]} == {"prefix"}

    lhr = _by_code(full, "LHR", "airport")
    assert lhr["match"] == "exact" or (lhr["match"] == "prefix" and lhr["name_en"] == "Heathrow Airport")
    assert len({c["match"] for c in full["candidates"]}) == 1

    lhr = _by_code(partial, "LHR", "airport")
    assert lhr["match"] == "partial"
    assert {c["match"] for c in partial["candidates"]} == {"partial"}


async def test_st_loc_010_候補の出力項目がそろっている(real_server):
    """F-03。"""
    async with mcp_session(real_server) as c:
        tokyo = await c.ok("search_locations", query="東京")
        haneda = await c.ok("search_locations", query="羽田")
        narita = await c.ok("search_locations", query="成田")
        scanned = []
        for query in ("San", "Ma", "Al", "Ba"):
            scanned += (await c.ok("search_locations", query=query, limit=50))["candidates"]

    tyo, hnd, nrt = _top(tokyo), _top(haneda), _top(narita)
    for candidate in (tyo, hnd, nrt):
        assert set(candidate) >= CANDIDATE_FIELDS
    assert tyo["city_code"] == "TYO"
    assert hnd["airports"] == ["HND"]
    for candidate in (tyo, hnd, nrt):
        assert isinstance(candidate["departure_flight_count"], int)
        assert candidate["departure_flight_count"] >= 1
    assert tyo["departure_flight_count"] == hnd["departure_flight_count"] + nrt["departure_flight_count"]
    # 日本語名がない地点では name_ja が null で、英語名は入っている
    without_ja = [c for c in scanned if c["name_ja"] is None]
    assert without_ja, "no candidate without a Japanese name was found in the scanned results"
    assert all(c["name_en"] for c in without_ja)


async def test_st_loc_011_日本の主要空港の日本語名_通称で見つかる(real_server):
    """F-03, 4-3。"""
    expected = {
        "関空": ("KIX", "airport"),
        "伊丹": ("ITM", "airport"),
        "新千歳": ("CTS", "airport"),
        "福岡": ("FUK", None),  # 空港 FUK と都市 FUK が当たり都市にまとまる。仕様書は種別を指定しない
        "大阪": ("OSA", "city"),
        "札幌": ("SPK", "city"),
    }
    async with mcp_session(real_server) as c:
        results = {q: await c.ok("search_locations", query=q) for q in expected}

    for query, (code, type_) in expected.items():
        sc = results[query]
        assert any(
            cand["code"] == code and (type_ is None or cand["type"] == type_) for cand in sc["candidates"]
        ), f"{query}: {code}"
        assert _top(sc)["name_ja"], query


async def test_st_loc_012_該当なしは空の一覧_エラーではない(real_server):
    """F-03。"""
    async with mcp_session(real_server) as c:
        for query in ("zzzzqqq", "서울"):
            result = await c.call("search_locations", query=query)
            assert not result.is_error, query
            assert result.sc["status"] == "ok", query
            assert result.sc["candidates"] == [], query
            assert result.sc["data_date"] == DATA_DATE, query


async def test_st_loc_013_最大件数_文字数の境界と入力エラー(real_server):
    """F-03。limit は 1〜50（既定 10）、query は 1〜100 文字。"""
    async with mcp_session(real_server) as c:
        default = await c.ok("search_locations", query="San")
        one = await c.ok("search_locations", query="San", limit=1)
        fifty = await c.ok("search_locations", query="San", limit=50)
        zero = await c.error("search_locations", query="San", limit=0)
        over = await c.error("search_locations", query="San", limit=51)
        empty = await c.error("search_locations", query="")
        blank = await c.error("search_locations", query="   ")
        too_long = await c.error("search_locations", query="a" * 101)
        edge = await c.call("search_locations", query="a" * 100)

    assert len(default["candidates"]) <= 10
    assert len(one["candidates"]) == 1
    assert len(fifty["candidates"]) <= 50
    assert "limit" in zero
    assert "greater than or equal to 1" in zero
    assert "limit" in over
    assert "less than or equal to 50" in over
    assert "query" in empty
    assert "query" in blank
    assert "query" in too_long
    assert "100" in too_long
    assert not edge.is_error
    assert edge.sc["candidates"] == []


async def test_st_loc_015_並び順_一致度_同じなら便数の多い順(real_server):
    """F-03。"""
    async with mcp_session(real_server) as c:
        sc = await c.ok("search_locations", query="sant", limit=50)

    candidates = sc["candidates"]
    assert len(candidates) > 1
    # 上の段階で見つかれば下の段階は見ないため、一致の種類は prefix だけ
    assert {c["match"] for c in candidates} == {"prefix"}
    ranks = [MATCH_RANK[c["match"]] for c in candidates]
    assert ranks == sorted(ranks)
    for earlier, later in itertools.pairwise(candidates):
        if earlier["match"] == later["match"]:
            assert earlier["departure_flight_count"] >= later["departure_flight_count"]
