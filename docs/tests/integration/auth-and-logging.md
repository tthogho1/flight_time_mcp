# 結合テスト仕様書: 認証・リクエスト ID・ログ（auth-and-logging）

| 項目 | 内容 |
|---|---|
| 対象機能 | ローカルで動く MCP サーバー一式（`changes/20261201-local-mcp-server/tasklist.md`） |
| 入力設計書 | `docs/specs/basic-design.md` 0.4（1-6 セキュリティ、3-1、3-5、5-2 FILE-04、8 章 BD-Q04）、`docs/specs/api/openapi.yaml`（401 / 503 / 405）、`docs/specs/detailed-design.md` 0.3（1-2、3-2、3-3、5-2、9-1） |
| 作成日 | 2026-12-02 |
| ID 接頭辞 | `IT-AUTH-nnn`（認証）、`IT-LOG-nnn`（ログ・リクエスト ID） |
| 共通テストデータ | `server-startup.md` の 4 章（DS-OAG、DS-LOC、API キーの固定値） |

## 1. テスト方針

- 認証は「ミドルウェアが `/health` 以外のすべての経路（HTTP のメソッド・パスを問わず、WebSocket を含む）で Bearer API キーを検証し、MCP 層にもサービス層にも届かせない」ことを確認する。認証の判定順は **RequestContext（request_id の採番）→ ApiKeyAuth → Readiness** で、認証が準備確認より先であること。
- ログは「request_id が HTTP の入口（ミドルウェア）から MCP SDK、ツール関数、別スレッドで動くサービス層のログまで伝播し、レスポンスの `X-Request-ID` と一致すること」「API キー・`Authorization` ヘッダーが、正常・異常いずれの経路でもログに出ないこと」を中心に確認する。
- 想定外のエラーでは、利用者（エージェント）には `Internal error. request_id=...` だけを返し、詳細（スタックトレース）はログにだけ出ることを確認する。
- 単体で担保済みとして重複させないもの: `hmac.compare_digest` の比較ロジック、`JsonFormatter` の個別の整形、`SecretStr` の `repr`。ここでは、実際のリクエストを通したときにそれらが連携して動くことを確認する。
- 認証失敗の連続アクセスへの対策（レート制限）はアプリでは行わず、CloudFront の WAF で対応する（BD-Q04。Terraform の機能で扱う）。アプリは失敗が続いても正しいキーのリクエストを受け付け続けることだけを確認する（IT-AUTH-008）。

## 2. テスト対象範囲

| 区分 | 内容 |
|---|---|
| 実接続する | `create_app` 全体、3 つのミドルウェア、`/health`、MCPServer、`ToolRuntime`、サービス、DuckDB、`configure_logging` / `JsonFormatter` / `request_id_var` |
| スタブ・差し替えにする | 想定外エラーの再現（サービスの 1 メソッドが例外を投げる）、処理の遅延（遅いとみなす閾値を小さくする）、`DataStore.cursor()` が `DataNotReadyError` を投げる状態、読み込みの停止（`threading.Event`） |
| 対象外 | CloudWatch Logs への送信、メトリクスフィルター・アラーム（Terraform の機能）、WAF |

## 3. テスト環境方針

- 実行手段はすべて `pytest`。外部ネットワークに接続しない。
- ASGI トランスポートの `httpx2.AsyncClient`（`create_app()` をテストごとに新規作成。lifespan を実行）。IT-LOG-009 だけ、サブプロセスで `python -m flight_time_mcp` を起動して標準出力を取得する。
- **ログの取得方法**: `configure_logging` の出力先を `io.StringIO` に向けて 1 行ずつ JSON として解析する（ケースごとに新しいストリームを使い、終了時にロガーの設定を元に戻す）。ログレベルは既定 `INFO`。DEBUG が必要なケースは明記する。
- 読み取り専用のデータなので、DS-OAG と DS-LOC は共有してよい。ただし状態を差し替えるケース（IT-AUTH-004/005 の LOADING・FAILED、IT-LOG-005/006/007）は、そのテストの中でアプリを作り直す。
- 後始末: クライアントを閉じ、lifespan を終了し、`monkeypatch` とロガーの設定を元に戻す。

