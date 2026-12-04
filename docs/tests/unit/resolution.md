# 単体テスト仕様書: resolution（RouteResolution / resolve_route / メッセージ / 列挙型）

| 項目 | 内容 |
|---|---|
| 作成日 | 2026-12-02 |
| 入力資料 | `docs/specs/detailed-design.md` 0.3（2-1 `RouteResolution`、2-3 `resolve_route()`、2-4 共通化、2-5 `FlightService.search_flights` 手順 2、5-2 コード一覧、5-3 メッセージ一覧） |
| 対象 | `services/resolution.py` の `RouteResolution`・`resolve_route`、`messages.py`（定数と `join_notes`）、`models.py` の列挙型（`ResultStatus` / `LocationType` / `MatchType`） |
| 実行手段 | すべて pytest（`tests/unit/test_resolution.py`、`test_messages.py`） |

## 1. テスト方針

- `RouteResolution` は「出発地・到着地の解決結果から、全体の `status` と `note` と結果の共通項目を決める」純粋なロジックで、DB を使わない。`Resolution` と `ResolvedLocation` をテスト内で直接組み立てて確認する（DuckDB・`LocationResolver` は不要）。
- `resolve_route` は `LocationResolver` をモック（`resolve` メソッドだけを持つスタブ）に差し替え、呼び出しの順序・引数・例外の伝播を確認する。
- `status` の優先順位は「`location_not_found` > `ambiguous_location` > `ok`」（コード上の docstring、基本設計 3-4）。2 つの地点の状態の組み合わせ 9 通りをすべて確認する。
- メッセージ（5-3）は、エージェント（LLM）が読む文言そのものが仕様であるため、定数の文言を完全一致で確認する。

## 2. テストデータ方針

- テスト内で作る次のヘルパーを使う。DB・ファイルは使わない。

| ヘルパー | 内容 |
|---|---|
| `ok_res(input, code, airports)` | `Resolution(status=OK, location=ResolvedLocation(input=input, type=CITY, code=code, airports=airports))` |
| `nf_res(input)` | `Resolution(status=LOCATION_NOT_FOUND, location=ResolvedLocation(input=input))` |
| `amb_res(input)` | `Resolution(status=AMBIGUOUS_LOCATION, location=ResolvedLocation(input=input, candidates=[LocationCandidate×2]))` |

- 入力文字列は `東京`、`Tokyo`、`London`、`存在しない` などの架空・公開情報のみ。

## 3. テストケース一覧

### 3-1. RouteResolution.status / is_resolved

## UT-RES-001 status の優先順位（9 通り）

- **ID**: UT-RES-001
- **観点**: 組み合わせ
- **実行手段**: pytest
- **理由**: -

### 概要

出発地・到着地の解決状態のすべての組み合わせで、全体の `status` が「`location_not_found` を最優先、次に `ambiguous_location`、両方 ok のときだけ ok」になることを確認する。

### 前提条件

- `RouteResolution(origin, destination, data_date=date(2023, 1, 5))` を組み立てる

### 入力

| origin | destination | 期待する status | 期待する is_resolved |
|---|---|---|---|
| ok | ok | `ok` | True |
| ok | location_not_found | `location_not_found` | False |
| location_not_found | ok | `location_not_found` | False |
| ok | ambiguous_location | `ambiguous_location` | False |
| ambiguous_location | ok | `ambiguous_location` | False |
| location_not_found | ambiguous_location | `location_not_found` | False |
| ambiguous_location | location_not_found | `location_not_found` | False |
| location_not_found | location_not_found | `location_not_found` | False |
| ambiguous_location | ambiguous_location | `ambiguous_location` | False |

### 期待結果

- 上表のとおり。`status` の型が `ResultStatus` であること

### 3-2. RouteResolution.note

## UT-RES-002 解決できたときの note は空

- **ID**: UT-RES-002
- **観点**: 出力の正確性
- **実行手段**: pytest
- **理由**: -

### 概要

両方 ok のとき `note` が空文字であることを確認する。

### 前提条件

- `ok_res("東京", "TYO", ["HND", "NRT"])` と `ok_res("London", "LON", ["LHR", "LGW"])`

