# 単体テスト仕様書: text-and-mapping（normalize_text / minutes_to_hhmm / row_to_flight）

| 項目 | 内容 |
|---|---|
| 作成日 | 2026-12-02 |
| 入力資料 | `docs/specs/detailed-design.md` 0.3（2-4 共通化、2-5 主要メソッドの仕様 `row_to_flight` / `normalize_text`、3-4 禁止事項 7） |
| 対象 | `src/flight_time_mcp/services/text.py` の `normalize_text`、`src/flight_time_mcp/services/mapping.py` の `minutes_to_hhmm`・`row_to_flight` |
| 実行手段 | すべて pytest（`tests/unit/test_text.py`、`tests/unit/test_mapping.py`） |

## 1. テスト方針

- 3 つとも副作用のない純粋関数であり、外部依存（DB・ネットワーク）はない。モックは使わない。
- `normalize_text` は地点の照合（`LocationResolver`）と地点マスタ作成（B-01）が**同じ関数を使う**ことで照合のずれを防ぐ（設計 2-4）。ここでの結果が両者の前提になるため、変換の各段階（NFKC → 空白の統一 → 前後の除去 → casefold）を個別に確認する。
- `row_to_flight` は DB の 1 行（辞書）を `Flight` に変換する。接頭辞（`l1_` / `l2_`）の付け外しと、DuckDB の LIST 型の扱いを確認する。
- 「時刻は 0 時からの分の整数で扱い、`datetime` を使わない」（設計 3-4 禁止事項 7）ため、`minutes_to_hhmm` の境界（0・59・60・1439）を重点的に確認する。
- パラメータ化できるケースは 1 ケース ID にまとめ、表の各行を `pytest.mark.parametrize` の 1 件にする。

## 2. テストデータ方針

- すべてテスト内のリテラルで完結する。ファイル・DB は使わない。
- 個人情報は使わない。地名・空港コード・便名は架空または公開情報のみ。
- `row_to_flight` の入力は、`FLIGHT_COLUMNS` 相当の列（`carrier, flight_number, origin_airport, origin_terminal, destination_airport, destination_terminal, departure_minute, arrival_minute, arrival_day_offset, duration_minutes, stops, via_airports, aircraft, distance_miles, codeshares`）をすべて持つ辞書を返すテスト内ヘルパー `make_row(**overrides)` で作る。既定値は次のとおり。

| 列 | 既定値 |
|---|---|
| carrier / flight_number | `JL` / `JL43` |
| origin_airport / origin_terminal | `HND` / `3` |
| destination_airport / destination_terminal | `LHR` / `2` |
| departure_minute / arrival_minute | 1345（22:25）/ 235（03:55） |
| arrival_day_offset / duration_minutes / stops | 1 / 870 / 0 |
| via_airports / codeshares | `[]` / `["BA7", "AA6003"]` |
| aircraft / distance_miles | `789` / 5959 |

## 3. テストケース一覧

### 3-1. normalize_text

## UT-TEXT-001 英字の小文字化（casefold）

- **ID**: UT-TEXT-001
- **観点**: 正常値
- **実行手段**: pytest
- **理由**: -

### 概要

英字が小文字になることを確認する（設計 2-5 の手順 4）。

### 前提条件

- なし

### 入力

| 入力 | 
|---|
| `Tokyo` |
| `TOKYO` |
| `tOkYo` |
| `HND` |

### 期待結果

- それぞれ `tokyo` / `tokyo` / `tokyo` / `hnd` が返ること

## UT-TEXT-002 全角英数字・半角カナの統一（NFKC）

- **ID**: UT-TEXT-002
- **観点**: 文字コード・特殊文字
- **実行手段**: pytest
- **理由**: -

### 概要

NFKC により全角英数字が半角に、半角カナが全角カナに統一されることを確認する（設計 2-5 の手順 1）。

### 前提条件

- なし

### 入力

