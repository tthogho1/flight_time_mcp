# 単体テスト仕様書: data-store-and-loader（DataStore / DataLoader / LocationMasterLoader）

| 項目 | 内容 |
|---|---|
| 作成日 | 2026-12-02 |
| 更新日 | 2026-12-13（OAG の S3 取得を DuckDB httpfs による直接読み込みに変更したことに伴い、UT-LOADER-003・004・009・010・011 を `fetch` から `prepare_source` に合わせて変更。開発時だけ DuckDB 拡張を自動インストールする設定 `duckdb_install_extensions` に伴い、UT-LOADER-017 を更新） |
| 入力資料 | `docs/specs/detailed-design.md` 0.3（1-1 起動とデータ読み込み、2-1 クラス図、2-2 `DataLoader`、2-5 `DataStore.cursor()`、3-2 エラー処理、3-4 禁止事項 4・5、4-1 DDL、4-2 OAG 生データからの変換、4-3 読み込み後の処理、5-1 環境変数 `DUCKDB_INSTALL_EXTENSIONS`、5-2 データ状態・ログイベント、6-2 Amazon S3（拡張の入手）） |
| 対象 | `data/store.py`（`DataStore`、`StoreState`、`StoreSnapshot`、`LoadStats`、`fetch_dicts`、`fetch_scalar`）、`errors.py`、`data/loader.py`（`DataLoader`）、`data/master.py`（`LocationMasterLoader`） |
| 実行手段 | すべて pytest（`tests/unit/test_store.py`、`test_loader.py`、`test_master.py`） |

## 1. テスト方針

- DuckDB は**実物（インメモリ）**を使う。状態遷移・カーソルの払い出し・SQL の制約は DuckDB の挙動そのものが仕様の一部のため。
- `DataLoader` の「成功／失敗」は、FX-OAG-MAIN（`oag-loader.md` 参照）と FX-MASTER（`location-resolver.md` 参照）のローカルファイルで実行する。外部ネットワーク（S3）には接続しない（`OAG_PARQUET_URI` にローカルパスを指定、設計 7-1）。
- `DataLoader` の「処理順序・引数の受け渡し」は、`OagLoader` と `LocationMasterLoader` をモック（コンストラクタ注入）に差し替えて確認する（設計 2-1 の依存関係）。OAG の読み込み元の準備は `OagLoader.prepare_source(cur, uri)`、変換は `OagLoader.load_flights(cur, source)`（`source` は `prepare_source` の戻り値）の順に呼ばれる。
- `DataLoader.run` は失敗時に例外を送出するだけで、`FAILED` への遷移は呼び出し元（lifespan）の責務（設計 1-1）。ここでは「`READY` にならないこと」までを確認し、`FAILED` への遷移・SIGTERM は結合テストで確認する。
- ログは `caplog` で、`event`・レベル・件数を確認する。
- 時間計測（`elapsed_ms`）は値そのものを固定せず、型と非負だけを確認する（冪等性）。

## 2. テストデータ方針

- `tmp_path` を使い、テストごとにファイルを生成する。テスト間で共有・変更しない。
- **FX-OAG-MAIN**: `oag-loader.md` 2-3 のとおり（32 行、挿入 15 行、`FLIGHT_DATE` はすべて `2023-01-05`）。
- **FX-MASTER**: `location-resolver.md` 2 のとおり（`tests/fixtures/locations/` の 3 つの CSV。空港 17 件・都市 15 件）。
- **write_master(dir, cities, airports, aliases)**: 3 つの CSV を指定した行で作るテスト用ヘルパー。ヘッダーは次のとおり。
  - `cities.csv`: `city_code,country,name_en,name_ja`
  - `airports.csv`: `airport_code,city_code,country,name_en,name_ja,departure_flight_count`
  - `aliases.csv`: `alias_norm,alias,kind,code,source`
- **test_settings(...)**: `Settings(mcp_api_key="k"*32, oag_parquet_uri=<パス>, locations_dir=<ディレクトリ>)` を返すヘルパー（環境変数に依存しない。`duckdb_install_extensions` などの項目もキーワードで上書きできる）。
- 作る DB はすべてインメモリで、テストごとに新しい `DataStore()` を使う。

## 3. テストケース一覧

### 3-1. DataStore の状態遷移と cursor / loading_cursor

## UT-STORE-001 初期状態

- **ID**: UT-STORE-001
- **観点**: 状態遷移
- **実行手段**: pytest
- **理由**: -

### 概要

生成直後の `DataStore` が `LOADING` で、日付・件数が未設定であることを確認する（設計 5-2 データ状態）。

### 前提条件

- なし

### 入力

- `DataStore()`

### 期待結果

- `snapshot().state == StoreState.LOADING`
- `snapshot().data_date is None`、`flight_rows == 0`、`location_rows == 0`
- `is_ready is False`、`data_date is None`

## UT-STORE-002 LOADING 中は cursor() が使えない

- **ID**: UT-STORE-002
- **観点**: 例外の発生
- **実行手段**: pytest
- **理由**: -

### 概要

`READY` でない間に検索用カーソルを取ろうとすると `DataNotReadyError` になることを確認する（設計 2-5 `DataStore.cursor()`）。

