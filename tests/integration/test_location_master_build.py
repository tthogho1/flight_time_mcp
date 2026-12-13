"""結合テスト: 地点マスタ作成（B-01）とサーバーでの利用（docs/tests/integration/location-master-build.md）。

対象ケース: IT-LMB-001〜022
外部取得（OurAirports・Wikidata）は httpx.MockTransport、リトライの待機は記録だけ（b01_helpers を参照）。
"""

import itertools
import os
import re
import string
from collections import Counter
from datetime import date
from pathlib import Path

import duckdb
import pytest
from locations_builder.oag_codes import OagAirport

from flight_time_mcp.data.master import LocationMasterLoader
from flight_time_mcp.data.store import DataStore, LoadStats
from flight_time_mcp.services.locations import LocationResolver
from flight_time_mcp.services.text import normalize_text
from tests.fixtures.make_integration_fixtures import (
    DSMB_JKT_MANUAL,
    DSMB_JKT_OURAIRPORTS,
    DSMB_JKT_WIKIDATA,
    DSMB_MANUAL,
    DSMB_WIKIDATA,
    ourairports_csv,
    wd_binding,
)
from tests.integration.b01_helpers import (
    B01Run,
    B01Runner,
    ExternalWorld,
    jkt_oag,
    master_bytes,
    read_csv,
)
from tests.integration.helpers import mcp_env, settings_for

MASTER_FILES = {"airports.csv", "cities.csv", "aliases.csv"}


@pytest.fixture
def b01(monkeypatch, tmp_path, capsys, ds_oag_path) -> B01Runner:
    return B01Runner(monkeypatch, tmp_path, capsys, ds_oag_path)


def _rows(run: B01Run, name: str) -> list[dict[str, str]]:
    return read_csv(run.output / name)


def _by_key(rows: list[dict[str, str]], key: str) -> dict[str, dict[str, str]]:
    return {row[key]: row for row in rows}


def _aliases(run: B01Run, kind: str, code: str) -> dict[str, str]:
    """(kind, code) の別名を {alias_norm: source} で返す。"""
    return {
        row["alias_norm"]: row["source"]
        for row in _rows(run, "aliases.csv")
        if row["kind"] == kind and row["code"] == code
    }


def _resolver(directory: Path) -> LocationResolver:
    """生成した地点マスタを LocationMasterLoader で読み込んだ LocationResolver。"""
    store = DataStore()
    with store.loading_cursor() as cur:
        LocationMasterLoader().load(cur, directory)
    store.mark_ready(LoadStats(data_date=date(2023, 1, 5), flight_rows=0, location_rows=0, elapsed_ms=0))
    return LocationResolver(store)


def _search(resolver: LocationResolver, query: str) -> list[tuple[str, str]]:
    return [(c.type.value, c.code) for c in resolver.search_locations(query, 10).candidates]


def _assert_clean(run: B01Run) -> None:
    """一時ファイル・一時ディレクトリが残っていない。"""
    assert [p.name for p in run.parent.iterdir()] == ["locations"]


# ---------------------------------------------------------------------------
# IT-LMB-001〜012: 出力内容
# ---------------------------------------------------------------------------


def test_it_lmb_001_b01の全体とlocationmasterloaderでの読み込み(b01):
    run = b01.run()

    assert run.rc == 0
    assert {p.name for p in run.output.iterdir()} == MASTER_FILES
    _assert_clean(run)
    airports = _rows(run, "airports.csv")
    cities = _rows(run, "cities.csv")
    assert {r["airport_code"] for r in airports} == {"HND", "NRT", "LHR", "HKG", "SIN", "JFK", "CGO"}
    assert {r["city_code"] for r in cities} == {"TYO", "LON", "HKG", "SIN", "NYC", "CGO"}

    conn = duckdb.connect(":memory:")
    try:
        assert LocationMasterLoader().load(conn, run.output) == 7  # 制約違反なしで読み込める
        orphans = conn.execute(
            "SELECT count(*) FROM airports WHERE city_code NOT IN (SELECT city_code FROM cities)"
        ).fetchone()[0]
        duplicates = conn.execute(
            "SELECT count(*) FROM (SELECT alias_norm, kind, code FROM location_aliases "
            "GROUP BY ALL HAVING count(*) > 1)"
        ).fetchone()[0]
    finally:
        conn.close()
    assert orphans == 0
    assert duplicates == 0


