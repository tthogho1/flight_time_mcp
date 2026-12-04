"""結合テスト: サーバー起動とデータ読み込み（docs/tests/integration/server-startup.md）。

対象ケース: IT-START-001〜016
"""

import asyncio
import os
import shutil
import signal
import threading
import time
from types import SimpleNamespace

import httpx2
import pytest
from botocore.exceptions import ClientError, ReadTimeoutError

import flight_time_mcp.__main__ as main_module
import flight_time_mcp.app as app_module
from flight_time_mcp.app import create_app
from flight_time_mcp.data.store import DataStore, StoreState, fetch_dicts
from flight_time_mcp.errors import DataNotReadyError
from tests.fixtures.make_integration_fixtures import (
    API_KEY,
    EXPECTED_DROPPED_ROWS,
    EXPECTED_FLIGHT_ROWS,
    LOC_AIRPORTS,
    LOC_ALIASES,
    LOC_CITIES,
)
from tests.integration.b01_helpers import read_csv
from tests.integration.helpers import (
    BASE_URL,
    TIMESTAMP,
    UUID4,
    FakeS3,
    ServerProcess,
    blocking_loader,
    free_port,
    port_is_listening,
    raw_tool,
    rpc,
    running_app,
    server_env,
    settings_for,
    wait_for,
    wait_health,
)

LOADING_BODY = {"code": "not_ready", "message": "Data is still loading"}


async def _fetch(env, sql: str) -> list[dict]:
    with env.store.cursor() as cur:
        return fetch_dicts(cur, sql)


async def _poll_until_settled(env, *, timeout: float = 10.0) -> list[int]:
    """状態が確定するまで /health をポーリングし、得られたステータスを返す（確定後の 1 回を含む）。"""
    statuses: list[int] = []
    deadline = time.monotonic() + timeout
    while env.store.snapshot().state is StoreState.LOADING:
        statuses.append((await env.anon.get("/health")).status_code)
        assert time.monotonic() < deadline, "store did not settle in time"
        await asyncio.sleep(0.05)
    statuses.append((await env.anon.get("/health")).status_code)
    return statuses


# ---------------------------------------------------------------------------
# IT-START-001〜007: 正常系
# ---------------------------------------------------------------------------


async def test_it_start_001_起動からreadyまでの正常系(ds_oag_path, ds_oag_0106_path, ds_loc_dir):
    async with running_app(settings_for(ds_oag_path, ds_loc_dir)) as env:
        response = await wait_health(env.anon)  # Authorization なし

        assert response.status_code == 200
        assert response.json() == {
            "status": "ok",
            "data_date": "2023-01-05",
            "flight_rows": EXPECTED_FLIGHT_ROWS,
            "location_rows": len(LOC_AIRPORTS),
        }
        assert UUID4.match(response.headers["X-Request-ID"])
        snapshot = env.store.snapshot()
        assert snapshot.state is StoreState.READY
        assert snapshot.flight_rows == EXPECTED_FLIGHT_ROWS

    # data_date は flights の日付列から決まる（派生データ: 2023-01-06）
    async with running_app(settings_for(ds_oag_0106_path, ds_loc_dir)) as env:
        response = await wait_health(env.anon)
        assert response.json()["data_date"] == "2023-01-06"


async def test_it_start_002_読み込み中の503と完了後の遷移(ds_oag_path, ds_loc_dir):
    settings = settings_for(ds_oag_path, ds_loc_dir)
    release = threading.Event()
    call = {
        "name": "search_locations",
        "arguments": {"query": "東京"},
    }
    try:
        async with running_app(settings, loader=blocking_loader(settings, release), wait="none") as env:
            timings = []

            started = time.perf_counter()
            health = await env.anon.get("/health")
            timings.append(time.perf_counter() - started)
            assert health.status_code == 503
            assert health.json() == {"status": "loading"}

            started = time.perf_counter()
            with_key = await rpc(env.client, "tools/call", call)
            timings.append(time.perf_counter() - started)
            assert with_key.status_code == 503
            assert with_key.json() == LOADING_BODY

            started = time.perf_counter()
            no_key = await rpc(env.anon, "tools/call", call)
            timings.append(time.perf_counter() - started)
            assert no_key.status_code == 401  # 認証が準備確認より先

            assert all(t < 1.0 for t in timings)

            release.set()
            await wait_health(env.anon)
            response, result = await raw_tool(env.client, "search_locations", {"query": "東京"})
            assert response.status_code == 200
            assert result["isError"] is False
            assert result["structuredContent"]["status"] == "ok"
            assert "TYO" in [c["code"] for c in result["structuredContent"]["candidates"]]
    finally:
        release.set()


