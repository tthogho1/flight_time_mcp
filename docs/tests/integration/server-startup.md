# 結合テスト仕様書: サーバー起動とデータ読み込み（server-startup）

| 項目 | 内容 |
|---|---|
| 対象機能 | ローカルで動く MCP サーバー一式（`changes/20261201-local-mcp-server/tasklist.md`）。OAG の S3 読み込みは `changes/20261213-duckdb-httpfs-s3/tasklist.md` で DuckDB httpfs による直接読み込みへ変更 |
| 入力設計書 | `docs/specs/basic-design.md` 0.4（1-1 起動時の処理の流れ、3-1、5-2、6-3）、`docs/specs/detailed-design.md` 0.3（1-1、1-8、2-5、4 章、5-1、5-2、7 章）、`docs/specs/api/openapi.yaml`（`/health`） |
| 作成日 | 2026-12-02（最終更新 2026-12-13: S3 スタブ方式を疑似 S3 サーバーへ変更） |
| ID 接頭辞 | `IT-START-nnn` |
| 関連ファイル | `mcp-tools-over-http.md`、`auth-and-logging.md`、`location-master-build.md`（共通テストデータは本書 4 章を参照する） |

## 1. テスト方針

- 検証の中心は「起動時の連携」である。`create_app` の lifespan が `DataLoader`（別スレッド）を起動し、`OagLoader`（OAG Parquet → `flights`）と `LocationMasterLoader`（CSV → `airports` / `cities` / `location_aliases`）が同じ DuckDB に書き込み、`DataStore` の状態（LOADING / READY / FAILED）が `/health` と `/mcp`（ReadinessMiddleware）に正しく反映されることを確認する。
- 各テーブルの内容は、`DataStore.cursor()` で SELECT して確認する（読み取りのみ。READY 後に書き込まない）。
- 異常系（読み込み失敗）は `exit_on_load_failure=False` で `create_app` を作り、プロセスが終了しない状態で FAILED と `/health` 503 を観測する。SIGTERM を送る経路だけは別ケース（IT-START-012）でシグナル送信関数を差し替えて確認する。
- 単体テストで担保済みの範囲は重複して検証しない（`normalize_text`、`minutes_to_hhmm`、`row_to_flight` の変換ロジック、SQL 個別の正しさ）。ここでは「読み込んだ結果が DuckDB に正しく入り、HTTP から見える」ことに寄せる。
- S3 経由の読み込み（IT-START-011）は、OAG を DuckDB の httpfs が S3 から直接読む構成を、`127.0.0.1` で動く疑似 S3 サーバーに向けて検証する。本物の接続設定（拡張機能の LOAD、タイムアウト・リトライ、`credential_chain` のシークレット）を実行したうえで、読み込み先だけを疑似サーバーへ向ける。
- 起動 60 秒以内・本物のデータ件数（46,444 行）・実 S3 への接続は総合テスト（`-m aws`）に持ち越す。

## 2. テスト対象範囲

| 区分 | 内容 |
|---|---|
| 実接続する（本物を使う） | `create_app`、3 つのミドルウェア、`/health`、`DataStore`（インメモリ DuckDB）、`DataLoader`、`OagLoader`、`LocationMasterLoader`、`Settings`、`configure_logging`、DuckDB の httpfs・aws 拡張（S3 経由のケースのみ。HTTP で疑似サーバーを実際に読みに行く） |
| スタブ・モックにする | S3（`127.0.0.1` のエフェメラルポートで動く S3 互換の最小 HTTP サーバー。パス形式、HEAD と Range 付き GET に応答する。実 S3 には接続しない）、読み込みの途中停止（イベントで待たせる）、シグナル送信（`os.kill` 相当） |
| 対象外 | CloudFront / ALB / ECS / Secrets Manager（Terraform・デプロイの機能）、ツールの検索結果の正しさ（`mcp-tools-over-http.md`） |

## 3. テスト環境方針

- 実行手段はすべて `pytest`。画面がないため playwright は使わない。外部ネットワークに接続しない（ソケット接続を禁止するフィクスチャで、意図しない通信をテスト失敗にする。疑似 S3 サーバーが待ち受ける `127.0.0.1` のループバックだけは対象外）。
- 疑似 S3 サーバーは `fake_s3` フィクスチャ（`tests/integration/helpers.py` の `FakeS3`）が起動・停止する。`OagLoader.prepare_source` を包み、本物の設定（拡張機能の自動インストール無効、`LOAD httpfs`・`LOAD aws`、`http_timeout` 10 秒・`http_retries` 2 回、`credential_chain` のシークレット作成）を実行して記録したうえで、同名（`sql.S3_SECRET_NAME`）のシークレットを `ENDPOINT`＝疑似サーバー、`URL_STYLE` path、`USE_SSL` false で作り直す。`credential_chain` が使えるよう、ダミーの `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY` を環境変数に入れる。
- エラーの模擬: `403` / `404` は疑似サーバーがそのステータスを返す。`timeout` は疑似サーバーが 3 秒遅らせ、DuckDB 側を `http_timeout` 1 秒・`http_retries` 0 に上書きして短時間で失敗させる。
- アプリは**テストごとに `create_app()` で新しく作る**（`session_manager.run()` は 1 インスタンスにつき 1 回しか呼べないため）。lifespan を実行できるヘルパー（`app.router.lifespan_context` など）で起動・終了する。
- HTTP クライアントは `httpx2.AsyncClient`（ASGI トランスポート）。
- `Settings` は環境変数ではなく引数で組み立てる（`MCP_API_KEY`＝テスト用の 32 文字以上の固定値、`OAG_PARQUET_URI`＝`tests/fixtures/` のローカルパス（S3 ケースのみ `s3://test-bucket/oag/data.parquet`）、`LOCATIONS_DIR`＝`tests/fixtures/locations/`）。
- READY 待ちは「`/health` が 200 になるまで 0.05 秒間隔でポーリング、最大 10 秒」とする（固定 sleep は使わない）。LOADING 状態の観測は、読み込みを `threading.Event` で止めて行い、タイムアウトで落とさず確実に再現する。
- 後始末: lifespan を終了させ、疑似 S3 サーバーを停止し、一時ディレクトリ（`tmp_path`）を破棄する。グローバルなロガー設定・環境変数の差し替えはテストごとに元へ戻す。