## 4. テストデータ方針

- API キー: 正しいキー `test-api-key-0123456789-abcdefghij`、誤ったキー `wrong-api-key-0123456789-abcdefghij`（同じ長さ）。ログ全文検索では、この 2 つと、`Authorization` ヘッダーの値全体（`Bearer ...`）を検査対象の文字列として使う。
- ツール呼び出しの入力は `server-startup.md` 4 章のデータで結果が決まるもの（`search_flights` の `東京`→`ロンドン`、`search_locations` の `Portland` など）を使う。
- 外部データ・個人情報は使わない。

---

## 5. テストケース一覧

| ID | 観点 | 実行手段 | 内容 |
|---|---|---|---|
| IT-AUTH-001 | 権限・認可連携 | pytest | 正しいキーでミドルウェアを通過し MCP 層に届く |
| IT-AUTH-002 | 権限・認可連携 | pytest | キーなしで 401（形式・ヘッダー・MCP 非到達） |
| IT-AUTH-003 | 権限・認可連携 | pytest | 不正なキーの各種パターンで 401 |
| IT-AUTH-004 | 権限・認可連携 | pytest | `/health` は認証不要（READY / LOADING / FAILED） |
| IT-AUTH-005 | 状態遷移 | pytest | 認証が準備確認より先に判定される |
| IT-AUTH-006 | 権限・認可連携 | pytest | `/health` 以外のすべての経路・メソッドで認証が必要 |
| IT-AUTH-007 | 権限・認可連携 | pytest | WebSocket の接続要求を拒否する |
| IT-AUTH-008 | 冪等性 | pytest | 認証失敗が続いても正しいキーの要求は受け付ける |
| IT-AUTH-009 | ログ・監査 | pytest | `auth_failed` ログの内容 |
| IT-LOG-001 | ログ・監査 | pytest | request_id が応答ヘッダーからサービス層のログまで一致する |
| IT-LOG-002 | 排他制御 | pytest | 並行リクエストで request_id が混ざらない |
| IT-LOG-003 | ログ・監査 | pytest | `tool_call` ログの項目（ok / 地点なし / あいまい / 入力不正） |
| IT-LOG-004 | ログ・監査 | pytest | スキーマ違反のリクエストのログ |
| IT-LOG-005 | ログ・監査 | pytest | 想定外の例外で Internal error、詳細はログだけ |
| IT-LOG-006 | 性能劣化の兆候 | pytest | 遅い呼び出しの `slow=true` |
| IT-LOG-007 | 状態遷移 | pytest | 準備確認をすり抜けた未読み込み（競合）の扱い |
| IT-LOG-008 | ログ・監査 | pytest | `http_request` ログの項目と `/health` のレベル |
| IT-LOG-009 | ログ・監査 | pytest | 標準出力が JSON Lines だけで構成される（実プロセス） |
| IT-LOG-010 | ログ・監査 | pytest | API キーがどのログにも出ない（全経路） |
| IT-LOG-011 | 設定値差異 | pytest | `LOG_LEVEL` による出力の違い |
| IT-LOG-012 | ログ・監査 | pytest | 全種類の応答に `X-Request-ID` が付く |

## IT-AUTH-001 正しいキーで MCP 層に届く

- **ID**: IT-AUTH-001
- **観点**: 権限・認可連携
- **実行手段**: pytest
- **理由**: -

### 概要

正しい API キーのリクエストが 3 つのミドルウェアを通過し、MCP SDK とツールまで到達することを確認する。

### 前提条件

- READY 状態のアプリ

### 入力

- `Authorization: Bearer <正しいキー>` を付けた `POST /mcp`（`initialize`、`tools/call` `search_locations` `query=東京`）

### 手順

1. `initialize` を送る
2. `tools/call` を送る
3. MCP 層に届いたことの記録として、`tool_call` ログを確認する

