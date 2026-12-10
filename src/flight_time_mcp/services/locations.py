"""Location matching and resolution (basic design 3-4, detailed design 1-6)."""

import logging
import re
from typing import Any

import duckdb

from flight_time_mcp import messages
from flight_time_mcp.data import sql
from flight_time_mcp.data.store import DataStore, fetch_dicts
from flight_time_mcp.errors import InvalidArgumentError
from flight_time_mcp.models import (
    LocationCandidate,
    LocationType,
    MatchType,
    Resolution,
    ResolvedLocation,
    ResultStatus,
    SearchLocationsResult,
)
from flight_time_mcp.services.text import normalize_text

logger = logging.getLogger(__name__)

AMBIGUOUS_CANDIDATE_LIMIT = 10
PARTIAL_MATCH_MIN_LENGTH = 2

_CODE_PATTERN = re.compile(r"[a-z]{3}")

# Name matching stages (tried in order; once any match is found, later stages are skipped)
_NAME_STAGES: tuple[tuple[MatchType, str], ...] = (
    (MatchType.EXACT, sql.ALIAS_EXACT),
    (MatchType.PREFIX, sql.ALIAS_PREFIX),
    (MatchType.PARTIAL, sql.ALIAS_PARTIAL),
)


class LocationResolver:
    def __init__(self, store: DataStore) -> None:
        self._store = store

    def search_locations(self, query: str, limit: int) -> SearchLocationsResult:
        """Find location candidates by code or name (F-03). No match gives an empty list (status ok)."""
        q = self._normalize(query, "query")
        with self._store.cursor() as cur:
            candidates = self._match(cur, q)[:limit]
        return SearchLocationsResult(
            status=ResultStatus.OK, data_date=self._store.data_date, candidates=candidates
        )

    def resolve(self, text: str, field: str = "location") -> Resolution:
        """Resolve an origin or destination input to a single location."""
        q = self._normalize(text, field)
        with self._store.cursor() as cur:
            candidates = self._match(cur, q)

        if not candidates:
            return Resolution(status=ResultStatus.LOCATION_NOT_FOUND, location=ResolvedLocation(input=text))
        if len(candidates) > 1:
            return Resolution(
                status=ResultStatus.AMBIGUOUS_LOCATION,
                location=ResolvedLocation(input=text, candidates=candidates[:AMBIGUOUS_CANDIDATE_LIMIT]),
            )
        c = candidates[0]
        return Resolution(
            status=ResultStatus.OK,
            location=ResolvedLocation(
                input=text,
                type=c.type,
                code=c.code,
                name_en=c.name_en,
                name_ja=c.name_ja,
                airports=c.airports,
            ),
        )

    @staticmethod
    def _normalize(value: str, field: str) -> str:
        q = normalize_text(value)
        if not q:
            raise InvalidArgumentError(messages.E001_EMPTY.format(field=field))
        return q

    def _match(self, cur: duckdb.DuckDBPyConnection, q: str) -> list[LocationCandidate]:
        # 1. Three letters: match as a code (cities first)
        if _CODE_PATTERN.fullmatch(q):
            code = q.upper()
            for statement in (sql.CITY_BY_CODE, sql.AIRPORT_BY_CODE):
                rows = fetch_dicts(cur, statement, {"code": code})
                _log_stage(q, MatchType.CODE, len(rows))
                if rows:
                    return [_to_candidate(rows[0], MatchType.CODE)]

        # 2. Match as a name (exact -> prefix -> substring)
        for match_type, statement in _NAME_STAGES:
            if match_type is MatchType.PARTIAL and len(q) < PARTIAL_MATCH_MIN_LENGTH:
                break
            rows = fetch_dicts(cur, statement, {"q": q})
            _log_stage(q, match_type, len(rows))
            if rows:
                # Only at the exact-match stage: if a manual alias matched, drop the other candidates
                # (e.g. 「ロンドン」 -> LON, drop YXU). Prefix/substring stages stay broad
                if match_type is MatchType.EXACT and any(r["manual_hit"] for r in rows):
                    rows = [r for r in rows if r["manual_hit"]]
                return _merge_and_sort([_to_candidate(r, match_type) for r in rows])
        return []


def _log_stage(q: str, match_type: MatchType, row_count: int) -> None:
    logger.debug(
        "location match stage",
        extra={"event": "location_match", "query": q, "match_type": match_type.value, "row_count": row_count},
    )


def _to_candidate(row: dict[str, Any], match: MatchType) -> LocationCandidate:
    return LocationCandidate(
        type=LocationType(row["type"]),
        code=row["code"],
        city_code=row["city_code"],
        name_en=row["name_en"],
        name_ja=row["name_ja"],
        country=row["country"],
        airports=list(row["airports"]),
        departure_flight_count=row["departure_flight_count"],
        match=match,
    )


def _merge_and_sort(candidates: list[LocationCandidate]) -> list[LocationCandidate]:
    """Deduplicate, group airport candidates under their city candidates, then sort."""
    unique: dict[tuple[LocationType, str], LocationCandidate] = {}
    for c in candidates:
        unique.setdefault((c.type, c.code), c)
    city_codes = {c.code for c in unique.values() if c.type is LocationType.CITY}
    merged = [
        c for c in unique.values() if not (c.type is LocationType.AIRPORT and c.city_code in city_codes)
    ]
    return sorted(merged, key=lambda c: (c.match.rank, -c.departure_flight_count, c.code))