## 4. テストデータ方針（全結合テスト共通。他のファイルはここを参照する）

本物と同じ形（カラム名なし `_COL_0`〜`_COL_52` の 53 列、1 ファイル）の小さな合成 Parquet を `tests/fixtures/make_fixtures.py` で作る。個人情報・本番データは使わない。値は手で設計し、下記の「期待する行」を満たす。時刻は現地時刻の `HHMM`、所要時間は `HHHMM`。便の日付はすべて 2023-01-05。

### 4-1. DS-OAG（`tests/fixtures/oag_small.parquet`）

**A. 残る行（除外条件適用後 23 行、`stops` は 0 を既定とする）**

| 区分 | 便名 | 区間 | 出発 | 到着（日ずれ） | 所要(分) | 備考 |
|---|---|---|---|---|---|---|
| 東京→ロンドン直行 | JL43 | HND→LHR | 09:35 | 15:00 (0) | 865 | `DUPCARFL` に `BA:4603/LA:8911` |
| 〃 | NH205 | NRT→LHR | 10:45 | 16:10 (0) | 865 | |
| 〃 | NH207 | HND→LHR | 11:00 | 16:25 (0) | 865 | BA6 と出発時刻が同じ |
| 〃 | BA6 | HND→LHR | 11:00 | 16:30 (0) | 870 | |
| 〃 | NH201 | NRT→LHR | 11:30 | 17:00 (0) | 870 | |
| 経由便 | NH203 | NRT→LHR | 12:00 | 19:00 (0) | 960 | `STOPS=1`、`INTAPT=HKG` |
| NH203 の各区間 | NH203 | NRT→HKG | 12:00 | 15:30 (0) | 270 | |
| 〃 | NH203 | HKG→LHR | 17:00 | 22:00 (0) | 780 | |
| 香港→ロンドン | BA27 | HKG→LHR | 14:30 | 19:30 (0) | 780 | |
| 国内 | JL1 | HND→NRT | 07:00 | 08:10 (0) | 70 | 乗り継ぎ空港が出発地側に含まれる確認用 |
| ニューヨーク | JL5 | JFK→HND | 11:00 | 15:00 (**1**) | 840 | `ARRDAY=1` |
| 〃 | JL4 | HND→JFK | 00:30 | 23:30 (**-1**) | 780 | `ARRDAY=P` |
| 乗り継ぎ 1 区間目（東京→香港） | CX501 | HND→HKG | 08:00 | 11:30 (0) | 270 | C1 |
| 〃 | CX503 | NRT→HKG | 13:00 | 16:35 (0) | 275 | C2 |
| 〃 | CX505 | HND→HKG | 21:00 | 00:30 (1) | 270 | C3 |
| 〃 | CX507 | HND→HKG | 18:00 | 21:30 (0) | 270 | C4 |
| 乗り継ぎ 2 区間目（香港→シンガポール） | SQ891 | HKG→SIN | 12:30 | 16:30 (0) | 240 | D1 |
| 〃 | SQ893 | HKG→SIN | 17:30 | 21:30 (0) | 240 | D2 |
| 〃 | SQ895 | HKG→SIN | 01:30 | 05:35 (0) | 245 | D3 |
| 〃 | SQ897 | HKG→SIN | 00:30 | 04:30 (0) | 240 | D4 |
| 〃（1 区間目と同じ便名） | CX501 | HKG→SIN | 13:00 | 17:00 (0) | 240 | D5。C1 と同じ便名 |
| 経由便の区間（乗り継ぎに使われないこと） | JL707 | HND→HKG | 10:00 | 14:00 (0) | 300 | X1。`STOPS=1`、`INTAPT=TPE` |
| 〃 | SQ899 | HKG→SIN | 13:30 | 19:00 (0) | 330 | X2。`STOPS=1`、`INTAPT=BKK` |

NH203 の「NRT→HKG」行は乗り継ぎ 1 区間目 N5（`NRT→HKG` 12:00→15:30、270 分）としても使う。

**B. 除外される行（7 行。1 行 1 条件）**

| 便名 | 区間 | 除外の理由 |
|---|---|---|
| JL9001 | HND→LHR | `SERVICE=F`（貨物） |
| JL9002 | HND→LHR | `SERVICE=U`（陸上交通） |
| JL9003 | HND→LHR | `SERVICE=V`（トラック） |
| BA9004 | HND→LHR | `OPERATING=N`（コードシェアの販売便） |
| JL9005 | HND→NRT | `GENACFT=TRN`（列車） |
| JL9006 | HND→HND | `DEPAPT=ARRAPT`（周回便） |
| CX9007 | CGO→HKG | `SERVICE=F`（貨物専用空港 CGO を作るための行。CGO は除外前のコード抽出にだけ現れる） |

**C. 変換で落とされる行（2 行）**: `JL9101`（`DEPTIM=2575`）、`JL9102`（`ELPTIM=ABCDE`）。

**D. 期待値の早見表**

| 項目 | 値 |
|---|---|
| 読み込み後の `flights` 行数 | **23**（`EXPECTED_FLIGHT_ROWS` として fixture 生成スクリプトの定数にし、テストはこの定数と照合する） |
| 落とした行数（`rows_dropped`） | 2 |
| 除外前の全行数（確認用） | 32（23＋7＋2） |
| `arrival_day_offset` | JL43=0、JL5=1、JL4=-1 |

