# 単体テスト仕様書: config-and-logging（Settings / JsonFormatter / configure_logging）

| 項目 | 内容 |
|---|---|
| 作成日 | 2026-12-02 |
| 更新日 | 2026-12-13（`OAG_PARQUET_URI` の必須化（既定値の廃止）に伴い、UT-CFG-001・007・013 を更新し UT-CFG-016・017 を追加。`AWS_REGION` の形式検証 UT-CFG-014 を追加、ライブラリロガーの一覧から boto3・botocore・s3transfer を削除（UT-LOG-023）。開発時だけ DuckDB 拡張を自動インストールする環境変数 `DUCKDB_INSTALL_EXTENSIONS`（`duckdb_install_extensions`）に伴い、UT-CFG-001・007 を更新し UT-CFG-015 を追加） |
| 入力資料 | `docs/specs/detailed-design.md` 0.3（1-1 起動、2-3 Settings、2-4、3-3 ログ設計（出力方式・リクエストトレーシング・ログレベル・項目・出力しないもの）、5-1 パラメータ一覧（環境変数。`DUCKDB_INSTALL_EXTENSIONS` を含む）、5-2 ログのイベント種別、9-1 起動時のログ設定） |
| 対象 | `config.py` の `Settings`（検証・`public_dict`）・`mask_uri`・既定値の定数・`AWS_REGION_PATTERN`、`logging_setup.py` の `JsonFormatter`・`request_id_var`・`configure_logging` |
| 実行手段 | すべて pytest（`tests/unit/test_config.py`、`tests/unit/test_logging_setup.py`） |

## 1. テスト方針

- `Settings` は環境変数だけから読み込まれる（`.env` ファイルは読まない）。テストは `monkeypatch` で環境変数を**すべて消してから**必要なものだけ設定し、実行環境（開発者のシェルや CI）の影響を受けない（冪等性）。
- 必須項目は `MCP_API_KEY` と `OAG_PARQUET_URI` の 2 つ。`OAG_PARQUET_URI` には既定値がなく、未設定・空文字は検証エラーになる（UT-CFG-016）。
- API キーを含む設定値の扱い（`SecretStr`、`repr` で隠す、ログに出さない）は、セキュリティ要件（設計 3-3「出力しないもの」）として個別に確認する。OAG の場所（バケット名・キー）も起動ログには `mask_uri` で伏せた値だけを出す（UT-CFG-007・017）。
- `AWS_REGION` は DuckDB の S3 シークレット作成に渡される値のため、形式を検証する（UT-CFG-014）。正常値と異常値の両方を確認し、SQL やホスト名として解釈されうる文字列が通らないことを確かめる。
- `DUCKDB_INSTALL_EXTENSIONS`（`duckdb_install_extensions`）は開発時だけ DuckDB 拡張を自動インストールするための真偽値で、既定は `False`（本番では無効）。真偽値の各表記と不正値の拒否を確認する（UT-CFG-015）。
- `JsonFormatter` は、`logging.LogRecord` を直接作って `format()` に渡すか、専用のロガーとハンドラーで確認する。時刻は `record.created` を固定して再現性を確保する。
- `configure_logging` はルートロガーというグローバル状態を書き換えるため、各ケースの前後でルートロガーのハンドラー・レベルと、設定対象のライブラリロガーのレベルを保存・復元するフィクスチャを使う（テスト間の影響を避ける）。出力先 stdout は `capsys` で取得する。
- 外部通信はない。

## 2. テストデータ方針

- 有効な API キーの例: `"k" * 32`（32 文字）。実際の API キー・認証情報は使わない。
- OAG の場所のダミー URI: `s3://example-bucket/oag/data.parquet`（`tests/conftest.py` の `DUMMY_OAG_URI`）。実際のバケット名・キーは使わない。
- 環境変数は次の名前を扱う（設計 5-1）: `MCP_API_KEY`、`OAG_PARQUET_URI`、`AWS_REGION`、`LOCATIONS_DIR`、`HOST`、`PORT`、`LOG_LEVEL`、`DUCKDB_MEMORY_LIMIT`、`DUCKDB_INSTALL_EXTENSIONS`。
- ヘルパー `clean_env`: 上記の環境変数をすべて削除する（`DUCKDB_INSTALL_EXTENSIONS` を含む）。`make_settings(**env)` は `clean_env` の後に `env` を設定し、`Settings()` を返す。`OAG_PARQUET_URI` は必須のため、`env` に含まれていなければダミー URI を補う。`OAG_PARQUET_URI` が未設定の場合を確認するケース（UT-CFG-016）だけは、補わずに `Settings()` を直接呼ぶ。
- `.env` を使うケースでは `tmp_path` に `.env` を作り、`monkeypatch.chdir(tmp_path)` する。

