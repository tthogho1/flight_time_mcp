# 単体テスト仕様書: server-tool-runtime（ToolRuntime / ツール定義）

| 項目 | 内容 |
|---|---|
| 作成日 | 2026-12-02 |
| 入力資料 | `docs/specs/detailed-design.md` 0.3（1-2 ツール関数での例外の扱い、2-3、2-4 共通化、2-5 `ToolRuntime.call` / MCP サーバーの組み立て / ツール関数の定義例、3-3 ログ設計、5-1 定数、5-2 ログイベント、5-3 MSG-E003 / E999） |
| 対象 | `server.py` の `ToolRuntime.call`・`ToolRuntime._log`・`SLOW_THRESHOLD_MS`・ツール名定数・`DESCRIPTIONS`・`build_mcp`（ツールの登録と入力スキーマ）、`models.py` の `ResultBase.result_count()`（各結果モデルでの上書き） |
| 実行手段 | すべて pytest（`tests/unit/test_server_runtime.py`、`test_server_tools.py`。非同期関数は `anyio` / `pytest-asyncio` のいずれかで実行する） |

## 1. テスト方針

- `ToolRuntime.call` は、サービスの呼び出し（別スレッド実行）、計測、ログ、例外の変換の共通処理。サービス（`FlightService` など）は**スタブ関数**（結果モデルを返す・例外を送出する普通の関数）に差し替え、`ToolRuntime` の責務だけを確認する。DuckDB・`LocationResolver` は使わない。
- ログは `caplog`（ロガー `flight_time_mcp.server`）で、レベル・`event`・追加項目（`tool`・`arguments`・`status`・`result_count`・`duration_ms`・`slow`）を確認する。
- 処理時間の判定（`slow`）は実時間に依存させない。`time.perf_counter` を `flight_time_mcp.server` 内でパッチし、開始・終了の値を固定して `duration_ms` を作る（冪等性の確保）。
- スレッド実行の確認は、スタブ関数の中で `threading.get_ident()` を記録し、イベントループのスレッドと異なることで確認する。リクエスト ID（`request_id_var`）が別スレッドへ引き継がれること（設計 1-2）も確認する。
- `build_mcp` はツールの登録と入力スキーマ（`Field` の範囲・パターン・既定値）を確認する。ツールの実行は `ToolRuntime` をモック（`call` を `AsyncMock` にしたもの）に差し替えて、「`runtime.call` が正しいツール名・引数辞書・サービスメソッドで呼ばれること」だけを確認する。MCP の HTTP・JSON-RPC・認証は結合テストの範囲。
- 各ケースの「例外」は、`ToolError`（`mcp.server.mcpserver.exceptions`）に変換されることを確認する（MCP SDK が `isError: true` にする）。

## 2. テストデータ方針

- テスト内で作る最小の結果モデルだけを使う。DB・ファイルは使わない。

| ヘルパー | 内容 |
|---|---|
| `make_flight()` | `Flight` の必須項目をすべて埋めた最小のもの（`JL43` など） |
| `loc(input)` | `ResolvedLocation(input=input)` |
| `search_result(n, total)` | `SearchFlightsResult(status=OK, data_date=date(2023,1,5), origin=loc("TYO"), destination=loc("LON"), total_count=total, flights=[make_flight()]*n)` |
| `time_result(n)` | `FlightTimeResult(..., nonstop_flight_count=n)` |
| `locations_result(n)` | `SearchLocationsResult(status=OK, data_date=date(2023,1,5), candidates=[LocationCandidate…]*n)` |
| `connections_result(n, total)` | `FindConnectionsResult(..., total_count=total, routes=[Route…]*n)` |

- スタブ関数 `stub(**kwargs)` は、受け取ったキーワード引数・スレッド ID・`request_id_var` の値を記録して結果モデルを返す。
- 引数辞書の例（`args`）: `{"origin": "東京", "destination": "LHR", "include_stops": False, "carrier": None, "limit": 50}`（設計 3-3 のログ例と同じ）。
- 期待するメッセージは `messages.py`（設計 5-3）の文言。

## 3. テストケース一覧

### 3-1. ToolRuntime.call（正常系）

