# 単体テスト仕様書: oag-loader（OagLoader）

| 項目 | 内容 |
|---|---|
| 作成日 | 2026-12-02 |
| 更新日 | 2026-12-13（S3 取得を boto3 ダウンロードから DuckDB httpfs による直接読み込みに変更したことに伴い、3-1 を `fetch` から `prepare_source` に書き換え。開発時だけ DuckDB 拡張（httpfs・aws）を自動インストールする `install_extensions` に伴い、UT-OAG-005 を補足し UT-OAG-062〜067 を追加） |
| 入力資料 | `docs/specs/detailed-design.md` 0.3（1-1 起動とデータ読み込み、2-3 クラス・モジュール一覧、4-2 OAG 生データからの変換、5-1 定数（S3 のタイムアウト・リトライ・シークレット名）と環境変数 `DUCKDB_INSTALL_EXTENSIONS`、5-2 OAG のコード値・ログのイベント種別 `duckdb_extension_installed`、5-3 メッセージ、6-2 Amazon S3（拡張の入手）、7-2 テストデータ、9 章） |
| 対象 | `src/flight_time_mcp/data/oag.py` の `OagLoader`（`__init__(aws_region, *, install_extensions=False)` / `prepare_source` / `_load_extensions` / `_install_and_load` / `load_flights` / `extract_location_codes` / `_load_raw` / `_build_flights`）、`_try_execute`、`FlightsBuildStats`、`data/oag_schema.py` の列定義、`data/sql.py` の S3 設定用 SQL（`DISABLE_EXTENSION_AUTOINSTALL`、`S3_EXTENSIONS`、`LOAD_S3_EXTENSIONS`、`INSTALL_S3_EXTENSIONS`、`SET_S3_HTTP_OPTIONS`、`CREATE_S3_SECRET`、`S3_SECRET_NAME`） |
| 実行手段 | すべて pytest（`tests/unit/test_oag_loader.py`） |

## 1. テスト方針

- `OagLoader` は「読み込み元の準備（`prepare_source(cur, uri)`）」と「読み込み・変換（`load_flights` / `extract_location_codes`）」の 2 責務を持つ。`prepare_source` は、ローカルパスなら存在を確認してそのまま返し、`s3://` なら DuckDB の httpfs / aws 拡張を使って S3 を直接読めるようにカーソルを設定して URI を返す（ファイルのダウンロード・コピーはしない）。変換は**実際の DuckDB（インメモリ）と小さな Parquet**で確認する（SQL の挙動そのものが検証対象のため、DuckDB はモックしない）。
- `prepare_source` は **DuckDB カーソルのモック**（`MagicMock(spec=duckdb.DuckDBPyConnection)`）で確認する。カーソルの `execute` に渡された SQL（と引数）を順に記録し、実行された SQL の内容と順序、失敗時の例外変換を検証する。拡張のインストールやネットワーク接続は発生しない（外部ネットワーク（S3）には接続しない）。ローカルパスの確認は `tmp_path` のファイルで行う。
- 拡張の自動インストール（`install_extensions=True`、開発時のみ）も同じカーソルのモックで確認する。「特定の SQL（`LOAD httpfs` など）の n 回目の実行だけが `duckdb.IOException` を送出する」モックを用い、実行された SQL の順序（`LOAD` → 失敗 → `INSTALL` → `LOAD`）と、`caplog` で取得した WARNING `duckdb_extension_installed` の件数・`extension` の値を検証する。実際の `INSTALL`（拡張のダウンロード）は行わない。
- `load_flights` / `extract_location_codes` の読み込み元引数は `source: str`（ローカルパスまたは `s3://` URI の文字列）。テストでは `str(path)` を渡す。
- 除外条件（設計 4-2 SQL-L02、5-2）は「残す値」と「除外する値」の両方を確認する。除外条件は 1 行ずつ独立に確認し、他の列は正常値（FX-OAG-BASE）にしておく。
- 時刻・所要時間・日のずれは境界値（0 / 1439 / 1440、ELPTIM の 0 と 1）を確認する。
- ログ（`rows_dropped`、`duckdb_extension_installed`）は `caplog` で、イベント名・レベル・件数を確認する。

## 2. テストデータ方針

### 2-1. OAG Parquet の作り方（`tests/fixtures/make_fixtures.py`）

- 本物と同じ形式で作る。**列名なしの 53 列（`_COL_0`〜`_COL_52`）、全列 VARCHAR**。列の順序は `OAG_COLUMNS`（設計 2-3 `data/oag_schema.py`）に従う（`_COL_i` が `OAG_COLUMNS[i]`）。
- 生成関数 `write_oag_parquet(path, rows)` を用意する。`rows` は「OAG の列名 → 値」の辞書のリストで、指定しなかった列は FX-OAG-BASE の値で埋める。ケースでは「上書きする列」だけを書く。
- 値が `NULL` の列は Parquet の NULL として書く（空文字とは区別する）。
- テストごとに `tmp_path` へ作り、テスト間で共有しない（冪等・順序非依存）。

### 2-2. FX-OAG-BASE（正常な 1 行の既定値）

| 列 | 値 | 列 | 値 |
|---|---|---|---|
| CARRIER | `JL` | ARRAPT / ARRCITY / ARRCTRY | `LHR` / `LON` / `GB` |
| FLTNO | `0001` | ARRTERM | （空文字） |
| FLTSUFFX | （空文字） | DEPTIM | `1000` |
| DEPAPT / DEPCITY / DEPCTRY | `HND` / `TYO` / `JP` | ARRTIM | `1500` |
| DEPTERM | （空文字） | ARRDAY | （空文字） |
| ELPTIM | `01000`（10 時間 0 分） | FLIGHT_DATE | `2023-01-05` |
| STOPS | `0` | GENACFT | `789` |
| SERVICE | `J` | OPERATING | （空文字） |
| DUPCARFL | （空文字） | INTAPT | （空文字） |
| DISTANCE | `5959` | その他の列 | （空文字） |

### 2-3. FX-OAG-MAIN（総合的な小データ、32 行）

`tests/fixtures/oag_main.parquet`。**他の仕様書（data-store-and-loader、flight-service）も同じデータを使う**。上書きする列だけを示す（他は FX-OAG-BASE）。

**(a) 残る行（15 行）**

