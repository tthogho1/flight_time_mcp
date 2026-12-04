# 単体テスト仕様書: middleware（RequestContext / ApiKeyAuth / Readiness / health）

| 項目 | 内容 |
|---|---|
| 作成日 | 2026-12-02 |
| 入力資料 | `docs/specs/detailed-design.md` 0.3（1-2 リクエスト共通処理、1-8 ヘルスチェック、2-3 クラス・モジュール一覧、3-2 HTTP レベルのエラー、3-3 ログ設計、3-4 禁止事項 8、5-2 データ状態・ログイベント・エラーコード、9-1 WebSocket） |
| 対象 | `middleware.py` の `RequestContextMiddleware`・`ApiKeyAuthMiddleware`・`ReadinessMiddleware`、`health.py` の `make_health_endpoint` |
| 実行手段 | すべて pytest（`tests/unit/test_middleware.py`、`tests/unit/test_health.py`。非同期関数は `anyio` / `pytest-asyncio` のいずれかで実行する） |

## 1. テスト方針

- 3 つのミドルウェアは**純粋な ASGI**（`BaseHTTPMiddleware` を使わない、設計 3-4 禁止事項 8）で、それぞれが 1 つの責務を持つ。各ミドルウェアを単独で、ダミーの内側の ASGI アプリ（`inner`）の前に置いて確認する。Starlette のルーティング・MCP SDK・DuckDB は使わない（`DataStore` は `mark_ready` / `mark_failed` で状態だけ操作する実物を使う。データの読み込みはしない）。
- ASGI の呼び出しは、テスト内ヘルパー `call_asgi(app, scope)` で行う。`receive` はボディなしの `http.request` を返し、`send` で受け取ったメッセージ（`http.response.start` の `status`・`headers`、`http.response.body` の `body`）をリストに記録する。
- 「内側のアプリが呼ばれたか／呼ばれないか」は `inner` が呼び出し回数と、そのときの `request_id_var` の値を記録することで確認する。
- ログは `caplog`（`flight_time_mcp.middleware`）で、`event`・レベル・追加項目を確認する。`request_id` がログに付くことは、`JsonFormatter` を付けたハンドラーで 1 行を取り出して確認する。
- 認証の検証は**タイミング攻撃に強い比較**（`hmac.compare_digest`）を使う実装であることも確認する。
- 外部通信はない。

## 2. テストデータ方針

- API キー: `KEY = "k" * 32`（実在のキーは使わない）。
- ASGI の `scope` を作るヘルパー `http_scope(method="POST", path="/mcp", headers=[...])`（`type=http`、`headers` はバイト列のペアのリスト）。`websocket_scope(path)`、`lifespan_scope()` も同様に用意する。
- `inner` アプリ: `http` スコープでは 200 とボディ `ok` を返し、呼び出し回数・`request_id_var.get()` を記録する。`lifespan` スコープでは呼び出しを記録するだけ。`inner_status(code)` は指定のステータスを返す版、`inner_raises()` は `RuntimeError("boom")` を送出する版。
- ヘッダー名・値は小文字・大文字を混ぜた形で与え、大文字小文字を区別しないこと（HTTP の規則）も確認する。
- 状態を持つ `DataStore`: 生成直後は `LOADING`、`mark_ready(LoadStats(...))` で `READY`、`mark_failed()` で `FAILED`。

## 3. テストケース一覧

### 3-1. RequestContextMiddleware

## UT-MW-001 リクエスト ID の採番と X-Request-ID ヘッダー

- **ID**: UT-MW-001
- **観点**: 正常値
- **実行手段**: pytest
- **理由**: -

### 概要

リクエストごとに UUID v4 が採番され、内側のアプリから読めること、レスポンスに `X-Request-ID` で返ることを確認する（設計 1-2、3-3）。

### 前提条件

- `RequestContextMiddleware(inner)`

### 入力

- `http_scope("POST", "/mcp")` で呼ぶ

### 期待結果

- レスポンスヘッダーに `X-Request-ID` が 1 つあり、`uuid.UUID(値).version == 4` であること
- `inner` が呼ばれたときの `request_id_var.get()` が、レスポンスヘッダーの値と同じであること
- `inner` が返した 200 とボディが変更されずに渡ること

## UT-MW-002 リクエストごとに異なる ID

- **ID**: UT-MW-002
- **観点**: 繰り返し処理
- **実行手段**: pytest
- **理由**: -

