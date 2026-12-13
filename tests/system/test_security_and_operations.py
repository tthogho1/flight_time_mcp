"""総合テスト: 認証・起動・ログ・性能（docs/tests/system/security-and-operations.md）。

対象ケース: ST-OPS-001〜016, 019, 021（要件 5-1-3 / 5-2-1 / 5-2-2 / 5-3-1 / 5-3-3 / 3-3 / 4-0）。
ST-OPS-017 / 018 / 020 は manual のため対象外。
実データのサーバーは python -m flight_time_mcp のサブプロセスで共有する（conftest.py の real_server）。
ST-OPS-019 は実データ不要（マーカーなし）。実行: pytest -m aws tests/system
"""

import asyncio
import base64
import http.client
import json
import re
import time

import httpx2
import pytest

from tests.integration.helpers import (
    TIMESTAMP,
    ServerProcess,
    free_port,
    port_is_listening,
    raw_tool,
    rpc,
    server_env,
    wait_health,
)
from tests.system.helpers import (
    DATA_DATE,
    FLIGHT_ROWS,
    flight_numbers,
    mcp_session,
    start_real_server,
    wait_until,
)

aws = pytest.mark.aws

TOOLS = {"search_flights", "get_flight_time", "search_locations", "find_connections"}
TOKYO_LHR_CALL = {"name": "search_flights", "arguments": {"origin": "東京", "destination": "LHR"}}


async def _health(server) -> dict:
    async with server.http(authorized=False) as anon:
        response = await anon.get("/health")
    assert response.status_code == 200
    return response.json()


async def _wait_for_log_count(server, event: str, count: int) -> list[dict]:
    await wait_until(lambda: len(server.events(event)) >= count, what=f"{count} {event} log lines")
    return server.events(event)


async def _tool_call_line(server, request_id: str) -> dict:
    """request_id が一致する tool_call のログ 1 行を（出力されるまで待って）返す。"""

    def lines() -> list[dict]:
        return [x for x in server.events("tool_call") if x["request_id"] == request_id]

    await wait_until(lambda: len(lines()) >= 1, what=f"tool_call log for {request_id}")
    (line,) = lines()
    return line


# ---------------------------------------------------------------------------
# 起動・ヘルスチェック（5-1-3, 5-2-2）
# ---------------------------------------------------------------------------


@aws
async def test_st_ops_001_起動後にhealthが200とデータ件数を返す(real_server):
    """5-1-3。受け入れ条件: /health が 200 と flight_rows: 46444（認証なしで取得できる）。"""
    async with real_server.http(authorized=False) as anon:
        response = await anon.get("/health")

    assert response.status_code == 200
    body = response.json()
    assert body["flight_rows"] == FLIGHT_ROWS
    assert body["data_date"] == DATA_DATE


@aws
async def test_st_ops_002_起動からリクエスト受付まで60秒以内(real_server):
    """5-2-2 起動。起動から /health が 200 になるまで 60 秒以内（real_server の起動で計測）。"""
    assert real_server.startup_seconds <= 60.0
    async with mcp_session(real_server) as c:
        sc = await c.ok("search_flights", origin="東京", destination="LHR")

    assert set(flight_numbers(sc)) == {"JL41", "JL43"}


@aws
async def test_st_ops_003_読み込み中はhealthとmcpが503(tmp_path):
    """5-1-3。読み込み中の 503 を捉えられなかった場合は、サーバーを起動し直して 1 回だけ再試行する。"""
    for attempt in range(2):
        directory = tmp_path / f"attempt{attempt}"
        directory.mkdir()
        server, _ = start_real_server(directory)
        with server.process:
            caught = await _catch_loading_then_ready(server)
        if caught:
            return
    pytest.fail("could not observe the loading state (503) in 2 attempts")


