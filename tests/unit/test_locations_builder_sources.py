"""単体テスト: ourairports.py / wikidata.py / oag_codes.py（locations-builder.md 3-7〜3-9）。"""

import re
import tempfile
from unittest.mock import MagicMock
from urllib.parse import parse_qs

import httpx
import pytest
from locations_builder import http as http_module
from locations_builder import oag_codes as oag_codes_module
from locations_builder import ourairports as ourairports_module
from locations_builder import wikidata as wikidata_module
from locations_builder.oag_codes import OagAirport, extract_oag_codes
from locations_builder.ourairports import OurAirport, fetch_ourairports, parse_ourairports
from locations_builder.wikidata import choose_items, fetch_wikidata, parse_bindings

from flight_time_mcp.errors import DataLoadError
from tests.fixtures.make_fixtures import write_oag_parquet
from tests.unit.builder_helpers import make_fake_new_client, wd
from tests.unit.test_oag_loader import _location_rows

HEADER = "id,ident,type,name,municipality,iso_country,iata_code"
OUR_CSV = HEADER + '\n1,RJTT,large_airport,"Tokyo Haneda, International Airport",Tokyo,JP,HND\n'
OUR_EXPECTED = {
    "HND": OurAirport("HND", "Tokyo Haneda, International Airport", "Tokyo", "JP", "large_airport")
}


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    recorded: list[float] = []
    monkeypatch.setattr(http_module.time, "sleep", recorded.append)
    return recorded


# --------------------------------------------------------------------------
# 3-7. OurAirports
# --------------------------------------------------------------------------


def test_ut_our_001_csv_の読み込みと項目の対応():
    assert parse_ourairports(OUR_CSV) == OUR_EXPECTED


def _csv(rows: list[tuple[str, str, str]]) -> str:
    """(type, name, iata) の行から CSV を作る。"""
    lines = [HEADER] + [f"1,X,{t},{n},Muni,JP,{i}" for t, n, i in rows]
    return "\n".join(lines) + "\n"


@pytest.mark.parametrize(
    ("type_a", "type_b", "winner"),
    [
        ("closed", "small_airport", "B"),
        ("closed", "heliport", "B"),
        ("large_airport", "medium_airport", "A"),
        ("medium_airport", "small_airport", "A"),
        ("small_airport", "heliport", "A"),
        ("heliport", "seaplane_base", "first"),
        ("large_airport", "large_airport", "first"),
        ("closed", "closed", "first"),
    ],
)
def test_ut_our_002_同じ_iata_コードの空港の優先順位(type_a, type_b, winner):
    for order in ("AB", "BA"):
        types = {"A": type_a, "B": type_b}
        rows = [(types[k], k, "XXX") for k in order]
        result = parse_ourairports(_csv(rows))
        expected = order[0] if winner == "first" else winner
        assert result["XXX"].name == expected, order
        assert len(result) == 1


def test_ut_our_002_closed_しかなければ採用する():
    result = parse_ourairports(_csv([("closed", "A", "XXX")]))
    assert result["XXX"].name == "A"


def test_ut_our_003_iata_コードの正規化と除外():
    text = _csv(
        [
            ("large_airport", "empty", ""),
            ("large_airport", "two", "AB"),
            ("large_airport", "four", "ABCD"),
            ("large_airport", "lower", "hnd"),
            ("large_airport", "spaced", " NRT "),
        ]
    )
    result = parse_ourairports(text)
    assert set(result) == {"HND", "NRT"}
    assert result["HND"].name == "lower"
    assert result["NRT"].name == "spaced"
    assert parse_ourairports(HEADER + "\n") == {}


def test_ut_our_004_欠けた列の扱い():
    text = "iata_code,name\nHND,\nNRT,Narita\n"
    result = parse_ourairports(text)
    assert result["HND"] == OurAirport("HND", "", "", "", "")
    assert result["NRT"] == OurAirport("NRT", "Narita", "", "", "")


def test_ut_our_005_fetch_ourairports(monkeypatch):
    requests: list[httpx.Request] = []
    timeouts: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, text=OUR_CSV)

    monkeypatch.setattr(ourairports_module, "new_client", make_fake_new_client(handler, timeouts))
    assert fetch_ourairports() == OUR_EXPECTED
    assert len(requests) == 1
    assert requests[0].method == "GET"
    assert str(requests[0].url) == "https://davidmegginson.github.io/ourairports-data/airports.csv"
    assert timeouts == [60]


