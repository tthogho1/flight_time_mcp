"""単体テスト: merge.py（locations-builder.md 3-1〜3-4）。"""

import csv
import random
from pathlib import Path

import pytest
from locations_builder.merge import ManualAlias, MasterData, build_master, read_manual_aliases, write_master

from flight_time_mcp.data.master import LocationMasterLoader
from flight_time_mcp.data.store import DataStore
from flight_time_mcp.services.text import normalize_text
from tests.unit.builder_helpers import aliases_of, man, oa, oag, wd


def _city(data: MasterData, code: str) -> dict:
    return next(c for c in data.cities if c["city_code"] == code)


def _single(code: str = "XXX", city: str = "XXX", **kwargs):
    """1 空港 1 都市の入力。kwargs は (oa, wd) の指定。"""
    return {code: oag(code, city, "US", 1)}


# --------------------------------------------------------------------------
# 3-1. 空港の行と名前
# --------------------------------------------------------------------------


def _scenario_001():
    return (
        {"HND": oag("HND", "TYO", "JP", 100)},
        {"HND": oa("HND", "Tokyo Haneda International Airport", "Tokyo", "JP")},
        {
            "HND": wd(
                "HND",
                label_ja="羽田空港",
                label_en="Haneda Airport",
                city_ja="東京",
                city_en="Tokyo",
                alt_ja=("東京国際空港",),
                alt_en=("Tokyo International Airport",),
            )
        },
    )


def test_ut_bld_001_基本の組み立て():
    data = build_master(*_scenario_001(), [])
    assert data.airports == [
        {
            "airport_code": "HND",
            "city_code": "TYO",
            "country": "JP",
            "name_en": "Tokyo Haneda International Airport",
            "name_ja": "羽田空港",
            "departure_flight_count": 100,
        }
    ]
    assert data.cities == [{"city_code": "TYO", "country": "JP", "name_en": "Tokyo", "name_ja": "東京"}]
    got = [(r["kind"], r["code"], r["alias_norm"], r["source"]) for r in data.aliases]
    assert got == [
        ("airport", "HND", "haneda airport", "wikidata"),
        ("airport", "HND", "tokyo haneda international airport", "ourairports"),
        ("airport", "HND", "tokyo international airport", "wikidata"),
        ("airport", "HND", "東京国際空港", "wikidata"),
        ("airport", "HND", "羽田空港", "wikidata"),
        ("city", "TYO", "tokyo", "wikidata"),
        ("city", "TYO", "東京", "wikidata"),
    ]
    for row in data.aliases:
        assert row["alias_norm"] == normalize_text(row["alias"])
    assert any(r["alias"] == "Tokyo International Airport" for r in data.aliases)
    assert data.airports_without_ja == []
    assert data.cities_without_ja == []
    assert data.airports_not_in_ourairports == []
    assert data.airports_without_name == []
    assert data.skipped_manual == []


_BLD_002 = {
    "a": ([], "OA Name", ("WD En", "WD Ja"), ("OA Name", "WD Ja")),
    "b": ([], None, ("WD En", "WD Ja"), ("WD En", "WD Ja")),
    "c": (
        [("Manual En", "en"), ("手作業", "ja")],
        "OA Name",
        ("WD En", "WD Ja"),
        ("Manual En", "手作業"),
    ),
    "d": ([("Manual En", "en")], "OA Name", ("WD En", "WD Ja"), ("Manual En", "WD Ja")),
    "e": ([("Not Primary", "en", False)], "OA Name", ("WD En", "WD Ja"), ("OA Name", "WD Ja")),
    "f": ([], "", ("WD En", None), ("WD En", "")),
    "g": ([], None, None, ("", "")),
}


