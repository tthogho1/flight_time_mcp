"""DDL と SQL（詳細設計 4 章）。SQL はこのモジュールにだけ書く（詳細設計 3-4）。

入力値は必ず名前付きパラメータ（$name）で渡す。このモジュール内で文字列を組み立てているのは、
定数（列名・照合条件）だけである。
"""

from flight_time_mcp.data.oag_schema import OAG_COLUMNS

# ---------------------------------------------------------------------------
# DDL（4-1）
# ---------------------------------------------------------------------------

DDL_CITIES = """
CREATE TABLE cities (
  city_code  VARCHAR PRIMARY KEY CHECK (regexp_full_match(city_code, '[A-Z0-9]{3}')),
  country    VARCHAR NOT NULL CHECK (length(country) = 2),
  name_en    VARCHAR,
  name_ja    VARCHAR
)
"""

DDL_AIRPORTS = """
CREATE TABLE airports (
  airport_code           VARCHAR PRIMARY KEY CHECK (regexp_full_match(airport_code, '[A-Z0-9]{3}')),
  city_code              VARCHAR NOT NULL,
  country                VARCHAR NOT NULL CHECK (length(country) = 2),
  name_en                VARCHAR,
  name_ja                VARCHAR,
  departure_flight_count INTEGER NOT NULL DEFAULT 0 CHECK (departure_flight_count >= 0)
)
"""

DDL_LOCATION_ALIASES = """
CREATE TABLE location_aliases (
  alias_norm VARCHAR NOT NULL CHECK (length(alias_norm) > 0),
  alias      VARCHAR NOT NULL,
  kind       VARCHAR NOT NULL CHECK (kind IN ('airport', 'city')),
  code       VARCHAR NOT NULL,
  source     VARCHAR NOT NULL CHECK (source IN ('ourairports', 'wikidata', 'manual')),
  PRIMARY KEY (alias_norm, kind, code)
)
"""

DDL_FLIGHTS = """
CREATE TABLE flights (
  carrier              VARCHAR  NOT NULL,
  flight_no            VARCHAR  NOT NULL,
  flight_suffix        VARCHAR  NOT NULL DEFAULT '',
  flight_number        VARCHAR  NOT NULL,
  origin_airport       VARCHAR  NOT NULL,
  origin_city          VARCHAR  NOT NULL,
  origin_terminal      VARCHAR,
  destination_airport  VARCHAR  NOT NULL,
  destination_city     VARCHAR  NOT NULL,
  destination_terminal VARCHAR,
  departure_minute     SMALLINT NOT NULL CHECK (departure_minute BETWEEN 0 AND 1439),
  arrival_minute       SMALLINT NOT NULL CHECK (arrival_minute BETWEEN 0 AND 1439),
  arrival_day_offset   SMALLINT NOT NULL CHECK (arrival_day_offset BETWEEN -1 AND 2),
  duration_minutes     SMALLINT NOT NULL CHECK (duration_minutes > 0),
  stops                SMALLINT NOT NULL CHECK (stops >= 0),
  via_airports         VARCHAR[] NOT NULL,
  aircraft             VARCHAR  NOT NULL,
  distance_miles       INTEGER,
  codeshares           VARCHAR[] NOT NULL,
  flight_date          DATE     NOT NULL,
  CHECK (origin_airport <> destination_airport),
  PRIMARY KEY (carrier, flight_no, flight_suffix, origin_airport, destination_airport)
)
"""

# 索引（4-5）。INSERT の後に作る
INDEXES_MASTER = (
    "CREATE INDEX idx_airports_city_code ON airports (city_code)",
    "CREATE INDEX idx_location_aliases_alias_norm ON location_aliases (alias_norm)",
)
INDEXES_FLIGHTS = (
    "CREATE INDEX idx_flights_origin_dest ON flights (origin_airport, destination_airport)",
    "CREATE INDEX idx_flights_destination ON flights (destination_airport)",
)

# ---------------------------------------------------------------------------
# OAG の読み込み（4-2）
# ---------------------------------------------------------------------------

COUNT_PARQUET_COLUMNS = r"""
SELECT count(*) FROM parquet_schema($path) WHERE name LIKE '\_COL\_%' ESCAPE '\'
"""

# SQL-L01: 列名の割り当て（列名は定数 OAG_COLUMNS から生成する）
LOAD_OAG_RAW = (
    "CREATE OR REPLACE TEMP TABLE oag_raw AS SELECT "
    + ", ".join(f'_COL_{i} AS "{name}"' for i, name in enumerate(OAG_COLUMNS))
    + " FROM read_parquet($path)"
)