**東京→ロンドン（TYO→LON）の直行便**（`mcp-tools-over-http.md` で使う）: 出発時刻順に JL43、NH205、NH207、BA6、NH201（5 便）。同時刻の NH207 と BA6 は所要時間の短い NH207 が先。所要時間は 865 が 3 便・870 が 2 便。最短 865、最長 870、中央値 865、最短の便は出発の最も早い JL43。空港ペア別は HND→LHR が 3 便（865、865、870、中央値 865）、NRT→LHR が 2 便（865、870、中央値 867.5 を四捨五入して 868）。

**東京→シンガポール（TYO→SIN）の乗り継ぎ**（直行便なし。既定の最短 60 分・最長 360 分）:

| ルート | 1 区間目 | 2 区間目 | 乗り継ぎ(分) | 総所要(分) | 出発 | 到着 | 到着日のずれ |
|---|---|---|---|---|---|---|---|
| R1 | CX501 HND→HKG | SQ891 | 60（最短ちょうど） | 570 | 08:00 | 16:30 | 0 |
| R3 | CX505 HND→HKG | SQ895 | 60（日付をまたぐ） | 575 | 21:00 | 05:35 | 1 |
| R6 | NH203 NRT→HKG | SQ893 | 120 | 630 | 12:00 | 21:30 | 0 |
| R4 | CX507 HND→HKG | SQ897 | 180（0 時をまたぐ） | 690 | 18:00 | 04:30 | 1 |
| R5 | CX507 HND→HKG | SQ895 | 240 | 755 | 18:00 | 05:35 | 1 |
| R2 | CX501 HND→HKG | SQ893 | 360（最長ちょうど） | 870 | 08:00 | 21:30 | 0 |

総所要時間の短い順に R1、R3、R6、R4、R5、R2（`total_count` は 6）。次の組み合わせは含まれないこと: CX503（C2）と SQ893 は 55 分で最短未満（1 日足すと最長超過）、CX501 と CX501（D5）は同じ便名、JL707・SQ899（経由便）を使うもの。

**東京→ロンドン（TYO→LON）の乗り継ぎ**（直行便あり）: CX501＋BA27（乗り継ぎ 180 分、総所要 1230）、CX501＋NH203 HKG→LHR（乗り継ぎ 330 分、総所要 1380）の 2 件。NH203＋NH203 は同じ便名で除外。HND→NRT の JL1 と NRT→LHR の組み合わせは、乗り継ぎ空港 NRT が出発地 TYO の空港なので除外。

**その他の区間**: ロンドン→シンガポール（LON→SIN）は直行便も乗り継ぎもない。

### 4-2. DS-LOC（`tests/fixtures/locations/{airports,cities,aliases}.csv`）

| 都市 | 空港 | 名前（英 / 日） | 備考 |
|---|---|---|---|
| TYO | HND（出発便数 9）、NRT（同 5） | Tokyo / 東京、Tokyo Haneda International Airport / 羽田空港、Narita International Airport / 成田国際空港 | 別名: 「東京」「東京都」「tokyo」、手作業の別名「羽田」「成田」 |
| LON | LHR、LGW | London / ロンドン | 「ロンドン」は LON（`source=manual`）と YXU（`wikidata`）の両方にある。「london」は LON・YXU とも `wikidata` |
| YXU | YXU | London / ロンドン（カナダ） | 同名の地点 |
| NYC | JFK、LGA | New York / ニューヨーク | 別名「new york」 |
| DEL | DEL | New Delhi / ニューデリー | 前方一致「new」の確認用 |
| HKG | HKG | Hong Kong / 香港 | |
| SIN | SIN | Singapore / シンガポール | 都市名と空港の別名が前方一致する |
| PDX、PWM | それぞれ同コードの空港 | Portland / ポートランド（どちらも同じ名前） | あいまいな地点 |
| HOU | IAH、HOU | Houston / ヒューストン | 都市コード HOU と空港コード HOU が同じ。空港 HOU の別名 "william p. hobby airport" |
| CGO | CGO（出発便数 0） | Zhengzhou | 貨物専用空港 |

- `aliases.csv` の `alias_norm` は `normalize_text` 済み。`departure_flight_count` は fixture に書いた値をそのまま使う（起動時に再計算しない）。
- バリエーション: `tests/fixtures/locations_no_hkg/`（HKG の空港・都市・別名を除いたもの。`master_mismatch` 用）、`tests/fixtures/oag_52cols.parquet`（列数不一致用。DS-OAG から 1 列だけ減らす）。
- API キーの固定値: 正しいキー `test-api-key-0123456789-abcdefghij`（34 文字）、誤ったキー `wrong-api-key-0123456789-abcdefghij`（同じ長さ）。

---

## 5. テストケース一覧

| ID | 観点 | 実行手段 | 内容 |
|---|---|---|---|
| IT-START-001 | 正常系シナリオ | pytest | 起動して READY になり `/health` が件数つきで 200 |
| IT-START-002 | 状態遷移 | pytest | 読み込み中は `/health` と `/mcp` が 503 で、完了後に 200 になる |
| IT-START-003 | バッチ-DB連携 | pytest | 除外条件が `flights` に反映される |
| IT-START-004 | データ形式整合性 | pytest | 時刻・所要時間・到着日のずれ・経由空港・提携便名の変換 |
| IT-START-005 | ログ・監査 | pytest | 変換で落とした行が WARNING で記録され、起動は続く |
| IT-START-006 | API-DB連携 | pytest | 地点マスタ 3 テーブルの読み込みと索引 |
| IT-START-007 | 参照整合性 | pytest | 地点マスタにないコードで `master_mismatch` 警告、起動は続く |
| IT-START-008 | DB障害 | pytest | OAG ファイルがない場合の FAILED と 503 |
| IT-START-009 | データ形式整合性 | pytest | OAG の列数が 53 でない場合の FAILED |
| IT-START-010 | DB障害 | pytest | 地点マスタ CSV がない場合の FAILED |
| IT-START-011 | 外部サービス障害 | pytest | S3 の取得失敗（403 / 404 / タイムアウト）で FAILED。取得成功後は S3 へ再アクセスしない |
| IT-START-012 | 部分失敗 | pytest | 失敗時に自プロセスへ SIGTERM を送る |
| IT-START-013 | 設定値差異 | pytest | API キー未設定・短すぎる場合は CRITICAL を出して終了コード 1 |
| IT-START-014 | 設定値差異 | pytest | 不正な `LOG_LEVEL` でもスタックトレースだけで落ちない |
| IT-START-015 | 状態遷移 | pytest | 読み込み中のシャットダウンがスレッド終了を待たない |
| IT-START-016 | ログ・監査 | pytest | `startup` / `data_loaded` ログの内容と API キーの非出力 |