| 入力 | 期待する戻り値 |
|---|---|
| `ＴＯＫＹＯ` | `tokyo` |
| `ＨＥＬＬＯ１２３` | `hello123` |
| `ﾄｳｷｮｳ`（半角カナ） | `トウキョウ` |
| `ｶﾞﾄｳｨｯｸ`（濁点付き半角カナ） | `ガトウィック` |
| `ＪＦＫ` | `jfk` |

### 期待結果

- 上表の戻り値と完全一致すること

## UT-TEXT-003 連続する空白（全角空白・タブ・改行を含む）を半角空白 1 つにする

- **ID**: UT-TEXT-003
- **観点**: 正常値
- **実行手段**: pytest
- **理由**: -

### 概要

空白類の連続が半角空白 1 つにまとまることを確認する（設計 2-5 の手順 2）。

### 前提条件

- なし

### 入力

| 入力 | 期待する戻り値 |
|---|---|
| `New  York`（半角空白 2 つ） | `new york` |
| `New   York`（半角空白 3 つ） | `new york` |
| `New\tYork` | `new york` |
| `New\nYork` | `new york` |
| `東京　　都`（全角空白 2 つ） | `東京 都` |
| `a \t\n　b` | `a b` |

### 期待結果

- 上表の戻り値と完全一致すること（空白は常に半角空白 1 つ）

## UT-TEXT-004 前後の空白の除去

- **ID**: UT-TEXT-004
- **観点**: 境界値
- **実行手段**: pytest
- **理由**: -

### 概要

先頭・末尾の空白（全角を含む）が除かれ、内部の空白は残ることを確認する（設計 2-5 の手順 3）。

### 前提条件

- なし

### 入力

| 入力 | 期待する戻り値 |
|---|---|
| `  Tokyo` | `tokyo` |
| `Tokyo  ` | `tokyo` |
| `　東京　` | `東京` |
| `  New York  ` | `new york` |

### 期待結果

- 上表の戻り値と完全一致すること

## UT-TEXT-005 空文字・空白のみは空文字になる

- **ID**: UT-TEXT-005
- **観点**: 境界値
- **実行手段**: pytest
- **理由**: -

### 概要

空文字および空白だけの入力が空文字を返すこと（呼び出し側が MSG-E001 の判定に使う）を確認する。

### 前提条件

- なし

### 入力

| 入力 |
|---|
| `""` |
| `" "` |
| `"　"` |
| `" \t\n　 "` |

### 期待結果

- いずれも `""` が返ること（例外を投げない）

## UT-TEXT-006 日本語（漢字・かな）は変換されず保持される

- **ID**: UT-TEXT-006
- **観点**: 文字コード・特殊文字
- **実行手段**: pytest
- **理由**: -

### 概要

日本語の地名が破壊されないことを確認する。

### 前提条件

- なし

### 入力

`東京` / `羽田空港` / `ロンドン` / `ニューヨーク` / `ヒースロー`

### 期待結果

- 入力と同じ文字列が返ること（NFKC・casefold で変化しない文字列であること）

## UT-TEXT-007 casefold 固有の変換

- **ID**: UT-TEXT-007
- **観点**: 文字コード・特殊文字
- **実行手段**: pytest
- **理由**: -

### 概要

`lower()` ではなく `casefold()` を使っていること（設計 2-5 の手順 4）を確認する。

### 前提条件

- なし

### 入力

`Straße`

### 期待結果

- `strasse` が返ること（`lower()` なら `straße` のままになる）

## UT-TEXT-008 記号・HTML タグ・SQL 断片・絵文字は除去も解釈もされない

- **ID**: UT-TEXT-008
- **観点**: 文字コード・特殊文字
- **実行手段**: pytest
- **理由**: -

### 概要

特殊文字を含む入力が、小文字化・空白統一以外では変更されず、例外にもならないことを確認する。サニタイズは本関数の責務ではなく、SQL への埋め込み防止は `?`/`$name` パラメータ（設計 3-4 禁止事項 1）で担保する。

### 前提条件

- なし

### 入力

