"""単体テスト: ミドルウェア（docs/tests/unit/middleware.md 3-1〜3-4）。"""

import asyncio
import hmac
import json
import logging
import uuid
from datetime import date

import pytest

from flight_time_mcp import middleware
from flight_time_mcp.data.store import DataStore, LoadStats
from flight_time_mcp.logging_setup import JsonFormatter, request_id_var
from flight_time_mcp.middleware import (
    ApiKeyAuthMiddleware,
    ReadinessMiddleware,
    RequestContextMiddleware,
)
from tests.unit.asgi_helpers import (
    KEY,
    Inner,
    body_of,
    call_asgi,
    header_values,
    headers_of,
    http_scope,
    json_body,
    lifespan_scope,
    status_of,
    websocket_scope,
)

MW_LOGGER = "flight_time_mcp.middleware"
UNAUTHORIZED = {"code": "unauthorized", "message": "Invalid or missing API key"}
NOT_READY = {"code": "not_ready", "message": "Data is still loading"}


def _events(caplog, event: str) -> list[logging.LogRecord]:
    return [r for r in caplog.records if getattr(r, "event", None) == event]


@pytest.fixture
def json_lines():
    """middleware のロガーに JsonFormatter 付きのハンドラーを付け、整形済みの行を集める。"""
    lines: list[str] = []

    class Collect(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            lines.append(JsonFormatter().format(record))

    handler = Collect(logging.DEBUG)
    logger = logging.getLogger(MW_LOGGER)
    old_level = logger.level
    logger.addHandler(handler)
    logger.setLevel(logging.DEBUG)
    yield lines
    logger.removeHandler(handler)
    logger.setLevel(old_level)


def _ready_store() -> DataStore:
    store = DataStore()
    store.mark_ready(LoadStats(data_date=date(2023, 1, 5), flight_rows=1, location_rows=1, elapsed_ms=1))
    return store


def _failed_store() -> DataStore:
    store = DataStore()
    store.mark_failed()
    return store


# --------------------------------------------------------------------------
# 3-1. RequestContextMiddleware
# --------------------------------------------------------------------------


async def test_ut_mw_001_リクエスト_id_の採番と_x_request_id_ヘッダー():
    inner = Inner()
    messages = await call_asgi(RequestContextMiddleware(inner), http_scope("POST", "/mcp"))
    ids = header_values(messages, "x-request-id")
    assert len(ids) == 1
    assert uuid.UUID(ids[0]).version == 4
    assert inner.calls[0][1] == ids[0]
    assert status_of(messages) == 200
    assert body_of(messages) == b"ok"


async def test_ut_mw_002_リクエストごとに異なる_id():
    app = RequestContextMiddleware(Inner())
    ids = []
    for _ in range(100):
        messages = await call_asgi(app, http_scope("POST", "/mcp"))
        ids.append(header_values(messages, "x-request-id")[0])
    assert len(set(ids)) == 100


async def test_ut_mw_003_リクエストが終わると_request_id_var_が元に戻る():
    assert request_id_var.get() is None
    await call_asgi(RequestContextMiddleware(Inner()), http_scope())
    assert request_id_var.get() is None
    with pytest.raises(RuntimeError, match="boom"):
        await call_asgi(RequestContextMiddleware(Inner(raises=True)), http_scope())
    assert request_id_var.get() is None


@pytest.mark.parametrize(
    ("method", "headers", "status", "cf_id"),
    [
        ("POST", [], 200, None),
        ("POST", [("x-amz-cf-id", "cf-abc123")], 404, "cf-abc123"),
        ("GET", [("X-Amz-Cf-Id", "CF-XYZ")], 405, "CF-XYZ"),
    ],
    ids=["a", "b", "c"],
)
async def test_ut_mw_004_http_request_ログの項目(caplog, method, headers, status, cf_id):
    caplog.set_level(logging.INFO, logger=MW_LOGGER)
    app = RequestContextMiddleware(Inner(status=status))
    await call_asgi(app, http_scope(method, "/mcp", headers))
    records = _events(caplog, "http_request")
    assert len(records) == 1
    r = records[0]
    assert r.levelno == logging.INFO
    assert r.method == method
    assert r.path == "/mcp"
    assert r.status_code == status
    assert isinstance(r.duration_ms, int)
    assert r.duration_ms >= 0
    assert r.cf_id == cf_id


async def test_ut_mw_005_request_id_が_http_request_ログに付く(json_lines):
    messages = await call_asgi(RequestContextMiddleware(Inner()), http_scope("POST", "/mcp"))
    header_id = header_values(messages, "x-request-id")[0]
    http_lines = [json.loads(line) for line in json_lines if '"http_request"' in line]
    assert len(http_lines) == 1
    assert http_lines[0]["request_id"] is not None
    assert http_lines[0]["request_id"] == header_id


@pytest.mark.parametrize("level", [logging.INFO, logging.DEBUG], ids=["info", "debug"])
async def test_ut_mw_006_health_のログは_debug(caplog, level):
    caplog.set_level(level, logger=MW_LOGGER)
    messages = await call_asgi(RequestContextMiddleware(Inner()), http_scope("GET", "/health"))
    records = _events(caplog, "http_request")
    if level == logging.INFO:
        assert records == []
    else:
        assert len(records) == 1
        assert records[0].levelno == logging.DEBUG
        assert records[0].path == "/health"
    assert len(header_values(messages, "x-request-id")) == 1


async def test_ut_mw_007_内側が例外を送出したとき(caplog):
    caplog.set_level(logging.INFO, logger=MW_LOGGER)
    app = RequestContextMiddleware(Inner(raises=True))
    with pytest.raises(RuntimeError, match="boom"):
        await call_asgi(app, http_scope("POST", "/mcp"))
    records = _events(caplog, "http_request")
    assert len(records) == 1
    assert records[0].status_code == 500


async def test_ut_mw_008_既存のレスポンスヘッダーは残る():
    inner = Inner(headers=[("Content-Type", "application/json"), ("X-Custom", "v")])
    messages = await call_asgi(RequestContextMiddleware(inner), http_scope("POST", "/mcp"))
    assert header_values(messages, "content-type") == ["application/json"]
    assert header_values(messages, "x-custom") == ["v"]
    assert len(header_values(messages, "x-request-id")) == 1


@pytest.mark.parametrize("scope", [lifespan_scope(), websocket_scope("/x")], ids=["lifespan", "websocket"])
async def test_ut_mw_009_http_以外のスコープは素通しする(caplog, scope):
    caplog.set_level(logging.DEBUG, logger=MW_LOGGER)
    inner = Inner()
    messages = await call_asgi(RequestContextMiddleware(inner), scope)
    assert inner.calls == [(scope["type"], None)]
    assert messages == []
    assert _events(caplog, "http_request") == []


async def test_ut_mw_010_並行するリクエストの_id_が混ざらない():
    inner_a, inner_b = Inner(delay=0.05), Inner(delay=0.05)
    app_a, app_b = RequestContextMiddleware(inner_a), RequestContextMiddleware(inner_b)
    msgs_a, msgs_b = await asyncio.gather(
        call_asgi(app_a, http_scope("POST", "/mcp")), call_asgi(app_b, http_scope("POST", "/mcp"))
    )
    id_a = header_values(msgs_a, "x-request-id")[0]
    id_b = header_values(msgs_b, "x-request-id")[0]
    assert inner_a.late_request_ids == [id_a]
    assert inner_b.late_request_ids == [id_b]
    assert id_a != id_b


async def test_ut_mw_011_認証ヘッダーはログに出ない(json_lines):
    scope = http_scope(headers=[("authorization", "Bearer secret-token-value")])
    await call_asgi(RequestContextMiddleware(Inner()), scope)
    assert json_lines
    for line in json_lines:
        assert "secret-token-value" not in line
        assert "authorization" not in line.lower()


# --------------------------------------------------------------------------
# 3-2. ApiKeyAuthMiddleware
# --------------------------------------------------------------------------


def _bearer(token: str = KEY, scheme: str = "Bearer") -> list[tuple[str, str]]:
    return [("Authorization", f"{scheme} {token}")]


@pytest.mark.parametrize(
    ("scheme", "method", "path"),
    [
        ("Bearer", "POST", "/mcp"),
        ("bearer", "POST", "/mcp"),
        ("BEARER", "POST", "/mcp"),
        ("Bearer", "GET", "/mcp"),
        ("Bearer", "DELETE", "/anything"),
    ],
)
async def test_ut_mw_020_正しい_api_キーは通す(caplog, scheme, method, path):
    caplog.set_level(logging.WARNING, logger=MW_LOGGER)
    inner = Inner()
    messages = await call_asgi(
        ApiKeyAuthMiddleware(inner, KEY), http_scope(method, path, _bearer(scheme=scheme))
    )
    assert inner.call_count == 1
    assert status_of(messages) == 200
    assert body_of(messages) == b"ok"
    assert _events(caplog, "auth_failed") == []


async def test_ut_mw_021_認証ヘッダーがない(caplog):
    caplog.set_level(logging.WARNING, logger=MW_LOGGER)
    inner = Inner()
    messages = await call_asgi(ApiKeyAuthMiddleware(inner, KEY), http_scope("POST", "/mcp"))
    assert status_of(messages) == 401
    assert header_values(messages, "www-authenticate") == ["Bearer"]
    assert "application/json" in header_values(messages, "content-type")[0]
    assert json_body(messages) == UNAUTHORIZED
    assert inner.call_count == 0
    records = _events(caplog, "auth_failed")
    assert len(records) == 1
    assert records[0].levelno == logging.WARNING
    assert records[0].reason == "missing"
    assert records[0].path == "/mcp"


_INVALID_AUTH = [
    "Bearer wrong-key-wrong-key-wrong-key-xx",
    "Bearer " + KEY[:-1],
    "Bearer " + KEY + "x",
    "Bearer " + KEY.upper(),
    "Bearer ",
    "Bearer",
    "Basic " + KEY,
    "Token " + KEY,
    KEY,
    "",
    "Bearer ñ日本語",
    "Bearer " + "k" * 100000,
]


@pytest.mark.parametrize("authorization", _INVALID_AUTH, ids=[f"case{i}" for i in range(len(_INVALID_AUTH))])
async def test_ut_mw_022_認証情報が不正(caplog, authorization):
    caplog.set_level(logging.WARNING, logger=MW_LOGGER)
    inner = Inner()
    messages = await call_asgi(
        ApiKeyAuthMiddleware(inner, KEY), http_scope("POST", "/mcp", [("Authorization", authorization)])
    )
    assert status_of(messages) == 401
    assert header_values(messages, "www-authenticate") == ["Bearer"]
    assert json_body(messages) == UNAUTHORIZED
    assert inner.call_count == 0
    records = _events(caplog, "auth_failed")
    assert len(records) == 1
    assert records[0].reason == ("missing" if authorization == "" else "invalid")


async def test_ut_mw_023_ログに認証情報を出さない(json_lines):
    messages = await call_asgi(
        ApiKeyAuthMiddleware(Inner(), KEY), http_scope("POST", "/mcp", _bearer("attacker-token-12345"))
    )
    assert status_of(messages) == 401
    assert json_lines
    for line in json_lines:
        assert "attacker-token-12345" not in line
        assert KEY not in line


@pytest.mark.parametrize(
    ("path", "authorization", "passes"),
    [
        ("/health", None, True),
        ("/health", "Bearer wrong", True),
        ("/health/", None, False),
        ("/healthz", None, False),
        ("/HEALTH", None, False),
        ("/health/x", None, False),
        ("/mcp", None, False),
        ("/", None, False),
        ("", None, False),
    ],
)
async def test_ut_mw_024_health_は認証なしで通る(path, authorization, passes):
    inner = Inner()
    headers = [("Authorization", authorization)] if authorization else []
    messages = await call_asgi(ApiKeyAuthMiddleware(inner, KEY), http_scope("GET", path, headers))
    if passes:
        assert inner.call_count == 1
        assert status_of(messages) == 200
    else:
        assert inner.call_count == 0
        assert status_of(messages) == 401


@pytest.mark.parametrize(
    "scope",
    [
        websocket_scope("/mcp", _bearer()),
        websocket_scope("/health"),
        websocket_scope("/x"),
    ],
    ids=["mcp-with-key", "health", "x-no-header"],
)
async def test_ut_mw_025_websocket_は拒否する(scope):
    inner = Inner()
    messages = await call_asgi(ApiKeyAuthMiddleware(inner, KEY), scope)
    assert messages == [{"type": "websocket.close", "code": 1008}]
    assert inner.call_count == 0


async def test_ut_mw_026_lifespan_は素通しする(caplog):
    caplog.set_level(logging.WARNING, logger=MW_LOGGER)
    inner = Inner()
    messages = await call_asgi(ApiKeyAuthMiddleware(inner, KEY), lifespan_scope())
    assert inner.call_count == 1
    assert messages == []
    assert _events(caplog, "auth_failed") == []


async def test_ut_mw_027_キーの比較に定数時間の関数を使う(monkeypatch):
    real = hmac.compare_digest
    calls: list[tuple[object, object]] = []

    def wrapper(a, b):
        calls.append((a, b))
        return real(a, b)

    monkeypatch.setattr(middleware.hmac, "compare_digest", wrapper)
    app = ApiKeyAuthMiddleware(Inner(), KEY)
    await call_asgi(app, http_scope("POST", "/mcp", _bearer()))
    assert len(calls) == 1
    await call_asgi(app, http_scope("POST", "/mcp", _bearer("wrong")))
    assert len(calls) == 2
    for a, b in calls:
        assert isinstance(a, bytes)
        assert isinstance(b, bytes)


@pytest.mark.parametrize("method", ["GET", "POST", "PUT", "DELETE", "OPTIONS", "HEAD"])
async def test_ut_mw_028_認証失敗のメソッドとボディ(method):
    inner = Inner()
    messages = await call_asgi(
        ApiKeyAuthMiddleware(inner, KEY), http_scope(method, "/mcp"), body=b'{"jsonrpc": "2.0"}'
    )
    assert status_of(messages) == 401
    assert inner.call_count == 0


# --------------------------------------------------------------------------
# 3-3. ReadinessMiddleware
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("state", "method", "path"),
    [
        ("loading", "POST", "/mcp"),
        ("loading", "GET", "/"),
        ("loading", "GET", "/anything"),
        ("loading", "GET", "/health/"),
        ("loading", "GET", "/healthz"),
        ("failed", "POST", "/mcp"),
        ("failed", "GET", "/anything"),
    ],
)
async def test_ut_mw_040_準備中は_503_を返す(state, method, path):
    store = DataStore() if state == "loading" else _failed_store()
    inner = Inner()
    messages = await call_asgi(ReadinessMiddleware(inner, store), http_scope(method, path))
    assert status_of(messages) == 503
    assert "application/json" in header_values(messages, "content-type")[0]
    assert json_body(messages) == NOT_READY
    assert inner.call_count == 0