async def _catch_loading_then_ready(server) -> bool:
    """読み込み中に /health と /mcp の 503 を捉え、完了後の 200 を確認できたら True。"""
    deadline = time.monotonic() + 120.0
    loading_health = loading_mcp = False
    async with server.http(authorized=True, timeout=5.0) as client, server.http(authorized=False) as anon:
        while time.monotonic() < deadline:
            assert server.process.proc.poll() is None, server.process.stderr
            try:
                health = await anon.get("/health")
                if health.status_code == 200:
                    break
                assert health.status_code == 503
                assert health.json() == {"status": "loading"}
                loading_health = True
                mcp = await rpc(client, "tools/call", TOKYO_LHR_CALL)
            except httpx2.HTTPError:
                await asyncio.sleep(0.02)  # まだ待ち受けが始まっていない
                continue
            if mcp.status_code == 503:
                loading_mcp = True
                break
            await asyncio.sleep(0.02)
        if not (loading_health and loading_mcp):
            return False

        await wait_health(anon, 200, timeout=120.0)
        _, result = await raw_tool(client, "search_flights", TOKYO_LHR_CALL["arguments"])
        assert result["isError"] is False
        assert result["structuredContent"]["status"] == "ok"
    return True


# ---------------------------------------------------------------------------
# 認証（5-3-1, 5-3-3）
# ---------------------------------------------------------------------------


@aws
async def test_st_ops_004_APIキーがないと401_ツールは実行されない(real_server):
    """5-3-1, 5-3-3。"""
    tool_calls_before = len(real_server.events("tool_call"))
    auth_failed_before = len(real_server.events("auth_failed"))
    async with real_server.http(authorized=False) as anon:
        call = await rpc(anon, "tools/call", TOKYO_LHR_CALL)
        listing = await rpc(anon, "tools/list", {})

    assert call.status_code == 401
    assert listing.status_code == 401
    for response in (call, listing):
        assert "JL41" not in response.text
        assert "flights" not in response.text
    await _wait_for_log_count(real_server, "auth_failed", auth_failed_before + 2)
    assert len(real_server.events("tool_call")) == tool_calls_before


@aws
async def test_st_ops_005_誤ったAPIキーは401(real_server):
    """5-3-1。

    正しいキーの前後の空白は HTTP の仕様上、ヘッダー値として取り除かれるため、
    「Bearer と鍵の間に余分な空白を入れる」形で確かめる。
    """
    key = real_server.api_key
    wrong_values = {
        "one_char_diff": f"Bearer {real_server.wrong_key}",
        "unrelated_long_key": "Bearer " + "x" * 64,
        "extra_suffix": f"Bearer {key}x",
        "extra_prefix": f"Bearer x{key}",
        "trailing_token": f"Bearer {key} extra",
        "space_inside": f"Bearer {key[:10]} {key[10:]}",
        "extra_space_before_key": f"Bearer  {key}",
    }
    async with real_server.http(authorized=False) as anon:
        for name, value in wrong_values.items():
            response = await rpc(anon, "tools/call", TOKYO_LHR_CALL, headers={"Authorization": value})
            assert response.status_code == 401, name
            assert "JL41" not in response.text, name


@aws
async def test_st_ops_006_Bearer形式でない_空のキーは401(real_server):
    """5-3-1。"""
    key = real_server.api_key
    basic = base64.b64encode(f"user:{key}".encode()).decode()
    variants = {
        "basic_scheme": {"Authorization": f"Basic {basic}"},
        "basic_with_raw_key": {"Authorization": f"Basic {key}"},
        "bearer_without_key": {"Authorization": "Bearer"},
        "other_header_name": {"X-API-Key": key},
        "other_header_name_2": {"X-Authorization": f"Bearer {key}"},
        "key_only": {"Authorization": key},
    }
    async with real_server.http(authorized=False) as anon:
        for name, headers in variants.items():
            response = await rpc(anon, "tools/call", TOKYO_LHR_CALL, headers=headers)
            assert response.status_code == 401, name
            assert "JL41" not in response.text, name

    # httpx2 は末尾空白の "Bearer " を送信拒否するため、生の HTTP で送る
    status, body = await asyncio.to_thread(_raw_post_mcp, real_server.port, "Bearer ")
    assert status == 401, "bearer_empty_key"
    assert "JL41" not in body, "bearer_empty_key"