| 行 | 上書きする列 |
|---|---|
| M01 | FLTNO=`0043`, FLTSUFFX=NULL, DEPTERM=`3`, ARRTERM=`2`, DEPTIM=`2225`, ARRTIM=`0355`, ARRDAY=`1`, ELPTIM=`01430`, DUPCARFL=`BA:0007/AA:6003` |
| M02 | CARRIER=`NH`, FLTNO=`0211`, ARRTERM=`2`, DEPTIM=`1100`, ARRTIM=`1635`, ELPTIM=`01435`, GENACFT=`77W`, DUPCARFL=NULL, DISTANCE=NULL |
| M03 | CARRIER=`BA`, FLTNO=`0008`, DEPAPT=`NRT`, ARRAPT=`LGW`, DEPTIM=`1000`, ARRTIM=`1520`, ELPTIM=`01420`, GENACFT=`388`, DISTANCE=`6000` |
| M04 | FLTNO=`0401`, DEPTIM=`0900`, ARRTIM=`1900`, ELPTIM=`01800`, STOPS=`1`, INTAPT=`ANC`, GENACFT=`788`, DISTANCE=`6500` |
| M05 | FLTNO=`0403`, DEPTIM=`1500`, ARRTIM=`0600`, ARRDAY=`1`, ELPTIM=`02000`, STOPS=`2`, INTAPT=`ANC SEA`, GENACFT=`788`, DISTANCE=`6500` |
| M06 | CARRIER=`BA`, FLTNO=`0005`, DEPAPT=`LHR`, DEPCITY=`LON`, DEPCTRY=`GB`, ARRAPT=`HND`, ARRCITY=`TYO`, ARRCTRY=`JP`, DEPTIM=`1300`, ARRTIM=`0925`, ARRDAY=`1`, ELPTIM=`01325`, GENACFT=`744` |
| M07 | FLTNO=`0005`, DEPAPT=`JFK`, DEPCITY=`NYC`, DEPCTRY=`US`, ARRAPT=`HND`, ARRCITY=`TYO`, ARRCTRY=`JP`, DEPTIM=`1100`, ARRTIM=`1400`, ARRDAY=`1`, ELPTIM=`01300`, GENACFT=`77W` |
| M08 | FLTNO=`0072`, ARRAPT=`HNL`, ARRCITY=`HNL`, ARRCTRY=`US`, DEPTIM=`0600`, ARRTIM=`1800`, ARRDAY=`P`, ELPTIM=`00700` |
| M09 | FLTNO=`0000`, ARRAPT=`HNL`, ARRCITY=`HNL`, ARRCTRY=`US`, DEPTIM=`0000`, ARRTIM=`2359`, ARRDAY=`2`, ELPTIM=`01000` |
| M10 | FLTNO=`0001`, ARRAPT=`HNL`, ARRCITY=`HNL`, ARRCTRY=`US`, DEPTIM=`2359`, ARRTIM=`0000`, ELPTIM=`00001` |
| M11 | FLTNO=`0771`, FLTSUFFX=`A`, ARRAPT=`SYD`, ARRCITY=`SYD`, ARRCTRY=`AU`, DEPTIM=`0800`, ARRTIM=`1830`, ELPTIM=`00930`, SERVICE=`J` |
| M12 | CARRIER=`QF`, FLTNO=`0026`, ARRAPT/ARRCITY/ARRCTRY=`SYD`/`SYD`/`AU`, DEPTIM=`0900`, ARRTIM=`1930`, ELPTIM=`00930`, SERVICE=`S` |
| M13 | CARRIER=`QF`, FLTNO=`0027`, 行き先は M12 と同じ, DEPTIM=`1000`, ARRTIM=`2030`, ELPTIM=`00930`, SERVICE=`G` |
| M14 | CARRIER=`QF`, FLTNO=`0028`, 行き先は M12 と同じ, DEPTIM=`1100`, ARRTIM=`2130`, ELPTIM=`00930`, SERVICE=`Q` |
| M15 | CARRIER=`QF`, FLTNO=`0029`, 行き先は M12 と同じ, DEPTIM=`1200`, ARRTIM=`2230`, ELPTIM=`00930`, SERVICE=`C` |

**(b) 除外条件で落ちる行（11 行、すべて HND→LHR）** — 結果に出てはならない（出れば HND→LHR / TYO→LON の検索に紛れ込むため、検出できる）

| 行 | 上書きする列 |
|---|---|
| X01〜X05 | FLTNO=`9001`〜`9005`、SERVICE=`F`（X01）/ `A`（X02）/ `M`（X03）/ `U`（X04）/ `V`（X05） |
| X06 | CARRIER=`BA`, FLTNO=`0007`, OPERATING=`N`（販売のみ） |
| X07〜X10 | FLTNO=`9007`〜`9010`、GENACFT=`TRN`（X07）/ `BUS`（X08）/ `LCH`（X09）/ `TRS`（X10） |
| X11 | FLTNO=`9011`, ARRAPT=`HND`, ARRCITY=`TYO`（出発地と到着地が同じ） |

**(c) 除外条件は満たすが時刻等が不正で落ちる行（6 行、すべて HND→LHR）**

| 行 | 上書きする列 |
|---|---|
| D01 | FLTNO=`9101`, DEPTIM=`ABCD`（数値でない） |
| D02 | FLTNO=`9102`, DEPTIM=`2400`（1440 分） |
| D03 | FLTNO=`9103`, ARRTIM=`2460`（1500 分） |
| D04 | FLTNO=`9104`, ELPTIM=`00000`（所要時間 0） |
| D05 | FLTNO=`9105`, ARRDAY=`3`（範囲外） |
| D06 | FLTNO=`9106`, ARRDAY=`X`（数値でも `P` でもない） |

**件数**: raw 32 行、除外条件に合う行（filtered）21 行、挿入（inserted）15 行、落とした行（dropped）6 行。

## 3. テストケース一覧

### 3-1. prepare_source（読み込み元の準備）

## UT-OAG-001 ローカルパスはそのまま返す

- **ID**: UT-OAG-001
- **観点**: 正常値
- **実行手段**: pytest
- **理由**: -

### 概要

`s3://` で始まらない URI はローカルファイルとして扱い、存在を確認したうえでそのパスを文字列のまま返し、DuckDB に SQL を実行しないことを確認する（設計 5-1 `OAG_PARQUET_URI`）。

### 前提条件

- `tmp_path` に空でもよい Parquet ファイル `a.parquet` を作る
- DuckDB カーソルのモック（`mock_cur`）。実行された SQL を記録する

### 入力

- `OagLoader("ap-northeast-1").prepare_source(mock_cur, str(tmp_path / "a.parquet"))`

### 期待結果

- 戻り値が入力のパス文字列（`str(tmp_path / "a.parquet")`）と等しいこと
- `mock_cur.execute` が一度も呼ばれないこと（SQL を実行しない）

## UT-OAG-002 ローカルパスが存在しない

- **ID**: UT-OAG-002
- **観点**: 異常値
- **実行手段**: pytest
- **理由**: -

### 概要

存在しないローカルパスは `DataLoadError` になることを確認する（設計 1-1 の読み込み失敗）。

### 前提条件

- DuckDB カーソルのモック（`mock_cur`）

### 入力

| ケース | uri |
|---|---|
| a | `tmp_path / "none.parquet"`（存在しない） |
| b | `tmp_path`（ディレクトリ） |
| c | `""`（空文字） |
| d | `http://example.com/a.parquet`（`s3://` 以外のスキームはローカルパス扱い） |

### 期待結果

- いずれも `DataLoadError` が発生し、メッセージに `OAG file not found` と入力の URI が含まれること
- `mock_cur.execute` が呼ばれないこと（S3 の設定もネットワークアクセスも発生しない）

## UT-OAG-003 S3 を httpfs で直接読む設定を順に実行し、URI を返す

- **ID**: UT-OAG-003
- **観点**: 正常値
- **実行手段**: pytest
- **理由**: -

### 概要

