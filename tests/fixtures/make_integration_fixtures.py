"""結合テスト用のテストデータ（DS-OAG / DS-LOC / DS-MB）。

仕様: docs/tests/integration/server-startup.md 4 章（DS-OAG、DS-LOC）、
location-master-build.md 4 章（DS-MB）。
単体テスト用の tests/fixtures/make_fixtures.py の書き出し関数を再利用する。S3・ネットワークには接続しない。
"""

import csv
import io
from pathlib import Path
from typing import Any

from flight_time_mcp.data.oag_schema import OAG_COLUMNS
from flight_time_mcp.services.text import normalize_text
from tests.fixtures.make_fixtures import oag_row, write_master, write_oag_parquet, write_parquet_columns

# ---------------------------------------------------------------------------
# DS-OAG（oag_small.parquet）
# ---------------------------------------------------------------------------

API_KEY = "test-api-key-0123456789-abcdefghij"
WRONG_API_KEY = "wrong-api-key-0123456789-abcdefghij"

EXPECTED_FLIGHT_ROWS = 23  # 除外条件・変換での除外後の行数
EXPECTED_DROPPED_ROWS = 2  # 変換で落とす行（C）
EXPECTED_RAW_ROWS = 32  # 23 + 7（除外）+ 2（変換で落ちる）

# 空港 → (都市コード, 国)
_AIRPORT_CITY = {
    "HND": ("TYO", "JP"),
    "NRT": ("TYO", "JP"),
    "LHR": ("LON", "GB"),
    "HKG": ("HKG", "HK"),
    "SIN": ("SIN", "SG"),
    "JFK": ("NYC", "US"),
    "CGO": ("CGO", "CN"),
}


def _elapsed(minutes: int) -> str:
    """所要時間（分）を OAG の ELPTIM（HHHMM）にする。"""
    return f"{minutes // 60:03d}{minutes % 60:02d}"


def _flight(
    designator: str,
    route: str,
    dep: str,
    arr: str,
    minutes: int,
    *,
    arrday: str = "",
    stops: int = 0,
    intapt: str = "",
    dup: str = "",
    **extra: str,
) -> dict[str, str | None]:
    """OAG の 1 行（上書きする列だけ）。designator は "JL43"、route は "HND-LHR"。"""
    origin, destination = route.split("-")
    row: dict[str, str | None] = {
        "CARRIER": designator[:2],
        "FLTNO": designator[2:].zfill(4),
        "DEPAPT": origin,
        "DEPCITY": _AIRPORT_CITY[origin][0],
        "DEPCTRY": _AIRPORT_CITY[origin][1],
        "ARRAPT": destination,
        "ARRCITY": _AIRPORT_CITY[destination][0],
        "ARRCTRY": _AIRPORT_CITY[destination][1],
        "DEPTIM": dep,
        "ARRTIM": arr,
        "ARRDAY": arrday,
        "ELPTIM": _elapsed(minutes),
        "STOPS": str(stops),
        "INTAPT": intapt,
        "DUPCARFL": dup,
    }
    row.update(extra)
    return row


# A. 残る行（23 行）
DS_OAG_KEEP: list[dict[str, str | None]] = [
    _flight("JL43", "HND-LHR", "0935", "1500", 865, dup="BA:4603/LA:8911"),
    _flight("NH205", "NRT-LHR", "1045", "1610", 865),
    _flight("NH207", "HND-LHR", "1100", "1625", 865),
    _flight("BA6", "HND-LHR", "1100", "1630", 870),
    _flight("NH201", "NRT-LHR", "1130", "1700", 870),
    _flight("NH203", "NRT-LHR", "1200", "1900", 960, stops=1, intapt="HKG"),
    _flight("NH203", "NRT-HKG", "1200", "1530", 270),
    _flight("NH203", "HKG-LHR", "1700", "2200", 780),
    _flight("BA27", "HKG-LHR", "1430", "1930", 780),
    _flight("JL1", "HND-NRT", "0700", "0810", 70),
    _flight("JL5", "JFK-HND", "1100", "1500", 840, arrday="1"),
    _flight("JL4", "HND-JFK", "0030", "2330", 780, arrday="P"),
    _flight("CX501", "HND-HKG", "0800", "1130", 270),
    _flight("CX503", "NRT-HKG", "1300", "1635", 275),
    _flight("CX505", "HND-HKG", "2100", "0030", 270, arrday="1"),
    _flight("CX507", "HND-HKG", "1800", "2130", 270),
    _flight("SQ891", "HKG-SIN", "1230", "1630", 240),
    _flight("SQ893", "HKG-SIN", "1730", "2130", 240),
    _flight("SQ895", "HKG-SIN", "0130", "0535", 245),
    _flight("SQ897", "HKG-SIN", "0030", "0430", 240),
    _flight("CX501", "HKG-SIN", "1300", "1700", 240),
    _flight("JL707", "HND-HKG", "1000", "1400", 300, stops=1, intapt="TPE"),
    _flight("SQ899", "HKG-SIN", "1330", "1900", 330, stops=1, intapt="BKK"),
]