## UT-RT-001 成功時は結果をそのまま返し、引数を展開して渡す

- **ID**: UT-RT-001
- **観点**: 正常値
- **実行手段**: pytest
- **理由**: -

### 概要

`call(tool, args, fn)` が `fn(**args)` を呼び、結果の結果モデルをそのまま返すことを確認する（設計 2-5）。

### 前提条件

- `ToolRuntime(store, resolver, flight_service, connection_service)`（すべて `Mock`）
- `stub` が `search_result(2, 5)` を返す

### 入力

- `await runtime.call("search_flights", {"origin": "東京", "destination": "LHR", "include_stops": False, "carrier": None, "limit": 50}, stub)`

### 期待結果

- 戻り値が `stub` の返した結果と同一のオブジェクトであること
- `stub` が `origin="東京"`、`destination="LHR"`、`include_stops=False`、`carrier=None`、`limit=50` のキーワード引数で 1 回だけ呼ばれること

## UT-RT-002 サービスはイベントループとは別のスレッドで実行される

- **ID**: UT-RT-002
- **観点**: 非同期処理
- **実行手段**: pytest
- **理由**: -

### 概要

DuckDB の処理をイベントループのスレッドで実行しない（設計 3-4 禁止事項 6）ため、`fn` が別スレッドで実行されることを確認する。

### 前提条件

- `stub` が `threading.get_ident()` を記録する

### 入力

- `await runtime.call("search_flights", args, stub)`（呼び出し元のスレッド ID を `loop_thread` に記録しておく）

### 期待結果

- `stub` の記録したスレッド ID が `loop_thread` と異なること

## UT-RT-003 request_id が別スレッドへ引き継がれる

- **ID**: UT-RT-003
- **観点**: 非同期処理
- **実行手段**: pytest
- **理由**: -

### 概要

リクエスト ID の `ContextVar` が、スレッド実行先でも読めること（サービス層のログにも同じ ID が付く、設計 3-3）を確認する。

### 前提条件

- `request_id_var.set("req-123")` した状態で呼ぶ。`stub` が `request_id_var.get()` を記録する

### 入力

- `await runtime.call("search_flights", args, stub)`

### 期待結果

- `stub` の記録した値が `"req-123"` であること
- テスト終了時に `request_id_var` を元に戻していること（他のテストに影響しない）

## UT-RT-004 成功時のログ tool_call

- **ID**: UT-RT-004
- **観点**: ログの正確性
- **実行手段**: pytest
- **理由**: -

### 概要

成功時に INFO の `tool_call` が 1 回出て、設計 3-3 の項目が揃うことを確認する。

### 前提条件

- `caplog` を `INFO` 以上で取得。`time.perf_counter` を 0.0 → 0.012 に固定。`stub` は `search_result(2, 5)` を返す

### 入力

- UT-RT-001 と同じ引数で `call`

### 期待結果

- `event == "tool_call"` のレコードがちょうど 1 件で、レベルが `INFO`
- `tool == "search_flights"`、`arguments` が入力の `args` と等しい辞書（`carrier` は `None`、`origin` は `東京` のまま）、`status == "ok"`、`result_count == 2`（`total_count` の 5 ではない）、`duration_ms == 12`、`slow is False`
- `tool_error` のログが出ていないこと

## UT-RT-005 結果の status がログに出る

- **ID**: UT-RT-005
- **観点**: 出力の正確性
- **実行手段**: pytest
- **理由**: -

### 概要

結果が `location_not_found` / `ambiguous_location` でも `tool_call` は INFO で、`status` に結果の値が入ることを確認する（設計 1-2、5-2「地点なし・入力不正は INFO」）。

### 前提条件

- `stub` が `status` を指定した結果を返す（`SearchFlightsResult(status=..., flights=[], total_count=0, ...)`）

### 入力

- `status` = `ok` / `location_not_found` / `ambiguous_location`

### 期待結果

- `tool_call` ログの `status` が順に `ok` / `location_not_found` / `ambiguous_location`、レベルが `INFO`、`result_count == 0`
- 例外は発生しない（`isError` にならない）こと

## UT-RT-006 result_count の算出（結果モデルごと）