def test_it_lmb_002_oagからのコード抽出(b01):
    run = b01.run()

    airports = _by_key(_rows(run, "airports.csv"), "airport_code")
    assert airports["CGO"]["departure_flight_count"] == "0"  # 除外前の行にだけ現れる空港も収録される
    counts = {code: int(row["departure_flight_count"]) for code, row in airports.items()}
    assert counts == {"HND": 9, "NRT": 5, "HKG": 8, "JFK": 1, "LHR": 0, "SIN": 0, "CGO": 0}
    assert airports["HND"]["country"] == "JP"
    assert airports["LHR"]["country"] == "GB"
    assert "XXX" not in airports  # OurAirports にだけある空港は収録しない
    assert _by_key(_rows(run, "cities.csv"), "city_code")["CGO"]["country"] == "CN"


def test_it_lmb_003_都市名の決定(b01):
    run = b01.run()

    cities = _by_key(_rows(run, "cities.csv"), "city_code")
    assert (cities["TYO"]["name_en"], cities["TYO"]["name_ja"]) == ("Tokyo", "東京")  # 東京都 ではない
    assert _aliases(run, "city", "TYO").get("東京都") == "wikidata"
    assert (cities["LON"]["name_en"], cities["LON"]["name_ja"]) == ("London", "ロンドン")
    assert (cities["HKG"]["name_en"], cities["HKG"]["name_ja"]) == ("Hong Kong", "香港")
    assert (cities["SIN"]["name_en"], cities["SIN"]["name_ja"]) == ("Singapore", "シンガポール")
    assert cities["TYO"]["name_en"] != "Narita"  # OurAirports の municipality は都市名にならない


def test_it_lmb_004_行政区画名の代替と手作業での補完(b01):
    with_manual = b01.run("with_manual")
    without_manual = b01.run("without_manual", manual_rows=[r for r in DSMB_MANUAL if r[1] != "NYC"])

    nyc = _by_key(_rows(with_manual, "cities.csv"), "city_code")["NYC"]
    assert (nyc["name_en"], nyc["name_ja"]) == ("New York", "ニューヨーク")
    nyc = _by_key(_rows(without_manual, "cities.csv"), "city_code")["NYC"]
    assert (nyc["name_en"], nyc["name_ja"]) == ("New York", "")  # ニューヨーク郡 は使われない
    for run in (with_manual, without_manual):
        aliases = _aliases(run, "city", "NYC")
        assert aliases.get("new york county") == "wikidata"
        assert aliases.get("ニューヨーク郡") == "wikidata"


def test_it_lmb_005_都市の別名に入れるmunicipality(b01):
    tokyo = b01.run("tokyo")
    jakarta = b01.run(
        "jakarta",
        manual_rows=DSMB_JKT_MANUAL,
        world=ExternalWorld(
            ourairports_text=ourairports_csv(DSMB_JKT_OURAIRPORTS), wikidata_bindings=DSMB_JKT_WIKIDATA
        ),
        oag_airports=jkt_oag(),
    )

    assert "narita" not in _aliases(tokyo, "city", "TYO")
    assert _search(_resolver(tokyo.output), "narita") == [("airport", "NRT")]  # TYO は含まれない

    assert "jakarta" in _aliases(jakarta, "city", "JKT")
    assert _by_key(_rows(jakarta, "cities.csv"), "city_code")["JKT"]["name_en"] == "Jakarta"
    resolver = _resolver(jakarta.output)
    assert _search(resolver, "jakarta") == [("city", "JKT")]
    assert _search(resolver, "jabodetabek") == [("city", "JKT")]


def test_it_lmb_006_空港の別名から除くもの(b01):
    run = b01.run()

    hnd = _aliases(run, "airport", "HND")
    nrt = _aliases(run, "airport", "NRT")
    assert not {"rjtt", "rjaa", "成"} & (set(hnd) | set(nrt))
    assert "tokyo" not in hnd  # municipality
    assert "narita" not in nrt
    assert {
        "tokyo haneda international airport",
        "東京国際空港",
        "tokyo international airport",
        "羽田空港",
        "haneda airport",
        "羽田",
    } <= set(hnd)