### 前提条件

- 生成直後の `DataStore`

### 入力

- `with store.cursor():`

### 期待結果

- `DataNotReadyError` が発生すること（`with` の本体は実行されない）

## UT-STORE-003 LOADING 中は loading_cursor() が使える

- **ID**: UT-STORE-003
- **観点**: 正常値
- **実行手段**: pytest
- **理由**: -

### 概要

読み込み処理用のカーソルでテーブルの作成・書き込み・参照ができることを確認する。

### 前提条件

- 生成直後の `DataStore`

### 入力

- `with store.loading_cursor() as cur:` の中で `CREATE TABLE t (a INTEGER)`、`INSERT INTO t VALUES (1)`、`SELECT a FROM t`

### 期待結果

- 例外が発生せず、`SELECT` が `[(1,)]` を返すこと

## UT-STORE-004 mark_ready で READY になる

- **ID**: UT-STORE-004
- **観点**: 状態遷移
- **実行手段**: pytest
- **理由**: -

### 概要

`mark_ready` で状態・日付・件数が 1 回の代入で入れ替わることを確認する（設計 2-1 `StoreSnapshot`）。

### 前提条件

- 生成直後の `DataStore`

### 入力

- `store.mark_ready(LoadStats(data_date=date(2023, 1, 5), flight_rows=15, location_rows=17, elapsed_ms=10))`

### 期待結果

- `snapshot()` が `StoreState.READY`、`data_date == date(2023, 1, 5)`、`flight_rows == 15`、`location_rows == 17`
- `is_ready is True`、`data_date == date(2023, 1, 5)`

## UT-STORE-005 READY 後は cursor() で読み込み済みのテーブルを検索できる

- **ID**: UT-STORE-005
- **観点**: 正常値
- **実行手段**: pytest
- **理由**: -

### 概要

読み込み時に作ったテーブルが、`READY` 後の `cursor()` から（別のカーソルで）見えることを確認する。

### 前提条件

- `loading_cursor()` で `t(a)` に 1 行入れてから `mark_ready` した `DataStore`

### 入力

- `with store.cursor() as cur: cur.execute("SELECT a FROM t").fetchall()`

### 期待結果

- `[(1,)]` が返ること

## UT-STORE-006 READY 後は loading_cursor() が使えない

- **ID**: UT-STORE-006
- **観点**: 状態遷移
- **実行手段**: pytest
- **理由**: -

### 概要

`READY` になった後は、テーブルを書き換えられるカーソルを払い出さないことを確認する（設計 3-4 禁止事項 4「READY になった後にテーブルへ書き込まない」）。

### 前提条件

- `mark_ready` 済みの `DataStore`

### 入力

- `with store.loading_cursor():`

### 期待結果

- `RuntimeError`（メッセージに `read-only` を含む）が発生すること

## UT-STORE-007 mark_failed で FAILED になり、検索できない

- **ID**: UT-STORE-007
- **観点**: 状態遷移
- **実行手段**: pytest
- **理由**: -

### 概要

読み込み失敗時の状態を確認する（設計 5-2: `FAILED` は `/health` 503 `error`、`/mcp` 503）。

### 前提条件

- 生成直後の `DataStore`

### 入力

- `store.mark_failed()`、続けて `with store.cursor():`

### 期待結果

- `snapshot().state == StoreState.FAILED`、`data_date is None`、`flight_rows == 0`、`location_rows == 0`
- `is_ready is False`
- `cursor()` が `DataNotReadyError` を送出すること

## UT-STORE-008 READY から FAILED へ遷移できる

- **ID**: UT-STORE-008
- **観点**: 状態遷移
- **実行手段**: pytest
- **理由**: -

### 概要

`READY` の後で `mark_failed` を呼ぶと、日付・件数が消えて `FAILED` になることを確認する。

### 前提条件

- `mark_ready` 済みの `DataStore`

### 入力

- `store.mark_failed()`

### 期待結果

- `state == FAILED`、`data_date is None`、`flight_rows == 0`、`location_rows == 0`、`is_ready is False`

## UT-STORE-009 FAILED では loading_cursor() が拒否されない

- **ID**: UT-STORE-009
- **観点**: 状態遷移
- **実行手段**: pytest
- **理由**: -

### 概要

`loading_cursor()` が禁止されるのは `READY` のときだけである（設計 2-5）ことを確認する。

### 前提条件

- `mark_failed` 済みの `DataStore`

### 入力

- `with store.loading_cursor() as cur: cur.execute("SELECT 1")`

### 期待結果

- 例外が発生しないこと

## UT-STORE-010 StoreSnapshot は不変で、遷移前のスナップショットは変わらない

- **ID**: UT-STORE-010
- **観点**: 状態遷移
- **実行手段**: pytest
- **理由**: -

### 概要

状態・日付・件数を 1 つの不変オブジェクトとして入れ替えることで、読み手から一貫して見えることを確認する（設計 2-3 `StoreSnapshot`）。

### 前提条件

- 生成直後の `DataStore`。`before = store.snapshot()` を保持する

### 入力