`s3://<bucket>/<key>` が指定されたとき、ダウンロードはせず、DuckDB の拡張の自動インストールを無効にしてから httpfs / aws 拡張を読み込み、タイムアウト・リトライを設定し、S3 シークレットを作成して、URI をそのまま返すことを確認する（設計 5-1 定数「HTTP タイムアウト 10 秒、リトライ 2 回」、6-2 Amazon S3）。

### 前提条件

- DuckDB カーソルのモック（`mock_cur`）。`execute` の呼び出し（SQL と引数）を順に記録する
- リージョンは `OagLoader("ap-northeast-1")` で渡す

### 入力

- `OagLoader("ap-northeast-1").prepare_source(mock_cur, "s3://wikivoyage-bucket/pages/oag-export/data")`

### 期待結果

- 戻り値が入力の URI 文字列（`s3://wikivoyage-bucket/pages/oag-export/data`）と等しいこと
- `mock_cur.execute` の呼び出しが、次の順序・内容とちょうど一致すること（過不足・順序違いがないこと）
  1. `sql.DISABLE_EXTENSION_AUTOINSTALL`（`SET autoinstall_known_extensions = false`）
  2. `LOAD httpfs`
  3. `LOAD aws`
  4. `SET http_timeout = 10`
  5. `SET http_retries = 2`
  6. `sql.CREATE_S3_SECRET` と、パラメータ `{"region": "ap-northeast-1"}`
- `INSTALL` で始まる SQL が含まれないこと（既定では拡張をインストールしない）

## UT-OAG-004 S3 シークレットの SQL の内容

- **ID**: UT-OAG-004
- **観点**: セキュリティ
- **実行手段**: pytest
- **理由**: -

### 概要

S3 の認証が認証情報チェーン（IAM ロール等）で行われ、リージョンが SQL に埋め込まれずパラメータで渡されること、拡張の自動インストールが無効にされることを、SQL 定数の内容で確認する（設計 6-2。認証情報をコード・SQL に書かない）。あわせて、拡張名と LOAD / INSTALL 文の定数の対応を確認する。

### 前提条件

- なし（`flight_time_mcp.data.sql` の定数を直接確認する。DuckDB には接続しない）

### 入力

- `sql.CREATE_S3_SECRET`、`sql.S3_SECRET_NAME`、`sql.DISABLE_EXTENSION_AUTOINSTALL`、`sql.S3_EXTENSIONS`、`sql.LOAD_S3_EXTENSIONS`、`sql.INSTALL_S3_EXTENSIONS`

### 期待結果

- `CREATE_S3_SECRET` に `PROVIDER credential_chain` が含まれること
- `CREATE_S3_SECRET` に `SECRET <S3_SECRET_NAME> `（シークレット名は定数 `S3_SECRET_NAME` から組み立てられている）が含まれること
- `CREATE_S3_SECRET` に `REGION $region`（名前付きパラメータ）が含まれ、具体的なリージョン名・アクセスキー等の値が含まれないこと
- `DISABLE_EXTENSION_AUTOINSTALL == "SET autoinstall_known_extensions = false"` であること
- `S3_EXTENSIONS == ("httpfs", "aws")`、`LOAD_S3_EXTENSIONS == ("LOAD httpfs", "LOAD aws")`、`INSTALL_S3_EXTENSIONS == ("INSTALL httpfs", "INSTALL aws")` であること（3 つの長さが同じで、同じ順序で対応すること）

## UT-OAG-005 S3 の設定に失敗

- **ID**: UT-OAG-005
- **観点**: 例外ハンドリング
- **実行手段**: pytest
- **理由**: -

### 概要

S3 の設定中に DuckDB が例外を送出した場合、`DataLoadError`（原因の例外を連鎖）に変換されることを確認する。拡張の読み込み失敗と、それ以外の設定失敗でメッセージが区別される（設計 6-2 エラー）。拡張の読み込み失敗（a・b）の詳細（対処方法を示す文言、`INSTALL` を実行しないこと）は UT-OAG-062 で確認する。

### 前提条件

- DuckDB カーソルのモック（`mock_cur`）。`execute` が、下記の SQL を実行しようとしたときだけ `duckdb.IOException("boom")`（このインスタンスを `error` とする）を送出する

### 入力

| ケース | 失敗させる SQL | 期待するメッセージ |
|---|---|---|
| a | `LOAD httpfs` | `failed to load the DuckDB httpfs/aws extensions` |
| b | `LOAD aws` | `failed to load the DuckDB httpfs/aws extensions` |
| c | `SET http_timeout = 10` | `failed to configure S3 access` |
| d | `sql.CREATE_S3_SECRET` | `failed to configure S3 access` |

- 各ケースで `OagLoader("ap-northeast-1").prepare_source(mock_cur, "s3://wikivoyage-bucket/pages/oag-export/data")` を呼ぶ

### 期待結果

- いずれも `DataLoadError` が発生し、メッセージに上表の文言が含まれること
- `__cause__` が元の例外 `error` と同一のオブジェクトであること

## UT-OAG-006 S3 の URI が不正

- **ID**: UT-OAG-006
- **観点**: 異常値
- **実行手段**: pytest
- **理由**: -

### 概要

バケットまたはキーが空の `s3://` URI は、S3 の設定を行う前に `DataLoadError` になることを確認する。

### 前提条件

- DuckDB カーソルのモック（`mock_cur`）

### 入力

| ケース | uri |
|---|---|
| a | `s3://` |
| b | `s3://bucket`（キーなし） |
| c | `s3://bucket/`（キーが空） |
| d | `s3:///key`（バケットなし） |

### 期待結果

- いずれも `DataLoadError`（メッセージに `invalid S3 URI` と入力の URI）が発生すること
- `mock_cur.execute` が呼ばれないこと（SQL を実行しない）

## UT-OAG-062 install_extensions=False では LOAD に失敗しても INSTALL を実行しない（2026-12-13 追加）

- **ID**: UT-OAG-062
- **観点**: 例外ハンドリング
- **実行手段**: pytest
- **理由**: -

### 概要

既定（`install_extensions=False`）では、拡張の LOAD が失敗しても `INSTALL` を実行せず、対処方法（手動インストール、または開発時の環境変数）を示す `DataLoadError` になることを確認する（設計 6-2「拡張の入手」、5-1 `DUCKDB_INSTALL_EXTENSIONS`）。UT-OAG-005 a/b の補強。

### 前提条件

- DuckDB カーソルのモック（`mock_cur`）。`execute` の呼び出しを順に記録する。`execute` が、下記の SQL を実行しようとしたときだけ `duckdb.IOException("boom")`（`error`）を送出する
- `caplog` を `WARNING` 以上で取得

### 入力

| ケース | 失敗させる SQL |
|---|---|
| a | `LOAD httpfs` |
| b | `LOAD aws` |

- 各ケースで `OagLoader("ap-northeast-1")`（`install_extensions` 省略）と、明示的に `install_extensions=False` を渡した場合の両方で `prepare_source(mock_cur, "s3://wikivoyage-bucket/pages/oag-export/data")` を呼ぶ

### 期待結果