| 入力 | 期待する戻り値 |
|---|---|
| `<b>Tokyo</b>` | `<b>tokyo</b>` |
| `Tokyo'; DROP TABLE airports; --` | `tokyo'; drop table airports; --` |
| `100%_match` | `100%_match` |
| `✈ Tokyo` | `✈ tokyo` |

### 期待結果

- 上表の戻り値と完全一致すること

## UT-TEXT-009 冪等性

- **ID**: UT-TEXT-009
- **観点**: 冪等性
- **実行手段**: pytest
- **理由**: -

### 概要

正規化済みの文字列をもう一度正規化しても変わらないことを確認する（B-01 が保存した `alias_norm` を、照合側が再度正規化しても一致するための前提）。

### 前提条件

- なし

### 入力

`Tokyo` / `ＮＥＷ　　ＹＯＲＫ` / `ﾄｳｷｮｳ` / `  羽田  空港 ` / `Straße`

### 期待結果

- すべての入力 `x` について `normalize_text(normalize_text(x)) == normalize_text(x)` であること

## UT-TEXT-010 長い文字列

- **ID**: UT-TEXT-010
- **観点**: 境界値
- **実行手段**: pytest
- **理由**: -

### 概要

ツール入力の上限（100 文字）を超える長さでも、関数単体としては例外を出さず処理できることを確認する（長さ制限は入力スキーマ側の責務）。

### 前提条件

- なし

### 入力

- `"A" * 100`、`"A" * 10000`

### 期待結果

- `"a" * 100`、`"a" * 10000` が返ること

## UT-TEXT-011 文字列以外の入力

- **ID**: UT-TEXT-011
- **観点**: 異常値
- **実行手段**: pytest
- **理由**: -

### 概要

型違反の入力を握りつぶさず例外にすることを確認する（設計 3-2「例外を握りつぶさない」）。

### 前提条件

- なし

### 入力

`None` / `123`

### 期待結果

- いずれも `TypeError` が発生すること（空文字などに丸めて返さない）

### 備考

詳細設計に型違反時の規定はない。実装（`unicodedata.normalize`）の挙動を仕様として固定する。

### 3-2. minutes_to_hhmm

## UT-MAP-001 分から HH:MM への変換

- **ID**: UT-MAP-001
- **観点**: 正常値
- **実行手段**: pytest
- **理由**: -

### 概要

`f"{m // 60:02d}:{m % 60:02d}"` に従い、ゼロ埋めされた HH:MM になることを確認する（設計 2-5）。

### 前提条件

- なし

### 入力

| 分 | 期待する戻り値 |
|---|---|
| 0 | `00:00` |
| 1 | `00:01` |
| 9 | `00:09` |
| 59 | `00:59` |
| 60 | `01:00` |
| 61 | `01:01` |
| 575 | `09:35` |
| 600 | `10:00` |
| 1345 | `22:25` |
| 1380 | `23:00` |

### 期待結果

- 上表の戻り値と完全一致すること（型は `str`）

## UT-MAP-002 1 日の境界値

- **ID**: UT-MAP-002
- **観点**: 境界値
- **実行手段**: pytest
- **理由**: -

### 概要

有効範囲の両端（0 と 1439）を確認する。`flights.departure_minute` / `arrival_minute` は 0〜1439 と定義されている（設計 4-1）。

### 前提条件

- なし

### 入力

0 / 1439

### 期待結果

- `00:00` / `23:59` が返ること

## UT-MAP-003 範囲外の値は例外にする

- **ID**: UT-MAP-003
- **観点**: 異常値
- **実行手段**: pytest
- **理由**: -

### 概要

1 日の範囲外（負数・1440 以上）を、`24:00` や `25:30` のような誤った時刻文字列にして返さないことを確認する。

### 前提条件

- なし

### 入力

-1 / 1440 / 1441 / 100000

### 期待結果

- いずれも `ValueError` が発生すること

### 備考

