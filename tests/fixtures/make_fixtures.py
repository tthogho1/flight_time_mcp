"""テストデータの生成（FX-OAG-BASE / FX-OAG-MAIN / FX-MASTER / FX-MASTER-SPRING）。

OAG の Parquet は本物と同じ形式（列名なしの 53 列 `_COL_0`〜`_COL_52`、全列 VARCHAR）で DuckDB を使って作る。
S3 やネットワークには接続しない。
"""

import csv
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

import duckdb

from flight_time_mcp.data.oag_schema import OAG_COLUMNS

# ---------------------------------------------------------------------------
# OAG（Parquet）
# ---------------------------------------------------------------------------

# FX-OAG-BASE: 正常な 1 行の既定値（指定のない列は空文字）
OAG_BASE: dict[str, str | None] = dict.fromkeys(OAG_COLUMNS, "")
OAG_BASE.update(
    {
        "CARRIER": "JL",
        "FLTNO": "0001",
        "FLTSUFFX": "",
        "DEPAPT": "HND",
        "DEPCITY": "TYO",
        "DEPCTRY": "JP",
        "DEPTERM": "",
        "ARRAPT": "LHR",
        "ARRCITY": "LON",
        "ARRCTRY": "GB",
        "ARRTERM": "",
        "DEPTIM": "1000",
        "ARRTIM": "1500",
        "ARRDAY": "",
        "ELPTIM": "01000",
        "FLIGHT_DATE": "2023-01-05",
        "STOPS": "0",
        "GENACFT": "789",
        "SERVICE": "J",
        "OPERATING": "",
        "DUPCARFL": "",
        "INTAPT": "",
        "DISTANCE": "5959",
    }
)


def _sql_literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def write_parquet_columns(
    path: Path, column_names: Sequence[str], rows: Iterable[Sequence[str | None]]
) -> Path:
    """全列 VARCHAR の Parquet を、指定した列名と行で作る。"""
    con = duckdb.connect(":memory:")
    try:
        cols = ", ".join(f'"{name}" VARCHAR' for name in column_names)
        con.execute(f"CREATE TABLE t ({cols})")
        placeholders = ", ".join("?" for _ in column_names)
        row_list = [list(r) for r in rows]
        if row_list:
            con.executemany(f"INSERT INTO t VALUES ({placeholders})", row_list)  # noqa: S608
        path.parent.mkdir(parents=True, exist_ok=True)
        con.execute(f"COPY t TO {_sql_literal(str(path))} (FORMAT PARQUET)")
    finally:
        con.close()
    return path


def oag_row(**overrides: str | None) -> dict[str, str | None]:
    """FX-OAG-BASE に上書きした 1 行（OAG の列名 → 値）。"""
    unknown = set(overrides) - set(OAG_COLUMNS)
    if unknown:
        raise KeyError(f"unknown OAG columns: {sorted(unknown)}")
    row = dict(OAG_BASE)
    row.update(overrides)
    return row


def write_oag_parquet(path: Path, rows: Iterable[Mapping[str, str | None]]) -> Path:
    """OAG 形式（`_COL_0`〜`_COL_52`、全列 VARCHAR）の Parquet を作る。rows は列名 → 上書きする値。"""
    names = [f"_COL_{i}" for i in range(len(OAG_COLUMNS))]
    data = []
    for overrides in rows:
        row = oag_row(**overrides)
        data.append([row[c] for c in OAG_COLUMNS])
    return write_parquet_columns(path, names, data)


# FX-OAG-MAIN（32 行）。(a) 残る 15 行、(b) 除外条件で落ちる 11 行、(c) 時刻等が不正で落ちる 6 行
_M12_DEST = {"ARRAPT": "SYD", "ARRCITY": "SYD", "ARRCTRY": "AU"}
_HNL = {"ARRAPT": "HNL", "ARRCITY": "HNL", "ARRCTRY": "US"}

