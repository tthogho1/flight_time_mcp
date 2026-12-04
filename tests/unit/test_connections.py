"""単体テスト: ConnectionService（docs/tests/unit/connection-service.md）。"""

from datetime import date
from unittest.mock import Mock

import pytest

from flight_time_mcp.data.store import DataStore
from flight_time_mcp.errors import DataNotReadyError, InvalidArgumentError
from flight_time_mcp.models import ResultStatus
from flight_time_mcp.services.connections import ConnectionService
from flight_time_mcp.services.locations import LocationResolver

DATA_DATE = date(2023, 1, 5)
N002 = "Nonstop flights exist for this route. Use search_flights to list them."
N003 = "No connections found within {min}-{max} minutes. Try widening the connection window."
N004 = 'Location not found: "{}". Use search_locations to look it up.'
N005 = 'Location "{}" is ambiguous. Choose one of the candidates and retry with its code.'
E002 = "min_connection_minutes ({min}) must be less than or equal to max_connection_minutes ({max})."

_CITIES = {
    "HND": ("TYO", "JP"),
    "NRT": ("TYO", "JP"),
    "SIN": ("SIN", "SG"),
    "HKG": ("HKG", "HK"),
    "DXB": ("DXB", "AE"),
    "SYD": ("SYD", "AU"),
}


def leg(
    carrier: str,
    fltno: str,
    dep: str,
    arr: str,
    deptim: str,
    arrtim: str,
    elptim: str,
    arrday: str = "",
    suffix: str = "",
    **extra: str,
) -> dict[str, str | None]:
    return {
        "CARRIER": carrier,
        "FLTNO": fltno,
        "FLTSUFFX": suffix,
        "DEPAPT": dep,
        "DEPCITY": _CITIES[dep][0],
        "DEPCTRY": _CITIES[dep][1],
        "ARRAPT": arr,
        "ARRCITY": _CITIES[arr][0],
        "ARRCTRY": _CITIES[arr][1],
        "DEPTIM": deptim,
        "ARRTIM": arrtim,
        "ARRDAY": arrday,
        "ELPTIM": elptim,
        "STOPS": "0",
        "SERVICE": "J",
        **extra,
    }


C01 = leg("JL", "0031", "HND", "SIN", "1000", "1600", "00640")
C02 = leg("JL", "0032", "HND", "HKG", "2030", "2330", "00400")
C03 = leg("JL", "0033", "HND", "DXB", "0900", "1500", "01000")
C04 = leg("QF", "0082", "SIN", "SYD", "1730", "0330", "00800", arrday="1")
C05 = leg("SQ", "0221", "SIN", "SYD", "1700", "0200", "00900", arrday="1")
C06 = leg("CX", "0101", "HKG", "SYD", "0100", "1200", "01100")
C07 = leg("EK", "0400", "DXB", "SYD", "1500", "0400", "01300", arrday="1")
C08 = leg("JL", "0031", "SIN", "SYD", "1800", "0400", "01000", arrday="1")
C09 = leg("JL", "0031", "SIN", "SYD", "1900", "0400", "00820", arrday="1", suffix="A")
C10 = leg("NH", "0801", "NRT", "SIN", "1100", "1700", "00640")

FX_CONN_BASE = [C01, C02, C03, C04, C05, C06, C07, C08, C09, C10]
JL771 = leg("JL", "0771", "HND", "SYD", "0800", "1830", "00930")


@pytest.fixture
def make_service(ready_store):
    def _make(rows) -> ConnectionService:
        store = ready_store(rows=rows)
        return ConnectionService(store, LocationResolver(store))

    return _make


@pytest.fixture
def base_service(make_service) -> ConnectionService:
    return make_service(FX_CONN_BASE)


def pairs(result) -> list[tuple[str, str]]:
    return [(r.first_leg.flight_number, r.second_leg.flight_number) for r in result.routes]


# --------------------------------------------------------------------------
# 3-1. 乗り継ぎの組み合わせと計算
# --------------------------------------------------------------------------