詳細設計 2-5 は変換式のみを定義し、範囲外の扱いを規定していない。DB の CHECK 制約（0〜1439）と整合する実装の挙動を仕様として固定する。

### 3-3. row_to_flight

## UT-MAP-010 全項目の変換（接頭辞なし）

- **ID**: UT-MAP-010
- **観点**: 出力の正確性
- **実行手段**: pytest
- **理由**: -

### 概要

DB の行から `Flight` の各項目が設計 2-5 の対応表どおりに作られることを確認する。

### 前提条件

- `make_row()`（既定値、データ方針参照）で作った行を使う

### 入力

- `row_to_flight(make_row())`

### 期待結果

- `departure_time == "22:25"`、`arrival_time == "03:55"`（`minutes_to_hhmm` の結果）
- `carrier == "JL"`、`flight_number == "JL43"`、`origin_airport == "HND"`、`origin_terminal == "3"`、`destination_airport == "LHR"`、`destination_terminal == "2"`
- `arrival_day_offset == 1`、`duration_minutes == 870`、`stops == 0`、`aircraft == "789"`、`distance_miles == 5959`
- `via_airports == []`、`codeshares == ["BA7", "AA6003"]`
- 戻り値が `Flight` のインスタンスであること

## UT-MAP-011 接頭辞（l1_ / l2_）付きの行の変換

- **ID**: UT-MAP-011
- **観点**: 組み合わせ
- **実行手段**: pytest
- **理由**: -

### 概要

乗り継ぎ SQL（SQL-C01）の行は 1 行に 2 区間分の列（`l1_*` と `l2_*`）を持つ。接頭辞を指定すると、その区間の列だけから変換されることを確認する（設計 2-5 `ConnectionService`）。

### 前提条件

- 1 つの辞書に `l1_` 付きの列（`l1_carrier=JL`、`l1_flight_number=JL31`、`l1_origin_airport=HND`、`l1_destination_airport=SIN`、`l1_departure_minute=600`、`l1_arrival_minute=960` ほか必須列）と `l2_` 付きの列（`l2_carrier=QF`、`l2_flight_number=QF82`、`l2_origin_airport=SIN`、`l2_destination_airport=SYD`、`l2_departure_minute=1050`、`l2_arrival_minute=210` ほか必須列）を持たせる
- 接頭辞なしの同名列は含めない

### 入力

- `row_to_flight(row, prefix="l1_")` と `row_to_flight(row, prefix="l2_")`

### 期待結果

- 前者は `flight_number == "JL31"`、`departure_time == "10:00"`、`arrival_time == "16:00"`
- 後者は `flight_number == "QF82"`、`departure_time == "17:30"`、`arrival_time == "03:30"`
- 一方の結果にもう一方の区間の値が混ざらないこと

## UT-MAP-012 NULL を許容する項目

- **ID**: UT-MAP-012
- **観点**: NULL/None処理
- **実行手段**: pytest
- **理由**: -

### 概要

ターミナルと距離が `None` のとき、そのまま `None` になることを確認する（`Flight` の `origin_terminal` / `destination_terminal` / `distance_miles` は `str | None`・`int | None`）。

### 前提条件

- `make_row(origin_terminal=None, destination_terminal=None, distance_miles=None)`

### 入力

- `row_to_flight(row)`

### 期待結果

- `origin_terminal is None`、`destination_terminal is None`、`distance_miles is None`
- 他の項目は UT-MAP-010 と同じ値であること

## UT-MAP-013 リストが空・複数の場合

- **ID**: UT-MAP-013
- **観点**: 繰り返し処理
- **実行手段**: pytest
- **理由**: -

### 概要

`via_airports` と `codeshares` の要素数が 0・1・複数のとき、`list[str]` として順序どおりに入ることを確認する。

### 前提条件

- なし

### 入力

| via_airports | codeshares |
|---|---|
| `[]` | `[]` |
| `["ANC"]` | `["BA7"]` |
| `["ANC", "SEA"]` | `["BA7", "AA6003", "QF0"]` |

### 期待結果