OAG_MAIN_KEEP: list[dict[str, str | None]] = [
    {  # M01
        "FLTNO": "0043",
        "FLTSUFFX": None,
        "DEPTERM": "3",
        "ARRTERM": "2",
        "DEPTIM": "2225",
        "ARRTIM": "0355",
        "ARRDAY": "1",
        "ELPTIM": "01430",
        "DUPCARFL": "BA:0007/AA:6003",
    },
    {  # M02
        "CARRIER": "NH",
        "FLTNO": "0211",
        "ARRTERM": "2",
        "DEPTIM": "1100",
        "ARRTIM": "1635",
        "ELPTIM": "01435",
        "GENACFT": "77W",
        "DUPCARFL": None,
        "DISTANCE": None,
    },
    {  # M03
        "CARRIER": "BA",
        "FLTNO": "0008",
        "DEPAPT": "NRT",
        "ARRAPT": "LGW",
        "DEPTIM": "1000",
        "ARRTIM": "1520",
        "ELPTIM": "01420",
        "GENACFT": "388",
        "DISTANCE": "6000",
    },
    {  # M04
        "FLTNO": "0401",
        "DEPTIM": "0900",
        "ARRTIM": "1900",
        "ELPTIM": "01800",
        "STOPS": "1",
        "INTAPT": "ANC",
        "GENACFT": "788",
        "DISTANCE": "6500",
    },
    {  # M05
        "FLTNO": "0403",
        "DEPTIM": "1500",
        "ARRTIM": "0600",
        "ARRDAY": "1",
        "ELPTIM": "02000",
        "STOPS": "2",
        "INTAPT": "ANC SEA",
        "GENACFT": "788",
        "DISTANCE": "6500",
    },
    {  # M06
        "CARRIER": "BA",
        "FLTNO": "0005",
        "DEPAPT": "LHR",
        "DEPCITY": "LON",
        "DEPCTRY": "GB",
        "ARRAPT": "HND",
        "ARRCITY": "TYO",
        "ARRCTRY": "JP",
        "DEPTIM": "1300",
        "ARRTIM": "0925",
        "ARRDAY": "1",
        "ELPTIM": "01325",
        "GENACFT": "744",
    },
    {  # M07
        "FLTNO": "0005",
        "DEPAPT": "JFK",
        "DEPCITY": "NYC",
        "DEPCTRY": "US",
        "ARRAPT": "HND",
        "ARRCITY": "TYO",
        "ARRCTRY": "JP",
        "DEPTIM": "1100",
        "ARRTIM": "1400",
        "ARRDAY": "1",
        "ELPTIM": "01300",
        "GENACFT": "77W",
    },
    {  # M08
        "FLTNO": "0072",
        **_HNL,
        "DEPTIM": "0600",
        "ARRTIM": "1800",
        "ARRDAY": "P",
        "ELPTIM": "00700",
    },
    {  # M09
        "FLTNO": "0000",
        **_HNL,
        "DEPTIM": "0000",
        "ARRTIM": "2359",
        "ARRDAY": "2",
        "ELPTIM": "01000",
    },
    {  # M10
        "FLTNO": "0001",
        **_HNL,
        "DEPTIM": "2359",
        "ARRTIM": "0000",
        "ELPTIM": "00001",
    },
    {  # M11
        "FLTNO": "0771",
        "FLTSUFFX": "A",
        **_M12_DEST,
        "DEPTIM": "0800",
        "ARRTIM": "1830",
        "ELPTIM": "00930",
        "SERVICE": "J",
    },
    {  # M12
        "CARRIER": "QF",
        "FLTNO": "0026",
        **_M12_DEST,
        "DEPTIM": "0900",
        "ARRTIM": "1930",
        "ELPTIM": "00930",
        "SERVICE": "S",
    },
    {  # M13
        "CARRIER": "QF",
        "FLTNO": "0027",
        **_M12_DEST,
        "DEPTIM": "1000",
        "ARRTIM": "2030",
        "ELPTIM": "00930",
        "SERVICE": "G",
    },
    {  # M14
        "CARRIER": "QF",
        "FLTNO": "0028",
        **_M12_DEST,
        "DEPTIM": "1100",
        "ARRTIM": "2130",
        "ELPTIM": "00930",
        "SERVICE": "Q",
    },
    {  # M15
        "CARRIER": "QF",
        "FLTNO": "0029",
        **_M12_DEST,
        "DEPTIM": "1200",
        "ARRTIM": "2230",
        "ELPTIM": "00930",
        "SERVICE": "C",
    },
]

