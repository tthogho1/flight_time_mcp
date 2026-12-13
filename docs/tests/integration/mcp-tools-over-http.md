# 結合テスト仕様書: MCP クライアント経由の 4 ツール呼び出し（mcp-tools-over-http）

| 項目 | 内容 |
|---|---|
| 対象機能 | ローカルで動く MCP サーバー一式（`changes/20261201-local-mcp-server/tasklist.md`）。OAG の S3 読み込みは `changes/20261213-duckdb-httpfs-s3/tasklist.md` で DuckDB httpfs による直接読み込みへ変更 |
| 入力設計書 | `docs/specs/basic-design.md` 0.4（1-1 ツール呼び出しの流れ、3-1〜3-5）、`docs/specs/api/openapi.yaml`、`docs/specs/detailed-design.md` 0.3（1-2〜1-7、2-5、5-3、7 章） |
| 作成日 | 2026-12-02（最終更新 2026-12-13: S3 スタブ方式を疑似 S3 サーバーへ変更） |
| ID 接頭辞 | `IT-MCP-nnn` |
| 共通テストデータ | `server-startup.md` の 4 章（DS-OAG、DS-LOC、API キーの固定値）を使う |

## 1. テスト方針

- 検証する連携の流れ: **MCP クライアント → ミドルウェア（RequestContext → ApiKeyAuth → Readiness）→ MCPServer（入力スキーマ検証）→ ツール関数 → ToolRuntime（別スレッド実行）→ サービス（LocationResolver / FlightService / ConnectionService）→ DuckDB（SQL）→ 結果モデル → `structured_content` ＋ `content`**。
- 確認の主眼は、結合点で壊れやすいもの。(1) HTTP / JSON-RPC / pydantic のシリアライズ（`structured_content`、`is_error`、`output_schema`）、(2) 地点の解決結果が各ツールの検索条件に正しく渡ること、(3) 入力不正・業務エラー・想定外エラーの返し方の使い分け、(4) 別スレッド実行と DuckDB のカーソルが並行呼び出しで壊れないこと。
- 単体テストで担保済みで、ここでは重複させないもの: `normalize_text` の個別の正規化、SQL の個別の結果（代表的な区間だけ確認する）、`row_to_flight` の個別の変換。
- 期待値は `server-startup.md` 4 章のデータから導かれる値を使う。結果の確認は常に `structured_content` を正とし、`content`（JSON テキスト）が同じ内容であることは IT-MCP-004 で一度だけ確認する。
- 認証の網羅（401 の各種パターン）、ログの内容、想定外エラー（Internal error）の返し方は `auth-and-logging.md` で扱う。本書のケースは正しい API キーを付けて実施する。

## 2. テスト対象範囲

| 区分 | 内容 |
|---|---|
| 実接続する | `create_app` 全体、MCP SDK（`MCPServer`、Streamable HTTP、ステートレス・JSON 応答）、`ToolRuntime`、サービス 3 つ、`DataStore`、DuckDB、MCP クライアント（`mcp.client.streamable_http.streamable_http_client` ＋ `httpx2.AsyncClient`） |
| スタブにする | 通常のケースはなし（S3 は使わずローカルの Parquet を読む。S3 経由の起動失敗は `server-startup.md`）。IT-MCP-033 だけ、`127.0.0.1` のエフェメラルポートで動く疑似 S3 サーバー（S3 互換の最小 HTTP サーバー。パス形式、HEAD と Range 付き GET に応答）を使い、DuckDB の httpfs に HTTP で読ませる。実 S3 には接続しない |
| 対象外 | CloudFront / ALB 経由の動作、性能（総合テストの `-m aws`）、本物のデータ件数 |

## 3. テスト環境方針

- 実行手段はすべて `pytest`（画面がないため playwright は使わない）。外部ネットワークに接続しない（IT-MCP-033 の疑似 S3 サーバーが待ち受ける `127.0.0.1` のループバックは対象外）。
- 既定の接続方式は **ASGI トランスポート**（`httpx2.ASGITransport(app=app)` を `httpx2.AsyncClient` に渡し、`Authorization: Bearer <正しいキー>` を既定ヘッダーにする）。lifespan を実行し、READY になってからテストを始める（`/health` が 200 になるまでポーリング。最大 10 秒）。
- IT-MCP-002 だけは、`127.0.0.1` の空きポートで uvicorn を実際に起動し、実ソケットで接続する。
- アプリはテストごとに `create_app()` で作り直す（`session_manager.run()` は 1 回しか呼べないため）。起動コストを避けるため、読み取り専用のテストはモジュール単位のフィクスチャで共有してよいが、状態を変える差し替えをするケース（IT-MCP-033 など）は共有しない。
- IT-MCP-033 の疑似 S3 サーバーは `fake_s3` フィクスチャ（`tests/integration/helpers.py` の `FakeS3`）が起動・停止する。詳細（`OagLoader.prepare_source` を包んで本物の設定を実行・記録したうえで、同名のシークレットを `ENDPOINT`＝疑似サーバー、`URL_STYLE` path、`USE_SSL` false で作り直す方式、ダミーの `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY` の環境変数設定）は `server-startup.md` 3 章と IT-START-011 に従う。
- 後始末: クライアントを閉じ、lifespan を終了し、疑似 S3 サーバーを停止する。差し替えは `monkeypatch` で元に戻す。

## 4. テストデータ方針

- `server-startup.md` 4 章の DS-OAG（23 行）と DS-LOC を使う。次のケースが使う主な値は同章の早見表に定義済み。
  - 東京→ロンドン直行便（5 便）の並び順・集計、東京→シンガポールの乗り継ぎ（R1〜R6）、ロンドン→シンガポール（直行も乗り継ぎもなし）、あいまいな「Portland」、「ロンドン」の手作業の別名の優先。
- 地点の指定名は、コード（`TYO`、`HND`）、日本語（「東京」「ロンドン」）、英語（`Tokyo`）、全角（`ＨＮＤ`）を使い分ける。
- すべてのケースは読み取り専用で、データを変更しない。再実行しても結果は変わらない。