- `DataLoadError` が発生し、メッセージに次の 3 つがすべて含まれること
  - `failed to load the DuckDB httpfs/aws extensions`
  - `INSTALL httpfs; INSTALL aws;`
  - `DUCKDB_INSTALL_EXTENSIONS=true`
- `__cause__` が `error` と同一のオブジェクトであること
- `mock_cur.execute` に `INSTALL httpfs` / `INSTALL aws`（`sql.INSTALL_S3_EXTENSIONS`）が一度も渡されないこと
- `event == "duckdb_extension_installed"` のログがないこと
- LOAD の失敗以降の SQL（`SET http_timeout`、`CREATE_S3_SECRET`）が実行されないこと

## UT-OAG-063 install_extensions=True: httpfs の LOAD に失敗したら INSTALL して再 LOAD する（2026-12-13 追加）

- **ID**: UT-OAG-063
- **観点**: 条件分岐
- **実行手段**: pytest
- **理由**: -

### 概要

開発時用の `install_extensions=True` で、`LOAD httpfs` だけが 1 回目に失敗した場合、`INSTALL httpfs` → `LOAD httpfs` → `LOAD aws` の順に実行して成功し、WARNING `duckdb_extension_installed`（`extension=httpfs`）を 1 件出すことを確認する（設計 5-2 ログのイベント種別、6-2）。

### 前提条件

- DuckDB カーソルのモック（`mock_cur`）。`execute` の呼び出しを順に記録する。`LOAD httpfs` は 1 回目だけ `duckdb.IOException("not installed")` を送出し、2 回目以降と他の SQL は成功する
- `caplog` を `WARNING` 以上で取得
- `OagLoader("ap-northeast-1", install_extensions=True)`

### 入力

- `prepare_source(mock_cur, "s3://wikivoyage-bucket/pages/oag-export/data")`

### 期待結果

- 戻り値が入力の URI 文字列と等しいこと
- `execute` の呼び出しが、次の順序で始まること
  1. `sql.DISABLE_EXTENSION_AUTOINSTALL`
  2. `LOAD httpfs`（失敗）
  3. `INSTALL httpfs`
  4. `LOAD httpfs`（成功）
  5. `LOAD aws`（成功）
  - 続けて UT-OAG-003 の 4〜6（タイムアウト・リトライ・シークレット作成）が実行されること。`INSTALL aws` は実行されないこと
- `event == "duckdb_extension_installed"` のログがちょうど 1 件で、レベルが `WARNING`、`extension == "httpfs"` であること

## UT-OAG-064 install_extensions=True: 両方の拡張の LOAD に失敗したら両方 INSTALL する（2026-12-13 追加）

- **ID**: UT-OAG-064
- **観点**: 組み合わせ
- **実行手段**: pytest
- **理由**: -

### 概要

`LOAD httpfs` と `LOAD aws` の両方が 1 回目に失敗した場合、それぞれ INSTALL して再 LOAD し、WARNING が 2 件出ることを確認する。

### 前提条件

- UT-OAG-063 と同じ。ただし `LOAD httpfs` と `LOAD aws` がともに 1 回目だけ失敗する

### 入力

- `prepare_source(mock_cur, "s3://wikivoyage-bucket/pages/oag-export/data")`

### 期待結果

- 戻り値が入力の URI 文字列と等しいこと
- 拡張に関する `execute` の順序が `DISABLE_EXTENSION_AUTOINSTALL`、`LOAD httpfs`（失敗）、`INSTALL httpfs`、`LOAD httpfs`、`LOAD aws`（失敗）、`INSTALL aws`、`LOAD aws` であること
- `event == "duckdb_extension_installed"` のログがちょうど 2 件（WARNING）で、`extension` が順に `httpfs`、`aws` であること

## UT-OAG-065 install_extensions=True でも LOAD が成功すれば INSTALL せず警告も出さない（2026-12-13 追加）

- **ID**: UT-OAG-065
- **観点**: 条件分岐
- **実行手段**: pytest
- **理由**: -

### 概要

拡張が既にインストール済みで LOAD が成功する場合は、`install_extensions=True` でも INSTALL を実行せず、`duckdb_extension_installed` も出さない（余計なダウンロードをしない）ことを確認する。

### 前提条件

- DuckDB カーソルのモック（`mock_cur`）。すべての `execute` が成功する
- `OagLoader("ap-northeast-1", install_extensions=True)`、`caplog` を `WARNING` 以上で取得

### 入力

- `prepare_source(mock_cur, "s3://wikivoyage-bucket/pages/oag-export/data")`

### 期待結果

- 戻り値が入力の URI 文字列と等しいこと
- `execute` の呼び出しが UT-OAG-003 の 6 件とちょうど一致すること（`INSTALL` を含まない）
- `event == "duckdb_extension_installed"` のログが 0 件であること

## UT-OAG-066 install_extensions=True: INSTALL または INSTALL 後の LOAD に失敗（2026-12-13 追加）

- **ID**: UT-OAG-066
- **観点**: 例外ハンドリング
- **実行手段**: pytest
- **理由**: -

### 概要

INSTALL 自体の失敗（オフライン等）、または INSTALL 後の再 LOAD の失敗が、`DataLoadError`（`failed to install the DuckDB <拡張名> extension`、原因の例外を連鎖）に変換され、失敗した拡張の成功を示す WARNING が出ないことを確認する。

### 前提条件

- DuckDB カーソルのモック（`mock_cur`）。`execute` が下記のとおり失敗する。送出する例外は `duckdb.IOException("boom")`（`error`）
- `OagLoader("ap-northeast-1", install_extensions=True)`、`caplog` を `WARNING` 以上で取得

### 入力

| ケース | 失敗させる SQL | 期待するメッセージ |
|---|---|---|
| a | `LOAD httpfs`（1 回目）と `INSTALL httpfs` | `failed to install the DuckDB httpfs extension` |
| b | `LOAD httpfs`（1 回目）と、INSTALL 後の `LOAD httpfs`（2 回目） | `failed to install the DuckDB httpfs extension` |
| c | `LOAD aws`（1 回目）と `INSTALL aws`（`httpfs` の LOAD は成功） | `failed to install the DuckDB aws extension` |
| d | `LOAD aws`（1 回目）と、INSTALL 後の `LOAD aws`（2 回目） | `failed to install the DuckDB aws extension` |

- 各ケースで `prepare_source(mock_cur, "s3://wikivoyage-bucket/pages/oag-export/data")` を呼ぶ

### 期待結果

- いずれも `DataLoadError` が発生し、メッセージに上表の文言が含まれること
- `__cause__` が `error` と同一のオブジェクトであること
- `event == "duckdb_extension_installed"` のログが 0 件であること（INSTALL を試みた拡張が失敗しているため。c・d では `httpfs` の LOAD が成功しており INSTALL も実行されない）
- 失敗後にタイムアウト設定・シークレット作成（`SET http_timeout`、`CREATE_S3_SECRET`）が実行されないこと

## UT-OAG-067 install_extensions はキーワード専用で、既定は False（2026-12-13 追加）

- **ID**: UT-OAG-067
- **観点**: 正常値
- **実行手段**: pytest
- **理由**: -

### 概要

