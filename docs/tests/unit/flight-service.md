# 単体テスト仕様書: flight-service（FlightService: F-01 search_flights / F-02 get_flight_time）

| 項目 | 内容 |
|---|---|
| 作成日 | 2026-12-02 |
| 入力資料 | `docs/specs/detailed-design.md` 0.3（1-3 search_flights、1-4 get_flight_time、2-5 `FlightService`、4-4 SQL-F01 / F02a / F02b / F02c、5-3 MSG-N001 / N004 / N005） |
| 対象 | `services/flights.py` の `FlightService`（`search_flights` / `get_flight_time`）。依存する `LocationResolver`・`resolve_route`・`row_to_flight` は実物を使う |
| 実行手段 | すべて pytest（`tests/unit/test_flights.py`） |

## 1. テスト方針

- サービスの責務は「地点の解決結果に応じた分岐」「検索条件（`carrier` の大文字化・`include_stops`・`limit`）の組み立て」「SQL の行から結果モデルへの組み立て」「`note` の決定」。SQL（SQL-F01・F02a/b/c）の絞り込み・並べ替え・集計も、このサービス経由で**実際の DuckDB（インメモリ）**に対して確認する（SQL は `data/sql.py` に閉じ、サービスのテストでしか実行されないため）。
- 外部ネットワークには接続しない。データは FX-OAG-MAIN（`oag-loader.md` 2-3）と FX-MASTER（`location-resolver.md` 2-1）のローカルファイルを `DataLoader` で読み込んだ `ready_store`。ケース固有のデータは、FX-OAG-BASE に少数の列を上書きした行だけで作る小さな Parquet（`ready_store(rows=[...])`）。
- 「地点が見つからない／あいまい」はエラーではなく `status` と `note` で返す（設計 3-5）。SQL が**実行されない**ことも確認する（`flight_time_mcp.services.flights.fetch_dicts` をモックにして呼ばれないこと）。
- 入力不正（空文字）は `InvalidArgumentError`（ツール層で `isError` になる。変換は `server-tool-runtime.md`）。
- 期待値は FX-OAG-MAIN の便から手計算した値（下表）。

## 2. テストデータ方針

- **ready_store(rows=None)**: `rows` が `None` なら FX-OAG-MAIN、指定があれば FX-OAG-BASE に各行の上書き列を適用した Parquet を `tmp_path` に作り、いずれも FX-MASTER と一緒に `DataLoader(test_settings(...)).run(store)` で読み込んだ `DataStore` を返す。`FlightService(store, LocationResolver(store))` を作る。テストごとに新しいストアを作る。
- FX-OAG-MAIN で結果に現れる便（`FlightService` から見える 15 便。時刻は `HH:MM`）:

| 便 | 区間 | 出発 | 到着（日のずれ） | 所要（分） | stops | 備考 |
|---|---|---|---|---|---|---|
| JL43 (M01) | HND→LHR | 22:25 | 03:55（+1） | 870 | 0 | 端末 3→2、機材 789、距離 5959、コードシェア `BA7`・`AA6003` |
| NH211 (M02) | HND→LHR | 11:00 | 16:35（0） | 875 | 0 | 端末 なし→2、機材 77W、距離 なし |
| BA8 (M03) | NRT→LGW | 10:00 | 15:20（0） | 860 | 0 | 機材 388、距離 6000 |
| JL401 (M04) | HND→LHR | 09:00 | 19:00（0） | 1080 | 1 | 経由 `ANC` |
| JL403 (M05) | HND→LHR | 15:00 | 06:00（+1） | 1200 | 2 | 経由 `ANC`, `SEA` |
| BA5 (M06) | LHR→HND | 13:00 | 09:25（+1） | 805 | 0 | |
| JL5 (M07) | JFK→HND | 11:00 | 14:00（+1） | 780 | 0 | |
| JL72 (M08) | HND→HNL | 06:00 | 18:00（-1） | 420 | 0 | `ARRDAY=P` |
| JL0 (M09) | HND→HNL | 00:00 | 23:59（+2） | 600 | 0 | `FLTNO=0000` |
| JL1 (M10) | HND→HNL | 23:59 | 00:00（0） | 1 | 0 | |
| JL771A (M11) | HND→SYD | 08:00 | 18:30（0） | 570 | 0 | サフィックス `A` |
| QF26 (M12) | HND→SYD | 09:00 | 19:30（0） | 570 | 0 | `SERVICE=S` |
| QF27 (M13) | HND→SYD | 10:00 | 20:30（0） | 570 | 0 | `SERVICE=G` |
| QF28 (M14) | HND→SYD | 11:00 | 21:30（0） | 570 | 0 | `SERVICE=Q` |
| QF29 (M15) | HND→SYD | 12:00 | 22:30（0） | 570 | 0 | `SERVICE=C` |

