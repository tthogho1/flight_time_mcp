"""単体テスト: FlightService（docs/tests/unit/flight-service.md）。"""

from datetime import date
from unittest.mock import Mock

import pytest

from flight_time_mcp.data.store import DataStore
from flight_time_mcp.errors import DataNotReadyError, InvalidArgumentError
from flight_time_mcp.models import LocationType, ResultStatus
from flight_time_mcp.services.flights import FlightService
from flight_time_mcp.services.locations import LocationResolver
from tests.fixtures.make_fixtures import OAG_MAIN_KEEP

DATA_DATE = date(2023, 1, 5)
N001 = (
    "No nonstop flights found for this route. "
    "Try find_connections, or search_flights with include_stops=true."
)
N004 = 'Location not found: "{}". Use search_locations to look it up.'
N005 = 'Location "{}" is ambiguous. Choose one of the candidates and retry with its code.'


def _service(store: DataStore) -> FlightService:
    return FlightService(store, LocationResolver(store))


@pytest.fixture
def service(ready_store) -> FlightService:
    return _service(ready_store())


def numbers(result) -> list[str]:
    return [f.flight_number for f in result.flights]


def _elp(minutes: int) -> str:
    return f"{minutes // 60:03d}{minutes % 60:02d}"


# --------------------------------------------------------------------------
# 3-1. search_flights
# --------------------------------------------------------------------------


def test_ut_flt_001_都市から都市の直行便の一覧(service):
    result = service.search_flights("TYO", "LON", include_stops=False, carrier=None, limit=50)
    assert result.status == ResultStatus.OK
    assert result.note == ""
    assert result.data_date == DATA_DATE
    assert result.total_count == 3
    assert numbers(result) == ["BA8", "NH211", "JL43"]
    assert result.origin.code == "TYO"
    assert result.origin.type == LocationType.CITY
    assert result.origin.airports == ["HND", "NRT"]
    assert result.destination.code == "LON"
    assert result.destination.airports == ["LHR", "LGW"]
    forbidden = {f"JL{n}" for n in [*range(9001, 9012), *range(9101, 9107)]} | {"JL401", "JL403", "BA7"}
    assert forbidden.isdisjoint(numbers(result))
    assert result.result_count() == 3


def test_ut_flt_002_flight_の各項目(service):
    result = service.search_flights("TYO", "LON", False, None, 50)
    by_number = {f.flight_number: f for f in result.flights}

    jl43 = by_number["JL43"]
    assert jl43.carrier == "JL"
    assert jl43.origin_airport == "HND"
    assert jl43.origin_terminal == "3"
    assert jl43.destination_airport == "LHR"
    assert jl43.destination_terminal == "2"
    assert jl43.departure_time == "22:25"
    assert jl43.arrival_time == "03:55"
    assert jl43.arrival_day_offset == 1
    assert jl43.duration_minutes == 870
    assert jl43.stops == 0
    assert jl43.via_airports == []
    assert jl43.aircraft == "789"
    assert jl43.distance_miles == 5959
    assert jl43.codeshares == ["BA7", "AA6003"]

    nh211 = by_number["NH211"]
    assert nh211.origin_terminal is None
    assert nh211.destination_terminal == "2"
    assert nh211.distance_miles is None
    assert nh211.codeshares == []
    assert nh211.aircraft == "77W"

    ba8 = by_number["BA8"]
    assert ba8.origin_airport == "NRT"
    assert ba8.destination_airport == "LGW"
    assert ba8.departure_time == "10:00"
    assert ba8.arrival_time == "15:20"
    assert ba8.arrival_day_offset == 0
    assert ba8.duration_minutes == 860


def test_ut_flt_003_include_stops_で経由便も含める(service):
    result = service.search_flights("TYO", "LON", include_stops=True, carrier=None, limit=50)
    assert result.total_count == 5
    assert numbers(result) == ["JL401", "BA8", "NH211", "JL403", "JL43"]
    by_number = {f.flight_number: f for f in result.flights}
    assert by_number["JL401"].stops == 1
    assert by_number["JL401"].via_airports == ["ANC"]
    assert by_number["JL403"].stops == 2
    assert by_number["JL403"].via_airports == ["ANC", "SEA"]
    assert result.note == ""


