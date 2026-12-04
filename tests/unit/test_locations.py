"""単体テスト: LocationResolver（docs/tests/unit/location-resolver.md）。"""

from datetime import date

import pytest

from flight_time_mcp.data.master import LocationMasterLoader
from flight_time_mcp.data.store import DataStore, LoadStats
from flight_time_mcp.errors import DataNotReadyError, InvalidArgumentError
from flight_time_mcp.models import LocationCandidate, LocationType, MatchType, ResultStatus
from flight_time_mcp.services import locations
from flight_time_mcp.services.locations import LocationResolver, _merge_and_sort
from tests.fixtures.make_fixtures import FX_ALIASES, write_master, write_spring_master


@pytest.fixture
def resolver(master_store) -> LocationResolver:
    return LocationResolver(master_store)


def _store_from(directory) -> DataStore:
    store = DataStore()
    with store.loading_cursor() as cur:
        rows = LocationMasterLoader().load(cur, directory)
    store.mark_ready(LoadStats(data_date=date(2023, 1, 5), flight_rows=0, location_rows=rows, elapsed_ms=0))
    return store


def _codes(candidates: list[LocationCandidate]) -> list[str]:
    return [c.code for c in candidates]


def _search(resolver: LocationResolver, q: str, limit: int = 10) -> list[LocationCandidate]:
    return resolver.search_locations(q, limit).candidates


# --------------------------------------------------------------------------
# 3-1. コードとしての照合
# --------------------------------------------------------------------------


@pytest.mark.parametrize("q", ["TYO", "tyo", "Tyo", "ＴＹＯ", " tyo "])
def test_ut_loc_001_都市コードに一致する(resolver, q):
    result = resolver.search_locations(q, limit=10)
    assert result.status == ResultStatus.OK
    assert len(result.candidates) == 1
    c = result.candidates[0]
    assert c.type == LocationType.CITY
    assert c.code == "TYO"
    assert c.city_code == "TYO"
    assert c.name_en == "Tokyo"
    assert c.name_ja == "東京"
    assert c.country == "JP"
    assert c.airports == ["HND", "NRT"]
    assert c.departure_flight_count == 160
    assert c.match == MatchType.CODE


@pytest.mark.parametrize("q", ["nrt", "HND", "iah", "Lhr"])
def test_ut_loc_002_空港コードに一致する(resolver, q):
    candidates = _search(resolver, q)
    assert len(candidates) == 1
    c = candidates[0]
    assert c.type == LocationType.AIRPORT
    assert c.code == q.upper()
    assert c.airports == [q.upper()]
    assert c.match == MatchType.CODE
    if q == "nrt":
        assert c.city_code == "TYO"
        assert c.name_en == "Narita International Airport"
        assert c.name_ja == "成田国際空港"
        assert c.departure_flight_count == 60
        assert c.country == "JP"


def test_ut_loc_003_コードが都市と空港の両方にあれば都市を優先する(resolver):
    hou = _search(resolver, "hou")
    assert len(hou) == 1
    assert hou[0].type == LocationType.CITY
    assert hou[0].match == MatchType.CODE
    assert hou[0].airports == ["IAH", "HOU"]
    assert hou[0].departure_flight_count == 90

    syd = _search(resolver, "SYD")
    assert len(syd) == 1
    assert syd[0].type == LocationType.CITY
    assert syd[0].match == MatchType.CODE
    assert syd[0].airports == ["SYD"]
    assert syd[0].departure_flight_count == 40
    assert all(c.type != LocationType.AIRPORT for c in hou + syd)


def test_ut_loc_004_空港を持たない都市(resolver):
    zzz = _search(resolver, "zzz")
    assert len(zzz) == 1
    c = zzz[0]
    assert c.type == LocationType.CITY
    assert c.code == "ZZZ"
    assert c.name_ja is None
    assert c.airports == []
    assert c.departure_flight_count == 0
    assert c.match == MatchType.CODE

    res = resolver.resolve("ZZZ")
    assert res.status == ResultStatus.OK
    assert res.location.airports == []

    osa = _search(resolver, "osa")
    assert len(osa) == 1
    assert osa[0].airports == []
    assert osa[0].name_ja == "大阪"