@pytest.mark.parametrize("case", list(_BLD_002))
def test_ut_bld_002_空港名の優先順位(case):
    manual_spec, oa_name, wd_labels, (exp_en, exp_ja) = _BLD_002[case]
    manual = [
        man("airport", "AAA", spec[0], spec[1], spec[2] if len(spec) > 2 else True) for spec in manual_spec
    ]
    ourairports = {"AAA": oa("AAA", oa_name, "X")} if oa_name is not None else {}
    wikidata = {"AAA": wd("AAA", label_en=wd_labels[0], label_ja=wd_labels[1])} if wd_labels else {}
    data = build_master({"AAA": oag("AAA", "AAA", "US", 1)}, ourairports, wikidata, manual)
    assert data.airports[0]["name_en"] == exp_en
    assert data.airports[0]["name_ja"] == exp_ja
    assert data.airports_without_ja == (["AAA"] if case in ("f", "g") else [])
    assert data.airports_without_name == (["AAA"] if case == "g" else [])
    assert data.airports_not_in_ourairports == (["AAA"] if case in ("b", "g") else [])


def test_ut_bld_003_空港行の項目と並び():
    oag_dict = {
        "ZZ1": oag("ZZ1", "CC2", "US", 5),
        "AA1": oag("AA1", "CC1", "JP", 0),
        "MM1": oag("MM1", "CC1", "JP", 7),
    }
    data = build_master(oag_dict, {}, {}, [])
    assert [a["airport_code"] for a in data.airports] == ["AA1", "MM1", "ZZ1"]
    by_code = {a["airport_code"]: a for a in data.airports}
    keys = ("city_code", "country", "departure_flight_count")
    assert tuple(by_code["ZZ1"][k] for k in keys) == ("CC2", "US", 5)
    assert tuple(by_code["AA1"][k] for k in keys) == ("CC1", "JP", 0)
    assert tuple(by_code["MM1"][k] for k in keys) == ("CC1", "JP", 7)
    assert [c["city_code"] for c in data.cities] == ["CC1", "CC2"]


# --------------------------------------------------------------------------
# 3-2. 都市名の決め方
# --------------------------------------------------------------------------


_VOTES = {
    "a": ([("A", 10, "Tokyo"), ("B", 10, "Tokyo"), ("C", 10, "Narita")], "Tokyo"),
    "b": ([("A", 100, "Tokyo"), ("B", 60, "Narita")], "Tokyo"),
    "c": ([("A", 60, "Tokyo"), ("B", 100, "Narita")], "Narita"),
    "d": ([("A", 10, "Tokyo"), ("B", 10, "Tokyo"), ("C", 500, "Narita")], "Tokyo"),
    "e": ([("A", 500, None), ("B", 10, "Tokyo")], "Tokyo"),
    "f": ([("A", 10, "Alpha"), ("B", 10, "Beta")], "Beta"),
}


@pytest.mark.parametrize("case", list(_VOTES))
def test_ut_bld_010_都市名は空港の多数決(case):
    spec, expected = _VOTES[case]

    def run(order: list[tuple[str, int, str | None]]) -> str:
        oag_dict = {f"{c}AA": oag(f"{c}AA", "TYO", "JP", n) for c, n, _ in order}
        wikidata = {f"{c}AA": wd(f"{c}AA", city_en=name) for c, _, name in order if name}
        return _city(build_master(oag_dict, {}, wikidata, []), "TYO")["name_en"]

    assert run(spec) == expected
    assert run(spec) == expected
    assert run(list(reversed(spec))) == expected


_ADMIN_EN = [
    "Erie County",
    "ERIE COUNTY",
    "Bangkok Metropolitan Region",
    "Greater Tokyo Metropolitan Area",
    "Seattle metropolitan statistical area",
    "Tokyo Prefecture",
    "Hyogo Prefecture",
    "Kanto Region",
    "Central District",
    "Bali Province",
    "Bandung Regency",
    "Riyadh Governorate",
    "Moscow Oblast",
    "Manila Municipality",
    "Ile-de-France Department",
    "Haringey Borough",
    "Orleans Parish",
    "Nome Census Area",
]
_NOT_ADMIN_EN = [
    "Tokyo",
    "New York",
    "London",
    "Jabodetabek",
    "Countyline",
    "Regional Hub",
    "Provincetown",
    "Districtville",
]


@pytest.mark.parametrize(
    ("city_en", "expected"),
    [(n, "MUNI") for n in _ADMIN_EN] + [(n, n) for n in _NOT_ADMIN_EN],
)
def test_ut_bld_011_英語の都市名_行政区画名なら_municipality(city_en, expected):
    data = build_master(
        {"XXX": oag("XXX", "XXX", "US", 1)},
        {"XXX": oa("XXX", "Some Airport", "MUNI")},
        {"XXX": wd("XXX", city_en=city_en)},
        [],
    )
    assert _city(data, "XXX")["name_en"] == expected