---

## 5. テストケース一覧

| ID | 観点 | 実行手段 | 内容 |
|---|---|---|---|
| IT-MCP-001 | データ形式整合性 | pytest | initialize と tools/list、ツールの入力・出力スキーマ |
| IT-MCP-002 | 設定値差異 | pytest | 実ソケット（uvicorn）での接続 |
| IT-MCP-003 | 設定値差異 | pytest | ステートレス動作（セッション不要） |
| IT-MCP-004 | データ形式整合性 | pytest | JSON 応答と `content` / `structured_content` の一致 |
| IT-MCP-005 | 複数機能連携 | pytest | search_flights の基本（地点解決→SQL→並び順） |
| IT-MCP-006 | 複数機能連携 | pytest | include_stops の切り替え |
| IT-MCP-007 | 複数機能連携 | pytest | carrier と limit（total_count との関係） |
| IT-MCP-008 | バリデーションエラー伝播 | pytest | search_flights の入力不正 |
| IT-MCP-009 | 正常系シナリオ | pytest | 直行便がない区間（isError にならない） |
| IT-MCP-010 | バリデーションエラー伝播 | pytest | 地点が見つからない |
| IT-MCP-011 | バリデーションエラー伝播 | pytest | 地点が 1 つに決まらない |
| IT-MCP-012 | 複数機能連携 | pytest | get_flight_time の集計 |
| IT-MCP-013 | 正常系シナリオ | pytest | get_flight_time で直行便が 0 件 |
| IT-MCP-014 | 複数機能連携 | pytest | get_flight_time の空港どうしの指定 |
| IT-MCP-015 | 複数機能連携 | pytest | search_locations のコード照合（都市優先・全角） |
| IT-MCP-016 | 複数機能連携 | pytest | search_locations の名前照合（完全→前方→部分） |
| IT-MCP-017 | 複数機能連携 | pytest | 手作業の別名の優先 |
| IT-MCP-018 | バリデーションエラー伝播 | pytest | search_locations の limit・長さ・空文字 |
| IT-MCP-019 | 正常系シナリオ | pytest | find_connections の基本（R1〜R6） |
| IT-MCP-020 | 複数機能連携 | pytest | 乗り継ぎ時間の境界値（最短・最長） |
| IT-MCP-021 | 複数機能連携 | pytest | 乗り継ぎの除外規則 |
| IT-MCP-022 | 正常系シナリオ | pytest | 乗り継ぎの note（直行便あり・ルートなし） |
| IT-MCP-023 | バリデーションエラー伝播 | pytest | find_connections の入力不正と空港の重なり |
| IT-MCP-024 | 複数機能連携 | pytest | find_connections で地点が解決できない |
| IT-MCP-025 | 複数機能連携 | pytest | find_connections の limit と total_count |
| IT-MCP-026 | データ形式整合性 | pytest | すべての結果が output_schema に適合する |
| IT-MCP-027 | バリデーションエラー伝播 | pytest | 入力に SQL を含めても影響しない |
| IT-MCP-028 | バリデーションエラー伝播 | pytest | JSON-RPC の形式不正・未知のメソッド・Accept 不正 |
| IT-MCP-029 | バージョン互換性 | pytest | GET /mcp が 405 |
| IT-MCP-030 | データ形式整合性 | pytest | 通知（202）と ping |
| IT-MCP-031 | 設定値差異 | pytest | ALB 相当の Host ヘッダーで 421 にならない |
| IT-MCP-032 | 排他制御 | pytest | 並行呼び出しの結果が逐次実行と同じ |
| IT-MCP-033 | API-外部サービス連携 | pytest | リクエスト処理中に S3・ネットワークへアクセスしない |

## IT-MCP-001 initialize と tools/list

- **ID**: IT-MCP-001
- **観点**: データ形式整合性
- **実行手段**: pytest
- **理由**: -

### 概要

MCP クライアントで初期化し、4 ツールの名前・説明・入力スキーマ・出力スキーマが設計どおりに公開されることを確認する。

### 前提条件

- READY 状態の ASGI クライアント

### 入力

- なし（`initialize` に続いて `tools/list`）

### 手順

1. MCP クライアントのセッションを初期化する
2. サーバー情報を取得する
3. ツール一覧を取得する
4. 各ツールの `input_schema`、`output_schema`、`description` を取り出す

### 期待結果

- サーバー名が `flight-time-mcp`
- ツールが `search_flights`、`get_flight_time`、`search_locations`、`find_connections` の 4 つだけ
- 全ツールの `output_schema` が空でなく、結果の `status`・`data_date`・`note` を含む
- 入力スキーマの制約が基本設計 3-3 と一致すること: `origin` / `destination` / `query` は 1〜100 文字、`search_flights.limit` は 1〜200（既定 50）、`search_locations.limit` は 1〜50（既定 10）、`find_connections.limit` は 1〜50（既定 10）、`min_connection_minutes` は 0〜1440（既定 60）、`max_connection_minutes` は 0〜1440（既定 360）、`carrier` は英数字 2 文字
- `description` が英語で、「データは 2023-01-05 の 1 日分で日付を指定できない」「地点はコードまたは日本語・英語の名前で指定できる」を含み、`search_flights` と `get_flight_time` では「直行便がなければ `find_connections` を使う」を含むこと

## IT-MCP-002 実ソケットでの接続

- **ID**: IT-MCP-002
- **観点**: 設定値差異
- **実行手段**: pytest
- **理由**: -

### 概要

ASGI の内部呼び出しではなく、実際に TCP で待ち受けた uvicorn に MCP クライアントで接続し、ローカルで動かす場合と同じ経路で動作することを確認する。

### 前提条件

- `127.0.0.1` の空きポートで uvicorn を起動できること（`access_log=False`）
- 外部ネットワークには接続しない

### 入力

- `search_locations`（`query=羽田`）