- 地点は FX-MASTER の `TYO`（HND・NRT）、`LON`（LHR・LGW）、`NYC`（JFK・EWR）、`SYD`、`HNL`、`ZZZ`（空港なし）、`portland`（PDX・PWM のあいまい）を使う。
- データの日付は `2023-01-05`（`data_date`）。
- ケース固有の小データ（上書き列。他は FX-OAG-BASE）:
  - **FX-TIE（同時刻の並び確認）**: すべて `ARRAPT=SYD`、`ARRCITY=SYD`、`ARRCTRY=AU`、`DEPTIM=0800`、`ARRTIM=1800`。`JL 0005`（`ELPTIM=01000`）、`QF 0009`（`00950`）、`BA 0007`（`00950`）、`BA 0010`（`00950`）。
  - **FX-STOPS-ONLY**: FX-OAG-MAIN の M04（JL401、`STOPS=1`）だけの 1 行。
  - **FX-MEDIAN**: `HND`→`LHR` で `JL 0001`〜`JL 0003` を別々の `ELPTIM` で作る（ケースごとに指定）。

## 3. テストケース一覧

### 3-1. search_flights

## UT-FLT-001 都市から都市の直行便の一覧（既定）

- **ID**: UT-FLT-001
- **観点**: 正常値
- **実行手段**: pytest
- **理由**: -

### 概要

`TYO`→`LON` の直行便が、出発時刻順に返り、経由便・除外対象の便は含まれないことを確認する（設計 1-3、SQL-F01）。

### 前提条件

- `ready_store()`（FX-OAG-MAIN）

### 入力

- `search_flights(origin="TYO", destination="LON", include_stops=False, carrier=None, limit=50)`

### 期待結果

- `status=ok`、`note=""`、`data_date=2023-01-05`、`total_count=3`
- `flights` の `flight_number` が `["BA8", "NH211", "JL43"]` の順（出発 10:00、11:00、22:25）
- `origin` が `code=TYO`・`type=city`・`airports=["HND","NRT"]`、`destination` が `code=LON`・`airports=["LHR","LGW"]`
- 経由便（`JL401`、`JL403`）、除外された便（`JL9001`〜`JL9011`、`JL9101`〜`JL9106`、販売のみの `BA7`）が含まれないこと
- `result_count()` が 3

## UT-FLT-002 Flight の各項目

- **ID**: UT-FLT-002
- **観点**: 出力の正確性
- **実行手段**: pytest
- **理由**: -

### 概要

`Flight` の各項目が DB の行から正しく変換されることを確認する（`row_to_flight`、設計 2-5）。

### 前提条件

- `ready_store()`

### 入力

- `search_flights("TYO", "LON", False, None, 50)` の結果から、`JL43` と `NH211` と `BA8` を取り出す

### 期待結果