@pytest.mark.parametrize(
    ("wd_city", "muni", "has_oa", "expected"),
    [
        ("Erie County", None, False, "Erie County"),
        ("Erie County", "", True, "Erie County"),
        (None, "Tokyo", True, "Tokyo"),
        (None, None, False, ""),
        ("Tokyo", "Tokio", True, "Tokyo"),
    ],
    ids=["a", "b", "c", "d", "e"],
)
def test_ut_bld_012_英語の都市名のフォールバック(wd_city, muni, has_oa, expected):
    ourairports = {"XXX": oa("XXX", "Some Airport", muni or "")} if has_oa else {}
    wikidata = {"XXX": wd("XXX", city_en=wd_city)} if wd_city else {}
    data = build_master({"XXX": oag("XXX", "XXX", "US", 1)}, ourairports, wikidata, [])
    assert _city(data, "XXX")["name_en"] == expected


@pytest.mark.parametrize(
    ("city_ja", "expected"),
    [
        ("エリー郡", ""),
        ("神奈川県", ""),
        ("カリフォルニア州", ""),
        ("東京都市圏", ""),
        ("バンコク首都圏", ""),
        ("関東地方", ""),
        ("中部地域", ""),
        ("千代田行政区", ""),
        ("東京", "東京"),
        ("東京都", "東京都"),
        ("大阪府", "大阪府"),
        ("郡山", "郡山"),
        ("県庁所在地", "県庁所在地"),
    ],
)
def test_ut_bld_013_日本語の都市名_行政区画名は使わない(city_ja, expected):
    data = build_master({"XXX": oag("XXX", "XXX", "US", 1)}, {}, {"XXX": wd("XXX", city_ja=city_ja)}, [])
    assert _city(data, "XXX")["name_ja"] == expected
    assert (data.cities_without_ja == ["XXX"]) is (expected == "")


@pytest.mark.parametrize("case", ["a", "b", "c"])
def test_ut_bld_014_手作業の正式名が都市名を上書きする(case):
    oag_dict = {"CGK": oag("CGK", "JKT", "ID", 200), "HLP": oag("HLP", "JKT", "ID", 50)}
    ourairports = {c: oa(c, f"{c} Airport", "Jakarta", "ID") for c in ("CGK", "HLP")}
    wikidata = {c: wd(c, city_en="Jabodetabek", city_ja="ジャボデタベック") for c in ("CGK", "HLP")}
    manual = {
        "a": [],
        "b": [man("city", "JKT", "Jakarta", "en", True), man("city", "JKT", "ジャカルタ", "ja", True)],
        "c": [man("city", "JKT", "Jakarta", "en", False)],
    }[case]
    city = _city(build_master(oag_dict, ourairports, wikidata, manual), "JKT")
    if case == "b":
        assert (city["name_en"], city["name_ja"]) == ("Jakarta", "ジャカルタ")
    else:
        assert city["name_en"] == "Jabodetabek"
        assert city["name_ja"] == "ジャボデタベック"


def test_ut_bld_015_都市の国と日本語名の集計():
    oag_dict = {
        "A01": oag("A01", "C01", "US", 10),
        "A02": oag("A02", "C01", "US", 10),
        "A03": oag("A03", "C01", "CA", 500),
        "B01": oag("B01", "C02", "JP", 1),
    }
    data = build_master(oag_dict, {}, {"B01": wd("B01", city_ja="東京")}, [])
    assert _city(data, "C01")["country"] == "US"
    assert _city(data, "C01")["name_ja"] == ""
    assert _city(data, "C02")["name_ja"] == "東京"
    assert data.cities_without_ja == ["C01"]


# --------------------------------------------------------------------------
# 3-3. 別名の生成
# --------------------------------------------------------------------------