async def test_it_start_003_除外条件の反映(ds_oag_path, ds_loc_dir):
    async with running_app(settings_for(ds_oag_path, ds_loc_dir)) as env:
        total = (await _fetch(env, "SELECT count(*) AS n FROM flights"))[0]["n"]
        assert total == EXPECTED_FLIGHT_ROWS

        numbers = {r["flight_number"] for r in await _fetch(env, "SELECT flight_number FROM flights")}
        excluded = {"JL9001", "JL9002", "JL9003", "BA9004", "JL9005", "JL9006", "CX9007"}
        assert numbers.isdisjoint(excluded)
        assert "JL43" in numbers

        jl43 = await _fetch(
            env, "SELECT origin_airport, destination_airport FROM flights WHERE flight_number = 'JL43'"
        )
        assert [(r["origin_airport"], r["destination_airport"]) for r in jl43] == [("HND", "LHR")]
        nh203 = await _fetch(
            env, "SELECT origin_airport, destination_airport FROM flights WHERE flight_number = 'NH203'"
        )
        assert {(r["origin_airport"], r["destination_airport"]) for r in nh203} == {
            ("NRT", "LHR"),
            ("NRT", "HKG"),
            ("HKG", "LHR"),
        }
        assert len(nh203) == 3

        distinct = await _fetch(
            env,
            "SELECT count(*) AS n FROM (SELECT DISTINCT carrier, flight_no, flight_suffix, origin_airport, "
            "destination_airport FROM flights)",
        )
        assert distinct[0]["n"] == EXPECTED_FLIGHT_ROWS
        loops = await _fetch(
            env, "SELECT count(*) AS n FROM flights WHERE origin_airport = destination_airport"
        )
        assert loops[0]["n"] == 0


async def test_it_start_004_型変換の整合性(ds_oag_path, ds_loc_dir):
    async with running_app(settings_for(ds_oag_path, ds_loc_dir)) as env:
        jl43 = (await _fetch(env, "SELECT * FROM flights WHERE flight_number = 'JL43'"))[0]
        assert jl43["departure_minute"] == 575
        assert jl43["arrival_minute"] == 900
        assert jl43["duration_minutes"] == 865
        assert jl43["arrival_day_offset"] == 0
        assert jl43["flight_no"] == "43"
        assert jl43["flight_number"] == "JL43"
        assert list(jl43["via_airports"]) == []
        assert list(jl43["codeshares"]) == ["BA4603", "LA8911"]

        jl5 = (await _fetch(env, "SELECT * FROM flights WHERE flight_number = 'JL5'"))[0]
        assert jl5["arrival_day_offset"] == 1
        jl4 = (await _fetch(env, "SELECT * FROM flights WHERE flight_number = 'JL4'"))[0]
        assert jl4["arrival_day_offset"] == -1

        nh203 = (
            await _fetch(
                env,
                "SELECT * FROM flights "
                "WHERE flight_number = 'NH203' AND origin_airport = 'NRT' AND destination_airport = 'LHR'",
            )
        )[0]
        assert nh203["stops"] == 1
        assert list(nh203["via_airports"]) == ["HKG"]
        assert nh203["duration_minutes"] == 960

        out_of_range = await _fetch(
            env,
            "SELECT count(*) AS n FROM flights WHERE departure_minute NOT BETWEEN 0 AND 1439 "
            "OR arrival_minute NOT BETWEEN 0 AND 1439 OR duration_minutes <= 0",
        )
        assert out_of_range[0]["n"] == 0

        stats = (
            await _fetch(
                env,
                "SELECT count(*) FILTER (WHERE origin_terminal IS NULL) AS null_terminals, "
                "count(*) FILTER (WHERE origin_terminal = '') AS empty_terminals, "
                "count(*) FILTER (WHERE flight_suffix = '') AS empty_suffix, "
                "count(*) FILTER (WHERE flight_suffix IS NULL) AS null_suffix FROM flights",
            )
        )[0]
        assert stats["null_terminals"] == EXPECTED_FLIGHT_ROWS  # 空のターミナルは NULL
        assert stats["empty_terminals"] == 0
        assert stats["empty_suffix"] == EXPECTED_FLIGHT_ROWS  # 主キーのため NULL にしない
        assert stats["null_suffix"] == 0