def test_it_lmb_007_手作業の別名(b01):
    run = b01.run()

    assert _aliases(run, "airport", "HND").get("羽田") == "manual"
    assert _aliases(run, "airport", "NRT").get("成田") == "manual"
    assert _aliases(run, "city", "LON").get("ロンドン") == "manual"
    nyc = _by_key(_rows(run, "cities.csv"), "city_code")["NYC"]
    assert nyc["name_ja"] == "ニューヨーク"
    assert "ニューヨーク" in _aliases(run, "city", "NYC")
    assert _by_key(_rows(run, "airports.csv"), "airport_code")["HND"]["name_ja"] == "東京国際空港"
    for row in _rows(run, "aliases.csv"):
        assert row["alias_norm"] == normalize_text(row["alias"])


def test_it_lmb_008_別名の重複排除と正規化の一致(b01):
    extra = ("airport", "HND", "ＨＡＮＥＤＡ", "en", "false")
    run = b01.run(manual_rows=[*DSMB_MANUAL, extra])

    rows = _rows(run, "aliases.csv")
    keys = Counter((r["alias_norm"], r["kind"], r["code"]) for r in rows)
    assert [key for key, n in keys.items() if n > 1] == []
    london = [r for r in rows if r["kind"] == "city" and r["code"] == "LON" and r["alias_norm"] == "ロンドン"]
    assert [r["source"] for r in london] == ["manual"]
    full_width = [r for r in rows if r["alias"] == "ＨＡＮＥＤＡ"]
    assert [r["alias_norm"] for r in full_width] == ["haneda"]

    resolver = _resolver(run.output)
    assert _search(resolver, "haneda") == [("airport", "HND")]
    assert _search(resolver, "ＨＡＮＥＤＡ") == _search(resolver, "haneda")


def test_it_lmb_009_ourairportsにない空港(b01):
    run = b01.run()

    cgo = _by_key(_rows(run, "airports.csv"), "airport_code")["CGO"]
    assert (cgo["name_en"], cgo["name_ja"], cgo["departure_flight_count"]) == ("", "", "0")
    assert cgo["city_code"] == "CGO"
    assert re.search(r"Airports not in OurAirports: \d+\s*\[[^\]]*'CGO'", run.stdout)

    conn = duckdb.connect(":memory:")
    try:
        LocationMasterLoader().load(conn, run.output)
        row = conn.execute("SELECT name_en, name_ja FROM airports WHERE airport_code = 'CGO'").fetchone()
    finally:
        conn.close()
    assert row == (None, None)


def test_it_lmb_010_wikidataに日本語名がない空港(b01):
    run = b01.run()

    sin = _by_key(_rows(run, "airports.csv"), "airport_code")["SIN"]
    assert (sin["name_en"], sin["name_ja"]) == ("Singapore Changi Airport", "")
    match = re.search(r"Airports without a Japanese name: (\d+)", run.stdout)
    assert match
    assert int(match.group(1)) >= 2  # SIN と CGO
    assert run.rc == 0


def test_it_lmb_011_同じiataコードが複数ある場合(b01):
    run = b01.run("main")

    hnd = _by_key(_rows(run, "airports.csv"), "airport_code")["HND"]
    assert hnd["name_en"] == "Tokyo Haneda International Airport"  # closed の Old Haneda Field ではない
    assert not {"旧羽田", "old haneda"} & set(_aliases(run, "airport", "HND"))

    # 廃止日のない項目が 2 つある空港: QID の小さい項目が使われる（応答では大きい QID を先に返す）
    bindings = [b for b in DSMB_WIKIDATA if b["iata"]["value"] != "LHR"]
    bindings += [
        wd_binding("Q9", "LHR", label_ja="大きいQIDの空港", label_en="Heathrow Big"),
        wd_binding("Q2", "LHR", label_ja="小さいQIDの空港", label_en="Heathrow Small"),
    ]
    other = b01.run("qid", world=ExternalWorld(wikidata_bindings=bindings))
    lhr = _by_key(_rows(other, "airports.csv"), "airport_code")["LHR"]
    assert lhr["name_ja"] == "小さいQIDの空港"
    assert "heathrow small" in _aliases(other, "airport", "LHR")
    assert "heathrow big" not in _aliases(other, "airport", "LHR")