# B. 除外される行（7 行。1 行 1 条件）
DS_OAG_EXCLUDED: list[dict[str, str | None]] = [
    _flight("JL9001", "HND-LHR", "1000", "1500", 600, SERVICE="F"),
    _flight("JL9002", "HND-LHR", "1000", "1500", 600, SERVICE="U"),
    _flight("JL9003", "HND-LHR", "1000", "1500", 600, SERVICE="V"),
    _flight("BA9004", "HND-LHR", "1000", "1500", 600, OPERATING="N"),
    _flight("JL9005", "HND-NRT", "1000", "1100", 60, GENACFT="TRN"),
    _flight("JL9006", "HND-HND", "1000", "1100", 60),
    _flight("CX9007", "CGO-HKG", "1000", "1500", 300, SERVICE="F"),
]

# C. 変換で落とされる行（2 行）
DS_OAG_INVALID: list[dict[str, str | None]] = [
    _flight("JL9101", "HND-LHR", "2575", "1500", 600),
    _flight("JL9102", "HND-LHR", "1000", "1500", 600, ELPTIM="ABCDE"),
]

# 除外後の出発便数（地点マスタの departure_flight_count と一致させる）
DEPARTURE_COUNTS = {"HND": 9, "NRT": 5, "HKG": 8, "JFK": 1, "LHR": 0, "SIN": 0, "CGO": 0}

assert len(DS_OAG_KEEP) == EXPECTED_FLIGHT_ROWS
assert len(DS_OAG_EXCLUDED) == 7
assert len(DS_OAG_INVALID) == EXPECTED_DROPPED_ROWS


def ds_oag_rows(flight_date: str = "2023-01-05") -> list[dict[str, str | None]]:
    return [{**r, "FLIGHT_DATE": flight_date} for r in (*DS_OAG_KEEP, *DS_OAG_EXCLUDED, *DS_OAG_INVALID)]


def write_ds_oag(path: Path, flight_date: str = "2023-01-05") -> Path:
    """DS-OAG（32 行。除外・変換後は 23 行）。flight_date を変えると日付だけ違う派生データになる。"""
    return write_oag_parquet(path, ds_oag_rows(flight_date))


def write_ds_oag_52cols(path: Path) -> Path:
    """列数不一致用（DS-OAG から最後の 1 列を除いた 52 列）。"""
    columns = OAG_COLUMNS[:-1]
    names = [f"_COL_{i}" for i in range(len(columns))]
    data = []
    for overrides in ds_oag_rows():
        row = oag_row(**overrides)
        data.append([row[c] for c in columns])
    return write_parquet_columns(path, names, data)


# ---------------------------------------------------------------------------
# DS-LOC（locations/{airports,cities,aliases}.csv）
# ---------------------------------------------------------------------------

LOC_CITIES: list[tuple[str, str, str, str]] = [
    ("TYO", "JP", "Tokyo", "東京"),
    ("LON", "GB", "London", "ロンドン"),
    ("YXU", "CA", "London", "ロンドン"),
    ("NYC", "US", "New York", "ニューヨーク"),
    ("DEL", "IN", "New Delhi", "ニューデリー"),
    ("HKG", "HK", "Hong Kong", "香港"),
    ("SIN", "SG", "Singapore", "シンガポール"),
    ("PDX", "US", "Portland", "ポートランド"),
    ("PWM", "US", "Portland", "ポートランド"),
    ("HOU", "US", "Houston", "ヒューストン"),
    ("CGO", "CN", "Zhengzhou", ""),
]

LOC_AIRPORTS: list[tuple[str, str, str, str, str, int]] = [
    ("HND", "TYO", "JP", "Tokyo Haneda International Airport", "羽田空港", 9),
    ("NRT", "TYO", "JP", "Narita International Airport", "成田国際空港", 5),
    ("LHR", "LON", "GB", "London Heathrow Airport", "ヒースロー空港", 0),
    ("LGW", "LON", "GB", "London Gatwick Airport", "ガトウィック空港", 0),
    ("JFK", "NYC", "US", "John F Kennedy International Airport", "ジョン・F・ケネディ国際空港", 1),
    ("LGA", "NYC", "US", "LaGuardia Airport", "ラガーディア空港", 0),
    ("DEL", "DEL", "IN", "Indira Gandhi International Airport", "インディラ・ガンディー国際空港", 0),
    ("HKG", "HKG", "HK", "Hong Kong International Airport", "香港国際空港", 8),
    ("SIN", "SIN", "SG", "Singapore Changi Airport", "チャンギ国際空港", 0),
    ("PDX", "PDX", "US", "Portland International Airport", "ポートランド国際空港", 0),
    ("PWM", "PWM", "US", "Portland International Jetport", "ポートランド国際ジェットポート", 0),
    ("IAH", "HOU", "US", "George Bush Intercontinental Airport", "ジョージ・ブッシュ空港", 0),
    ("HOU", "HOU", "US", "William P Hobby Airport", "ウィリアム・P・ホビー空港", 0),
    ("YXU", "YXU", "CA", "London International Airport", "ロンドン国際空港", 0),
    ("CGO", "CGO", "CN", "Zhengzhou Xinzheng International Airport", "", 0),
]  # fmt: skip