- **ID**: UT-RT-006
- **観点**: 出力の正確性
- **実行手段**: pytest
- **理由**: -

### 概要

`ResultBase.result_count()` が結果モデルごとに設計 2-4 のとおり上書きされていることを確認する。

### 前提条件

- なし

### 入力

| 結果モデル | 内容 | 期待する result_count |
|---|---|---|
| `SearchFlightsResult` | `flights` 2 件、`total_count=5` | 2 |
| `SearchFlightsResult` | `flights=[]`、`total_count=0` | 0 |
| `FlightTimeResult` | `nonstop_flight_count=7` | 7 |
| `FlightTimeResult` | `nonstop_flight_count=0`（集計 `None`） | 0 |
| `SearchLocationsResult` | `candidates` 3 件 | 3 |
| `FindConnectionsResult` | `routes` 4 件、`total_count=9` | 4 |
| `FindConnectionsResult` | `routes=[]`、`total_count=0` | 0 |
| `ResultBase`（上書きなし、`status=OK`、`data_date` あり） | — | 0 |

### 期待結果

- 上表のとおり

## UT-RT-007 引数辞書は変更されない

- **ID**: UT-RT-007
- **観点**: 冪等性
- **実行手段**: pytest
- **理由**: -

### 概要

`call` が渡された `args` を変更しないこと（ログとサービス呼び出しで同じ辞書を使うため、設計 2-5）を確認する。

### 前提条件

- `args` の深いコピーを `before` として保持する

### 入力

- 成功・`InvalidArgumentError`・想定外の例外の 3 通りで `call`

### 期待結果

- いずれの場合も、実行後の `args == before`（キー・値・順序が同じ）であること

## UT-RT-008 同時に呼んでもリクエスト ID が混ざらない

- **ID**: UT-RT-008
- **観点**: 非同期処理
- **実行手段**: pytest
- **理由**: -

### 概要

複数のツール呼び出しが同時に走っても、それぞれの `request_id` が各自のサービス実行・ログに付くことを確認する。

### 前提条件

- 2 つの非同期タスクを `gather` で並行実行。各タスクが `request_id_var` に別の値（`req-A`、`req-B`）を設定してから `call` する。`stub` は少し待ってから `request_id_var.get()` を記録する

### 入力

- 並行した 2 回の `call`

### 期待結果

- 各タスクの `stub` が記録した値が、そのタスクの `request_id`（`req-A` / `req-B`）と一致すること

### 3-2. ToolRuntime.call（例外の変換）

## UT-RT-010 InvalidArgumentError は ToolError になる

- **ID**: UT-RT-010
- **観点**: 例外ハンドリング
- **実行手段**: pytest
- **理由**: -

### 概要

業務上の入力不正が、同じメッセージの `ToolError` に変換され、INFO の `tool_call`（`status=invalid_argument`）になることを確認する（設計 1-2 の表）。

### 前提条件

- `stub` が `InvalidArgumentError("min_connection_minutes (100) must be less than or equal to max_connection_minutes (90).")` を送出する。`caplog` を `INFO` 以上で取得

### 入力

- `await runtime.call("find_connections", args, stub)`

### 期待結果

- `ToolError` が発生し、`str()` が元のメッセージと完全一致すること。`__cause__` が元の `InvalidArgumentError` であること
- `tool_call` ログが 1 件で、レベル `INFO`、`status == "invalid_argument"`、`result_count == 0`、`detail` が元のメッセージ
- `tool_error` のログ（ERROR）が出ていないこと

## UT-RT-011 DataNotReadyError は MSG-E003 の ToolError になる

- **ID**: UT-RT-011
- **観点**: 例外ハンドリング
- **実行手段**: pytest
- **理由**: -

### 概要

データ未読み込みの例外が、MSG-E003 の `ToolError` に変換され、WARNING の `tool_call`（`status=not_ready`）になることを確認する。

### 前提条件

- `stub` が `DataNotReadyError("data is not loaded yet")` を送出する

### 入力

- `await runtime.call("search_flights", args, stub)`

### 期待結果