- `JL43`: `carrier=JL`、`origin_airport=HND`、`origin_terminal=3`、`destination_airport=LHR`、`destination_terminal=2`、`departure_time=22:25`、`arrival_time=03:55`、`arrival_day_offset=1`、`duration_minutes=870`、`stops=0`、`via_airports=[]`、`aircraft=789`、`distance_miles=5959`、`codeshares=["BA7","AA6003"]`
- `NH211`: `origin_terminal=None`、`destination_terminal=2`、`distance_miles=None`、`codeshares=[]`、`aircraft=77W`
- `BA8`: `origin_airport=NRT`、`destination_airport=LGW`、`departure_time=10:00`、`arrival_time=15:20`、`arrival_day_offset=0`、`duration_minutes=860`

## UT-FLT-003 include_stops=true で経由便も含める

- **ID**: UT-FLT-003
- **観点**: 条件分岐
- **実行手段**: pytest
- **理由**: -

### 概要

`include_stops=True` のとき、停止回数 1 以上の便も含まれ、出発時刻順に並ぶことを確認する。

### 前提条件

- `ready_store()`

### 入力

- `search_flights("TYO", "LON", include_stops=True, carrier=None, limit=50)`

### 期待結果

- `total_count=5`、`flight_number` が `["JL401", "BA8", "NH211", "JL403", "JL43"]` の順（出発 09:00、10:00、11:00、15:00、22:25）
- `JL401`: `stops=1`、`via_airports=["ANC"]`。`JL403`: `stops=2`、`via_airports=["ANC","SEA"]`
- `note=""`

## UT-FLT-004 limit による件数制限と total_count

- **ID**: UT-FLT-004
- **観点**: 境界値
- **実行手段**: pytest
- **理由**: -

### 概要

`limit` で返す件数が制限され、`total_count` は制限前の総数のままであることを確認する。

### 前提条件

- `ready_store()`（TYO→LON の直行便は 3 件）

### 入力

- `limit` = 1 / 2 / 3 / 4 / 200

### 期待結果

| limit | flights の件数 | total_count | flights の先頭 |
|---|---|---|---|
| 1 | 1 | 3 | BA8 |
| 2 | 2 | 3 | BA8 |
| 3 | 3 | 3 | BA8 |
| 4 | 3 | 3 | BA8 |
| 200 | 3 | 3 | BA8 |

## UT-FLT-005 carrier による絞り込み

- **ID**: UT-FLT-005
- **観点**: 組み合わせ
- **実行手段**: pytest
- **理由**: -

### 概要

`carrier` が大文字化されて絞り込みに使われることと、該当がなければ 0 件になることを確認する（設計 2-5 手順 1）。

### 前提条件

- `ready_store()`

### 入力

| carrier | include_stops | 備考 |
|---|---|---|
| `jl` | False | 小文字 |
| `JL` | False | |
| `Jl` | False | 混在 |
| `NH` | False | |
| `ZZ` | False | 存在しない |
| `JL` | True | 経由便を含む |
| なし（`None`） | False | 絞り込みなし |

### 期待結果

- `jl` / `JL` / `Jl`: `["JL43"]`、`total_count=1`、`note=""`
- `NH`: `["NH211"]`
- `ZZ`: `flights=[]`、`total_count=0`、`note` が MSG-N001（`include_stops=False` のため）
- `JL`・`include_stops=True`: `["JL401", "JL403", "JL43"]`（出発 09:00、15:00、22:25）
- `None`: UT-FLT-001 と同じ 3 件

## UT-FLT-006 空港どうし・方向の指定

- **ID**: UT-FLT-006
- **観点**: 組み合わせ
- **実行手段**: pytest
- **理由**: -

### 概要

空港コードでの指定や、逆方向・別の都市の組み合わせで正しい便だけが返ることを確認する。

### 前提条件

- `ready_store()`

### 入力

| origin | destination | 期待する flight_number |
|---|---|---|
| `HND` | `LHR` | `["NH211", "JL43"]` |
| `NRT` | `LGW` | `["BA8"]` |
| `NRT` | `LHR` | なし（`[]`） |
| `LON` | `TYO` | `["BA5"]` |
| `NYC` | `TYO` | `["JL5"]` |
| `TYO` | `NYC` | なし（`[]`） |
| `羽田` | `ヒースロー` | `["NH211", "JL43"]`（名前による指定） |