def _raw_post_mcp(port: int, authorization: str) -> tuple[int, str]:
    """http.client で POST /mcp（TOKYO_LHR_CALL）を Authorization 指定で送り、(状態, 本文) を返す。"""
    payload = json.dumps(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": TOKYO_LHR_CALL}
    ).encode()
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    try:
        connection.putrequest("POST", "/mcp")
        connection.putheader("Content-Type", "application/json")
        connection.putheader("Accept", "application/json, text/event-stream")
        connection.putheader("Authorization", authorization)
        connection.putheader("Content-Length", str(len(payload)))
        connection.endheaders(payload)
        response = connection.getresponse()
        return response.status, response.read().decode("utf-8", errors="replace")
    finally:
        connection.close()


@aws
async def test_st_ops_007_正しいAPIキーなら4つのツールすべてが使える(real_server):
    """5-3-1。結果の内容は ST-ROUTE-001 / 018、ST-LOC-001、ST-CONN-001 と同じ。"""
    calls = {
        "search_flights": {"origin": "東京", "destination": "LHR"},
        "get_flight_time": {"origin": "TYO", "destination": "Seoul"},
        "search_locations": {"query": "東京"},
        "find_connections": {"origin": "東京", "destination": "リスボン"},
    }
    async with mcp_session(real_server) as c:
        results = {name: await c.call(name, **arguments) for name, arguments in calls.items()}

    for name, result in results.items():
        assert not result.is_error, name
        assert result.sc is not None, name
        assert json.loads(result.text) == result.sc, name  # content にも同じ内容の JSON テキスト
    assert set(flight_numbers(results["search_flights"].sc)) == {"JL41", "JL43"}
    flight_time = results["get_flight_time"].sc
    assert flight_time["nonstop_flight_count"] == 13
    assert (flight_time["min_duration_minutes"], flight_time["max_duration_minutes"]) == (140, 185)
    assert results["search_locations"].sc["candidates"][0]["code"] == "TYO"
    connections = results["find_connections"].sc
    assert connections["total_count"] == 9
    assert connections["routes"][0]["total_duration_minutes"] == 1120


@aws
async def test_st_ops_008_healthは認証なしで見られ_機密を含まない(real_server):
    """5-1-3, 5-3-1。"""
    async with real_server.http(authorized=False) as anon:
        response = await anon.get("/health")

    assert response.status_code == 200
    assert real_server.api_key not in response.text
    assert "Bearer" not in response.text
    assert set(response.json()) == {"status", "data_date", "flight_rows", "location_rows"}


@aws
async def test_st_ops_009_ツール一覧と説明文(real_server):
    """3-3, F-01, F-02, F-03, O-01。"""
    async with mcp_session(real_server) as c:
        tools = {t.name: t for t in await c.list_tools()}

    assert set(tools) == TOOLS
    for name, tool in tools.items():
        description = tool.description
        ascii_ratio = sum(ch.isascii() for ch in description) / len(description)
        assert ascii_ratio > 0.9, f"{name}: description is not English"
        assert "2023-01-05" in description, name
        assert "single-day" in description, name
        assert "cannot be specified" in description, name
        assert tool.output_schema is not None, name
    for name in ("search_flights", "get_flight_time", "find_connections"):
        description = tools[name].description
        assert "IATA" in description, name
        assert "English or Japanese" in description, name
    for name in ("search_flights", "get_flight_time"):
        assert "find_connections" in tools[name].description, name
    assert "English or Japanese" in tools["search_locations"].description
    schema = tools["search_flights"].input_schema
    assert set(schema["required"]) == {"origin", "destination"}
    assert set(schema["properties"]) >= {"origin", "destination", "include_stops", "carrier", "limit"}


# ---------------------------------------------------------------------------
# ログ（5-3-3）
# ---------------------------------------------------------------------------