def test_ut_loc_005_コードに一致しない英字3文字は名前として照合する(resolver):
    new = _search(resolver, "new")
    assert _codes(new) == ["NYC", "DEL"]
    assert all(c.type == LocationType.CITY and c.match == MatchType.PREFIX for c in new)
    assert _search(resolver, "abc") == []


@pytest.mark.parametrize("q", ["hn1", "tyoo", "zq", "ＴＹＯ１"])
def test_ut_loc_006_コードの形式でない入力は名前として扱う(resolver, q):
    assert _search(resolver, q) == []
    assert resolver.resolve(q).status == ResultStatus.LOCATION_NOT_FOUND


# --------------------------------------------------------------------------
# 3-2. 名前としての照合
# --------------------------------------------------------------------------


@pytest.mark.parametrize("q", ["tokyo", "TOKYO", "ＴＯＫＹＯ", "  Tokyo  ", "東京"])
def test_ut_loc_010_完全一致(resolver, q):
    candidates = _search(resolver, q)
    assert len(candidates) == 1
    c = candidates[0]
    assert c.type == LocationType.CITY
    assert c.code == "TYO"
    assert c.match == MatchType.EXACT
    assert c.airports == ["HND", "NRT"]


def test_ut_loc_011_日本語の空港名と成田は空港に解決される(resolver):
    cases = (("成田", "NRT"), ("narita", "NRT"), ("羽田", "HND"), ("ヒースロー", "LHR"), ("hobby", "HOU"))
    for q, code in cases:
        res = resolver.resolve(q)
        assert res.status == ResultStatus.OK, q
        assert res.location.type == LocationType.AIRPORT, q
        assert res.location.code == code, q
        assert res.location.airports == [code], q


def test_ut_loc_012_完全一致が見つかれば前方部分一致は試さない(resolver):
    candidates = _search(resolver, "tokyo")
    assert len(candidates) == 1
    assert candidates[0].code == "TYO"
    assert candidates[0].type == LocationType.CITY
    assert candidates[0].match == MatchType.EXACT
    assert "HND" not in _codes(candidates)


def test_ut_loc_013_完全一致で手作業の別名があればそれだけ残す(resolver):
    candidates = _search(resolver, "ロンドン")
    assert len(candidates) == 1
    c = candidates[0]
    assert c.code == "LON"
    assert c.type == LocationType.CITY
    assert c.match == MatchType.EXACT
    assert c.airports == ["LHR", "LGW"]
    assert "YXU" not in _codes(candidates)
    res = resolver.resolve("ロンドン")
    assert res.status == ResultStatus.OK
    assert res.location.code == "LON"


def test_ut_loc_014_手作業の別名がなければ完全一致の候補はすべて残る(resolver):
    res = resolver.resolve("london")
    assert res.status == ResultStatus.AMBIGUOUS_LOCATION
    assert res.location.code is None
    assert _codes(res.location.candidates) == ["LON", "YXU"]
    assert [c.departure_flight_count for c in res.location.candidates] == [120, 5]
    assert all(c.match == MatchType.EXACT for c in res.location.candidates)

    result = resolver.search_locations("London", 10)
    assert result.status == ResultStatus.OK
    assert _codes(result.candidates) == ["LON", "YXU"]


def test_ut_loc_015_手作業の別名で絞るのは完全一致の段階だけ(resolver):
    res = resolver.resolve("ロンド")
    assert res.status == ResultStatus.AMBIGUOUS_LOCATION
    assert _codes(res.location.candidates) == ["LON", "YXU"]
    assert all(c.type == LocationType.CITY for c in res.location.candidates)
    assert all(c.match == MatchType.PREFIX for c in res.location.candidates)