`OagLoader(aws_region, *, install_extensions=False)` のシグネチャを確認する。位置引数で誤って有効化されないこと、既定が無効であることを固定する（本番で INSTALL が走らないようにするため）。

### 前提条件

- DuckDB カーソルのモック（`mock_cur`）。`LOAD httpfs` が `duckdb.IOException` を送出する

### 入力

- (a) `OagLoader("ap-northeast-1")` で `prepare_source`
- (b) `OagLoader("ap-northeast-1", install_extensions=True)` で `prepare_source`
- (c) `OagLoader("ap-northeast-1", True)`（位置引数）
- (d) `inspect.signature(OagLoader.__init__)`

### 期待結果

- (a) 既定で無効。`INSTALL` が実行されず `DataLoadError` になること
- (b) 有効。`INSTALL httpfs` が実行されること
- (c) `TypeError` が発生すること
- (d) `install_extensions` の kind が `KEYWORD_ONLY`、既定値が `False` であること

### 3-2. 読み込み（列の割り当てと列数チェック）

## UT-OAG-010 53 列の Parquet を読み込む

- **ID**: UT-OAG-010
- **観点**: 正常値
- **実行手段**: pytest
- **理由**: -

### 概要

`_COL_0`〜`_COL_52` の 53 列を持つ Parquet が読め、`OAG_COLUMNS` の名前が順に割り当てられることを確認する（設計 4-2 SQL-L01）。

### 前提条件

- FX-OAG-BASE の 1 行だけの Parquet（`CARRIER=JL`、`FLTNO=0001`、`DEPAPT=HND`、`ARRAPT=LHR`）
- `DataStore().loading_cursor()` で得たカーソル

### 入力

- `OagLoader.load_flights(cur, source)`（`source` は Parquet のパス文字列 `str(path)`）

### 期待結果

- 例外が発生しないこと
- `flights` に 1 行入り、`carrier = 'JL'`、`origin_airport = 'HND'`、`destination_airport = 'LHR'` であること（列の割り当てがずれていないこと）
- `OAG_COLUMNS` の長さが 53 で、`EXPECTED_OAG_COLUMN_COUNT == 53` であること

## UT-OAG-011 列数が 53 でない

- **ID**: UT-OAG-011
- **観点**: 異常値
- **実行手段**: pytest
- **理由**: -

### 概要

列数が 53 以外の Parquet は `DataLoadError` になることを確認する（設計 4-2「53 でなければ `DataLoadError`」）。

### 前提条件

- 行は FX-OAG-BASE の 1 行。列だけを減らす・増やした Parquet を作る

### 入力

| ケース | 列 |
|---|---|
| a | `_COL_0`〜`_COL_51`（52 列、境界値 -1） |
| b | `_COL_0`〜`_COL_53`（54 列、境界値 +1） |
| c | `_COL_0` の 1 列だけ |
| d | 0 列に相当する、`_COL_` で始まらない列名のみ（`CARRIER`、`FLTNO` など実列名を持つ 53 列） |

### 期待結果

- いずれも `DataLoadError` が発生すること
- a・b・c はメッセージに実際の列数と `expected 53` が含まれること（a: `52`、b: `54`、c: `1`）
- d は列数 0 として扱われ、同様に `DataLoadError` になること
- `flights` テーブルに行が入っていないこと

## UT-OAG-012 Parquet として読めないファイル

- **ID**: UT-OAG-012
- **観点**: 異常値
- **実行手段**: pytest
- **理由**: -

### 概要

壊れたファイル・Parquet でないファイルが、DuckDB の生の例外ではなく `DataLoadError` になることを確認する。

### 前提条件

- `tmp_path` にテキスト `not parquet` を書いたファイル、および 0 バイトのファイルを作る

### 入力

- 上の各ファイルで `OagLoader.load_flights(cur, str(path))`

### 期待結果

- `DataLoadError` が発生し、メッセージに `failed to read OAG parquet schema` が含まれること
- `__cause__` が `duckdb.Error` の派生であること

### 3-3. 除外条件（設計 4-2 SQL-L02、5-2）

## UT-OAG-020 SERVICE: 旅客便のコードは残す

- **ID**: UT-OAG-020
- **観点**: 条件分岐
- **実行手段**: pytest
- **理由**: -

### 概要

`SERVICE` が `J` `S` `G` `Q` `C` の行が `flights` に入ることを確認する。

### 前提条件

- FX-OAG-BASE の行を 5 行（`FLTNO` を `0001`〜`0005` にして主キーを分ける）。`SERVICE` を上から順に `J` / `S` / `G` / `Q` / `C`

### 入力

- `load_flights`

### 期待結果

- `flights` が 5 行で、5 つの便すべてが存在すること
- `dropped_rows == 0`

## UT-OAG-021 SERVICE: 貨物・陸上交通・その他は除外する

- **ID**: UT-OAG-021
- **観点**: 条件分岐
- **実行手段**: pytest
- **理由**: -

### 概要

`F` `A` `M`（貨物・郵便）、`U`（陸上交通）、`V`（トラック輸送）と、一覧にない値が除外されることを確認する（設計 5-2）。

### 前提条件

- FX-OAG-BASE の行を `SERVICE` ごとに 1 行ずつ（`FLTNO` を変えて主キーを分ける）

### 入力

| SERVICE |
|---|
| `F` / `A` / `M` / `U` / `V` |
| `X`（一覧にない値）、`""`（空文字）、`j`（小文字） |

### 期待結果

- 各行について `flights` に入らないこと（件数 0）
- 除外された行は `filtered_rows` に数えられず、`dropped_rows` にもならないこと（`rows_dropped` が出ないこと）

## UT-OAG-022 OPERATING: 販売のみ（N）を除外し、運航側（O）と空欄は残す

- **ID**: UT-OAG-022
- **観点**: 条件分岐
- **実行手段**: pytest
- **理由**: -

### 概要

コードシェアの販売側（`N`）が除外され、実運航側（`O`）と空欄（コードシェアなし）が残ることを確認する（設計 5-2）。

### 前提条件

- FX-OAG-BASE の行を 3 行（`FLTNO` を変える）。`OPERATING` が `N` / `O` / `""`

### 入力

- `load_flights`

### 期待結果

- `flights` に `O` の行と空欄の行の 2 行だけが入り、`N` の行は入らないこと

## UT-OAG-023 GENACFT: 列車・バス・ボート・陸上交通を除外する

- **ID**: UT-OAG-023
- **観点**: 条件分岐
- **実行手段**: pytest
- **理由**: -

### 概要

`TRN`（列車）`BUS`（バス）`LCH`（ボート）`TRS`（陸上交通）が除外され、通常の機材コードが残ることを確認する（設計 5-2）。

### 前提条件

- FX-OAG-BASE の行を `GENACFT` ごとに 1 行ずつ（`FLTNO` を変える）

### 入力

| GENACFT | 期待 |
|---|---|
| `TRN` / `BUS` / `LCH` / `TRS` | 除外 |
| `789` / `77W` / `388` | 残る |

### 期待結果

- 上表のとおり、除外対象は `flights` に入らず、残る行は入ること

## UT-OAG-024 出発空港と到着空港が同じ行を除外する

- **ID**: UT-OAG-024
- **観点**: 条件分岐
- **実行手段**: pytest
- **理由**: -

