"""Assemble the location master (B-01 steps 4-7, detailed design 1-9).

Name priority (same for airports and cities): manual primary name (is_primary in manual_aliases.csv)
-> external data.
From external data, airport names come from OurAirports -> Wikidata; city names from Wikidata's served city
(or OurAirports' municipality when that is an administrative area name).
"""

import csv
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from flight_time_mcp.services.text import normalize_text
from locations_builder.oag_codes import OagAirport
from locations_builder.ourairports import OurAirport
from locations_builder.wikidata import WikidataAirport

# Drop aliases that look like airport or ICAO codes (code matching is done separately)
_CODE_LIKE = re.compile(r"^[A-Z0-9]{3,4}$")
_MIN_ALIAS_LENGTH = 2

# When Wikidata's served city is an administrative area (e.g. Erie County, Bangkok Metropolitan Region),
# don't use it as the city name. Cases the word test can't catch (e.g. Jabodetabek) are covered
# by municipality aliases and manual aliases
_ADMIN_AREA_EN = re.compile(
    r"\b(county|municipality|region|district|prefecture|province|regency|governorate|oblast|"
    r"metropolitan|statistical area|department|borough|parish|census area)\b",
    re.IGNORECASE,
)
_ADMIN_AREA_JA = re.compile(r"(郡|県|州|都市圏|首都圏|地方|地域|行政区)$")


@dataclass(frozen=True)
class ManualAlias:
    kind: str
    code: str
    alias: str
    lang: str
    is_primary: bool


@dataclass
class MasterData:
    airports: list[dict] = field(default_factory=list)
    cities: list[dict] = field(default_factory=list)
    aliases: list[dict] = field(default_factory=list)
    airports_without_ja: list[str] = field(default_factory=list)
    cities_without_ja: list[str] = field(default_factory=list)
    airports_not_in_ourairports: list[str] = field(default_factory=list)
    airports_without_name: list[str] = field(default_factory=list)
    skipped_manual: list[str] = field(default_factory=list)


@dataclass
class _CityNameVotes:
    """Name candidates per city (one vote per airport; ties go to the one with more flights)."""

    en: list[tuple[str | None, int]] = field(default_factory=list)
    ja: list[tuple[str | None, int]] = field(default_factory=list)
    country: list[tuple[str | None, int]] = field(default_factory=list)
    # Wikidata served-city names kept as aliases (original spelling, including administrative areas)
    wikidata_names: set[str] = field(default_factory=set)
    # OurAirports municipality per airport (None when the airport is missing there)
    municipalities: list[str | None] = field(default_factory=list)

    def unanimous_municipality(self) -> str | None:
        """The municipality name, if every airport in the city has the same one."""
        names = set(self.municipalities)
        if len(names) == 1 and None not in names:
            return names.pop()
        return None


def read_manual_aliases(path: Path) -> list[ManualAlias]:
    with path.open(encoding="utf-8", newline="") as f:
        return [
            ManualAlias(
                kind=row["kind"].strip(),
                code=row["code"].strip().upper(),
                alias=row["alias"].strip(),
                lang=row["lang"].strip(),
                is_primary=row["is_primary"].strip().lower() == "true",
            )
            for row in csv.DictReader(f)
            if row.get("alias", "").strip()
        ]


def build_master(
    oag: dict[str, OagAirport],
    ourairports: dict[str, OurAirport],
    wikidata: dict[str, WikidataAirport],
    manual: list[ManualAlias],
) -> MasterData:
    data = MasterData()
    primary = {(m.kind, m.code, m.lang): m.alias for m in manual if m.is_primary}

    airports, votes = _build_airports(oag, ourairports, wikidata, primary, data)
    cities = _build_cities(votes, primary, data)
    data.airports = list(airports.values())
    data.cities = list(cities.values())
    data.aliases = _collect_aliases(airports, cities, votes, ourairports, wikidata, manual, data)
    return data


def _build_airports(
    oag: dict[str, OagAirport],
    ourairports: dict[str, OurAirport],
    wikidata: dict[str, WikidataAirport],
    primary: dict[tuple[str, str, str], str],
    data: MasterData,
) -> tuple[dict[str, dict], dict[str, _CityNameVotes]]:
    """Build the airport rows and collect city name candidates (votes) along the way."""
    airports: dict[str, dict] = {}
    votes: dict[str, _CityNameVotes] = defaultdict(_CityNameVotes)

    for code in sorted(oag):
        o = oag[code]
        oa = ourairports.get(code)
        wd = wikidata.get(code)
        if oa is None:
            data.airports_not_in_ourairports.append(code)

        name_en = primary.get(("airport", code, "en")) or (oa.name if oa else None) or (wd and wd.label_en)
        name_ja = primary.get(("airport", code, "ja")) or (wd and wd.label_ja)
        if not name_en and not name_ja:
            data.airports_without_name.append(code)
        if not name_ja:
            data.airports_without_ja.append(code)
        airports[code] = {
            "airport_code": code,
            "city_code": o.city_code,
            "country": o.country,
            "name_en": name_en or "",
            "name_ja": name_ja or "",
            "departure_flight_count": o.departure_flight_count,
        }

        v = votes[o.city_code]
        weight = o.departure_flight_count
        v.en.append((_city_name_en(wd, oa), weight))
        v.ja.append((_city_name_ja(wd), weight))
        v.country.append((o.country, weight))
        v.municipalities.append((oa.municipality or None) if oa else None)
        if wd:
            v.wikidata_names.update(n for n in (wd.city_en, wd.city_ja) if n)
    return airports, votes