async def test_ut_mw_041_準備完了後は通す():
    store = DataStore()
    inner = Inner()
    app = ReadinessMiddleware(inner, store)
    first = await call_asgi(app, http_scope("POST", "/mcp"))
    assert status_of(first) == 503
    store.mark_ready(LoadStats(data_date=date(2023, 1, 5), flight_rows=1, location_rows=1, elapsed_ms=1))
    second = await call_asgi(app, http_scope("POST", "/mcp"))
    assert status_of(second) == 200
    assert inner.call_count == 1
    store.mark_failed()
    third = await call_asgi(app, http_scope("POST", "/mcp"))
    assert status_of(third) == 503
    assert inner.call_count == 1


@pytest.mark.parametrize("state", ["loading", "failed", "ready"])
async def test_ut_mw_042_health_は状態にかかわらず通す(state):
    store = {"loading": DataStore, "failed": _failed_store, "ready": _ready_store}[state]()
    inner = Inner()
    messages = await call_asgi(ReadinessMiddleware(inner, store), http_scope("GET", "/health"))
    assert inner.call_count == 1
    assert status_of(messages) == 200


@pytest.mark.parametrize("scope", [lifespan_scope(), websocket_scope("/x")], ids=["lifespan", "websocket"])
async def test_ut_mw_043_lifespan_は準備中でも通す(scope):
    inner = Inner()
    messages = await call_asgi(ReadinessMiddleware(inner, DataStore()), scope)
    assert inner.call_count == 1
    assert messages == []


# --------------------------------------------------------------------------
# 3-4. ミドルウェアの組み合わせ
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("state", "path", "auth", "status", "inner_called", "code"),
    [
        ("loading", "/mcp", False, 401, False, "unauthorized"),
        ("loading", "/mcp", True, 503, False, "not_ready"),
        ("loading", "/health", False, 200, True, None),
        ("ready", "/mcp", False, 401, False, "unauthorized"),
        ("ready", "/mcp", True, 200, True, None),
        ("ready", "/health", False, 200, True, None),
    ],
)
async def test_ut_mw_050_処理順序(state, path, auth, status, inner_called, code):
    store = DataStore() if state == "loading" else _ready_store()
    inner = Inner()
    app = RequestContextMiddleware(ApiKeyAuthMiddleware(ReadinessMiddleware(inner, store), KEY))
    messages = await call_asgi(app, http_scope("POST", path, _bearer() if auth else []))
    assert status_of(messages) == status
    assert (inner.call_count == 1) is inner_called
    if code is not None:
        assert json_body(messages)["code"] == code
    ids = header_values(messages, "x-request-id")
    assert len(ids) == 1
    uuid.UUID(ids[0])
    assert "x-request-id" in [k for k, _ in headers_of(messages)]