## IT-START-001 起動からREADYまでの正常系

- **ID**: IT-START-001
- **観点**: 正常系シナリオ
- **実行手段**: pytest
- **理由**: -

### 概要

DS-OAG と DS-LOC を読み込んで READY になり、`/health` が認証なしで 200 と件数を返すことを確認する。

### 前提条件

- 本書 4 章の DS-OAG（`oag_small.parquet`）と DS-LOC（`locations/`）が用意されている
- `create_app` を `exit_on_load_failure=False` で作成する

### 入力

- `OAG_PARQUET_URI` = `tests/fixtures/oag_small.parquet`、`LOCATIONS_DIR` = `tests/fixtures/locations/`

### 手順

1. アプリを起動する（lifespan 開始）
2. Authorization ヘッダーなしで `GET /health` を、200 になるまでポーリングする（最大 10 秒）
3. 200 のレスポンスボディとヘッダーを取得する
4. 続けて `DataStore` の状態と件数を確認する

### 期待結果

- `/health` が HTTP 200、ボディが `status=ok`、`data_date=2023-01-05`、`flight_rows=23`、`location_rows`＝DS-LOC の空港の行数であること
- `data_date` がコード直書きではなく、`flights` の日付列から決まっていること（DS-OAG の日付を 2023-01-06 にした派生データで実行すると `/health` の `data_date` が 2023-01-06 になること）
- 応答に `X-Request-ID` ヘッダーが付くこと

## IT-START-002 読み込み中の503と完了後の遷移

- **ID**: IT-START-002
- **観点**: 状態遷移
- **実行手段**: pytest
- **理由**: -

### 概要

読み込みを意図的に止め、LOADING の間は `/health` も `/mcp` も 503 になり、HTTP は受け付けられていること、完了後に通常動作へ遷移することを確認する。

### 前提条件

- `OagLoader` の取得処理を `threading.Event` で待たせる差し替えをしている（イベントを set するまで読み込みが進まない）

### 入力

- `GET /health`（認証なし）
- `POST /mcp`（正しい API キー。`tools/call` の `search_locations`、`query=東京`）
- `POST /mcp`（API キーなし）

### 手順

1. アプリを起動する（読み込みはイベントで停止している）
2. `GET /health` を呼ぶ
3. 正しいキーで `POST /mcp` を呼ぶ
4. キーなしで `POST /mcp` を呼ぶ
5. イベントを set して読み込みを進め、`/health` が 200 になるまで待つ
6. 正しいキーで手順 3 と同じ `POST /mcp` をもう一度呼ぶ

### 期待結果

- 手順 2: HTTP 503、ボディ `status=loading`
- 手順 3: HTTP 503、ボディ `{"code":"not_ready","message":"Data is still loading"}`（MCP 層に届かないこと）
- 手順 4: HTTP 401（認証が準備確認より先に判定される）
- 手順 5 以降: `/health` が 200 になり、手順 6 の `POST /mcp` が HTTP 200 で `search_locations` の結果（`status=ok`、候補に TYO を含む）を返すこと
- 読み込み中も HTTP の応答自体は遅延せず返ること（各呼び出しが 1 秒以内）

### 備考

LOADING 中の `/mcp` が MCP SDK の初期化前でも 503 を返すこと（Readiness が MCP より外側にあること）の確認を兼ねる。

## IT-START-003 除外条件の反映

- **ID**: IT-START-003
- **観点**: バッチ-DB連携
- **実行手段**: pytest
- **理由**: -

### 概要

OAG Parquet から `flights` を作る際に、除外条件が過不足なく適用されることを DuckDB の内容で確認する。

### 前提条件

- IT-START-001 と同じ。READY になっていること

### 入力

- DS-OAG の除外される行 7 件（JL9001〜JL9006、CX9007）と、残る行

### 手順

1. READY 後に `DataStore.cursor()` で `flights` を SELECT する
2. 便名ごとの有無を確認する
3. 全体件数を確認する

### 期待結果

- `flights` の行数が 23 であること
- JL9001、JL9002、JL9003、BA9004、JL9005、JL9006、CX9007 が 1 行も存在しないこと
- 残る行のうち、JL43（HND→LHR）、NH203 の 3 行（NRT→LHR 経由、NRT→HKG、HKG→LHR）が存在し、`(carrier, flight_no, flight_suffix, origin_airport, destination_airport)` が一意であること
- 周回便 JL9006（HND→HND）で `origin_airport = destination_airport` の行が 0 件であること

## IT-START-004 型変換の整合性

- **ID**: IT-START-004
- **観点**: データ形式整合性
- **実行手段**: pytest
- **理由**: -

### 概要

Parquet の文字列表現が、DuckDB の整数・配列・NULL に正しく変換されて保存されることを確認する（個別の変換関数は単体で担保済みのため、読み込み全体を通した結果だけを見る）。

### 前提条件

- READY 状態

### 入力

- DS-OAG の JL43、JL5、JL4、NH203（NRT→LHR、経由便）