@aws
async def test_st_ops_010_ツール呼び出しのJSONログ(real_server):
    """5-3-3。

    手順 3 の「最大件数 0」は MCP の入力検証（ツール関数の手前）で弾かれるため tool_call ログは出ない
    （isError と、http_request の記録だけを確かめる）。ツールまで届く入力エラー（空白だけの出発地）で
    tool_call の status=invalid_argument と detail を確かめる。
    """
    async with real_server.http() as client:
        ok_response, ok_result = await raw_tool(client, "search_flights", TOKYO_LHR_CALL["arguments"])
        missing_response, _ = await raw_tool(
            client, "search_flights", {"origin": "zzzzqqq", "destination": "LHR"}
        )
        zero_response, zero_result = await raw_tool(
            client, "search_flights", {"origin": "東京", "destination": "LHR", "limit": 0}
        )
        blank_response, blank_result = await raw_tool(
            client, "search_flights", {"origin": "   ", "destination": "LHR"}
        )

        ok_line = await _tool_call_line(real_server, ok_response.headers["X-Request-ID"])
        missing_line = await _tool_call_line(real_server, missing_response.headers["X-Request-ID"])
        blank_line = await _tool_call_line(real_server, blank_response.headers["X-Request-ID"])
        await wait_until(
            lambda: any(
                x["request_id"] == zero_response.headers["X-Request-ID"]
                for x in real_server.events("http_request")
            ),
            what="http_request log for the limit=0 call",
        )

    # すべての行が 1 つの JSON として解析できる（stdout は JSON Lines だけ）
    for raw in real_server.process.stdout.splitlines():
        if raw.strip():
            json.loads(raw)
    assert ok_result["isError"] is False
    assert TIMESTAMP.match(ok_line["timestamp"])
    assert ok_line["level"] == "INFO"
    assert ok_line["event"] == "tool_call"
    assert ok_line["tool"] == "search_flights"
    assert ok_line["arguments"]["origin"] == "東京"
    assert ok_line["arguments"]["destination"] == "LHR"
    assert ok_line["status"] == "ok"
    assert ok_line["result_count"] == 2
    assert isinstance(ok_line["duration_ms"], int)
    assert ok_line["duration_ms"] >= 0
    assert missing_line["status"] == "location_not_found"
    assert zero_result["isError"] is True
    assert blank_result["isError"] is True
    assert blank_line["status"] == "invalid_argument"
    assert '"origin" must not be empty.' in blank_line["detail"]


@aws
async def test_st_ops_011_すべてのログにrequest_idが付く(real_server):
    """5-3-3。起動時のログなどリクエストに紐づかないログは request_id が null。"""
    async with real_server.http() as client, real_server.http(authorized=False) as anon:
        call, _ = await raw_tool(client, "search_flights", TOKYO_LHR_CALL["arguments"])
        denied = await rpc(anon, "tools/call", TOKYO_LHR_CALL)
        health = await anon.get("/health")
        invalid, _ = await raw_tool(
            client, "search_flights", {"origin": "東京", "destination": "LHR", "limit": 0}
        )
        ids = {
            "call": call.headers["X-Request-ID"],
            "denied": denied.headers["X-Request-ID"],
            "health": health.headers["X-Request-ID"],
            "invalid": invalid.headers["X-Request-ID"],
        }

    def events_of(request_id: str) -> set[str]:
        return {x["event"] for x in real_server.log_lines() if x["request_id"] == request_id}

    await wait_until(lambda: {"http_request", "tool_call"} <= events_of(ids["call"]), what="call logs")
    await wait_until(lambda: {"http_request", "auth_failed"} <= events_of(ids["denied"]), what="denied logs")
    await wait_until(lambda: "http_request" in events_of(ids["invalid"]), what="invalid logs")

    assert len(set(ids.values())) == 4  # 別々の呼び出しの request_id は互いに異なる
    request_events = {"http_request", "tool_call", "auth_failed", "tool_error"}
    lines = real_server.log_lines()
    assert all(x["request_id"] for x in lines if x["event"] in request_events)
    assert all("request_id" in x for x in lines)  # 起動時のログは null（項目は存在する）
    assert any(x["request_id"] is None for x in lines)