### 概要

連続するリクエストで ID が重複しないことを確認する。

### 前提条件

- UT-MW-001 と同じ

### 入力

- 同じミドルウェアで 100 回呼ぶ

### 期待結果

- 100 件の `X-Request-ID` がすべて異なること

## UT-MW-003 リクエストが終わると request_id_var が元に戻る

- **ID**: UT-MW-003
- **観点**: 状態遷移
- **実行手段**: pytest
- **理由**: -

### 概要

リクエストの前後で `request_id_var` が元の値（リクエスト外は `None`）に戻ること、内側が例外を送出した場合も戻ることを確認する。

### 前提条件

- `request_id_var` が `None`

### 入力

- (a) 正常終了する `inner`、(b) `inner_raises()` で呼ぶ

### 期待結果

- (a) 呼び出し後の `request_id_var.get()` が `None`
- (b) `RuntimeError("boom")` が呼び出し元に伝わり、その後の `request_id_var.get()` が `None`

## UT-MW-004 http_request ログの項目

- **ID**: UT-MW-004
- **観点**: ログの正確性
- **実行手段**: pytest
- **理由**: -

### 概要

リクエスト完了時に INFO の `http_request` が 1 回出て、設計 3-3 の項目（`method`、`path`、`status_code`、`duration_ms`、`cf_id`）が揃うことを確認する。

### 前提条件

- `caplog` を `INFO` 以上で取得

### 入力

| ケース | リクエスト | inner の応答 |
|---|---|---|
| a | `POST /mcp`、`X-Amz-Cf-Id` なし | 200 |
| b | `POST /mcp`、ヘッダー `x-amz-cf-id: cf-abc123`（小文字） | 404 |
| c | `GET /mcp`、ヘッダー `X-Amz-Cf-Id: CF-XYZ` | 405 |

### 期待結果

- `event == "http_request"` のレコードが 1 件で、レベル `INFO`
- `method`・`path`・`status_code` が入力・応答と一致、`duration_ms` が 0 以上の整数
- `cf_id` が a は `None`、b は `cf-abc123`、c は `CF-XYZ`（大文字小文字はヘッダー値のまま）

## UT-MW-005 request_id が http_request ログに付く

- **ID**: UT-MW-005
- **観点**: ログの正確性
- **実行手段**: pytest
- **理由**: -

### 概要

`http_request` ログの `request_id` が、そのリクエストのレスポンスヘッダーの ID と同じであることを確認する（リセットの前にログが出る）。

### 前提条件

- `JsonFormatter` を付けたハンドラーを `flight_time_mcp.middleware` のロガーに追加して 1 行ずつ取得する

### 入力

- `http_scope("POST", "/mcp")`

### 期待結果

- ログ行の JSON の `request_id` が、`X-Request-ID` ヘッダーの値と一致すること（`null` ではない）

## UT-MW-006 /health のログは DEBUG

- **ID**: UT-MW-006
- **観点**: ログレベル
- **実行手段**: pytest
- **理由**: -

### 概要

ヘルスチェックのログがノイズにならないよう、`/health` の `http_request` が DEBUG で出ることを確認する（設計 5-2）。

### 前提条件

- `caplog` を (a) `INFO` 以上、(b) `DEBUG` 以上で取得

### 入力

- `http_scope("GET", "/health")`

### 期待結果

- (a) `http_request` のレコードが出ない
- (b) `event == "http_request"` のレコードが 1 件で、レベルが `DEBUG`、`path == "/health"`
- どちらでも `X-Request-ID` ヘッダーは付くこと

## UT-MW-007 内側が例外を送出したとき

- **ID**: UT-MW-007
- **観点**: 例外ハンドリング
- **実行手段**: pytest
- **理由**: -

### 概要

内側のアプリの例外を握りつぶさず伝え、ステータスが決まらなかった場合は 500 としてログに出ることを確認する。

### 前提条件

- `caplog` を `INFO` 以上で取得

### 入力

- `inner_raises()` で `http_scope("POST", "/mcp")`

### 期待結果

- `RuntimeError("boom")` が呼び出し元に伝わること
- `http_request` のレコードが 1 件で、`status_code == 500`

## UT-MW-008 既存のレスポンスヘッダーは残る

- **ID**: UT-MW-008
- **観点**: 組み合わせ
- **実行手段**: pytest
- **理由**: -