OAG_MAIN_EXCLUDED: list[dict[str, str | None]] = [
    {"FLTNO": "9001", "SERVICE": "F"},
    {"FLTNO": "9002", "SERVICE": "A"},
    {"FLTNO": "9003", "SERVICE": "M"},
    {"FLTNO": "9004", "SERVICE": "U"},
    {"FLTNO": "9005", "SERVICE": "V"},
    {"CARRIER": "BA", "FLTNO": "0007", "OPERATING": "N"},
    {"FLTNO": "9007", "GENACFT": "TRN"},
    {"FLTNO": "9008", "GENACFT": "BUS"},
    {"FLTNO": "9009", "GENACFT": "LCH"},
    {"FLTNO": "9010", "GENACFT": "TRS"},
    {"FLTNO": "9011", "ARRAPT": "HND", "ARRCITY": "TYO"},
]

OAG_MAIN_INVALID: list[dict[str, str | None]] = [
    {"FLTNO": "9101", "DEPTIM": "ABCD"},
    {"FLTNO": "9102", "DEPTIM": "2400"},
    {"FLTNO": "9103", "ARRTIM": "2460"},
    {"FLTNO": "9104", "ELPTIM": "00000"},
    {"FLTNO": "9105", "ARRDAY": "3"},
    {"FLTNO": "9106", "ARRDAY": "X"},
]


def oag_main_rows() -> list[dict[str, str | None]]:
    return [*OAG_MAIN_KEEP, *OAG_MAIN_EXCLUDED, *OAG_MAIN_INVALID]


def write_oag_main(path: Path) -> Path:
    return write_oag_parquet(path, oag_main_rows())


# ---------------------------------------------------------------------------
# 地点マスタ（CSV）
# ---------------------------------------------------------------------------

CITIES_HEADER = ("city_code", "country", "name_en", "name_ja")
AIRPORTS_HEADER = (
    "airport_code",
    "city_code",
    "country",
    "name_en",
    "name_ja",
    "departure_flight_count",
)
ALIASES_HEADER = ("alias_norm", "alias", "kind", "code", "source")

FX_CITIES: list[tuple[str, str, str, str]] = [
    ("TYO", "JP", "Tokyo", "東京"),
    ("LON", "GB", "London", "ロンドン"),
    ("NYC", "US", "New York", "ニューヨーク"),
    ("HOU", "US", "Houston", "ヒューストン"),
    ("PDX", "US", "Portland", "ポートランド"),
    ("PWM", "US", "Portland", "ポートランド"),
    ("SYD", "AU", "Sydney", "シドニー"),
    ("DEL", "IN", "New Delhi", "ニューデリー"),
    ("YXU", "CA", "London", "ロンドン"),
    ("HNL", "US", "Honolulu", "ホノルル"),
    ("SIN", "SG", "Singapore", "シンガポール"),
    ("HKG", "HK", "Hong Kong", "香港"),
    ("DXB", "AE", "Dubai", "ドバイ"),
    ("OSA", "JP", "Osaka", "大阪"),
    ("ZZZ", "ZZ", "Zed Town", ""),
]

