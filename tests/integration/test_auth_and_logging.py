"""結合テスト: 認証・リクエスト ID・ログ（docs/tests/integration/auth-and-logging.md）。

対象ケース: IT-AUTH-001〜009、IT-LOG-001〜012
"""

import asyncio
import logging
import re
import threading

import httpx2
import pytest

import flight_time_mcp.__main__ as main_module
from flight_time_mcp import server as server_module
from flight_time_mcp.data.store import DataStore
from flight_time_mcp.errors import DataNotReadyError
from flight_time_mcp.services.connections import ConnectionService
from flight_time_mcp.services.flights import FlightService
from flight_time_mcp.services.locations import LocationResolver
from tests.fixtures.make_integration_fixtures import API_KEY, WRONG_API_KEY
from tests.integration.helpers import (
    BASE_URL,
    MCP_HEADERS,
    TIMESTAMP,
    UUID4,
    ServerProcess,
    blocking_loader,
    free_port,
    raw_tool,
    rpc,
    running_app,
    server_env,
    settings_for,
    tool_error_text,
    wait_health,
)

UNAUTHORIZED = {"code": "unauthorized", "message": "Invalid or missing API key"}
NOT_READY = {"code": "not_ready", "message": "Data is still loading"}
LIST_TOOLS = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
CALL_LOCATIONS = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "tools/call",
    "params": {"name": "search_locations", "arguments": {"query": "東京"}},
}
MSG_E002 = "min_connection_minutes (100) must be less than or equal to max_connection_minutes (99)."
MSG_E003 = "Flight data is still loading. Please retry in a few seconds."
BOOM = "boom: /secret/path SELECT * FROM flights"