### 手順

1. uvicorn を別スレッドまたは別タスクで起動し、`/health` が 200 になるまで待つ
2. `streamable_http_client(http://127.0.0.1:<port>/mcp, http_client=<API キー付きの httpx2.AsyncClient>)` で接続する
3. 初期化し、ツール一覧を取得し、`search_locations` を呼ぶ
4. uvicorn を停止する

### 期待結果

- 初期化・一覧取得・ツール呼び出しがすべて成功すること
- `search_locations` の結果が `is_error=false`、`structured_content.status=ok`、候補に HND（`type=airport`）を含むこと
- 標準出力に uvicorn のアクセスログの行（JSON でない行）が出ないこと
- 停止が正常に完了し、ポートが解放されること

## IT-MCP-003 ステートレス動作

- **ID**: IT-MCP-003
- **観点**: 設定値差異
- **実行手段**: pytest
- **理由**: -

### 概要

セッションを保持しない設計のため、`initialize` なしの `tools/call` や、別のクライアントからの続きの呼び出しが成功することを確認する。

### 前提条件

- READY 状態の ASGI クライアント

### 入力

- `POST /mcp` の `tools/call`（`search_locations`、`query=TYO`）を生の HTTP で送る。ヘッダーは `Accept: application/json, text/event-stream`、`Content-Type: application/json`、`Authorization: Bearer <正しいキー>`

### 手順

1. `initialize` を送らずに `tools/call` を送る
2. 別の新しいクライアントを作り、手順 1 と同じリクエストをもう一度送る
3. 応答ヘッダーを確認する

### 期待結果

- どちらも HTTP 200 で、`result.isError=false`、`structuredContent.status=ok`
- `Mcp-Session-Id` ヘッダーが応答に付かないこと
- 2 回目が 1 回目の状態に依存せず同じ結果になること

### 備考

SDK のバージョン更新で `initialize` が必須になった場合は、本ケースの前提を見直す（設計は `stateless_http=True`）。

## IT-MCP-004 JSON 応答と content の一致

- **ID**: IT-MCP-004
- **観点**: データ形式整合性
- **実行手段**: pytest
- **理由**: -

### 概要

応答が SSE ではなく JSON で返ること、`content`（テキスト）と `structuredContent` が同じ内容であることを確認する。

### 前提条件

- READY 状態

### 入力

- `tools/call` `search_flights`（`origin=東京`、`destination=ロンドン`）を生の HTTP で送る

### 手順

1. リクエストを送り、応答ヘッダーとボディを取得する
2. `result.content[0].text` を JSON として解析する
3. `result.structuredContent` と比較する

### 期待結果

- `Content-Type` が `application/json`（`text/event-stream` ではない）
- `content` の種別がテキストで、解析した JSON が `structuredContent` と完全に一致すること
- `data_date` が文字列 `2023-01-05` で返ること（日付がシリアライズで欠損・変形しない）
- 文字化けがないこと（日本語名「東京」「ロンドン」を含む `origin.name_ja` / `destination.name_ja` が復元できる）

## IT-MCP-005 search_flights の基本

- **ID**: IT-MCP-005
- **観点**: 複数機能連携
- **実行手段**: pytest
- **理由**: -

### 概要

日本語の地点名が都市に解決され、都市に属する全空港を対象にした便一覧が、並び順どおり正しい項目で返ることを確認する。

### 前提条件

- READY 状態

### 入力

- `search_flights`（`origin=東京`、`destination=ロンドン`）

### 手順

1. MCP クライアントで `call_tool` を実行する
2. `structured_content` を取り出す

### 期待結果

- `is_error=false`、`status=ok`、`data_date=2023-01-05`、`note` が空文字
- `origin` が `type=city`、`code=TYO`、`airports=[HND,NRT]`（順序は不問）、`name_ja=東京`。`destination` が `type=city`、`code=LON`、`name_ja=ロンドン`。`candidates` が空
- `total_count=5`、`flights` の便名が JL43、NH205、NH207、BA6、NH201 の順（出発時刻順、同時刻は所要時間の短い順）
- JL43 が `carrier=JL`、`flight_number=JL43`、`origin_airport=HND`、`destination_airport=LHR`、`departure_time=09:35`、`arrival_time=15:00`、`arrival_day_offset=0`、`duration_minutes=865`、`stops=0`、`via_airports=[]`、`codeshares=[BA4603,LA8911]`
- 除外対象の便（JL9001〜JL9006）が一覧に出ないこと

## IT-MCP-006 include_stops の切り替え

- **ID**: IT-MCP-006
- **観点**: 複数機能連携
- **実行手段**: pytest
- **理由**: -

### 概要

`include_stops` で経由便の有無が切り替わることを確認する。

### 前提条件

- READY 状態

### 入力

- `search_flights`（`origin=TYO`、`destination=LON`、`include_stops` = (a) 未指定、(b) `true`）

### 手順

1. (a) と (b) をそれぞれ呼ぶ
2. 便の一覧を比較する

### 期待結果

- (a): `total_count=5`、すべて `stops=0`
- (b): `total_count=6`。追加の 1 便が NH203（NRT→LHR）で `stops=1`、`via_airports=[HKG]`、`duration_minutes=960`、`arrival_time=19:00`、並びは出発時刻順で最後

## IT-MCP-007 carrier と limit

- **ID**: IT-MCP-007
- **観点**: 複数機能連携
- **実行手段**: pytest
- **理由**: -

### 概要

航空会社の絞り込みと件数の上限が、SQL に正しく渡り、`total_count` が上限で切る前の総数になることを確認する。

### 前提条件

- READY 状態

### 入力

- (a) `search_flights(origin=TYO, destination=LON, carrier=jl)`（小文字）
- (b) `search_flights(origin=TYO, destination=LON, limit=2)`
- (c) `search_flights(origin=TYO, destination=LON, limit=1)` と `limit=200`（境界）

### 手順

1. (a)〜(c) をそれぞれ呼ぶ