def test_it_lmb_012_csvの形式(b01):
    run = b01.run()

    headers = {
        "airports.csv": [
            "airport_code",
            "city_code",
            "country",
            "name_en",
            "name_ja",
            "departure_flight_count",
        ],
        "cities.csv": ["city_code", "country", "name_en", "name_ja"],
        "aliases.csv": ["alias_norm", "alias", "kind", "code", "source"],
    }
    for name, header in headers.items():
        raw = (run.output / name).read_bytes()
        assert not raw.startswith(b"\xef\xbb\xbf")  # BOM なし
        assert raw.decode("utf-8").splitlines()[0] == ",".join(header)
        assert list(read_csv(run.output / name)[0]) == header

    airports = _rows(run, "airports.csv")
    cities = _rows(run, "cities.csv")
    aliases = _rows(run, "aliases.csv")
    assert len({r["airport_code"] for r in airports}) == len(airports)
    assert len({r["city_code"] for r in cities}) == len(cities)
    assert all(re.fullmatch(r"[A-Z0-9]{3}", r["city_code"]) for r in cities)
    assert all(len(r["country"]) == 2 for r in [*airports, *cities])
    assert {r["kind"] for r in aliases} <= {"airport", "city"}
    assert {r["source"] for r in aliases} <= {"ourairports", "wikidata", "manual"}
    text = (run.output / "cities.csv").read_text(encoding="utf-8")
    assert "東京" in text
    assert "ニューヨーク" in text  # 全角中点・長音を含む値も保持される
    assert "ジョン・F・ケネディ国際空港" in (run.output / "airports.csv").read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# IT-LMB-013〜018: 外部サービス
# ---------------------------------------------------------------------------


def test_it_lmb_013_ourairportsの一時的な失敗(b01):
    baseline = b01.run("baseline")
    world = ExternalWorld(ourairports_failures=[(503, {}), (503, {})])
    run = b01.run("retry", world=world)

    assert run.rc == 0
    assert {p.name for p in run.output.iterdir()} == MASTER_FILES
    assert len(world.ourairports_requests) == 3
    assert all(r.method == "GET" for r in world.ourairports_requests)
    assert world.sleeps == [2, 4]
    assert master_bytes(run.output) == master_bytes(baseline.output)  # 1 回目で成功した場合と同じ


def test_it_lmb_014_ourairportsの失敗が続く場合(b01, ds_loc_dir):
    before = master_bytes(ds_loc_dir)
    world = ExternalWorld(ourairports_always=503)
    run = b01.run(world=world, existing=ds_loc_dir)

    assert run.rc == 1
    assert master_bytes(run.output) == before  # 既存ファイルが変わらない
    assert {p.name for p in run.output.iterdir()} == MASTER_FILES
    _assert_clean(run)
    assert world.sleeps == [2, 4, 8]  # リトライは最大 3 回
    assert len(world.ourairports_requests) == 4
    assert world.wikidata_requests == []
    assert "Failed to fetch external data" in run.stderr


def test_it_lmb_015_wikidataの429への対応(b01):
    world = ExternalWorld(wikidata_failures=[(429, {"Retry-After": "7"})])
    run = b01.run(world=world)

    assert run.rc == 0
    assert world.sleeps == [7]  # 既定の 2 秒ではなく Retry-After に従う
    assert len(world.wikidata_requests) == 2
    assert all(r.method == "POST" for r in world.wikidata_requests)