# (kind, code, [(alias, source), ...])。alias_norm は normalize_text で作る
_LOC_ALIAS_SPEC: list[tuple[str, str, list[tuple[str, str]]]] = [
    ("city", "TYO", [("tokyo", "wikidata"), ("東京", "wikidata"), ("東京都", "wikidata")]),
    (
        "airport",
        "HND",
        [
            ("Tokyo Haneda International Airport", "ourairports"),
            ("羽田空港", "wikidata"),
            ("羽田", "manual"),
        ],
    ),
    (
        "airport",
        "NRT",
        [
            ("Narita International Airport", "ourairports"),
            ("成田国際空港", "wikidata"),
            ("成田", "manual"),
        ],
    ),
    ("city", "LON", [("london", "wikidata"), ("ロンドン", "manual")]),
    ("city", "YXU", [("london", "wikidata"), ("ロンドン", "wikidata")]),
    ("airport", "LHR", [("London Heathrow Airport", "ourairports"), ("ヒースロー空港", "wikidata")]),
    ("airport", "LGW", [("London Gatwick Airport", "ourairports")]),
    ("airport", "YXU", [("London International Airport", "ourairports")]),
    ("city", "NYC", [("new york", "manual"), ("ニューヨーク", "wikidata")]),
    ("airport", "JFK", [("John F Kennedy International Airport", "ourairports")]),
    ("airport", "LGA", [("LaGuardia Airport", "ourairports")]),
    ("city", "DEL", [("new delhi", "wikidata"), ("ニューデリー", "wikidata")]),
    ("airport", "DEL", [("Indira Gandhi International Airport", "ourairports")]),
    ("city", "HKG", [("hong kong", "wikidata"), ("香港", "wikidata")]),
    ("airport", "HKG", [("Hong Kong International Airport", "ourairports")]),
    ("city", "SIN", [("singapore", "wikidata"), ("シンガポール", "wikidata")]),
    ("airport", "SIN", [("Singapore Changi Airport", "ourairports")]),
    ("city", "PDX", [("portland", "wikidata"), ("ポートランド", "wikidata")]),
    ("city", "PWM", [("portland", "wikidata"), ("ポートランド", "wikidata")]),
    ("airport", "PDX", [("Portland International Airport", "ourairports")]),
    ("airport", "PWM", [("Portland International Jetport", "ourairports")]),
    ("city", "HOU", [("houston", "wikidata"), ("ヒューストン", "wikidata")]),
    ("airport", "IAH", [("George Bush Intercontinental Airport", "ourairports")]),
    ("airport", "HOU", [("William P. Hobby Airport", "ourairports")]),
    ("city", "CGO", [("zhengzhou", "wikidata")]),
]

LOC_ALIASES: list[tuple[str, str, str, str, str]] = [
    (normalize_text(alias), alias, kind, code, source)
    for kind, code, items in _LOC_ALIAS_SPEC
    for alias, source in items
]


def write_ds_loc(directory: Path) -> Path:
    return write_master(directory, LOC_CITIES, LOC_AIRPORTS, LOC_ALIASES)


def write_ds_loc_no_hkg(directory: Path) -> Path:
    """HKG の空港・都市・別名を除いた地点マスタ（master_mismatch 用）。"""
    return write_master(
        directory,
        [r for r in LOC_CITIES if r[0] != "HKG"],
        [r for r in LOC_AIRPORTS if r[0] != "HKG"],
        [r for r in LOC_ALIASES if r[3] != "HKG"],
    )


# ---------------------------------------------------------------------------
# DS-MB（地点マスタ作成 B-01 用。外部サービスのモック応答）
# ---------------------------------------------------------------------------

OURAIRPORTS_HEADER = ("iata_code", "name", "municipality", "iso_country", "type")