async def test_it_start_005_不正な行の除外と警告(logs, ds_oag_path, ds_loc_dir):
    logs.configure("INFO")
    async with running_app(settings_for(ds_oag_path, ds_loc_dir)) as env:
        dropped = logs.events("rows_dropped")
        assert dropped
        assert all(line["level"] == "WARNING" for line in dropped)
        assert dropped[0]["dropped_rows"] == EXPECTED_DROPPED_ROWS

        numbers = {r["flight_number"] for r in await _fetch(env, "SELECT flight_number FROM flights")}
        assert {"JL9101", "JL9102"}.isdisjoint(numbers)

        health = await env.anon.get("/health")
        assert health.status_code == 200
        assert health.json()["flight_rows"] == EXPECTED_FLIGHT_ROWS


async def test_it_start_006_地点マスタ読み込みと索引(ds_oag_path, ds_loc_dir):
    async with running_app(settings_for(ds_oag_path, ds_loc_dir)) as env:
        csv_counts = {
            "airports": len(read_csv(ds_loc_dir / "airports.csv")),
            "cities": len(read_csv(ds_loc_dir / "cities.csv")),
            "location_aliases": len(read_csv(ds_loc_dir / "aliases.csv")),
        }
        assert csv_counts == {
            "airports": len(LOC_AIRPORTS),
            "cities": len(LOC_CITIES),
            "location_aliases": len(LOC_ALIASES),
        }
        table_counts = {
            "airports": (await _fetch(env, "SELECT count(*) AS n FROM airports"))[0]["n"],
            "cities": (await _fetch(env, "SELECT count(*) AS n FROM cities"))[0]["n"],
            "location_aliases": (await _fetch(env, "SELECT count(*) AS n FROM location_aliases"))[0]["n"],
        }
        assert table_counts == csv_counts

        # 日本語が文字化けなく入っている
        city = (await _fetch(env, "SELECT name_ja FROM cities WHERE city_code = 'TYO'"))[0]
        assert city["name_ja"] == "東京"
        airport = (await _fetch(env, "SELECT name_ja FROM airports WHERE airport_code = 'HND'"))[0]
        assert airport["name_ja"] == "羽田空港"
        alias = await _fetch(
            env,
            "SELECT alias, source FROM location_aliases "
            "WHERE kind = 'airport' AND code = 'HND' AND alias = '羽田'",
        )
        assert [(r["alias"], r["source"]) for r in alias] == [("羽田", "manual")]

        # 索引と主キー
        indexes = {r["index_name"] for r in await _fetch(env, "SELECT index_name FROM duckdb_indexes()")}
        assert {
            "idx_airports_city_code",
            "idx_location_aliases_alias_norm",
            "idx_flights_origin_dest",
            "idx_flights_destination",
        } <= indexes
        constraints = await _fetch(
            env,
            "SELECT table_name, constraint_column_names FROM duckdb_constraints() "
            "WHERE constraint_type = 'PRIMARY KEY'",
        )
        primary_keys = {r["table_name"]: sorted(r["constraint_column_names"]) for r in constraints}
        assert primary_keys["airports"] == ["airport_code"]
        assert primary_keys["cities"] == ["city_code"]
        assert primary_keys["location_aliases"] == ["alias_norm", "code", "kind"]

        health = (await env.anon.get("/health")).json()
        assert health["location_rows"] == csv_counts["airports"]