### 期待結果

- 上表のとおり（すべて `status=ok`）。`[]` のときは `total_count=0`、`note` が MSG-N001

## UT-FLT-007 便が 0 件のときの note（include_stops による違い）

- **ID**: UT-FLT-007
- **観点**: 条件分岐
- **実行手段**: pytest
- **理由**: -

### 概要

便が 0 件で `include_stops=False` のときだけ MSG-N001 が付き、`True` のときは付かないことを確認する（設計 1-3）。

### 前提条件

- `ready_store()`（`SYD`→`TYO` の便はない）

### 入力

- `search_flights("SYD", "TYO", include_stops, None, 50)`、`include_stops` = False / True

### 期待結果

- 両方 `status=ok`、`flights=[]`、`total_count=0`
- False: `note` が `No nonstop flights found for this route. Try find_connections, or search_flights with include_stops=true.`
- True: `note=""`

## UT-FLT-008 直行便がなく経由便だけがある区間

- **ID**: UT-FLT-008
- **観点**: 条件分岐
- **実行手段**: pytest
- **理由**: -

### 概要

経由便しかない区間で、`include_stops` の値によって結果と note が変わることを確認する。

### 前提条件

- `ready_store(rows=FX-STOPS-ONLY)`（`HND`→`LHR` の JL401 のみ）

### 入力

- `search_flights("HND", "LHR", include_stops, None, 50)`、`include_stops` = False / True

### 期待結果

- False: `flights=[]`、`total_count=0`、`note` が MSG-N001
- True: `flights` が `["JL401"]`、`total_count=1`、`note=""`

## UT-FLT-009 並び順（出発時刻 → 所要時間 → キャリア → 便番号）

- **ID**: UT-FLT-009
- **観点**: 出力の正確性
- **実行手段**: pytest
- **理由**: -

### 概要

出発時刻が同じ便が、所要時間、キャリア、便番号（文字列）の順に並ぶことを確認する（SQL-F01 の `ORDER BY departure_minute, duration_minutes, carrier, flight_no`）。

### 前提条件

- `ready_store(rows=FX-TIE)`（4 便とも 08:00 発）

### 入力

- `search_flights("HND", "SYD", False, None, 50)`

### 期待結果

- `flight_number` が `["BA10", "BA7", "QF9", "JL5"]` の順であること
  - 所要 590 分の 3 便（BA10・BA7・QF9）が所要 600 分の JL5 より先
  - 590 分の中ではキャリアの昇順（BA、BA、QF）
  - 同じ BA の中では便番号の**文字列**順（`10` が `7` より先）

## UT-FLT-010 各種サービス区分・サフィックス・日のずれ

- **ID**: UT-FLT-010
- **観点**: 出力の正確性
- **実行手段**: pytest
- **理由**: -

### 概要

`SERVICE` が `J` `S` `G` `Q` `C` の便がすべて結果に出ること、サフィックスつきの便名、`ARRDAY` の `P`・`2`、所要時間 1 分の便が正しく出ることを確認する。

### 前提条件

- `ready_store()`

### 入力

- `search_flights("TYO", "SYD", False, None, 50)`、`search_flights("HND", "HNL", False, None, 50)`

### 期待結果

- TYO→SYD: `flight_number` が `["JL771A", "QF26", "QF27", "QF28", "QF29"]` の順、`total_count=5`
- HND→HNL: 出発順に `["JL0", "JL72", "JL1"]`（00:00、06:00、23:59）。`JL0` は `arrival_time=23:59`・`arrival_day_offset=2`、`JL72` は `arrival_day_offset=-1`、`JL1` は `duration_minutes=1`・`arrival_time=00:00`

## UT-FLT-011 地点が見つからない

- **ID**: UT-FLT-011
- **観点**: 条件分岐
- **実行手段**: pytest
- **理由**: -

### 概要

出発地または到着地が見つからないとき、検索せずに `location_not_found` と note を返すことを確認する（設計 1-3、2-5 手順 2）。