### 期待結果

- (a): `total_count=1`、`flights` が JL43 のみ（小文字の `jl` が大文字として扱われる）
- (b): `flights` の長さが 2（JL43、NH205）、`total_count=5`
- (c): `limit=1` で 1 件、`limit=200` で 5 件が返り、どちらも `is_error=false`

## IT-MCP-008 search_flights の入力不正

- **ID**: IT-MCP-008
- **観点**: バリデーションエラー伝播
- **実行手段**: pytest
- **理由**: -

### 概要

スキーマ違反・範囲外・空文字が `isError: true` の `tools/call` 結果として返り、HTTP は 200 のままであること、メッセージに項目名が含まれることを確認する。

### 前提条件

- READY 状態

### 入力

- (a) `limit=0`、(b) `limit=201`、(c) `carrier=J`（1 文字）、(d) `carrier=JL1`（3 文字）、(e) `origin` を省略、(f) `limit="abc"`（型違反）、(g) `origin=""`、(h) `origin="   "`（空白のみ）、(i) `origin` が 101 文字、(j) `origin` が 100 文字（実在しない英字 100 文字）
- すべて `destination=LHR` を付ける（(e) 以外は `origin` も付ける）

### 手順

1. 各入力で `search_flights` を呼ぶ
2. HTTP ステータスと `is_error`、本文を確認する

### 期待結果

- (a)〜(i): HTTP 200 で `is_error=true`。メッセージに、問題の項目名（`limit`、`carrier`、`origin`）が含まれること
- (h) のメッセージが `"origin" must not be empty.`（MSG-E001）であること
- (j): `is_error=false`、`status=location_not_found`（長さ 100 は受理される）
- いずれも結果に内部情報（SQL、ファイルパス、スタックトレース）が含まれないこと

## IT-MCP-009 直行便がない区間

- **ID**: IT-MCP-009
- **観点**: 正常系シナリオ
- **実行手段**: pytest
- **理由**: -

### 概要

直行便がない区間は、エラーではなく空の一覧と案内の `note` で返ることを確認する。

### 前提条件

- READY 状態

### 入力

- `search_flights(origin=TYO, destination=SIN)`、および同じ区間で `include_stops=true`

### 手順

1. 両方を呼ぶ

### 期待結果

- 両方とも `is_error=false`、`status=ok`、`total_count=0`、`flights=[]`
- `include_stops=false` の結果の `note` が `No nonstop flights found for this route. Try find_connections, or search_flights with include_stops=true.`（MSG-N001）
- `include_stops=true` の結果の `note` が MSG-N001 を含まないこと

## IT-MCP-010 地点が見つからない

- **ID**: IT-MCP-010
- **観点**: バリデーションエラー伝播
- **実行手段**: pytest
- **理由**: -

### 概要

存在しない地点を指定した場合、検索を実行せず、`isError: false` で `status` により知らせることを確認する。

### 前提条件

- READY 状態

### 入力

- (a) `search_flights(origin=Atlantis, destination=LHR)`、(b) `search_flights(origin=TYO, destination=Atlantis)`、(c) `get_flight_time(origin=ZZZ, destination=LHR)`（3 文字の存在しないコード）

### 手順

1. (a)〜(c) を呼ぶ

### 期待結果

- すべて `is_error=false`、`status=location_not_found`、`flights=[]`（`get_flight_time` は集計項目が null）
- 見つからなかった側の `origin` / `destination` が `type=null`、`code=null`、`input` に入力値が入り、もう一方は解決結果を保持すること
- `note` が `Location not found: "Atlantis". Use search_locations to look it up.`（MSG-N004）の形式で、入力値を含むこと

## IT-MCP-011 地点が 1 つに決まらない

- **ID**: IT-MCP-011
- **観点**: バリデーションエラー伝播
- **実行手段**: pytest
- **理由**: -

### 概要

同名の地点が複数あるとき、検索を実行せず候補を返すことを確認する。

### 前提条件

- READY 状態

### 入力

- `search_flights(origin=Portland, destination=LHR)`、`find_connections(origin=Portland, destination=LHR)`

### 手順

1. 両方を呼ぶ

### 期待結果

- `is_error=false`、`status=ambiguous_location`、`flights=[]`（`routes=[]`）
- `origin.candidates` に PDX と PWM の 2 件（`type=city`、`match=exact`）が入り、`origin.code` は null
- `note` が `Location "Portland" is ambiguous. Choose one of the candidates and retry with its code.`（MSG-N005）
- `candidates` の件数が 10 を超えないこと

## IT-MCP-012 get_flight_time の集計

- **ID**: IT-MCP-012
- **観点**: 複数機能連携
- **実行手段**: pytest
- **理由**: -

### 概要

直行便の最短・最長・中央値・最短の便・空港ペア別の内訳が、集計 SQL 3 本の結果を正しく統合して返ることを確認する。

### 前提条件

- READY 状態

### 入力

- `get_flight_time(origin=東京, destination=ロンドン)`

### 手順

1. ツールを呼ぶ

### 期待結果

- `status=ok`、`nonstop_flight_count=5`、`min_duration_minutes=865`、`max_duration_minutes=870`、`median_duration_minutes=865`
- `fastest_flight.flight_number=JL43`（最短が同じ 865 の 3 便のうち出発が最も早い）
- `by_airport_pair` が 2 件。1 件目が HND→LHR（便数 3、最短 865、最長 870、中央値 865）、2 件目が NRT→LHR（便数 2、最短 865、最長 870、中央値 868。867.5 を四捨五入）。便数の多い順
- 経由便 NH203（`stops=1`）が集計に含まれないこと

## IT-MCP-013 get_flight_time で直行便が 0 件

- **ID**: IT-MCP-013
- **観点**: 正常系シナリオ
- **実行手段**: pytest
- **理由**: -

### 概要

直行便がない区間で、集計項目が null になり、案内が付くことを確認する。

### 前提条件

- READY 状態

### 入力