def test_it_lmb_016_wikidataの失敗が続く場合(b01, ds_loc_dir):
    before = master_bytes(ds_loc_dir)
    world = ExternalWorld(wikidata_always=500)
    run = b01.run(world=world, existing=ds_loc_dir)

    assert run.rc == 1
    assert master_bytes(run.output) == before
    assert {p.name for p in run.output.iterdir()} == MASTER_FILES
    _assert_clean(run)
    assert len(world.ourairports_requests) == 1  # OurAirports は成功している
    assert len(world.wikidata_requests) == 4  # 最初の 1 回＋リトライ最大 3 回で打ち切り
    assert world.sleeps == [2, 4, 8]


def test_it_lmb_017_外部リクエストの内容(monkeypatch, b01):
    dummies = {
        "USER": "dummy-user-name",
        "LOGNAME": "dummy-user-name",
        "EMAIL": "dummy.user@example.test",
        "HOSTNAME": "dummy-host-name",
    }
    for name, value in dummies.items():
        monkeypatch.setenv(name, value)
    world = ExternalWorld()
    run = b01.run(world=world)

    assert run.rc == 0
    (ourairports,) = world.ourairports_requests
    assert (ourairports.method, ourairports.url) == (
        "GET",
        "https://davidmegginson.github.io/ourairports-data/airports.csv",
    )
    assert set(ourairports.timeout.values()) == {60}

    wikidata = world.wikidata_requests[0]
    assert (wikidata.method, wikidata.url) == ("POST", "https://query.wikidata.org/sparql")
    assert wikidata.headers["accept"] == "application/sparql-results+json"
    assert wikidata.headers["user-agent"] == "flight-time-mcp-location-builder/1.0"
    assert set(wikidata.timeout.values()) == {120}
    for prop in ("P238", "P931", "P576"):
        assert prop in wikidata.body

    for request in world.requests:
        sent = f"{request.headers} {request.body}"
        assert not [value for value in dummies.values() if value in sent]
    assert world.unexpected == []  # モック以外への通信がない


def test_it_lmb_018_wikidataへの問い合わせの分割(b01):
    combinations = itertools.product(string.ascii_uppercase, repeat=3)
    codes = ["".join(letters) for letters in itertools.islice(combinations, 1200)]
    airports = {
        c: OagAirport(airport_code=c, city_code=c, country="US", departure_flight_count=0) for c in codes
    }
    world = ExternalWorld(
        wikidata_factory=lambda requested: [
            wd_binding(f"Q{n}", code, label_en=f"Airport {code}") for n, code in enumerate(requested, 1)
        ]
    )
    run = b01.run(world=world, oag_airports=airports)

    assert run.rc == 0
    assert [len(world.requested_codes(r)) for r in world.wikidata_requests] == [500, 500, 200]
    rows = _rows(run, "airports.csv")
    assert len(rows) == 1200
    assert {r["airport_code"] for r in rows} == set(codes)  # どの空港も欠けていない


# ---------------------------------------------------------------------------
# IT-LMB-019〜020: 書き出し
# ---------------------------------------------------------------------------


def test_it_lmb_019_置き換え途中の失敗(monkeypatch, b01, ds_loc_dir):
    before = master_bytes(ds_loc_dir)
    real_replace = os.replace
    calls: list[tuple[Path, Path, bool]] = []

    def fake_replace(src, dst, **kwargs):
        source, target = Path(src), Path(dst)
        same_device = source.parent.stat().st_dev == target.parent.stat().st_dev
        calls.append((source, target, same_device))
        if target.name == "cities.csv" and source.parent.name == "new":  # 2 番目のファイルの置き換え
            raise OSError("simulated failure while replacing")
        return real_replace(src, dst, **kwargs)

    monkeypatch.setattr(os, "replace", fake_replace)
    run = b01.run(existing=ds_loc_dir)

    assert run.rc != 0
    assert isinstance(run.exception, OSError)
    assert master_bytes(run.output) == before  # 新しいファイルが 1 つも残らない
    assert {p.name for p in run.output.iterdir()} == MASTER_FILES
    _assert_clean(run)
    assert calls
    assert all(same_device for _, _, same_device in calls)  # 同じファイルシステム上
    assert all(source.is_relative_to(run.parent) for source, _, _ in calls)  # 出力先と同じ親の配下