- `ToolError` が発生し、`str()` が `Flight data is still loading. Please retry in a few seconds.` と完全一致すること（元の例外のメッセージ `data is not loaded yet` を含まない）
- `tool_call` ログが 1 件で、レベル `WARNING`、`status == "not_ready"`

## UT-RT-012 想定外の例外は MSG-E999 の ToolError になり、内部の詳細は返さない

- **ID**: UT-RT-012
- **観点**: エラー出力
- **実行手段**: pytest
- **理由**: -

### 概要

想定外の例外が、`request_id` つきの汎用メッセージ（MSG-E999）の `ToolError` に変換され、内部の詳細（例外メッセージ・SQL・パス）を返さないこと、ERROR ログにはスタックトレースが残ることを確認する（設計 3-2、3-3）。

### 前提条件

- `request_id_var.set("req-123")`
- `stub` が `RuntimeError("secret: /app/data/locations path, SELECT * FROM flights")` を送出する
- `caplog` を `INFO` 以上で取得

### 入力

- `await runtime.call("search_flights", args, stub)`

### 期待結果

- `ToolError` が発生し、`str()` が `Internal error. request_id=req-123` と完全一致すること。`secret`・パス・SQL を含まないこと。`__cause__` が元の `RuntimeError` であること
- ログに `event == "tool_error"`、レベル `ERROR`、`tool == "search_flights"`、`arguments` が `args` と等しい、`error_code == "internal_error"` のレコードが 1 件あり、例外情報（`exc_info`）を持つこと（`JsonFormatter` で整形すると `stack_trace` に元の例外の型とメッセージが含まれる）
- `event == "tool_call"` のログが出ていないこと

## UT-RT-013 想定外の例外の種類ごとの変換

- **ID**: UT-RT-013
- **観点**: 例外の発生
- **実行手段**: pytest
- **理由**: -

### 概要

`InvalidArgumentError` / `DataNotReadyError` 以外のあらゆる `Exception` が MSG-E999 になることを確認する（`DataLoadError` を含む）。

### 前提条件

- `request_id_var.set("req-9")`

### 入力

- `stub` が次の例外を送出する: `ValueError("x")`、`KeyError("k")`、`DataLoadError("x")`、`duckdb.Error("x")`、`AppError("x")`、`ZeroDivisionError()`

### 期待結果

- いずれも `ToolError("Internal error. request_id=req-9")`、ERROR の `tool_error` ログが 1 件ずつ

## UT-RT-014 request_id が未設定のとき

- **ID**: UT-RT-014
- **観点**: NULL/None処理
- **実行手段**: pytest
- **理由**: -

### 概要

`request_id_var` が未設定（`None`）でも、MSG-E999 の生成で例外にならないことを確認する。

### 前提条件

- `request_id_var` を既定値（`None`）のまま。`stub` が `RuntimeError` を送出する

### 入力

- `await runtime.call("search_flights", args, stub)`

### 期待結果

- `ToolError` が発生し、`str()` が `Internal error. request_id=None` であること（二次的な例外が発生しない）

### 備考

設計 3-3 は「リクエスト外は `null`」とだけ定める。MSG-E999 に `None` が入る現在の挙動を固定する。通常は `RequestContextMiddleware` が必ず ID を設定する。

## UT-RT-015 キャンセルはエラーとして扱わない

- **ID**: UT-RT-015
- **観点**: 非同期処理
- **実行手段**: pytest
- **理由**: -

### 概要

呼び出しがキャンセルされたとき（クライアント切断など）、`CancelledError` がそのまま伝わり、`tool_error` や `ToolError` にならないことを確認する。

### 前提条件

- `stub` が 0.3 秒スリープしてから結果を返す。`caplog` を `ERROR` 以上で取得

### 入力

- `asyncio.wait_for(runtime.call("search_flights", args, stub), timeout=0.05)`

### 期待結果

- `TimeoutError`（内部のキャンセル）が呼び出し元に伝わること（`ToolError` ではない）
- ERROR ログが出ていないこと

### 3-3. 遅いツール呼び出しの判定（slow）

## UT-RT-020 処理時間の閾値（F-01〜F-03 は 1,000 ms、O-01 は 3,000 ms）

- **ID**: UT-RT-020
- **観点**: 境界値
- **実行手段**: pytest
- **理由**: -