### 前提条件

- `ready_store()`、`flight_time_mcp.services.flights.fetch_dicts` をモックに差し替える（呼び出しを記録）

### 入力

| origin | destination |
|---|---|
| `存在しない地名` | `LON` |
| `TYO` | `存在しない地名` |
| `存在しない地名` | `別の存在しない地名` |

### 期待結果

- 3 つとも `status=location_not_found`、`flights=[]`、`total_count=0`、`data_date=2023-01-05`
- `note` が、見つからなかった地点ごとの MSG-N004（`Location not found: "<入力>". Use search_locations to look it up.`）。3 つ目は出発地、到着地の順に半角空白 1 つで連結されること
- 見つからなかった側の `origin` / `destination` が `code=None`・`airports=[]`、見つかった側は解決済みの値であること
- `fetch_dicts` が（サービスのモジュール内で）1 回も呼ばれないこと

## UT-FLT-012 地点があいまい

- **ID**: UT-FLT-012
- **観点**: 条件分岐
- **実行手段**: pytest
- **理由**: -

### 概要

地点が 1 つに決まらないとき、検索せずに `ambiguous_location` と候補を返すことを確認する。

### 前提条件

- UT-FLT-011 と同じ

### 入力

- (a) `search_flights("portland", "HNL", False, None, 50)`
- (b) `search_flights("portland", "存在しない地名", False, None, 50)`（未解決が両方）

### 期待結果

- (a) `status=ambiguous_location`、`flights=[]`、`total_count=0`、`origin.candidates` が `[PDX, PWM]`（2 件）、`origin.code=None`、`destination.code=HNL`、`note` が MSG-N005（`Location "portland" is ambiguous. Choose one of the candidates and retry with its code.`）
- (b) `status=location_not_found`（not_found が優先）、`note` が MSG-N005（出発地）+ 半角空白 + MSG-N004（到着地）
- `fetch_dicts` が呼ばれないこと

## UT-FLT-013 空文字の入力

- **ID**: UT-FLT-013
- **観点**: 異常値
- **実行手段**: pytest
- **理由**: -

### 概要

出発地・到着地が空（正規化後に空）のとき、`InvalidArgumentError` になり、項目名が MSG-E001 に入ることを確認する。

### 前提条件

- `ready_store()`

### 入力

| origin | destination |
|---|---|
| `""` | `LON` |
| `"  "` | `LON` |
| `TYO` | `""` |
| `TYO` | `"　"` |

### 期待結果

- `InvalidArgumentError` が発生し、メッセージが順に `"origin" must not be empty.`、`"origin" must not be empty.`、`"destination" must not be empty.`、`"destination" must not be empty.` であること

## UT-FLT-014 空港を持たない都市

- **ID**: UT-FLT-014
- **観点**: 境界値
- **実行手段**: pytest
- **理由**: -

### 概要

解決はできるが空港が 0 件の都市（`ZZZ`）を指定しても、例外にならず「便なし」として返ることを確認する。

### 前提条件

- `ready_store()`

### 入力

- `search_flights("ZZZ", "LON", False, None, 50)`、`search_flights("TYO", "ZZZ", True, None, 50)`

### 期待結果

- どちらも `status=ok`、`flights=[]`、`total_count=0`
- 1 つ目は `note` が MSG-N001、2 つ目（`include_stops=True`）は `note=""`

## UT-FLT-015 出発地と到着地が同じ

- **ID**: UT-FLT-015
- **観点**: 境界値
- **実行手段**: pytest
- **理由**: -

### 概要

出発地と到着地が同じ（または同じ空港を含む）場合に、エラーにせず便なしを返すことを確認する（F-01 には O-01 のような空港重複の検証はない）。

### 前提条件

- `ready_store()`

### 入力

- `search_flights("HND", "HND", ...)`、`search_flights("TYO", "TYO", ...)`、`search_flights("TYO", "HND", ...)`（いずれも `include_stops=False`）