- `get_flight_time(origin=TYO, destination=SIN)`

### 手順

1. ツールを呼ぶ

### 期待結果

- `is_error=false`、`status=ok`、`nonstop_flight_count=0`
- `min_duration_minutes`、`max_duration_minutes`、`median_duration_minutes`、`fastest_flight` がすべて null、`by_airport_pair=[]`
- `note` が MSG-N001

## IT-MCP-014 get_flight_time の空港どうしの指定

- **ID**: IT-MCP-014
- **観点**: 複数機能連携
- **実行手段**: pytest
- **理由**: -

### 概要

空港コードどうしの指定でも空港ペア別の内訳が 1 件入ることを確認する。

### 前提条件

- READY 状態

### 入力

- `get_flight_time(origin=HND, destination=LHR)`

### 手順

1. ツールを呼ぶ

### 期待結果

- `origin.type=airport`、`origin.airports=[HND]`、`destination.type=airport`
- `nonstop_flight_count=3`、`min=865`、`max=870`、`median=865`
- `by_airport_pair` が 1 件（HND→LHR、便数 3）

## IT-MCP-015 search_locations のコード照合

- **ID**: IT-MCP-015
- **観点**: 複数機能連携
- **実行手段**: pytest
- **理由**: -

### 概要

英字 3 文字はコードとして先に照合され、都市コードが空港コードより優先されること、全角・大文字小文字が正規化されることを確認する。

### 前提条件

- READY 状態

### 入力

- (a) `TYO`、(b) `hnd`、(c) `ＨＮＤ`（全角）、(d) `HOU`、(e) `xyz`（存在しない 3 文字）

### 手順

1. 各入力で `search_locations` を呼ぶ

### 期待結果

- (a): 候補 1 件、`type=city`、`code=TYO`、`city_code=TYO`、`airports=[HND,NRT]`、`match=code`、`country=JP`
- (b)(c): 候補 1 件、`type=airport`、`code=HND`、`city_code=TYO`、`airports=[HND]`、`match=code`、`departure_flight_count=9`
- (d): 候補 1 件で `type=city`、`code=HOU`、`airports` に IAH と HOU の両方が入ること（空港 HOU ではなく都市 HOU として扱う）
- (e): `status=ok`、`candidates=[]`（`isError` ではない。名前としても一致しない）

## IT-MCP-016 search_locations の名前照合

- **ID**: IT-MCP-016
- **観点**: 複数機能連携
- **実行手段**: pytest
- **理由**: -

### 概要

名前の照合が完全一致 → 前方一致 → 部分一致の順に段階的に行われ、上の段階で見つかれば下の段階は見ないこと、空港と都市が同じ都市にまとめられることを確認する。

### 前提条件

- READY 状態

### 入力

- (a) `東京`、(b) `Tokyo`、(c) `成田`、(d) `tok`、(e) `kyo`、(f) `京`（1 文字、前方にも当たらない）、(g) `new`

### 手順

1. 各入力で `search_locations` を呼ぶ

### 期待結果

- (a)(b): 候補 1 件（TYO、`type=city`、`match=exact`）。空港 HND は含まれない（完全一致が見つかったので前方・部分は見ない。都市と空港が両方当たっても都市にまとまる）
- (c): 候補 1 件で `NRT`（`type=airport`、`match=exact`、`city_code=TYO`）。都市 TYO に解決されないこと
- (d): 前方一致で TYO 1 件（`match=prefix`。空港 HND の別名も当たるが都市に統合される）
- (e): 部分一致で TYO 1 件（`match=partial`）
- (f): `status=ok`、`candidates=[]`（部分一致は 2 文字以上のみ）
- (g): NYC と DEL の 2 件（`match=prefix`）。手作業の別名による絞り込みが前方一致では行われないこと

## IT-MCP-017 手作業の別名の優先

- **ID**: IT-MCP-017
- **観点**: 複数機能連携
- **実行手段**: pytest
- **理由**: -

### 概要

完全一致の段階に限り、手作業の別名で当たった候補だけが残り、それ以外では絞り込まれないことを確認する。あわせて、検索系ツールの `origin` / `destination` にも同じ規則が使われることを確認する。

### 前提条件

- READY 状態

### 入力

- (a) `search_locations(query=ロンドン)`、(b) `search_locations(query=London)`、(c) `search_flights(origin=ロンドン, destination=東京)`

### 手順

1. (a)〜(c) を呼ぶ

### 期待結果

- (a): 候補が LON の 1 件のみ（YXU が外される）
- (b): 候補が LON と YXU の 2 件（`London` には手作業の別名がないため絞り込まれない）
- (c): `origin.code=LON`、`status=ok`（あいまい扱いにならない）。LHR 発の便がないため、空の一覧と MSG-N001 の `note`

## IT-MCP-018 search_locations の入力境界

- **ID**: IT-MCP-018
- **観点**: バリデーションエラー伝播
- **実行手段**: pytest
- **理由**: -

### 概要

`limit`、文字数、空文字の境界と、結果の並び順・件数の上限を確認する。

### 前提条件

- READY 状態

### 入力

- (a) `query=port` で `limit=1`、(b) `query=port` で `limit=50`、(c) `limit=0`、(d) `limit=51`、(e) `query=""`、(f) `query="　"`（全角空白）、(g) `query` が 101 文字、(h) `query=port`（`limit` 省略）

### 手順

1. 各入力で呼ぶ

### 期待結果

- (a): 候補 1 件（PDX。一致の種類が同じなら出発便数の多い順、さらにコード順）
- (b)(h): 候補が PDX、PWM の 2 件（`match=prefix`）
- (c)(d)(g): `is_error=true`、メッセージに `limit` または `query` が含まれる
- (e)(f): `is_error=true`、メッセージが `"query" must not be empty.`（MSG-E001）。全角空白が正規化されて空と判定されること

## IT-MCP-019 find_connections の基本

- **ID**: IT-MCP-019
- **観点**: 正常系シナリオ
- **実行手段**: pytest
- **理由**: -