def test_ut_loc_016_手作業の別名が複数の候補にある場合はすべて残る(tmp_path):
    directory = write_master(
        tmp_path / "m",
        cities=[(c, "US", f"Springfield {c}", "") for c in ("AA1", "AA2", "AA3")],
        aliases=[
            ("springfield", "springfield", "city", "AA1", "manual"),
            ("springfield", "springfield", "city", "AA2", "manual"),
            ("springfield", "springfield", "city", "AA3", "wikidata"),
        ],
    )
    res = LocationResolver(_store_from(directory)).resolve("springfield")
    assert res.status == ResultStatus.AMBIGUOUS_LOCATION
    assert _codes(res.location.candidates) == ["AA1", "AA2"]
    assert "AA3" not in _codes(res.location.candidates)


def test_ut_loc_017_空港と都市への統合(resolver):
    res = resolver.resolve("sydney")
    assert res.status == ResultStatus.OK
    assert res.location.type == LocationType.CITY
    assert res.location.code == "SYD"
    assert res.location.airports == ["SYD"]


def test_ut_loc_020_前方一致は都市に統合され便数の降順に並ぶ(resolver):
    candidates = _search(resolver, "new")
    assert _codes(candidates) == ["NYC", "DEL"]
    assert all(c.type == LocationType.CITY and c.match == MatchType.PREFIX for c in candidates)
    assert candidates[0].departure_flight_count == 130
    assert candidates[0].airports == ["JFK", "EWR"]
    assert candidates[1].departure_flight_count == 35
    assert "EWR" not in _codes(candidates)


def test_ut_loc_021_前方一致で都市名と空港名の両方に当たっても都市1件(resolver):
    res = resolver.resolve("toky")
    assert res.status == ResultStatus.OK
    assert res.location.code == "TYO"
    assert res.location.type == LocationType.CITY


def test_ut_loc_022_都市が候補にない空港は統合されず残る(resolver):
    heath = resolver.resolve("heath")
    assert heath.status == ResultStatus.OK
    assert heath.location.type == LocationType.AIRPORT
    assert heath.location.code == "LHR"
    assert heath.location.airports == ["LHR"]

    k = _search(resolver, "k")
    assert _codes(k) == ["JFK"]
    assert k[0].type == LocationType.AIRPORT
    assert k[0].match == MatchType.PREFIX
    res = resolver.resolve("k")
    assert res.status == ResultStatus.OK
    assert res.location.type == LocationType.AIRPORT
    assert res.location.code == "JFK"


def test_ut_loc_023_前方一致_日本語(resolver):
    res = resolver.resolve("東")
    assert res.status == ResultStatus.OK
    assert res.location.code == "TYO"
    assert _search(resolver, "東")[0].match == MatchType.PREFIX


def test_ut_loc_024_前方一致で見つかれば部分一致は試さない(resolver):
    candidates = _search(resolver, "ne")
    assert _codes(candidates) == ["NYC", "DEL"]
    assert "SYD" not in _codes(candidates)
    assert all(c.match == MatchType.PREFIX for c in candidates)


@pytest.mark.parametrize(
    ("q", "expected"),
    [("york", ["NYC"]), ("ew", ["NYC", "DEL"]), ("yo", ["TYO", "NYC"])],
)
def test_ut_loc_030_部分一致(resolver, q, expected):
    candidates = _search(resolver, q)
    assert _codes(candidates) == expected
    assert all(c.match == MatchType.PARTIAL for c in candidates)
    if q == "york":
        assert candidates[0].type == LocationType.CITY


def test_ut_loc_031_部分一致で都市が候補にない空港は統合されず残る(resolver):
    res = resolver.resolve("kingsford")
    assert res.status == ResultStatus.OK
    assert res.location.type == LocationType.AIRPORT
    assert res.location.code == "SYD"
    assert res.location.airports == ["SYD"]
    candidates = _search(resolver, "kingsford")
    assert candidates[0].city_code == "SYD"