- (a) `before.state = StoreState.READY` の代入
- (b) `store.mark_ready(...)` の後に `before` を参照

### 期待結果

- (a) `dataclasses.FrozenInstanceError` が発生すること
- (b) `before.state` が `LOADING` のままで、`store.snapshot()` は別のオブジェクト（`READY`）であること

## UT-STORE-011 カーソルは呼ぶたびに別のものが払い出され、終了時に閉じられる

- **ID**: UT-STORE-011
- **観点**: 繰り返し処理
- **実行手段**: pytest
- **理由**: -

### 概要

「DuckDB の接続はスレッド間で共有できないため、リクエストごとに必ずカーソルを作る」（設計 2-5）を確認する。

### 前提条件

- `mark_ready` 済みの `DataStore`

### 入力

- (a) `with store.cursor() as c1:` を抜けた後に `with store.cursor() as c2:`
- (b) 入れ子の `with store.cursor() as c1, store.cursor() as c2:`
- (c) `with` の本体で例外を送出する
- (d) `with store.loading_cursor()` も (a) と同様に確認する

### 期待結果

- (a)(b) `c1 is not c2`
- (a) `with` を抜けた後の `c1.execute("SELECT 1")` が `duckdb.Error` 派生（閉じたカーソル）になること
- (c) 例外が呼び出し元に伝わり、かつカーソルが閉じられていること

## UT-STORE-012 複数スレッドが別々のカーソルで同時に検索できる

- **ID**: UT-STORE-012
- **観点**: 非同期処理
- **実行手段**: pytest
- **理由**: -

### 概要

別スレッドから `cursor()` を取って検索しても、競合や例外が起きないことを確認する（設計 3-4 禁止事項 5・6）。

### 前提条件

- `t(a)` に 1〜100 の 100 行を入れて `mark_ready` した `DataStore`

### 入力

- 8 スレッドが、それぞれ `with store.cursor() as cur: cur.execute("SELECT sum(a) FROM t").fetchone()` を 20 回繰り返す

### 期待結果

- すべての結果が `(5050,)` であること
- どのスレッドも例外を送出しないこと

## UT-STORE-013 DuckDB の設定値

- **ID**: UT-STORE-013
- **観点**: 正常値
- **実行手段**: pytest
- **理由**: -

### 概要

メモリ上限とスレッド数が指定どおり設定されることを確認する（設計 4-7 `threads = 2`、`memory_limit`）。

### 前提条件

- なし

### 入力

- (a) `DataStore()`、(b) `DataStore(memory_limit="256MB", threads=1)`

### 期待結果

- (a) `SELECT current_setting('threads')` が `2`
- (b) `current_setting('threads')` が `1`、`current_setting('memory_limit')` の値が (a) と異なること（`256MB` を反映）

## UT-STORE-014 アプリの例外クラス

- **ID**: UT-STORE-014
- **観点**: 出力の正確性
- **実行手段**: pytest
- **理由**: -

### 概要

例外の継承関係とエラーコード（設計 3-2、5-2 エラーコード一覧）を確認する。

### 前提条件

- なし

### 入力

- `InvalidArgumentError` / `DataNotReadyError` / `DataLoadError` / `AppError`

### 期待結果

- `InvalidArgumentError`・`DataNotReadyError`・`DataLoadError` が `AppError` のサブクラスであること
- `error_code` が順に `invalid_argument` / `not_ready` / `data_load_failed`、`AppError.error_code` が `internal_error` であること
- `DataLoadError("x")` の `str()` が `x` であること

### 3-2. fetch_dicts / fetch_scalar

## UT-STORE-020 fetch_dicts: 行を「列名 → 値」の辞書で返す

- **ID**: UT-STORE-020
- **観点**: 出力の正確性
- **実行手段**: pytest
- **理由**: -

### 概要

SQL の結果が列名をキーにした辞書のリストになることを確認する。

### 前提条件

- `loading_cursor()` のカーソルで `t(a INTEGER, b VARCHAR)` に `(1,'x')`、`(2,'y')` を入れる

### 入力

- `fetch_dicts(cur, "SELECT a, b FROM t ORDER BY a")`
- `fetch_dicts(cur, "SELECT a AS id FROM t WHERE a = $a", {"a": 2})`

### 期待結果

- 1 つ目: `[{"a": 1, "b": "x"}, {"a": 2, "b": "y"}]`
- 2 つ目: `[{"id": 2}]`（名前付きパラメータ `$a` が束縛されること）

## UT-STORE-021 fetch_dicts: 0 行・パラメータなし

- **ID**: UT-STORE-021
- **観点**: 境界値
- **実行手段**: pytest
- **理由**: -

### 概要

結果が 0 行のとき空のリストを返すこと、パラメータ `None`／空辞書でも動くことを確認する。

### 前提条件

- UT-STORE-020 と同じテーブル

### 入力

- `fetch_dicts(cur, "SELECT a FROM t WHERE a > 100")`、`params=None` と `params={}`

### 期待結果

- いずれも `[]` が返り、例外が発生しないこと

## UT-STORE-022 fetch_scalar: 1 行 1 列の値

