"""単体テスト: RouteResolution / resolve_route（docs/tests/unit/resolution.md 3-1〜3-4）。"""

import dataclasses
from datetime import date
from unittest.mock import Mock, call

import pytest

from flight_time_mcp import messages
from flight_time_mcp.errors import InvalidArgumentError
from flight_time_mcp.models import (
    FindConnectionsResult,
    FlightTimeResult,
    LocationCandidate,
    LocationType,
    MatchType,
    Resolution,
    ResolvedLocation,
    ResultStatus,
    SearchFlightsResult,
)
from flight_time_mcp.services.resolution import RouteResolution, resolve_route

DATA_DATE = date(2023, 1, 5)


def ok_res(input: str, code: str, airports: list[str]) -> Resolution:
    return Resolution(
        status=ResultStatus.OK,
        location=ResolvedLocation(input=input, type=LocationType.CITY, code=code, airports=airports),
    )


def nf_res(input: str) -> Resolution:
    return Resolution(status=ResultStatus.LOCATION_NOT_FOUND, location=ResolvedLocation(input=input))


def _candidate(code: str) -> LocationCandidate:
    return LocationCandidate(
        type=LocationType.CITY,
        code=code,
        city_code=code,
        name_en=code,
        name_ja=None,
        country="US",
        airports=[],
        departure_flight_count=1,
        match=MatchType.EXACT,
    )


def amb_res(input: str) -> Resolution:
    return Resolution(
        status=ResultStatus.AMBIGUOUS_LOCATION,
        location=ResolvedLocation(input=input, candidates=[_candidate("AA1"), _candidate("AA2")]),
    )


def n004(text: str) -> str:
    return f'Location not found: "{text}". Use search_locations to look it up.'


def n005(text: str) -> str:
    return f'Location "{text}" is ambiguous. Choose one of the candidates and retry with its code.'


def _ok() -> Resolution:
    return ok_res("東京", "TYO", ["HND", "NRT"])


def _ok2() -> Resolution:
    return ok_res("London", "LON", ["LHR", "LGW"])


_MAKERS = {"ok": _ok, "nf": lambda: nf_res("存在しない"), "amb": lambda: amb_res("Portland")}
_OK, _NF, _AMB = ResultStatus.OK, ResultStatus.LOCATION_NOT_FOUND, ResultStatus.AMBIGUOUS_LOCATION


@pytest.mark.parametrize(
    ("origin", "destination", "expected"),
    [
        ("ok", "ok", _OK),
        ("ok", "nf", _NF),
        ("nf", "ok", _NF),
        ("ok", "amb", _AMB),
        ("amb", "ok", _AMB),
        ("nf", "amb", _NF),
        ("amb", "nf", _NF),
        ("nf", "nf", _NF),
        ("amb", "amb", _AMB),
    ],
)
def test_ut_res_001_status_の優先順位(origin, destination, expected):
    res = RouteResolution(_MAKERS[origin](), _MAKERS[destination](), DATA_DATE)
    assert isinstance(res.status, ResultStatus)
    assert res.status == expected
    assert res.is_resolved is (expected == _OK)


def test_ut_res_002_解決できたときの_note_は空():
    assert RouteResolution(_ok(), _ok2(), DATA_DATE).note == ""


def test_ut_res_003_location_not_found_の_note():
    expected = n004("存在しない")
    assert messages.N004_NOT_FOUND.format(input="存在しない") == expected
    assert RouteResolution(nf_res("存在しない"), _ok2(), DATA_DATE).note == expected
    assert RouteResolution(_ok(), nf_res("存在しない"), DATA_DATE).note == expected


def test_ut_res_004_ambiguous_location_の_note():
    expected = n005("Portland")
    assert RouteResolution(_ok(), amb_res("Portland"), DATA_DATE).note == expected
    assert RouteResolution(amb_res("Portland"), _ok2(), DATA_DATE).note == expected


@pytest.mark.parametrize(
    ("origin", "destination", "expected"),
    [
        (nf_res("A地点"), nf_res("B地点"), n004("A地点") + " " + n004("B地点")),
        (nf_res("A地点"), amb_res("Portland"), n004("A地点") + " " + n005("Portland")),
        (amb_res("Portland"), nf_res("B地点"), n005("Portland") + " " + n004("B地点")),
        (amb_res("Portland"), amb_res("London"), n005("Portland") + " " + n005("London")),
    ],
)
def test_ut_res_005_両方が未解決のときは空白1つで連結する(origin, destination, expected):
    note = RouteResolution(origin, destination, DATA_DATE).note
    assert note == expected
    assert note == note.strip()