### 概要

`DEPAPT = ARRAPT` の行が除外されることを確認する（`flights` には `CHECK (origin_airport <> destination_airport)` がある、設計 4-1）。

### 前提条件

- FX-OAG-BASE の行を 2 行。1 行目は `DEPAPT=ARRAPT=HND`（`DEPCITY=ARRCITY=TYO`）、2 行目は通常（`HND`→`LHR`）

### 入力

- `load_flights`

### 期待結果

- 例外（CHECK 制約違反）が発生せず、通常の行だけが `flights` に入ること

## UT-OAG-025 除外対象の列が NULL の行

- **ID**: UT-OAG-025
- **観点**: NULL/None処理
- **実行手段**: pytest
- **理由**: -

### 概要

除外条件に使う列が NULL の行の扱いを固定する。SQL の 3 値論理により、`SERVICE`・`OPERATING`・`GENACFT` が NULL の行は条件が真にならず `flights` に入らないことを確認する。

### 前提条件

- FX-OAG-BASE の行を 3 行（`FLTNO` を変える）。それぞれ `SERVICE=NULL` / `OPERATING=NULL` / `GENACFT=NULL`

### 入力

- `load_flights`

### 期待結果

- `flights` が 0 行であること（例外が発生しないこと）

### 備考

設計は「`OPERATING` 空欄 → 残す」とのみ定め、NULL は規定していない。本番データの欠損は空文字で表現される前提（要確認）で、NULL の行を暗黙に落とす現在の実装を仕様として固定する。

### 3-4. 時刻・所要時間・日のずれの変換（設計 4-2）

## UT-OAG-030 出発・到着時刻（HHMM）を 0 時からの分に変換する

- **ID**: UT-OAG-030
- **観点**: 正常値
- **実行手段**: pytest
- **理由**: -

### 概要

`DEPTIM` / `ARRTIM`（`HHMM`）が `HH*60 + MM` になることを確認する。

### 前提条件

- FX-OAG-BASE の行を `FLTNO` を変えて 4 行

### 入力

| DEPTIM | ARRTIM | 期待する departure_minute | 期待する arrival_minute |
|---|---|---|---|
| `0000` | `2359` | 0 | 1439 |
| `0001` | `0100` | 1 | 60 |
| `1000` | `1500` | 600 | 900 |
| `2225` | `0355` | 1345 | 235 |

### 期待結果

- 上表の値が `flights.departure_minute` / `arrival_minute` に入ること（`ARRDAY` は空欄）

## UT-OAG-031 所要時間（HHHMM）を分に変換する

- **ID**: UT-OAG-031
- **観点**: 正常値
- **実行手段**: pytest
- **理由**: -

### 概要

`ELPTIM` が 3 桁の時間 + 2 桁の分（`HHHMM`）として分に変換されることを確認する。

### 前提条件

- FX-OAG-BASE の行を `FLTNO` を変えて複数行

### 入力

| ELPTIM | 期待する duration_minutes |
|---|---|
| `00001` | 1 |
| `00059` | 59 |
| `00100` | 60 |
| `00930` | 570 |
| `01430` | 870 |
| `01435` | 875 |
| `10030` | 6030（3 桁の時間が 100 以上） |

### 期待結果

- 上表の値が `flights.duration_minutes` に入ること

## UT-OAG-032 ARRDAY の変換

- **ID**: UT-OAG-032
- **観点**: 条件分岐
- **実行手段**: pytest
- **理由**: -

### 概要

`ARRDAY` の空欄 → 0、`1` → 1、`2` → 2、`P` → -1 を確認する（設計 5-2）。

### 前提条件

- FX-OAG-BASE の行を `FLTNO` を変えて 5 行

### 入力

| ARRDAY | 期待する arrival_day_offset |
|---|---|
| `""` | 0 |
| NULL | 0 |
| `1` | 1 |
| `2` | 2 |
| `P` | -1 |

### 期待結果

- 上表の値が `flights.arrival_day_offset` に入ること

## UT-OAG-033 不正な時刻・所要時間・日のずれの行は落とす

- **ID**: UT-OAG-033
- **観点**: 異常値
- **実行手段**: pytest
- **理由**: -

### 概要

除外条件には合うが、時刻・所要時間・日のずれが不正な行が `flights` に入らず、例外にもならないことを確認する（設計 4-2「`WHERE` で落とす」）。

### 前提条件

- FX-OAG-BASE の行を 1 行ずつの Parquet（ケースごと）。`FLTNO` は適当

### 入力

| ケース | 上書きする列 | 理由 |
|---|---|---|
| a | DEPTIM=`ABCD` | 数値でない |
| b | DEPTIM=`2400` | 1440 分（上限 1439 を 1 超える） |
| c | ARRTIM=`2460` | 1500 分 |
| d | ARRTIM=`XX99` | 数値でない |
| e | ELPTIM=`00000` | 所要時間 0（下限の 1 を 1 下回る） |
| f | ELPTIM=`ABCDE` | 数値でない |
| g | ARRDAY=`3` | 範囲外（上限 2 を超える） |
| h | ARRDAY=`X` | 数値でも `P` でもない |
| i | DEPTIM=`""`（空文字） | 変換できない |
| j | DEPTIM=NULL | NULL |

### 期待結果

- いずれも `flights` が 0 行で、例外が発生しないこと
- `FlightsBuildStats` が `filtered_rows == 1`、`inserted_rows == 0`、`dropped_rows == 1` であること

## UT-OAG-034 時刻・所要時間・日のずれの境界値（落とされない最大・最小）

- **ID**: UT-OAG-034
- **観点**: 境界値
- **実行手段**: pytest
- **理由**: -

### 概要

有効範囲の端（0 分・1439 分・所要 1 分・`ARRDAY=2`・`P`）が落とされずに入ることを確認する（UT-OAG-033 の裏返し）。

### 前提条件

- FX-OAG-MAIN の M08〜M10

### 入力

- `load_flights`（FX-OAG-MAIN）

### 期待結果

- M08（`ARRDAY=P`）: `arrival_day_offset == -1`、`departure_minute == 360`、`arrival_minute == 1080`、`duration_minutes == 420`
- M09: `departure_minute == 0`、`arrival_minute == 1439`、`arrival_day_offset == 2`
- M10: `departure_minute == 1439`、`arrival_minute == 0`、`duration_minutes == 1`
- 3 行とも `flights` に存在すること

### 3-5. 項目の変換

## UT-OAG-040 便名の組み立て（先頭ゼロ・サフィックス）

- **ID**: UT-OAG-040
- **観点**: 条件分岐
- **実行手段**: pytest
- **理由**: -

### 概要

`flight_no`（先頭のゼロを除く）、`flight_suffix`（サフィックスなしは空文字）、`flight_number`（`CARRIER + flight_no + suffix`）が設計 4-2 のとおりになることを確認する。

### 前提条件

- FX-OAG-BASE の行を 1 行ずつ（`CARRIER=JL`）

### 入力