### 入力

- `RouteResolution(...).note`

### 期待結果

- `""` であること

## UT-RES-003 location_not_found の note（MSG-N004）

- **ID**: UT-RES-003
- **観点**: 出力の正確性
- **実行手段**: pytest
- **理由**: -

### 概要

見つからなかった地点について、入力の文字列を含む MSG-N004 が note になることを確認する。

### 前提条件

- 出発地: `nf_res("存在しない")`、到着地: `ok_res(...)`（および出発地と到着地を入れ替えたケース）

### 入力

- `.note`

### 期待結果

- `Location not found: "存在しない". Use search_locations to look it up.` と完全一致すること（出発地・到着地のどちらが該当しても同じ形式）

## UT-RES-004 ambiguous_location の note（MSG-N005）

- **ID**: UT-RES-004
- **観点**: 出力の正確性
- **実行手段**: pytest
- **理由**: -

### 概要

あいまいな地点について、入力の文字列を含む MSG-N005 が note になることを確認する。

### 前提条件

- 出発地: `ok_res(...)`、到着地: `amb_res("Portland")`（および入れ替えたケース）

### 入力

- `.note`

### 期待結果

- `Location "Portland" is ambiguous. Choose one of the candidates and retry with its code.` と完全一致すること

## UT-RES-005 両方が解決できないときは空白 1 つで連結する（出発地 → 到着地の順）

- **ID**: UT-RES-005
- **観点**: 組み合わせ
- **実行手段**: pytest
- **理由**: -

### 概要

両方が未解決のとき、2 つのメッセージが出発地、到着地の順に半角空白 1 つで連結されることを確認する（設計 5-3「複数該当する場合は空白 1 つで連結」）。

### 前提条件

- なし

### 入力

| origin | destination |
|---|---|
| `nf_res("A地点")` | `nf_res("B地点")` |
| `nf_res("A地点")` | `amb_res("Portland")` |
| `amb_res("Portland")` | `nf_res("B地点")` |
| `amb_res("Portland")` | `amb_res("London")` |

### 期待結果

- 各 `.note` が `N004(A地点) + " " + N004(B地点)`、`N004(A地点) + " " + N005(Portland)`、`N005(Portland) + " " + N004(B地点)`、`N005(Portland) + " " + N005(London)` と完全一致すること（`N004`/`N005` は UT-RES-003・004 の文言）
- 先頭・末尾に余分な空白がないこと

## UT-RES-006 入力に括弧・引用符・日本語が含まれる

- **ID**: UT-RES-006
- **観点**: 文字コード・特殊文字
- **実行手段**: pytest
- **理由**: -

### 概要

入力文字列に `{`・`}`・`"`・`%` が含まれていても、`str.format` の書式として解釈されず、そのまま note に入ることを確認する。

### 前提条件

- `nf_res(s)`（到着地は ok）

### 入力

- `s` = `{origin}` / `a{0}b` / `"quoted"` / `100%` / `東京\n都`

### 期待結果

- 例外が発生せず、`.note` が `Location not found: "<s そのまま>". Use search_locations to look it up.` と完全一致すること

### 3-3. 結果の共通項目

## UT-RES-007 origin_airports / destination_airports

- **ID**: UT-RES-007
- **観点**: 出力の正確性
- **実行手段**: pytest
- **理由**: -

### 概要

解決済みの地点の空港リストが取り出せることを確認する。

### 前提条件

- `ok_res("東京", "TYO", ["HND", "NRT"])`、`ok_res("London", "LON", ["LHR", "LGW"])`

### 入力

- `.origin_airports`、`.destination_airports`

### 期待結果

- 順に `["HND", "NRT"]`、`["LHR", "LGW"]`
- 未解決の地点（`nf_res`）では `[]` であること

## UT-RES-008 result_fields

- **ID**: UT-RES-008
- **観点**: 出力の正確性
- **実行手段**: pytest
- **理由**: -

### 概要

結果モデルの共通項目（`data_date` / `origin` / `destination`）が辞書で得られ、`origin` / `destination` は `Resolution` ではなく `ResolvedLocation` であることを確認する（設計 2-2「`Resolution` は内部用」）。