- **ID**: UT-STORE-022
- **観点**: 正常値
- **実行手段**: pytest
- **理由**: -

### 概要

1 行 1 列の結果を値だけで返し、0 行なら `None` を返すことを確認する。

### 前提条件

- UT-STORE-020 と同じテーブル

### 入力

- `fetch_scalar(cur, "SELECT count(*) FROM t")`
- `fetch_scalar(cur, "SELECT b FROM t WHERE a = $a", {"a": 2})`
- `fetch_scalar(cur, "SELECT b FROM t WHERE a = $a", {"a": 99})`

### 期待結果

- `2`、`"y"`、`None`

## UT-STORE-023 パラメータは値として束縛される（SQL を組み立てない）

- **ID**: UT-STORE-023
- **観点**: インジェクション防止
- **実行手段**: pytest
- **理由**: -

### 概要

SQL 断片を含む文字列を値として渡しても、SQL としては解釈されないことを確認する（設計 3-4 禁止事項 1）。

### 前提条件

- UT-STORE-020 と同じテーブル（`b` に `x`、`y`）

### 入力

- `fetch_dicts(cur, "SELECT a FROM t WHERE b = $b", {"b": "x' OR '1'='1"})`
- `fetch_dicts(cur, "SELECT a FROM t WHERE b = $b", {"b": "x'; DROP TABLE t; --"})`

### 期待結果

- どちらも `[]` が返り、その後 `SELECT count(*) FROM t` が `2` のまま（テーブルが残っている）こと

### 3-3. DataLoader

## UT-LOADER-001 読み込みの成功

- **ID**: UT-LOADER-001
- **観点**: 正常値
- **実行手段**: pytest
- **理由**: -

### 概要

FX-OAG-MAIN と FX-MASTER から、`READY` になり、集計値が正しく返ることを確認する（設計 1-1）。

### 前提条件

- `test_settings(oag_parquet_uri=<FX-OAG-MAIN のパス>, locations_dir=<FX-MASTER のディレクトリ>)`
- 生成直後の `DataStore`

### 入力

- `DataLoader(settings).run(store)`

### 期待結果

- 戻り値の `LoadStats` が `data_date == date(2023, 1, 5)`、`flight_rows == 15`、`location_rows == 17`
- `store.snapshot()` が `READY` で、同じ `data_date` / `flight_rows` / `location_rows` を持つこと
- `store.cursor()` で `SELECT count(*) FROM flights` が `15`、`airports` が `17`、`cities` が `15` であること
- `flights` に除外対象・不正行の便（`JL9001` など）が含まれないこと

## UT-LOADER-002 完了ログ data_loaded

- **ID**: UT-LOADER-002
- **観点**: ログの正確性
- **実行手段**: pytest
- **理由**: -

### 概要

成功時に INFO の `data_loaded` が 1 回出て、件数と所要時間が含まれることを確認する（設計 5-2）。

### 前提条件

- UT-LOADER-001 と同じ条件、`caplog` を `INFO` 以上で取得

### 入力

- `DataLoader(settings).run(store)`

### 期待結果

- `event == "data_loaded"` のレコードがちょうど 1 件で、レベルが `INFO`
- `data_date == "2023-01-05"`、`raw_rows == 32`、`flight_rows == 15`、`location_rows == 17`
- `elapsed_ms` が 0 以上の整数で、戻り値の `LoadStats.elapsed_ms` と一致すること

## UT-LOADER-003 一時ファイルを作らない

- **ID**: UT-LOADER-003
- **観点**: 例外ハンドリング
- **実行手段**: pytest
- **理由**: -

### 概要

S3 のデータを DuckDB（httpfs）が直接読む構成に変わり、ファイルのダウンロード用の一時ディレクトリは不要になった（設計 4-2、6-2）。成功時・失敗時のどちらでも、`DataLoader` が Python 側で一時ファイル・一時ディレクトリを作らないことを確認する。

確認範囲は **Python の `tempfile` を通る一時ファイルだけ**である。DuckDB（C++）が内部で使う一時領域（メモリ溢れ時のスピルファイル等）は `tempfile` を通らないため、このケースでは検出できず対象外とする。

### 前提条件

- `tempfile.tempdir` を `tmp_path / "tmp"`（空のディレクトリ）に設定する（`monkeypatch`）
- (a) 成功する設定（`main_settings`：FX-OAG-MAIN と FX-MASTER）、(b) `OagLoader.prepare_source` が `DataLoadError("boom")` を送出するモック（`MagicMock(spec=OagLoader)`）を注入した設定

### 入力

- (a) `DataLoader(settings).run(store)`
- (b) `DataLoader(settings, oag=モック).run(store)`

### 期待結果

- (a)(b) 実行後、`tmp_path / "tmp"` の中に何も作られていないこと（空のまま）
- (b) `DataLoadError` が呼び出し元に伝わること

## UT-LOADER-004 処理の順序と引数の受け渡し（モック）

- **ID**: UT-LOADER-004
- **観点**: 条件分岐
- **実行手段**: pytest
- **理由**: -

### 概要