FX_AIRPORTS: list[tuple[str, str, str, str, str, int]] = [
    ("HND", "TYO", "JP", "Tokyo Haneda International Airport", "羽田空港", 100),
    ("NRT", "TYO", "JP", "Narita International Airport", "成田国際空港", 60),
    ("LHR", "LON", "GB", "London Heathrow Airport", "ヒースロー空港", 90),
    ("LGW", "LON", "GB", "London Gatwick Airport", "ガトウィック空港", 30),
    ("JFK", "NYC", "US", "John F Kennedy International Airport", "ジョン・F・ケネディ国際空港", 80),
    ("EWR", "NYC", "US", "Newark Liberty International Airport", "ニューアーク・リバティー国際空港", 50),
    ("IAH", "HOU", "US", "George Bush Intercontinental Airport", "ジョージ・ブッシュ・インターコンチネンタル空港", 70),  # noqa: E501
    ("HOU", "HOU", "US", "William P Hobby Airport", "ウィリアム・P・ホビー空港", 20),
    ("PDX", "PDX", "US", "Portland International Airport", "ポートランド国際空港", 25),
    ("PWM", "PWM", "US", "Portland International Jetport", "ポートランド国際ジェットポート", 25),
    ("SYD", "SYD", "AU", "Sydney Kingsford Smith Airport", "シドニー国際空港", 40),
    ("DEL", "DEL", "IN", "Indira Gandhi International Airport", "インディラ・ガンディー国際空港", 35),
    ("YXU", "YXU", "CA", "London International Airport", "ロンドン国際空港", 5),
    ("HNL", "HNL", "US", "Daniel K Inouye International Airport", "ダニエル・K・イノウエ国際空港", 15),
    ("SIN", "SIN", "SG", "Singapore Changi Airport", "チャンギ国際空港", 45),
    ("HKG", "HKG", "HK", "Hong Kong International Airport", "香港国際空港", 42),
    ("DXB", "DXB", "AE", "Dubai International Airport", "ドバイ国際空港", 38),
]  # fmt: skip

# (kind, code, [(alias_norm, source), ...])
_ALIAS_SPEC: list[tuple[str, str, list[tuple[str, str]]]] = [
    ("city", "TYO", [("tokyo", "wikidata"), ("東京", "wikidata"), ("東京都", "wikidata")]),
    (
        "airport",
        "HND",
        [
            ("羽田", "manual"),
            ("羽田空港", "wikidata"),
            ("haneda", "wikidata"),
            ("tokyo haneda international airport", "ourairports"),
        ],
    ),
    (
        "airport",
        "NRT",
        [
            ("成田", "manual"),
            ("成田国際空港", "wikidata"),
            ("narita", "wikidata"),
            ("narita international airport", "ourairports"),
        ],
    ),
    ("city", "LON", [("london", "wikidata"), ("ロンドン", "manual")]),
    ("city", "YXU", [("london", "wikidata"), ("ロンドン", "wikidata")]),
    (
        "airport",
        "LHR",
        [("heathrow", "wikidata"), ("ヒースロー", "wikidata"), ("london heathrow airport", "ourairports")],
    ),
    ("airport", "LGW", [("gatwick", "wikidata"), ("london gatwick airport", "ourairports")]),
    (
        "airport",
        "YXU",
        [("london international airport", "ourairports"), ("ロンドン国際空港", "wikidata")],
    ),
    ("city", "NYC", [("new york", "wikidata"), ("ニューヨーク", "wikidata")]),
    (
        "airport",
        "JFK",
        [("kennedy", "wikidata"), ("john f kennedy international airport", "ourairports")],
    ),
    (
        "airport",
        "EWR",
        [("newark", "wikidata"), ("newark liberty international airport", "ourairports")],
    ),
    ("city", "DEL", [("new delhi", "wikidata"), ("ニューデリー", "wikidata")]),
    ("airport", "DEL", [("indira gandhi international airport", "ourairports")]),
    ("city", "HOU", [("houston", "wikidata"), ("ヒューストン", "wikidata")]),
    ("airport", "IAH", [("george bush intercontinental airport", "ourairports")]),
    ("airport", "HOU", [("william p hobby airport", "ourairports"), ("hobby", "wikidata")]),
    ("city", "PDX", [("portland", "wikidata"), ("ポートランド", "wikidata")]),
    ("city", "PWM", [("portland", "wikidata"), ("ポートランド", "wikidata")]),
    ("airport", "PDX", [("portland international airport", "ourairports")]),
    ("airport", "PWM", [("portland international jetport", "ourairports")]),
    ("city", "SYD", [("sydney", "wikidata"), ("シドニー", "wikidata")]),
    ("airport", "SYD", [("sydney", "wikidata"), ("sydney kingsford smith airport", "ourairports")]),
    ("city", "SIN", [("singapore", "wikidata"), ("シンガポール", "wikidata")]),
    ("airport", "SIN", [("singapore changi airport", "ourairports")]),
    ("city", "HKG", [("hong kong", "wikidata"), ("香港", "wikidata")]),
    ("airport", "HKG", [("hong kong international airport", "ourairports")]),
    ("city", "DXB", [("dubai", "wikidata"), ("ドバイ", "wikidata")]),
    ("airport", "DXB", [("dubai international airport", "ourairports")]),
    ("city", "HNL", [("honolulu", "wikidata"), ("ホノルル", "wikidata")]),
    ("airport", "HNL", [("daniel k inouye international airport", "ourairports")]),
    ("city", "OSA", [("osaka", "wikidata"), ("大阪", "wikidata")]),
    ("city", "ZZZ", [("zed town", "wikidata")]),
]