### 期待結果

- どちらも HTTP 200 で、`tools/call` の結果が `is_error=false`、`structured_content.status=ok`
- `event=tool_call` のログが 1 件出ていること（MCP とツール関数まで到達した証拠）
- `event=auth_failed` のログが出ていないこと

## IT-AUTH-002 キーなしで 401

- **ID**: IT-AUTH-002
- **観点**: 権限・認可連携
- **実行手段**: pytest
- **理由**: -

### 概要

`Authorization` ヘッダーがないリクエストが 401 になり、MCP 層・サービス層に届かないことを確認する。

### 前提条件

- READY 状態のアプリ
- ツール関数が呼ばれたかを記録する差し替え（`FlightService.search_flights` など、サービスの各メソッドの呼び出し回数を数える）を入れている

### 入力

- `Authorization` ヘッダーなしの `POST /mcp`（`tools/call` `search_flights`）、`Accept: application/json, text/event-stream`

### 手順

1. リクエストを送る
2. ステータス、ヘッダー、ボディを確認する
3. サービスの呼び出し記録と `tool_call` ログを確認する

### 期待結果

- HTTP 401、ヘッダー `WWW-Authenticate: Bearer`
- ボディが `{"code":"unauthorized","message":"Invalid or missing API key"}`
- サービスのメソッドが 1 回も呼ばれず、`tool_call` ログが出ないこと
- `X-Request-ID` ヘッダーが付くこと

## IT-AUTH-003 不正なキーのパターン

- **ID**: IT-AUTH-003
- **観点**: 権限・認可連携
- **実行手段**: pytest
- **理由**: -

### 概要

誤ったキーの様々な形がすべて 401 になること、ボディに受け取った資格情報が含まれないことを確認する。

### 前提条件

- READY 状態のアプリ

### 入力

次の `Authorization`（または経路）を、それぞれ `POST /mcp`（`tools/list`）に付ける。

- (a) 同じ長さの誤ったキー、(b) 正しいキーの先頭 10 文字、(c) 正しいキーの末尾に 1 文字足したもの、(d) 正しいキーの最後の 1 文字だけ違うもの、(e) `Basic <正しいキー>`、(f) `Bearer`（トークンなし）、(g) 空文字のヘッダー、(h) キーをクエリ文字列 `?api_key=<正しいキー>` にだけ付け、`Authorization` ヘッダーなし、(i) 正しいキーを `X-API-Key` ヘッダーにだけ付ける

### 手順

1. 各入力でリクエストを送る
2. ステータスとボディを確認する

### 期待結果

- すべて HTTP 401、`WWW-Authenticate: Bearer`、ボディが IT-AUTH-002 と同じ
- ボディに、送られたキー・トークンの文字列が含まれないこと
- (d) のように 1 文字しか違わないキーでも、処理時間の違いで結果が変わらず 401 になること（定数時間の比較。時間の測定は行わず、結果が 401 であることだけ確認する）

## IT-AUTH-004 /health は認証不要

- **ID**: IT-AUTH-004
- **観点**: 権限・認可連携
- **実行手段**: pytest
- **理由**: -

### 概要

`/health` が、データの状態（READY / LOADING / FAILED）にかかわらず認証なしで応答し、機密情報を返さないことを確認する。

### 前提条件

- 3 つの状態を作れること（READY: 通常、LOADING: 読み込みを `threading.Event` で停止、FAILED: OAG ファイルなし）

### 入力

- `Authorization` なしの `GET /health`。比較として、誤ったキー付きの `GET /health`

### 手順

1. 3 つの状態それぞれで、キーなし・誤ったキー付きの `GET /health` を呼ぶ
2. ボディを確認する

### 期待結果

- READY: HTTP 200、`status=ok`、`data_date`、`flight_rows`、`location_rows` を含む
- LOADING: HTTP 503、`status=loading`
- FAILED: HTTP 503、`status=error`
- 誤ったキーを付けても 401 にならず、状態に応じた同じ応答になること
- ボディに API キー、ファイルのパス、例外メッセージが含まれないこと
- `auth_failed` ログが出ないこと