# 除外条件（Q-05 確定、基本設計 6-3）
_OAG_FILTER = """
  SERVICE IN ('J', 'S', 'G', 'Q', 'C')
  AND OPERATING <> 'N'
  AND GENACFT NOT IN ('TRN', 'BUS', 'LCH', 'TRS')
  AND DEPAPT <> ARRAPT
"""

COUNT_OAG_RAW = "SELECT count(*) FROM oag_raw"
COUNT_OAG_FILTERED = "SELECT count(*) FROM oag_raw WHERE " + _OAG_FILTER

# SQL-L02: flights の作成（除外条件と型変換）
INSERT_FLIGHTS = (
    """
INSERT INTO flights
WITH src AS (
  SELECT *,
    try_cast(substr(DEPTIM, 1, 2) AS INTEGER) * 60 + try_cast(substr(DEPTIM, 3, 2) AS INTEGER) AS dep_m,
    try_cast(substr(ARRTIM, 1, 2) AS INTEGER) * 60 + try_cast(substr(ARRTIM, 3, 2) AS INTEGER) AS arr_m,
    try_cast(substr(ELPTIM, 1, 3) AS INTEGER) * 60 + try_cast(substr(ELPTIM, 4, 2) AS INTEGER) AS dur_m,
    CASE coalesce(ARRDAY, '') WHEN '' THEN 0 WHEN 'P' THEN -1 ELSE try_cast(ARRDAY AS INTEGER) END AS day_off,
    coalesce(nullif(ltrim(FLTNO, '0'), ''), '0') AS fno,
    coalesce(FLTSUFFX, '') AS sfx
  FROM oag_raw
  WHERE """
    + _OAG_FILTER
    + """
)
SELECT
  CARRIER,
  fno,
  sfx,
  CARRIER || fno || sfx,
  DEPAPT, DEPCITY, nullif(DEPTERM, ''),
  ARRAPT, ARRCITY, nullif(ARRTERM, ''),
  dep_m, arr_m, day_off, dur_m,
  CAST(STOPS AS SMALLINT),
  regexp_extract_all(coalesce(INTAPT, ''), '[A-Z0-9]{3}'),
  GENACFT,
  CAST(DISTANCE AS INTEGER),
  CASE WHEN coalesce(DUPCARFL, '') = '' THEN []::VARCHAR[]
       ELSE list_transform(string_split(DUPCARFL, '/'),
              lambda x: split_part(x, ':', 1) || coalesce(nullif(ltrim(split_part(x, ':', 2), '0'), ''), '0'))
  END,
  FLIGHT_DATE
FROM src
WHERE dep_m BETWEEN 0 AND 1439
  AND arr_m BETWEEN 0 AND 1439
  AND dur_m > 0
  AND day_off BETWEEN -1 AND 2
ORDER BY DEPAPT, ARRAPT, dep_m
"""
)

DROP_OAG_RAW = "DROP TABLE IF EXISTS oag_raw"
COUNT_FLIGHTS = "SELECT count(*) FROM flights"

# 地点マスタ作成（B-01）用: 除外前の全行から 空港 → 都市・国 の対応を取る
OAG_AIRPORT_CITY_PAIRS = """
SELECT airport_code, city_code, country, count(*) AS n FROM (
  SELECT DEPAPT AS airport_code, DEPCITY AS city_code, DEPCTRY AS country FROM oag_raw
  UNION ALL
  SELECT ARRAPT, ARRCITY, ARRCTRY FROM oag_raw
)
GROUP BY ALL
ORDER BY airport_code, n DESC
"""

# B-01 用: 除外後の空港ごとの出発便数
FLIGHT_COUNTS_BY_AIRPORT = """
SELECT origin_airport AS airport_code, count(*) AS departure_flight_count
FROM flights GROUP BY ALL
"""

# ---------------------------------------------------------------------------
# 地点マスタの読み込み（4-3 SQL-L03）。空文字は NULL にする
# ---------------------------------------------------------------------------

INSERT_CITIES = """
INSERT INTO cities
SELECT city_code, country, nullif(name_en, ''), nullif(name_ja, '')
FROM read_csv($path, header = true, all_varchar = true, quote = '"', escape = '"')
"""