@pytest.mark.parametrize(("limit", "count"), [(1, 1), (2, 2), (3, 3), (4, 3), (200, 3)])
def test_ut_flt_004_limit_による件数制限と_total_count(service, limit, count):
    result = service.search_flights("TYO", "LON", False, None, limit)
    assert len(result.flights) == count
    assert result.total_count == 3
    assert result.flights[0].flight_number == "BA8"


@pytest.mark.parametrize(
    ("carrier", "include_stops", "expected", "note"),
    [
        ("jl", False, ["JL43"], ""),
        ("JL", False, ["JL43"], ""),
        ("Jl", False, ["JL43"], ""),
        ("NH", False, ["NH211"], ""),
        ("ZZ", False, [], N001),
        ("JL", True, ["JL401", "JL403", "JL43"], ""),
        (None, False, ["BA8", "NH211", "JL43"], ""),
    ],
)
def test_ut_flt_005_carrier_による絞り込み(service, carrier, include_stops, expected, note):
    result = service.search_flights("TYO", "LON", include_stops, carrier, 50)
    assert numbers(result) == expected
    assert result.total_count == len(expected)
    assert result.note == note


@pytest.mark.parametrize(
    ("origin", "destination", "expected"),
    [
        ("HND", "LHR", ["NH211", "JL43"]),
        ("NRT", "LGW", ["BA8"]),
        ("NRT", "LHR", []),
        ("LON", "TYO", ["BA5"]),
        ("NYC", "TYO", ["JL5"]),
        ("TYO", "NYC", []),
        ("羽田", "ヒースロー", ["NH211", "JL43"]),
    ],
)
def test_ut_flt_006_空港どうし方向の指定(service, origin, destination, expected):
    result = service.search_flights(origin, destination, False, None, 50)
    assert result.status == ResultStatus.OK
    assert numbers(result) == expected
    if not expected:
        assert result.total_count == 0
        assert result.note == N001


def test_ut_flt_007_便が0件のときの_note(service):
    off = service.search_flights("SYD", "TYO", False, None, 50)
    on = service.search_flights("SYD", "TYO", True, None, 50)
    for result in (off, on):
        assert result.status == ResultStatus.OK
        assert result.flights == []
        assert result.total_count == 0
    assert off.note == N001
    assert on.note == ""


def test_ut_flt_008_直行便がなく経由便だけがある区間(ready_store):
    service = _service(ready_store(rows=[OAG_MAIN_KEEP[3]]))
    off = service.search_flights("HND", "LHR", False, None, 50)
    assert off.flights == []
    assert off.total_count == 0
    assert off.note == N001
    on = service.search_flights("HND", "LHR", True, None, 50)
    assert numbers(on) == ["JL401"]
    assert on.total_count == 1
    assert on.note == ""


def test_ut_flt_009_並び順(ready_store):
    dest = {"ARRAPT": "SYD", "ARRCITY": "SYD", "ARRCTRY": "AU", "DEPTIM": "0800", "ARRTIM": "1800"}
    rows = [
        {**dest, "CARRIER": "JL", "FLTNO": "0005", "ELPTIM": "01000"},
        {**dest, "CARRIER": "QF", "FLTNO": "0009", "ELPTIM": "00950"},
        {**dest, "CARRIER": "BA", "FLTNO": "0007", "ELPTIM": "00950"},
        {**dest, "CARRIER": "BA", "FLTNO": "0010", "ELPTIM": "00950"},
    ]
    service = _service(ready_store(rows=rows))
    result = service.search_flights("HND", "SYD", False, None, 50)
    assert numbers(result) == ["BA10", "BA7", "QF9", "JL5"]


def test_ut_flt_010_各種サービス区分サフィックス日のずれ(service):
    syd = service.search_flights("TYO", "SYD", False, None, 50)
    assert numbers(syd) == ["JL771A", "QF26", "QF27", "QF28", "QF29"]
    assert syd.total_count == 5

    hnl = service.search_flights("HND", "HNL", False, None, 50)
    assert numbers(hnl) == ["JL0", "JL72", "JL1"]
    by_number = {f.flight_number: f for f in hnl.flights}
    assert by_number["JL0"].arrival_time == "23:59"
    assert by_number["JL0"].arrival_day_offset == 2
    assert by_number["JL72"].arrival_day_offset == -1
    assert by_number["JL1"].duration_minutes == 1
    assert by_number["JL1"].arrival_time == "00:00"