def _bearer(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


def _spy_services(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """サービスの各メソッドの呼び出しを記録する（元の処理もそのまま実行する）。"""
    calls: list[str] = []
    targets = [
        (FlightService, "search_flights"),
        (FlightService, "get_flight_time"),
        (LocationResolver, "search_locations"),
        (LocationResolver, "resolve"),
        (ConnectionService, "find_connections"),
    ]
    for cls, name in targets:
        original = getattr(cls, name)

        def spy(self, *args, _original=original, _label=f"{cls.__name__}.{name}", **kwargs):
            calls.append(_label)
            return _original(self, *args, **kwargs)

        monkeypatch.setattr(cls, name, spy)
    return calls


def _raise_unexpected(self, *args, **kwargs):
    raise RuntimeError(BOOM)


async def _start_via_main(monkeypatch, logs, oag, locations, level: str):
    """実際の起動処理（main）を通して、uvicorn に渡されるアプリを取り出す（起動ログも出る）。"""
    monkeypatch.setenv("MCP_API_KEY", API_KEY)
    monkeypatch.setenv("OAG_PARQUET_URI", str(oag))
    monkeypatch.setenv("LOCATIONS_DIR", str(locations))
    monkeypatch.setenv("LOG_LEVEL", level)
    monkeypatch.setenv("PORT", "8123")
    captured = {}
    monkeypatch.setattr(main_module.uvicorn, "run", lambda app, **_kwargs: captured.update(app=app))
    with logs.redirect():
        assert main_module.main() == 0
    return captured["app"]


# ---------------------------------------------------------------------------
# IT-AUTH-001〜009: 認証
# ---------------------------------------------------------------------------


async def test_it_auth_001_正しいキーでmcp層に届く(logs, ds_oag_path, ds_loc_dir):
    logs.configure("INFO")
    initialize = {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "integration-test", "version": "1.0"},
    }
    async with running_app(settings_for(ds_oag_path, ds_loc_dir)) as env:
        init = await rpc(env.client, "initialize", initialize)
        call = await rpc(env.client, "tools/call", CALL_LOCATIONS["params"])

    assert init.status_code == 200
    assert call.status_code == 200
    result = call.json()["result"]
    assert result["isError"] is False
    assert result["structuredContent"]["status"] == "ok"
    assert len(logs.events("tool_call")) == 1  # MCP とツール関数まで到達した
    assert logs.events("auth_failed") == []


async def test_it_auth_002_キーなしで401(monkeypatch, logs, ds_oag_path, ds_loc_dir):
    logs.configure("INFO")
    async with running_app(settings_for(ds_oag_path, ds_loc_dir)) as env:
        calls = _spy_services(monkeypatch)
        arguments = {"origin": "TYO", "destination": "LON"}
        response = await rpc(env.anon, "tools/call", {"name": "search_flights", "arguments": arguments})

    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == "Bearer"
    assert response.json() == UNAUTHORIZED
    assert calls == []
    assert logs.events("tool_call") == []
    assert UUID4.match(response.headers["X-Request-ID"])


async def test_it_auth_003_不正なキーのパターン(ds_oag_path, ds_loc_dir):
    key = API_KEY
    patterns = {
        "a": ({"Authorization": f"Bearer {WRONG_API_KEY}"}, "", WRONG_API_KEY),
        "b": ({"Authorization": f"Bearer {key[:10]}"}, "", key[:10]),
        "c": ({"Authorization": f"Bearer {key}x"}, "", f"{key}x"),
        "d": ({"Authorization": f"Bearer {key[:-1]}Z"}, "", f"{key[:-1]}Z"),
        "e": ({"Authorization": f"Basic {key}"}, "", key),
        "f": ({"Authorization": "Bearer"}, "", "Bearer"),
        "g": ({"Authorization": ""}, "", None),
        "h": ({}, f"?api_key={key}", key),
        "i": ({"X-API-Key": key}, "", key),
    }
    async with running_app(settings_for(ds_oag_path, ds_loc_dir)) as env:
        for case, (headers, query, secret) in patterns.items():
            response = await env.anon.post(
                f"/mcp{query}", json=LIST_TOOLS, headers={**MCP_HEADERS, **headers}
            )
            assert response.status_code == 401, case
            assert response.headers["WWW-Authenticate"] == "Bearer", case
            assert response.json() == UNAUTHORIZED, case
            if secret:
                assert secret not in response.text, case


async def test_it_auth_004_healthは認証不要(logs, tmp_path, ds_oag_path, ds_loc_dir):
    logs.configure("INFO")
    forbidden = (API_KEY, WRONG_API_KEY, "missing.parquet", str(tmp_path), "not found")

    async def check(env, status: int, body_status: str) -> None:
        for headers in ({}, _bearer(WRONG_API_KEY)):
            response = await env.anon.get("/health", headers=headers)
            assert response.status_code == status
            assert response.json()["status"] == body_status
            for text in forbidden:
                assert text not in response.text
        if status == 200:
            assert {"data_date", "flight_rows", "location_rows"} <= set(response.json())

    settings = settings_for(ds_oag_path, ds_loc_dir)
    async with running_app(settings) as env:
        await check(env, 200, "ok")

    release = threading.Event()
    try:
        async with running_app(settings, loader=blocking_loader(settings, release), wait="none") as env:
            await check(env, 503, "loading")
    finally:
        release.set()

    failed = settings_for(tmp_path / "missing.parquet", ds_loc_dir)
    async with running_app(failed, wait="settled") as env:
        await check(env, 503, "error")

    assert logs.events("auth_failed") == []


async def test_it_auth_005_認証が準備確認より先に判定される(ds_oag_path, ds_loc_dir):
    settings = settings_for(ds_oag_path, ds_loc_dir)
    release = threading.Event()
    try:
        async with running_app(settings, loader=blocking_loader(settings, release), wait="none") as env:
            no_key = await env.anon.post("/mcp", json=LIST_TOOLS, headers=MCP_HEADERS)
            wrong = await env.anon.post(
                "/mcp", json=LIST_TOOLS, headers={**MCP_HEADERS, **_bearer(WRONG_API_KEY)}
            )
            right = await rpc(env.client, "tools/list")
            assert (no_key.status_code, wrong.status_code) == (401, 401)  # not_ready ではない
            assert right.status_code == 503
            assert right.json() == NOT_READY

            release.set()
            await wait_health(env.anon)
            ready = await rpc(env.client, "tools/list")
            assert ready.status_code == 200
    finally:
        release.set()


async def test_it_auth_006_すべての経路とメソッドで認証が必要(ds_oag_path, ds_loc_dir):
    requests = [
        ("GET", "/mcp"),
        ("POST", "/mcp"),
        ("DELETE", "/mcp"),
        ("PUT", "/mcp"),
        ("OPTIONS", "/mcp"),
        ("GET", "/"),
        ("GET", "/unknown"),
        ("GET", "/docs"),
    ]
    async with running_app(settings_for(ds_oag_path, ds_loc_dir)) as env:
        for method, path in requests:
            response = await env.anon.request(method, path, headers=MCP_HEADERS)
            assert response.status_code == 401, (method, path)  # 405 / 404 / 200 にならない
        with_key = await env.client.get("/unknown")
        health = await env.anon.get("/health")
        post_health = await env.anon.post("/health")

    assert with_key.status_code == 404
    # /health はパス単位で認証除外（基本設計 3-1）。GET 以外は /health のルートに合わず 404 になる
    assert post_health.status_code in (404, 405)
    assert health.status_code == 200


async def test_it_auth_007_websocketの接続要求(ds_oag_path, ds_loc_dir):
    async def connect(app, path: str, headers: list[tuple[bytes, bytes]]) -> list[dict]:
        sent: list[dict] = []
        incoming = [{"type": "websocket.connect"}]

        async def receive():
            return incoming.pop(0) if incoming else {"type": "websocket.disconnect", "code": 1000}

        async def send(message):
            sent.append(message)

        scope = {
            "type": "websocket",
            "asgi": {"version": "3.0"},
            "scheme": "ws",
            "path": path,
            "raw_path": path.encode(),
            "root_path": "",
            "query_string": b"",
            "headers": headers,
            "client": ("127.0.0.1", 1234),
            "server": ("testserver", 80),
            "subprotocols": [],
        }
        await app(scope, receive, send)
        return sent

    keyed = [(b"authorization", f"Bearer {API_KEY}".encode())]
    async with running_app(settings_for(ds_oag_path, ds_loc_dir)) as env:
        for path in ("/mcp", "/health", "/unknown"):
            for headers in ([], keyed):
                sent = await connect(env.app, path, headers)
                types = [m["type"] for m in sent]
                assert "websocket.accept" not in types, (path, headers)  # 接続が確立されない
                assert types, (path, headers)  # 拒否（クローズ）が返る
        response = await rpc(env.client, "tools/list")  # アプリが落ちていない
        assert response.status_code == 200


async def test_it_auth_008_認証失敗が続いても通常のリクエストを受け付ける(logs, ds_oag_path, ds_loc_dir):
    logs.configure("INFO")
    async with running_app(settings_for(ds_oag_path, ds_loc_dir)) as env:
        statuses = []
        for _ in range(100):
            response = await rpc(env.anon, "tools/list", headers=_bearer(WRONG_API_KEY))
            statuses.append(response.status_code)
        _, result = await raw_tool(env.client, "search_locations", {"query": "東京"})

    assert statuses == [401] * 100  # 429 や 403 に変わらない
    assert result["isError"] is False
    assert len(logs.events("auth_failed")) == 100  # 間引かれない


async def test_it_auth_009_auth_failedログの内容(logs, ds_oag_path, ds_loc_dir):
    logs.configure("INFO")
    async with running_app(settings_for(ds_oag_path, ds_loc_dir)) as env:
        wrong = await rpc(env.anon, "tools/list", headers=_bearer(WRONG_API_KEY))
        missing = await env.anon.get("/mcp")

    failed = logs.events("auth_failed")
    assert len(failed) == 2
    assert all(line["level"] == "WARNING" for line in failed)
    assert [line["request_id"] for line in failed] == [
        wrong.headers["X-Request-ID"],
        missing.headers["X-Request-ID"],
    ]
    assert all(line["path"] == "/mcp" for line in failed)
    assert "invalid" in str(failed[0]).lower()  # 失敗の種別（不一致）
    assert "missing" in str(failed[1]).lower()  # 失敗の種別（ヘッダーなし）
    assert WRONG_API_KEY not in logs.text
    assert "Bearer" not in logs.text


# ---------------------------------------------------------------------------
# IT-LOG-001〜008: request_id とログの項目
# ---------------------------------------------------------------------------


async def test_it_log_001_request_idの伝播(logs, ds_oag_path, ds_loc_dir):
    logs.configure("DEBUG")
    async with running_app(settings_for(ds_oag_path, ds_loc_dir, log_level="DEBUG")) as env:
        logs.clear()
        response, result = await raw_tool(
            env.client, "search_flights", {"origin": "東京", "destination": "ロンドン"}
        )
        during = [line for line in logs.lines() if line["logger"].startswith("flight_time_mcp")]
        logging.getLogger("flight_time_mcp.test").info("outside", extra={"event": "outside_request"})
        outside = logs.events("outside_request")[0]

    request_id = response.headers["X-Request-ID"]
    assert result["isError"] is False
    assert UUID4.match(request_id)
    events = {line["event"]: line for line in during}
    assert events["tool_call"]["level"] == "INFO"
    assert events["http_request"]["level"] == "INFO"
    lower_loggers = ("flight_time_mcp.services", "flight_time_mcp.data")
    lower_layers = [
        line for line in during if line["level"] == "DEBUG" and line["logger"].startswith(lower_loggers)
    ]
    assert lower_layers  # サービス層・データ層の DEBUG ログ（地点の照合、SQL の実行など）
    assert all(line["request_id"] == request_id for line in during)
    assert not [line for line in during if line["request_id"] is None]
    assert outside["request_id"] is None  # リクエストの外には引き継がれない


async def test_it_log_002_並行リクエストのrequest_id(logs, ds_oag_path, ds_loc_dir):
    logs.configure("INFO")
    async with running_app(settings_for(ds_oag_path, ds_loc_dir)) as env:
        logs.clear()
        route = {"origin": "TYO", "destination": "LON"}
        responses = await asyncio.gather(
            *(raw_tool(env.client, "search_flights", {**route, "limit": limit}) for limit in range(1, 21))
        )

    ids = [response.headers["X-Request-ID"] for response, _ in responses]
    assert len(set(ids)) == 20
    by_request: dict[str, list[int]] = {}
    for line in logs.events("tool_call"):
        by_request.setdefault(line["request_id"], []).append(line["arguments"]["limit"])
    assert set(by_request) == set(ids)
    for limit, request_id in zip(range(1, 21), ids, strict=True):
        assert by_request[request_id] == [limit]  # 1 つの request_id に 1 件、入力と一致


async def test_it_log_003_tool_callログの項目(logs, ds_oag_path, ds_loc_dir):
    logs.configure("INFO")
    cases = {
        "a": ("search_flights", {"origin": "東京", "destination": "ロンドン"}, "ok"),
        "b": ("search_flights", {"origin": "Atlantis", "destination": "LHR"}, "location_not_found"),
        "c": ("search_flights", {"origin": "Portland", "destination": "LHR"}, "ambiguous_location"),
        "d": (
            "find_connections",
            {
                "origin": "TYO",
                "destination": "SIN",
                "min_connection_minutes": 100,
                "max_connection_minutes": 99,
            },
            "invalid_argument",
        ),
        "e": ("search_locations", {"query": "Portland"}, "ok"),
    }
    defaults = {
        "search_flights": {"include_stops": False, "carrier": None, "limit": 50},
        "find_connections": {"limit": 10},
        "search_locations": {"limit": 10},
    }
    lines = {}
    request_ids = {}
    async with running_app(settings_for(ds_oag_path, ds_loc_dir)) as env:
        for case, (tool, arguments, _) in cases.items():
            logs.clear()
            response, _ = await raw_tool(env.client, tool, arguments)
            (lines[case],) = logs.events("tool_call")
            request_ids[case] = response.headers["X-Request-ID"]

    for case, (tool, arguments, status) in cases.items():
        line = lines[case]
        assert line["tool"] == tool
        assert line["arguments"] == {**arguments, **defaults[tool]}
        assert line["status"] == status
        assert isinstance(line["duration_ms"], int)
        assert line["duration_ms"] >= 0
        assert line["slow"] is False
        assert line["request_id"] == request_ids[case]
        assert TIMESTAMP.match(line["timestamp"])
        assert line["level"] == "INFO"
        assert API_KEY not in str(line)
        assert "Authorization" not in str(line)
    assert lines["a"]["result_count"] == 5
    assert lines["d"]["detail"] == MSG_E002
    assert lines["e"]["result_count"] == 2


async def test_it_log_004_スキーマ違反のログ(logs, ds_oag_path, ds_loc_dir):
    logs.configure("INFO")
    async with running_app(settings_for(ds_oag_path, ds_loc_dir)) as env:
        logs.clear()
        route = {"origin": "TYO", "destination": "LON"}
        _, zero = await raw_tool(env.client, "search_flights", {**route, "limit": 0})
        _, missing = await raw_tool(env.client, "search_flights", {"destination": "LON"})

    assert zero["isError"] is True
    assert missing["isError"] is True
    assert not [level for level in logs.levels() if level in ("ERROR", "CRITICAL")]
    assert len(logs.events("http_request")) == 2
    assert all(line["status_code"] == 200 for line in logs.events("http_request"))


async def test_it_log_005_想定外エラー(monkeypatch, logs, ds_oag_path, ds_loc_dir):
    logs.configure("INFO")
    monkeypatch.setattr(FlightService, "search_flights", _raise_unexpected)
    async with running_app(settings_for(ds_oag_path, ds_loc_dir)) as env:
        response, result = await raw_tool(
            env.client, "search_flights", {"origin": "東京", "destination": "ロンドン"}
        )
        _, next_result = await raw_tool(env.client, "search_locations", {"query": "東京"})

    request_id = response.headers["X-Request-ID"]
    assert result["isError"] is True
    text = result["content"][0]["text"]
    assert text == tool_error_text("search_flights", f"Internal error. request_id={request_id}")
    for internal in ("/secret/path", "SELECT", "RuntimeError", "Traceback"):
        assert internal not in response.text

    (error,) = logs.events("tool_error")
    assert error["level"] == "ERROR"
    assert error["error_code"] == "internal_error"
    assert error["request_id"] == request_id
    assert sum("boom" in row for row in error["stack_trace"].splitlines()) == 1
    assert API_KEY not in str(error)
    assert next_result["isError"] is False  # サーバーは動き続ける


async def test_it_log_006_遅い呼び出し(monkeypatch, logs, ds_oag_path, ds_loc_dir):
    logs.configure("INFO")
    original = server_module.SLOW_THRESHOLD_MS["search_locations"]
    async with running_app(settings_for(ds_oag_path, ds_loc_dir)) as env:
        logs.clear()
        monkeypatch.setitem(server_module.SLOW_THRESHOLD_MS, "search_locations", -1)
        _, slow = await raw_tool(env.client, "search_locations", {"query": "東京"})
        monkeypatch.setitem(server_module.SLOW_THRESHOLD_MS, "search_locations", original)
        _, normal = await raw_tool(env.client, "search_locations", {"query": "東京"})

    first, second = logs.events("tool_call")
    assert slow["isError"] is False
    assert (first["level"], first["slow"]) == ("WARNING", True)
    assert first["duration_ms"] >= -1
    assert normal["isError"] is False
    assert (second["level"], second["slow"]) == ("INFO", False)


async def test_it_log_007_準備確認をすり抜けた未読み込み(monkeypatch, logs, ds_oag_path, ds_loc_dir):
    logs.configure("INFO")

    def not_ready(_self):
        raise DataNotReadyError("data is not loaded yet")

    async with running_app(settings_for(ds_oag_path, ds_loc_dir)) as env:
        logs.clear()
        monkeypatch.setattr(DataStore, "cursor", not_ready)
        arguments = {"origin": "TYO", "destination": "LON"}
        response, result = await raw_tool(env.client, "search_flights", arguments)

    assert response.status_code == 200
    assert result["isError"] is True
    assert result["content"][0]["text"] == tool_error_text("search_flights", MSG_E003)
    (call,) = logs.events("tool_call")
    assert (call["level"], call["status"]) == ("WARNING", "not_ready")
    assert not [level for level in logs.levels() if level in ("ERROR", "CRITICAL")]


async def test_it_log_008_http_requestログ(logs, ds_oag_path, ds_loc_dir):
    async def exercise(level: str) -> list[dict]:
        logs.configure(level)
        logs.clear()
        settings = settings_for(ds_oag_path, ds_loc_dir, log_level=level)
        async with running_app(settings) as env:
            logs.clear()
            await rpc(env.client, "tools/list", headers={"X-Amz-Cf-Id": "abc123testcfid"})
            await rpc(env.client, "tools/list")
            await env.anon.get("/health")
            await rpc(env.anon, "tools/list")
        return logs.events("http_request")

    info = await exercise("INFO")
    mcp = [line for line in info if line["path"] == "/mcp" and line["status_code"] == 200]
    assert len(mcp) == 2
    for line in mcp:
        assert line["method"] == "POST"
        assert isinstance(line["duration_ms"], int)
        assert UUID4.match(line["request_id"])
    assert mcp[0]["cf_id"] == "abc123testcfid"
    assert not mcp[1]["cf_id"]
    assert not [line for line in info if line["path"] == "/health"]
    assert [line["status_code"] for line in info if line["path"] == "/mcp"][-1] == 401

    debug = await exercise("DEBUG")
    health = [line for line in debug if line["path"] == "/health"]
    assert health
    assert all(line["level"] == "DEBUG" for line in health)


# ---------------------------------------------------------------------------
# IT-LOG-009〜012
# ---------------------------------------------------------------------------


def test_it_log_009_標準出力がjson_linesだけで構成される(tmp_path, ds_oag_path, ds_loc_dir):
    port = free_port()
    env = server_env(
        MCP_API_KEY=API_KEY, OAG_PARQUET_URI=str(ds_oag_path), LOCATIONS_DIR=str(ds_loc_dir), PORT=str(port)
    )
    with ServerProcess(env, tmp_path) as server:
        server.wait_ready(port)
        with httpx2.Client(base_url=f"http://127.0.0.1:{port}", timeout=10.0) as client:
            assert client.get("/health").status_code == 200
            assert client.post("/mcp", json=LIST_TOOLS, headers=MCP_HEADERS).status_code == 401
            call = client.post("/mcp", json=CALL_LOCATIONS, headers={**MCP_HEADERS, **_bearer(API_KEY)})
            assert call.status_code == 200
            stream = {"Accept": "text/event-stream", **_bearer(API_KEY)}
            assert client.get("/mcp", headers=stream).status_code == 405
        assert server.terminate(timeout=10) in (0, -15)  # 停止処理のあと uvicorn が SIGTERM を再送する

        lines = server.stdout_lines()  # すべての行が JSON として解析できる
        stdout, stderr = server.stdout, server.stderr

    for line in lines:
        assert {"timestamp", "level", "event", "message"} <= set(line)
    assert {"startup", "data_loaded", "auth_failed", "tool_call", "http_request"} <= {
        line["event"] for line in lines
    }
    assert not re.search(r"^(INFO|WARNING|ERROR):\s+\S", stdout, re.MULTILINE)  # uvicorn のログ形式
    assert all(row.startswith("{") for row in stdout.splitlines() if row.strip())  # print などが混ざらない
    assert "Traceback" not in stderr


async def test_it_log_010_apiキーがログに出ない(monkeypatch, logs, ds_oag_path, ds_loc_dir):
    secrets = {
        "AWS_ACCESS_KEY_ID": "AKIADUMMYDUMMYDUMMY",
        "AWS_SECRET_ACCESS_KEY": "dummy-aws-secret-0123456789",
        "AWS_SESSION_TOKEN": "dummy-aws-session-token-0123456789",
    }
    for name, value in secrets.items():
        monkeypatch.setenv(name, value)
    app = await _start_via_main(monkeypatch, logs, ds_oag_path, ds_loc_dir, "DEBUG")

    settings = settings_for(ds_oag_path, ds_loc_dir, log_level="DEBUG")
    dumps = [repr(settings), str(settings), str(settings.model_dump()), settings.model_dump_json()]
    original = FlightService.search_flights
    transport = httpx2.ASGITransport(app=app)
    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(transport=transport, base_url=BASE_URL, headers=_bearer(API_KEY)) as client,
        httpx2.AsyncClient(transport=transport, base_url=BASE_URL) as anon,
    ):
        await wait_health(anon)
        for name, arguments in (
            ("search_flights", {"origin": "東京", "destination": "ロンドン"}),
            ("get_flight_time", {"origin": "東京", "destination": "ロンドン"}),
            ("search_locations", {"query": "東京"}),
            ("find_connections", {"origin": "TYO", "destination": "SIN"}),
            ("search_flights", {"origin": "TYO", "destination": "LON", "limit": 0}),  # 入力不正
        ):
            await raw_tool(client, name, arguments)
        await rpc(anon, "tools/list", headers=_bearer(WRONG_API_KEY))
        await rpc(anon, "tools/list")
        monkeypatch.setattr(FlightService, "search_flights", _raise_unexpected)  # 想定外エラー
        await raw_tool(client, "search_flights", {"origin": "TYO", "destination": "LON"})
        monkeypatch.setattr(FlightService, "search_flights", original)

    text = logs.text
    for needle in (API_KEY, WRONG_API_KEY, f"Bearer {API_KEY}", f"Bearer {WRONG_API_KEY}", *secrets.values()):
        assert needle not in text
    assert all(API_KEY not in dumped for dumped in dumps)
    assert all("authorization" not in {key.lower() for key in line} for line in logs.lines())
    assert {"startup", "data_loaded", "tool_call", "auth_failed", "tool_error"} <= {
        line["event"] for line in logs.lines()
    }


