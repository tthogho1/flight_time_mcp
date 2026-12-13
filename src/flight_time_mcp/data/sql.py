"""DDL and SQL (detailed design chapter 4). SQL is written only in this module (detailed design 3-4).

Input values are always passed as named parameters ($name). The only strings assembled in this module
are built from constants (column names, match conditions).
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

# Indexes (4-5). Created after the INSERT
INDEXES_MASTER = (
    "CREATE INDEX idx_airports_city_code ON airports (city_code)",
    "CREATE INDEX idx_location_aliases_alias_norm ON location_aliases (alias_norm)",
)
INDEXES_FLIGHTS = (
    "CREATE INDEX idx_flights_origin_dest ON flights (origin_airport, destination_airport)",
    "CREATE INDEX idx_flights_destination ON flights (destination_airport)",
)

# ---------------------------------------------------------------------------
# Reading OAG directly from S3 with the httpfs extension (6-2)
# ---------------------------------------------------------------------------

# Extensions are installed into the image at build time; never download them at run time
DISABLE_EXTENSION_AUTOINSTALL = "SET autoinstall_known_extensions = false"
S3_EXTENSIONS = ("httpfs", "aws")
LOAD_S3_EXTENSIONS = tuple(f"LOAD {name}" for name in S3_EXTENSIONS)
# Only with DUCKDB_INSTALL_EXTENSIONS=true (development), when LOAD fails
INSTALL_S3_EXTENSIONS = tuple(f"INSTALL {name}" for name in S3_EXTENSIONS)
# Credentials come from the AWS default chain (ECS task role, AWS_PROFILE, environment variables)
S3_SECRET_NAME = "oag_s3"  # noqa: S105 name of a DuckDB secret object, not a credential
CREATE_S3_SECRET = (
    f"CREATE OR REPLACE SECRET {S3_SECRET_NAME} (TYPE s3, PROVIDER credential_chain, REGION $region)"
)
# Keep startup from hanging if S3 doesn't respond (requirement 5-2-2: start within 60 seconds).
# http_retries counts retries after the first attempt, so one request that never answers gives up after
# (1 + 2) x 10 = 30 seconds (plus a short backoff) and the load fails with DataLoadError
S3_HTTP_TIMEOUT_SECONDS = 10
S3_HTTP_RETRIES = 2
SET_S3_HTTP_OPTIONS = (
    f"SET http_timeout = {S3_HTTP_TIMEOUT_SECONDS}",
    f"SET http_retries = {S3_HTTP_RETRIES}",
)

# ---------------------------------------------------------------------------
# Loading OAG (4-2)
# ---------------------------------------------------------------------------

COUNT_PARQUET_COLUMNS = r"""
SELECT count(*) FROM parquet_schema($path) WHERE name LIKE '\_COL\_%' ESCAPE '\'
"""

# SQL-L01: assign column names (generated from the OAG_COLUMNS constant)
LOAD_OAG_RAW = (
    "CREATE OR REPLACE TEMP TABLE oag_raw AS SELECT "
    + ", ".join(f'_COL_{i} AS "{name}"' for i, name in enumerate(OAG_COLUMNS))
    + " FROM read_parquet($path)"
)

# Exclusion rules (Q-05 decided, basic design 6-3)
_OAG_FILTER = """
  SERVICE IN ('J', 'S', 'G', 'Q', 'C')
  AND OPERATING <> 'N'
  AND GENACFT NOT IN ('TRN', 'BUS', 'LCH', 'TRS')
  AND DEPAPT <> ARRAPT
"""

COUNT_OAG_RAW = "SELECT count(*) FROM oag_raw"
COUNT_OAG_FILTERED = "SELECT count(*) FROM oag_raw WHERE " + _OAG_FILTER

# SQL-L02: build flights (filters and type conversion)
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

# For the location master build (B-01): airport -> city/country mapping from all rows before filtering
OAG_AIRPORT_CITY_PAIRS = """
SELECT airport_code, city_code, country, count(*) AS n FROM (
  SELECT DEPAPT AS airport_code, DEPCITY AS city_code, DEPCTRY AS country FROM oag_raw
  UNION ALL
  SELECT ARRAPT, ARRCITY, ARRCTRY FROM oag_raw
)
GROUP BY ALL
ORDER BY airport_code, n DESC
"""

# For B-01: departures per airport after filtering
FLIGHT_COUNTS_BY_AIRPORT = """
SELECT origin_airport AS airport_code, count(*) AS departure_flight_count
FROM flights GROUP BY ALL
"""

# ---------------------------------------------------------------------------
# Load the location master (4-3 SQL-L03). Empty strings become NULL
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

# SQL-L04: consistency check (number of codes missing from the location master)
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

# SQL-L05: data date
DATA_DATE_RANGE = "SELECT min(flight_date), max(flight_date) FROM flights"

# ---------------------------------------------------------------------------
# Flight search (4-4)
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

# SQL-F01: flight list
SEARCH_FLIGHTS = f"""
SELECT {FLIGHT_COLUMNS}, count(*) OVER () AS total_count
FROM flights
WHERE {_ROUTE_FILTER}
  AND ($include_stops OR stops = 0)
  AND ($carrier IS NULL OR carrier = $carrier)
ORDER BY departure_minute, duration_minutes, carrier, flight_no
LIMIT $limit
"""

# SQL-F02a: stats per airport pair (direct flights only)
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

# SQL-F02b: overall stats (direct flights only)
FLIGHT_TIME_TOTAL = f"""
SELECT count(*) AS nonstop_flight_count,
       min(duration_minutes) AS min_duration_minutes,
       max(duration_minutes) AS max_duration_minutes,
       CAST(round(median(duration_minutes)) AS INTEGER) AS median_duration_minutes
FROM flights
WHERE {_ROUTE_FILTER} AND stops = 0
"""

# SQL-F02c: shortest flight
FASTEST_FLIGHT = f"""
SELECT {FLIGHT_COLUMNS}
FROM flights
WHERE {_ROUTE_FILTER} AND stops = 0
ORDER BY duration_minutes, departure_minute, carrier, flight_no
LIMIT 1
"""

# SQL-C01: connections (one stop)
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
# Location matching (4-4 SQL-LOC01 to 03)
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

# SQL-LOC01: match as a code (city)
CITY_BY_CODE = f"""
{_CANDIDATE_CITY_SELECT}
FROM cities c LEFT JOIN airports a ON a.city_code = c.city_code
WHERE c.city_code = $code
GROUP BY ALL
"""

# SQL-LOC02: match as a code (airport)
AIRPORT_BY_CODE = f"""
{_CANDIDATE_AIRPORT_SELECT}
FROM airports a
WHERE a.airport_code = $code
"""


def _alias_match_sql(condition: str) -> str:
    # manual_hit: whether a manual alias (manual_aliases.csv) matched. Within a stage, manual aliases win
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


# SQL-LOC03: match as a name (per stage)
ALIAS_EXACT = _alias_match_sql("alias_norm = $q")
ALIAS_PREFIX = _alias_match_sql("starts_with(alias_norm, $q)")
ALIAS_PARTIAL = _alias_match_sql("contains(alias_norm, $q)")