def test_it_lmb_020_再実行(b01):
    first = b01.run("first")
    again = b01.run("again", existing=first.output)

    assert master_bytes(again.output) == master_bytes(first.output)  # 同じ入力なら同じ出力
    _assert_clean(again)

    bindings = [b for b in DSMB_WIKIDATA if b["iata"]["value"] != "SIN"]
    bindings.append(
        wd_binding(
            "Q6",
            "SIN",
            label_ja="シンガポール・チャンギ国際空港",
            label_en="Singapore Changi Airport",
            city_ja="シンガポール",
            city_en="Singapore",
        )
    )
    changed = b01.run("changed", existing=first.output, world=ExternalWorld(wikidata_bindings=bindings))

    assert changed.rc == 0
    _assert_clean(changed)
    old = _by_key(_rows(first, "airports.csv"), "airport_code")
    new = _by_key(_rows(changed, "airports.csv"), "airport_code")
    assert new["SIN"]["name_ja"] == "シンガポール・チャンギ国際空港"
    assert {c: r for c, r in new.items() if c != "SIN"} == {c: r for c, r in old.items() if c != "SIN"}
    assert _rows(changed, "cities.csv") == _rows(first, "cities.csv")


# ---------------------------------------------------------------------------
# IT-LMB-021〜022
# ---------------------------------------------------------------------------


async def test_it_lmb_021_作った地点マスタをサーバーが読んで検索できる(logs, b01, ds_oag_path):
    run = b01.run()
    assert run.rc == 0
    logs.configure("INFO")

    async with mcp_env(settings_for(ds_oag_path, run.output)) as env:
        assert logs.events("master_mismatch") == []
        found = {
            query: (await env.call("search_locations", query=query)).sc["candidates"]
            for query in ("東京", "羽田", "成田", "narita", "ロンドン", "ニューヨーク", "香港", "CGO", "HND")
        }
        flights = await env.call("search_flights", origin="東京", destination="ロンドン")
        with env.store.cursor() as cur:
            hnd_rows = cur.execute("SELECT count(*) FROM flights WHERE origin_airport = 'HND'").fetchone()[0]

    expected = {
        "東京": "TYO",
        "羽田": "HND",
        "成田": "NRT",  # TYO ではない
        "narita": "NRT",
        "ロンドン": "LON",
        "ニューヨーク": "NYC",
        "香港": "HKG",
        "CGO": "CGO",
    }
    for query, code in expected.items():
        assert [c["code"] for c in found[query]] == [code], query
    assert found["東京"][0]["type"] == "city"
    cgo = found["CGO"][0]
    assert (cgo["name_en"], cgo["name_ja"]) == (None, None)  # 名前が空でも null で返る
    assert cgo["airports"] == ["CGO"]

    assert found["HND"][0]["departure_flight_count"] == 9  # 地点マスタの値
    assert hnd_rows == 9  # flights の HND 発の行数と一致
    assert flights.is_error is False
    assert flights.sc["total_count"] == 5


def test_it_lmb_022_標準出力の集計(monkeypatch, b01):
    dummies = {"USER": "dummy-user-name", "EMAIL": "dummy.user@example.test", "HOSTNAME": "dummy-host-name"}
    for name, value in dummies.items():
        monkeypatch.setenv(name, value)
    run = b01.run()

    out = run.stdout
    assert run.rc == 0
    assert "7 airports, 6 cities" in out
    assert re.search(r"airports\.csv\s*:\s*7 rows", out)
    assert re.search(r"cities\.csv\s*:\s*6 rows", out)
    aliases = re.search(r"aliases\.csv\s*:\s*(\d+) rows", out)
    assert aliases
    assert int(aliases.group(1)) == len(_rows(run, "aliases.csv"))
    assert re.search(r"Airports without a Japanese name: 2", out)  # SIN と CGO
    cities_without_ja = re.search(r"Cities without a Japanese name: (\d+)", out)
    assert cities_without_ja
    assert int(cities_without_ja.group(1)) >= 1  # CGO
    assert re.search(r"Airports not in OurAirports: 1\s*\['CGO'\]", out)
    for text in ("bindings", "sparql-results", "Old Haneda Field", *dummies.values()):
        assert text not in out
        assert text not in run.stderr