def test_ut_con_001_乗り継ぎルートの一覧(base_service):
    result = base_service.find_connections(
        origin="HND",
        destination="SYD",
        min_connection_minutes=60,
        max_connection_minutes=360,
        limit=10,
    )
    assert result.status == ResultStatus.OK
    assert result.note == ""
    assert result.data_date == DATA_DATE
    assert result.total_count == 4
    assert len(result.routes) == 4
    got = [
        (
            r.first_leg.flight_number,
            r.second_leg.flight_number,
            r.connection_airport,
            r.connection_minutes,
            r.total_duration_minutes,
            r.arrival_day_offset,
        )
        for r in result.routes
    ]
    assert got == [
        ("JL31", "QF82", "SIN", 90, 970, 1),
        ("JL32", "CX101", "HKG", 90, 990, 1),
        ("JL31", "SQ221", "SIN", 60, 1000, 1),
        ("JL31", "JL31A", "SIN", 180, 1080, 1),
    ]
    assert result.origin.code == "HND"
    assert result.destination.code == "SYD"
    assert result.result_count() == 4


def test_ut_con_002_route_の各項目と区間の変換(base_service):
    result = base_service.find_connections("HND", "SYD", 60, 360, 10)
    r0, r1 = result.routes[0], result.routes[1]
    assert r0.departure_time == "10:00"
    assert r0.arrival_time == "03:30"
    assert r0.arrival_day_offset == 1
    f, s = r0.first_leg, r0.second_leg
    assert (f.flight_number, f.origin_airport, f.destination_airport) == ("JL31", "HND", "SIN")
    assert (f.departure_time, f.arrival_time, f.arrival_day_offset) == ("10:00", "16:00", 0)
    assert (f.duration_minutes, f.stops) == (400, 0)
    assert (s.flight_number, s.origin_airport, s.destination_airport) == ("QF82", "SIN", "SYD")
    assert (s.departure_time, s.arrival_time, s.arrival_day_offset) == ("17:30", "03:30", 1)
    assert s.duration_minutes == 480

    assert r1.departure_time == "20:30"
    assert r1.arrival_time == "12:00"
    assert r1.arrival_day_offset == 1
    assert r1.connection_airport == "HKG"

    for r in result.routes:
        assert r.first_leg.destination_airport == r.second_leg.origin_airport == r.connection_airport
        assert (
            r.total_duration_minutes
            == r.first_leg.duration_minutes + r.connection_minutes + r.second_leg.duration_minutes
        )


def test_ut_con_003_日付をまたぐ乗り継ぎ(make_service):
    service = make_service([C02, C06])
    result = service.find_connections("HND", "SYD", 60, 360, 10)
    assert len(result.routes) == 1
    r = result.routes[0]
    assert r.connection_minutes == 90
    assert r.total_duration_minutes == 990
    assert r.arrival_day_offset == 1


@pytest.mark.parametrize(
    ("min_c", "max_c", "expected"),
    [
        (60, 90, [("JL31", "QF82"), ("JL32", "CX101"), ("JL31", "SQ221")]),
        (60, 89, [("JL31", "SQ221")]),
        (60, 180, [("JL31", "QF82"), ("JL32", "CX101"), ("JL31", "SQ221"), ("JL31", "JL31A")]),
        (60, 179, [("JL31", "QF82"), ("JL32", "CX101"), ("JL31", "SQ221")]),
        (90, 90, [("JL31", "QF82"), ("JL32", "CX101")]),
        (91, 180, [("JL31", "JL31A")]),
    ],
)
def test_ut_con_004_min_max_ちょうどの境界(base_service, min_c, max_c, expected):
    result = base_service.find_connections("HND", "SYD", min_c, max_c, 10)
    assert pairs(result) == expected
    assert result.total_count == len(expected)


def _route(result, first: str, second: str):
    for r in result.routes:
        if (r.first_leg.flight_number, r.second_leg.flight_number) == (first, second):
            return r
    raise AssertionError(f"route not found: {first}+{second}")


def test_ut_con_005_min_を満たすまで1日を足す_60_1440(base_service):
    result = base_service.find_connections("HND", "SYD", 60, 1440, 10)
    assert len(result.routes) == 5
    last = result.routes[-1]
    assert (last.first_leg.flight_number, last.second_leg.flight_number) == ("JL33", "EK400")
    assert last.connection_minutes == 1440
    assert last.total_duration_minutes == 2820
    assert last.arrival_day_offset == 2
    assert last.departure_time == "09:00"
    assert last.arrival_time == "04:00"
    assert last.connection_airport == "DXB"


def test_ut_con_005_min_を満たすまで1日を足す_61_1440(base_service):
    result = base_service.find_connections("HND", "SYD", 61, 1440, 10)
    assert ("JL31", "SQ221") not in pairs(result)
    assert _route(result, "JL33", "EK400").connection_minutes == 1440
    assert pairs(result) == [("JL31", "QF82"), ("JL32", "CX101"), ("JL31", "JL31A"), ("JL33", "EK400")]