async def test_it_start_007_地点マスタにないコードの警告(logs, ds_oag_path, ds_loc_no_hkg_dir):
    logs.configure("INFO")
    async with running_app(settings_for(ds_oag_path, ds_loc_no_hkg_dir)) as env:
        mismatch = logs.events("master_mismatch")
        assert mismatch
        assert all(line["level"] == "WARNING" for line in mismatch)
        assert sum(mismatch[0]["missing"].values()) > 0  # 件数のみ（SQL-L04）

        health = await env.anon.get("/health")
        assert health.status_code == 200
        assert env.store.snapshot().state is StoreState.READY


# ---------------------------------------------------------------------------
# IT-START-008〜012: 読み込み失敗
# ---------------------------------------------------------------------------


async def test_it_start_008_oagファイルがない場合(logs, tmp_path, ds_loc_dir):
    logs.configure("INFO")
    settings = settings_for(tmp_path / "missing.parquet", ds_loc_dir)
    async with running_app(settings, wait="settled") as env:
        assert env.store.snapshot().state is StoreState.FAILED

        health = await env.anon.get("/health")
        assert health.status_code == 503
        assert health.json() == {"status": "error"}

        response = await rpc(
            env.client, "tools/call", {"name": "search_locations", "arguments": {"query": "東京"}}
        )
        assert response.status_code == 503
        assert response.json() == LOADING_BODY

        statuses = []
        for i in range(3):
            if i:
                await asyncio.sleep(1)
            statuses.append((await env.anon.get("/health")).status_code)
        assert statuses == [503, 503, 503]
        assert env.store.snapshot().state is StoreState.FAILED

        failed = logs.events("data_load_failed")
        assert len(failed) == 1
        assert failed[0]["level"] == "CRITICAL"
        assert "stack_trace" in failed[0]


async def test_it_start_009_oagの列数不一致(logs, ds_oag_52cols_path, ds_loc_dir):
    logs.configure("INFO")
    async with running_app(settings_for(ds_oag_52cols_path, ds_loc_dir), wait="settled") as env:
        health = await env.anon.get("/health")
        assert health.status_code == 503
        assert health.json() == {"status": "error"}

        failed = logs.events("data_load_failed")
        assert len(failed) == 1
        assert failed[0]["level"] == "CRITICAL"
        text = failed[0]["message"] + failed[0].get("stack_trace", "")
        assert "53" in text
        assert "52" in text

        with pytest.raises(DataNotReadyError), env.store.cursor():
            pass


async def test_it_start_010_地点マスタcsvがない場合(logs, tmp_path, ds_oag_path, ds_loc_dir):
    logs.configure("INFO")
    broken = tmp_path / "locations_broken"
    shutil.copytree(ds_loc_dir, broken)
    (broken / "aliases.csv").unlink()

    async with running_app(settings_for(ds_oag_path, broken), wait="none") as env:
        statuses = await _poll_until_settled(env)
        assert env.store.snapshot().state is StoreState.FAILED
        assert set(statuses) == {503}  # 一度も READY（200）にならない

        health = await env.anon.get("/health")
        assert health.status_code == 503
        assert health.json() == {"status": "error"}
        response = await rpc(
            env.client, "tools/call", {"name": "search_locations", "arguments": {"query": "東京"}}
        )
        assert response.status_code == 503

        failed = logs.events("data_load_failed")
        assert len(failed) == 1
        assert failed[0]["level"] == "CRITICAL"


_S3_ERRORS = {
    "403": ClientError({"Error": {"Code": "AccessDenied", "Message": "Access Denied"}}, "GetObject"),
    "404": ClientError({"Error": {"Code": "NoSuchKey", "Message": "No such key"}}, "GetObject"),
    "timeout": ReadTimeoutError(endpoint_url="https://test-bucket.s3.amazonaws.com/oag/data.parquet"),
}