async def test_it_log_011_log_levelによる出力の違い(logs, ds_oag_path, ds_loc_dir):
    async def exercise(level: str) -> list[dict]:
        logs.configure(level)
        logs.clear()
        async with running_app(settings_for(ds_oag_path, ds_loc_dir, log_level=level)) as env:
            await raw_tool(env.client, "search_locations", {"query": "東京"})
            await rpc(env.anon, "tools/list", headers=_bearer(WRONG_API_KEY))
            await raw_tool(env.client, "search_locations", {"query": "東京", "limit": 0})
        return logs.lines()

    debug = await exercise("DEBUG")
    info = await exercise("INFO")
    warning = await exercise("WARNING")

    debug_logs = [
        line for line in debug if line["level"] == "DEBUG" and line["logger"].startswith("flight_time_mcp")
    ]
    assert debug_logs  # SQL の ID・照合の段階など
    info_events = {(line["event"], line["level"]) for line in info}
    assert {("tool_call", "INFO"), ("http_request", "INFO"), ("data_loaded", "INFO")} <= info_events
    assert "DEBUG" not in {line["level"] for line in info}
    assert "INFO" not in {line["level"] for line in warning}
    assert ("tool_call", "INFO") not in {(line["event"], line["level"]) for line in warning}
    assert [line for line in warning if line["event"] == "auth_failed" and line["level"] == "WARNING"]
    for lines in (debug, info, warning):
        assert not [line for line in lines if line["level"] in ("ERROR", "CRITICAL")]