def test_ut_con_005_min_を満たすまで1日を足す_0_1440(base_service):
    result = base_service.find_connections("HND", "SYD", 0, 1440, 10)
    r = _route(result, "JL33", "EK400")
    assert r.connection_minutes == 0
    assert r.total_duration_minutes == 1380
    assert r.arrival_day_offset == 1
    assert len(result.routes) == 5
    assert [x.total_duration_minutes for x in result.routes] == [970, 990, 1000, 1080, 1380]


def test_ut_con_005_min_を満たすまで1日を足す_1_1440(base_service):
    result = base_service.find_connections("HND", "SYD", 1, 1440, 10)
    assert _route(result, "JL33", "EK400").connection_minutes == 1440


def test_ut_con_006_min_max_0(base_service):
    result = base_service.find_connections("HND", "SYD", 0, 0, 10)
    assert pairs(result) == [("JL33", "EK400")]
    r = result.routes[0]
    assert r.connection_minutes == 0
    assert r.total_duration_minutes == 1380
    assert result.total_count == 1
    assert result.note == ""


def test_ut_con_007_同じ便名どうしの組み合わせは除外する(base_service):
    result = base_service.find_connections("HND", "SYD", 60, 360, 50)
    got = pairs(result)
    assert ("JL31", "JL31") not in got
    assert ("JL31", "JL31A") in got
    # 1 区間目が別便名なら JL31（C08）も 2 区間目に使える
    tokyo = base_service.find_connections("TYO", "SYD", 60, 360, 50)
    assert ("NH801", "JL31") in pairs(tokyo)


def test_ut_con_008_複数空港を持つ都市(base_service):
    result = base_service.find_connections("TYO", "SYD", 60, 360, 50)
    assert result.total_count == 6
    got = [
        (
            r.first_leg.flight_number,
            r.second_leg.flight_number,
            r.connection_minutes,
            r.total_duration_minutes,
        )
        for r in result.routes
    ]
    assert got == [
        ("JL31", "QF82", 90, 970),
        ("JL32", "CX101", 90, 990),
        ("JL31", "SQ221", 60, 1000),
        ("NH801", "JL31A", 120, 1020),
        ("NH801", "JL31", 60, 1060),
        ("JL31", "JL31A", 180, 1080),
    ]
    assert ("NH801", "QF82") not in pairs(result)
    assert ("NH801", "SQ221") not in pairs(result)
    nh = _route(result, "NH801", "JL31")
    assert nh.first_leg.origin_airport == "NRT"
    assert nh.first_leg.departure_time == "11:00"
    assert nh.arrival_day_offset == 1


def test_ut_con_009_a_到着日のずれ_プラス1(make_service):
    day1 = leg("JL", "0090", "HND", "SIN", "2300", "0500", "00640", arrday="1")
    result = make_service([day1, C05]).find_connections("HND", "SYD", 60, 1440, 10)
    assert len(result.routes) == 1
    r = result.routes[0]
    assert r.connection_minutes == 720
    assert r.total_duration_minutes == 1660
    assert r.arrival_day_offset == 2
    assert r.departure_time == "23:00"
    assert r.arrival_time == "02:00"


def test_ut_con_009_b_到着日のずれ_p(make_service):
    dayp = leg("JL", "0091", "HND", "SIN", "0600", "1800", "00700", arrday="P")
    result = make_service([dayp, C05]).find_connections("HND", "SYD", 60, 1440, 10)
    assert len(result.routes) == 1
    r = result.routes[0]
    assert r.connection_minutes == 1380
    assert r.total_duration_minutes == 2340
    assert r.arrival_day_offset == 1
    assert r.departure_time == "06:00"
    assert r.arrival_time == "02:00"


def test_ut_con_010_並び順の優先順位(make_service):
    rows = [
        leg("JL", "0031", "HND", "SIN", "1000", "1600", "00640"),
        leg("BA", "0031", "HND", "SIN", "1000", "1600", "00640"),
        leg("NH", "0040", "HND", "SIN", "0900", "1500", "00640"),
        leg("SQ", "0221", "SIN", "SYD", "1700", "0200", "00820", arrday="1"),
        leg("QF", "0050", "SIN", "SYD", "1600", "0100", "00820", arrday="1"),
    ]
    result = make_service(rows).find_connections("HND", "SYD", 60, 360, 10)
    assert pairs(result) == [("NH40", "QF50"), ("BA31", "SQ221"), ("JL31", "SQ221"), ("NH40", "SQ221")]