_BLD_020 = {
    "a": ("TYO", [("HND", 100, "Tokyo"), ("NRT", 60, "Narita")], "Tokyo", {"tokyo": "wikidata"}),
    "b": (
        "JKT",
        [("CGK", 1, "Jakarta"), ("HLP", 1, "Jakarta")],
        "Greater Jakarta",
        {"greater jakarta": "wikidata", "jakarta": "ourairports"},
    ),
    "c": ("OSA", [("KIX", 1, "Osaka")], "Osaka City", {"osaka city": "wikidata", "osaka": "ourairports"}),
    "d": ("BBB", [("B01", 1, "Foo"), ("B02", 1, None)], "Bar", {"bar": "wikidata"}),
    "e": ("CCC", [("C01", 1, "Foo"), ("C02", 1, "")], "Bar", {"bar": "wikidata"}),
    "f": ("DDD", [("D01", 1, "Foo"), ("D02", 1, "foo")], "Bar", {"bar": "wikidata"}),
}


@pytest.mark.parametrize("case", list(_BLD_020))
def test_ut_bld_020_municipality_は全空港で一致するときだけ別名にする(case):
    city, airports, city_en, expected = _BLD_020[case]
    oag_dict = {code: oag(code, city, "XX", n) for code, n, _ in airports}
    ourairports = {code: oa(code, f"{code} Port", muni) for code, _, muni in airports if muni is not None}
    wikidata = {code: wd(code, city_en=city_en) for code, _, _ in airports}
    data = build_master(oag_dict, ourairports, wikidata, [])
    assert aliases_of(data, "city", city) == expected
    for code, _, _muni in airports:
        names = set(aliases_of(data, "airport", code))
        assert names <= {f"{code.lower()} port"}


def test_ut_bld_021_成田が都市の別名にならない():
    oag_dict = {"HND": oag("HND", "TYO", "JP", 100), "NRT": oag("NRT", "TYO", "JP", 60)}
    ourairports = {
        "HND": oa("HND", "Tokyo Haneda International Airport", "Tokyo"),
        "NRT": oa("NRT", "Narita International Airport", "Narita"),
    }
    wikidata = {
        "HND": wd("HND", city_en="Tokyo", city_ja="東京"),
        "NRT": wd(
            "NRT",
            label_ja="成田国際空港",
            label_en="Narita Airport",
            city_en="Tokyo",
            city_ja="東京",
            alt_ja=("成田空港",),
            alt_en=("Narita",),
        ),
    }
    data = build_master(oag_dict, ourairports, wikidata, [])
    nrt = aliases_of(data, "airport", "NRT")
    assert set(nrt) == {
        "narita international airport",
        "成田国際空港",
        "narita airport",
        "成田空港",
        "narita",
    }
    assert nrt["narita"] == "wikidata"
    assert "tokyo" not in nrt
    assert "東京" not in nrt
    tyo = aliases_of(data, "city", "TYO")
    assert set(tyo) == {"tokyo", "東京"}
    assert "narita" not in tyo


def test_ut_bld_022_wikidata_の就航都市名は元の表記も別名に残す():
    data = build_master(
        {"ERI": oag("ERI", "ERI", "US", 1)},
        {"ERI": oa("ERI", "Erie International Airport", "Erie", "US")},
        {"ERI": wd("ERI", label_en="Erie International Airport", city_en="Erie County", city_ja="エリー郡")},
        [],
    )
    city = _city(data, "ERI")
    assert city["name_en"] == "Erie"
    assert city["name_ja"] == ""
    assert aliases_of(data, "city", "ERI") == {
        "erie county": "wikidata",
        "エリー郡": "wikidata",
        "erie": "ourairports",
    }
    assert any(r["alias"] == "Erie County" and r["kind"] == "city" for r in data.aliases)


@pytest.mark.parametrize(
    ("alias", "included"),
    [
        ("HND", False),
        ("RJTT", False),
        ("KIX", False),
        ("747", False),
        ("B747", False),
        ("T1A2", False),
        ("HND ", False),
        (" RJTT ", False),
        ("ABCDE", True),
        ("AB", True),
        ("Hnd", True),
        ("hnd", True),
        ("A", False),
        ("東", False),
        ("東京", True),
        ("Haneda", True),
    ],
)
def test_ut_bld_023_コードに似た別名は除外する(alias, included):
    data = build_master({"HND": oag("HND", "TYO", "JP", 1)}, {}, {}, [man("airport", "HND", alias)])
    norm = normalize_text(alias)
    assert (norm in aliases_of(data, "airport", "HND")) is included
    assert data.skipped_manual == []