@aws
async def test_st_ops_012_APIキーがログに出ない(real_server):
    """5-3-3。成功・誤ったキー・キーなし・形式違い・入力エラーのいずれでも出ない。"""
    key = real_server.api_key
    wrong = real_server.wrong_key
    async with mcp_session(real_server) as c:
        await c.call("search_flights", origin="東京", destination="LHR")
        await c.call("get_flight_time", origin="TYO", destination="Seoul")
        await c.call("search_locations", query="東京")
        await c.call("find_connections", origin="東京", destination="リスボン")
        await c.call("search_flights", origin="東京", destination="LHR", limit=0)
    failed_before = len(real_server.events("auth_failed"))
    basic = base64.b64encode(f"user:{key}".encode()).decode()
    async with real_server.http(authorized=False) as anon:
        for headers in (
            {"Authorization": f"Bearer {wrong}"},
            {},
            {"Authorization": f"Basic {basic}"},
            {"X-API-Key": key},
        ):
            response = await rpc(anon, "tools/call", TOKYO_LHR_CALL, headers=headers)
            assert response.status_code == 401
    await _wait_for_log_count(real_server, "auth_failed", failed_before + 4)

    stdout = real_server.process.stdout
    stderr = real_server.process.stderr
    for secret in (key, wrong, basic, f"Bearer {key}", f"Bearer {wrong}", "Bearer "):
        assert secret not in stdout, secret
        assert secret not in stderr, secret
    for line in real_server.events("auth_failed"):
        assert key not in json.dumps(line)


# ---------------------------------------------------------------------------
# 性能（5-2-2）
# ---------------------------------------------------------------------------


async def _measure(server, calls, *, limit_seconds: float, limit_ms: int, repeat: int = 5) -> None:
    """各呼び出しをウォームアップ後に repeat 回ずつ行い、往復時間とログの duration_ms を確かめる。"""
    async with mcp_session(server) as c:
        for tool, arguments in calls:
            await c.call(tool, **arguments)  # ウォームアップ
        before = len(server.events("tool_call"))
        elapsed: list[tuple[str, dict, float]] = []
        for tool, arguments in calls:
            for _ in range(repeat):
                started = time.perf_counter()
                result = await c.call(tool, **arguments)
                elapsed.append((tool, arguments, time.perf_counter() - started))
                assert not result.is_error, (tool, arguments, result.text)

    for tool, arguments, seconds in elapsed:
        assert seconds <= limit_seconds, (tool, arguments, seconds)
    expected = len(calls) * repeat
    await _wait_for_log_count(server, "tool_call", before + expected)
    for line in server.events("tool_call")[before : before + expected]:
        assert line["duration_ms"] <= limit_ms, line
        assert line["slow"] is False, line


@aws
async def test_st_ops_013_検索系ツールが1秒以内に返る(real_server):
    """5-2-2。F-01 / F-02 / F-03 は 1 秒以内（サーバー処理時間とクライアントの往復時間の両方）。"""
    calls = [
        ("search_flights", {"origin": "TYO", "destination": "Seoul", "limit": 200}),
        ("search_flights", {"origin": "東京", "destination": "LHR"}),
        ("get_flight_time", {"origin": "TYO", "destination": "Seoul"}),
        ("search_locations", {"query": "東京"}),
        ("search_locations", {"query": "San", "limit": 50}),
    ]
    await _measure(real_server, calls, limit_seconds=1.0, limit_ms=1000)


@aws
async def test_st_ops_014_乗り継ぎ探索が3秒以内に返る(real_server):
    """5-2-2。O-01 は 3 秒以内（サーバー処理時間とクライアントの往復時間の両方）。"""
    calls = [
        ("find_connections", {"origin": "東京", "destination": "リスボン"}),
        (
            "find_connections",
            {
                "origin": "東京",
                "destination": "リスボン",
                "min_connection_minutes": 0,
                "max_connection_minutes": 1440,
                "limit": 50,
            },
        ),
        ("find_connections", {"origin": "東京", "destination": "サンパウロ"}),
    ]
    await _measure(real_server, calls, limit_seconds=3.0, limit_ms=3000)