### 概要

1 回乗り継ぎのルートが、2 区間の便・乗り継ぎ時間・総所要時間・出発/到着・日のずれを含めて正しく組み立てられ、並び順どおりに返ることを確認する。

### 前提条件

- READY 状態

### 入力

- `find_connections(origin=TYO, destination=SIN)`（最短・最長・件数は既定値）

### 手順

1. ツールを呼ぶ
2. `routes` の各項目を確認する

### 期待結果

- `status=ok`、`total_count=6`、`routes` が 6 件
- 総所要時間の短い順に R1（570）、R3（575）、R6（630）、R4（690）、R5（755）、R2（870）
- R1: `first_leg.flight_number=CX501`（HND→HKG）、`second_leg.flight_number=SQ891`（HKG→SIN）、`connection_airport=HKG`、`connection_minutes=60`、`total_duration_minutes=570`（270＋60＋240）、`departure_time=08:00`、`arrival_time=16:30`、`arrival_day_offset=0`
- R3: `connection_minutes=60`、`total_duration_minutes=575`、`arrival_day_offset=1`（1 区間目が翌日着）
- R4: `connection_minutes=180`、`arrival_day_offset=1`（乗り継ぎ中に 0 時をまたぐ）
- 各ルートで `total_duration_minutes = first_leg.duration_minutes + connection_minutes + second_leg.duration_minutes` が成り立つこと
- 各 `first_leg` / `second_leg` が `Flight` と同じ項目（`stops=0` など）を持つこと

## IT-MCP-020 乗り継ぎ時間の境界値

- **ID**: IT-MCP-020
- **観点**: 複数機能連携
- **実行手段**: pytest
- **理由**: -

### 概要

乗り継ぎ時間の最短・最長がちょうどの場合と 1 分外れた場合、および 1 日足して成立するケースを確認する。

### 前提条件

- READY 状態

### 入力

- (a) 既定値（最短 60・最長 360）、(b) `min_connection_minutes=61`、(c) `max_connection_minutes=359`、(d) `min_connection_minutes=60, max_connection_minutes=1440`、(e) `min_connection_minutes=60, max_connection_minutes=60`
- すべて `origin=TYO, destination=SIN`

### 手順

1. 各入力で呼び、`routes` を確認する

### 期待結果

- (a): R1（乗り継ぎ 60 分ちょうど）と R2（360 分ちょうど）が含まれる
- (b): R1 と R3 が含まれない（60 分では 61 分に満たず、1 日足すと最長 360 を超えるため）。R6 など 61 分以上のルートは残る
- (c): R2 が含まれない（360 分が最長 359 を超える）。R1 は残る
- (d): CX505→SQ897（到着 00:30 に出発 00:30。差が 0 分で最短 60 分に満たないため 1440 分足して成立）が `connection_minutes=1440`、`arrival_day_offset=2` で含まれる。どのルートも `connection_minutes` が 1440 を超えないこと
- (e): R1 と R3 だけが返る（乗り継ぎ 60 分のもの）
- (a)〜(e) のどれにも CX503→SQ893（差 55 分で最短 60 分に満たず、1 日足すと 1495 分で最長を超える）が含まれないこと

## IT-MCP-021 乗り継ぎの除外規則

- **ID**: IT-MCP-021
- **観点**: 複数機能連携
- **実行手段**: pytest
- **理由**: -

### 概要

乗り継ぎに使えない組み合わせ（経由便・同じ便名・出発地側の空港での乗り継ぎ）が結果に出ないことを確認する。

### 前提条件

- READY 状態

### 入力

- (a) `find_connections(origin=TYO, destination=SIN)`、(b) `find_connections(origin=TYO, destination=LON)`

### 手順

1. 両方を呼び、すべての `routes` の 2 区間の便名を集める

### 期待結果

- (a): `JL707`（`stops=1` の HND→HKG）と `SQ899`（`stops=1` の HKG→SIN）がどのルートにも現れない。1 区間目 CX501 と 2 区間目 CX501（同じ便名）の組み合わせがない
- (b): NH203 の NRT→HKG と NH203 の HKG→LHR の組み合わせ（同じ便名）がない。JL1（HND→NRT）と NH201（NRT→LHR）の組み合わせ（乗り継ぎ空港 NRT が出発地 TYO の空港）がない。NH203 の経由便（NRT→LHR、`stops=1`）が区間として使われない
- すべてのルートで `connection_airport` が出発地・到着地の空港のいずれでもないこと

## IT-MCP-022 乗り継ぎの note

- **ID**: IT-MCP-022
- **観点**: 正常系シナリオ
- **実行手段**: pytest
- **理由**: -

### 概要

直行便がある区間でも乗り継ぎを探索し、案内の `note` を付けること、ルートがない場合の案内に指定した範囲が入ることを確認する。

### 前提条件

- READY 状態

### 入力

- (a) `find_connections(origin=TYO, destination=LON)`、(b) `find_connections(origin=LON, destination=SIN)`、(c) `find_connections(origin=LON, destination=SIN, min_connection_minutes=30, max_connection_minutes=120)`、(d) `find_connections(origin=TYO, destination=SIN)`

### 手順

1. 各入力で呼ぶ

### 期待結果

- (a): `status=ok`、`is_error=false`、`total_count=2`（CX501＋BA27 の乗り継ぎ 180 分・総所要 1230、CX501＋NH203 の乗り継ぎ 330 分・総所要 1380。この順）、`note` が `Nonstop flights exist for this route. Use search_flights to list them.`（MSG-N002）
- (b): `total_count=0`、`routes=[]`、`note` が `No connections found within 60-360 minutes. Try widening the connection window.`（MSG-N003）
- (c): `note` が `No connections found within 30-120 minutes. ...`（指定した範囲が入る）
- (d): `note` が空文字（直行便がなく、ルートがある）

## IT-MCP-023 find_connections の入力不正と空港の重なり