@pytest.mark.parametrize(
    ("origin", "destination", "expected_notes"),
    [
        ("存在しない地名", "LON", [N004.format("存在しない地名")]),
        ("TYO", "存在しない地名", [N004.format("存在しない地名")]),
        (
            "存在しない地名",
            "別の存在しない地名",
            [N004.format("存在しない地名"), N004.format("別の存在しない地名")],
        ),
    ],
)
def test_ut_flt_011_地点が見つからない(ready_store, monkeypatch, origin, destination, expected_notes):
    service = _service(ready_store())
    fetch = Mock()
    monkeypatch.setattr("flight_time_mcp.services.flights.fetch_dicts", fetch)
    result = service.search_flights(origin, destination, False, None, 50)
    assert result.status == ResultStatus.LOCATION_NOT_FOUND
    assert result.flights == []
    assert result.total_count == 0
    assert result.data_date == DATA_DATE
    assert result.note == " ".join(expected_notes)
    if origin == "存在しない地名":
        assert result.origin.code is None
        assert result.origin.airports == []
    else:
        assert result.origin.code == "TYO"
    if destination.endswith("存在しない地名"):
        assert result.destination.code is None
        assert result.destination.airports == []
    else:
        assert result.destination.code == "LON"
    fetch.assert_not_called()


def test_ut_flt_012_地点があいまい(ready_store, monkeypatch):
    service = _service(ready_store())
    fetch = Mock()
    monkeypatch.setattr("flight_time_mcp.services.flights.fetch_dicts", fetch)

    a = service.search_flights("portland", "HNL", False, None, 50)
    assert a.status == ResultStatus.AMBIGUOUS_LOCATION
    assert a.flights == []
    assert a.total_count == 0
    assert [c.code for c in a.origin.candidates] == ["PDX", "PWM"]
    assert a.origin.code is None
    assert a.destination.code == "HNL"
    assert a.note == N005.format("portland")

    b = service.search_flights("portland", "存在しない地名", False, None, 50)
    assert b.status == ResultStatus.LOCATION_NOT_FOUND
    assert b.note == N005.format("portland") + " " + N004.format("存在しない地名")
    fetch.assert_not_called()


@pytest.mark.parametrize(
    ("origin", "destination", "field"),
    [
        ("", "LON", "origin"),
        ("  ", "LON", "origin"),
        ("TYO", "", "destination"),
        ("TYO", "　", "destination"),
    ],
)
def test_ut_flt_013_空文字の入力(service, origin, destination, field):
    with pytest.raises(InvalidArgumentError) as exc_info:
        service.search_flights(origin, destination, False, None, 50)
    assert str(exc_info.value) == f'"{field}" must not be empty.'


def test_ut_flt_014_空港を持たない都市(service):
    first = service.search_flights("ZZZ", "LON", False, None, 50)
    second = service.search_flights("TYO", "ZZZ", True, None, 50)
    for result in (first, second):
        assert result.status == ResultStatus.OK
        assert result.flights == []
        assert result.total_count == 0
    assert first.note == N001
    assert second.note == ""


@pytest.mark.parametrize(("origin", "destination"), [("HND", "HND"), ("TYO", "TYO"), ("TYO", "HND")])
def test_ut_flt_015_出発地と到着地が同じ(service, origin, destination):
    result = service.search_flights(origin, destination, False, None, 50)
    assert result.status == ResultStatus.OK
    assert result.flights == []
    assert result.total_count == 0
    assert result.note == N001


@pytest.mark.parametrize("carrier", ["JL' OR '1'='1", "x'; DROP TABLE flights; --"])
def test_ut_flt_016_carrier_に_sql_断片が入っている(service, carrier):
    result = service.search_flights("TYO", "LON", False, carrier, 50)
    assert result.flights == []
    assert result.note == N001
    again = service.search_flights("TYO", "LON", False, None, 50)
    assert numbers(again) == ["BA8", "NH211", "JL43"]
    assert again.total_count == 3


def test_ut_flt_017_データが未読み込み():
    store = DataStore()
    service = _service(store)
    with pytest.raises(DataNotReadyError):
        service.search_flights("TYO", "LON", False, None, 50)
    with pytest.raises(DataNotReadyError):
        service.get_flight_time("TYO", "LON")


# --------------------------------------------------------------------------
# 3-2. get_flight_time
# --------------------------------------------------------------------------