## IT-AUTH-005 認証が準備確認より先に判定される

- **ID**: IT-AUTH-005
- **観点**: 状態遷移
- **実行手段**: pytest
- **理由**: -

### 概要

データ読み込み中に、キーのないリクエストには 401、正しいキーのリクエストには 503 を返すこと（準備状況を認証なしで知られないこと）を確認する。

### 前提条件

- LOADING 状態（読み込みを `threading.Event` で停止）

### 入力

- キーなし、誤ったキー、正しいキーの `POST /mcp`（`tools/list`）

### 手順

1. 3 つの入力で順に送る
2. イベントを set して READY にし、正しいキーで再度送る

### 期待結果

- キーなし・誤ったキー: HTTP 401（`not_ready` ではない）
- 正しいキー: HTTP 503、`{"code":"not_ready","message":"Data is still loading"}`
- READY 後の正しいキー: HTTP 200

## IT-AUTH-006 すべての経路・メソッドで認証が必要

- **ID**: IT-AUTH-006
- **観点**: 権限・認可連携
- **実行手段**: pytest
- **理由**: -

### 概要

`/health` 以外のどのパス・メソッドでも、認証なしでは 401 になり、MCP やルーティングの結果が漏れないことを確認する。

### 前提条件

- READY 状態のアプリ

### 入力

- キーなしで: `GET /mcp`、`POST /mcp`、`DELETE /mcp`、`PUT /mcp`、`OPTIONS /mcp`、`GET /`、`GET /unknown`、`GET /docs`
- 比較として、正しいキーで `GET /unknown`、キーなしで `POST /health`

### 手順

1. 各リクエストを送る

### 期待結果

- キーなしのリクエストはすべて HTTP 401（`GET /mcp` が 405 になったり、存在しないパスが 404 になったりしない）
- 正しいキーでの `GET /unknown` は HTTP 404
- キーなしの `POST /health` は HTTP 401 ではなく 404 または 405（認証の除外は `/health` のパス単位で、メソッドによらない。基本設計 3-1）
- `GET /health` 以外で、キーなしで 200 / 404 / 405 が返る経路がないこと

## IT-AUTH-007 WebSocket の接続要求

- **ID**: IT-AUTH-007
- **観点**: 権限・認可連携
- **実行手段**: pytest
- **理由**: -

### 概要

WebSocket のスコープが認証ミドルウェアで拒否され、将来ルートが増えても認証なしで通らないことを確認する。

### 前提条件

- READY 状態のアプリ。ASGI のアプリに直接 WebSocket スコープを渡して接続を試みる（`/mcp` と `/health` と `/unknown`）

### 入力

- WebSocket の接続要求（キーなし、正しいキー付き）

### 手順

1. 各パスと各キーの組み合わせで接続要求を送る
2. アプリが送り返すメッセージ（拒否・クローズ）を確認する

### 期待結果

- キーの有無にかかわらず、接続が確立されず拒否（クローズまたは HTTP 応答での拒否）されること
- MCP SDK に WebSocket のメッセージが渡らないこと
- アプリが例外で落ちないこと（その後の通常の HTTP リクエストが成功する）

## IT-AUTH-008 認証失敗が続いても通常のリクエストを受け付ける

- **ID**: IT-AUTH-008
- **観点**: 冪等性
- **実行手段**: pytest
- **理由**: -

### 概要

アプリ側にはレート制限やロックアウトがないこと（対策は WAF の役割）を確認する。

### 前提条件

- READY 状態のアプリ

### 入力

- 誤ったキーの `POST /mcp` を 100 回連続で送り、その直後に正しいキーの `POST /mcp` を送る

### 手順

1. 100 回の失敗リクエストを送る
2. 正しいキーでツールを呼ぶ

### 期待結果

- 100 回とも HTTP 401（429 や 403 に変わらない）
- 正しいキーのリクエストが HTTP 200 で成功すること
- `auth_failed` ログが 100 件出ていること（件数が間引かれない）