def test_ut_our_005_500_が続けば_runtimeerror(monkeypatch):
    monkeypatch.setattr(
        ourairports_module, "new_client", make_fake_new_client(lambda r: httpx.Response(500), [])
    )
    with pytest.raises(RuntimeError, match="OurAirports: giving up after retries"):
        fetch_ourairports()


# --------------------------------------------------------------------------
# 3-8. Wikidata
# --------------------------------------------------------------------------


def _binding(qid: str, iata: str, **values: str) -> dict:
    b = {"item": {"value": f"http://www.wikidata.org/entity/{qid}"}, "iata": {"value": iata}}
    b.update({k: {"value": v} for k, v in values.items()})
    return b


def test_ut_wd_001_sparql_の結果の読み取り():
    binding = _binding(
        "Q17490",
        "HND",
        labelJa="羽田空港",
        labelEn="Haneda Airport",
        cityJa="東京",
        cityEn="Tokyo",
        altJa="東京国際空港|羽田",
        altEn="Tokyo International Airport",
    )
    (item,) = parse_bindings([binding])
    assert item.qid == "Q17490"
    assert item.qid_number == 17490
    assert item.iata == "HND"
    assert item.label_ja == "羽田空港"
    assert item.label_en == "Haneda Airport"
    assert item.city_ja == "東京"
    assert item.city_en == "Tokyo"
    assert item.alt_ja == ("東京国際空港", "羽田")
    assert item.alt_en == ("Tokyo International Airport",)
    assert item.dissolved is False


def test_ut_wd_002_欠けた項目空の値廃止日():
    (a,) = parse_bindings([_binding("Q1", "HND")])
    assert a.label_ja is None
    assert a.label_en is None
    assert a.city_ja is None
    assert a.city_en is None
    assert a.alt_ja == ()
    assert a.alt_en == ()
    assert a.dissolved is False

    (b,) = parse_bindings([_binding("Q1", "HND", labelJa="", altJa="", altEn="a||b|")])
    assert b.label_ja is None
    assert b.alt_ja == ()
    assert b.alt_en == ("a", "b")

    (c,) = parse_bindings([_binding("Q1", "HND", dissolved="2010-10-21T00:00:00Z")])
    assert c.dissolved is True
    assert parse_bindings([]) == []


@pytest.mark.parametrize(
    ("a", "b", "winner"),
    [
        (("Q1", True), ("Q99", False), "B"),
        (("Q10", False), ("Q5", False), "B"),
        (("Q10", False), ("Q9", False), "B"),
        (("Q3", True), ("Q2", True), "B"),
        (("Q7", False), ("Q7", False), "first"),
    ],
)
def test_ut_wd_003_同じ_iata_コードの項目の選び方(a, b, winner):
    for order in ("AB", "BA"):
        spec = {"A": a, "B": b}
        items = [wd("XXX", qid=spec[k][0], dissolved=spec[k][1], label_en=k) for k in order]
        result = choose_items(items)
        expected = order[0] if winner == "first" else winner
        assert result["XXX"].label_en == expected, order
        assert len(result) == 1


def test_ut_wd_003_3項目と別コードと空リスト():
    items = [
        wd("XXX", qid="Q50", dissolved=True),
        wd("XXX", qid="Q40"),
        wd("XXX", qid="Q30"),
        wd("YYY", qid="Q5"),
    ]
    result = choose_items(items)
    assert result["XXX"].qid == "Q30"
    assert result["YYY"].qid == "Q5"
    assert len(result) == 2
    assert choose_items([]) == {}


def _recording_client(monkeypatch, bindings_for_call=None):
    queries: list[str] = []
    requests: list[httpx.Request] = []
    timeouts: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        queries.append(parse_qs(request.content.decode())["query"][0])
        index = len(requests) - 1
        bindings = bindings_for_call(index) if bindings_for_call else []
        return httpx.Response(200, json={"results": {"bindings": bindings}})

    monkeypatch.setattr(wikidata_module, "new_client", make_fake_new_client(handler, timeouts))
    return queries, requests, timeouts


def _values(query: str) -> list[str]:
    match = re.search(r"VALUES \?iata \{ (.*?) \}", query)
    assert match
    return re.findall(r'"([^"]*)"', match.group(1))


def _codes(n: int) -> list[str]:
    letters = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    return [f"{a}{b}{c}" for a in letters for b in letters for c in letters[:3]][:n]