## 3. テストケース一覧

### 3-1. Settings

## UT-CFG-001 必須項目だけを指定したときの既定値

- **ID**: UT-CFG-001
- **観点**: 正常値
- **実行手段**: pytest
- **理由**: -

### 概要

必須項目 `MCP_API_KEY` と `OAG_PARQUET_URI` だけを指定したとき、`OAG_PARQUET_URI` は指定した値がそのまま入り、他の項目が設計 5-1 の既定値になることを確認する。

### 前提条件

- `clean_env`

### 入力

- `make_settings(MCP_API_KEY="k" * 32, OAG_PARQUET_URI="s3://example-bucket/oag/data.parquet")`

### 期待結果

- `oag_parquet_uri == "s3://example-bucket/oag/data.parquet"`（指定した値がそのまま入る。既定値ではない）
- `aws_region == "ap-northeast-1"`、`host == "0.0.0.0"`、`port == 8000`、`log_level == "INFO"`、`duckdb_memory_limit == "512MB"`
- `duckdb_install_extensions is False`（`bool` 型。本番で拡張を自動インストールしない既定）
- `mcp_api_key.get_secret_value() == "k" * 32`

### 備考

`locations_dir` の既定値は、設計 5-1 では `/app/data/locations`（コンテナイメージの環境変数 `LOCATIONS_DIR` として設定、`Dockerfile` の `ENV`）とされている。コード側の既定（リポジトリ相対の `data/locations`）との差異は UT-CFG-012 で扱う。

## UT-CFG-002 すべての項目を環境変数で指定する

- **ID**: UT-CFG-002
- **観点**: 組み合わせ
- **実行手段**: pytest
- **理由**: -

### 概要

環境変数の値が各項目に反映され、型が変換されることを確認する。

### 前提条件

- `clean_env`

### 入力

| 環境変数 | 値 |
|---|---|
| `MCP_API_KEY` | `k` を 40 個 |
| `OAG_PARQUET_URI` | `/data/oag.parquet` |
| `AWS_REGION` | `us-east-1` |
| `LOCATIONS_DIR` | `/data/locations` |
| `HOST` | `127.0.0.1` |
| `PORT` | `9000` |
| `LOG_LEVEL` | `DEBUG` |
| `DUCKDB_MEMORY_LIMIT` | `256MB` |
| `DUCKDB_INSTALL_EXTENSIONS` | `true` |

### 期待結果

- `oag_parquet_uri == "/data/oag.parquet"`、`aws_region == "us-east-1"`、`locations_dir == Path("/data/locations")`（`Path` 型）、`host == "127.0.0.1"`、`port == 9000`（`int` 型）、`log_level == "DEBUG"`、`duckdb_memory_limit == "256MB"`、`duckdb_install_extensions is True`（`bool` 型）

## UT-CFG-003 API キーの長さ（境界値）

- **ID**: UT-CFG-003
- **観点**: 境界値
- **実行手段**: pytest
- **理由**: -

### 概要

`MCP_API_KEY` が 32 文字未満なら検証エラーになり、32 文字以上なら受け付けられることを確認する（設計 5-1「32 文字未満なら CRITICAL `config_error` で終了」。終了処理自体は `__main__` の責務）。

### 前提条件

- `clean_env`

### 入力

| MCP_API_KEY | 期待 |
|---|---|
| `""`（空文字） | エラー |
| `"k" * 1` | エラー |
| `"k" * 31` | エラー（境界 -1） |
| `"k" * 32` | 受け付ける（境界） |
| `"k" * 33` | 受け付ける（境界 +1） |
| `"k" * 256` | 受け付ける |

### 期待結果

- エラーの場合、`pydantic.ValidationError` が発生し、メッセージに `MCP_API_KEY must be at least 32 characters`（空文字を含む）が含まれること
- 受け付ける場合、`get_secret_value()` が入力と等しいこと

## UT-CFG-004 API キーが未設定

- **ID**: UT-CFG-004
- **観点**: 異常値
- **実行手段**: pytest
- **理由**: -

### 概要

必須の `MCP_API_KEY` がないとき、検証エラーになることを確認する（設計 1-1「MCP_API_KEY がない → CRITICAL、終了コード 1」）。