### 期待結果

- いずれも `status=ok`、`flights=[]`、`total_count=0`、`note` が MSG-N001（例外が発生しない）

## UT-FLT-016 carrier に SQL 断片が入っている

- **ID**: UT-FLT-016
- **観点**: インジェクション防止
- **実行手段**: pytest
- **理由**: -

### 概要

`carrier` に SQL の断片を入れても、値としてのみ扱われることを確認する（入力スキーマの検証をすり抜けた場合の防御。設計 3-4 禁止事項 1）。

### 前提条件

- `ready_store()`

### 入力

- `search_flights("TYO", "LON", False, "JL' OR '1'='1", 50)`、`search_flights("TYO", "LON", False, "x'; DROP TABLE flights; --", 50)`

### 期待結果

- どちらも例外が発生せず `flights=[]`、`note` が MSG-N001
- その後 `search_flights("TYO", "LON", False, None, 50)` が UT-FLT-001 と同じ結果を返すこと（テーブルが残っている）

## UT-FLT-017 データが未読み込み

- **ID**: UT-FLT-017
- **観点**: 例外の発生
- **実行手段**: pytest
- **理由**: -

### 概要

ストアが `READY` でないとき、`DataNotReadyError` になることを確認する。

### 前提条件

- 何も読み込んでいない `DataStore`

### 入力

- `FlightService(store, LocationResolver(store)).search_flights("TYO", "LON", False, None, 50)`、`get_flight_time("TYO", "LON")`

### 期待結果

- どちらも `DataNotReadyError` が発生すること

### 3-2. get_flight_time

## UT-FLT-020 直行便の集計（都市から都市）

- **ID**: UT-FLT-020
- **観点**: 正常値
- **実行手段**: pytest
- **理由**: -

### 概要

`TYO`→`LON` の直行便の件数・最短・最長・中央値・最短の便が正しいことを確認する（設計 1-4、SQL-F02b・F02c）。

### 前提条件

- `ready_store()`（直行便は JL43 = 870 分、NH211 = 875 分、BA8 = 860 分の 3 便。経由便 JL401・JL403 は集計に含まれない）

### 入力

- `get_flight_time("TYO", "LON")`

### 期待結果

- `status=ok`、`note=""`、`data_date=2023-01-05`
- `nonstop_flight_count=3`、`min_duration_minutes=860`、`max_duration_minutes=875`、`median_duration_minutes=870`
- `fastest_flight` が `BA8`（`origin_airport=NRT`、`destination_airport=LGW`、`duration_minutes=860`、`departure_time=10:00`、`arrival_time=15:20`、`arrival_day_offset=0`、`aircraft=388`、`distance_miles=6000`、`codeshares=[]`、`stops=0`）
- `origin.code=TYO`、`destination.code=LON`

## UT-FLT-021 空港ペアごとの集計

- **ID**: UT-FLT-021
- **観点**: 出力の正確性
- **実行手段**: pytest
- **理由**: -

### 概要

`by_airport_pair` が空港ペアごとの件数・最短・最長・中央値で、件数の降順に並ぶことを確認する（SQL-F02a）。

### 前提条件

- `ready_store()`

### 入力

- `get_flight_time("TYO", "LON")`

### 期待結果

- `by_airport_pair` が次の 2 件の順であること

| origin_airport | destination_airport | nonstop_flight_count | min | max | median |
|---|---|---|---|---|---|
| HND | LHR | 2 | 870 | 875 | 873 |
| NRT | LGW | 1 | 860 | 860 | 860 |

- HND→LHR の中央値が 872.5 から **873**（0.5 は 0 から遠い方へ丸める。設計 2-5）になること
- 各要素が整数（`int`）であること

## UT-FLT-022 中央値の丸め（偶数件・奇数件）

- **ID**: UT-FLT-022
- **観点**: 境界値
- **実行手段**: pytest
- **理由**: -

### 概要

中央値が偶数件で .5 になるときは切り上げ（0 から遠い方）になり、奇数件では中央の値そのものになることを確認する。