@pytest.mark.parametrize("pattern", list(_S3_ERRORS))
async def test_it_start_011_s3取得失敗(pattern, logs, monkeypatch, ds_loc_dir):
    secret = "dummy-secret-access-key-0123456789"
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIADUMMYDUMMYDUMMY")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", secret)
    fake = FakeS3(error=_S3_ERRORS[pattern]).install(monkeypatch)
    logs.configure("INFO")
    settings = settings_for("s3://test-bucket/oag/data.parquet", ds_loc_dir)

    async with running_app(settings, wait="settled") as env:
        health = await env.anon.get("/health")
        assert health.status_code == 503
        assert health.json() == {"status": "error"}

        failed = logs.events("data_load_failed")
        assert len(failed) == 1
        assert failed[0]["level"] == "CRITICAL"

        for text in (logs.text, health.text):
            assert "AKIADUMMYDUMMYDUMMY" not in text
            assert secret not in text

    # S3 クライアントの設定: 接続 5 秒・読み取り 20 秒・標準モードのリトライ（最大 3 回）
    assert [service for service, _ in fake.client_calls] == ["s3"]
    config = fake.client_calls[0][1]["config"]
    assert config.connect_timeout == 5
    assert config.read_timeout == 20
    assert config.retries == {"mode": "standard", "max_attempts": 3}
    assert fake.downloads == [("test-bucket", "oag/data.parquet")]  # GetObject 相当の 1 操作だけ


async def test_it_start_011_s3取得成功後のリクエストはs3を呼ばない(monkeypatch, ds_oag_path, ds_loc_dir):
    fake = FakeS3(source=ds_oag_path).install(monkeypatch)
    settings = settings_for("s3://test-bucket/oag/data.parquet", ds_loc_dir)
    async with running_app(settings) as env:
        assert len(fake.downloads) == 1

        _, result = await raw_tool(env.client, "search_locations", {"query": "東京"})

        assert result["isError"] is False
        assert len(fake.downloads) == 1
        assert len(fake.client_calls) == 1


async def test_it_start_012_読み込み失敗時の自プロセス終了(logs, monkeypatch, tmp_path, ds_loc_dir):
    logs.configure("INFO")
    kills: list[tuple[int, int, bool]] = []

    def record_kill(pid: int, sig: int) -> None:
        # 送信の前に data_load_failed が出力済みであること
        kills.append((pid, sig, "data_load_failed" in logs.text))

    monkeypatch.setattr(app_module, "os", SimpleNamespace(kill=record_kill, getpid=os.getpid))

    settings = settings_for(tmp_path / "missing.parquet", ds_loc_dir)
    async with running_app(settings, exit_on_load_failure=True, wait="settled") as env:
        await wait_for(lambda: len(kills) >= 1, what="SIGTERM to be sent")
        await asyncio.sleep(0.2)  # 2 回目が送られないこと

        assert kills == [(os.getpid(), signal.SIGTERM, True)]
        failed = logs.events("data_load_failed")
        assert len(failed) == 1
        assert failed[0]["level"] == "CRITICAL"
        assert env.store.snapshot().state is StoreState.FAILED


# ---------------------------------------------------------------------------
# IT-START-013〜014: 設定不正（実プロセス）
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "api_key",
    [None, "short-key-0123456789-abcdefghij"],
    ids=["unset", "31chars"],
)
def test_it_start_013_設定不正による終了(api_key, tmp_path, ds_oag_path, ds_loc_dir):
    assert api_key is None or len(api_key) == 31
    port = free_port()
    env = server_env(
        MCP_API_KEY=api_key,
        OAG_PARQUET_URI=str(ds_oag_path),
        LOCATIONS_DIR=str(ds_loc_dir),
        PORT=str(port),
    )
    with ServerProcess(env, tmp_path) as server:
        assert server.proc.wait(timeout=20) == 1

        events = [line for line in server.stdout_lines() if line.get("event") == "config_error"]
        assert len(events) == 1
        assert events[0]["level"] == "CRITICAL"
        assert not port_is_listening(port)
        if api_key is not None:
            assert api_key not in server.stdout
            assert api_key not in server.stderr