### 前提条件

- `clean_env`（`MCP_API_KEY` を設定しない）

### 入力

- `Settings()`

### 期待結果

- `pydantic.ValidationError` が発生し、エラーの対象に `mcp_api_key` が含まれること（既定値で起動できない）

## UT-CFG-005 API キーの文字数は文字単位で数える

- **ID**: UT-CFG-005
- **観点**: 文字コード・特殊文字
- **実行手段**: pytest
- **理由**: -

### 概要

マルチバイト文字でも、バイト数ではなく文字数で長さを判定することを確認する。

### 前提条件

- `clean_env`

### 入力

- `MCP_API_KEY` = `"あ" * 32`、`"あ" * 31`

### 期待結果

- 32 文字は受け付けられ、31 文字は `ValidationError` になること

## UT-CFG-006 API キーは repr・str に出ない

- **ID**: UT-CFG-006
- **観点**: センシティブデータ
- **実行手段**: pytest
- **理由**: -

### 概要

`SecretStr` により、設定オブジェクトを出力・ログに書いても API キーが漏れないことを確認する（設計 3-3 の「`repr` で隠す」）。

### 前提条件

- `make_settings(MCP_API_KEY="secret-" + "x" * 30)`

### 入力

- `repr(settings)`、`str(settings)`、`repr(settings.mcp_api_key)`、`str(settings.mcp_api_key)`、`settings.model_dump_json()`、`json.dumps(settings.model_dump(), default=str)`

### 期待結果

- いずれの文字列にも API キーの値（`secret-xxxx…`）が含まれないこと（`**********` に置換される）
- `settings.mcp_api_key.get_secret_value()` だけが元の値を返すこと

## UT-CFG-007 public_dict（ログに出してよい設定値）

- **ID**: UT-CFG-007
- **観点**: センシティブデータ
- **実行手段**: pytest
- **理由**: -

### 概要

起動ログ（`startup`）に出す設定値から API キーが除かれ、その他が揃っていることを確認する（設計 5-2 `startup`「API キーは除く」）。開発時の拡張自動インストールが有効かどうかも起動ログから分かるよう、`duckdb_install_extensions` を含める。OAG の場所はバケット名・キーを含むため、`mask_uri` で伏せた値（`s3://***`）を出す。

### 前提条件

- `make_settings(MCP_API_KEY="k" * 32, OAG_PARQUET_URI="s3://example-bucket/oag/data.parquet", LOCATIONS_DIR="/data/locations", PORT="9000")`

### 入力

- `settings.public_dict()`

### 期待結果

- キーの集合が `{oag_parquet_uri, aws_region, locations_dir, host, port, log_level, duckdb_memory_limit, duckdb_install_extensions}` と完全一致し、`mcp_api_key` を含まないこと
- `oag_parquet_uri == "s3://***"`（バケット名・キーは出ない）であること
- `locations_dir` が文字列（`"/data/locations"`）、`port` が `9000`（整数）、`duckdb_install_extensions` が `False`（真偽値）であること
- `DUCKDB_INSTALL_EXTENSIONS=true` を加えた場合、`public_dict()["duckdb_install_extensions"] is True` であること
- `json.dumps(settings.public_dict())` が例外なく成功し、出力に API キーの値・`example-bucket` が含まれないこと

## UT-CFG-008 PORT の範囲

- **ID**: UT-CFG-008
- **観点**: 境界値
- **実行手段**: pytest
- **理由**: -

### 概要

ポート番号が 1〜65535 の整数だけ受け付けられることを確認する。

### 前提条件

- `clean_env` と有効な `MCP_API_KEY`

### 入力

| PORT | 期待 |
|---|---|
| `0` | エラー（境界 -1） |
| `1` | 受け付ける（最小） |
| `8000` | 受け付ける |
| `65535` | 受け付ける（最大） |
| `65536` | エラー（境界 +1） |
| `-1` | エラー |
| `abc` | エラー（型違反） |
| `80.5` | エラー（整数でない） |
| `""` | エラー |

### 期待結果

- エラーの場合は `ValidationError`、受け付ける場合は `port` が整数で入力と等しいこと

## UT-CFG-009 LOG_LEVEL の検証と正規化

- **ID**: UT-CFG-009
- **観点**: 正常値
- **実行手段**: pytest
- **理由**: -

### 概要

ログレベルが大文字小文字を問わず受け付けられ、大文字に正規化されること、不正な値は拒否されることを確認する。