### 前提条件

- `data_date=date(2023, 1, 5)`、UT-RES-007 の 2 地点

### 入力

- `.result_fields()`

### 期待結果

- キーが `{"data_date", "origin", "destination"}` の 3 つだけであること
- `data_date == date(2023, 1, 5)`、`origin is 出発地の Resolution.location`、`destination is 到着地の Resolution.location`
- `status` と `note` を含まないこと

## UT-RES-009 unresolved_fields

- **ID**: UT-RES-009
- **観点**: 出力の正確性
- **実行手段**: pytest
- **理由**: -

### 概要

未解決のとき、結果モデルにそのまま渡せる辞書（`status`・`note` と共通項目）が得られることを確認する（設計 2-5 `FlightService.search_flights` 手順 2）。

### 前提条件

- 出発地 `nf_res("存在しない")`、到着地 `ok_res(...)`、`data_date=date(2023, 1, 5)`

### 入力

- `.unresolved_fields()`、それを `SearchFlightsResult(**fields)` / `FlightTimeResult(**fields)` / `FindConnectionsResult(**fields)` に渡す

### 期待結果

- キーが `{"status", "note", "data_date", "origin", "destination"}` で、`status == location_not_found`、`note` が UT-RES-003 の文言であること
- 3 つの結果モデルがエラーなく作れ、`flights == []` / `total_count == 0` / `routes == []`、`nonstop_flight_count == 0`、集計項目が `None` になること

## UT-RES-010 data_date が None のとき

- **ID**: UT-RES-010
- **観点**: NULL/None処理
- **実行手段**: pytest
- **理由**: -

### 概要

`data_date=None` で作った `RouteResolution` の各プロパティが例外なく動作することを確認する（`RouteResolution.data_date` は `date | None`）。

### 前提条件

- `data_date=None`

### 入力

- `.status`、`.note`、`.result_fields()`

### 期待結果

- 例外が発生しないこと、`result_fields()["data_date"] is None`

## UT-RES-011 RouteResolution は不変

- **ID**: UT-RES-011
- **観点**: 状態遷移
- **実行手段**: pytest
- **理由**: -

### 概要

`RouteResolution` が変更できないこと（`frozen=True`）を確認する。

### 前提条件

- 任意の `RouteResolution`

### 入力

- `res.data_date = date(2024, 1, 1)`、`res.origin = nf_res("x")`

### 期待結果

- どちらも `dataclasses.FrozenInstanceError` が発生すること

### 3-4. resolve_route

## UT-RES-012 resolve_route の呼び出し順序と受け渡し

- **ID**: UT-RES-012
- **観点**: 条件分岐
- **実行手段**: pytest
- **理由**: -

### 概要

出発地 → 到着地の順に、項目名つきで `resolve` を呼び、結果と `data_date` を `RouteResolution` に詰めることを確認する（設計 2-4）。

### 前提条件

- `resolver` スタブ: `resolve("東京", "origin")` が `A`、`resolve("London", "destination")` が `B` を返す（`Mock`）

### 入力

- `resolve_route(resolver, "東京", "London", date(2023, 1, 5))`

### 期待結果

- `resolver.resolve` の呼び出しが `[call("東京", "origin"), call("London", "destination")]` の順であること
- 戻り値の `origin is A`、`destination is B`、`data_date == date(2023, 1, 5)`

## UT-RES-013 resolve の例外はそのまま伝わる

- **ID**: UT-RES-013
- **観点**: 例外の発生
- **実行手段**: pytest
- **理由**: -

### 概要

出発地の解決が `InvalidArgumentError`（空文字など）で失敗したとき、到着地の解決に進まず、例外がそのまま伝わることを確認する。

### 前提条件

- `resolver.resolve` が、1 回目の呼び出しで `InvalidArgumentError('"origin" must not be empty.')` を送出する

### 入力

- `resolve_route(resolver, "", "London", date(2023, 1, 5))`

### 期待結果

- `InvalidArgumentError`（同じメッセージ）が発生すること
- `resolver.resolve` が 1 回しか呼ばれないこと

### 3-5. メッセージと列挙型

## UT-RES-020 メッセージ定数の文言