### 手順

1. `flights` から上記 4 便の `departure_minute`、`arrival_minute`、`arrival_day_offset`、`duration_minutes`、`stops`、`via_airports`、`codeshares`、`flight_no`、`flight_number` を取得する

### 期待結果

- JL43: `departure_minute=575`、`arrival_minute=900`、`duration_minutes=865`、`arrival_day_offset=0`、`flight_no='43'`（先頭の 0 を除く）、`flight_number='JL43'`、`via_airports=[]`、`codeshares=['BA4603','LA8911']`
- JL5: `arrival_day_offset=1`、JL4: `arrival_day_offset=-1`
- NH203（NRT→LHR）: `stops=1`、`via_airports=['HKG']`、`duration_minutes=960`
- 時刻の列がすべて 0〜1439、`duration_minutes` がすべて 0 より大きいこと
- 空のターミナルが NULL、`flight_suffix` が空文字（主キーのため NULL にしない）であること

## IT-START-005 不正な行の除外と警告

- **ID**: IT-START-005
- **観点**: ログ・監査
- **実行手段**: pytest
- **理由**: -

### 概要

時刻・所要時間の形式が不正な行が読み込みで落とされ、件数が WARNING ログに出ること、それでも起動は完了することを確認する。

### 前提条件

- JSON ログを取得できる状態（`configure_logging` の出力先をテスト用ストリームにする）

### 入力

- DS-OAG の JL9101（`DEPTIM=2575`）、JL9102（`ELPTIM=ABCDE`）

### 手順

1. アプリを起動して READY まで待つ
2. 取得した JSON ログから `event=rows_dropped` を探す
3. `flights` に JL9101、JL9102 があるか確認する

### 期待結果

- `level=WARNING`、`event=rows_dropped` のログが 1 件以上あり、落とした件数 2 が読み取れること
- `flights` に JL9101、JL9102 が存在しないこと
- `/health` が 200（`flight_rows=23`）であること

## IT-START-006 地点マスタ読み込みと索引

- **ID**: IT-START-006
- **観点**: API-DB連携
- **実行手段**: pytest
- **理由**: -

### 概要

地点マスタ CSV 3 ファイルが `airports` / `cities` / `location_aliases` に読み込まれ、制約と索引が効いていることを確認する。

### 前提条件

- READY 状態。DS-LOC を使用

### 入力

- DS-LOC の 3 CSV（UTF-8、BOM なし、ヘッダー行あり）

### 手順

1. 3 テーブルの行数を CSV の行数（ヘッダー除く）と比較する
2. 日本語名（「東京」「羽田」「成田」）が文字化けなく入っているか SELECT する
3. `duckdb_indexes()` と制約情報で、設計の索引（`idx_airports_city_code`、`idx_location_aliases_alias_norm`、`idx_flights_origin_dest`、`idx_flights_destination`）と主キーを確認する
4. 手順 1 の行数が `/health` の `location_rows` と整合するか確認する

### 期待結果

- 3 テーブルの行数が CSV と一致すること
- 「東京」が `cities.name_ja`、「羽田空港」が `airports.name_ja`、別名「羽田」が `location_aliases`（`source='manual'`）にそのまま入っていること
- 上記 4 つの索引が存在し、`location_aliases` の (`alias_norm`, `kind`, `code`) が一意であること
- `/health` の `location_rows` が `airports` の行数と一致すること

## IT-START-007 地点マスタにないコードの警告

- **ID**: IT-START-007
- **観点**: 参照整合性
- **実行手段**: pytest
- **理由**: -

### 概要

`flights` に出てくる空港コードが地点マスタにない場合、WARNING を出しつつ起動を続けることを確認する。

### 前提条件

- 地点マスタに `locations_no_hkg/`（HKG なし）を使う。OAG は DS-OAG

### 入力

- `LOCATIONS_DIR` = `tests/fixtures/locations_no_hkg/`

### 手順

1. アプリを起動して READY まで待つ
2. JSON ログから `event=master_mismatch` を探す
3. `/health` を呼ぶ

### 期待結果

- `level=WARNING`、`event=master_mismatch` のログがあり、`missing` の件数の合計が 0 より大きいこと（コードは出さず件数だけ。詳細設計 SQL-L04）
- `/health` が 200 で、状態が FAILED にならないこと

## IT-START-008 OAGファイルがない場合

- **ID**: IT-START-008
- **観点**: DB障害
- **実行手段**: pytest
- **理由**: -

### 概要

OAG の Parquet が存在しないとき、状態が FAILED になり、`/health` と `/mcp` が 503 のまま、CRITICAL ログが出ることを確認する。

### 前提条件

- `exit_on_load_failure=False`

### 入力

- `OAG_PARQUET_URI` = 存在しないローカルパス

### 手順

1. アプリを起動する
2. `DataStore` の状態が FAILED になるまで待つ（最大 10 秒）
3. `GET /health` を呼ぶ
4. 正しいキーで `POST /mcp`（`tools/call`）を呼ぶ
5. 1 秒おきに 3 回 `/health` を呼ぶ
6. JSON ログを確認する

### 期待結果

- `/health` が HTTP 503、ボディ `status=error`（`loading` ではない）
- `/mcp` が HTTP 503 `not_ready`
- 3 回の `/health` がすべて 503 で、READY に戻らないこと
- `level=CRITICAL`、`event=data_load_failed` のログが 1 件あり、`stack_trace` を含むこと
- テストプロセスが終了せず、HTTP の応答が続くこと

## IT-START-009 OAGの列数不一致

- **ID**: IT-START-009
- **観点**: データ形式整合性
- **実行手段**: pytest
- **理由**: -

### 概要

OAG の列数が 53 でないと読み込み失敗になることを確認する。

### 前提条件

- `tests/fixtures/oag_52cols.parquet` を用意している

### 入力

- `OAG_PARQUET_URI` = `oag_52cols.parquet`