def test_ut_wd_004_a_コードの絞り込み(monkeypatch):
    queries, _, _ = _recording_client(monkeypatch)
    fetch_wikidata(["HND", "NRT", "HND", "A1B", "AB", "ABCD", 'A"B', "A B", "", "A}B"])
    assert len(queries) == 1
    assert _values(queries[0]) == ["A1B", "HND", "NRT"]


def test_ut_wd_004_b_500件ずつに分ける(monkeypatch):
    queries, _, _ = _recording_client(monkeypatch)
    fetch_wikidata(_codes(1200))
    assert [len(_values(q)) for q in queries] == [500, 500, 200]


@pytest.mark.parametrize(("count", "calls"), [(500, 1), (501, 2), (0, 0)])
def test_ut_wd_004_c_境界(monkeypatch, count, calls):
    queries, _, _ = _recording_client(monkeypatch)
    result = fetch_wikidata(_codes(count))
    assert len(queries) == calls
    assert result == {}
    if count == 501:
        assert [len(_values(q)) for q in queries] == [500, 1]


def test_ut_wd_005_リクエストの形式と結果の統合(monkeypatch):
    def bindings(index: int) -> list[dict]:
        if index == 0:
            return [_binding("Q100", "HND"), _binding("Q200", "NRT")]
        return [_binding("Q9", "XXX", dissolved="2000-01-01T00:00:00Z"), _binding("Q8", "XXX")]

    _, requests, timeouts = _recording_client(monkeypatch, bindings)
    result = fetch_wikidata(_codes(600))
    assert len(requests) == 2
    for r in requests:
        assert r.method == "POST"
        assert str(r.url) == "https://query.wikidata.org/sparql"
        assert r.headers["Accept"] == "application/sparql-results+json"
        assert r.headers["User-Agent"] == "flight-time-mcp-location-builder/1.0"
        assert r.content.decode().startswith("query=")
        assert "application/x-www-form-urlencoded" in r.headers["Content-Type"]
    assert timeouts == [120]
    assert set(result) == {"HND", "NRT", "XXX"}
    assert result["XXX"].qid == "Q8"


def test_ut_wd_006_wikidata_の取得に失敗する(monkeypatch):
    fake = make_fake_new_client(lambda r: httpx.Response(500), [])
    monkeypatch.setattr(wikidata_module, "new_client", fake)
    with pytest.raises(RuntimeError, match="Wikidata batch 1: giving up after retries"):
        fetch_wikidata(["HND"])


# --------------------------------------------------------------------------
# 3-9. extract_oag_codes
# --------------------------------------------------------------------------


def test_ut_orc_001_空港コード都市国出発便数の抽出(tmp_path):
    path = write_oag_parquet(tmp_path / "loc.parquet", _location_rows())
    result = extract_oag_codes(str(path), "ap-northeast-1")
    assert result == {
        "HND": OagAirport("HND", "TYO", "JP", 2),
        "LEJ": OagAirport("LEJ", "LEJ", "DE", 0),
        "LHR": OagAirport("LHR", "LON", "GB", 1),
        "NRT": OagAirport("NRT", "TYO", "JP", 3),
    }


@pytest.mark.parametrize("case", ["a", "b"])
def test_ut_orc_002_取得の失敗と一時ディレクトリ(tmp_path, monkeypatch, case):
    tmp_root = tmp_path / "tmp"
    tmp_root.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_root))
    if case == "a":
        with pytest.raises(DataLoadError, match="OAG file not found"):
            extract_oag_codes(str(tmp_path / "none.parquet"), "ap-northeast-1")
    else:
        path = write_oag_parquet(tmp_path / "loc.parquet", _location_rows())
        extract_oag_codes(str(path), "ap-northeast-1")
    assert [p for p in tmp_root.iterdir() if p.name.startswith("flight-time-mcp-b01-")] == []


@pytest.mark.parametrize(
    ("kwargs", "expected"),
    [({}, False), ({"install_extensions": True}, True), ({"install_extensions": False}, False)],
    ids=["default", "true", "explicit-false"],
)
def test_ut_orc_003_install_extensions_をキーワードで_oagloader_に渡す(monkeypatch, kwargs, expected):
    factory = MagicMock(name="OagLoader")
    monkeypatch.setattr(oag_codes_module, "OagLoader", factory)
    extract_oag_codes("/x/oag.parquet", "ap-northeast-1", **kwargs)
    factory.assert_called_once_with("ap-northeast-1", install_extensions=expected)


def test_ut_orc_003_install_extensions_は位置引数で渡せない():
    with pytest.raises(TypeError):
        extract_oag_codes("/x/oag.parquet", "ap-northeast-1", True)  # type: ignore[misc]