### 概要

内側のアプリが付けたヘッダーを壊さず、`X-Request-ID` を追加することを確認する。

### 前提条件

- `inner` が `Content-Type: application/json` と `X-Custom: v` のヘッダーを付けて 200 を返す

### 入力

- `http_scope("POST", "/mcp")`

### 期待結果

- `Content-Type`・`X-Custom` が元の値のまま残り、`X-Request-ID` が追加されていること（`X-Request-ID` は 1 つだけ）

## UT-MW-009 http 以外のスコープは素通しする

- **ID**: UT-MW-009
- **観点**: 条件分岐
- **実行手段**: pytest
- **理由**: -

### 概要

`lifespan`・`websocket` のスコープでは、ID の採番・ヘッダー付与・ログ出力をせず、内側のアプリへ渡すだけであることを確認する。

### 前提条件

- `caplog` を `DEBUG` 以上で取得

### 入力

- `lifespan_scope()`、`websocket_scope("/x")`

### 期待結果

- `inner` が各スコープで 1 回ずつ呼ばれ、`request_id_var.get()` が `None` のままであること
- `X-Request-ID` ヘッダーの送信がなく、`http_request` のログが出ないこと

## UT-MW-010 並行するリクエストの ID が混ざらない

- **ID**: UT-MW-010
- **観点**: 非同期処理
- **実行手段**: pytest
- **理由**: -

### 概要

同時に処理される 2 つのリクエストが、それぞれ自分の ID を読むことを確認する。

### 前提条件

- `inner` が少し待ってから（他のリクエストに制御が移る）`request_id_var.get()` を記録する

### 入力

- 2 つのリクエストを `gather` で同時に実行

### 期待結果

- 各リクエストの `inner` が記録した値が、そのレスポンスの `X-Request-ID` と一致し、2 つの値が異なること

## UT-MW-011 認証ヘッダーはログに出ない

- **ID**: UT-MW-011
- **観点**: センシティブデータ
- **実行手段**: pytest
- **理由**: -

### 概要

`Authorization` ヘッダーの値が `http_request` ログに含まれないことを確認する（設計 3-3「出力しない」）。

### 前提条件

- `JsonFormatter` を付けたハンドラーでログ行を取得

### 入力

- `http_scope(headers=[("authorization", "Bearer secret-token-value")])`

### 期待結果

- ログ行の文字列に `secret-token-value` と `authorization`（キー名）が含まれないこと

### 3-2. ApiKeyAuthMiddleware

## UT-MW-020 正しい API キーは通す

- **ID**: UT-MW-020
- **観点**: 認証・アクセス制御
- **実行手段**: pytest
- **理由**: -

### 概要

`Authorization: Bearer <API キー>` が正しければ内側のアプリへ渡り、その応答がそのまま返ることを確認する。

### 前提条件

- `ApiKeyAuthMiddleware(inner, KEY)`

### 入力

| Authorization | メソッド・パス |
|---|---|
| `Bearer <KEY>` | `POST /mcp` |
| `bearer <KEY>`（小文字のスキーム） | `POST /mcp` |
| `BEARER <KEY>` | `POST /mcp` |
| `Bearer <KEY>` | `GET /mcp` |
| `Bearer <KEY>` | `DELETE /anything` |

### 期待結果

- すべて `inner` が 1 回呼ばれ、応答が 200 のまま返ること（ボディも `inner` のもの）
- `auth_failed` のログが出ないこと

## UT-MW-021 認証ヘッダーがない

- **ID**: UT-MW-021
- **観点**: 認証・アクセス制御
- **実行手段**: pytest
- **理由**: -

### 概要

ヘッダーがないとき 401 を返し、内側のアプリを呼ばないこと、レスポンスの形式が設計 3-2 のとおりであることを確認する。

### 前提条件

- `caplog` を `WARNING` 以上で取得

### 入力

- `Authorization` ヘッダーなしの `POST /mcp`

### 期待結果

- ステータスが 401、ヘッダー `WWW-Authenticate: Bearer`、`Content-Type` が JSON
- ボディが `{"code": "unauthorized", "message": "Invalid or missing API key"}` と完全一致
- `inner` が呼ばれないこと
- `event == "auth_failed"` のレコードが 1 件で、レベル `WARNING`、`reason == "missing"`、`path == "/mcp"`