@pytest.mark.parametrize("text", ["{origin}", "a{0}b", '"quoted"', "100%", "東京\n都"])
def test_ut_res_006_入力に括弧引用符日本語が含まれる(text):
    note = RouteResolution(nf_res(text), _ok2(), DATA_DATE).note
    assert note == f'Location not found: "{text}". Use search_locations to look it up.'


def test_ut_res_007_origin_airports_destination_airports():
    res = RouteResolution(_ok(), _ok2(), DATA_DATE)
    assert res.origin_airports == ["HND", "NRT"]
    assert res.destination_airports == ["LHR", "LGW"]
    unresolved = RouteResolution(nf_res("x"), nf_res("y"), DATA_DATE)
    assert unresolved.origin_airports == []
    assert unresolved.destination_airports == []


def test_ut_res_008_result_fields():
    origin, destination = _ok(), _ok2()
    fields = RouteResolution(origin, destination, DATA_DATE).result_fields()
    assert set(fields) == {"data_date", "origin", "destination"}
    assert fields["data_date"] == DATA_DATE
    assert fields["origin"] is origin.location
    assert fields["destination"] is destination.location
    assert isinstance(fields["origin"], ResolvedLocation)
    assert isinstance(fields["destination"], ResolvedLocation)
    assert "status" not in fields
    assert "note" not in fields


def test_ut_res_009_unresolved_fields():
    res = RouteResolution(nf_res("存在しない"), _ok2(), DATA_DATE)
    fields = res.unresolved_fields()
    assert set(fields) == {"status", "note", "data_date", "origin", "destination"}
    assert fields["status"] == ResultStatus.LOCATION_NOT_FOUND
    assert fields["note"] == n004("存在しない")

    search = SearchFlightsResult(**fields)
    assert search.flights == []
    assert search.total_count == 0

    flight_time = FlightTimeResult(**fields)
    assert flight_time.nonstop_flight_count == 0
    assert flight_time.min_duration_minutes is None
    assert flight_time.max_duration_minutes is None
    assert flight_time.median_duration_minutes is None
    assert flight_time.fastest_flight is None
    assert flight_time.by_airport_pair == []

    connections = FindConnectionsResult(**fields)
    assert connections.routes == []
    assert connections.total_count == 0


def test_ut_res_010_data_date_が_none_のとき():
    res = RouteResolution(nf_res("x"), amb_res("y"), None)
    assert res.status == ResultStatus.LOCATION_NOT_FOUND
    assert isinstance(res.note, str)
    assert res.result_fields()["data_date"] is None
    assert RouteResolution(_ok(), _ok2(), None).result_fields()["data_date"] is None


def test_ut_res_011_routeresolution_は不変():
    res = RouteResolution(_ok(), _ok2(), DATA_DATE)
    with pytest.raises(dataclasses.FrozenInstanceError):
        res.data_date = date(2024, 1, 1)  # type: ignore[misc]
    with pytest.raises(dataclasses.FrozenInstanceError):
        res.origin = nf_res("x")  # type: ignore[misc]


def test_ut_res_012_resolve_route_の呼び出し順序と受け渡し():
    a, b = _ok(), _ok2()
    resolver = Mock()
    resolver.resolve.side_effect = [a, b]
    res = resolve_route(resolver, "東京", "London", DATA_DATE)
    assert resolver.resolve.call_args_list == [call("東京", "origin"), call("London", "destination")]
    assert res.origin is a
    assert res.destination is b
    assert res.data_date == DATA_DATE


def test_ut_res_013_resolve_の例外はそのまま伝わる():
    resolver = Mock()
    resolver.resolve.side_effect = InvalidArgumentError('"origin" must not be empty.')
    with pytest.raises(InvalidArgumentError) as exc_info:
        resolve_route(resolver, "", "London", DATA_DATE)
    assert str(exc_info.value) == '"origin" must not be empty.'
    assert resolver.resolve.call_count == 1