INSERT_AIRPORTS = """
INSERT INTO airports
SELECT airport_code, city_code, country, nullif(name_en, ''), nullif(name_ja, ''),
       CAST(departure_flight_count AS INTEGER)
FROM read_csv($path, header = true, all_varchar = true, quote = '"', escape = '"')
"""

INSERT_LOCATION_ALIASES = """
INSERT INTO location_aliases
SELECT alias_norm, alias, kind, code, source
FROM read_csv($path, header = true, all_varchar = true, quote = '"', escape = '"')
"""

COUNT_AIRPORTS = "SELECT count(*) FROM airports"

# SQL-L04: 整合性確認（地点マスタにないコードの数）
MASTER_MISMATCH = """
SELECT
  (SELECT count(DISTINCT origin_airport) FROM flights f
     WHERE NOT EXISTS (SELECT 1 FROM airports a WHERE a.airport_code = f.origin_airport)),
  (SELECT count(DISTINCT destination_airport) FROM flights f
     WHERE NOT EXISTS (SELECT 1 FROM airports a WHERE a.airport_code = f.destination_airport)),
  (SELECT count(DISTINCT origin_city) FROM flights f
     WHERE NOT EXISTS (SELECT 1 FROM cities c WHERE c.city_code = f.origin_city)),
  (SELECT count(DISTINCT destination_city) FROM flights f
     WHERE NOT EXISTS (SELECT 1 FROM cities c WHERE c.city_code = f.destination_city))
"""

# SQL-L05: データの日付
DATA_DATE_RANGE = "SELECT min(flight_date), max(flight_date) FROM flights"

# ---------------------------------------------------------------------------
# 便の検索（4-4）
# ---------------------------------------------------------------------------

FLIGHT_COLUMN_NAMES: tuple[str, ...] = (
    "carrier",
    "flight_no",
    "flight_suffix",
    "flight_number",
    "origin_airport",
    "origin_terminal",
    "destination_airport",
    "destination_terminal",
    "departure_minute",
    "arrival_minute",
    "arrival_day_offset",
    "duration_minutes",
    "stops",
    "via_airports",
    "aircraft",
    "distance_miles",
    "codeshares",
)
FLIGHT_COLUMNS = ", ".join(FLIGHT_COLUMN_NAMES)

_ROUTE_FILTER = """
list_contains($origins, origin_airport) AND list_contains($destinations, destination_airport)
"""

# SQL-F01: 便一覧
SEARCH_FLIGHTS = f"""
SELECT {FLIGHT_COLUMNS}, count(*) OVER () AS total_count
FROM flights
WHERE {_ROUTE_FILTER}
  AND ($include_stops OR stops = 0)
  AND ($carrier IS NULL OR carrier = $carrier)
ORDER BY departure_minute, duration_minutes, carrier, flight_no
LIMIT $limit
"""

# SQL-F02a: 空港ペアごとの集計（直行便のみ）
FLIGHT_TIME_BY_PAIR = f"""
SELECT origin_airport, destination_airport,
       count(*) AS nonstop_flight_count,
       min(duration_minutes) AS min_duration_minutes,
       max(duration_minutes) AS max_duration_minutes,
       CAST(round(median(duration_minutes)) AS INTEGER) AS median_duration_minutes
FROM flights
WHERE {_ROUTE_FILTER} AND stops = 0
GROUP BY ALL
ORDER BY nonstop_flight_count DESC, origin_airport, destination_airport
"""

# SQL-F02b: 全体の集計（直行便のみ）
FLIGHT_TIME_TOTAL = f"""
SELECT count(*) AS nonstop_flight_count,
       min(duration_minutes) AS min_duration_minutes,
       max(duration_minutes) AS max_duration_minutes,
       CAST(round(median(duration_minutes)) AS INTEGER) AS median_duration_minutes
FROM flights
WHERE {_ROUTE_FILTER} AND stops = 0
"""

# SQL-F02c: 最短の便
FASTEST_FLIGHT = f"""
SELECT {FLIGHT_COLUMNS}
FROM flights
WHERE {_ROUTE_FILTER} AND stops = 0
ORDER BY duration_minutes, departure_minute, carrier, flight_no
LIMIT 1
"""

# SQL-C01: 乗り継ぎ（1 回）
_L1_COLUMNS = ", ".join(f"l1.{c} AS l1_{c}" for c in FLIGHT_COLUMN_NAMES)
_L2_COLUMNS = ", ".join(f"l2.{c} AS l2_{c}" for c in FLIGHT_COLUMN_NAMES)