## UT-MW-022 認証情報が不正

- **ID**: UT-MW-022
- **観点**: 異常値
- **実行手段**: pytest
- **理由**: -

### 概要

誤ったキー・形式の違い・近い値のすべてが 401 になることを確認する。

### 前提条件

- `caplog` を `WARNING` 以上で取得

### 入力

| Authorization | 備考 |
|---|---|
| `Bearer wrong-key-wrong-key-wrong-key-xx` | 同じ長さの別のキー |
| `Bearer ` + `KEY[:-1]` | 1 文字短い（境界 -1） |
| `Bearer ` + `KEY + "x"` | 1 文字長い（境界 +1） |
| `Bearer ` + `KEY.upper()`（`K` × 32） | 大文字小文字違い（キーが小文字の場合） |
| `Bearer `（トークンが空） | |
| `Bearer`（トークンなし） | |
| `Basic ` + `KEY` | スキームが違う |
| `Token ` + `KEY` | スキームが違う |
| `KEY`（スキームなし） | |
| `""`（空のヘッダー） | |
| `Bearer ñ日本語` | 非 ASCII のトークン |
| `Bearer ` + `"k" * 100000` | 極端に長いトークン |

### 期待結果

- いずれも 401、`WWW-Authenticate: Bearer`、UT-MW-021 と同じボディ
- `inner` が呼ばれないこと、例外が発生しないこと
- `auth_failed` が 1 件で、`reason` がヘッダーなし（空）なら `missing`、それ以外は `invalid`

## UT-MW-023 ログに認証情報を出さない

- **ID**: UT-MW-023
- **観点**: センシティブデータ
- **実行手段**: pytest
- **理由**: -

### 概要

`auth_failed` ログに、送られたトークンも正しい API キーも含まれないことを確認する。

### 前提条件

- `JsonFormatter` を付けたハンドラーでログ行を取得

### 入力

- `Authorization: Bearer attacker-token-12345`

### 期待結果

- ログ行の文字列に `attacker-token-12345` も `KEY` の値も含まれないこと

## UT-MW-024 /health は認証なしで通る

- **ID**: UT-MW-024
- **観点**: 条件分岐
- **実行手段**: pytest
- **理由**: -

### 概要

`/health` だけが認証の対象外であり、ほかのパスは（`/health` に似ていても）認証が必要であることを確認する（設計 1-2）。

### 前提条件

- UT-MW-020 と同じ

### 入力

| パス | Authorization | 期待 |
|---|---|---|
| `/health` | なし | 通る |
| `/health` | `Bearer wrong` | 通る |
| `/health/` | なし | 401 |
| `/healthz` | なし | 401 |
| `/HEALTH` | なし | 401 |
| `/health/x` | なし | 401 |
| `/mcp` | なし | 401 |
| `/` | なし | 401 |
| `""`（空のパス） | なし | 401 |

### 期待結果

- 上表のとおり。通る場合は `inner` が呼ばれ 200、401 の場合は `inner` が呼ばれないこと

## UT-MW-025 WebSocket は拒否する

- **ID**: UT-MW-025
- **観点**: 認証・アクセス制御
- **実行手段**: pytest
- **理由**: -

### 概要

WebSocket のスコープは、認証の有無や `/health` かどうかにかかわらず拒否し、内側のアプリを呼ばないことを確認する（設計 9-1）。

### 前提条件

- UT-MW-020 と同じ

### 入力

- `websocket_scope("/mcp")`（`Authorization: Bearer <KEY>` 付き）、`websocket_scope("/health")`、`websocket_scope("/x")`（ヘッダーなし）

### 期待結果

- いずれも `{"type": "websocket.close", "code": 1008}` が 1 回だけ送信され、`inner` が呼ばれないこと

## UT-MW-026 lifespan などの http 以外のスコープは素通しする

- **ID**: UT-MW-026
- **観点**: 条件分岐
- **実行手段**: pytest
- **理由**: -

### 概要

アプリの起動・停止（`lifespan`）が認証でブロックされないことを確認する。

### 前提条件

- UT-MW-020 と同じ

### 入力

- `lifespan_scope()`

### 期待結果

- `inner` が 1 回呼ばれ、401 の応答や `auth_failed` ログがないこと

## UT-MW-027 キーの比較に定数時間の関数を使う

- **ID**: UT-MW-027
- **観点**: インジェクション防止
- **実行手段**: pytest
- **理由**: -