### 前提条件

- `ready_store(rows=FX-MEDIAN)`: `HND`→`LHR` の直行便。所要時間（`ELPTIM`）をケースごとに次のとおり指定する（便番号は `0001`〜）

### 入力

| ケース | 所要時間（分）の並び | 期待する中央値（全体） |
|---|---|---|
| a | 100、101 | 101（100.5 → 101） |
| b | 100、101、110 | 101 |
| c | 100、100 | 100 |
| d | 100、102 | 101 |
| e | 100 | 100 |

### 期待結果

- 上表のとおり。`median_duration_minutes` と `by_airport_pair[0].median_duration_minutes` がともに同じ値であること

## UT-FLT-023 最短の便の選び方（同じ所要時間なら出発が早い順）

- **ID**: UT-FLT-023
- **観点**: 条件分岐
- **実行手段**: pytest
- **理由**: -

### 概要

最短の便が複数あるとき、出発時刻の早い便、次にキャリア・便番号の順で 1 件に決まることを確認する（SQL-F02c の `ORDER BY duration_minutes, departure_minute, carrier, flight_no`）。

### 前提条件

- `ready_store()`（`TYO`→`SYD` の 5 便がすべて 570 分）

### 入力

- `get_flight_time("TYO", "SYD")`

### 期待結果

- `nonstop_flight_count=5`、`min_duration_minutes=570`、`max_duration_minutes=570`、`median_duration_minutes=570`
- `fastest_flight.flight_number == "JL771A"`（出発 08:00 が最も早い）
- `by_airport_pair` が `[HND→SYD、件数 5、min・max・median とも 570]` の 1 件

## UT-FLT-024 直行便が 1 便だけの区間

- **ID**: UT-FLT-024
- **観点**: 境界値
- **実行手段**: pytest
- **理由**: -

### 概要

1 件しかない場合に、最短・最長・中央値がすべて同じ値になることを確認する。

### 前提条件

- `ready_store()`

### 入力

- `get_flight_time("LON", "TYO")`、`get_flight_time("NYC", "TYO")`

### 期待結果

- `LON`→`TYO`: `nonstop_flight_count=1`、min・max・median がすべて 805、`fastest_flight.flight_number == "BA5"`、`by_airport_pair` が `[LHR→HND、1 件]`
- `NYC`→`TYO`: 件数 1、すべて 780、`fastest_flight.flight_number == "JL5"`

## UT-FLT-025 直行便が 0 件

- **ID**: UT-FLT-025
- **観点**: 条件分岐
- **実行手段**: pytest
- **理由**: -

### 概要

直行便がない場合、集計項目が `None`、一覧が空で、MSG-N001 が付き、エラーにならないことを確認する（設計 1-4）。

### 前提条件

- (a) `ready_store()`（`SYD`→`TYO` の便なし）、(b) `ready_store(rows=FX-STOPS-ONLY)`（`HND`→`LHR` は経由便のみ）

### 入力

- (a) `get_flight_time("SYD", "TYO")`、(b) `get_flight_time("HND", "LHR")`

### 期待結果

- いずれも `status=ok`、`nonstop_flight_count=0`、`min_duration_minutes` / `max_duration_minutes` / `median_duration_minutes` / `fastest_flight` が `None`、`by_airport_pair=[]`
- `note` が MSG-N001、`data_date=2023-01-05`、`origin` / `destination` が解決済みであること

## UT-FLT-026 経由便は集計に含まれない

- **ID**: UT-FLT-026
- **観点**: 条件分岐
- **実行手段**: pytest
- **理由**: -

### 概要

`stops ≥ 1` の便が件数・最長の集計から除かれることを確認する（JL401 = 1080 分、JL403 = 1200 分を含めると最長が変わる）。

### 前提条件

- `ready_store()`

### 入力

- `get_flight_time("HND", "LHR")`

### 期待結果