## IT-AUTH-009 auth_failed ログの内容

- **ID**: IT-AUTH-009
- **観点**: ログ・監査
- **実行手段**: pytest
- **理由**: -

### 概要

認証失敗が WARNING で記録され、原因追跡に必要な項目があり、資格情報が含まれないことを確認する。

### 前提条件

- READY 状態。JSON ログを取得できる

### 入力

- 誤ったキー付きの `POST /mcp`、キーなしの `GET /mcp`

### 手順

1. 2 つのリクエストを送る
2. 応答の `X-Request-ID` を控える
3. ログから `event=auth_failed` の行を取り出す

### 期待結果

- 2 件の `auth_failed` があり、いずれも `level=WARNING`
- 各行の `request_id` が、対応する応答の `X-Request-ID` と一致すること
- `path`（または同等の項目）で `/mcp` が分かり、`message` に失敗の種別（ヘッダーなし／不一致など）が読み取れること
- 誤ったキーの文字列、`Authorization` ヘッダーの値が行のどこにも含まれないこと

## IT-LOG-001 request_id の伝播

- **ID**: IT-LOG-001
- **観点**: ログ・監査
- **実行手段**: pytest
- **理由**: -

### 概要

1 回のツール呼び出しで出るすべてのログの `request_id` が、応答の `X-Request-ID` と同じであることを確認する。別スレッドで動くサービス層のログにも伝わることを含む。

### 前提条件

- `LOG_LEVEL=DEBUG`（サービス層・データ層の DEBUG ログを出すため）で READY 状態
- JSON ログを取得できる

### 入力

- `search_flights(origin=東京, destination=ロンドン)`（生の HTTP で送り、応答ヘッダーを読む）

### 手順

1. 呼び出し前にログのバッファを空にする
2. リクエストを送り、応答の `X-Request-ID` を取得する
3. 呼び出し中に出たすべてのログ行を取り出す

### 期待結果

- `X-Request-ID` が UUID v4 の形式
- `event=tool_call`（INFO）、`event=http_request`（INFO）、およびサービス層・データ層の DEBUG ログ（地点の照合、SQL の実行など）のすべてで、`request_id` が `X-Request-ID` と一致すること
- 呼び出し中のログに `request_id=null` の行がないこと
- 呼び出し後に別のログ（例: 次のリクエスト）に同じ `request_id` が引き継がれないこと（リクエストの外のログが `null`）

## IT-LOG-002 並行リクエストの request_id

- **ID**: IT-LOG-002
- **観点**: 排他制御
- **実行手段**: pytest
- **理由**: -

### 概要

複数のリクエストを同時に処理しても、ログの request_id がリクエスト間で混ざらないことを確認する。

### 前提条件

- READY 状態。JSON ログを取得できる

### 入力

- 異なる入力のツール呼び出し 20 件（`search_flights` の `limit` を 1〜20 にして区別する）を同時に送る

### 手順

1. 20 件を `asyncio.gather` で同時に送り、各応答の `X-Request-ID` と入力 `limit` の対応を記録する
2. ログから `event=tool_call` を集め、`request_id` ごとに `arguments.limit` を読む

### 期待結果

- `X-Request-ID` が 20 件すべて異なること
- 各 `tool_call` ログの `request_id` に紐づく `arguments.limit` が、そのリクエストの入力と一致すること
- 1 つの `request_id` に `tool_call` が 1 件だけ対応していること

## IT-LOG-003 tool_call ログの項目

- **ID**: IT-LOG-003
- **観点**: ログ・監査
- **実行手段**: pytest
- **理由**: -

### 概要

ツール呼び出しの結果の種類ごとに、`tool_call` ログの項目とレベルが設計どおりであることを確認する。

### 前提条件

- READY 状態。JSON ログを取得できる

### 入力