### 概要

トークンの比較に `hmac.compare_digest` を使い、タイミング攻撃を避けていることを確認する。

### 前提条件

- `flight_time_mcp.middleware.hmac.compare_digest` を、呼び出しを記録して本物を呼ぶラッパーに差し替える

### 入力

- 正しいキーと誤ったキーで 1 回ずつ呼ぶ

### 期待結果

- `compare_digest` が各リクエストで呼ばれ、`bytes` 同士が渡されていること

## UT-MW-028 認証失敗のメソッド・ボディ

- **ID**: UT-MW-028
- **観点**: 組み合わせ
- **実行手段**: pytest
- **理由**: -

### 概要

メソッドやボディの有無にかかわらず 401 になり、内側のアプリが（ボディを読まずに）呼ばれないことを確認する。

### 前提条件

- UT-MW-020 と同じ

### 入力

- `GET`・`POST`・`PUT`・`DELETE`・`OPTIONS`・`HEAD` を、ヘッダーなしで呼ぶ（`receive` はボディありの `http.request` を返す）

### 期待結果

- すべて 401 で、`inner` が呼ばれないこと

### 3-3. ReadinessMiddleware

## UT-MW-040 準備中は 503 を返す

- **ID**: UT-MW-040
- **観点**: 状態遷移
- **実行手段**: pytest
- **理由**: -

### 概要

`LOADING` と `FAILED` のとき、`/health` 以外が 503 になり、内側のアプリを呼ばないことを確認する（設計 3-2、5-2）。

### 前提条件

- `ReadinessMiddleware(inner, store)`、`caplog` は不要

### 入力

| 状態 | パス |
|---|---|
| LOADING | `/mcp`（POST） |
| LOADING | `/`、`/anything`、`/health/`、`/healthz` |
| FAILED | `/mcp`（POST） |
| FAILED | `/anything` |

### 期待結果

- ステータス 503、`Content-Type` が JSON、ボディが `{"code": "not_ready", "message": "Data is still loading"}` と完全一致すること
- `inner` が呼ばれないこと

## UT-MW-041 準備完了後は通す

- **ID**: UT-MW-041
- **観点**: 状態遷移
- **実行手段**: pytest
- **理由**: -

### 概要

`READY` になれば内側のアプリに渡り、状態の変化が即座に反映されることを確認する。

### 前提条件

- `LOADING` の `DataStore` で `ReadinessMiddleware(inner, store)`

### 入力

- (1) `POST /mcp`、(2) `store.mark_ready(...)` の後に `POST /mcp`、(3) `store.mark_failed()` の後に `POST /mcp`

### 期待結果

- (1) 503、(2) `inner` が呼ばれ 200、(3) 503（`READY` から `FAILED` に戻れば再び拒否する）

## UT-MW-042 /health は状態にかかわらず通す

- **ID**: UT-MW-042
- **観点**: 条件分岐
- **実行手段**: pytest
- **理由**: -

### 概要

ALB のヘルスチェック（`/health`）が、準備中でも内側のアプリに渡る（ハンドラーが 503 を決める）ことを確認する。

### 前提条件

- UT-MW-040 と同じ

### 入力

- `LOADING` / `FAILED` / `READY` のそれぞれで `GET /health`

### 期待結果

- いずれも `inner` が呼ばれ、ミドルウェア自身は 503 を返さないこと

## UT-MW-043 lifespan は準備中でも通す

- **ID**: UT-MW-043
- **観点**: 条件分岐
- **実行手段**: pytest
- **理由**: -

### 概要

起動処理（`lifespan`）が準備中の 503 でブロックされないことを確認する（データの読み込みは lifespan の中で始まるため）。

### 前提条件

- `LOADING` の `DataStore`

### 入力

- `lifespan_scope()`、`websocket_scope("/x")`

### 期待結果

- `inner` が各 1 回呼ばれること（503 の応答が送られないこと）

### 3-4. ミドルウェアの組み合わせ（RequestContext → ApiKeyAuth → Readiness）

## UT-MW-050 処理順序（ID・認証・準備確認）

- **ID**: UT-MW-050
- **観点**: 組み合わせ
- **実行手段**: pytest
- **理由**: -

### 概要

設計 1-2 の順序（リクエスト ID → 認証 → 準備確認）で積んだとき、どの応答にも `X-Request-ID` が付き、認証が準備確認より先に判定されることを確認する。