async def test_it_log_012_全種類の応答にx_request_idが付く(logs, ds_oag_path, ds_loc_dir):
    logs.configure("INFO")
    settings = settings_for(ds_oag_path, ds_loc_dir)
    collected: dict[str, tuple[int, str]] = {}

    def record(name: str, response: httpx2.Response, status: int) -> None:
        assert response.status_code == status, name
        collected[name] = (status, response.headers["X-Request-ID"])

    async with running_app(settings) as env:
        stream = {"Accept": "text/event-stream"}
        record("200", await rpc(env.client, "tools/call", CALL_LOCATIONS["params"]), 200)
        record("401", await rpc(env.anon, "tools/list"), 401)
        record("405", await env.client.get("/mcp", headers=stream), 405)
        record("404", await env.client.get("/unknown"), 404)
        record("400", await env.client.post("/mcp", content=b"{not json", headers=MCP_HEADERS), 400)
        bad_accept = {**MCP_HEADERS, "Accept": "text/plain"}
        record("406", await env.client.post("/mcp", json=LIST_TOOLS, headers=bad_accept), 406)
        health = await env.anon.get("/health")
        record("health", health, 200)

    release = threading.Event()
    try:
        async with running_app(settings, loader=blocking_loader(settings, release), wait="none") as env:
            record("loading-health", await env.anon.get("/health"), 503)
            record("loading-mcp", await rpc(env.client, "tools/list"), 503)
    finally:
        release.set()

    ids = [request_id for _, request_id in collected.values()]
    assert all(UUID4.match(request_id) for request_id in ids)
    assert len(set(ids)) == len(ids)  # リクエストごとに異なる
    logged = {line["request_id"] for line in logs.events("http_request")}
    for name, (_, request_id) in collected.items():
        if "health" not in name:  # /health は INFO では記録しない
            assert request_id in logged, name