### 概要

処理時間が閾値を**超えた**ときだけ `slow=true` で WARNING になることを確認する（設計 2-5、5-1。閾値ちょうどは遅くない）。

### 前提条件

- `time.perf_counter` を 0.0 → 下表の秒に固定、`caplog` を `INFO` 以上で取得。`stub` は成功する

### 入力

| ツール | 終了時刻（秒） | duration_ms | 期待する slow | 期待するレベル |
|---|---|---|---|---|
| search_flights | 0.5 | 500 | False | INFO |
| search_flights | 1.0 | 1000 | False（閾値ちょうど） | INFO |
| search_flights | 1.002 | 1002 | True | WARNING |
| get_flight_time | 1.5 | 1500 | True | WARNING |
| search_locations | 1.002 | 1002 | True | WARNING |
| find_connections | 1.5 | 1500 | False（O-01 は 3,000 ms） | INFO |
| find_connections | 3.0 | 3000 | False（閾値ちょうど） | INFO |
| find_connections | 3.002 | 3002 | True | WARNING |
| 未知のツール名 `other_tool` | 1.002 | 1002 | True（既定 1,000 ms） | WARNING |

### 期待結果

- 上表のとおり。`tool_call` の `event`、`duration_ms`、`slow` が一致すること

## UT-RT-021 エラー時の slow とレベル

- **ID**: UT-RT-021
- **観点**: ログレベル
- **実行手段**: pytest
- **理由**: -

### 概要

入力不正が遅かった場合は WARNING（`slow=true`）に引き上げられ、データ未読み込みは常に WARNING であることを確認する。

### 前提条件

- `time.perf_counter` を 0.0 → 2.0 に固定

### 入力

- `stub` が `InvalidArgumentError` を送出（ツール `search_flights`）
- `stub` が `DataNotReadyError` を送出（ツール `search_flights`）

### 期待結果

- 1 つ目: `ToolError`、`tool_call` が `WARNING`、`status == "invalid_argument"`、`slow is True`
- 2 つ目: `ToolError`、`tool_call` が `WARNING`、`status == "not_ready"`、`slow is True`

## UT-RT-022 定数（ツール名と閾値）

- **ID**: UT-RT-022
- **観点**: 正常値
- **実行手段**: pytest
- **理由**: -

### 概要

ツール名の定数と遅延判定の閾値が設計 5-1 のとおりであることを確認する。

### 前提条件

- なし

### 入力

- `SEARCH_FLIGHTS` / `GET_FLIGHT_TIME` / `SEARCH_LOCATIONS` / `FIND_CONNECTIONS`、`SLOW_THRESHOLD_MS`

### 期待結果

- ツール名が `search_flights` / `get_flight_time` / `search_locations` / `find_connections`
- `SLOW_THRESHOLD_MS` が `{search_flights: 1000, get_flight_time: 1000, search_locations: 1000, find_connections: 3000}` であること

### 3-4. ツール定義（build_mcp）

## UT-RT-030 4 つのツールが登録される

- **ID**: UT-RT-030
- **観点**: 正常値
- **実行手段**: pytest
- **理由**: -

### 概要

`build_mcp` が 4 つのツールを定数のツール名で登録し、英語の説明を持つことを確認する（設計 2-5）。

### 前提条件

- `ToolRuntime` のモックで `build_mcp(runtime)`

### 入力

- 登録されたツールの一覧（`list_tools` 相当）

### 期待結果

- ツール名の集合が `{search_flights, get_flight_time, search_locations, find_connections}`（ちょうど 4 つ）
- 各ツールの `description` が空でなく、`DESCRIPTIONS[ツール名]` と一致すること
- 位置情報を受け取る 3 つのツール（`search_flights` / `get_flight_time` / `find_connections`）の説明に、`single-day`（日付を指定できない）、`local times`、`IATA`、`ambiguous_location`、`location_not_found`、`search_locations` の語が含まれること
- `search_flights` と `get_flight_time` の説明に `find_connections` の語が含まれること

## UT-RT-031 入力スキーマ（型・範囲・パターン・既定値）

- **ID**: UT-RT-031
- **観点**: 境界値
- **実行手段**: pytest
- **理由**: -