def test_ut_bld_024_別名の正規化と重複の除去():
    manual = [man("airport", "HND", a) for a in ("Haneda", "HANEDA", " haneda ", "ＨＡＮＥＤＡ")]
    data = build_master(
        {"HND": oag("HND", "TYO", "JP", 1)}, {}, {"HND": wd("HND", alt_en=("haneda",))}, manual
    )
    rows = [
        r for r in data.aliases if (r["kind"], r["code"], r["alias_norm"]) == ("airport", "HND", "haneda")
    ]
    assert len(rows) == 1
    assert rows[0]["alias"] == "Haneda"
    assert rows[0]["source"] == "manual"


def test_ut_bld_024_別の空港や別の_kind_なら別の行として残る():
    oag_dict = {"HND": oag("HND", "TYO", "JP", 1), "NRT": oag("NRT", "TYO", "JP", 1)}
    manual = [man("airport", "HND", "Haneda"), man("airport", "NRT", "Haneda"), man("city", "TYO", "Haneda")]
    data = build_master(oag_dict, {}, {}, manual)
    keys = {(r["kind"], r["code"]) for r in data.aliases if r["alias_norm"] == "haneda"}
    assert keys == {("airport", "HND"), ("airport", "NRT"), ("city", "TYO")}


@pytest.mark.parametrize("with_manual", [True, False], ids=["a", "b"])
def test_ut_bld_025_別名の出典の優先順位と並び順(with_manual):
    manual = [man("airport", "HND", "Haneda Airport")] if with_manual else []
    data = build_master(
        {"HND": oag("HND", "TYO", "JP", 1)},
        {"HND": oa("HND", "Haneda Airport", "Tokyo")},
        {"HND": wd("HND", label_en="Haneda Airport", alt_en=("Haneda Airport",), city_en="Tokyo")},
        manual,
    )
    rows = [r for r in data.aliases if r["alias_norm"] == "haneda airport"]
    assert len(rows) == 1
    assert rows[0]["source"] == ("manual" if with_manual else "ourairports")
    keys = [(r["kind"], r["code"], r["alias_norm"]) for r in data.aliases]
    assert keys == sorted(keys)
    kinds = [r["kind"] for r in data.aliases]
    assert kinds == sorted(kinds)
    assert kinds.index("airport") < kinds.index("city")


def test_ut_bld_025_正式名の英語は_ourairports_がなければ_wikidata():
    data = build_master(
        {"HND": oag("HND", "TYO", "JP", 1)}, {}, {"HND": wd("HND", label_en="Haneda Airport")}, []
    )
    assert aliases_of(data, "airport", "HND")["haneda airport"] == "wikidata"


def test_ut_bld_026_手作業の別名の適用範囲():
    manual = [
        man("airport", "HND", "羽田", "ja"),
        man("city", "TYO", "東京都", "ja"),
        man("airport", "XXX", "どこか"),
        man("city", "ZZZ", "どこか"),
        man("station", "HND", "駅"),
        man("airport", "TYO", "東京空港"),
    ]
    data = build_master({"HND": oag("HND", "TYO", "JP", 1)}, {}, {}, manual)
    assert aliases_of(data, "airport", "HND")["羽田"] == "manual"
    assert aliases_of(data, "city", "TYO")["東京都"] == "manual"
    assert data.skipped_manual == [
        "airport:XXX:どこか",
        "city:ZZZ:どこか",
        "station:HND:駅",
        "airport:TYO:東京空港",
    ]
    assert "どこか" not in {r["alias_norm"] for r in data.aliases}
    assert "駅" not in {r["alias_norm"] for r in data.aliases}
    assert "東京空港" not in {r["alias_norm"] for r in data.aliases}


def test_ut_bld_027_同じ別名が複数の地点に付く():
    data = build_master(
        {"LHR": oag("LHR", "LON", "GB", 1), "YXU": oag("YXU", "YXU", "CA", 1)},
        {},
        {"LHR": wd("LHR", city_ja="ロンドン"), "YXU": wd("YXU", city_ja="ロンドン")},
        [man("city", "LON", "ロンドン", "ja")],
    )
    rows = {(r["kind"], r["code"], r["source"]) for r in data.aliases if r["alias_norm"] == "ロンドン"}
    assert rows == {("city", "LON", "manual"), ("city", "YXU", "wikidata")}