`DataLoader` が、読み込み元の準備（`prepare_source`）→ 変換（`load_flights`）→ 地点マスタ読み込み（`master.load`）の順に呼び、設定値と前段の戻り値を正しく渡すことを確認する（設計 1-1 のシーケンス）。

### 前提条件

- `OagLoader` モック（`MagicMock(spec=OagLoader)`）: `prepare_source` が `"s3://b/k"` を返し、`load_flights` が `FlightsBuildStats(32, 21, 15)` を返す
- `LocationMasterLoader` モック: `load` が `17` を返す
- 実 DB に最小の `flights`（1 行、`flight_date=2023-01-05`）、`airports`、`cities` を用意する手段として、各モックの副作用（`side_effect`）で `loading_cursor` のカーソルにテーブルを作らせる（`load_flights` で `flights`、`master.load` で `cities` / `airports`）。これにより `DataLoader._data_date` / `_check_master` を実 DB 上で動かす
- 各モックの副作用で、受け取ったカーソルを記録する
- `settings.oag_parquet_uri = "s3://b/k"`、`settings.locations_dir = Path("/m")`

### 入力

- `DataLoader(settings, oag=モック, master=モック).run(store)`

### 期待結果

- 呼び出し順が `oag.prepare_source` → `oag.load_flights` → `master.load` であること
- `prepare_source` の第 2 引数が `"s3://b/k"`（`settings.oag_parquet_uri`）であること
- `prepare_source` と `load_flights` に**同じカーソル**が渡されること
- `load_flights` の第 2 引数が `prepare_source` の戻り値 `"s3://b/k"`（文字列）であること
- `master.load` が（同じカーソル、`Path("/m")`）で呼ばれること
- 戻り値が `flight_rows == 15`（`FlightsBuildStats.inserted_rows`）、`location_rows == 17`（`master.load` の戻り値）であること

## UT-LOADER-005 OAG ファイルがない

- **ID**: UT-LOADER-005
- **観点**: 異常値
- **実行手段**: pytest
- **理由**: -

### 概要

OAG データが取得できないとき、`DataLoadError` が伝わり、`READY` にならないことを確認する（設計 1-1「読み込み失敗」）。

### 前提条件

- `oag_parquet_uri = tmp_path / "none.parquet"`（存在しない）、`locations_dir` は FX-MASTER

### 入力

- `DataLoader(settings).run(store)`

### 期待結果

- `DataLoadError`（`OAG file not found`）が発生すること
- `store.is_ready is False`、`store.snapshot().state == LOADING`（`FAILED` への遷移は呼び出し元の責務）
- `data_loaded` のログが出ないこと

## UT-LOADER-006 OAG の列数が不正

- **ID**: UT-LOADER-006
- **観点**: 異常値
- **実行手段**: pytest
- **理由**: -

### 概要

53 列でない Parquet のとき、`DataLoadError` になり `READY` にならないことを確認する。

### 前提条件

- 52 列の Parquet、`locations_dir` は FX-MASTER

### 入力

- `DataLoader(settings).run(store)`

### 期待結果

- `DataLoadError`（`unexpected OAG column count: 52`）、`store.is_ready is False`

## UT-LOADER-007 データの制約違反は DataLoadError に変換される

- **ID**: UT-LOADER-007
- **観点**: 例外ハンドリング
- **実行手段**: pytest
- **理由**: -

### 概要

DuckDB の制約違反（主キーの重複）が、`DataLoadError` に変換されて伝わることを確認する（設計 3-2 `DataLoadError`）。

### 前提条件

- FX-OAG-BASE の 2 行（`FLTNO` が `0043` と `43`、他は同一）の Parquet、`locations_dir` は FX-MASTER

### 入力

- `DataLoader(settings).run(store)`

### 期待結果

- `DataLoadError`（`failed to load data`）が発生し、`__cause__` が `duckdb.Error` の派生であること
- `store.is_ready is False`

## UT-LOADER-008 除外後の便が 0 件

- **ID**: UT-LOADER-008
- **観点**: 境界値
- **実行手段**: pytest
- **理由**: -

### 概要

除外条件ですべて落ちる、または行が 0 件のデータでは起動を失敗させることを確認する（`data_date` が決められないため）。

### 前提条件

- (a) FX-OAG-BASE の行を `SERVICE=F` にした 1 行、(b) 53 列・0 行の Parquet。`locations_dir` は FX-MASTER

### 入力

- `DataLoader(settings).run(store)`

### 期待結果

- いずれも `DataLoadError`（`no flights after filtering`）が発生し、`store.is_ready is False`

## UT-LOADER-009 OS のエラーは DataLoadError に変換される

- **ID**: UT-LOADER-009
- **観点**: 例外ハンドリング
- **実行手段**: pytest
- **理由**: -

### 概要

ファイル I/O の失敗（`OSError`）が `DataLoadError` に変換されることを確認する。

### 前提条件

- `OagLoader.prepare_source` が `PermissionError("denied")` を送出するモック

### 入力

- `DataLoader(settings, oag=モック).run(store)`

### 期待結果

- `DataLoadError`（`failed to load data`）が発生し、`__cause__` が元の `PermissionError` であること

## UT-LOADER-010 DataLoadError は二重に包まれない