# ---------------------------------------------------------------------------
# 入力検証・同時接続（5-3-3, 5-2-1, 4-0）
# ---------------------------------------------------------------------------


@aws
async def test_st_ops_015_SQLを壊す入力でもデータが壊れず通常動作する(real_server):
    """5-3-3。"""
    injections = ["'; DROP TABLE flights; --", "' OR '1'='1"]
    async with mcp_session(real_server) as c:
        first = await c.call("search_flights", origin=injections[0], destination="LHR")
        second = await c.call("search_flights", origin=injections[1], destination=injections[1])
        locations = {
            query: await c.call("search_locations", query=query, limit=50)
            for query in ("%", "_", "'; DELETE FROM airports; --")
        }
        carrier = await c.error("search_flights", origin="東京", destination="LHR", carrier="JL' OR '1'='1")
        after = await c.ok("search_flights", origin="東京", destination="LHR")

    for result in (first, second):
        assert not result.is_error
        assert result.sc["status"] in ("location_not_found", "ambiguous_location")
        assert result.sc["flights"] == []
        assert result.sc["total_count"] == 0
    for query, result in locations.items():
        assert not result.is_error, query
        assert result.sc["status"] == "ok", query
        if query in ("%", "_"):
            # 「何にでも一致」として扱われない: 候補があれば、名前かコードにその文字を含む
            for candidate in result.sc["candidates"]:
                haystack = f"{candidate['code']} {candidate['name_en'] or ''} {candidate['name_ja'] or ''}"
                assert query in haystack, (query, candidate)
        else:
            assert result.sc["candidates"] == [], query
    assert "carrier" in carrier
    assert set(flight_numbers(after)) == {"JL41", "JL43"}
    assert (await _health(real_server))["flight_rows"] == FLIGHT_ROWS


@aws
async def test_st_ops_016_同時接続_繰り返し呼び出しでも結果が変わらない(real_server):
    """5-2-1, 4-0 保存データ（読み取り専用）。"""
    calls = [
        ("search_flights", {"origin": "東京", "destination": "LHR"}),
        ("get_flight_time", {"origin": "TYO", "destination": "Seoul"}),
        ("search_locations", {"query": "東京"}),
        ("find_connections", {"origin": "東京", "destination": "リスボン"}),
        ("search_locations", {"query": "羽田"}),
    ]

    async def call_once(tool: str, arguments: dict) -> dict:
        async with mcp_session(real_server) as c:
            return await c.ok(tool, **arguments)

    health_before = await _health(real_server)
    async with mcp_session(real_server) as c:
        baseline = [await c.ok(tool, **arguments) for tool, arguments in calls]

    # 手順 1: 5 つの接続から同時に呼ぶ
    concurrent = await asyncio.gather(*(call_once(tool, arguments) for tool, arguments in calls))
    assert list(concurrent) == baseline
    # 手順 2: 同じ呼び出しを 20 回繰り返す
    async with mcp_session(real_server) as c:
        for _ in range(20):
            for (tool, arguments), expected in zip(calls, baseline, strict=True):
                assert await c.ok(tool, **arguments) == expected, tool
    # 手順 3: 件数が変わらない
    health_after = await _health(real_server)
    assert health_after == health_before
    assert health_after["flight_rows"] == FLIGHT_ROWS