- **ID**: UT-RES-020
- **観点**: 出力の正確性
- **実行手段**: pytest
- **理由**: -

### 概要

`messages.py` の定数が設計 5-3 の文言と完全一致することを確認する。

### 前提条件

- なし

### 入力

- 各定数

### 期待結果

| 定数 | 文言 |
|---|---|
| `E001_EMPTY` | `"{field}" must not be empty.` |
| `E002_CONNECTION_RANGE` | `min_connection_minutes ({min}) must be less than or equal to max_connection_minutes ({max}).` |
| `E003_NOT_READY` | `Flight data is still loading. Please retry in a few seconds.` |
| `E004_OVERLAPPING` | `Origin and destination resolve to overlapping airports ({airports}).` |
| `E999_INTERNAL` | `Internal error. request_id={request_id}` |
| `N001_NO_NONSTOP` | `No nonstop flights found for this route. Try find_connections, or search_flights with include_stops=true.` |
| `N002_NONSTOP_EXISTS` | `Nonstop flights exist for this route. Use search_flights to list them.` |
| `N003_NO_CONNECTIONS` | `No connections found within {min}-{max} minutes. Try widening the connection window.` |
| `N004_NOT_FOUND` | `Location not found: "{input}". Use search_locations to look it up.` |
| `N005_AMBIGUOUS` | `Location "{input}" is ambiguous. Choose one of the candidates and retry with its code.` |

## UT-RES-021 メッセージの書式化

- **ID**: UT-RES-021
- **観点**: 出力の正確性
- **実行手段**: pytest
- **理由**: -

### 概要

プレースホルダーに値を入れた結果が期待どおりになることを確認する。

### 前提条件

- なし

### 入力

| 呼び出し | 期待する文字列 |
|---|---|
| `E001_EMPTY.format(field="origin")` | `"origin" must not be empty.` |
| `E002_CONNECTION_RANGE.format(min=100, max=90)` | `min_connection_minutes (100) must be less than or equal to max_connection_minutes (90).` |
| `E004_OVERLAPPING.format(airports="HND, NRT")` | `Origin and destination resolve to overlapping airports (HND, NRT).` |
| `E999_INTERNAL.format(request_id="abc-123")` | `Internal error. request_id=abc-123` |
| `N003_NO_CONNECTIONS.format(min=60, max=360)` | `No connections found within 60-360 minutes. Try widening the connection window.` |

### 期待結果

- 上表の文字列と完全一致すること

## UT-RES-022 join_notes

- **ID**: UT-RES-022
- **観点**: 境界値
- **実行手段**: pytest
- **理由**: -

### 概要

複数の note を半角空白 1 つで連結し、空文字を除くことを確認する。

### 前提条件

- なし

### 入力

| 引数 | 期待する戻り値 |
|---|---|
| なし | `""` |
| `("",)` | `""` |
| `("A",)` | `A` |
| `("A", "B")` | `A B` |
| `("A", "", "B")` | `A B` |
| `("", "A")` | `A` |
| `("", "")` | `""` |

### 期待結果

- 上表の戻り値と完全一致すること（先頭・末尾・連続する空白がないこと）

## UT-RES-023 列挙型の値

- **ID**: UT-RES-023
- **観点**: 出力の正確性
- **実行手段**: pytest
- **理由**: -

### 概要

ツールの出力に出る文字列値が設計 5-2 と一致することを確認する。

### 前提条件

- なし

### 入力

- `ResultStatus` / `LocationType` / `MatchType`

### 期待結果

- `ResultStatus` が `ok` / `location_not_found` / `ambiguous_location`
- `LocationType` が `airport` / `city`
- `MatchType` が `code` / `exact` / `prefix` / `partial`、`rank` が順に 1 / 2 / 3 / 4
- いずれも `str` として比較・JSON 化したとき値の文字列になること（`StrEnum`）

## 4. 対象外・持ち越し

| 項目 | 扱い |
|---|---|
| 実際の地点の解決（コード・名前の照合） | `location-resolver.md` |
| `status ≠ ok` のときに検索 SQL が実行されないこと | `flight-service.md` / `connection-service.md` で確認する |