### 手順

1. アプリを起動して FAILED まで待つ
2. `/health`、JSON ログを確認する
3. `flights` テーブルが使える状態か（`cursor()` が `DataNotReadyError` になるか）確認する

### 期待結果

- `/health` が 503 `status=error`
- `event=data_load_failed`（CRITICAL）のメッセージに期待列数 53 と実際の列数 52 が読み取れること
- `DataStore.cursor()` が `DataNotReadyError` を投げ、部分的に作られたテーブルにアクセスできないこと

## IT-START-010 地点マスタCSVがない場合

- **ID**: IT-START-010
- **観点**: DB障害
- **実行手段**: pytest
- **理由**: -

### 概要

OAG の読み込みが成功しても、地点マスタの CSV が欠けていれば全体として FAILED になること（半端な状態で READY にならない）を確認する。

### 前提条件

- `tmp_path` に DS-LOC をコピーし、`aliases.csv` を削除した一時ディレクトリを作る

### 入力

- `LOCATIONS_DIR` = 上記の一時ディレクトリ

### 手順

1. アプリを起動して状態が確定するまで待つ
2. `/health`、`/mcp`、JSON ログを確認する

### 期待結果

- 状態が FAILED で、`/health` が 503 `status=error`、`/mcp` が 503
- `event=data_load_failed`（CRITICAL）が出ること
- 状態が一度も READY にならなかったこと（途中の `/health` ポーリングがすべて 503）

## IT-START-011 S3取得失敗

- **ID**: IT-START-011
- **観点**: 外部サービス障害
- **実行手段**: pytest
- **理由**: -

### 概要

`OAG_PARQUET_URI` が `s3://` のとき、DuckDB の httpfs が S3 のオブジェクトを直接読みに行く。S3 の代わりに `127.0.0.1` の疑似 S3 サーバーを立て、S3 側のエラーで FAILED になること、および読み込み成功後のリクエスト処理中は S3 へ再アクセスしないことを確認する（実 S3 には接続しない）。

### 前提条件

- 本書 3 章の疑似 S3 サーバー（`fake_s3` フィクスチャ）を使う。パス形式、HEAD と Range 付き GET に応答する
- `OagLoader.prepare_source` を包み、本物の設定（拡張機能の自動インストール無効、`LOAD httpfs`・`LOAD aws`、`http_timeout` 10 秒・`http_retries` 2 回、`credential_chain` のシークレット作成）を実行して記録したうえで、同名のシークレットを `ENDPOINT`＝疑似サーバー、`URL_STYLE` path、`USE_SSL` false で作り直している
- `credential_chain` のため、ダミーの `AWS_ACCESS_KEY_ID`（例: `AKIADUMMYDUMMYDUMMY`）と `AWS_SECRET_ACCESS_KEY` を環境変数に入れている
- ログを JSON で取得できる（`configure_logging("INFO")`）

### 入力

- `OAG_PARQUET_URI` = `s3://test-bucket/oag/data.parquet`
- 疑似サーバーの応答を 3 パターンにする: (a) `403`（アクセス拒否）、(b) `404`（オブジェクトなし）、(c) `timeout`（疑似サーバーが 3 秒遅らせ、DuckDB 側を `http_timeout` 1 秒・`http_retries` 0 に上書きする）
- 成功パターン: 疑似サーバーが DS-OAG（`oag_small.parquet`）を配信する

### 手順

**A. 取得失敗（3 パターンそれぞれ）**

1. 疑似サーバーを該当パターンで起動し、アプリを起動して FAILED まで待つ
2. `/health`、JSON ログ、応答本文を確認する
3. 疑似サーバーが記録したリクエストのパスと、`prepare_source` が実行した SQL の順序を確認する

**B. 取得成功後（READY 後のリクエスト）**

1. 疑似サーバーが DS-OAG を配信する状態でアプリを起動し、READY まで待つ
2. `prepare_source` の呼び出し記録（渡された URI と回数）と、疑似サーバーへのリクエスト数を記録する
3. 正しいキーで `search_locations`（`query=東京`）を 1 回呼ぶ
4. 疑似サーバーへのリクエスト数を再度確認する

### 期待結果

**A. 取得失敗**

- 3 パターンとも `/health` が HTTP 503、ボディ `{"status":"error"}`
- `level=CRITICAL`、`event=data_load_failed` のログがそれぞれ 1 件であること
- ログ全文と `/health` の応答に、ダミーの `AWS_ACCESS_KEY_ID` の値と `AWS_SECRET_ACCESS_KEY` の値が含まれないこと
- 実行された SQL が、本物の設定の順番どおりであること（拡張機能の自動インストール無効 → `LOAD httpfs`・`LOAD aws` → `http_timeout`・`http_retries` の設定 → `credential_chain` のシークレット作成）
- 疑似サーバーへのリクエストが 1 件以上あり、そのパスがすべて `/test-bucket/oag/data.parquet` であること（別のバケット・キーを読みに行かない）

**B. 取得成功後**

- `prepare_source` が `s3://test-bucket/oag/data.parquet` で 1 回だけ呼ばれていること
- READY 時点で疑似サーバーへのリクエストが 1 件以上あること（httpfs が実際に HTTP で読みに来ている）
- `search_locations` の結果が `isError=false` で、呼び出し後も疑似サーバーへのリクエスト数が増えていないこと（読み込み完了後は S3 を呼ばない）

### 備考

旧方式（boto3 クライアントの差し替えと、接続 5 秒・読み取り 20 秒・リトライ 3 回の確認）は廃止した。タイムアウト・リトライの値は設定 SQL の実行記録として確認し、`timeout` パターンのみ短い値へ上書きして実時間を抑える。

## IT-START-012 読み込み失敗時の自プロセス終了

- **ID**: IT-START-012
- **観点**: 部分失敗
- **実行手段**: pytest
- **理由**: -