# ---------------------------------------------------------------------------
# 起動時の設定確認（5-3-1）
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "api_key",
    [None, "short-key-0123456789-abcdefghij"],
    ids=["unset", "31chars"],
)
def test_st_ops_019_APIキーが短い_未設定だと起動しない(api_key, tmp_path, small_oag_path, small_loc_dir):
    """5-3-1。設定の誤り（config_error）を出して、データの読み込みを始める前に終了する。"""
    assert api_key is None or len(api_key) == 31
    port = free_port()
    env = server_env(
        MCP_API_KEY=api_key,
        OAG_PARQUET_URI=str(small_oag_path),
        LOCATIONS_DIR=str(small_loc_dir),
        PORT=str(port),
    )
    with ServerProcess(env, tmp_path) as server:
        assert server.proc.wait(timeout=30) != 0

        lines = server.stdout_lines()
        errors = [x for x in lines if x.get("event") == "config_error"]
        assert len(errors) == 1
        assert any("mcp_api_key" in str(problem).lower() for problem in errors[0]["problems"])
        assert not [x for x in lines if x.get("event") in ("startup", "data_loaded")]
        assert not port_is_listening(port)
        if api_key is not None:
            assert api_key not in server.stdout
            assert api_key not in server.stderr


def test_st_ops_019_32文字のキーは設定確認を通る(tmp_path, small_oag_path, small_loc_dir):
    """5-3-1。AWS の認証情報なしで、小さなデータの読み込みまで進めて確かめる。"""
    key = "exact32-0123456789-abcdefghijklm"
    assert len(key) == 32
    port = free_port()
    env = server_env(
        MCP_API_KEY=key,
        OAG_PARQUET_URI=str(small_oag_path),
        LOCATIONS_DIR=str(small_loc_dir),
        PORT=str(port),
    )
    with ServerProcess(env, tmp_path) as server:
        server.wait_ready(port, timeout=30.0)
        events = {x.get("event") for x in server.stdout_lines()}
        assert {"startup", "data_loaded"} <= events
        assert "config_error" not in events
        assert server.terminate() in (0, -15)
        assert key not in server.stdout
        assert key not in server.stderr


# ---------------------------------------------------------------------------
# /mcp への GET（5-3-1）
# ---------------------------------------------------------------------------


@aws
async def test_st_ops_021_mcpへのGETは405(real_server):
    """5-3-1。キーなしなら認証が先に確認されて 401。"""
    async with real_server.http(authorized=True, timeout=10.0) as client:
        authorized = await client.get("/mcp")
    async with real_server.http(authorized=False, timeout=10.0) as anon:
        anonymous = await anon.get("/mcp")

    assert authorized.status_code == 405
    assert "POST" in authorized.headers["Allow"]
    assert anonymous.status_code == 401
    assert "JL41" not in anonymous.text
    assert not re.search(r"candidates|flights", anonymous.text)


# ---------------------------------------------------------------------------
# データの場所の必須化（4-0 データ, 5-1-3）
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("uri", [None, ""], ids=["unset", "empty"])
def test_st_ops_022_データの場所を設定しないと起動せず設定エラーが記録される(uri, tmp_path, small_loc_dir):
    """4-0 / 5-1-3。OAG_PARQUET_URI 未設定・空のどちらでも、読み込みを始めずコード 1 で終了する。"""
    key = "ops022-0123456789-abcdefghijklmnop"
    assert len(key) >= 32
    port = free_port()
    env = server_env(
        MCP_API_KEY=key,
        OAG_PARQUET_URI=uri,
        LOCATIONS_DIR=str(small_loc_dir),
        PORT=str(port),
    )
    with ServerProcess(env, tmp_path) as server:
        # 手順 2: 最大 10 秒で終了する（異常終了コード 1）
        assert server.proc.wait(timeout=10) == 1

        # 手順 3: ログを確認する
        lines = server.stdout_lines()
        errors = [x for x in lines if x.get("event") == "config_error"]
        assert len(errors) == 1
        assert errors[0]["level"] == "CRITICAL"
        fields = [str(problem.get("field", "")).lower() for problem in errors[0]["problems"]]
        assert any("oag_parquet_uri" in f for f in fields)
        assert not any("mcp_api_key" in f for f in fields)
        assert not [x for x in lines if x.get("event") in ("startup", "data_loaded")]
        assert not port_is_listening(port)
        assert key not in server.stdout
        assert key not in server.stderr