| FLTNO | FLTSUFFX | 期待する flight_no | 期待する flight_suffix | 期待する flight_number |
|---|---|---|---|---|
| `0043` | NULL | `43` | `""` | `JL43` |
| `0043` | `""` | `43` | `""` | `JL43` |
| `0043` | `A` | `43` | `A` | `JL43A` |
| `0000` | `""` | `0` | `""` | `JL0` |
| `0100` | `""` | `100` | `""` | `JL100`（末尾のゼロは残る） |
| `1234` | `""` | `1234` | `""` | `JL1234` |
| `9` | `""` | `9` | `""` | `JL9` |

### 期待結果

- 上表のとおり。`flight_suffix` が NULL にならないこと（主キーに含むため、設計 4-1）

## UT-OAG-041 同じ便名で区間が違う行は主キーで区別される

- **ID**: UT-OAG-041
- **観点**: 組み合わせ
- **実行手段**: pytest
- **理由**: -

### 概要

同じ `CARRIER` `FLTNO` `FLTSUFFX` でも、出発空港・到着空港が違えば別の行として入ることを確認する（主キーは `carrier, flight_no, flight_suffix, origin_airport, destination_airport`）。

### 前提条件

- 2 行: `JL 0031 HND→SIN`、`JL 0031 SIN→SYD`（FX-OAG-BASE の他の列は既定値）

### 入力

- `load_flights`

### 期待結果

- 例外が発生せず、`flights` に 2 行入ること

## UT-OAG-042 ターミナルの空文字は NULL にする

- **ID**: UT-OAG-042
- **観点**: NULL/None処理
- **実行手段**: pytest
- **理由**: -

### 概要

`DEPTERM` / `ARRTERM` が空文字なら NULL、値があればそのまま入ることを確認する。

### 前提条件

- FX-OAG-MAIN の M01・M02

### 入力

- `load_flights`（FX-OAG-MAIN）

### 期待結果

- M01: `origin_terminal == '3'`、`destination_terminal == '2'`
- M02: `origin_terminal IS NULL`（空文字から）、`destination_terminal == '2'`
- M03: 両方 `NULL`

## UT-OAG-043 経由地（INTAPT）の抽出

- **ID**: UT-OAG-043
- **観点**: 条件分岐
- **実行手段**: pytest
- **理由**: -

### 概要

`INTAPT` から 3 文字の空港コードが順に取り出され、空・NULL では空のリストになることを確認する（`regexp_extract_all(INTAPT, '[A-Z0-9]{3}')`）。

### 前提条件

- FX-OAG-BASE の行を `FLTNO` を変えて複数行

### 入力

| INTAPT | 期待する via_airports |
|---|---|
| `""` | `[]` |
| NULL | `[]` |
| `ANC` | `["ANC"]` |
| `ANC SEA`（空白区切り） | `["ANC", "SEA"]` |
| `ANCSEA`（区切りなし） | `["ANC", "SEA"]` |
| `AB`（3 文字に満たない） | `[]` |

### 期待結果

- 上表のとおり（`via_airports` は NULL にならない）。FX-OAG-MAIN の M04 は `["ANC"]`、M05 は `["ANC", "SEA"]` になること

## UT-OAG-044 コードシェア（DUPCARFL）の変換

- **ID**: UT-OAG-044
- **観点**: 条件分岐
- **実行手段**: pytest
- **理由**: -

### 概要

`DUPCARFL`（`キャリア:便番号/…`）が `キャリア + 先頭ゼロなしの便番号` のリストになることを確認する。

### 前提条件

- FX-OAG-BASE の行を `FLTNO` を変えて複数行

### 入力

| DUPCARFL | 期待する codeshares |
|---|---|
| `""` | `[]` |
| NULL | `[]` |
| `BA:0007` | `["BA7"]` |
| `BA:0007/AA:6003` | `["BA7", "AA6003"]` |
| `QF:0000` | `["QF0"]` |
| `BA:0007/AA:6003/QF:0100` | `["BA7", "AA6003", "QF100"]` |

### 期待結果

- 上表のとおり（`codeshares` は NULL にならない）。FX-OAG-MAIN の M01 は `["BA7", "AA6003"]`、M02（NULL）は `[]`

## UT-OAG-045 その他の項目（都市・機材・距離・日付・停止回数）

- **ID**: UT-OAG-045
- **観点**: 出力の正確性
- **実行手段**: pytest
- **理由**: -

### 概要

出発・到着の都市コード、機材コード、距離、停止回数、日付が対応する列にそのまま（型変換のみ）入ることを確認する。

### 前提条件

- FX-OAG-MAIN の M01・M02・M04

### 入力

- `load_flights`（FX-OAG-MAIN）

### 期待結果

- M01: `origin_city == 'TYO'`、`destination_city == 'LON'`、`aircraft == '789'`、`distance_miles == 5959`（整数）、`stops == 0`、`flight_date == date(2023, 1, 5)`
- M02: `aircraft == '77W'`、`distance_miles IS NULL`
- M04: `stops == 1`、`distance_miles == 6500`

### 3-6. 件数・ログ・後始末

## UT-OAG-050 読み込みの集計（FlightsBuildStats）

- **ID**: UT-OAG-050
- **観点**: 出力の正確性
- **実行手段**: pytest
- **理由**: -

### 概要

総行数、除外条件に合う行数、挿入した行数、落とした行数が正しく集計されることを確認する（設計 4-2「落とした件数 = 除外条件に合う行数 − 挿入件数」）。

### 前提条件

- FX-OAG-MAIN

### 入力

- `load_flights`（FX-OAG-MAIN）

### 期待結果

- 戻り値が `FlightsBuildStats(raw_rows=32, filtered_rows=21, inserted_rows=15, dropped_rows=6)` 相当であること（`dropped_rows` は `filtered_rows - inserted_rows`）
- `flights` の件数が 15 であること
- 除外条件で落ちる行（X01〜X11）と不正な行（D01〜D06）の便番号（`9001`〜`9011`、`9101`〜`9106`、および `BA7`）が `flights` に存在しないこと

## UT-OAG-051 落とした行があれば WARNING rows_dropped を出す

- **ID**: UT-OAG-051
- **観点**: ログの正確性
- **実行手段**: pytest
- **理由**: -

### 概要

不正な行を 1 行以上落とした場合に、`rows_dropped` が WARNING で 1 回だけ出ることを確認する（設計 4-2、5-2 のイベント一覧）。

### 前提条件

- FX-OAG-MAIN、`caplog` を `WARNING` 以上で取得

### 入力

- `load_flights`（FX-OAG-MAIN）

### 期待結果

- ログレコードのうち `event == "rows_dropped"` のものがちょうど 1 件で、レベルが `WARNING` であること
- 件数を示す項目（`dropped_rows`）が `6` であること

## UT-OAG-052 落とした行がなければ rows_dropped を出さない

- **ID**: UT-OAG-052
- **観点**: ログレベル
- **実行手段**: pytest
- **理由**: -

### 概要

不正な行がなければ警告が出ないことを確認する（除外条件で落ちた行は警告の対象ではない）。

### 前提条件

- UT-OAG-020 の 5 行、または X01 のみ（除外条件で落ちるが時刻は正常）の Parquet

### 入力

- `load_flights`

### 期待結果

- `event == "rows_dropped"` のログが出ないこと
- `dropped_rows == 0`