- **ID**: IT-MCP-023
- **観点**: バリデーションエラー伝播
- **実行手段**: pytest
- **理由**: -

### 概要

乗り継ぎ時間の範囲の矛盾、範囲外の値、出発地と到着地の空港の重なりが `isError: true` になることを確認する。

### 前提条件

- READY 状態

### 入力

- (a) `min=100, max=99`、(b) `min=100, max=100`（境界、有効）、(c) `min=-1`、(d) `min=1441`、(e) `max=1441`、(f) `limit=0`、(g) `limit=51`、(h) `origin=TYO, destination=HND`、(i) `origin=HND, destination=HND`、(j) `origin=TYO, destination=NYC`（有効）
- 指定のない項目は既定値（地点は特に断らなければ TYO→SIN）

### 手順

1. 各入力で呼ぶ

### 期待結果

- (a): `is_error=true`、メッセージが `min_connection_minutes (100) must be less than or equal to max_connection_minutes (99).`（MSG-E002）
- (b): `is_error=false`
- (c)(d)(e)(f)(g): `is_error=true`、メッセージに該当の項目名が含まれる
- (h)(i): `is_error=true`、メッセージが `Origin and destination resolve to overlapping airports (...)`（MSG-E004）で始まり、重なる空港コードを含む
- (j): `is_error=false`（`status=ok`）
- いずれも HTTP 200

## IT-MCP-024 find_connections で地点が解決できない

- **ID**: IT-MCP-024
- **観点**: 複数機能連携
- **実行手段**: pytest
- **理由**: -

### 概要

出発地または到着地が解決できない場合、探索せずに `status` で知らせることを確認する。

### 前提条件

- READY 状態

### 入力

- (a) `origin=Atlantis, destination=SIN`、(b) `origin=Portland, destination=SIN`、(c) `origin=TYO, destination=Atlantis`

### 手順

1. 各入力で呼ぶ

### 期待結果

- (a)(c): `is_error=false`、`status=location_not_found`、`routes=[]`、`total_count=0`、MSG-N004 の `note`
- (b): `status=ambiguous_location`、`routes=[]`、`origin.candidates` に PDX・PWM

## IT-MCP-025 find_connections の limit と total_count

- **ID**: IT-MCP-025
- **観点**: 複数機能連携
- **実行手段**: pytest
- **理由**: -

### 概要

件数の上限で切っても `total_count` は総数のままで、並び順が保たれることを確認する。

### 前提条件

- READY 状態

### 入力

- `find_connections(origin=TYO, destination=SIN, limit=2)`、`limit=1`、`limit=50`

### 手順

1. 3 つの入力で呼ぶ

### 期待結果

- `limit=2`: `routes` が R1、R3 の 2 件、`total_count=6`
- `limit=1`: `routes` が R1 の 1 件、`total_count=6`
- `limit=50`: `routes` が 6 件

## IT-MCP-026 すべての結果が output_schema に適合する

- **ID**: IT-MCP-026
- **観点**: データ形式整合性
- **実行手段**: pytest
- **理由**: -

### 概要

`tools/list` で公開した `output_schema` に、実際の結果（正常・0 件・地点なし・あいまい）がすべて適合することを確認する。

### 前提条件

- READY 状態。JSON Schema 検証ライブラリが使える

### 入力

- 4 ツールそれぞれについて、次の結果を 1 回ずつ生成する: 通常の結果、0 件の結果（TYO→SIN の `search_flights`、LON→SIN の `find_connections` など）、`location_not_found`、`ambiguous_location`

### 手順

1. 各ツールの `output_schema` を `tools/list` から取得する
2. 上記の各結果の `structured_content` を `output_schema` で検証する

### 期待結果

- すべての結果がスキーマ検証に通ること（null を許す項目、空配列、`type=null` の `ResolvedLocation` を含む）
- `data_date` が日付形式の文字列、`status` が `ok` / `location_not_found` / `ambiguous_location` のいずれかであること

## IT-MCP-027 SQL インジェクション

- **ID**: IT-MCP-027
- **観点**: バリデーションエラー伝播
- **実行手段**: pytest
- **理由**: -

### 概要

SQL を含む文字列を入力しても、固定 SQL にパラメータとして渡されるだけで、データも結果も影響を受けないことを確認する。

### 前提条件

- READY 状態

### 入力

- `origin` に `'; DROP TABLE flights; --`、`' OR '1'='1`、`%`、`_`、`TYO' OR origin_airport LIKE '%` を指定する。`carrier` に `J'` を指定する（形式違反）

### 手順

1. 各入力で 4 ツールを呼ぶ（`search_locations` は `query`、他は `origin`）
2. 呼び出しの後、IT-MCP-005 と同じ呼び出しをもう一度行う
3. `flights` の行数を確認する

### 期待結果

- 地点の入力は `is_error=false` で `status=location_not_found` もしくは候補が空（`%` `_` はワイルドカードとして働かない。`search_locations(query=%)` の候補が 0 件）。`carrier=J'` は `is_error=true`（入力不正）
- 想定外のエラー（`Internal error`）にならないこと
- 後続の IT-MCP-005 と同じ結果が返り、`flights` の行数が 23 のまま変わらないこと

## IT-MCP-028 JSON-RPC の形式不正

- **ID**: IT-MCP-028
- **観点**: バリデーションエラー伝播
- **実行手段**: pytest
- **理由**: -

### 概要

HTTP 層と MCP 層の境界で、形式不正のリクエストが仕様どおりのステータスで返ることを確認する。

### 前提条件

- READY 状態。生の HTTP で `POST /mcp`（正しい API キー付き）を送る

### 入力

- (a) JSON として解釈できないボディ、(b) `jsonrpc` を欠いた JSON、(c) 未知のメソッド（`method=unknown/method`、`id=1`）、(d) 存在しないツール名の `tools/call`、(e) `Accept: text/plain`

### 手順

1. 各リクエストを送り、ステータスとボディを確認する
2. 最後に正常な `tools/list` を送る

