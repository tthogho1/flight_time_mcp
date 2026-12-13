# タスクリスト: OAG データの場所を必須の設定にし、リポジトリから実バケット名を消す

作成日: 2026-12-13  
ステータス: 完了

## 機能概要

公開リポジトリに、OAG データの実際の S3 の場所（`OAG_PARQUET_URI` の既定値）が書かれている。これをなくす（案A）。

- `OAG_PARQUET_URI` の既定値をなくし、**必須の設定**にする。未設定ならサーバーは `config_error`（CRITICAL）を出して終了コード 1 で終わる（`MCP_API_KEY` がないときと同じ扱い）
- 地点マスタ作成スクリプト（B-01）も、`--oag-uri` か環境変数 `OAG_PARQUET_URI` のどちらかを必須にする。どちらもなければ、分かりやすいメッセージで終了する
- リポジトリ内の実バケット名・キー（コード、テスト、README、設計書、テスト仕様書、アイデアメモ、過去のタスクリスト、`read_s3_parquet.py`）を、プレースホルダー（`s3://<oag-bucket>/<oag-key>` や `s3://example-bucket/oag/data.parquet`）に置き換える
- 実データを使うテスト（`pytest -m aws`）は、環境変数 `OAG_PARQUET_URI` から場所を読む。未設定なら理由を示してスキップする
- Git の履歴は書き換えない（バケット名は秘密情報ではなく、守りはアクセス権限で行う。バケットのパブリックアクセスのブロックは 4 項目とも有効なことを確認済み）

## 受け入れ条件

- `git grep` で実バケット名（とキー）が 1 件も見つからない
- `OAG_PARQUET_URI` を設定せずにサーバーを起動すると、`config_error` が出て終了コード 1 になる（ログに `oag_parquet_uri` の項目名が出る）
- B-01 は、`--oag-uri` も `OAG_PARQUET_URI` もなければ終了する。どちらかがあれば従来どおり動く（引数が優先）
- `OAG_PARQUET_URI` を設定すれば、サーバー・B-01・`-m aws` テストはこれまでどおり動く
- `uv run ruff check .`・`uv run ruff format --check .`・`uv run pytest` が通る。`OAG_PARQUET_URI` を設定した `uv run pytest -m aws` も通る

## タスク

### グループ1: 設定（並行実行可能）
- [x] T1: `config.py` — `DEFAULT_OAG_PARQUET_URI` を削除し、`oag_parquet_uri: str` を必須にする（空文字も不可）
- [x] T2: `scripts/build_locations.py` — `--oag-uri` の既定値を環境変数だけにし、どちらもなければ `parser.error` で終了する

### グループ2: テスト・サンプルの追随（T1, T2 完了後、並行実行可能）
- [x] T3: テストの補助（`tests/conftest.py` の `make_test_settings` など）に、ダミーの `oag_parquet_uri` を既定で入れる。単体テストの実バケット名をダミーに置き換える
- [x] T4: 総合テスト（`tests/system/`）— 実データのサーバー起動時に環境変数 `OAG_PARQUET_URI` を渡す。未設定なら `-m aws` のテストをスキップする
- [x] T5: `read_s3_parquet.py`（古いサンプル）— 場所をコマンドライン引数か環境変数から読む

### グループ3: ドキュメントの置き換え（T1〜T5 と並行可能）
- [x] T6: README・`docs/ideas/idea-summary.md`・`changes/20261213-duckdb-httpfs-s3/tasklist.md` の実バケット名をプレースホルダーに置き換え、README に「`OAG_PARQUET_URI` は必須」と書く

### 以降（スキルのフェーズ4〜6）
- [x] コードレビュー（4観点並列）: 1 周目で 4 観点とも承認（致命的・高 0）。中 1・低 5 のうち、ユーザー承認で次を対応した
  - 起動ログ（`startup`）の OAG の場所を `mask_uri` で伏せる（`s3://***`。ローカルパスはそのまま）
  - テストのダミー URI を `DUMMY_OAG_URI` に統一、`build_locations.py` の古いコメントを修正、`read_s3_parquet.py` は場所の確認を先頭に移動
  - 対応しないもの: `read_s3_parquet.py` が場所を表示する（手元で動かすサンプルのため）、2 つのスクリプトでの判定の重複（2 か所だけのため）
- [x] 設計ドキュメントの更新（起動ログで場所を伏せること、B-01 の実行方法、`Settings` のクラス図・検証、9-1 の決定事項も追加。要件定義 2 章のデータの記述、基本設計 FILE-01、詳細設計 5-1 環境変数・定数表・2-4 共通化・6-2 接続先・8 章 Terraform の変数とタスクロール）
- [x] テスト仕様の更新（単体: UT-CFG-001/007/013 更新・016/017 追加、UT-REP-013 更新・l/m 追加、oag-loader はダミー URI に置換。結合: IT-START-017/018 追加。総合: ST-OPS-022 追加、ST-OPS-019 手順3、各仕様書に -m aws の前提を追記。単体: config-and-logging / locations-builder / oag-loader の実バケット名と既定値のケース。総合: 実データの指定方法）とテストの実行

## 参照ドキュメント
- 要件定義: `docs/specs/requirements-definition.md`
- 基本設計: `docs/specs/basic-design.md`
- 詳細設計: `docs/specs/detailed-design.md`
