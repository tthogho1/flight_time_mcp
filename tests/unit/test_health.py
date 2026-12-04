"""単体テスト: health エンドポイント（docs/tests/unit/middleware.md 3-5）。"""

import json
from datetime import date

from starlette.requests import Request

from flight_time_mcp.data.store import DataStore, LoadStats
from flight_time_mcp.health import make_health_endpoint


def _request() -> Request:
    return Request({"type": "http", "method": "GET", "path": "/health", "headers": []})


def _ready(store: DataStore) -> None:
    store.mark_ready(
        LoadStats(data_date=date(2023, 1, 5), flight_rows=46444, location_rows=3200, elapsed_ms=10)
    )


async def test_ut_hlt_001_ready_のときの応答():
    store = DataStore()
    _ready(store)
    response = await make_health_endpoint(store)(_request())
    assert response.status_code == 200
    assert json.loads(response.body) == {
        "status": "ok",
        "data_date": "2023-01-05",
        "flight_rows": 46444,
        "location_rows": 3200,
    }


async def test_ut_hlt_002_準備中失敗のときの応答():
    loading = DataStore()
    response = await make_health_endpoint(loading)(_request())
    assert response.status_code == 503
    assert json.loads(response.body) == {"status": "loading"}

    failed = DataStore()
    failed.mark_failed()
    response = await make_health_endpoint(failed)(_request())
    assert response.status_code == 503
    assert json.loads(response.body) == {"status": "error"}


async def test_ut_hlt_003_状態の変化に追従する():
    store = DataStore()
    handler = make_health_endpoint(store)

    first = await handler(_request())
    assert (first.status_code, json.loads(first.body)) == (503, {"status": "loading"})

    _ready(store)
    second = await handler(_request())
    assert second.status_code == 200
    body = json.loads(second.body)
    assert body["status"] == "ok"
    assert body["data_date"] == "2023-01-05"
    assert body["flight_rows"] == 46444
    assert body["location_rows"] == 3200

    store.mark_failed()
    third = await handler(_request())
    assert (third.status_code, json.loads(third.body)) == (503, {"status": "error"})


async def test_ut_hlt_004_状態日付件数を1回の読み取りで取得する(monkeypatch):
    for prepare in (_ready, lambda s: None):
        store = DataStore()
        prepare(store)
        original = store.snapshot
        calls: list[int] = []

        def counting(original=original, calls=calls):
            calls.append(1)
            return original()

        monkeypatch.setattr(store, "snapshot", counting)
        await make_health_endpoint(store)(_request())
        assert len(calls) == 1