def test_it_start_013_32文字のキーは有効(tmp_path, ds_oag_path, ds_loc_dir):
    key = "exact32-0123456789-abcdefghijklm"
    assert len(key) == 32
    port = free_port()
    env = server_env(
        MCP_API_KEY=key, OAG_PARQUET_URI=str(ds_oag_path), LOCATIONS_DIR=str(ds_loc_dir), PORT=str(port)
    )
    with ServerProcess(env, tmp_path) as server:
        server.wait_ready(port)
        with httpx2.Client(base_url=f"http://127.0.0.1:{port}", timeout=5.0) as client:
            assert client.get("/health").status_code == 200
        assert server.terminate() in (0, -15)  # uvicorn は停止後に SIGTERM を再送して終了する


def test_it_start_014_不正なlog_level(tmp_path, ds_oag_path, ds_loc_dir):
    env = server_env(
        MCP_API_KEY=API_KEY,
        OAG_PARQUET_URI=str(ds_oag_path),
        LOCATIONS_DIR=str(ds_loc_dir),
        PORT=str(free_port()),
        LOG_LEVEL="VERBOSE",
    )
    with ServerProcess(env, tmp_path) as server:
        assert server.proc.wait(timeout=20) == 1

        events = [line for line in server.stdout_lines() if line.get("event") == "config_error"]
        assert len(events) == 1
        assert any("log_level" in str(problem).lower() for problem in events[0]["problems"])
        assert "Traceback" not in server.stderr


# ---------------------------------------------------------------------------
# IT-START-015〜016
# ---------------------------------------------------------------------------


async def test_it_start_015_読み込み中のシャットダウン(ds_oag_path, ds_loc_dir):
    settings = settings_for(ds_oag_path, ds_loc_dir)
    release = threading.Event()
    app = create_app(
        settings,
        store=DataStore(),
        loader=blocking_loader(settings, release),
        exit_on_load_failure=False,
    )
    lifespan = app.router.lifespan_context(app)
    await lifespan.__aenter__()
    try:
        async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url=BASE_URL) as client:
            assert (await client.get("/health")).status_code == 503

        started = time.perf_counter()
        await lifespan.__aexit__(None, None, None)  # 例外が出ないこと
        elapsed = time.perf_counter() - started
    finally:
        release.set()  # 後始末: スレッドを解放する

    assert elapsed < 2.0


async def test_it_start_016_起動ログの内容(logs, monkeypatch, ds_oag_path, ds_loc_dir):
    monkeypatch.setenv("MCP_API_KEY", API_KEY)
    monkeypatch.setenv("OAG_PARQUET_URI", str(ds_oag_path))
    monkeypatch.setenv("LOCATIONS_DIR", str(ds_loc_dir))
    monkeypatch.setenv("LOG_LEVEL", "INFO")
    monkeypatch.setenv("PORT", "8123")
    captured = {}

    def fake_run(app, **kwargs):
        captured["app"] = app
        captured["kwargs"] = kwargs

    monkeypatch.setattr(main_module.uvicorn, "run", fake_run)

    # 実際の起動処理（main）を通す。uvicorn だけ差し替え、取得したアプリを ASGI で動かす
    with logs.redirect():
        assert main_module.main() == 0
    app = captured["app"]
    assert captured["kwargs"]["access_log"] is False

    transport = httpx2.ASGITransport(app=app)
    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(transport=transport, base_url=BASE_URL) as client,
    ):
        await wait_health(client)

    lines = logs.lines()  # すべての行が 1 行 1 JSON
    for line in lines:
        assert {"timestamp", "level", "event", "message"} <= set(line)
        assert TIMESTAMP.match(line["timestamp"])
        assert line["request_id"] is None  # 起動時のログ

    startup = [line for line in lines if line["event"] == "startup"]
    assert len(startup) == 1
    assert startup[0]["level"] == "INFO"
    assert startup[0]["settings"]["port"] == 8123
    assert startup[0]["settings"]["log_level"] == "INFO"
    assert startup[0]["settings"]["oag_parquet_uri"] == str(ds_oag_path)

    loaded = logs.events("data_loaded")
    assert len(loaded) == 1
    assert loaded[0]["level"] == "INFO"
    assert loaded[0]["flight_rows"] == EXPECTED_FLIGHT_ROWS
    assert loaded[0]["location_rows"] == len(LOC_AIRPORTS)
    assert isinstance(loaded[0]["elapsed_ms"], int)

    assert API_KEY not in logs.text