### 前提条件

- `clean_env` と有効な `MCP_API_KEY`

### 入力

| LOG_LEVEL | 期待 |
|---|---|
| `DEBUG` / `INFO` / `WARNING` / `ERROR` / `CRITICAL` | 受け付ける（そのまま） |
| `debug` / `Info` / `warning` | 受け付ける（`DEBUG` / `INFO` / `WARNING` に正規化） |
| `TRACE` / `WARN` / `FATAL` | エラー |
| `""` / `" INFO"` | エラー |

### 期待結果

- 受け付ける場合、`log_level` が大文字の値であること
- エラーの場合、`ValidationError` で、メッセージに `LOG_LEVEL must be one of` と有効な 5 つの値が含まれること

## UT-CFG-010 環境変数名の大文字小文字・未知の環境変数

- **ID**: UT-CFG-010
- **観点**: 条件分岐
- **実行手段**: pytest
- **理由**: -

### 概要

環境変数名は大文字小文字を区別せず、`Settings` に関係のない環境変数は無視されることを確認する。

### 前提条件

- `clean_env`

### 入力

- (a) 小文字の `mcp_api_key` と `port` を設定する
- (b) 有効な `MCP_API_KEY` に加えて `UNRELATED_VAR=1`、`AWS_PROFILE=dev`、`HOME=/x` を設定する

### 期待結果

- (a) `Settings()` が成功し、値が反映されること
- (b) `Settings()` が成功し（余計な環境変数でエラーにならない）、`UNRELATED_VAR` に相当する属性が存在しないこと

## UT-CFG-011 .env ファイルは読み込まない

- **ID**: UT-CFG-011
- **観点**: インジェクション防止
- **実行手段**: pytest
- **理由**: -

### 概要

カレントディレクトリの `.env` から設定を読み込まない（設定の入口を環境変数に限る。API キーを置いたファイルがイメージに紛れ込んでも使われない）ことを確認する。

### 前提条件

- `clean_env`
- `tmp_path/.env` に `MCP_API_KEY=` + `e` を 40 個、`PORT=1234` と書き、`monkeypatch.chdir(tmp_path)`

### 入力

- `Settings()`

### 期待結果

- `ValidationError`（`MCP_API_KEY` が未設定）が発生すること（`.env` の値が使われない）
- `MCP_API_KEY` を環境変数で与えたうえで `Settings()` を作ると、`port == 8000`（`.env` の `1234` ではない）であること

## UT-CFG-012 locations_dir の既定値と設計との差異

- **ID**: UT-CFG-012
- **観点**: 出力の正確性
- **実行手段**: pytest
- **理由**: -

### 概要

`LOCATIONS_DIR` を環境変数で指定したとき、`Path` として反映されることと、未指定時の既定がリポジトリ相対のパスであることを確認する（設計 5-1 は `/app/data/locations` を「イメージ」に設定するとしており、アプリ側の既定値は開発時の便宜）。

### 前提条件

- `clean_env`

### 入力

- (a) `LOCATIONS_DIR` を指定しない、(b) `LOCATIONS_DIR=/app/data/locations`

### 期待結果

- (a) `locations_dir == Path("data/locations")`（相対パス。`Path` 型）
- (b) `locations_dir == Path("/app/data/locations")`

### 備考

設計 5-1 の既定値欄は `/app/data/locations`。コードの既定と食い違うため、設計とコードのどちらを正とするか確認が必要（本ケースは現在のコードの挙動を固定する）。

## UT-CFG-013 既定値の定数

- **ID**: UT-CFG-013
- **観点**: 正常値
- **実行手段**: pytest
- **理由**: -

### 概要

`Settings` と地点マスタ作成（B-01）が共通で使う既定値の定数を確認する（設計 5-1 定数「環境変数の既定値」）。OAG の場所は必須で既定値を持たないため、`DEFAULT_OAG_PARQUET_URI` は存在しない。

### 前提条件

- なし

### 入力

- `DEFAULT_AWS_REGION`、`DEFAULT_LOG_LEVEL`、`MIN_API_KEY_LENGTH`、`LOG_LEVELS`
- `config` モジュールの `DEFAULT_OAG_PARQUET_URI` 属性

### 期待結果

- `ap-northeast-1`、`INFO`、`32`、`{DEBUG, INFO, WARNING, ERROR, CRITICAL}`
- `DEFAULT_OAG_PARQUET_URI` は存在しないこと（`hasattr(config, "DEFAULT_OAG_PARQUET_URI")` が `False`）