## UT-OAG-053 読み込み後の後始末（生データの削除と索引）

- **ID**: UT-OAG-053
- **観点**: 状態遷移
- **実行手段**: pytest
- **理由**: -

### 概要

`load_flights` の最後に、生データ用の一時テーブル `oag_raw` が削除され、`flights` に 2 つの索引が作られることを確認する（設計 4-2「読み込み後に `DROP TABLE oag_raw`」、4-5）。

### 前提条件

- FX-OAG-MAIN

### 入力

- `load_flights`（FX-OAG-MAIN）後に、同じカーソルで `SELECT count(*) FROM oag_raw` と `SELECT index_name FROM duckdb_indexes() WHERE table_name = 'flights'`

### 期待結果

- `oag_raw` への参照が `duckdb.CatalogException`（テーブルが存在しない）になること
- 索引に `idx_flights_origin_dest` と `idx_flights_destination` が含まれること

## UT-OAG-054 主キーが重複する行

- **ID**: UT-OAG-054
- **観点**: 異常値
- **実行手段**: pytest
- **理由**: -

### 概要

主キー（`carrier, flight_no, flight_suffix, origin_airport, destination_airport`）が重複するデータは、黙って捨てず例外になることを確認する（呼び出し元の `DataLoader` が `DataLoadError` に変換する。UT-LOADER-007 参照）。

### 前提条件

- FX-OAG-BASE の行 2 行。`FLTNO` を `0043` と `43`（先頭ゼロを除くと同じ）にし、他は同じ（`HND`→`LHR`）

### 入力

- `load_flights`

### 期待結果

- `duckdb.Error` の派生（制約違反）が発生すること（`OagLoader` 自体は変換しない）

## UT-OAG-055 行が 0 件の Parquet

- **ID**: UT-OAG-055
- **観点**: 境界値
- **実行手段**: pytest
- **理由**: -

### 概要

53 列で行が 0 件の Parquet が、エラーにならず空の `flights` になることを確認する（「データなし」の判定は `DataLoader` の責務。UT-LOADER-008）。

### 前提条件

- 53 列・0 行の Parquet

### 入力

- `load_flights`

### 期待結果

- `FlightsBuildStats(raw_rows=0, filtered_rows=0, inserted_rows=0)`、`dropped_rows == 0`
- `rows_dropped` のログが出ないこと

## UT-OAG-056 データ内の特殊文字は値として扱われる

- **ID**: UT-OAG-056
- **観点**: インジェクション防止
- **実行手段**: pytest
- **理由**: -

### 概要

Parquet の値に SQL 断片や制御文字が含まれていても、SQL として解釈されず、値としてそのまま入る（または型変換で落ちる）ことを確認する。また、パスは名前付きパラメータで渡されることを確認する。

### 前提条件

- 行 1: `CARRIER = "J'; DROP TABLE flights; --"`、`FLTNO=0001`（他は既定値）
- Parquet のパス: `tmp_path / "data'; DROP TABLE x; --.parquet"` のようにシングルクォートを含むファイル名（OS が許す範囲）

### 入力

- `load_flights`

### 期待結果

- `flights` テーブルが存在し、`carrier` が入力どおり `J'; DROP TABLE flights; --` の行が 1 件あること
- ファイル名にクォートを含んでも読み込めること（パスを文字列連結していないこと）

### 3-7. extract_location_codes（B-01 用）

## UT-OAG-060 地点マスタ用の空港・都市・出発便数の抽出

- **ID**: UT-OAG-060
- **観点**: 出力の正確性
- **実行手段**: pytest
- **理由**: -

### 概要

`extract_location_codes` が、「除外前の全行」から空港→都市・国の対応を、「除外後の行」から空港ごとの出発便数を返すことを確認する（設計 1-9）。

### 前提条件

- FX-OAG-BASE の行を `CARRIER=JL` で次の 7 行（`FLTNO` は `0001`〜`0007`）
  1. `HND`(`TYO`,`JP`) → `LHR`(`LON`,`GB`)
  2. 同上（`FLTNO=0002`）
  3. `LHR`(`LON`,`GB`) → `HND`(`TYO`,`JP`)
  4. `LEJ`(`LEJ`,`DE`) → `HND`(`TYO`,`JP`)、`SERVICE=F`（貨物、除外される）
  5. `NRT`(`TYO`,`JP`) → `LHR`
  6. `NRT`(`TYO`,`JP`) → `LHR`（`FLTNO=0006`）
  7. `NRT`(`NRT`,`JP`) → `LHR`（都市コードが食い違うデータ）

### 入力

- `OagLoader.extract_location_codes(cur, source)`（`source` は Parquet のパス文字列 `str(path)`）

### 期待結果

- `airport_city_pairs` が次の辞書のリストで、**`airport_code` 昇順・出現回数 `n` の降順**であること

| airport_code | city_code | country | n |
|---|---|---|---|
| HND | TYO | JP | 4（出発 2 + 到着 1 + 貨物行の到着 1） |
| LEJ | LEJ | DE | 1（貨物行のみ。除外前の行から取る） |
| LHR | LON | GB | 6 |
| NRT | TYO | JP | 2 |
| NRT | NRT | JP | 1 |

- `departure_counts` が `{"HND": 2, "LHR": 1, "NRT": 3}` であること（除外後の行のみ。`LEJ` は含まれない）

## UT-OAG-061 抽出後も生データを削除し、列数チェックを共有する

- **ID**: UT-OAG-061
- **観点**: 例外の発生
- **実行手段**: pytest
- **理由**: -

### 概要

`extract_location_codes` も `oag_raw` を後始末すること、および列数が不正なら `load_flights` と同じ `DataLoadError` になることを確認する。

### 前提条件

- (a) UT-OAG-060 の Parquet、(b) 52 列の Parquet

### 入力

- (a) `extract_location_codes` の後に `SELECT count(*) FROM oag_raw`
- (b) `extract_location_codes`

### 期待結果

- (a) `oag_raw` が存在しない（`duckdb.CatalogException`）こと
- (b) `DataLoadError`（`expected 53`）が発生すること

## 4. 対象外・持ち越し

| 項目 | 扱い |
|---|---|
| 本物の OAG データで 46,444 行になること | 総合テスト（`-m aws`）で確認する（設計 7-3） |
| `ORDER BY DEPAPT, ARRAPT, dep_m` による物理的な並びと zonemap の効果 | 観測できない性能特性のため、性能テスト（総合）で確認する |
| S3 の実接続・IAM 権限・httpfs / aws 拡張の実際の読み込み・タイムアウトとリトライの実動作・S3 上の Parquet の読み取り | 外部サービスのため単体では確認しない（`prepare_source` は実行する SQL の内容と順序までを確認する）。結合・総合テスト（実環境、`-m aws`）に委ねる |
| 拡張の実際の `INSTALL`（ダウンロード・オフライン時の挙動） | 外部ネットワークが必要なため単体では確認しない。`install_extensions=True` は実行する SQL の順序とログまでを確認する（UT-OAG-063〜066） |
| `DataLoader` との連携（例外変換・状態遷移） | `data-store-and-loader.md` で確認する |
