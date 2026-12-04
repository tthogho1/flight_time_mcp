# タスクリスト: ローカルで動く MCP サーバー一式

作成日: 2026-12-01  
ステータス: 完了

## 機能概要

設計書（要件定義 0.2 / 基本設計 0.3 / 詳細設計 0.2）に基づき、flight-time-mcp のサーバー本体を実装し、**手元の PC で MCP サーバーとして使える状態**にする。

- 対象: プロジェクトの土台、データ層（OAG 読み込み・変換、地点マスタ読み込み）、地点マスタ作成スクリプト（B-01）、サービス層（F-01 / F-02 / F-03 / O-01）、入口層（MCP ツール、認証、準備確認、`/health`、ログ）、Dockerfile
- 対象外（次の機能で行う）: Terraform、GitHub Actions、AWS へのデプロイ

## 受け入れ条件

- `uv run python -m flight_time_mcp` でサーバーが起動し、S3 の実データを読み込んだ後、`/health` が 200 と `flight_rows: 46444` を返す
- MCP クライアント（MCP Python SDK）から 4 つのツール（`search_flights` / `get_flight_time` / `search_locations` / `find_connections`）を呼べ、結果が基本設計 3-3 の形式（`structuredContent`）で返る
- `search_flights(origin="東京", destination="LHR")` で JL41・JL43 が返る
- 地点マスタ（`data/locations/*.csv`）が B-01 で生成され、「東京」「羽田」「成田」「ロンドン」「Tokyo」が意図した地点（`TYO` / `HND` / `NRT` / `LON` / `TYO`）に解決される
- API キーがない・誤っている場合は 401、読み込み中は 503 になる
- ログが JSON 形式で出て、すべてのログに `request_id` が付き、API キーが出ない
- `docker build` したイメージがローカルで起動し、上記と同じ動作をする
- `ruff check` と `ruff format --check` の指摘が 0 件

## タスク

### グループ1: プロジェクトの土台
- [x] T1: `pyproject.toml`（Python 3.14、`mcp>=2.3,<3`、duckdb、boto3、uvicorn、開発用 pytest / pytest-cov / ruff）、`uv.lock`、ruff・pytest の設定、`.gitignore`、`.dockerignore`、パッケージの空ファイル（`src/flight_time_mcp/`、`services/`、`data/`）

### グループ2: 共通部品（T1 完了後、並行実行可能）
- [x] T2: `config.py` — `Settings`（pydantic-settings、`MCP_API_KEY` の 32 文字以上チェック、詳細設計 5-1）
- [x] T3: `logging_setup.py` — `JsonFormatter`、`request_id_var`、`configure_logging()`（詳細設計 3-3）
- [x] T4: `errors.py`、`messages.py` — 例外クラスとメッセージ定数（詳細設計 3-2、5-3）
- [x] T5: `models.py` — 結果モデル・列挙型（詳細設計 2-2、5-2）
- [x] T6: `services/text.py`（`normalize_text`）、`services/mapping.py`（`minutes_to_hhmm`、`row_to_flight`）
- [x] T7: `data/oag_schema.py`（`OAG_COLUMNS` を `read_s3_parquet.py` から移す）、`data/sql.py`（DDL と検索 SQL、詳細設計 4 章）

### グループ3: データ層（グループ2 完了後）
- [x] T8: `data/store.py` — `DataStore`、`StoreState`、`cursor()`（詳細設計 2-5）
- [x] T9: `data/oag.py` — `OagLoader`（boto3 でのダウンロード、ローカルパス対応、列数の確認、`flights` の作成、`rows_dropped`）
- [x] T10: `data/master.py` — `LocationMasterLoader`（3 つの CSV の読み込み、索引の作成）
- [x] T11: `data/loader.py` — `DataLoader`、`LoadStats`（整合性確認 `master_mismatch`、`data_date`、`data_loaded` ログ）

### グループ4: 地点マスタ作成 B-01（T9 完了後、グループ5 と並行実行可能）
- [x] T12: `scripts/locations_builder/`（`http.py` リトライ、`ourairports.py`、`wikidata.py`、`oag_codes.py`、`merge.py`）と `scripts/build_locations.py`（詳細設計 1-9、6-5、6-6）
- [x] T13: `scripts/data/manual_aliases.csv` の初版（日本の主要空港の通称、主要都市の日本語名の補完）
- [x] T14: B-01 を実行して `data/locations/{airports,cities,aliases}.csv` を生成し、集計（日本語名の欠け、OurAirports にない空港）を確認する。必要なら T13 に追記して再実行する

### グループ5: サービス層（グループ3 完了後。T15 → T16・T17 は並行実行可能）
- [x] T15: `services/locations.py` — `LocationResolver`（`search`、`resolve`、照合の各段階、都市への統合、並べ替え。詳細設計 1-6）
- [x] T16: `services/flights.py` — `FlightService`（`search_flights`、`get_flight_time`）
- [x] T17: `services/connections.py` — `ConnectionService`（`find_connections`、SQL-C01）

### グループ6: 入口層（グループ5 完了後）
- [x] T18: `middleware.py` — `RequestContextMiddleware`、`ApiKeyAuthMiddleware`、`ReadinessMiddleware`（純粋な ASGI、`http_request`・`auth_failed` ログ）
- [x] T19: `health.py` — `/health` ハンドラー
- [x] T20: `server.py` — `ToolRuntime`、`build_mcp()`、4 つのツール定義、ツールの説明文（英語）、`slow` 判定
- [x] T21: `app.py`（`create_app`、lifespan、バックグラウンド読み込み、失敗時の SIGTERM）、`__main__.py`（uvicorn 起動、`config_error` の扱い）

### グループ7: コンテナと動作確認（グループ4・6 完了後）
- [x] T22: `Dockerfile`（`python:3.14-slim`、uv、非 root ユーザー、地点マスタ同梱）
- [x] T23: `README.md`（起動方法、環境変数、地点マスタの作り直し方、MCP クライアントの設定例）
- [x] T24: 動作確認 — ローカル起動（S3 実データ）と Docker 起動の両方で、受け入れ条件を MCP クライアントで確認する。ruff を通す

## 補足

- テストコード（単体・結合・総合）は、`/feature` のフェーズ6でテスト仕様書を作ってから作成する。T24 の動作確認は、受け入れ条件を確かめるための手動の確認スクリプトで行う
- `read_s3_parquet.py` は参考用に残す（詳細設計 3-1）
- このディレクトリは git リポジトリではない。コミットが必要になったら、`git init` してよいか確認する

## 参照ドキュメント
- 要件定義: `docs/specs/requirements-definition.md`
- 基本設計: `docs/specs/basic-design.md`
- 詳細設計: `docs/specs/detailed-design.md`