## UT-CFG-014 AWS_REGION の形式検証

- **ID**: UT-CFG-014
- **観点**: 異常値
- **実行手段**: pytest
- **理由**: -

### 概要

`AWS_REGION` が AWS のリージョン名の形式（`AWS_REGION_PATTERN = [a-z]{2}(-[a-z]+)+-[0-9]` に全体一致、`fullmatch`）のときだけ受け付けられ、それ以外は `ValidationError` になることを確認する。この値は DuckDB の S3 シークレット作成（`REGION $region`）に渡されるため、不正な文字列（SQL 断片・ホスト名風の文字列など）を起動時に拒否する（設計 5-1）。

### 前提条件

- `clean_env` と有効な `MCP_API_KEY`（`"k" * 32`）

### 入力

| AWS_REGION | 期待 |
|---|---|
| `ap-northeast-1` | 受け付ける（東京。既定値と同じ形式） |
| `us-east-1` | 受け付ける |
| `us-gov-west-1` | 受け付ける（ハイフン区切りの部分が 2 つ） |
| `cn-north-1` | 受け付ける（中国リージョン） |
| `""`（空文字） | エラー |
| `AP-NORTHEAST-1` | エラー（大文字） |
| `ap-northeast` | エラー（末尾の数字がない） |
| `ap-northeast-1x` | エラー（末尾に余分な文字。部分一致ではなく全体一致であること） |
| `ap-northeast-1'; DROP` | エラー（SQL 断片を含む） |
| `evil.com/` | エラー（ホスト名・パス風の文字列） |

### 期待結果

- 受け付ける場合、`Settings().aws_region` が入力と等しいこと
- エラーの場合、`pydantic.ValidationError` が発生し、メッセージに `AWS_REGION must be an AWS region name` が含まれること
- `AWS_REGION` を指定しない場合は既定値 `ap-northeast-1`（UT-CFG-001）で、この検証を通ること

## UT-CFG-015 DUCKDB_INSTALL_EXTENSIONS の真偽値（2026-12-13 追加）

- **ID**: UT-CFG-015
- **観点**: 境界値
- **実行手段**: pytest
- **理由**: -

### 概要

`DUCKDB_INSTALL_EXTENSIONS`（`duckdb_install_extensions: bool`）が、未指定なら `False`（本番で INSTALL しない）、`true` / `1` / `yes` なら `True`、`false` / `0` なら `False` になり、真偽値として解釈できない値は `ValidationError` になることを確認する（設計 5-1、6-2「拡張の入手」。開発時だけ有効にする）。

### 前提条件

- `clean_env`（`DUCKDB_INSTALL_EXTENSIONS` を含むすべての環境変数を削除）と有効な `MCP_API_KEY`（`"k" * 32`）

### 入力

| DUCKDB_INSTALL_EXTENSIONS | 期待 |
|---|---|
| （未指定） | `False`（既定値） |
| `true` | `True` |
| `1` | `True` |
| `yes` | `True` |
| `false` | `False` |
| `0` | `False` |
| `maybe` | エラー（真偽値として解釈できない） |

### 期待結果

- 受け付ける場合、`Settings().duckdb_install_extensions` が上表のとおりの `bool`（`True` / `False`。文字列ではない）であること
- エラーの場合、`pydantic.ValidationError` が発生し、エラーの対象に `duckdb_install_extensions` が含まれること
- 環境変数名は大文字小文字を区別せず（UT-CFG-010）、`duckdb_install_extensions=true`（小文字）でも `True` になること

## UT-CFG-016 OAG_PARQUET_URI が未設定・空文字（2026-12-13 追加）

- **ID**: UT-CFG-016
- **観点**: 異常値
- **実行手段**: pytest
- **理由**: -

### 概要

`OAG_PARQUET_URI` は必須で既定値がなく、未設定または空文字なら検証エラーになることを確認する（設計 5-1 の Settings の検証。`oag_parquet_uri: str = Field(min_length=1)`。起動時は CRITICAL `config_error` で終了コード 1 になるが、終了処理自体は `__main__` の責務）。

### 前提条件

- `clean_env` と有効な `MCP_API_KEY`（`"k" * 32`）。`make_settings` のダミー URI の補完は使わず、`Settings()` を直接呼ぶ

### 入力

| OAG_PARQUET_URI | 期待 |
|---|---|
| （未設定） | エラー |
| `""`（空文字） | エラー |
| `s3://example-bucket/oag/data.parquet` | 受け付ける（対照） |