- **ID**: UT-LOADER-010
- **観点**: 例外ハンドリング
- **実行手段**: pytest
- **理由**: -

### 概要

下位が `DataLoadError` を送出した場合、メッセージを変えずにそのまま伝えることを確認する。

### 前提条件

- `OagLoader.prepare_source` が `DataLoadError("boom")` のインスタンス `e` を送出するモック

### 入力

- `DataLoader(settings, oag=モック).run(store)`

### 期待結果

- 送出される例外が `e` と同一のオブジェクトで、メッセージが `boom` のままであること（`failed to load data` が付かない）

## UT-LOADER-011 想定外の例外は握りつぶさず、そのまま伝える

- **ID**: UT-LOADER-011
- **観点**: 例外の発生
- **実行手段**: pytest
- **理由**: -

### 概要

`DuckDB` / `OSError` 以外の例外を `DataLoader` が変換しないことを確認する（設計 3-2「`except Exception` は `ToolRuntime.call` と lifespan の 2 か所だけ」）。

### 前提条件

- `OagLoader.prepare_source` が `"/x/oag.parquet"` を返し、`OagLoader.load_flights` が `ValueError("bug")` を送出するモック

### 入力

- `DataLoader(settings, oag=モック).run(store)`

### 期待結果

- `ValueError("bug")` がそのまま伝わること（`DataLoadError` に変換されない）

## UT-LOADER-012 地点マスタの CSV がない・不正

- **ID**: UT-LOADER-012
- **観点**: 異常値
- **実行手段**: pytest
- **理由**: -

### 概要

地点マスタの不足・不正が、`DataLoader` 経由でも `DataLoadError` になり `READY` にならないことを確認する。

### 前提条件

- OAG は FX-OAG-MAIN

### 入力

| ケース | locations_dir |
|---|---|
| a | 存在しないディレクトリ |
| b | `aliases.csv` だけがない FX-MASTER のコピー |
| c | `airports.csv` の `country` が 3 文字（CHECK 違反）の FX-MASTER のコピー |

### 期待結果

- いずれも `DataLoadError` が発生し、`store.is_ready is False`
- a・b はメッセージにファイル名（a は 3 つすべて、b は `aliases.csv`）が含まれること

## UT-LOADER-013 地点マスタにないコードは WARNING master_mismatch（起動は続ける）

- **ID**: UT-LOADER-013
- **観点**: ログレベル
- **実行手段**: pytest
- **理由**: -

### 概要

`flights` の空港・都市コードが地点マスタにない場合は、警告を出して起動を続けることを確認する（設計 4-3 SQL-L04、5-2）。

### 前提条件

- FX-OAG-MAIN。FX-MASTER のコピーから `airports.csv` の `SYD` の行を削除したもの（目的地側の空港コードが欠ける。`cities.csv` の `SYD` は残す）

### 入力

- `DataLoader(settings).run(store)`

### 期待結果

- 例外が発生せず、`store.is_ready is True`
- `event == "master_mismatch"` のレコードが 1 件で、レベルが `WARNING`
- `missing` 項目が `{"origin_airports": 0, "destination_airports": 1, "origin_cities": 0, "destination_cities": 0}` であること（`destination_airports` が 1）

## UT-LOADER-014 地点マスタと整合していれば警告を出さない

- **ID**: UT-LOADER-014
- **観点**: ログレベル
- **実行手段**: pytest
- **理由**: -

### 概要

整合している場合は `master_mismatch` が出ないことを確認する（UT-LOADER-013 の裏返し）。

### 前提条件

- FX-OAG-MAIN と FX-MASTER（`caplog` を `WARNING` 以上で取得）

### 入力

- `DataLoader(settings).run(store)`

### 期待結果

- `event == "master_mismatch"` のレコードがないこと
- `event == "data_date_range"` のレコードもないこと

## UT-LOADER-015 データの日付が複数あるとき

- **ID**: UT-LOADER-015
- **観点**: 日時・タイムゾーン
- **実行手段**: pytest
- **理由**: -

### 概要

`FLIGHT_DATE` が複数ある場合に、警告を出したうえで `data_date` に最大値を使うことを確認する（設計 4-3 SQL-L05）。

### 前提条件

- FX-OAG-BASE の 2 行（`FLTNO` を変える）。`FLIGHT_DATE` が `2023-01-05` と `2023-01-06`。`locations_dir` は FX-MASTER

### 入力

- `DataLoader(settings).run(store)`

### 期待結果

- `LoadStats.data_date == date(2023, 1, 6)`
- `event == "data_date_range"` の WARNING が 1 件で、`min == "2023-01-05"`、`max == "2023-01-06"` であること
- `FLIGHT_DATE` がすべて同じ日付（UT-LOADER-001）なら、この警告が出ないこと

## UT-LOADER-016 READY の後に再実行する

- **ID**: UT-LOADER-016
- **観点**: 状態遷移
- **実行手段**: pytest
- **理由**: -

### 概要

一度 `READY` になった `DataStore` に対する再読み込みが、データを壊さず拒否されることを確認する（設計 3-4 禁止事項 4）。

### 前提条件

