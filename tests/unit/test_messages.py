"""単体テスト: messages.py と列挙型（docs/tests/unit/resolution.md 3-5）。"""

import json

import pytest

from flight_time_mcp import messages
from flight_time_mcp.models import LocationType, MatchType, ResultStatus


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("E001_EMPTY", '"{field}" must not be empty.'),
        (
            "E002_CONNECTION_RANGE",
            "min_connection_minutes ({min}) must be less than or equal to max_connection_minutes ({max}).",
        ),
        ("E003_NOT_READY", "Flight data is still loading. Please retry in a few seconds."),
        ("E004_OVERLAPPING", "Origin and destination resolve to overlapping airports ({airports})."),
        ("E999_INTERNAL", "Internal error. request_id={request_id}"),
        (
            "N001_NO_NONSTOP",
            "No nonstop flights found for this route. "
            "Try find_connections, or search_flights with include_stops=true.",
        ),
        ("N002_NONSTOP_EXISTS", "Nonstop flights exist for this route. Use search_flights to list them."),
        (
            "N003_NO_CONNECTIONS",
            "No connections found within {min}-{max} minutes. Try widening the connection window.",
        ),
        ("N004_NOT_FOUND", 'Location not found: "{input}". Use search_locations to look it up.'),
        (
            "N005_AMBIGUOUS",
            'Location "{input}" is ambiguous. Choose one of the candidates and retry with its code.',
        ),
    ],
)
def test_ut_res_020_メッセージ定数の文言(name, expected):
    assert getattr(messages, name) == expected


def test_ut_res_021_メッセージの書式化():
    assert messages.E001_EMPTY.format(field="origin") == '"origin" must not be empty.'
    assert (
        messages.E002_CONNECTION_RANGE.format(min=100, max=90)
        == "min_connection_minutes (100) must be less than or equal to max_connection_minutes (90)."
    )
    assert (
        messages.E004_OVERLAPPING.format(airports="HND, NRT")
        == "Origin and destination resolve to overlapping airports (HND, NRT)."
    )
    assert messages.E999_INTERNAL.format(request_id="abc-123") == "Internal error. request_id=abc-123"
    assert (
        messages.N003_NO_CONNECTIONS.format(min=60, max=360)
        == "No connections found within 60-360 minutes. Try widening the connection window."
    )


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        ((), ""),
        (("",), ""),
        (("A",), "A"),
        (("A", "B"), "A B"),
        (("A", "", "B"), "A B"),
        (("", "A"), "A"),
        (("", ""), ""),
    ],
)
def test_ut_res_022_join_notes(args, expected):
    assert messages.join_notes(*args) == expected


def test_ut_res_023_列挙型の値():
    assert [s.value for s in ResultStatus] == ["ok", "location_not_found", "ambiguous_location"]
    assert {t.value for t in LocationType} == {"airport", "city"}
    assert [m.value for m in MatchType] == ["code", "exact", "prefix", "partial"]
    assert [m.rank for m in MatchType] == [1, 2, 3, 4]
    # StrEnum: str として比較・JSON 化すると値の文字列になる
    assert ResultStatus.OK == "ok"
    assert LocationType.CITY == "city"
    assert MatchType.PREFIX == "prefix"
    assert json.dumps(ResultStatus.LOCATION_NOT_FOUND) == '"location_not_found"'
    assert json.dumps(LocationType.AIRPORT) == '"airport"'
    assert json.dumps(MatchType.PARTIAL) == '"partial"'
    assert isinstance(ResultStatus.OK, str)