### 期待結果

- エラーの場合、`pydantic.ValidationError` が発生し、エラーの項目（`loc`）が `oag_parquet_uri` だけであること（`mcp_api_key` など他の項目はエラーにならない）
- 受け付ける場合、`oag_parquet_uri` が入力と等しいこと

## UT-CFG-017 mask_uri（2026-12-13 追加）

- **ID**: UT-CFG-017
- **観点**: センシティブデータ
- **実行手段**: pytest
- **理由**: -

### 概要

`mask_uri` が、URL 形式（`scheme://…`）の文字列を `scheme://***` に伏せてバケット名・キー・ホストをログに出さず、`://` を含まないローカルパスはそのまま返すことを確認する（設計 2-3、3-3「出力しないもの」）。

### 前提条件

- なし（純粋関数）

### 入力

| uri | 期待する戻り値 |
|---|---|
| `s3://example-bucket/oag/data.parquet` | `s3://***` |
| `s3://example-bucket` | `s3://***`（キーなし） |
| `https://example.com/oag/data.parquet` | `https://***` |
| `/data/oag.parquet` | `/data/oag.parquet`（そのまま） |
| `oag.parquet` | `oag.parquet`（そのまま） |

### 期待結果

- 戻り値が上表のとおりであること
- URL 形式の戻り値に `example-bucket`・`example.com` が含まれないこと

### 3-2. JsonFormatter / request_id_var

## UT-LOG-001 1 行 1 JSON と必須項目

- **ID**: UT-LOG-001
- **観点**: 出力の正確性
- **実行手段**: pytest
- **理由**: -

### 概要

出力が 1 行の JSON で、`timestamp`・`level`・`request_id`・`event`・`message` を持つことを確認する（設計 3-3）。

### 前提条件

- `LogRecord(name="x", level=INFO, msg="hello", ...)`、`record.created = 1700000000.5`（`2023-11-14T22:13:20.500` UTC）

### 入力

- `JsonFormatter().format(record)`

### 期待結果

- 戻り値が 1 行（改行を含まない）で、`json.loads` できること
- `level == "INFO"`、`message == "hello"`、`request_id is None`（リクエスト外）、`event == "hello"`（`event` の指定がないときは `message`）
- `timestamp` が ISO 8601 で、`datetime.fromisoformat` で解釈でき、UTC（オフセット 0）であり、小数部がミリ秒（3 桁）の `2023-11-14T22:13:20.500` を表すこと

## UT-LOG-002 request_id の付与とリセット

- **ID**: UT-LOG-002
- **観点**: 条件分岐
- **実行手段**: pytest
- **理由**: -

### 概要

`request_id_var` の値がすべてのログに付き、リセットすると再び `null` になることを確認する（設計 3-3 リクエストトレーシング）。

### 前提条件

- `request_id_var` の既定値は `None`

### 入力

- (a) `request_id_var.set("550e8400-e29b-41d4-a716-446655440000")` の後に 2 つのレコードを整形（別のロガー名）
- (b) `request_id_var.reset(token)` の後にもう 1 つ整形

### 期待結果

- (a) 両方の `request_id` が設定した UUID と一致すること
- (b) `request_id is None`（JSON の `null`）であること
- `request_id_var.get()` の既定値が `None` であること

## UT-LOG-003 event と追加項目

- **ID**: UT-LOG-003
- **観点**: 出力の正確性
- **実行手段**: pytest
- **理由**: -

### 概要

`extra` で渡した項目が JSON の項目として出ること、`event` が `extra` の値になることを確認する（設計 3-3 のログ例）。

### 前提条件

- `extra = {"event": "tool_call", "tool": "search_flights", "arguments": {"origin": "東京", "destination": "LHR", "include_stops": False, "carrier": None, "limit": 50}, "status": "ok", "result_count": 4, "duration_ms": 12, "slow": False}`

### 入力

- `logger.info("tool call completed", extra=extra)` を整形

### 期待結果

- `event == "tool_call"`、`message == "tool call completed"`
- `tool`、`arguments`（入れ子の辞書。`carrier` は JSON の `null`、`include_stops` は `false`）、`status`、`result_count`、`duration_ms`、`slow` が入力と同じ型・値で出力されること

## UT-LOG-004 日本語・特殊文字の出力

- **ID**: UT-LOG-004
- **観点**: 文字コード・特殊文字
- **実行手段**: pytest
- **理由**: -

### 概要

