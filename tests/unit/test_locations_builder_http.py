"""単体テスト: http.py（docs/tests/unit/locations-builder.md 3-6）。"""

import httpx
import pytest
from locations_builder import http as http_module
from locations_builder.http import _retry_after_seconds, new_client, with_retry

from tests.unit.builder_helpers import fake_response


@pytest.fixture
def sleeps(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    recorded: list[float] = []
    monkeypatch.setattr(http_module.time, "sleep", recorded.append)
    return recorded


class Seq:
    """呼び出しごとにレスポンス（または例外）を順に返す request 関数。"""

    def __init__(self, *items) -> None:
        self.items = list(items)
        self.calls = 0

    def __call__(self):
        item = self.items[min(self.calls, len(self.items) - 1)]
        self.calls += 1
        if isinstance(item, Exception):
            raise item
        return item


def test_ut_http_001_1回で成功する(sleeps):
    request = Seq(fake_response(200))
    response = with_retry(request, "test")
    assert response.status_code == 200
    assert request.calls == 1
    assert sleeps == []


@pytest.mark.parametrize(
    ("statuses", "expected_calls", "expected_sleeps"),
    [
        ([500, 200], 2, [2]),
        ([503, 502, 200], 3, [2, 4]),
        ([500, 500, 500, 200], 4, [2, 4, 8]),
    ],
    ids=["a", "b", "c"],
)
def test_ut_http_002_サーバーエラーは_2_4_8_秒でリトライする(
    sleeps, statuses, expected_calls, expected_sleeps
):
    request = Seq(*[fake_response(s) for s in statuses])
    response = with_retry(request, "test")
    assert response.status_code == 200
    assert request.calls == expected_calls
    assert sleeps == expected_sleeps


def test_ut_http_002_d_4回失敗したら_runtimeerror(sleeps):
    request = Seq(*[fake_response(500) for _ in range(4)])
    with pytest.raises(RuntimeError, match="test: giving up after retries") as exc_info:
        with_retry(request, "test")
    assert isinstance(exc_info.value.__cause__, httpx.HTTPStatusError)
    assert sleeps == [2, 4, 8]
    assert request.calls == 4


def test_ut_http_003_通信エラーもリトライする_a(sleeps):
    request = Seq(httpx.ConnectError("x"), httpx.ReadTimeout("x"), fake_response(200))
    response = with_retry(request, "test")
    assert response.status_code == 200
    assert request.calls == 3
    assert sleeps == [2, 4]


def test_ut_http_003_通信エラーもリトライする_b(sleeps):
    request = Seq(httpx.ConnectError("x"))
    with pytest.raises(RuntimeError, match="giving up after retries") as exc_info:
        with_retry(request, "test")
    assert isinstance(exc_info.value.__cause__, httpx.ConnectError)
    assert request.calls == 4


@pytest.mark.parametrize("code", [400, 401, 403, 404])
def test_ut_http_004_クライアントエラーはリトライしない(sleeps, code):
    request = Seq(fake_response(code))
    with pytest.raises(httpx.HTTPStatusError):
        with_retry(request, "test")
    assert request.calls == 1
    assert sleeps == []


def test_ut_http_005_a_429_は_retry_after_に従う(sleeps):
    request = Seq(fake_response(429, {"Retry-After": "5"}), fake_response(200))
    assert with_retry(request, "test").status_code == 200
    assert 5 in sleeps
    assert request.calls == 2


def test_ut_http_005_b_429_ヘッダーなしは既定値(sleeps):
    request = Seq(fake_response(429), fake_response(200))
    assert with_retry(request, "test").status_code == 200
    assert 10 in sleeps


def test_ut_http_005_c_500_の後に_429(sleeps):
    request = Seq(fake_response(500), fake_response(429, {"Retry-After": "3"}), fake_response(200))
    assert with_retry(request, "test").status_code == 200
    assert request.calls == 3
    assert 3 in sleeps


def test_ut_http_005_d_429_が続けば_runtimeerror(sleeps):
    request = Seq(fake_response(429, {"Retry-After": "1"}))
    with pytest.raises(RuntimeError, match="giving up after retries") as exc_info:
        with_retry(request, "test")
    cause = exc_info.value.__cause__
    assert isinstance(cause, httpx.HTTPStatusError)
    assert cause.response.status_code == 429
    assert request.calls == 4


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("5", 5),
        (" 7 ", 7),
        ("0", 0),
        ("-5", 0),
        ("120", 120),
        ("121", 120),
        ("3600", 120),
        (None, 10),
        ("", 10),
        ("abc", 10),
        ("1.5", 10),
        ("Wed, 21 Oct 2015 07:28:00 GMT", 10),
    ],
)
def test_ut_http_006_retry_after_の解釈(value, expected):
    assert _retry_after_seconds(value) == expected


@pytest.mark.parametrize("timeout", [60, 120])
def test_ut_http_007_クライアントの設定(timeout):
    client = new_client(timeout)
    try:
        assert client.headers["User-Agent"] == "flight-time-mcp-location-builder/1.0"
        assert client.timeout == httpx.Timeout(timeout)
        assert client.follow_redirects is True
    finally:
        client.close()
    assert client.is_closed