def test_ut_bld_028_空の入力():
    data = build_master({}, {}, {}, [])
    assert data.airports == []
    assert data.cities == []
    assert data.aliases == []
    assert data.airports_without_ja == []
    assert data.cities_without_ja == []
    assert data.airports_not_in_ourairports == []
    assert data.airports_without_name == []
    assert data.skipped_manual == []


def test_ut_bld_028_順序を入れ替えても同じ出力():
    def scenario(seed: int):
        rng = random.Random(seed)  # noqa: S311 テストデータの並べ替え（シード固定）
        oag_items = [
            ("HND", oag("HND", "TYO", "JP", 100)),
            ("NRT", oag("NRT", "TYO", "JP", 60)),
            ("CGK", oag("CGK", "JKT", "ID", 200)),
            ("HLP", oag("HLP", "JKT", "ID", 50)),
        ]
        our_items = [
            ("HND", oa("HND", "Tokyo Haneda International Airport", "Tokyo", "JP")),
            ("NRT", oa("NRT", "Narita International Airport", "Narita", "JP")),
            ("CGK", oa("CGK", "Soekarno-Hatta", "Jakarta", "ID")),
        ]
        wd_items = [
            ("HND", wd("HND", label_ja="羽田空港", city_en="Tokyo", city_ja="東京", alt_en=("Haneda",))),
            ("NRT", wd("NRT", label_ja="成田国際空港", city_en="Tokyo", alt_ja=("成田",))),
            ("CGK", wd("CGK", city_en="Jabodetabek")),
        ]
        manual = [
            man("city", "JKT", "Jakarta", "en", True),
            man("airport", "HND", "羽田", "ja"),
            man("city", "TYO", "東京都", "ja"),
        ]
        for items in (oag_items, our_items, wd_items, manual):
            rng.shuffle(items)
        return (
            dict(oag_items),
            dict(our_items),
            dict(wd_items),
            manual,
        )

    first = build_master(*scenario(1))
    second = build_master(*scenario(2))
    assert first.airports == second.airports
    assert first.cities == second.cities
    assert first.aliases == second.aliases


# --------------------------------------------------------------------------
# 3-4. read_manual_aliases / write_master
# --------------------------------------------------------------------------


def _write_manual(path: Path, lines: list[str]) -> Path:
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def test_ut_man_001_手作業の別名_csv_の読み込み(tmp_path):
    path = _write_manual(
        tmp_path / "m.csv",
        ["kind,code,alias,lang,is_primary", "airport, hnd , 羽田 ,ja,true", "city,tyo,Tokyo,en,false"],
    )
    assert read_manual_aliases(path) == [
        ManualAlias("airport", "HND", "羽田", "ja", True),
        ManualAlias("city", "TYO", "Tokyo", "en", False),
    ]


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("true", True),
        ("TRUE", True),
        ("True", True),
        (" true ", True),
        ("false", False),
        ("FALSE", False),
        ("", False),
        ("yes", False),
        ("1", False),
    ],
)
def test_ut_man_002_is_primary_の解釈(tmp_path, value, expected):
    lines = ["kind,code,alias,lang,is_primary", f"city,tyo,Tokyo,en,{value}"]
    path = _write_manual(tmp_path / "m.csv", lines)
    assert [m.is_primary for m in read_manual_aliases(path)] == [expected]


def test_ut_man_002_空の別名の行は除外する(tmp_path):
    path = _write_manual(
        tmp_path / "m.csv",
        [
            "kind,code,alias,lang,is_primary",
            "city,tyo,,en,false",
            "city,tyo,   ,en,false",
            "city,tyo,Tokyo,en,false",
        ],
    )
    assert [m.alias for m in read_manual_aliases(path)] == ["Tokyo"]