@pytest.mark.parametrize(("limit", "count"), [(1, 1), (2, 2), (4, 4), (5, 4), (50, 4)])
def test_ut_con_011_limit_による件数制限と_total_count(base_service, limit, count):
    result = base_service.find_connections("HND", "SYD", 60, 360, limit)
    assert len(result.routes) == count
    assert result.total_count == 4
    assert pairs(result)[0] == ("JL31", "QF82")
    assert result.result_count() == count


# --------------------------------------------------------------------------
# 3-2. 入力検証と地点の解決
# --------------------------------------------------------------------------


@pytest.mark.parametrize(("min_c", "max_c"), [(100, 90), (61, 60)])
def test_ut_con_020_min_が_max_より大きい(base_service, min_c, max_c):
    with pytest.raises(InvalidArgumentError) as exc_info:
        base_service.find_connections("HND", "SYD", min_c, max_c, 10)
    assert str(exc_info.value) == E002.format(min=min_c, max=max_c)


@pytest.mark.parametrize(("min_c", "max_c"), [(0, 0), (90, 90), (1440, 1440)])
def test_ut_con_020_min_と_max_が等しいのは許される(base_service, min_c, max_c):
    result = base_service.find_connections("HND", "SYD", min_c, max_c, 10)
    assert result.status == ResultStatus.OK


@pytest.mark.parametrize("origin", ["存在しない地名", ""])
def test_ut_con_021_min_max_の検証は地点の解決より先(base_service, origin):
    with pytest.raises(InvalidArgumentError) as exc_info:
        base_service.find_connections(origin, "SYD", 100, 90, 10)
    assert str(exc_info.value) == E002.format(min=100, max=90)


@pytest.mark.parametrize(
    ("origin", "destination", "status", "note"),
    [
        ("存在しない地名", "SYD", ResultStatus.LOCATION_NOT_FOUND, N004.format("存在しない地名")),
        ("HND", "存在しない地名", ResultStatus.LOCATION_NOT_FOUND, N004.format("存在しない地名")),
        ("portland", "SYD", ResultStatus.AMBIGUOUS_LOCATION, N005.format("portland")),
        (
            "portland",
            "存在しない地名",
            ResultStatus.LOCATION_NOT_FOUND,
            N005.format("portland") + " " + N004.format("存在しない地名"),
        ),
    ],
)
def test_ut_con_022_地点が見つからないあいまい(ready_store, monkeypatch, origin, destination, status, note):
    store = ready_store(rows=FX_CONN_BASE)
    service = ConnectionService(store, LocationResolver(store))
    fetch_dicts, fetch_scalar = Mock(), Mock()
    monkeypatch.setattr("flight_time_mcp.services.connections.fetch_dicts", fetch_dicts)
    monkeypatch.setattr("flight_time_mcp.services.connections.fetch_scalar", fetch_scalar)
    result = service.find_connections(origin, destination, 60, 360, 10)
    assert result.status == status
    assert result.note == note
    assert result.routes == []
    assert result.total_count == 0
    assert result.data_date == DATA_DATE
    fetch_dicts.assert_not_called()
    fetch_scalar.assert_not_called()


@pytest.mark.parametrize(
    ("origin", "destination", "airports"),
    [
        ("TYO", "HND", "HND"),
        ("HND", "HND", "HND"),
        ("TYO", "TYO", "HND, NRT"),
        ("NRT", "TYO", "NRT"),
        ("TYO", "東京", "HND, NRT"),
    ],
)
def test_ut_con_023_出発地と到着地の空港が重なる(base_service, origin, destination, airports):
    with pytest.raises(InvalidArgumentError) as exc_info:
        base_service.find_connections(origin, destination, 60, 360, 10)
    assert str(exc_info.value) == f"Origin and destination resolve to overlapping airports ({airports})."


def test_ut_con_023_重ならない組み合わせではエラーにならない(base_service):
    result = base_service.find_connections("HND", "NRT", 60, 360, 10)
    assert result.status == ResultStatus.OK


def test_ut_con_024_未解決の地点が重複より優先される(base_service):
    result = base_service.find_connections("TYO", "存在しない地名", 60, 360, 10)
    assert result.status == ResultStatus.LOCATION_NOT_FOUND
    assert result.routes == []