### 概要

`exit_on_load_failure=True`（本番の既定）のとき、読み込み失敗で自プロセスに SIGTERM を送り、ECS による再起動に繋げることを確認する。

### 前提条件

- シグナル送信の関数（`os.kill` 相当）を記録用の関数に差し替え、実際にはテストプロセスを止めない

### 入力

- OAG ファイルがない構成（IT-START-008 と同じ）

### 手順

1. `exit_on_load_failure=True` でアプリを起動する
2. 状態が FAILED になるまで待つ
3. 差し替えた送信関数の呼び出し記録を確認する

### 期待結果

- 送信関数が 1 回だけ、自プロセスの PID に SIGTERM で呼ばれること
- 送信の前に `event=data_load_failed`（CRITICAL）が出力済みであること
- FAILED の状態が保持されること

## IT-START-013 設定不正による終了

- **ID**: IT-START-013
- **観点**: 設定値差異
- **実行手段**: pytest
- **理由**: -

### 概要

API キー未設定、または 32 文字未満のとき、サーバーが `config_error` を出して終了コード 1 で終了することを確認する。

### 前提条件

- `python -m flight_time_mcp` をサブプロセスで起動する（ポートは使用前に空きを確認。外部への通信はしない）
- 環境変数は明示的に組み立てる（`MCP_API_KEY` を (a) 未設定、(b) 31 文字、(c) 32 文字ちょうど の 3 パターン）

### 入力

- 上記 3 パターンの環境変数。(c) では `OAG_PARQUET_URI`、`LOCATIONS_DIR` に fixture を指定する

### 手順

1. 各パターンでサブプロセスを起動する
2. (a)(b) は終了を待つ（最大 10 秒）。終了コードと標準出力・標準エラーを取得する
3. (c) は `/health` が 200 になるまで待ち、`SIGTERM` で停止する

### 期待結果

- (a)(b): 終了コード 1。標準出力に `level=CRITICAL`、`event=config_error` の JSON が 1 行出ること。ポートを待ち受けないこと
- (b) のログとエラー表示に、渡したキーの値が含まれないこと
- (c): 起動して `/health` が 200 になること（32 文字は有効）。SIGTERM 後の終了コードは 0 または -15

## IT-START-014 不正なLOG_LEVEL

- **ID**: IT-START-014
- **観点**: 設定値差異
- **実行手段**: pytest
- **理由**: -

### 概要

環境変数 `LOG_LEVEL` が不正でも、Python のスタックトレースだけを出して落ちず、JSON 形式の `config_error` で終了することを確認する。

### 前提条件

- IT-START-013 と同じサブプロセス方式。`MCP_API_KEY` は有効な値

### 入力

- `LOG_LEVEL=VERBOSE`（許可されない値）

### 手順

1. サブプロセスを起動する
2. 終了を待ち、終了コードと標準出力・標準エラーを取得する

### 期待結果

- 終了コードが 1 であること
- 標準出力に `event=config_error` の JSON ログが出ていること（起動直後のログ設定は既定の INFO で行われ、`LOG_LEVEL` を読む前に落ちないこと）
- 生のトレースバックだけが出力される状態になっていないこと

## IT-START-015 読み込み中のシャットダウン

- **ID**: IT-START-015
- **観点**: 状態遷移
- **実行手段**: pytest
- **理由**: -

### 概要

読み込み中にアプリを終了しても、読み込みスレッドの完了を待たずに lifespan が終わることを確認する。

### 前提条件

- IT-START-002 と同様に、読み込みをイベントで停止している

### 入力

- なし

### 手順

1. アプリを起動する（読み込みはイベントで停止）
2. `/health` が 503 であることを確認する
3. lifespan を終了する（終了処理の所要時間を計測する）
4. 後始末として、イベントを set してスレッドを解放する

### 期待結果

- lifespan の終了が 2 秒以内に完了すること（イベントを set する前に戻ること）
- 終了処理で例外が出ないこと

## IT-START-016 起動ログの内容

- **ID**: IT-START-016
- **観点**: ログ・監査
- **実行手段**: pytest
- **理由**: -

### 概要

`startup` と `data_loaded` のログが設計どおりの項目を持ち、API キーを含まないことを確認する。

### 前提条件

- JSON ログをテスト用ストリームで取得する

### 入力

- IT-START-001 と同じ構成

### 手順

1. アプリを起動して READY まで待つ
2. すべてのログ行を JSON として解析する
3. `event=startup`、`event=data_loaded` の行を取り出す
4. すべてのログ行に、テスト用 API キーの値が含まれるか全文検索する

### 期待結果

- すべての行が 1 行 1 JSON で、`timestamp`（ISO 8601、UTC）、`level`、`event`、`message` を持つこと
- `startup`（INFO）に、ポート・ログレベル・読み込み元などの設定値が出ており、API キーは含まれないこと
- `data_loaded`（INFO）に、`flights` の件数（23）と地点マスタの件数、所要時間が含まれること
- 起動時のログの `request_id` が `null` であること
- API キーの文字列がどのログ行にも含まれないこと

---

## OAG の場所の必須化（2026-12-13 追加）

対象: `changes/20261213-oag-uri-required/tasklist.md`。入力設計書: `docs/specs/basic-design.md` 5-1（FILE-01）、`docs/specs/detailed-design.md` 5-1（環境変数・`Settings` の検証）とログ（`config_error`、`startup`）、`docs/specs/requirements-definition.md` 4-0（データ）。実バケット名はどこにも書かない（例は `s3://example-bucket/oag/data.parquet`）。既存ケース（IT-START-001〜016）は変更しない。IT-START-016 などローカルパスで起動するケースでは、`startup` ログの `oag_parquet_uri` がローカルパスのまま出る（伏せない）ことをそのまま確認できる。