def test_ut_man_003_ヘッダーだけと列がない(tmp_path):
    header_only = _write_manual(tmp_path / "a.csv", ["kind,code,alias,lang,is_primary"])
    assert read_manual_aliases(header_only) == []
    missing = _write_manual(tmp_path / "b.csv", ["kind,code,alias", "city,tyo,Tokyo"])
    with pytest.raises(KeyError):
        read_manual_aliases(missing)


def test_ut_wrt_001_3つの_csv_の書き出し(tmp_path):
    data = build_master(*_scenario_001(), [])
    out = tmp_path / "out"
    write_master(data, out)
    expected = {
        "airports.csv": ("airport_code,city_code,country,name_en,name_ja,departure_flight_count", 1),
        "cities.csv": ("city_code,country,name_en,name_ja", 1),
        "aliases.csv": ("alias_norm,alias,kind,code,source", len(data.aliases)),
    }
    for name, (header, rows) in expected.items():
        raw = (out / name).read_bytes()
        assert not raw.startswith(b"\xef\xbb\xbf")
        assert b"\r" not in raw
        lines = raw.decode("utf-8").splitlines()
        assert lines[0] == header
        assert len(lines) - 1 == rows
    assert "羽田空港" in (out / "airports.csv").read_text(encoding="utf-8")


def test_ut_wrt_002_カンマ引用符空値(tmp_path):
    data = MasterData(
        airports=[
            {
                "airport_code": "JFK",
                "city_code": "NYC",
                "country": "US",
                "name_en": 'Foo, "Bar" Airport',
                "name_ja": "ジョン・F・ケネディ",
                "departure_flight_count": 1,
            },
            {
                "airport_code": "EWR",
                "city_code": "NYC",
                "country": "US",
                "name_en": "",
                "name_ja": "",
                "departure_flight_count": 0,
            },
        ],
        cities=[{"city_code": "NYC", "country": "US", "name_en": "New York", "name_ja": ""}],
        aliases=[
            {"alias_norm": "o'hare", "alias": "O'Hare", "kind": "airport", "code": "JFK", "source": "manual"}
        ],
    )
    out = tmp_path / "out"
    write_master(data, out)
    with (out / "airports.csv").open(encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    assert rows[0]["name_en"] == 'Foo, "Bar" Airport'
    assert rows[0]["name_ja"] == "ジョン・F・ケネディ"
    assert rows[1]["name_en"] == ""
    with (out / "aliases.csv").open(encoding="utf-8", newline="") as f:
        assert next(csv.DictReader(f))["alias"] == "O'Hare"


def test_ut_wrt_003_書き出したマスタはサーバーの読み込みに通る(tmp_path):
    oag_dict = {
        "HND": oag("HND", "TYO", "JP", 100),
        "NRT": oag("NRT", "TYO", "JP", 60),
        "CGK": oag("CGK", "JKT", "ID", 200),
        "HLP": oag("HLP", "JKT", "ID", 50),
    }
    ourairports = {
        "HND": oa("HND", "Tokyo Haneda International Airport", "Tokyo", "JP"),
        "NRT": oa("NRT", "Narita International Airport", "Narita", "JP"),
        "CGK": oa("CGK", "Soekarno-Hatta", "Jakarta", "ID"),
        "HLP": oa("HLP", "Halim", "Jakarta", "ID"),
    }
    wikidata = {
        "HND": wd("HND", label_ja="羽田空港", city_en="Tokyo", city_ja="東京"),
        "CGK": wd("CGK", city_en="Jabodetabek", city_ja="ジャボデタベック"),
        "HLP": wd("HLP", city_en="Jabodetabek"),
    }
    manual = [man("city", "JKT", "Jakarta", "en", True), man("city", "JKT", "ジャカルタ", "ja", True)]
    data = build_master(oag_dict, ourairports, wikidata, manual)
    out = tmp_path / "out"
    write_master(data, out)
    store = DataStore()
    with store.loading_cursor() as cur:
        airport_count = LocationMasterLoader().load(cur, out)
        assert airport_count == len(data.airports)
        assert cur.execute("SELECT count(*) FROM cities").fetchone()[0] == len(data.cities)
        assert cur.execute("SELECT count(*) FROM location_aliases").fetchone()[0] == len(data.aliases)
        assert cur.execute("SELECT name_ja FROM airports WHERE airport_code = 'NRT'").fetchone() == (None,)