日本語がエスケープされず（`ensure_ascii=False`）、改行・引用符・制御文字を含むメッセージでも 1 行の正しい JSON になることを確認する。

### 前提条件

- なし

### 入力

- `message`: `"検索 東京→ロンドン"`、`"line1\nline2"`、`'quote " and \\ backslash'`、`"tab\there"`、`"\x00 null"`
- `extra["arguments"]`: `{"origin": "東京"}`

### 期待結果

- 整形結果に `東京` がそのまま含まれること（`東` ではない）
- 改行を含むメッセージでも整形結果に生の改行文字がないこと（1 行）
- すべて `json.loads` で元のメッセージに復元できること

## UT-LOG-005 出力しない項目（認証情報）

- **ID**: UT-LOG-005
- **観点**: センシティブデータ
- **実行手段**: pytest
- **理由**: -

### 概要

誤って `extra` に渡されても、`Authorization`・API キーの項目が出力されないことを確認する（設計 3-3「出力しないもの」）。

### 前提条件

- なし

### 入力

- `extra` に次のキーを 1 つずつ（または同時に）含める: `authorization`、`Authorization`、`AUTHORIZATION`、`api_key`、`API_KEY`、`mcp_api_key`、`Mcp_Api_Key`（値はいずれも `Bearer secret-token` など）、および通常の項目 `tool="x"`

### 期待結果

- 整形結果の JSON のキーに、上記の認証系のキーが（大文字小文字を問わず）含まれないこと
- 整形結果の文字列に `secret-token` が含まれないこと
- 通常の項目 `tool` は出力されること

### 備考

項目名による除外のみで、メッセージ本文や項目の値に含まれる秘密情報は検査しない（呼び出し側で値を渡さないこと）。

## UT-LOG-006 標準の項目を extra で上書きできない

- **ID**: UT-LOG-006
- **観点**: 条件分岐
- **実行手段**: pytest
- **理由**: -

### 概要

`extra` に `level`・`timestamp`・`request_id`・`message` などと同名のキーを渡しても、本来の値が優先されることを確認する。

### 前提条件

- `request_id_var.set("req-1")`

### 入力

- `logger.warning("m", extra={"level": "FAKE", "timestamp": "FAKE", "request_id": "FAKE", "event": "e1"})`

### 期待結果

- `level == "WARNING"`、`request_id == "req-1"`、`timestamp` が整形時刻（`FAKE` ではない）、`event == "e1"`

## UT-LOG-007 JSON にできない値

- **ID**: UT-LOG-007
- **観点**: 例外ハンドリング
- **実行手段**: pytest
- **理由**: -

### 概要

日付・パス・集合・独自オブジェクトなどが `extra` に入っていても、例外にならず文字列として出力されることを確認する。

### 前提条件

- なし

### 入力

- `extra = {"d": date(2023, 1, 5), "p": Path("/x/y"), "s": {1}, "o": object-with-__str__("custom")}`

### 期待結果

- 例外が発生せず、`d == "2023-01-05"`、`p == "/x/y"`、`o == "custom"`（文字列）として出力されること

## UT-LOG-008 例外情報（stack_trace）

- **ID**: UT-LOG-008
- **観点**: ログの正確性
- **実行手段**: pytest
- **理由**: -

### 概要

例外情報つきのログに `stack_trace` が付き、なければ項目自体がないことを確認する（設計 3-3 `stack_trace`「ERROR / CRITICAL 時」）。

### 前提条件

- なし

### 入力

- (a) `try: raise ValueError("boom") except ValueError: logger.exception("failed", extra={"event": "tool_error"})` を整形
- (b) 例外なしの `logger.error("failed")` を整形

### 期待結果

- (a) `level == "ERROR"`、`event == "tool_error"`、`stack_trace` に `Traceback`・`ValueError`・`boom` が含まれること
- (b) `stack_trace` のキーがないこと

## UT-LOG-009 ログレベル名

- **ID**: UT-LOG-009
- **観点**: ログレベル
- **実行手段**: pytest
- **理由**: -

### 概要

5 つのレベルが設計 3-3 の名前で出力されることを確認する。

### 前提条件

- なし

### 入力

- `DEBUG` / `INFO` / `WARNING` / `ERROR` / `CRITICAL` のレコード

### 期待結果

- `level` が各レベル名と完全一致すること

## UT-LOG-010 メッセージの書式引数

- **ID**: UT-LOG-010
- **観点**: 正常値
- **実行手段**: pytest
- **理由**: -