@pytest.mark.parametrize("q", ["y", "京", "-", "."])
def test_ut_loc_032_部分一致は1文字では行わない(resolver, q):
    assert resolver.resolve(q).status == ResultStatus.LOCATION_NOT_FOUND
    assert _search(resolver, q) == []


@pytest.mark.parametrize(
    "q",
    ["xyz123", "a" * 1000, "✈🛫", "<script>alert(1)</script>", "tokyo​"],
)
def test_ut_loc_033_該当なし_特殊な入力(resolver, q):
    assert resolver.resolve(q).status == ResultStatus.LOCATION_NOT_FOUND
    assert _search(resolver, q) == []


@pytest.mark.parametrize(
    "q",
    ["tokyo'; DROP TABLE airports; --", "' OR '1'='1", "%%", "__", "to_yo", "t%o"],
)
def test_ut_loc_034_sql_like_の特殊文字はリテラルとして扱われる(master_store, q):
    resolver = LocationResolver(master_store)
    assert _search(resolver, q) == []
    assert resolver.resolve(q).status == ResultStatus.LOCATION_NOT_FOUND
    with master_store.cursor() as cur:
        assert cur.execute("SELECT count(*) FROM airports").fetchone()[0] == 17
        assert cur.execute("SELECT count(*) FROM location_aliases").fetchone()[0] == len(FX_ALIASES)


# --------------------------------------------------------------------------
# 3-3. 並べ替え・統合・候補の項目
# --------------------------------------------------------------------------


def test_ut_loc_040_並べ替えは便数の降順からコード順(resolver):
    assert _codes(_search(resolver, "london")) == ["LON", "YXU"]
    portland = _search(resolver, "portland")
    assert _codes(portland) == ["PDX", "PWM"]
    assert all(c.type == LocationType.CITY and c.match == MatchType.EXACT for c in portland)


@pytest.mark.parametrize(
    ("q", "airports", "count"),
    [
        ("TYO", ["HND", "NRT"], 160),
        ("NYC", ["JFK", "EWR"], 130),
        ("hou", ["IAH", "HOU"], 90),
        ("LON", ["LHR", "LGW"], 120),
    ],
)
def test_ut_loc_041_都市の便数と空港の並び(resolver, q, airports, count):
    candidates = _search(resolver, q)
    assert len(candidates) == 1
    assert candidates[0].airports == airports
    assert candidates[0].departure_flight_count == count


def _candidate(type_: LocationType, code: str, city_code: str, match: MatchType, count: int = 1):
    return LocationCandidate(
        type=type_,
        code=code,
        city_code=city_code,
        name_en=None,
        name_ja=None,
        country="US",
        airports=[code] if type_ == LocationType.AIRPORT else [],
        departure_flight_count=count,
        match=match,
    )


def test_ut_loc_042_merge_and_sort_match_の順位による並べ替え():
    candidates = [
        _candidate(LocationType.AIRPORT, "AAA", "AAA", MatchType.PARTIAL, 1),
        _candidate(LocationType.AIRPORT, "BBB", "BBB", MatchType.PREFIX, 500),
        _candidate(LocationType.AIRPORT, "CCC", "CCC", MatchType.EXACT, 10),
        _candidate(LocationType.AIRPORT, "DDD", "DDD", MatchType.CODE, 5),
    ]
    assert _codes(_merge_and_sort(candidates)) == ["DDD", "CCC", "BBB", "AAA"]
    assert [m.rank for m in (MatchType.CODE, MatchType.EXACT, MatchType.PREFIX, MatchType.PARTIAL)] == [
        1,
        2,
        3,
        4,
    ]