def test_ut_flt_020_直行便の集計(service):
    result = service.get_flight_time("TYO", "LON")
    assert result.status == ResultStatus.OK
    assert result.note == ""
    assert result.data_date == DATA_DATE
    assert result.nonstop_flight_count == 3
    assert result.min_duration_minutes == 860
    assert result.max_duration_minutes == 875
    assert result.median_duration_minutes == 870
    f = result.fastest_flight
    assert f is not None
    assert f.flight_number == "BA8"
    assert f.origin_airport == "NRT"
    assert f.destination_airport == "LGW"
    assert f.duration_minutes == 860
    assert f.departure_time == "10:00"
    assert f.arrival_time == "15:20"
    assert f.arrival_day_offset == 0
    assert f.aircraft == "388"
    assert f.distance_miles == 6000
    assert f.codeshares == []
    assert f.stops == 0
    assert result.origin.code == "TYO"
    assert result.destination.code == "LON"


def test_ut_flt_021_空港ペアごとの集計(service):
    pairs = service.get_flight_time("TYO", "LON").by_airport_pair
    assert [
        (p.origin_airport, p.destination_airport, p.nonstop_flight_count, p.min_duration_minutes,
         p.max_duration_minutes, p.median_duration_minutes)
        for p in pairs
    ] == [("HND", "LHR", 2, 870, 875, 873), ("NRT", "LGW", 1, 860, 860, 860)]  # fmt: skip
    for p in pairs:
        assert isinstance(p.nonstop_flight_count, int)
        assert isinstance(p.min_duration_minutes, int)
        assert isinstance(p.max_duration_minutes, int)
        assert isinstance(p.median_duration_minutes, int)


@pytest.mark.parametrize(
    ("durations", "expected"),
    [([100, 101], 101), ([100, 101, 110], 101), ([100, 100], 100), ([100, 102], 101), ([100], 100)],
    ids=["a", "b", "c", "d", "e"],
)
def test_ut_flt_022_中央値の丸め(ready_store, durations, expected):
    rows = [{"FLTNO": f"{i + 1:04d}", "ELPTIM": _elp(d)} for i, d in enumerate(durations)]
    service = _service(ready_store(rows=rows))
    result = service.get_flight_time("HND", "LHR")
    assert result.median_duration_minutes == expected
    assert result.by_airport_pair[0].median_duration_minutes == expected


def test_ut_flt_023_最短の便の選び方(service):
    result = service.get_flight_time("TYO", "SYD")
    assert result.nonstop_flight_count == 5
    assert result.min_duration_minutes == 570
    assert result.max_duration_minutes == 570
    assert result.median_duration_minutes == 570
    assert result.fastest_flight.flight_number == "JL771A"
    assert len(result.by_airport_pair) == 1
    p = result.by_airport_pair[0]
    assert (p.origin_airport, p.destination_airport, p.nonstop_flight_count) == ("HND", "SYD", 5)
    assert (p.min_duration_minutes, p.max_duration_minutes, p.median_duration_minutes) == (570, 570, 570)


def test_ut_flt_024_直行便が1便だけの区間(service):
    lon = service.get_flight_time("LON", "TYO")
    assert lon.nonstop_flight_count == 1
    lon_stats = (lon.min_duration_minutes, lon.max_duration_minutes, lon.median_duration_minutes)
    assert lon_stats == (805, 805, 805)
    assert lon.fastest_flight.flight_number == "BA5"
    lon_pairs = [(p.origin_airport, p.destination_airport) for p in lon.by_airport_pair]
    assert lon_pairs == [("LHR", "HND")]
    assert lon.by_airport_pair[0].nonstop_flight_count == 1

    nyc = service.get_flight_time("NYC", "TYO")
    assert nyc.nonstop_flight_count == 1
    nyc_stats = (nyc.min_duration_minutes, nyc.max_duration_minutes, nyc.median_duration_minutes)
    assert nyc_stats == (780, 780, 780)
    assert nyc.fastest_flight.flight_number == "JL5"