- (a) `search_flights(東京, ロンドン)`（5 件）、(b) `search_flights(Atlantis, LHR)`（地点なし）、(c) `search_flights(Portland, LHR)`（あいまい）、(d) `find_connections(TYO, SIN, min=100, max=99)`（業務上の入力不正）、(e) `search_locations(query=Portland)`

### 手順

1. 各入力で呼ぶ
2. 各呼び出しの `tool_call` ログを取り出す

### 期待結果

- 全ケースで `event=tool_call`、`tool`（ツール名）、`arguments`（呼び出しの入力そのもの。省略した項目は既定値で補われた値）、`status`、`duration_ms`（0 以上の整数）、`slow=false`、`request_id`、`timestamp`（ISO 8601 UTC）を含む 1 行 JSON であること
- (a): `level=INFO`、`status=ok`、`result_count` が返した便の件数（5）
- (b): `level=INFO`、`status=location_not_found`
- (c): `level=INFO`、`status=ambiguous_location`
- (d): `level=INFO`、`status=invalid_argument`、`detail` にメッセージ MSG-E002 の内容（`message` は固定の `tool call completed`）
- (e): `status=ok`、`result_count=2`（候補の数）
- `arguments` に API キーや `Authorization` が含まれないこと

### 備考

`result_count` の定義（`limit` で切った後の返却件数か総数か）は各結果モデルの `result_count()` に従う。実装と設計の食い違いがあれば本ケースで検出する。

## IT-LOG-004 スキーマ違反のログ

- **ID**: IT-LOG-004
- **観点**: ログ・監査
- **実行手段**: pytest
- **理由**: -

### 概要

MCP SDK が弾く入力スキーマ違反では、ERROR や CRITICAL が出ない（運用のアラームを鳴らさない）ことを確認する。

### 前提条件

- READY 状態。JSON ログを取得できる

### 入力

- `search_flights(origin=TYO, destination=LON, limit=0)`、`search_flights`（`origin` 省略）

### 手順

1. 2 つの入力で呼ぶ
2. 出力されたログの `level` を集計する

### 期待結果

- 2 件とも `is_error=true`
- `level=ERROR` / `CRITICAL` の行が 0 件
- `event=http_request` のログが出ること（HTTP としては 200 で完了している）

## IT-LOG-005 想定外エラー

- **ID**: IT-LOG-005
- **観点**: ログ・監査
- **実行手段**: pytest
- **理由**: -

### 概要

サービス層で想定外の例外が起きたとき、利用者には `Internal error` だけを返し、詳細はログにだけ残ること、サーバーが引き続き動作することを確認する。

### 前提条件

- `FlightService.search_flights` が `RuntimeError("boom: /secret/path SELECT * FROM flights")` を投げるよう差し替えている（他のツールは通常どおり）

### 入力

- `search_flights(origin=東京, destination=ロンドン)`、続けて `search_locations(query=東京)`

### 手順

1. 生の HTTP で `search_flights` を呼び、応答と `X-Request-ID` を取得する
2. 続けて `search_locations` を呼ぶ
3. ログから `event=tool_error` を探す

### 期待結果

- 1 件目: HTTP 200、`is_error=true`、メッセージが `Internal error. request_id=<X-Request-ID の値>`（MSG-E999）。`/secret/path`、SQL、`RuntimeError`、スタックトレースが応答に含まれないこと
- ログに `level=ERROR`、`event=tool_error`、`error_code=internal_error`、`request_id` が応答と一致、`stack_trace` に `boom` を含む行が 1 件ある
- 2 件目の `search_locations` が成功し、サーバーが動き続けていること
- エラーのログ行にも API キーが含まれないこと

## IT-LOG-006 遅い呼び出し

- **ID**: IT-LOG-006
- **観点**: 性能劣化の兆候
- **実行手段**: pytest
- **理由**: -

### 概要

処理時間が目標を超えたとき、`tool_call` が WARNING になり `slow=true` が付くことを確認する。

### 前提条件

- 遅いとみなす閾値（`SLOW_THRESHOLD_MS`）を 0 ミリ秒近くに差し替える（またはサービスのメソッドに短い待ちを入れる）