def test_ut_loc_043_merge_and_sort_重複の除去と空港の統合():
    hnd = _candidate(LocationType.AIRPORT, "HND", "TYO", MatchType.EXACT)
    candidates = [
        _candidate(LocationType.CITY, "TYO", "TYO", MatchType.EXACT),
        hnd,
        hnd.model_copy(),
        _candidate(LocationType.AIRPORT, "LHR", "LON", MatchType.EXACT),
        _candidate(LocationType.CITY, "HOU", "HOU", MatchType.EXACT),
        _candidate(LocationType.AIRPORT, "HOU", "HOU", MatchType.EXACT),
    ]
    merged = _merge_and_sort(candidates)
    keys = [(c.type.value, c.code) for c in merged]
    assert set(keys) == {("city", "TYO"), ("airport", "LHR"), ("city", "HOU")}
    assert len(keys) == len(set(keys))
    assert _merge_and_sort([]) == []


def test_ut_loc_044_候補の項目の対応(resolver):
    zzz = _search(resolver, "zed town")
    assert len(zzz) == 1
    c = zzz[0]
    assert (c.type, c.code, c.city_code) == (LocationType.CITY, "ZZZ", "ZZZ")
    assert c.name_en == "Zed Town"
    assert c.name_ja is None
    assert c.country == "ZZ"
    assert c.airports == []
    assert c.departure_flight_count == 0
    assert c.match == MatchType.EXACT

    jfk = _search(resolver, "jfk")
    assert len(jfk) == 1
    j = jfk[0]
    assert (j.type, j.code, j.city_code) == (LocationType.AIRPORT, "JFK", "NYC")
    assert j.name_en == "John F Kennedy International Airport"
    assert j.name_ja == "ジョン・F・ケネディ国際空港"
    assert j.country == "US"
    assert j.airports == ["JFK"]
    assert j.departure_flight_count == 80
    assert j.match == MatchType.CODE


# --------------------------------------------------------------------------
# 3-4. search_locations
# --------------------------------------------------------------------------


def test_ut_loc_050_結果の構造(resolver):
    found = resolver.search_locations("tokyo", 10)
    missing = resolver.search_locations("存在しない地名", 10)
    for result in (found, missing):
        assert result.status == ResultStatus.OK
        assert result.data_date == date(2023, 1, 5)
        assert result.note == ""
    assert len(found.candidates) == 1
    assert missing.candidates == []
    assert found.result_count() == len(found.candidates)
    assert missing.result_count() == 0


@pytest.mark.parametrize(("limit", "expected"), [(1, 1), (2, 2), (3, 2), (50, 2)])
def test_ut_loc_051_limit_による切り詰め(resolver, limit, expected):
    candidates = _search(resolver, "london", limit)
    assert len(candidates) == expected
    if limit == 1:
        assert candidates[0].code == "LON"


@pytest.mark.parametrize("q", ["", " ", "　", "\t\n"])
def test_ut_loc_052_空文字空白だけのクエリ(resolver, q):
    with pytest.raises(InvalidArgumentError) as exc_info:
        resolver.search_locations(q, 10)
    assert str(exc_info.value) == '"query" must not be empty.'


def test_ut_loc_053_データが未読み込み():
    resolver = LocationResolver(DataStore())
    with pytest.raises(DataNotReadyError):
        resolver.search_locations("tokyo", 10)
    with pytest.raises(DataNotReadyError):
        resolver.resolve("tokyo")


@pytest.mark.parametrize("q", ["tokyo", "london", "ロンドン", "new", "abc", "hou"])
def test_ut_loc_054_search_locations_と_resolve_は同じ照合を使う(resolver, q):
    searched = resolver.search_locations(q, 50).candidates
    res = resolver.resolve(q)
    if res.status == ResultStatus.OK:
        loc = res.location
        assert len(searched) == 1
        assert (searched[0].type, searched[0].code) == (loc.type, loc.code)
        assert searched[0].airports == loc.airports
    elif res.status == ResultStatus.AMBIGUOUS_LOCATION:
        assert searched == res.location.candidates
    else:
        assert searched == []