### 前提条件

- `RequestContextMiddleware(ApiKeyAuthMiddleware(ReadinessMiddleware(inner, store), KEY))`

### 入力

| 状態 | パス | Authorization |
|---|---|---|
| LOADING | `/mcp` | なし |
| LOADING | `/mcp` | `Bearer <KEY>` |
| LOADING | `/health` | なし |
| READY | `/mcp` | なし |
| READY | `/mcp` | `Bearer <KEY>` |
| READY | `/health` | なし |

### 期待結果

| 期待するステータス | `inner` の呼び出し |
|---|---|
| 401（認証が先） | なし |
| 503 `not_ready` | なし |
| 200（`/health` は認証・準備確認とも対象外） | あり |
| 401 | なし |
| 200 | あり |
| 200 | あり |

- すべての応答に `X-Request-ID`（UUID）が付くこと

### 3-5. health エンドポイント

## UT-HLT-001 READY のときの応答

- **ID**: UT-HLT-001
- **観点**: 出力の正確性
- **実行手段**: pytest
- **理由**: -

### 概要

`READY` のとき 200 で、状態・データの日付・件数を返すことを確認する（設計 1-8）。

### 前提条件

- `mark_ready(LoadStats(data_date=date(2023, 1, 5), flight_rows=46444, location_rows=3200, elapsed_ms=10))` 済みの `DataStore`
- `make_health_endpoint(store)` が返すハンドラーを、最小の `starlette.requests.Request`（`GET /health`）で呼ぶ

### 入力

- `await handler(request)`

### 期待結果

- ステータス 200、ボディの JSON が `{"status": "ok", "data_date": "2023-01-05", "flight_rows": 46444, "location_rows": 3200}` と完全一致すること

## UT-HLT-002 準備中・失敗のときの応答

- **ID**: UT-HLT-002
- **観点**: 状態遷移
- **実行手段**: pytest
- **理由**: -

### 概要

`LOADING` は 503 `loading`、`FAILED` は 503 `error` を返し、日付・件数を含まないことを確認する（設計 1-8、5-2）。

### 前提条件

- `LOADING`（生成直後）と `FAILED`（`mark_failed()` 後）の `DataStore`

### 入力

- 各状態でハンドラーを呼ぶ

### 期待結果

- LOADING: 503、ボディ `{"status": "loading"}` と完全一致
- FAILED: 503、ボディ `{"status": "error"}` と完全一致

## UT-HLT-003 状態の変化に追従する

- **ID**: UT-HLT-003
- **観点**: 状態遷移
- **実行手段**: pytest
- **理由**: -

### 概要

同じハンドラーが、呼び出しごとに最新の状態を返すこと（キャッシュしないこと）を確認する。

### 前提条件

- 1 つの `DataStore` とハンドラー

### 入力

- (1) `LOADING` で呼ぶ → (2) `mark_ready` して呼ぶ → (3) `mark_failed` して呼ぶ

### 期待結果

- 順に 503 `loading`、200 `ok`（日付・件数つき）、503 `error`

## UT-HLT-004 状態・日付・件数を 1 回の読み取りで取得する

- **ID**: UT-HLT-004
- **観点**: 非同期処理
- **実行手段**: pytest
- **理由**: -

### 概要

状態と件数が不整合な組み合わせで返らないよう、`DataStore.snapshot()` を 1 回だけ読むことを確認する（設計 2-3 `StoreSnapshot`）。

### 前提条件

- `store.snapshot` を呼び出し回数を数えるラッパーに差し替える

### 入力

- `READY` / `LOADING` それぞれでハンドラーを 1 回呼ぶ

### 期待結果

- `snapshot` が 1 回だけ呼ばれること

## 4. 対象外・持ち越し

| 項目 | 扱い |
|---|---|
| Starlette のルーティング（`GET /mcp` の 405、`/health` と `/mcp` の振り分け）とミドルウェアの登録順 | 結合テスト（`create_app` 全体） |
| MCP SDK 経由のリクエスト・レスポンス、`stateless`・JSON 応答 | 結合テスト |
| CloudFront / ALB 経由の `X-Amz-Cf-Id`、WAF によるレート制限 | インフラ（Terraform）の機能で扱う（設計 9-1） |
| 認証失敗の回数制限 | アプリでは行わない（設計 9-1） |