def _city_name_en(wd: WikidataAirport | None, oa: OurAirport | None) -> str | None:
    """Wikidata served-city name; OurAirports municipality if missing or an administrative area."""
    wikidata_name = wd.city_en if wd else None
    municipality = oa.municipality if oa else None
    if wikidata_name and not _ADMIN_AREA_EN.search(wikidata_name):
        return wikidata_name
    return municipality or wikidata_name


def _city_name_ja(wd: WikidataAirport | None) -> str | None:
    """Wikidata served-city name (Japanese). Skipped for admin areas (the English name still matches)."""
    name = wd.city_ja if wd else None
    if name and _ADMIN_AREA_JA.search(name):
        return None
    return name


def _vote(candidates: list[tuple[str | None, int]]) -> str | None:
    """From (name, flights) candidates, pick the name with the most airports, then the most total flights."""
    count: Counter[str] = Counter()
    flights: Counter[str] = Counter()
    for name, n in candidates:
        if name:
            count[name] += 1
            flights[name] += n
    if not count:
        return None
    return max(count, key=lambda name: (count[name], flights[name], name))


def _build_cities(
    votes: dict[str, _CityNameVotes], primary: dict[tuple[str, str, str], str], data: MasterData
) -> dict[str, dict]:
    cities: dict[str, dict] = {}
    for city_code in sorted(votes):
        v = votes[city_code]
        name_en = primary.get(("city", city_code, "en")) or _vote(v.en)
        name_ja = primary.get(("city", city_code, "ja")) or _vote(v.ja)
        if not name_ja:
            data.cities_without_ja.append(city_code)
        cities[city_code] = {
            "city_code": city_code,
            "country": _vote(v.country) or "",
            "name_en": name_en or "",
            "name_ja": name_ja or "",
        }
    return cities


class _AliasCollector:
    def __init__(self) -> None:
        self._seen: set[tuple[str, str, str]] = set()
        self.rows: list[dict] = []

    def add(self, alias: str | None, kind: str, code: str, source: str) -> None:
        if not alias:
            return
        alias = alias.strip()
        if _CODE_LIKE.fullmatch(alias):
            return
        norm = normalize_text(alias)
        if len(norm) < _MIN_ALIAS_LENGTH:
            return
        key = (norm, kind, code)
        if key in self._seen:
            return
        self._seen.add(key)
        self.rows.append({"alias_norm": norm, "alias": alias, "kind": kind, "code": code, "source": source})


def _collect_aliases(
    airports: dict[str, dict],
    cities: dict[str, dict],
    votes: dict[str, _CityNameVotes],
    ourairports: dict[str, OurAirport],
    wikidata: dict[str, WikidataAirport],
    manual: list[ManualAlias],
    data: MasterData,
) -> list[dict]:
    """Collect aliases (manual -> primary name -> Wikidata aliases; on duplicates the first one wins)."""
    aliases = _AliasCollector()
    for m in manual:
        known = airports if m.kind == "airport" else cities if m.kind == "city" else {}
        if m.code not in known:
            data.skipped_manual.append(f"{m.kind}:{m.code}:{m.alias}")
            continue
        aliases.add(m.alias, m.kind, m.code, "manual")

    for code, row in airports.items():
        oa = ourairports.get(code)
        wd = wikidata.get(code)
        aliases.add(row["name_en"], "airport", code, "ourairports" if oa and oa.name else "wikidata")
        aliases.add(row["name_ja"], "airport", code, "wikidata")
        if wd:
            aliases.add(wd.label_en, "airport", code, "wikidata")
            for alt in (*wd.alt_ja, *wd.alt_en):
                aliases.add(alt, "airport", code, "wikidata")

    for city_code, row in cities.items():
        wikidata_names = votes[city_code].wikidata_names
        for name in (row["name_en"], row["name_ja"]):
            aliases.add(name, "city", city_code, "wikidata" if name in wikidata_names else "ourairports")
        # Also keep Wikidata's original served-city spelling as an alias
        # (e.g. 東京都, Bangkok Metropolitan Region)
        for name in sorted(votes[city_code].wikidata_names):
            aliases.add(name, "city", city_code, "wikidata")
        # OurAirports municipality is the airport's location, so it becomes an alias only when
        # all of the city's airports agree
        # (e.g. JKT: CGK and HLP are both Jakarta -> alias. TYO: Tokyo vs Narita disagree -> skip.
        #  Otherwise "Narita" would resolve to the city TYO and NRT could not be selected)
        aliases.add(votes[city_code].unanimous_municipality(), "city", city_code, "ourairports")

    return sorted(aliases.rows, key=lambda r: (r["kind"], r["code"], r["alias_norm"]))


AIRPORT_FIELDS = ("airport_code", "city_code", "country", "name_en", "name_ja", "departure_flight_count")
CITY_FIELDS = ("city_code", "country", "name_en", "name_ja")
ALIAS_FIELDS = ("alias_norm", "alias", "kind", "code", "source")
MASTER_FILES = {"airports.csv": AIRPORT_FIELDS, "cities.csv": CITY_FIELDS, "aliases.csv": ALIAS_FIELDS}


def write_master(data: MasterData, directory: Path) -> None:
    """Write the three CSVs (UTF-8, no BOM, with header)."""
    directory.mkdir(parents=True, exist_ok=True)
    rows_by_file = {"airports.csv": data.airports, "cities.csv": data.cities, "aliases.csv": data.aliases}
    for name, fields in MASTER_FILES.items():
        with (directory / name).open("w", encoding="utf-8", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=fields, lineterminator="\n")
            writer.writeheader()
            writer.writerows(rows_by_file[name])