FIND_CONNECTIONS = f"""
WITH l1 AS (
  SELECT * FROM flights
  WHERE stops = 0
    AND list_contains($origins, origin_airport)
    AND NOT list_contains($destinations, destination_airport)
    AND NOT list_contains($origins, destination_airport)
),
l2 AS (
  SELECT * FROM flights
  WHERE stops = 0
    AND list_contains($destinations, destination_airport)
    AND NOT list_contains($destinations, origin_airport)
    AND NOT list_contains($origins, origin_airport)
),
pairs AS (
  SELECT {_L1_COLUMNS}, {_L2_COLUMNS},
         ((l2.departure_minute - l1.arrival_minute) % 1440 + 1440) % 1440 AS base_gap
  FROM l1 JOIN l2 ON l1.destination_airport = l2.origin_airport
  WHERE NOT (l1.carrier = l2.carrier AND l1.flight_no = l2.flight_no
             AND l1.flight_suffix = l2.flight_suffix)
),
gaps AS (
  SELECT *,
    CASE WHEN base_gap >= $min_connection THEN base_gap
         ELSE base_gap + 1440 * CAST(ceil(($min_connection - base_gap) / 1440.0) AS INTEGER)
    END AS connection_minutes
  FROM pairs
)
SELECT *,
  l1_duration_minutes + connection_minutes + l2_duration_minutes AS total_duration_minutes,
  l1_arrival_day_offset
    + CAST(floor((l1_arrival_minute + connection_minutes) / 1440) AS INTEGER)
    + l2_arrival_day_offset AS route_day_offset,
  count(*) OVER () AS total_count
FROM gaps
WHERE connection_minutes >= $min_connection AND connection_minutes <= $max_connection
ORDER BY total_duration_minutes, connection_minutes, l1_departure_minute, l1_carrier, l1_flight_number
LIMIT $limit
"""

# ---------------------------------------------------------------------------
# 地点の照合（4-4 SQL-LOC01〜03）
# ---------------------------------------------------------------------------

_CANDIDATE_CITY_SELECT = """
SELECT 'city' AS type, c.city_code AS code, c.city_code, c.name_en, c.name_ja, c.country,
       coalesce(list(a.airport_code ORDER BY a.departure_flight_count DESC, a.airport_code)
                FILTER (WHERE a.airport_code IS NOT NULL), []::VARCHAR[]) AS airports,
       CAST(coalesce(sum(a.departure_flight_count), 0) AS INTEGER) AS departure_flight_count
"""

_CANDIDATE_AIRPORT_SELECT = """
SELECT 'airport' AS type, a.airport_code AS code, a.city_code, a.name_en, a.name_ja, a.country,
       [a.airport_code] AS airports, a.departure_flight_count
"""

# SQL-LOC01: コードとして照合（都市）
CITY_BY_CODE = f"""
{_CANDIDATE_CITY_SELECT}
FROM cities c LEFT JOIN airports a ON a.city_code = c.city_code
WHERE c.city_code = $code
GROUP BY ALL
"""

# SQL-LOC02: コードとして照合（空港）
AIRPORT_BY_CODE = f"""
{_CANDIDATE_AIRPORT_SELECT}
FROM airports a
WHERE a.airport_code = $code
"""


def _alias_match_sql(condition: str) -> str:
    # manual_hit: 手作業の別名（manual_aliases.csv）で当たったか。同じ段階では手作業の別名を優先する
    return f"""
WITH hits AS (
  SELECT kind, code, bool_or(source = 'manual') AS manual_hit
  FROM location_aliases WHERE {condition}
  GROUP BY kind, code
)
{_CANDIDATE_CITY_SELECT}, h.manual_hit
FROM hits h JOIN cities c ON h.kind = 'city' AND c.city_code = h.code
LEFT JOIN airports a ON a.city_code = c.city_code
GROUP BY ALL
UNION ALL
{_CANDIDATE_AIRPORT_SELECT}, h.manual_hit
FROM hits h JOIN airports a ON h.kind = 'airport' AND a.airport_code = h.code
"""


# SQL-LOC03: 名前として照合（段階ごと）
ALIAS_EXACT = _alias_match_sql("alias_norm = $q")
ALIAS_PREFIX = _alias_match_sql("starts_with(alias_norm, $q)")
ALIAS_PARTIAL = _alias_match_sql("contains(alias_norm, $q)")