FX_ALIASES: list[tuple[str, str, str, str, str]] = [
    (alias, alias, kind, code, source) for kind, code, items in _ALIAS_SPEC for alias, source in items
]


def _write_csv(path: Path, header: Sequence[str], rows: Iterable[Sequence[Any]]) -> None:
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(header)
        writer.writerows(rows)


def edit_csv(path: Path, transform: Callable[[list[list[str]]], list[list[str]]]) -> None:
    """CSV を読み、行（ヘッダーを含む）の一覧に transform を適用して書き戻す。"""
    with path.open(encoding="utf-8", newline="") as f:
        rows = [list(r) for r in csv.reader(f)]
    new_rows = transform(rows)
    with path.open("w", encoding="utf-8", newline="") as f:
        csv.writer(f).writerows(new_rows)


def write_master(
    directory: Path,
    cities: Iterable[Sequence[Any]] = (),
    airports: Iterable[Sequence[Any]] = (),
    aliases: Iterable[Sequence[Any]] = (),
) -> Path:
    """地点マスタ 3 つの CSV（UTF-8、BOM なし、ヘッダーあり）を作る。"""
    directory.mkdir(parents=True, exist_ok=True)
    _write_csv(directory / "cities.csv", CITIES_HEADER, cities)
    _write_csv(directory / "airports.csv", AIRPORTS_HEADER, airports)
    _write_csv(directory / "aliases.csv", ALIASES_HEADER, aliases)
    return directory


def write_fx_master(directory: Path) -> Path:
    return write_master(directory, FX_CITIES, FX_AIRPORTS, FX_ALIASES)


def write_spring_master(directory: Path, count: int) -> Path:
    """FX-MASTER-SPRING: 全都市に `springfield`（city、wikidata）が付いた count 件の都市。空港なし。"""
    codes = ["SP1", "SP2", "SP3", "SP4", "SP5", "SP6", "SP7", "SP8", "SP9", "SPA", "SPB", "SPC"][:count]
    cities = [(c, "US", f"Springfield {c}", "") for c in codes]
    aliases = [("springfield", "springfield", "city", c, "wikidata") for c in codes]
    return write_master(directory, cities, [], aliases)
