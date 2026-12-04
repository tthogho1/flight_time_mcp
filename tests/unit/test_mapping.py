"""単体テスト: minutes_to_hhmm / row_to_flight（docs/tests/unit/text-and-mapping.md 3-2, 3-3）。"""

from types import MappingProxyType

import pytest

from flight_time_mcp.models import Flight
from flight_time_mcp.services.mapping import minutes_to_hhmm, row_to_flight


def make_row(**overrides):
    row = {
        "carrier": "JL",
        "flight_number": "JL43",
        "origin_airport": "HND",
        "origin_terminal": "3",
        "destination_airport": "LHR",
        "destination_terminal": "2",
        "departure_minute": 1345,
        "arrival_minute": 235,
        "arrival_day_offset": 1,
        "duration_minutes": 870,
        "stops": 0,
        "via_airports": [],
        "aircraft": "789",
        "distance_miles": 5959,
        "codeshares": ["BA7", "AA6003"],
    }
    row.update(overrides)
    return row


def expected_default_flight() -> Flight:
    return Flight(
        carrier="JL",
        flight_number="JL43",
        origin_airport="HND",
        origin_terminal="3",
        destination_airport="LHR",
        destination_terminal="2",
        departure_time="22:25",
        arrival_time="03:55",
        arrival_day_offset=1,
        duration_minutes=870,
        stops=0,
        via_airports=[],
        aircraft="789",
        distance_miles=5959,
        codeshares=["BA7", "AA6003"],
    )


@pytest.mark.parametrize(
    ("minutes", "expected"),
    [
        (0, "00:00"),
        (1, "00:01"),
        (9, "00:09"),
        (59, "00:59"),
        (60, "01:00"),
        (61, "01:01"),
        (575, "09:35"),
        (600, "10:00"),
        (1345, "22:25"),
        (1380, "23:00"),
    ],
)
def test_ut_map_001_分からHHMMへの変換(minutes, expected):
    result = minutes_to_hhmm(minutes)
    assert isinstance(result, str)
    assert result == expected


@pytest.mark.parametrize(("minutes", "expected"), [(0, "00:00"), (1439, "23:59")])
def test_ut_map_002_1日の境界値(minutes, expected):
    assert minutes_to_hhmm(minutes) == expected


@pytest.mark.parametrize("minutes", [-1, 1440, 1441, 100000])
def test_ut_map_003_範囲外はValueError(minutes):
    with pytest.raises(ValueError):
        minutes_to_hhmm(minutes)


def test_ut_map_010_全項目の変換():
    flight = row_to_flight(make_row())
    assert isinstance(flight, Flight)
    assert flight.departure_time == "22:25"
    assert flight.arrival_time == "03:55"
    assert flight.carrier == "JL"
    assert flight.flight_number == "JL43"
    assert flight.origin_airport == "HND"
    assert flight.origin_terminal == "3"
    assert flight.destination_airport == "LHR"
    assert flight.destination_terminal == "2"
    assert flight.arrival_day_offset == 1
    assert flight.duration_minutes == 870
    assert flight.stops == 0
    assert flight.aircraft == "789"
    assert flight.distance_miles == 5959
    assert flight.via_airports == []
    assert flight.codeshares == ["BA7", "AA6003"]


def test_ut_map_011_接頭辞付きの行の変換():
    def leg(prefix, **kw):
        base = make_row(**kw)
        return {f"{prefix}{k}": v for k, v in base.items()}

    row = {}
    row.update(
        leg(
            "l1_",
            carrier="JL",
            flight_number="JL31",
            origin_airport="HND",
            destination_airport="SIN",
            departure_minute=600,
            arrival_minute=960,
        )
    )
    row.update(
        leg(
            "l2_",
            carrier="QF",
            flight_number="QF82",
            origin_airport="SIN",
            destination_airport="SYD",
            departure_minute=1050,
            arrival_minute=210,
        )
    )
    first = row_to_flight(row, prefix="l1_")
    second = row_to_flight(row, prefix="l2_")
    assert first.flight_number == "JL31"
    assert first.departure_time == "10:00"
    assert first.arrival_time == "16:00"
    assert first.carrier == "JL"
    assert first.destination_airport == "SIN"
    assert second.flight_number == "QF82"
    assert second.departure_time == "17:30"
    assert second.arrival_time == "03:30"
    assert second.carrier == "QF"
    assert second.origin_airport == "SIN"
    assert second.destination_airport == "SYD"


def test_ut_map_012_NULL許容項目():
    flight = row_to_flight(make_row(origin_terminal=None, destination_terminal=None, distance_miles=None))
    assert flight.origin_terminal is None
    assert flight.destination_terminal is None
    assert flight.distance_miles is None
    expected = expected_default_flight().model_copy(
        update={"origin_terminal": None, "destination_terminal": None, "distance_miles": None}
    )
    assert flight == expected


@pytest.mark.parametrize(
    ("via", "codeshares"),
    [
        ([], []),
        (["ANC"], ["BA7"]),
        (["ANC", "SEA"], ["BA7", "AA6003", "QF0"]),
    ],
)
def test_ut_map_013_リストが空と複数(via, codeshares):
    flight = row_to_flight(make_row(via_airports=via, codeshares=codeshares))
    assert flight.via_airports == via
    assert flight.codeshares == codeshares
    assert isinstance(flight.via_airports, list)
    assert isinstance(flight.codeshares, list)


def test_ut_map_014_タプルもlistになる():
    flight = row_to_flight(make_row(via_airports=("ANC", "SEA"), codeshares=("BA7",)))
    assert flight.via_airports == ["ANC", "SEA"]
    assert flight.codeshares == ["BA7"]
    assert isinstance(flight.via_airports, list)
    assert isinstance(flight.codeshares, list)


@pytest.mark.parametrize("offset", [-1, 0, 1, 2])
def test_ut_map_015_到着日のずれの境界(offset):
    assert row_to_flight(make_row(arrival_day_offset=offset)).arrival_day_offset == offset


def test_ut_map_016_余分な列は無視される():
    row = make_row(total_count=3, flight_no="43", flight_suffix="", connection_minutes=90)
    assert row_to_flight(row) == expected_default_flight()


def test_ut_map_017_必須列の欠落はKeyError():
    # a: departure_minute 欠落
    row_a = make_row()
    del row_a["departure_minute"]
    with pytest.raises(KeyError):
        row_to_flight(row_a)
    # b: codeshares 欠落
    row_b = make_row()
    del row_b["codeshares"]
    with pytest.raises(KeyError):
        row_to_flight(row_b)
    # c: prefix 指定だが l1_carrier がない
    row_c = {f"l1_{k}": v for k, v in make_row().items() if k != "carrier"}
    with pytest.raises(KeyError):
        row_to_flight(row_c, prefix="l1_")
    # d: prefix 未指定だが列がすべて l1_ 付き
    row_d = {f"l1_{k}": v for k, v in make_row().items()}
    with pytest.raises(KeyError):
        row_to_flight(row_d)


@pytest.mark.parametrize("override", [{"departure_minute": 1440}, {"arrival_minute": -1}])
def test_ut_map_018_範囲外の分はValueError(override):
    with pytest.raises(ValueError):
        row_to_flight(make_row(**override))


def test_ut_map_019_Mappingでも変換できる():
    assert row_to_flight(MappingProxyType(make_row())) == expected_default_flight()