@pytest.mark.parametrize("case", ["a", "b"])
def test_ut_flt_025_直行便が0件(ready_store, case):
    if case == "a":
        service = _service(ready_store())
        result = service.get_flight_time("SYD", "TYO")
    else:
        service = _service(ready_store(rows=[OAG_MAIN_KEEP[3]]))
        result = service.get_flight_time("HND", "LHR")
    assert result.status == ResultStatus.OK
    assert result.nonstop_flight_count == 0
    assert result.min_duration_minutes is None
    assert result.max_duration_minutes is None
    assert result.median_duration_minutes is None
    assert result.fastest_flight is None
    assert result.by_airport_pair == []
    assert result.note == N001
    assert result.data_date == DATA_DATE
    assert result.origin.code is not None
    assert result.destination.code is not None


def test_ut_flt_026_経由便は集計に含まれない(service):
    result = service.get_flight_time("HND", "LHR")
    assert result.nonstop_flight_count == 2
    assert result.max_duration_minutes == 875
    assert sum(p.nonstop_flight_count for p in result.by_airport_pair) == 2
    assert len(result.by_airport_pair) == 1


def _pair_rows(spec: list[tuple[str, str, int]]) -> list[dict[str, str | None]]:
    rows = []
    for i, (dep, arr, _) in enumerate(spec):
        rows.append({"FLTNO": f"{i + 1:04d}", "DEPAPT": dep, "ARRAPT": arr})
    return rows


@pytest.mark.parametrize(
    ("spec", "expected"),
    [
        (
            [("HND", "LHR", 1), ("NRT", "LHR", 1), ("NRT", "LGW", 1)],
            [("HND", "LHR"), ("NRT", "LGW"), ("NRT", "LHR")],
        ),
        (
            [("HND", "LHR", 1), ("HND", "LHR", 1), ("NRT", "LHR", 1), ("NRT", "LGW", 1)],
            [("HND", "LHR"), ("NRT", "LGW"), ("NRT", "LHR")],
        ),
        (
            [("HND", "LHR", 1), ("NRT", "LHR", 1), ("NRT", "LHR", 1), ("NRT", "LHR", 1), ("NRT", "LGW", 1)],
            [("NRT", "LHR"), ("HND", "LHR"), ("NRT", "LGW")],
        ),
    ],
    ids=["equal", "hnd-lhr-2", "nrt-lhr-3"],
)
def test_ut_flt_027_空港ペアの並び順(ready_store, spec, expected):
    service = _service(ready_store(rows=_pair_rows(spec)))
    pairs = service.get_flight_time("TYO", "LON").by_airport_pair
    assert [(p.origin_airport, p.destination_airport) for p in pairs] == expected


def test_ut_flt_028_地点の未解決あいまい(ready_store, monkeypatch):
    service = _service(ready_store())
    fetch = Mock()
    monkeypatch.setattr("flight_time_mcp.services.flights.fetch_dicts", fetch)

    a = service.get_flight_time("存在しない地名", "LON")
    b = service.get_flight_time("portland", "HNL")
    c = service.get_flight_time("portland", "存在しない地名")

    assert a.status == ResultStatus.LOCATION_NOT_FOUND
    assert a.note == N004.format("存在しない地名")
    assert b.status == ResultStatus.AMBIGUOUS_LOCATION
    assert b.note == N005.format("portland")
    assert len(b.origin.candidates) == 2
    assert c.status == ResultStatus.LOCATION_NOT_FOUND
    assert c.note == N005.format("portland") + " " + N004.format("存在しない地名")
    for r in (a, b, c):
        assert r.nonstop_flight_count == 0
        assert r.min_duration_minutes is None
        assert r.max_duration_minutes is None
        assert r.median_duration_minutes is None
        assert r.fastest_flight is None
        assert r.by_airport_pair == []
    fetch.assert_not_called()


def test_ut_flt_029_空文字空港なしの都市(service):
    with pytest.raises(InvalidArgumentError) as e1:
        service.get_flight_time("", "LON")
    assert str(e1.value) == '"origin" must not be empty.'
    with pytest.raises(InvalidArgumentError) as e2:
        service.get_flight_time("TYO", " ")
    assert str(e2.value) == '"destination" must not be empty.'
    result = service.get_flight_time("ZZZ", "LON")
    assert result.status == ResultStatus.OK
    assert result.nonstop_flight_count == 0
    assert result.note == N001


def test_ut_flt_030_結果の件数(service):
    search = service.search_flights("TYO", "LON", False, None, 2)
    assert search.total_count == 3
    assert search.result_count() == 2
    assert service.get_flight_time("TYO", "LON").result_count() == 3
    assert service.get_flight_time("SYD", "TYO").result_count() == 0