@pytest.mark.parametrize(
    ("origin", "destination", "field"),
    [("", "SYD", "origin"), ("HND", "  ", "destination")],
)
def test_ut_con_025_空文字の入力(base_service, origin, destination, field):
    with pytest.raises(InvalidArgumentError) as exc_info:
        base_service.find_connections(origin, destination, 60, 360, 10)
    assert str(exc_info.value) == f'"{field}" must not be empty.'


def test_ut_con_026_データが未読み込み():
    store = DataStore()
    service = ConnectionService(store, LocationResolver(store))
    with pytest.raises(DataNotReadyError):
        service.find_connections("HND", "SYD", 60, 360, 10)


# --------------------------------------------------------------------------
# 3-3. 除外される経路と note
# --------------------------------------------------------------------------


def test_ut_con_030_出発地へ戻る便出発地から出る便は経路に使わない(make_service):
    rows = [
        leg("JL", "0500", "HND", "NRT", "0800", "0900", "00100"),
        leg("NH", "0880", "NRT", "SYD", "1200", "2130", "00930"),
    ]
    service = make_service(rows)

    a = service.find_connections("TYO", "SYD", 0, 1440, 10)
    assert a.routes == []
    assert a.total_count == 0
    assert a.note == N002

    b = service.find_connections("HND", "SYD", 0, 1440, 10)
    assert len(b.routes) == 1
    r = b.routes[0]
    assert (r.first_leg.flight_number, r.second_leg.flight_number) == ("JL500", "NH880")
    assert r.connection_airport == "NRT"
    assert r.connection_minutes == 180
    assert r.total_duration_minutes == 810
    assert r.arrival_day_offset == 0
    assert b.note == ""


def test_ut_con_031_直行便がありルートもある(make_service):
    result = make_service([*FX_CONN_BASE, JL771]).find_connections("HND", "SYD", 60, 360, 10)
    assert len(result.routes) == 4
    assert result.note == N002


def test_ut_con_032_直行便がありルートなし(make_service):
    result = make_service([JL771]).find_connections("HND", "SYD", 60, 360, 10)
    assert result.routes == []
    assert result.total_count == 0
    assert result.note == N002


@pytest.mark.parametrize(
    ("origin", "destination", "min_c", "max_c"),
    [("HND", "SYD", 10, 20), ("HND", "SYD", 1, 1), ("SYD", "HND", 60, 360)],
)
def test_ut_con_033_直行便がなくルートが0件(base_service, origin, destination, min_c, max_c):
    result = base_service.find_connections(origin, destination, min_c, max_c, 10)
    assert result.status == ResultStatus.OK
    assert result.routes == []
    assert result.total_count == 0
    assert result.note == N003.format(min=min_c, max=max_c)


def test_ut_con_034_直行便がなくルートがある(base_service):
    result = base_service.find_connections("HND", "SYD", 60, 360, 10)
    assert result.note == ""
    assert len(result.routes) == 4


def test_ut_con_035_直行便は乗り継ぎ経路に使わない(make_service):
    result = make_service([*FX_CONN_BASE, JL771]).find_connections("HND", "SYD", 0, 1440, 50)
    assert result.routes
    for r in result.routes:
        assert r.first_leg.flight_number != "JL771"
        assert r.second_leg.flight_number != "JL771"
        assert r.connection_airport not in {"HND", "SYD"}
        assert r.connection_airport in {"SIN", "HKG", "DXB"}


def test_ut_con_036_経由便は経路に使わない(make_service):
    c01_stop = {**C01, "STOPS": "1", "INTAPT": "ANC"}
    rows = [c01_stop, *FX_CONN_BASE[1:]]
    result = make_service(rows).find_connections("HND", "SYD", 60, 360, 10)
    assert all(r.first_leg.flight_number != "JL31" for r in result.routes)
    assert pairs(result) == [("JL32", "CX101")]
    assert result.total_count == 1


def test_ut_con_037_sql_断片を含む地点名(base_service):
    result = base_service.find_connections("HND'; DROP TABLE flights; --", "SYD", 60, 360, 10)
    assert result.status == ResultStatus.LOCATION_NOT_FOUND
    assert result.routes == []
    again = base_service.find_connections("HND", "SYD", 60, 360, 10)
    assert pairs(again) == [("JL31", "QF82"), ("JL32", "CX101"), ("JL31", "SQ221"), ("JL31", "JL31A")]
    assert again.total_count == 4
