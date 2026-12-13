# タスクリスト: OAG データを DuckDB の httpfs で S3 から直接読む

作成日: 2026-12-13  
ステータス: 完了

## 機能概要

起動時の OAG データ読み込みを、「boto3 で S3 から一時ファイルにダウンロード → DuckDB の `read_parquet()` で読む」方式から、
「DuckDB の `httpfs` 拡張（＋ `aws` 拡張の認証情報チェーン）で `read_parquet('s3://...')` を直接実行する」方式に変更する。

- ローカルパス指定（テスト用）は従来どおり動かす
- 基本設計（技術スタック: 「DuckDB（`httpfs` 拡張）」、6-5「S3 の Parquet を直接読める」）とは、この変更で一致する。変わるのは詳細設計の「boto3 でダウンロードしてから読む」という決定（6-2、決定事項表）

事前確認（2026-12-13、ローカル、`duckdb 2.0.1`）: `CREATE SECRET (TYPE s3, PROVIDER credential_chain)` で
`s3://wikivoyage-bucket/pages/oag-export/data` を直接読み、列数 53 と 109,179 行を確認した（約 0.2 秒）。

## 設計上の判断（承認対象）

| 項目 | 方針 | 理由 |
|---|---|---|
| 拡張の入手 | `httpfs`・`aws` 拡張は **Docker イメージのビルド時にインストール**しておき、実行時は `LOAD` だけ行う。実行時の自動ダウンロード（autoinstall）は無効にする | 旧決定で boto3 を選んだ理由（実行時に拡張のダウンロードが要る）を解消する |
| 認証 | `CREATE SECRET (TYPE s3, PROVIDER credential_chain, REGION <AWS_REGION>)`。ECS ではタスクロール、ローカルでは `AWS_PROFILE` など | 旧決定のもう 1 つの理由（タスクロール認証）を解消する。ECS 上での動作は次の機能（Terraform・デプロイ）で確認する |
| タイムアウト・リトライ | boto3 の設定（接続 5 秒 / 読み取り 20 秒 / 最大 3 回）に相当する値を DuckDB の `http_timeout`・`http_retries` で設定する | 起動 60 秒以内の要件（5-2-2）を守る |
| AWS_REGION の扱い | SQL に埋め込むので、リージョン名の形式（例: `ap-northeast-1`）を `Settings` で検証する | SQL インジェクション対策 |
| 依存関係 | `boto3` を依存から外す（ほかに使っている箇所がない） | 不要な依存を減らす |
| 一時ファイル | 不要になるので、`DataLoader` と B-01 の一時ディレクトリを削除する | |

## 受け入れ条件

- `OAG_PARQUET_URI` が `s3://` のとき、ファイルをダウンロードせずに DuckDB が S3 から直接読み込み、`flights` が 46,444 行になる（`-m aws` の総合テスト）
- ローカルパスを指定した場合は、これまでどおり読み込める（既存の単体・結合テストが通る）
- S3 の読み込みに失敗したとき（権限なし、オブジェクトなし、タイムアウトなど）は `DataLoadError` になり、プロセスが終了する（既存の動作と同じ）
- Docker イメージ内で、ネットワークから拡張をダウンロードせずに `httpfs`・`aws` を `LOAD` できる
- `boto3` がコードと依存から消えている
- `uv run ruff check .`・`uv run ruff format --check .`・`uv run pytest` が通る

## タスク

### グループ1: 設定・データ読み込み（並行実行可能）
- [x] T1: `config.py` — `aws_region` の形式を検証するバリデーターを追加する
- [x] T2: `data/sql.py` — httpfs 用の SQL（`LOAD`、`CREATE SECRET`、`http_timeout`・`http_retries` の設定、autoinstall の無効化）を定数として追加する

### グループ2: OagLoader の変更（T1, T2 完了後）
- [x] T3: `data/oag.py` — `fetch(uri, workdir)` をやめ、`prepare_source(cur, uri)` を追加する。`s3://` なら拡張を読み込んで S3 シークレットを作り、URI をそのまま返す。ローカルパスなら存在を確認して返す。DuckDB のエラーは `DataLoadError` に変換する。boto3 と `_S3_CONFIG` を削除する
- [x] T4: `data/loader.py` — 一時ディレクトリをやめ、`prepare_source` → `load_flights` の順に呼ぶ

### グループ3: 呼び出し元・依存関係（T3 完了後、並行実行可能）
- [x] T5: `scripts/locations_builder/oag_codes.py` — B-01 も `prepare_source` を使うように変更する
- [x] T6: `pyproject.toml`・`uv.lock` — `boto3` を外す。`logging_setup.py` の抑制対象から boto3 系のロガーを外す
- [x] T7: `Dockerfile` — ビルド時に `httpfs`・`aws` 拡張をインストールする（実行ユーザーから読める場所に置く）

### グループ4: 既存テストの追随（T3〜T6 完了後）
- [x] T8: `tests/unit/test_oag_loader.py`・`tests/unit/test_loader.py` など、`fetch`・`workdir`・boto3 のモックに依存する既存テストを新しいインターフェースに合わせて直し、`uv run pytest` と `uv run pytest -m aws` を通す

### 以降（スキルのフェーズ4〜6）
- [x] コードレビュー（4観点並列、1 周目で致命的・高ゼロ）。中・低 6 件も対応: タイムアウトを 10 秒・リトライ 2 回（最悪約 30 秒）、シークレット名の定数化、引数を `source: str` に統一、`FakeS3.close()` の停止条件、疑似 S3 の定数化、UT-LOADER-003 の確認範囲の明記
- [x] 設計ドキュメントの更新（詳細設計 1-1、2 章、4-2、5-1、5 章の定数表、6-2、8-4、9 章。基本設計 2 章。README）
- [x] テスト仕様の更新（単体: oag-loader / data-store-and-loader / config-and-logging（UT-CFG-014 追加）/ locations-builder。結合: server-startup / mcp-tools-over-http。総合: 変更なし）とテストの実行（`pytest` 1,002 件、`pytest -m aws` 68 件すべて成功）

### 追加対応（ユーザー依頼）
- [x] `scripts/build_locations.py` の進捗・集計・エラー表示と `read_s3_parquet.py` の警告を英語化（テストと UT-REP-014 の文言も追随）。テストコード・テスト仕様書は日本語のまま。日本語の入力例（東京・羽田など）は機能の例として残す

### 残課題
- ECS 上で `credential_chain` がタスクロールの認証情報を使えることの確認（次の機能: Terraform・デプロイ）

## 参照ドキュメント
- 要件定義: `docs/specs/requirements-definition.md`
- 基本設計: `docs/specs/basic-design.md`
- 詳細設計: `docs/specs/detailed-design.md`