### 入力

- `search_locations(query=東京)` と、閾値を元に戻した状態の同じ呼び出し

### 手順

1. 閾値を下げた状態で呼ぶ
2. 閾値を元に戻して呼ぶ

### 期待結果

- 1 回目の `tool_call`: `level=WARNING`、`slow=true`、`duration_ms` が閾値以上。結果自体は成功（`is_error=false`）
- 2 回目の `tool_call`: `level=INFO`、`slow=false`

## IT-LOG-007 準備確認をすり抜けた未読み込み

- **ID**: IT-LOG-007
- **観点**: 状態遷移
- **実行手段**: pytest
- **理由**: -

### 概要

ミドルウェアが READY と判定した直後に状態が変わる競合を再現し、ツール内の `DataNotReadyError` が MSG-E003 の `isError: true` になることを確認する。

### 前提条件

- READY 状態のアプリで、`DataStore.cursor()` が `DataNotReadyError` を投げるよう差し替えている

### 入力

- `search_flights(origin=TYO, destination=LON)`

### 手順

1. 呼び出す
2. ログを確認する

### 期待結果

- HTTP 200、`is_error=true`、メッセージが `Flight data is still loading. Please retry in a few seconds.`（MSG-E003）
- `tool_call` ログが `level=WARNING`、`status=not_ready`
- `ERROR` / `CRITICAL` のログが出ないこと

## IT-LOG-008 http_request ログ

- **ID**: IT-LOG-008
- **観点**: ログ・監査
- **実行手段**: pytest
- **理由**: -

### 概要

HTTP リクエストの完了ログの項目と、`/health` のログレベルが DEBUG であること、CloudFront の ID が記録されることを確認する。

### 前提条件

- 通常のログレベル `INFO` と、`DEBUG` の 2 通りで実施する

### 入力

- `POST /mcp`（`X-Amz-Cf-Id: abc123testcfid` を付ける、付けない）、`GET /health`、キーなしの `POST /mcp`

### 手順

1. `INFO` で 3 種類のリクエストを送る
2. `DEBUG` で同じものを送る
3. `event=http_request` の行を比較する

### 期待結果

- `INFO`: `POST /mcp` の `http_request` に `method=POST`、`path=/mcp`、`status_code=200`、`duration_ms`、`request_id` があり、CloudFront の ID を付けた場合は `cf_id=abc123testcfid`、付けない場合は `cf_id` が空（または null）
- `INFO`: `GET /health` の `http_request` が出ない
- `DEBUG`: `GET /health` の `http_request` が出る
- キーなしの `POST /mcp` は `status_code=401` で記録される

## IT-LOG-009 標準出力が JSON Lines だけで構成される

- **ID**: IT-LOG-009
- **観点**: ログ・監査
- **実行手段**: pytest
- **理由**: -

### 概要

実プロセス（`python -m flight_time_mcp`）で、標準出力が 1 行 1 JSON のログだけで構成され、`print` や uvicorn のアクセスログが混ざらないことを確認する（CloudWatch Logs への送信前提）。

### 前提条件

- サブプロセスを `127.0.0.1` の空きポートで起動できる。環境変数でデータは fixture を指定する。外部通信なし

### 入力

- 起動 → `/health` → 認証なしの `POST /mcp`（401）→ 正しいキーでの `tools/call` → `GET /mcp`（405）→ SIGTERM

### 手順

1. サブプロセスを起動し、標準出力と標準エラーを別々に取得し続ける
2. READY まで待ち、上の入力を順に送る
3. SIGTERM を送って終了を待つ
4. 標準出力の全行を JSON として解析する

### 期待結果

- 標準出力のすべての行が JSON として解析でき、`timestamp`、`level`、`event`、`message` を持つこと
- `event` に `startup`、`data_loaded`、`auth_failed`、`tool_call`、`http_request` が含まれること
- uvicorn のアクセスログ形式の行（`INFO:     127.0.0.1:... "POST /mcp HTTP/1.1"` など）がないこと
- 標準エラーにスタックトレースがないこと
- SIGTERM でプロセスが 10 秒以内に終了すること（グレースフルシャットダウンのあと uvicorn がシグナルを再送するため、終了コードは 0 または -15（シェル上は 143）。ECS では正常停止として扱われる）