### 期待結果

- (a)(b): HTTP 400 で JSON-RPC エラー（解析エラー -32700、不正リクエスト -32600、または MCP SDK 2.3 が返す -32602 のいずれか。コードは SDK に委ねる。詳細設計 3-2）
- (c): JSON-RPC エラー（-32601 メソッドなし）
- (d): エラーとして返ること（`is_error=true` または JSON-RPC エラー）
- (e): HTTP 406
- どのレスポンスにも `X-Request-ID` が付き、内部情報（スタックトレース、ファイルパス）が含まれないこと
- 手順 2 の `tools/list` が成功すること（サーバーが落ちていない）

## IT-MCP-029 GET /mcp が 405

- **ID**: IT-MCP-029
- **観点**: バージョン互換性
- **実行手段**: pytest
- **理由**: -

### 概要

ステートレスのため GET では SSE ストリームを開かず、アプリ側で先に 405 を返すこと（SDK 2.3 が応答を返さずに待ち続けない）を確認する。

### 前提条件

- READY 状態

### 入力

- `GET /mcp`（正しい API キー、`Accept: text/event-stream`）

### 手順

1. 5 秒のタイムアウトを付けて `GET /mcp` を送る
2. 同じく API キーなしで送る
3. 直後に `POST /mcp`（`tools/list`）を送る

### 期待結果

- 手順 1: タイムアウトせず HTTP 405、ヘッダー `Allow: POST`、ボディ `{"code":"method_not_allowed","message":"Use POST for MCP requests"}`
- 手順 2: HTTP 401（認証が先）
- 手順 3: HTTP 200 で `tools/list` が成功する（`GET` 用のルートが `POST` を妨げない）

## IT-MCP-030 通知と ping

- **ID**: IT-MCP-030
- **観点**: データ形式整合性
- **実行手段**: pytest
- **理由**: -

### 概要

id のない通知が 202 で受け付けられ、`ping` に応答することを確認する。

### 前提条件

- READY 状態

### 入力

- `notifications/initialized`（id なし）、`ping`（id あり）

### 手順

1. 生の HTTP でそれぞれ送る

### 期待結果

- 通知: HTTP 202（ボディなし）
- `ping`: HTTP 200 で空の `result`

## IT-MCP-031 ALB 相当の Host ヘッダー

- **ID**: IT-MCP-031
- **観点**: 設定値差異
- **実行手段**: pytest
- **理由**: -

### 概要

localhost 以外の Host ヘッダー（内部 ALB のドメイン名）でも、DNS リバインディング対策による 421 で拒否されないことを確認する。

### 前提条件

- READY 状態

### 入力

- `Host: internal-flight-time-mcp-123.ap-northeast-1.elb.amazonaws.com` を付けた `POST /mcp`（`tools/list`、正しい API キー）。比較として `Host: localhost` でも送る

### 手順

1. 2 つの Host で送る

### 期待結果

- どちらも HTTP 200 で `tools/list` に 4 ツールが含まれること（421 にならない）

## IT-MCP-032 並行呼び出し

- **ID**: IT-MCP-032
- **観点**: 排他制御
- **実行手段**: pytest
- **理由**: -

### 概要

別スレッド実行とリクエストごとの DuckDB カーソルにより、並行呼び出しでも結果が逐次実行と同じになることを確認する。

### 前提条件

- READY 状態。逐次実行の結果を先に取得して基準にする

### 入力

- 4 ツールを混ぜた 40 件（IT-MCP-005、012、016、019 の呼び出しを 10 回ずつ）を `asyncio.gather` で同時に呼ぶ

### 手順

1. 基準となる結果を逐次で取得する
2. 40 件を同時に実行する
3. 各結果を基準と比較する

### 期待結果

- 40 件すべてが `is_error=false` で、基準と同じ内容であること
- DuckDB のスレッド関連のエラー（接続の共有、カーソルのクローズ済みなど）が起きないこと
- 全体が 10 秒以内に終わること（デッドロックしない）

## IT-MCP-033 リクエスト処理中に外部へアクセスしない

- **ID**: IT-MCP-033
- **観点**: API-外部サービス連携
- **実行手段**: pytest
- **理由**: -

### 概要

読み込み完了後のツール呼び出しで S3 やインターネットへアクセスしないこと（禁止事項 3）を確認する。OAG は DuckDB の httpfs が疑似 S3 サーバー（`127.0.0.1`）から HTTP で読み込む構成とし、起動時には疑似サーバーへ実際にリクエストが届き、ツール呼び出し中は届かないことを対比で確認する。

### 前提条件

- `OAG_PARQUET_URI` が `s3://test-bucket/oag/data.parquet` で、`server-startup.md` 3 章の疑似 S3 サーバー（`fake_s3` フィクスチャ）が DS-OAG（`oag_small.parquet`）を配信している。読み込みは成功して READY になる
- ダミーの `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY` を環境変数に入れている（`credential_chain` のため）
- 外部へのソケット接続を禁止・記録するフィクスチャ（`network_guard`）がある。疑似サーバーが待ち受ける `127.0.0.1` へのループバック接続は外部接続の試行に数えない

### 入力

- 4 ツールを 1 回ずつ（IT-MCP-005、012、016、019 と同じ入力）

### 手順

1. READY になったら、疑似サーバーへのリクエスト数と、`network_guard` が記録した外部接続の試行回数を記録する
2. 4 ツールを呼ぶ
3. 再び疑似サーバーへのリクエスト数と外部接続の試行回数を確認する

### 期待結果

- READY 時点（手順 1）で疑似サーバーへのリクエストが 1 件以上あること（起動時に httpfs が実際に HTTP で読み込んでいる）
- 4 ツールすべてが `is_error=false`、`status=ok` で成功すること
- 疑似サーバーへのリクエスト数が、ツール呼び出しの前後で増えていないこと
- `network_guard` の外部接続の試行回数が、ツール呼び出しの前後で増えていないこと