DSMB_OURAIRPORTS: list[tuple[str, str, str, str, str]] = [
    ("HND", "Tokyo Haneda International Airport", "Tokyo", "JP", "large_airport"),
    ("HND", "Old Haneda Field", "Tokyo", "JP", "closed"),
    ("NRT", "Narita International Airport", "Narita", "JP", "large_airport"),
    ("LHR", "Heathrow Airport", "London", "GB", "large_airport"),
    ("HKG", "Hong Kong International Airport", "Hong Kong", "HK", "large_airport"),
    ("SIN", "Singapore Changi Airport", "Singapore", "SG", "large_airport"),
    ("JFK", "John F Kennedy International Airport", "New York", "US", "large_airport"),
    ("XXX", "Unused Airfield", "Nowhere", "ZZ", "small_airport"),
]

# DS-MB-JKT（ジャカルタ）。OurAirports の municipality はどちらも Jakarta
DSMB_JKT_OURAIRPORTS: list[tuple[str, str, str, str, str]] = [
    ("CGK", "Soekarno-Hatta International Airport", "Jakarta", "ID", "large_airport"),
    ("HLP", "Halim Perdanakusuma International Airport", "Jakarta", "ID", "medium_airport"),
]

# (kind, code, alias, lang, is_primary)
DSMB_MANUAL: list[tuple[str, str, str, str, str]] = [
    ("airport", "HND", "羽田", "ja", "false"),
    ("airport", "NRT", "成田", "ja", "false"),
    ("city", "NYC", "ニューヨーク", "ja", "true"),
    ("city", "LON", "ロンドン", "ja", "false"),
]
DSMB_MANUAL_HEADER = ("kind", "code", "alias", "lang", "is_primary")
DSMB_JKT_MANUAL: list[tuple[str, str, str, str, str]] = [("city", "JKT", "Jakarta", "en", "true")]


def ourairports_csv(rows: list[tuple[str, str, str, str, str]] = DSMB_OURAIRPORTS) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(OURAIRPORTS_HEADER)
    writer.writerows(rows)
    return buffer.getvalue()


def wd_binding(
    qid: str,
    iata: str,
    *,
    label_ja: str | None = None,
    label_en: str | None = None,
    alt_ja: tuple[str, ...] = (),
    alt_en: tuple[str, ...] = (),
    city_ja: str | None = None,
    city_en: str | None = None,
    dissolved: str | None = None,
) -> dict[str, Any]:
    """Wikidata の SPARQL 結果の 1 行（application/sparql-results+json の binding）。"""

    def lit(value: str) -> dict[str, str]:
        return {"type": "literal", "value": value}

    binding: dict[str, Any] = {
        "item": {"type": "uri", "value": f"http://www.wikidata.org/entity/{qid}"},
        "iata": lit(iata),
    }
    optional = {
        "labelJa": label_ja,
        "labelEn": label_en,
        "cityJa": city_ja,
        "cityEn": city_en,
        "dissolved": dissolved,
        "altJa": "|".join(alt_ja) or None,
        "altEn": "|".join(alt_en) or None,
    }
    binding.update({key: lit(value) for key, value in optional.items() if value})
    return binding


DSMB_WIKIDATA: list[dict[str, Any]] = [
    wd_binding(
        "Q1",
        "HND",
        label_ja="東京国際空港",
        label_en="Tokyo International Airport",
        alt_ja=("羽田空港",),
        alt_en=("Haneda Airport", "RJTT"),
        city_ja="東京",
        city_en="Tokyo",
    ),
    wd_binding(
        "Q99999",
        "HND",
        label_ja="旧羽田",
        label_en="Old Haneda",
        dissolved="1990-01-01T00:00:00Z",
    ),
    wd_binding(
        "Q3",
        "NRT",
        label_ja="成田国際空港",
        label_en="Narita International Airport",
        alt_ja=("成",),
        alt_en=("RJAA",),
        city_ja="東京都",
        city_en="Tokyo",
    ),
    wd_binding(
        "Q4",
        "LHR",
        label_ja="ロンドン・ヒースロー空港",
        label_en="Heathrow Airport",
        city_ja="ロンドン",
        city_en="London",
    ),
    wd_binding(
        "Q5",
        "HKG",
        label_ja="香港国際空港",
        label_en="Hong Kong International Airport",
        city_ja="香港",
        city_en="Hong Kong",
    ),
    wd_binding(
        "Q6",
        "SIN",
        label_en="Singapore Changi Airport",
        city_ja="シンガポール",
        city_en="Singapore",
    ),
    wd_binding(
        "Q7",
        "JFK",
        label_ja="ジョン・F・ケネディ国際空港",
        label_en="John F. Kennedy International Airport",
        city_ja="ニューヨーク郡",
        city_en="New York County",
    ),
]

DSMB_JKT_WIKIDATA: list[dict[str, Any]] = [
    wd_binding("Q10", "CGK", label_en="Soekarno-Hatta International Airport", city_en="Jabodetabek"),
    wd_binding("Q11", "HLP", label_en="Halim Perdanakusuma International Airport", city_en="Jabodetabek"),
]