- UT-LOADER-001 を実行して `READY` になった `store`

### 入力

- もう一度 `DataLoader(settings).run(store)`

### 期待結果

- `RuntimeError` が発生すること（`DataLoadError` に変換されない）
- `flights` の件数が 15 のまま、`snapshot()` が `READY` のままであること

## UT-LOADER-017 既定の OagLoader には region と install_extensions が渡される

- **ID**: UT-LOADER-017
- **観点**: 組み合わせ
- **実行手段**: pytest
- **理由**: -

### 概要

`oag` を注入しない場合に、`OagLoader(region, install_extensions=Settings.duckdb_install_extensions)` の形で作られることを確認する。`install_extensions` はキーワード引数で渡され、`Settings.duckdb_install_extensions` の値（既定 `False`、開発時のみ `True`。設計 5-1 `DUCKDB_INSTALL_EXTENSIONS`）がそのまま反映される。

### 前提条件

- `flight_time_mcp.data.loader.OagLoader` をモックに差し替える
- `test_settings` で、次のケースの設定を作る

### 入力

| ケース | Settings |
|---|---|
| a | `aws_region="us-east-1"`（`duckdb_install_extensions` は既定の `False`） |
| b | `aws_region="us-east-1"`、`duckdb_install_extensions=True` |

- 各ケースで `DataLoader(settings)`

### 期待結果

- a: `OagLoader` が 1 回だけ、`("us-east-1", install_extensions=False)` で生成されること
- b: `OagLoader` が 1 回だけ、`("us-east-1", install_extensions=True)` で生成されること
- どちらも `install_extensions` が位置引数ではなくキーワード引数として渡されること（`call_args.kwargs["install_extensions"]` で確認）

### 3-4. LocationMasterLoader

## UT-MASTER-001 3 つの CSV を読み込む

- **ID**: UT-MASTER-001
- **観点**: 正常値
- **実行手段**: pytest
- **理由**: -

### 概要

3 つの CSV がテーブルに入り、空港の件数が返ることを確認する（設計 4-3 SQL-L03）。

### 前提条件

- FX-MASTER、`DataStore().loading_cursor()` のカーソル

### 入力

- `LocationMasterLoader().load(cur, fx_master_dir)`

### 期待結果

- 戻り値が `17`（`airports` の件数。`aliases` の件数ではない）
- `cities` が 15 行、`airports` が 17 行、`location_aliases` が CSV の行数どおりであること
- `airports` の `HND` の行が `city_code='TYO'`、`country='JP'`、`name_ja='羽田空港'`、`departure_flight_count=100`（整数型）であること

## UT-MASTER-002 空文字は NULL にする

- **ID**: UT-MASTER-002
- **観点**: NULL/None処理
- **実行手段**: pytest
- **理由**: -

### 概要

`name_en` / `name_ja` が空文字の行が NULL として入ることを確認する（設計 4-3「空文字は NULL にする」）。

### 前提条件

- `write_master` で、都市 1 件（`name_en=""`、`name_ja="東京"`）、空港 1 件（`name_en="Haneda"`、`name_ja=""`）を作る

### 入力

- `load`

### 期待結果

- `cities.name_en IS NULL`、`cities.name_ja = '東京'`
- `airports.name_en = 'Haneda'`、`airports.name_ja IS NULL`

## UT-MASTER-003 索引を作る

- **ID**: UT-MASTER-003
- **観点**: 出力の正確性
- **実行手段**: pytest
- **理由**: -

### 概要

読み込み後に、地点の照合用の索引が作られることを確認する（設計 4-5）。

### 前提条件

- FX-MASTER

### 入力

- `load` 後に `SELECT index_name FROM duckdb_indexes()`

### 期待結果

- `idx_airports_city_code` と `idx_location_aliases_alias_norm` が含まれること

## UT-MASTER-004 CSV ファイルが欠けている

- **ID**: UT-MASTER-004
- **観点**: 異常値
- **実行手段**: pytest
- **理由**: -

### 概要

3 つのうち 1 つでも欠けたら、テーブルを作る前に `DataLoadError` になることを確認する（設計 1-1「CSV がないなど」）。

### 前提条件

- FX-MASTER のコピー（テストごとに作る）

### 入力

| ケース | 欠けるファイル |
|---|---|
| a | `cities.csv` |
| b | `airports.csv` |
| c | `aliases.csv` |
| d | 3 つすべて（空のディレクトリ） |
| e | ディレクトリ自体が存在しない |
| f | `cities.csv` がディレクトリになっている（ファイルでない） |

### 期待結果

- いずれも `DataLoadError` が発生し、メッセージに欠けているファイル名が（複数ならカンマ区切りで）含まれること
- テーブル（`cities` など）が作られていないこと（`SELECT * FROM cities` が `duckdb.CatalogException`）

## UT-MASTER-005 制約に違反する内容

- **ID**: UT-MASTER-005
- **観点**: 異常値
- **実行手段**: pytest
- **理由**: -

### 概要

DDL の CHECK 制約・主キー・型変換に違反する CSV が、DuckDB の生の例外ではなく `DataLoadError` になることを確認する（設計 4-1）。