# --------------------------------------------------------------------------
# 3-5. resolve
# --------------------------------------------------------------------------


def test_ut_loc_060_解決できた場合(resolver):
    tokyo = resolver.resolve("tokyo")
    assert tokyo.status == ResultStatus.OK
    loc = tokyo.location
    assert loc.input == "tokyo"
    assert loc.type == LocationType.CITY
    assert loc.code == "TYO"
    assert loc.name_en == "Tokyo"
    assert loc.name_ja == "東京"
    assert loc.airports == ["HND", "NRT"]
    assert loc.candidates == []

    hnd = resolver.resolve("HND").location
    assert hnd.type == LocationType.AIRPORT
    assert hnd.code == "HND"
    assert hnd.name_en == "Tokyo Haneda International Airport"
    assert hnd.name_ja == "羽田空港"
    assert hnd.airports == ["HND"]
    assert hnd.candidates == []


def test_ut_loc_061_入力文字列は加工せずにinputに残す(resolver):
    ok = resolver.resolve("  ＴＯＫＹＯ ")
    assert ok.status == ResultStatus.OK
    assert ok.location.input == "  ＴＯＫＹＯ "
    nf = resolver.resolve("  存在しない  ")
    assert nf.status == ResultStatus.LOCATION_NOT_FOUND
    assert nf.location.input == "  存在しない  "


def test_ut_loc_062_該当なし(resolver):
    res = resolver.resolve("存在しない地名")
    assert res.status == ResultStatus.LOCATION_NOT_FOUND
    loc = res.location
    assert loc.input == "存在しない地名"
    assert loc.type is None
    assert loc.code is None
    assert loc.name_en is None
    assert loc.name_ja is None
    assert loc.airports == []
    assert loc.candidates == []


def test_ut_loc_063_あいまい(resolver):
    res = resolver.resolve("portland")
    assert res.status == ResultStatus.AMBIGUOUS_LOCATION
    loc = res.location
    assert loc.input == "portland"
    assert loc.code is None
    assert loc.type is None
    assert loc.airports == []
    assert _codes(loc.candidates) == ["PDX", "PWM"]
    for c in loc.candidates:
        assert c.type == LocationType.CITY
        assert c.match == MatchType.EXACT
        assert c.name_en == "Portland"


@pytest.mark.parametrize(
    ("n", "resolve_count", "search_count"), [(9, 9, 9), (10, 10, 10), (11, 10, 11), (12, 10, 12)]
)
def test_ut_loc_064_あいまいなときの候補は最大10件(tmp_path, n, resolve_count, search_count):
    resolver = LocationResolver(_store_from(write_spring_master(tmp_path / "m", n)))
    res = resolver.resolve("springfield")
    assert res.status == ResultStatus.AMBIGUOUS_LOCATION
    assert len(res.location.candidates) == resolve_count
    assert len(_search(resolver, "springfield", 50)) == search_count
    if n == 11:
        assert _codes(res.location.candidates) == [
            "SP1", "SP2", "SP3", "SP4", "SP5", "SP6", "SP7", "SP8", "SP9", "SPA",
        ]  # fmt: skip
    if n == 12:
        assert len(_search(resolver, "springfield", 11)) == 11


def test_ut_loc_065_resolve_の_field_名が_msg_e001_に入る(resolver):
    cases = [(("", "origin"), "origin"), (("  ", "destination"), "destination"), (("",), "location")]
    for args, field in cases:
        with pytest.raises(InvalidArgumentError) as exc_info:
            resolver.resolve(*args)
        assert str(exc_info.value) == f'"{field}" must not be empty.'


def test_ut_loc_066_定数():
    assert locations.AMBIGUOUS_CANDIDATE_LIMIT == 10
    assert locations.PARTIAL_MATCH_MIN_LENGTH == 2