## IT-LOG-010 API キーがログに出ない（全経路）

- **ID**: IT-LOG-010
- **観点**: ログ・監査
- **実行手段**: pytest
- **理由**: -

### 概要

起動、正常な呼び出し、認証失敗、入力不正、想定外エラー、DEBUG ログのすべてを通して、API キーと `Authorization` ヘッダーの値がログに出ないことを確認する。

### 前提条件

- `LOG_LEVEL=DEBUG`。サービスの 1 メソッドが想定外の例外を投げる差し替えを、一部のリクエストでだけ有効にできる
- JSON ログを取得できる

### 入力

- 起動（`startup`、`data_loaded`）
- 正しいキーでの正常な呼び出し 4 ツール
- 誤ったキー、キーなしのリクエスト
- 入力不正のツール呼び出し
- 想定外エラー（IT-LOG-005 と同じ差し替え）
- `repr(Settings)` と `str(Settings)` の出力、`Settings` のダンプ

### 手順

1. 上記を順に実行し、取得した全ログを 1 つの文字列にする
2. 次の文字列を全文検索する: 正しいキー、誤ったキー、`Bearer <正しいキー>`、`Bearer <誤ったキー>`

### 期待結果

- 4 つの文字列がどのログ行にも含まれないこと
- 正しいキーが `Settings` の `repr` / `str` / ダンプにも平文で出ないこと
- `Authorization` というキーを持つログ項目（ヘッダーのダンプ）がないこと
- AWS の認証情報（`AWS_ACCESS_KEY_ID` などの値）が出ないこと（環境にダミー値を設定して検索する）

## IT-LOG-011 LOG_LEVEL による出力の違い

- **ID**: IT-LOG-011
- **観点**: 設定値差異
- **実行手段**: pytest
- **理由**: -

### 概要

`LOG_LEVEL` を変えたとき、出力される件数が変わり、重要なログ（WARNING 以上）が落ちないことを確認する。

### 前提条件

- `LOG_LEVEL` を `DEBUG`、`INFO`、`WARNING` の 3 通りでアプリを作る

### 入力

- 各設定で、正常な `search_locations`、誤ったキーのリクエスト（`auth_failed`）、`limit` が範囲外の呼び出しを実行する

### 手順

1. 各設定で同じ操作をする
2. ログの `level` と `event` を集計する

### 期待結果

- `DEBUG`: DEBUG のログ（SQL の ID、照合の段階）を含む
- `INFO`: `tool_call`（INFO）、`http_request`、`data_loaded` が出て、DEBUG が出ない
- `WARNING`: INFO の `tool_call` が出ず、`auth_failed`（WARNING）は出る
- 3 通りとも CRITICAL / ERROR が出ないこと

## IT-LOG-012 全種類の応答に X-Request-ID が付く

- **ID**: IT-LOG-012
- **観点**: ログ・監査
- **実行手段**: pytest
- **理由**: -

### 概要

どの経路の応答にも `X-Request-ID` が付き、エージェントの出力からログを探せることを確認する。

### 前提条件

- READY 状態のアプリ。503 を確認するため、LOADING 状態のアプリも使う

### 入力

- 200（`tools/call`）、401（キーなし）、405（`GET /mcp`）、404（存在しないパス）、400（不正な JSON）、406（Accept 不正）、`GET /health` の 200、LOADING 中の `/health` と `/mcp` の 503

### 手順

1. 各リクエストを送り、`X-Request-ID` を集める

### 期待結果

- すべての応答に `X-Request-ID` があり、UUID v4 の形式であること
- 値がリクエストごとに異なること
- 各応答に対応する `http_request` ログ（`/health` を除く。INFO）が同じ `request_id` で出ていること