### 概要

各ツールの `inputSchema` が設計 5-1 の定数（`limit` の既定値・最大値、乗り継ぎ時間の既定値と範囲）と一致することを確認する。

### 前提条件

- UT-RT-030 と同じ

### 入力

- 各ツールの入力スキーマ

### 期待結果

| ツール | 引数 | 型 | 必須 | 範囲・パターン | 既定値 |
|---|---|---|---|---|---|
| search_flights | origin / destination | string | 必須 | 長さ 1〜100 | — |
| search_flights | include_stops | boolean | 任意 | — | false |
| search_flights | carrier | string または null | 任意 | パターン `^[A-Za-z0-9]{2}$` | null |
| search_flights | limit | integer | 任意 | 1〜200 | 50 |
| get_flight_time | origin / destination | string | 必須 | 長さ 1〜100 | — |
| search_locations | query | string | 必須 | 長さ 1〜100 | — |
| search_locations | limit | integer | 任意 | 1〜50 | 10 |
| find_connections | origin / destination | string | 必須 | 長さ 1〜100 | — |
| find_connections | min_connection_minutes | integer | 任意 | 0〜1440 | 60 |
| find_connections | max_connection_minutes | integer | 任意 | 0〜1440 | 360 |
| find_connections | limit | integer | 任意 | 1〜50 | 10 |

- 各引数に英語の `description` があること

## UT-RT-032 出力スキーマ

- **ID**: UT-RT-032
- **観点**: 出力の正確性
- **実行手段**: pytest
- **理由**: -

### 概要

戻り値の型が pydantic モデルであることにより、`outputSchema` が各ツールに付くことを確認する（設計 2-5）。

### 前提条件

- UT-RT-030 と同じ

### 入力

- 各ツールの出力スキーマ

### 期待結果

- 4 つのツールすべてに出力スキーマがあり、プロパティに `status`・`data_date`・`note` を含むこと
- `search_flights` は `flights`・`total_count`、`get_flight_time` は `nonstop_flight_count`・`min_duration_minutes`・`max_duration_minutes`・`median_duration_minutes`・`fastest_flight`・`by_airport_pair`、`search_locations` は `candidates`、`find_connections` は `routes`・`total_count` を持つこと
- `Resolution`（内部用）に由来する項目が出力スキーマに現れないこと（設計 2-2）

## UT-RT-033 ツールの引数名とサービスのメソッドの引数名が一致する

- **ID**: UT-RT-033
- **観点**: 組み合わせ
- **実行手段**: pytest
- **理由**: -

### 概要

`ToolRuntime.call` が同じ辞書をログとサービス呼び出し（`fn(**args)`）の両方に使うため、サービスのメソッドの引数名はツールの引数名と一致していなければならない（設計 2-5）。名前のずれを静的に検出する。

### 前提条件

- UT-RT-031 のスキーマと、`inspect.signature` で得たサービスのメソッドの引数名

### 入力

- `FlightService.search_flights` / `FlightService.get_flight_time` / `LocationResolver.search_locations` / `ConnectionService.find_connections`

### 期待結果

- 各ツールの入力スキーマのプロパティ名の集合が、対応するサービスのメソッドの引数名の集合（`self` を除く）と**完全に等しい**こと

## UT-RT-034 ツール関数は ToolRuntime.call に委譲する

- **ID**: UT-RT-034
- **観点**: 出力の正確性
- **実行手段**: pytest
- **理由**: -

### 概要

ツール関数が業務ロジックを持たず、ツール名・引数辞書（既定値を含む）・対応するサービスのメソッドを `runtime.call` に渡すだけであることを確認する（設計 1-2、3-1）。

### 前提条件

- `runtime` のモック: `call` は `AsyncMock`（結果モデルを返す）、各サービス属性は `Mock`

### 入力