- 入力と同じ要素・同じ順序の `list` になること

## UT-MAP-014 リスト以外のシーケンス（タプル）も list になる

- **ID**: UT-MAP-014
- **観点**: 正常値
- **実行手段**: pytest
- **理由**: -

### 概要

DuckDB の LIST 型の値をそのまま `list[str]` にする（設計 2-5）。ドライバが返す型がタプル等でも `Flight` の検証を通り、`list` で出力されることを確認する。

### 前提条件

- `make_row(via_airports=("ANC", "SEA"), codeshares=("BA7",))`

### 入力

- `row_to_flight(row)`

### 期待結果

- `via_airports == ["ANC", "SEA"]`、`codeshares == ["BA7"]`（型は `list`）

## UT-MAP-015 到着日のずれの境界（-1〜2）

- **ID**: UT-MAP-015
- **観点**: 境界値
- **実行手段**: pytest
- **理由**: -

### 概要

`arrival_day_offset` の取りうる値（-1、0、1、2、設計 4-1 の CHECK）が変換されずにそのまま出力されることを確認する。

### 前提条件

- なし

### 入力

`arrival_day_offset` = -1 / 0 / 1 / 2

### 期待結果

- `Flight.arrival_day_offset` が入力と同じ値であること

## UT-MAP-016 DB の行にある余分な列は無視される

- **ID**: UT-MAP-016
- **観点**: 組み合わせ
- **実行手段**: pytest
- **理由**: -

### 概要

SQL-F01 の行は `total_count`、SQL-C01 の行は `connection_minutes` などを併せ持つ。`Flight` に不要な列があっても変換が成功することを確認する。

### 前提条件

- `make_row(total_count=3, flight_no="43", flight_suffix="", connection_minutes=90)`

### 入力

- `row_to_flight(row)`

### 期待結果

- 例外が発生せず、UT-MAP-010 と同じ `Flight` が得られること

## UT-MAP-017 必須の列が欠けている

- **ID**: UT-MAP-017
- **観点**: 異常値
- **実行手段**: pytest
- **理由**: -

### 概要

必須列が欠けた行（SQL の列定義ミス）を既定値で補わず、例外にすることを確認する。

### 前提条件

- なし

### 入力

| ケース | 内容 |
|---|---|
| a | `make_row()` から `departure_minute` を削除 |
| b | `make_row()` から `codeshares` を削除 |
| c | `prefix="l1_"` を指定したが `l1_carrier` がない行 |
| d | `prefix` を指定しないが、列がすべて `l1_` 付きの行 |

### 期待結果

- いずれも `KeyError` が発生すること

## UT-MAP-018 範囲外の分が行に含まれる

- **ID**: UT-MAP-018
- **観点**: 例外の発生
- **実行手段**: pytest
- **理由**: -

### 概要

`departure_minute` / `arrival_minute` が範囲外の行は、時刻の変換エラーとしてそのまま伝わることを確認する。

### 前提条件

- なし

### 入力

- `make_row(departure_minute=1440)`、`make_row(arrival_minute=-1)`

### 期待結果

- `ValueError` が発生すること

## UT-MAP-019 辞書以外の Mapping でも変換できる

- **ID**: UT-MAP-019
- **観点**: 正常値
- **実行手段**: pytest
- **理由**: -

### 概要

引数の型が `Mapping` であること（`dict` に限らない）を確認する。

### 前提条件

- `types.MappingProxyType(make_row())`

### 入力

- `row_to_flight(読み取り専用マッピング)`

### 期待結果

- UT-MAP-010 と同じ `Flight` が得られること

## 4. 対象外・持ち越し

| 項目 | 扱い |
|---|---|
| DuckDB が実際に返す LIST 型・SMALLINT 型の Python 型 | `row_to_flight` を実 DB の行で通す確認は `flight-service.md` / `connection-service.md`（UT-FLT-*、UT-CON-*）の出力検証で行う |
| ツール出力のスキーマ（`outputSchema`） | 結合テストで確認する |