- `nonstop_flight_count=2`、`max_duration_minutes=875`（1080・1200 ではない）、`by_airport_pair` の件数が 2

## UT-FLT-027 空港ペアの並び順（件数 → 出発空港 → 到着空港）

- **ID**: UT-FLT-027
- **観点**: 組み合わせ
- **実行手段**: pytest
- **理由**: -

### 概要

件数が同じペアが、出発空港、到着空港の順に並ぶことを確認する。

### 前提条件

- `ready_store(rows=...)`: `LHR` と `LGW` の両方に 1 便ずつ、`HND` と `NRT` から計 3 便（`HND→LHR`、`NRT→LHR`、`NRT→LGW`）。各 1 便

### 入力

- `get_flight_time("TYO", "LON")`

### 期待結果

- `by_airport_pair` の `(origin_airport, destination_airport)` が `[("HND","LHR"), ("NRT","LGW"), ("NRT","LHR")]` の順
- 件数が多いペアが先になる（例: `HND→LHR` を 2 便にすると先頭は変わらず、`NRT→LHR` を 3 便にすると先頭が `NRT→LHR` になる）

## UT-FLT-028 地点の未解決・あいまい

- **ID**: UT-FLT-028
- **観点**: 条件分岐
- **実行手段**: pytest
- **理由**: -

### 概要

`get_flight_time` でも、地点が未解決・あいまいなら検索せずに `status` と `note` を返すことを確認する（集計項目は `None`、設計 1-4）。

### 前提条件

- `ready_store()`、`fetch_dicts`（サービスのモジュール内）をモックにして呼び出しを記録

### 入力

- `get_flight_time("存在しない地名", "LON")`、`get_flight_time("portland", "HNL")`、`get_flight_time("portland", "存在しない地名")`

### 期待結果

- 順に `location_not_found`（MSG-N004）、`ambiguous_location`（MSG-N005、`origin.candidates` 2 件）、`location_not_found`（MSG-N005 + 半角空白 + MSG-N004）
- いずれも `nonstop_flight_count=0`、集計項目と `fastest_flight` が `None`、`by_airport_pair=[]`
- `fetch_dicts` が呼ばれないこと

## UT-FLT-029 空文字・空港なしの都市

- **ID**: UT-FLT-029
- **観点**: 異常値
- **実行手段**: pytest
- **理由**: -

### 概要

空文字は `InvalidArgumentError`、空港のない都市は便なしで返ることを確認する。

### 前提条件

- `ready_store()`

### 入力

- `get_flight_time("", "LON")`、`get_flight_time("TYO", " ")`、`get_flight_time("ZZZ", "LON")`

### 期待結果

- 1・2 つ目: `InvalidArgumentError`（`"origin" must not be empty.` / `"destination" must not be empty.`）
- 3 つ目: `status=ok`、`nonstop_flight_count=0`、`note` が MSG-N001

## UT-FLT-030 結果の件数（ログ用）

- **ID**: UT-FLT-030
- **観点**: 出力の正確性
- **実行手段**: pytest
- **理由**: -

### 概要

結果モデルの `result_count()` が、`search_flights` では返した便数（`total_count` ではない）、`get_flight_time` では直行便の件数になることを確認する（設計 2-4 `ResultBase.result_count()`）。

### 前提条件

- `ready_store()`

### 入力

- `search_flights("TYO", "LON", False, None, 2)`、`get_flight_time("TYO", "LON")`、`get_flight_time("SYD", "TYO")`

### 期待結果

- 順に `2`（`total_count` は 3）、`3`、`0`

## 4. 対象外・持ち越し

| 項目 | 扱い |
|---|---|
| ツールの入力スキーマ（`limit` の範囲、`carrier` の形式、`origin` の長さ） | `server-tool-runtime.md`（UT-RT-*）と結合テスト（MCP 経由） |
| 本物の OAG データでの件数・性能（TYO→LON、NYC→TYO） | 総合テスト（`-m aws`） |
| 例外の `isError` への変換とログ | `server-tool-runtime.md` |