### 概要

`%` 形式の引数が展開された文字列が `message` に入ることを確認する。

### 前提条件

- なし

### 入力

- `logger.info("loaded %d rows in %s", 15, "2s")`

### 期待結果

- `message == "loaded 15 rows in 2s"`、`event == "loaded 15 rows in 2s"`（`event` の指定なし）

### 3-3. configure_logging

## UT-LOG-020 JSON 形式で stdout に出力される

- **ID**: UT-LOG-020
- **観点**: 出力の正確性
- **実行手段**: pytest
- **理由**: -

### 概要

`configure_logging` の後、ログが stdout に 1 行 1 JSON で出ることを確認する（設計 3-3 出力方式）。

### 前提条件

- ルートロガー・ライブラリロガーの状態を保存し、テスト後に復元するフィクスチャ。`capsys` を使う

### 入力

- `configure_logging("INFO")`、`logging.getLogger("flight_time_mcp.test").info("hello", extra={"event": "startup"})`

### 期待結果

- stdout の出力が 1 行で `json.loads` でき、`event == "startup"`、`level == "INFO"`、`message == "hello"` であること
- stderr には出力されないこと

## UT-LOG-021 ルートロガーの設定（ハンドラーとレベル）

- **ID**: UT-LOG-021
- **観点**: 状態遷移
- **実行手段**: pytest
- **理由**: -

### 概要

既存のハンドラーが置き換えられ、ハンドラーが 1 つだけ（`JsonFormatter` 付き）になることと、レベルが引数どおりになることを確認する。繰り返し呼んでも重複しないこと（冪等性）も確認する。

### 前提条件

- 状態の保存・復元フィクスチャ。ルートロガーにダミーのハンドラーを追加しておく

### 入力

- `configure_logging("DEBUG")`、続けて `configure_logging("WARNING")`

### 期待結果

- 各呼び出しの後、`logging.getLogger().handlers` がちょうど 1 つで、`StreamHandler`（出力先 `sys.stdout`）、`formatter` が `JsonFormatter` であること（ダミーのハンドラーが残らない）
- ルートロガーのレベルが順に `DEBUG`・`WARNING` であること

## UT-LOG-022 レベルによる出力の抑制

- **ID**: UT-LOG-022
- **観点**: ログレベル
- **実行手段**: pytest
- **理由**: -

### 概要

設定したレベル未満のログが出ないことを確認する。

### 前提条件

- 状態の保存・復元フィクスチャ、`capsys`

### 入力

- `configure_logging("WARNING")`、続けて同じロガーで `info("i")`・`warning("w")`・`error("e")`

### 期待結果

- stdout の行が 2 行（`w`、`e`）で、`i` は出ないこと

## UT-LOG-023 ライブラリのログは WARNING 以上に絞る

- **ID**: UT-LOG-023
- **観点**: 条件分岐
- **実行手段**: pytest
- **理由**: -

### 概要

MCP SDK・HTTP クライアントなどのライブラリのログが INFO 以下で出ないよう、レベルが `WARNING` になることを確認する（設計 3-3）。S3 の取得を boto3 から DuckDB httpfs に変更したため、boto3・botocore・s3transfer は対象に含めない。

### 前提条件

- 状態の保存・復元フィクスチャ

### 入力

- `configure_logging("DEBUG")`

### 期待結果

- ロガー `mcp`・`urllib3`・`uvicorn`・`httpx` のレベルがすべて `WARNING` であること
- アプリのロガー（`flight_time_mcp`）の実効レベルは `DEBUG` のままであること

## 4. 対象外・持ち越し

| 項目 | 扱い |
|---|---|
| 起動時の設定エラーで CRITICAL `config_error` を出して終了コード 1 になること、`LOG_LEVEL` を読まずに INFO で起動すること | `__main__.main()` の責務。結合テスト（プロセス起動）で確認する |
| `http_request` / `auth_failed` ログの内容 | `middleware.md` |
| `tool_call` / `tool_error` ログの内容 | `server-tool-runtime.md` |
| CloudWatch のメトリクスフィルター（`$.level = "ERROR"`）との整合 | インフラ（Terraform）の確認 |
| AWS の認証情報がログに出ないこと | 項目名による除外のみ。ログ呼び出し箇所のレビュー（コードレビュー）で確認する |
| `duckdb_extension_installed` ログの出力と拡張の自動インストールの動作 | `oag-loader.md`（UT-OAG-062〜067）で確認する |