| ツール | 呼び出し引数 | 期待する runtime.call の引数 |
|---|---|---|
| search_flights | `{"origin": "TYO", "destination": "LON"}` | `("search_flights", {"origin": "TYO", "destination": "LON", "include_stops": False, "carrier": None, "limit": 50}, runtime.flight_service.search_flights)` |
| search_flights | `{"origin": "東京", "destination": "LHR", "include_stops": True, "carrier": "JL", "limit": 10}` | 指定した値がそのまま辞書に入る |
| get_flight_time | `{"origin": "TYO", "destination": "LON"}` | `("get_flight_time", {"origin": "TYO", "destination": "LON"}, runtime.flight_service.get_flight_time)` |
| search_locations | `{"query": "tokyo"}` | `("search_locations", {"query": "tokyo", "limit": 10}, runtime.resolver.search_locations)` |
| find_connections | `{"origin": "HND", "destination": "SYD"}` | `("find_connections", {"origin": "HND", "destination": "SYD", "min_connection_minutes": 60, "max_connection_minutes": 360, "limit": 10}, runtime.connection_service.find_connections)` |

### 期待結果

- `runtime.call` が上表の引数で 1 回だけ `await` されること
- ツールの戻り値が `runtime.call` の返した結果モデルと同じ内容であること

## UT-RT-035 入力スキーマに違反する呼び出しはサービスに届かない

- **ID**: UT-RT-035
- **観点**: 異常値
- **実行手段**: pytest
- **理由**: -

### 概要

範囲外・形式違反の引数が MCP SDK の検証で拒否され、`runtime.call` が呼ばれないことを確認する（設計 3-2 の pydantic `ValidationError`）。

### 前提条件

- UT-RT-034 と同じ `runtime` モック

### 入力

| ツール | 引数 | 理由 |
|---|---|---|
| search_flights | `limit=0` | 下限未満 |
| search_flights | `limit=201` | 上限超過（境界 +1） |
| search_flights | `carrier="J"`、`"JLX"`、`"J-"`、`""` | 形式違反（2 文字の英数字でない） |
| search_flights | `origin=""` | 最小長未満 |
| search_flights | `origin="a" * 101` | 最大長超過（境界 +1） |
| search_flights | `limit="abc"`、`include_stops="maybe"` | 型違反（真偽値として解釈できない文字列。`"true"`・`"yes"`・`"1"` などは pydantic の通常の変換で真偽値として受け付ける） |
| search_flights | `origin` がない | 必須の欠落 |
| search_locations | `query=""`、`limit=0`、`limit=51` | 範囲外 |
| find_connections | `min_connection_minutes=-1`、`1441` | 範囲外 |
| find_connections | `max_connection_minutes=-1`、`1441` | 範囲外 |
| find_connections | `limit=0`、`51` | 範囲外 |

### 期待結果

- いずれも検証エラー（ツール呼び出しが `isError` 相当、またはエラーとして送出）になり、`runtime.call` が呼ばれないこと

## UT-RT-036 入力スキーマの境界（受け付ける最小・最大）

- **ID**: UT-RT-036
- **観点**: 境界値
- **実行手段**: pytest
- **理由**: -

### 概要

範囲の端の値が受け付けられ、`runtime.call` に渡ることを確認する（UT-RT-035 の裏返し）。

### 前提条件

- UT-RT-034 と同じ `runtime` モック

### 入力

| ツール | 引数 |
|---|---|
| search_flights | `limit=1`、`limit=200`、`carrier="jl"`、`carrier="9W"`、`carrier=null`、`origin="a" * 100` |
| search_locations | `query="a"`、`limit=1`、`limit=50` |
| find_connections | `min_connection_minutes=0`、`max_connection_minutes=1440`、`limit=1`、`limit=50` |

### 期待結果

- すべて受け付けられ、`runtime.call` が指定した値を含む辞書で呼ばれること（`carrier="jl"` は小文字のまま渡る。大文字化はサービスの責務）

## 4. 対象外・持ち越し

| 項目 | 扱い |
|---|---|
| MCP の HTTP・JSON-RPC・`structuredContent`・`isError` の実際の形 | 結合テスト（`create_app` + MCP クライアント） |
| `Error executing tool <name>: ` の接頭辞（SDK が付ける） | 結合テスト |
| 認証・準備確認・`X-Request-ID` | `middleware.md` |
| 本物のサービス経由の `result_count`（`total_count` との差） | `flight-service.md`（UT-FLT-030） |