| ID | 観点 | 実行手段 | 内容 |
|---|---|---|---|
| IT-START-017 | 設定値差異 | pytest | `OAG_PARQUET_URI` が未設定（または空文字）だと、CRITICAL `config_error`（`problems` の field が `oag_parquet_uri`）を出して終了コード 1 |
| IT-START-018 | ログ・監査 | pytest | s3 URI を指定したとき、`startup` ログの `oag_parquet_uri` が `s3://***` で、バケット名がログに出ない |

## IT-START-017 OAGの場所が未設定なら起動しない

- **ID**: IT-START-017
- **観点**: 設定値差異
- **実行手段**: pytest
- **理由**: -

### 概要

`OAG_PARQUET_URI` に既定値がなく必須であること（FILE-01）を、実際のプロセス起動で確認する。API キーが有効でも、場所が未設定または空文字なら、サーバーは読み込みを始めず `config_error` を出して終了コード 1 で終了する。

### 前提条件

- IT-START-013 と同じサブプロセス方式（`tests/integration/helpers.py` の `server_env` / `ServerProcess`、`python -m flight_time_mcp`）。ポートは `free_port()` で確保し、外部への通信はしない
- `server_env` は実環境の変数を引き継がないため、`OAG_PARQUET_URI` は (a) では `None` を渡して未設定にする
- 環境変数: `MCP_API_KEY` は有効な値（`test-api-key-0123456789-abcdefghij`、34 文字）、`LOCATIONS_DIR` は `tests/fixtures/locations/`、`PORT` は確保したポート。AWS_* は渡さない（読み込みに進まないため接続は発生しない）

### 入力

- (a) `OAG_PARQUET_URI` を設定しない
- (b) `OAG_PARQUET_URI` を空文字（`""`）にする

### 手順

1. 各パターンでサブプロセスを起動する
2. 終了を待つ（最大 10 秒）。終了コードと標準出力・標準エラーを取得する
3. 標準出力を 1 行ずつ JSON として解析し、`event=config_error` の行を探す
4. そのポートを待ち受けているか確認する

### 期待結果

- 両パターンとも終了コードが 1 であること（10 秒以内に自力で終了する）
- 標準出力に `level=CRITICAL`、`event=config_error` の JSON が 1 行あり、`problems` の中に field が `oag_parquet_uri` の項目があること
- `problems` には `mcp_api_key` の項目が含まれないこと（API キーは有効なため）
- ポートを待ち受けないこと（`/health` に接続できない）。`event=startup` と `event=data_loaded` のログが出ていないこと（読み込みに進まない）
- 生のトレースバックだけが出力される状態になっていないこと
- ログと標準エラーに API キーの値が含まれないこと

## IT-START-018 起動ログでOAGの場所を伏せる

- **ID**: IT-START-018
- **観点**: ログ・監査
- **実行手段**: pytest
- **理由**: -

### 概要

`OAG_PARQUET_URI` に s3 の URI を指定して起動したとき、起動ログ `startup` の設定値（`settings.oag_parquet_uri`）がスキームだけ残して `s3://***` に伏せられ、バケット名・キーがログに出ないことを確認する。`startup` はデータ読み込みより前に出るため、S3 に接続できず読み込みに失敗してもよい。

### 前提条件

- IT-START-013 と同じサブプロセス方式。ポートは `free_port()` で確保する
- **速く決定的にする前提**:
  - 疑似 S3（`FakeS3`）は使わない。`FakeS3.install` は同一プロセスで `OagLoader.prepare_source` を差し替える仕組みで、別プロセスのサーバーには効かないため。本ケースは読み込みの成否を検証しない
  - AWS_* の認証情報は渡さない（`server_env` は引き継がない）。加えて `HOME` を `tmp_path` にし、`AWS_CONFIG_FILE` と `AWS_SHARED_CREDENTIALS_FILE` を `tmp_path` 配下の存在しないパスに、`AWS_EC2_METADATA_DISABLED=true` にして、手元の `~/.aws` や EC2 メタデータへ到達しないようにする
  - テストは `startup` 行が標準出力に現れるまで（最大 10 秒、0.1 秒間隔）だけ待ち、その後すぐに SIGTERM で停止する（`ServerProcess.terminate`）。読み込み失敗（`data_load_failed`）や接続のタイムアウト（`http_timeout` 10 秒・リトライ 2 回）の完了は待たない。終了コードは判定しない
- 環境変数: `MCP_API_KEY` は有効な値、`LOCATIONS_DIR` は `tests/fixtures/locations/`、`PORT` は確保したポート

### 入力

- `OAG_PARQUET_URI` = `s3://example-bucket/oag/data.parquet`

### 手順

1. サブプロセスを起動する
2. 標準出力に `event=startup` の行が現れるまで待つ（最大 10 秒）
3. 現れたら SIGTERM で停止し、停止後の標準出力・標準エラーを取得する
4. 標準出力を 1 行ずつ JSON として解析し、`event=startup` の行を取り出す
5. `startup` の行の全文と、`data_load_failed` 以外の全ログ行・標準エラーを、`example-bucket` と `oag/data.parquet` で検索する

### 期待結果

- `startup`（INFO）が 1 行あり、設定値の `oag_parquet_uri` が `s3://***` であること
- `startup` の行の全文に `example-bucket` も `oag/data.parquet` も含まれないこと
- `data_load_failed` 以外のすべてのログ行と標準エラーにも、`example-bucket` と `oag/data.parquet` が含まれないこと
- `startup` の設定値に API キーが含まれないこと（IT-START-016 と同じ）
- 10 秒以内に `startup` が得られること（S3 への接続待ちの影響を受けない）

### 備考

読み込み失敗時の `data_load_failed`（DataLoadError）のメッセージは、原因の特定のため URI をそのまま含める設計（詳細設計 ログの「出力しないもの」）。そのため手順 5 の検索から除外している。実バケット名・実キーはこのケースにも書かない。