### 前提条件

- 正常な FX-MASTER のコピーに、次の 1 行だけ変更を加える（ケースごと）

### 入力

| ケース | 変更 |
|---|---|
| a | `cities.csv` の `country` が 3 文字（`JPN`） |
| b | `cities.csv` の `country` が 1 文字（`J`） |
| c | `cities.csv` の `city_code` が小文字（`tyo`） |
| d | `cities.csv` の `city_code` が 2 文字（`TY`）、または 4 文字（`TYO1`） |
| e | `cities.csv` に同じ `city_code` が 2 行（主キー重複） |
| f | `airports.csv` の `airport_code` が重複 |
| g | `airports.csv` の `departure_flight_count` が `abc`（整数に変換できない） |
| h | `airports.csv` の `departure_flight_count` が `-1`（0 以上の CHECK 違反） |
| i | `aliases.csv` の `kind` が `station` |
| j | `aliases.csv` の `source` が `google` |
| k | `aliases.csv` に同じ `(alias_norm, kind, code)` が 2 行 |
| l | `aliases.csv` の `alias_norm` が空文字 |

### 期待結果

- いずれも `DataLoadError` が発生し、メッセージに `invalid location master` とディレクトリ名が含まれること
- `__cause__` が `duckdb.Error` の派生であること

## UT-MASTER-006 必要な列がない CSV

- **ID**: UT-MASTER-006
- **観点**: 異常値
- **実行手段**: pytest
- **理由**: -

### 概要

必須の列（ヘッダー）が欠けた CSV が `DataLoadError` になることを確認する。

### 前提条件

- FX-MASTER のコピー

### 入力

| ケース | 変更 |
|---|---|
| a | `airports.csv` から `name_ja` 列を削除 |
| b | `aliases.csv` のヘッダー行を削除（データ行が先頭になる） |
| c | `cities.csv` が空ファイル（0 バイト） |

### 期待結果

- いずれも `DataLoadError` が発生すること

## UT-MASTER-007 引用符・カンマ・日本語を含む値

- **ID**: UT-MASTER-007
- **観点**: 文字コード・特殊文字
- **実行手段**: pytest
- **理由**: -

### 概要

CSV の引用符・カンマ・改行・日本語・記号を含む値が、そのまま読み込まれることを確認する。

### 前提条件

- `write_master` で、空港の `name_en = 'Foo, "Bar" Airport'`、`name_ja = 'ジョン・F・ケネディ国際空港'`、別名の `alias = "O'Hare"`（`alias_norm = "o'hare"`）を持つ行を作る（UTF-8、BOM なし）

### 入力

- `load`

### 期待結果

- 空港の `name_en` が `Foo, "Bar" Airport`、`name_ja` が `ジョン・F・ケネディ国際空港`、別名の `alias` が `O'Hare` と完全一致すること

## UT-MASTER-008 ヘッダーだけの CSV

- **ID**: UT-MASTER-008
- **観点**: 境界値
- **実行手段**: pytest
- **理由**: -

### 概要

データ行が 0 件の CSV でも読み込みが成功し、件数 0 が返ることを確認する。

### 前提条件

- 3 つとも見出しだけの CSV

### 入力

- `load`

### 期待結果

- 戻り値が `0`、3 テーブルとも 0 行で、例外が発生しないこと

## UT-MASTER-009 外部キー制約を付けない

- **ID**: UT-MASTER-009
- **観点**: 条件分岐
- **実行手段**: pytest
- **理由**: -

### 概要

マスタ内の参照が不整合（空港の `city_code` が `cities` にない、別名の `code` が空港にない）でも読み込みは成功することを確認する（設計 4-1「外部キー制約は付けない」）。

### 前提条件

- `airports.csv` に `city_code='XXX'`（`cities.csv` にない）の空港、`aliases.csv` に `code='ZZZ'`（空港・都市にない）の別名を入れた CSV

### 入力

- `load`

### 期待結果

- 例外が発生せず、該当の行が各テーブルに入ること

## 4. 対象外・持ち越し

| 項目 | 扱い |
|---|---|
| `FAILED` への遷移・SIGTERM・`/health` の応答 | lifespan（`app.py`）の責務。結合テスト（`create_app` 全体）で確認する |
| 本物の地点マスタ（`data/locations/*.csv`）の内容の妥当性 | B-01 の出力確認（総合テスト・手動確認）に委ねる |
| S3 経由の取得（httpfs / aws 拡張の設定）、拡張の自動インストール（`install_extensions`）の動作 | `oag-loader.md`（UT-OAG-003〜006、062〜067）。実接続は総合テスト（`-m aws`） |
| `DUCKDB_INSTALL_EXTENSIONS` の真偽値の解釈 | `config-and-logging.md`（UT-CFG-015） |
| DuckDB 内部の一時領域（スピルファイル等）が作られないこと | `tempfile` を通らず Python からは観測できないため、UT-LOADER-003 の対象外。必要なら性能・運用の確認（総合）で扱う |
| `DataLoader` を別スレッドで動かす（`anyio.to_thread` / キャンセル） | `app.py` の lifespan の責務。結合テストで確認する |
