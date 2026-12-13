# タスクリスト: 開発時だけ DuckDB 拡張を自動インストールする

作成日: 2026-12-13  
ステータス: 完了

## 機能概要

ローカル開発で必要な手作業（`INSTALL httpfs; INSTALL aws` を 1 回実行する）をなくす。

- 新しい環境変数 `DUCKDB_INSTALL_EXTENSIONS`（既定 `false`）を追加する
- `true` のときだけ、`OagLoader.prepare_source` で拡張の `LOAD` に失敗したら `INSTALL` してから `LOAD` し直す。インストールしたら WARNING ログ `duckdb_extension_installed` を出す
- 未設定・`false` のときは今と同じく `DataLoadError` で失敗する。本番（ECS）では設定しないので、実行時に拡張をダウンロードしない方針（詳細設計 6-2）は変わらない
- `autoinstall_known_extensions = false` はそのまま（暗黙の自動インストールは使わず、明示的な `INSTALL` だけを使う）
- 地点マスタ作成スクリプト（B-01）も、同じ環境変数で同じように動く

## 受け入れ条件

- `DUCKDB_INSTALL_EXTENSIONS=true` で、拡張が入っていない環境でもサーバー（と B-01）が起動し、S3 から読み込める
- 未設定のときは、拡張がなければ従来どおり `DataLoadError`（"failed to load the DuckDB httpfs/aws extensions"）
- 拡張がすでに入っていれば、設定に関係なく `INSTALL` を実行しない
- `INSTALL` 自体が失敗したら `DataLoadError`
- 値は pydantic の真偽値として解釈する（`true` / `1` / `yes` / `on` など。不正な値は設定エラー）
- `uv run ruff check .`・`uv run ruff format --check .`・`uv run pytest`・`uv run pytest -m aws` が通る

## タスク

### グループ1: 設定・SQL（並行実行可能）
- [x] T1: `config.py` — `duckdb_install_extensions: bool = False` を追加し、`public_dict()` にも入れる
- [x] T2: `data/sql.py` — `INSTALL` 用の SQL 定数を追加する（拡張名と LOAD / INSTALL の組を 1 か所で管理する）

### グループ2: OagLoader（T1, T2 完了後）
- [x] T3: `data/oag.py` — `OagLoader(aws_region, install_extensions=False)`。`prepare_source` で拡張ごとに LOAD → 失敗かつ `install_extensions` なら INSTALL → LOAD。インストールしたら WARNING `duckdb_extension_installed`

### グループ3: 呼び出し元（T3 完了後、並行実行可能）
- [x] T4: `data/loader.py` — `OagLoader(settings.aws_region, settings.duckdb_install_extensions)` で作る
- [x] T5: `scripts/build_locations.py`・`locations_builder/oag_codes.py` — B-01 も環境変数 `DUCKDB_INSTALL_EXTENSIONS` を読み、`--install-extensions` 引数でも指定できるようにする

### グループ4: テスト（T3〜T5 完了後）
- [x] T6: 既存テストを新しいコンストラクターに合わせ、全テストを通す（新しいケースのテストコードはフェーズ6で仕様書から作る）

### 以降（スキルのフェーズ4〜6）
- [x] コードレビュー（4観点並列、1 周目で致命的・高ゼロ）。低 4 件も対応: 不正な環境変数でも `--no-install-extensions` を優先、`_load_extensions` の分割（`_try_execute`・`_install_and_load`）、拡張名を `sql.S3_EXTENSIONS` から組み立て、`install_extensions` をキーワード専用に
- [x] 設計ドキュメントの更新（詳細設計 2 章・5-1・ログのイベント種別・6-2・9 章。README のローカル実行手順と環境変数）。基本設計・要件定義は変更なし
- [x] テスト仕様（単体: oag-loader UT-OAG-062〜067 / config-and-logging UT-CFG-015 / data-store-and-loader UT-LOADER-017 / locations-builder UT-REP-013 d〜k・UT-ORC-003）とテストの実行（`pytest` 1,035 件、`pytest -m aws` 68 件すべて成功）。結合・総合は対象外（単一コンポーネントで完結し、利用者から見た動作は変わらないため）

## 参照ドキュメント
- 要件定義: `docs/specs/requirements-definition.md`
- 基本設計: `docs/specs/basic-design.md`
- 詳細設計: `docs/specs/detailed-design.md`（6-2 S3、8-4 コンテナイメージ）
- 前回の変更: `changes/20261213-duckdb-httpfs-s3/tasklist.md`
