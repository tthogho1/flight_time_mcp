# 単体テスト仕様書: connection-service（ConnectionService: O-01 find_connections）

| 項目 | 内容 |
|---|---|
| 作成日 | 2026-12-02 |
| 入力資料 | `docs/specs/detailed-design.md` 0.3（1-7 find_connections、2-5 `ConnectionService.find_connections`、4-4 SQL-C01 と乗り継ぎ時間の計算例、5-3 MSG-E002 / E004 / N002 / N003、7-3 乗り継ぎの重点観点） |
| 対象 | `services/connections.py` の `ConnectionService`（`find_connections`、`_to_route`）。SQL-C01 の計算・絞り込みも、このサービス経由で確認する |
| 実行手段 | すべて pytest（`tests/unit/test_connections.py`） |

## 1. テスト方針

- 乗り継ぎの計算（`mod 1440` による日またぎ、`min` を満たすまで日を足す、`max` 超過の除外、同一便名の除外、`route_day_offset`）は SQL-C01 の中にあり、期待値は**設計書の式から手計算**する。そのため、**実際の DuckDB（インメモリ）**でサービスを動かして確認する。DuckDB・`LocationResolver` はモックしない。
- 外部ネットワークには接続しない。データは FX-MASTER（`location-resolver.md` 2-1）と、乗り継ぎ用の小さな OAG Parquet（FX-CONN。下記）。`FX-OAG-MAIN` は使わない（乗り継ぎ経路が増えて期待値が複雑になるため）。
- 乗り継ぎ時間は、すべて「0 時からの分」で手計算する（`datetime` を使わない設計、3-4 禁止事項 7）。
- ケースは設計 7-3 の観点（日付をまたぐ計算、min を満たすまで 1 日足す、max を超えたら除外、同じ便名の除外、`route_day_offset`）と、サービスの分岐（`min > max`、未解決、空港の重複、`note`）で構成する。
- 入力検証のエラーは `InvalidArgumentError`（ツール層で `isError` に変換される。変換は `server-tool-runtime.md`）。

## 2. テストデータ方針

### 2-1. FX-CONN（乗り継ぎ用の OAG 行）

`ready_store(rows=[...])`（`flight-service.md` 2 と同じヘルパー）で、FX-OAG-BASE に次の列だけを上書きした行から作る。すべて `STOPS=0`、`SERVICE=J`、`FLIGHT_DATE=2023-01-05`。`DEPCITY` / `DEPCTRY` / `ARRCITY` / `ARRCTRY` は空港に対応する次の値（`HND`・`NRT`: `TYO`/`JP`、`SIN`: `SIN`/`SG`、`HKG`: `HKG`/`HK`、`DXB`: `DXB`/`AE`、`SYD`: `SYD`/`AU`）。`DEPTIM`・`ARRTIM` は現地時刻、`ELPTIM` は所要時間（`HHHMM`）。

| 行 | CARRIER | FLTNO | FLTSUFFX | 区間 | DEPTIM | ARRTIM | ARRDAY | ELPTIM（分） |
|---|---|---|---|---|---|---|---|---|
| C01 | JL | 0031 | | HND→SIN | 1000 | 1600 | | 00640（400） |
| C02 | JL | 0032 | | HND→HKG | 2030 | 2330 | | 00400（240） |
| C03 | JL | 0033 | | HND→DXB | 0900 | 1500 | | 01000（600） |
| C04 | QF | 0082 | | SIN→SYD | 1730 | 0330 | 1 | 00800（480） |
| C05 | SQ | 0221 | | SIN→SYD | 1700 | 0200 | 1 | 00900（540） |
| C06 | CX | 0101 | | HKG→SYD | 0100 | 1200 | | 01100（660） |
| C07 | EK | 0400 | | DXB→SYD | 1500 | 0400 | 1 | 01300（780） |
| C08 | JL | 0031 | | SIN→SYD | 1800 | 0400 | 1 | 01000（600） |
| C09 | JL | 0031 | A | SIN→SYD | 1900 | 0400 | 1 | 00820（500） |
| C10 | NH | 0801 | | NRT→SIN | 1100 | 1700 | | 00640（400） |

- **ベース（FX-CONN-BASE）**: C01〜C10 のすべて。`HND`→`SYD` の直行便はない。
- 分に直した主な値: C01 着 960、C02 着 1410、C03 着 900、C10 着 1020、C04 発 1050、C05 発 1020、C06 発 60、C07 発 900、C08 発 1080、C09 発 1140。

### 2-2. 手計算した期待値（FX-CONN-BASE、出発地 `HND`、到着地 `SYD`、min=60、max=360）

乗り継ぎ時間 = `((2 区間目の出発 − 1 区間目の到着) mod 1440)`。`min` 未満なら `min` 以上になるまで 1440 を足す。`route_day_offset` = `1 区間目の日のずれ + floor((1 区間目の到着 + 乗り継ぎ時間) / 1440) + 2 区間目の日のずれ`。

| 組み合わせ | 乗り継ぎ空港 | 差（mod 1440） | 乗り継ぎ時間 | 合計所要 | route_day_offset | 結果 |
|---|---|---|---|---|---|---|
| C01+C04 | SIN | 1050−960 = 90 | 90 | 400+90+480 = **970** | 0+0+1 = 1 | 含む |
| C02+C06 | HKG | (60−1410) mod 1440 = 90 | 90 | 240+90+660 = **990** | 0+floor(1500/1440)=1 +0 = 1 | 含む |
| C01+C05 | SIN | 1020−960 = 60 | 60（min ちょうど） | 400+60+540 = **1000** | 0+0+1 = 1 | 含む |
| C01+C09 | SIN | 1140−960 = 180 | 180 | 400+180+500 = **1080** | 0+0+1 = 1 | 含む |
| C01+C08 | SIN | 120 | 120 | — | — | **除外**（同じ便名 `JL31` どうし） |
| C03+C07 | DXB | 900−900 = 0 | 0 < 60 のため 0+1440 = 1440 | 600+1440+780 = 2820 | 0+floor(2340/1440)=1 +1 = 2 | max=360 を超えるため**除外** |

- 並び順（合計所要 → 乗り継ぎ時間 → 1 区間目の出発 → キャリア → 便名）: 970、990、1000、1080。`total_count=4`。

### 2-3. ケース固有の小データ

| 名前 | 内容 |
|---|---|
| FX-CONN-TIE | `JL 0031 HND→SIN 1000 1600 (400)`、`BA 0031 HND→SIN 1000 1600 (400)`、`NH 0040 HND→SIN 0900 1500 (400)`、`SQ 0221 SIN→SYD 1700 0200 +1 (500)`、`QF 0050 SIN→SYD 1600 0100 +1 (500)`。（日のずれ以外は FX-CONN の形式。`SIN`→`SYD` の ELPTIM は `00820`） |
| FX-CONN-NONSTOP | FX-CONN-BASE に `JL 0771 HND→SYD 0800 1830 (570)` を足したもの（直行便あり） |
| FX-CONN-NONSTOP-ONLY | `JL 0771 HND→SYD` の 1 行だけ（乗り継ぎ経路なし） |
| FX-CONN-RETURN | `JL 0500 HND→NRT 0800 0900 (60、ELPTIM 00100)`、`NH 0880 NRT→SYD 1200 2130 (570、ELPTIM 00930)`（東京の中を移動してから出る形） |
| FX-CONN-DAY1 | `JL 0090 HND→SIN 2300 0500 +1 (400)` と C05 の 2 行 |
| FX-CONN-DAYP | `JL 0091 HND→SIN 0600 1800 P (420、ELPTIM 00700)` と C05 の 2 行 |

## 3. テストケース一覧

### 3-1. 乗り継ぎの組み合わせと計算

## UT-CON-001 乗り継ぎルートの一覧（基本）

- **ID**: UT-CON-001
- **観点**: 正常値
- **実行手段**: pytest
- **理由**: -

### 概要

`HND`→`SYD` の乗り継ぎルートが、設計 4-4 の式で計算された値と並び順で返ることを確認する。

### 前提条件

- `ready_store(rows=FX-CONN-BASE)`

### 入力

- `find_connections(origin="HND", destination="SYD", min_connection_minutes=60, max_connection_minutes=360, limit=10)`

### 期待結果

- `status=ok`、`note=""`（直行便なし・ルートあり）、`data_date=2023-01-05`、`total_count=4`、`routes` が 4 件
- `routes` の `(first_leg.flight_number, second_leg.flight_number, connection_airport, connection_minutes, total_duration_minutes, arrival_day_offset)` が次の順であること

| first_leg | second_leg | connection_airport | connection_minutes | total_duration_minutes | arrival_day_offset |
|---|---|---|---|---|---|
| JL31 | QF82 | SIN | 90 | 970 | 1 |
| JL32 | CX101 | HKG | 90 | 990 | 1 |
| JL31 | SQ221 | SIN | 60 | 1000 | 1 |
| JL31 | JL31A | SIN | 180 | 1080 | 1 |

- `origin.code=HND`、`destination.code=SYD`
- `result_count()` が 4

## UT-CON-002 Route の各項目と区間の変換

- **ID**: UT-CON-002
- **観点**: 出力の正確性
- **実行手段**: pytest
- **理由**: -

### 概要

`Route` の出発・到着時刻、2 つの `Flight`（接頭辞 `l1_` / `l2_` を外した変換）が正しいことを確認する（設計 2-5 手順 3）。

### 前提条件

- UT-CON-001 と同じ

### 入力

- UT-CON-001 の結果の `routes[0]`（JL31 + QF82）、`routes[1]`（JL32 + CX101）

### 期待結果

- `routes[0]`: `departure_time=10:00`（`first_leg.departure_time`）、`arrival_time=03:30`（`second_leg.arrival_time`）、`arrival_day_offset=1`
  - `first_leg`: `flight_number=JL31`、`origin_airport=HND`、`destination_airport=SIN`、`departure_time=10:00`、`arrival_time=16:00`、`arrival_day_offset=0`、`duration_minutes=400`、`stops=0`
  - `second_leg`: `flight_number=QF82`、`origin_airport=SIN`、`destination_airport=SYD`、`departure_time=17:30`、`arrival_time=03:30`、`arrival_day_offset=1`、`duration_minutes=480`
- `routes[1]`: `departure_time=20:30`、`arrival_time=12:00`、`arrival_day_offset=1`（1 区間目が 23:30 着、2 区間目が翌日 01:00 発）。`connection_airport=HKG`
- どのルートでも `first_leg.destination_airport == second_leg.origin_airport == connection_airport`、`total_duration_minutes == first_leg.duration_minutes + connection_minutes + second_leg.duration_minutes`

## UT-CON-003 日付をまたぐ乗り継ぎ（mod 1440）

- **ID**: UT-CON-003
- **観点**: 日時・タイムゾーン
- **実行手段**: pytest
- **理由**: -

### 概要

1 区間目が 23:30（1410）着、2 区間目が 01:00（60）発の乗り継ぎ時間が 90 分になる（設計 4-4 の計算例）ことと、`route_day_offset` に 1 が加わることを確認する。

### 前提条件

- FX-CONN-BASE の C02・C06 のみ（`ready_store(rows=[C02, C06])`）

### 入力

- `find_connections("HND", "SYD", min=60, max=360, limit=10)`

### 期待結果

- ルートが 1 件で、`connection_minutes=90`、`total_duration_minutes=990`、`arrival_day_offset=1`

## UT-CON-004 乗り継ぎ時間が min ちょうど・max ちょうどの境界

- **ID**: UT-CON-004
- **観点**: 境界値
- **実行手段**: pytest
- **理由**: -

### 概要

乗り継ぎ時間が `min` と等しいルート、`max` と等しいルートが含まれ、`max` を 1 分でも超えると除外されることを確認する。

### 前提条件

- `ready_store(rows=FX-CONN-BASE)`。乗り継ぎ時間は C01+C05 が 60、C01+C04 と C02+C06 が 90、C01+C09 が 180

### 入力

| min | max | 期待するルート（`first+second`、合計の昇順） |
|---|---|---|
| 60 | 90 | `JL31+QF82`、`JL32+CX101`、`JL31+SQ221` |
| 60 | 89 | `JL31+SQ221` のみ |
| 60 | 180 | `JL31+QF82`、`JL32+CX101`、`JL31+SQ221`、`JL31+JL31A` |
| 60 | 179 | `JL31+QF82`、`JL32+CX101`、`JL31+SQ221` |
| 90 | 90 | `JL31+QF82`、`JL32+CX101` |
| 91 | 180 | `JL31+JL31A` のみ（90 分の 2 本は min 未満で、日を足すと max を超える） |

### 期待結果

- 上表のとおり。`total_count` が各行のルート数に一致すること（`limit=10`）

## UT-CON-005 min を満たすまで 1 日（1440 分）を足す

- **ID**: UT-CON-005
- **観点**: 境界値
- **実行手段**: pytest
- **理由**: -

### 概要

乗り継ぎの差が `min` に満たないとき、`min` 以上になるまで 1440 分ずつ足されることを確認する（設計 7-3「min を満たすまで 1 日足す」）。

### 前提条件

- `ready_store(rows=FX-CONN-BASE)`

### 入力

| min | max | 確認するルート | 手計算 |
|---|---|---|---|
| 60 | 1440 | `JL33+EK400`（DXB、差 0） | 0 < 60 → 0+1440 = 1440（max ちょうど） |
| 61 | 1440 | `JL31+SQ221`（差 60） | 60 < 61 → 60+1440 = 1500 > 1440 のため**含まれない**。同条件で `JL33+EK400` は 1440 で含まれる |
| 0 | 1440 | `JL33+EK400` | 0 ≥ 0 のため 0（足されない） |
| 1 | 1440 | `JL33+EK400` | 0 < 1 → 1440 |

### 期待結果

- `60/1440`: `JL33+EK400` が含まれ、`connection_minutes=1440`、`total_duration_minutes=2820`、`arrival_day_offset=2`（0 + floor((900+1440)/1440)=1 + 1）、`departure_time=09:00`、`arrival_time=04:00`、`connection_airport=DXB`。ルートは 5 件で、`JL33+EK400` が最後（合計が最大）
- `61/1440`: `JL31+SQ221` を含まず、`JL33+EK400`（`connection_minutes=1440`）を含む。ルートは `JL31+QF82`、`JL32+CX101`、`JL31+JL31A`、`JL33+EK400` の 4 件
- `0/1440`: `JL33+EK400` は `connection_minutes=0`、`total_duration_minutes=1380`、`arrival_day_offset=1` で含まれる。ルートは 5 件（合計の昇順: 970、990、1000、1080、1380）
- `1/1440`: `JL33+EK400` は `connection_minutes=1440`（0 は 1 に満たない）

## UT-CON-006 min = max = 0

- **ID**: UT-CON-006
- **観点**: 境界値
- **実行手段**: pytest
- **理由**: -

### 概要

乗り継ぎ時間 0 分のルートだけが残る最小の範囲を確認する。

### 前提条件

- `ready_store(rows=FX-CONN-BASE)`

### 入力

- `find_connections("HND", "SYD", min=0, max=0, limit=10)`

### 期待結果

- `JL33+EK400` の 1 件のみ（`connection_minutes=0`、`total_duration_minutes=1380`）。`total_count=1`
- `note` が MSG-N003 ではなく空文字（ルートがあるため）

## UT-CON-007 同じ便名どうしの組み合わせは除外する

- **ID**: UT-CON-007
- **観点**: 条件分岐
- **実行手段**: pytest
- **理由**: -

### 概要

同じキャリア・便番号・サフィックスの 2 便（`JL31` の `HND→SIN` と `SIN→SYD`）の組み合わせが除外され、サフィックスが違う `JL31A` は除外されないことを確認する（SQL-C01 の `WHERE NOT (…)`）。

### 前提条件

- `ready_store(rows=FX-CONN-BASE)`

### 入力

- `find_connections("HND", "SYD", min=60, max=360, limit=50)`

### 期待結果

- `(first_leg.flight_number, second_leg.flight_number)` に `("JL31", "JL31")` がないこと（2 区間目の `JL31`（C08）は、1 区間目が `JL31` のときだけ除外される）
- `("JL31", "JL31A")` があること
- 1 区間目が別便名なら `JL31`（C08）も 2 区間目に使えること（UT-CON-008 の `NH801+JL31`）

## UT-CON-008 出発地・到着地が複数の空港を持つ都市

- **ID**: UT-CON-008
- **観点**: 組み合わせ
- **実行手段**: pytest
- **理由**: -

### 概要

出発地が都市 `TYO`（`HND`・`NRT`）のとき、両方の空港から出る便が 1 区間目の候補になることを確認する。

### 前提条件

- `ready_store(rows=FX-CONN-BASE)`

### 入力

- `find_connections("TYO", "SYD", min=60, max=360, limit=50)`

### 期待結果

- `total_count=6`、`routes` が次の順であること

| first_leg | second_leg | connection_minutes | total_duration_minutes |
|---|---|---|---|
| JL31 | QF82 | 90 | 970 |
| JL32 | CX101 | 90 | 990 |
| JL31 | SQ221 | 60 | 1000 |
| NH801 | JL31A | 120 | 1020 |
| NH801 | JL31 | 60 | 1060 |
| JL31 | JL31A | 180 | 1080 |

- `NH801+QF82`（差 30 → 1470 分）と `NH801+SQ221`（差 0 → 1440 分）は max=360 を超えて含まれないこと
- `NH801` の `origin_airport` が `NRT`、`departure_time` が `11:00`、`NH801+JL31` の `arrival_day_offset` が 1（0 + floor((1020+60)/1440) = 0 + 1）であること

## UT-CON-009 1 区間目の到着日のずれが乗り継ぎに影響する（+1、P）

- **ID**: UT-CON-009
- **観点**: 日時・タイムゾーン
- **実行手段**: pytest
- **理由**: -

### 概要

1 区間目の `arrival_day_offset`（`1` と `P` = -1）が `route_day_offset` に加算されることを確認する。

### 前提条件

- (a) `ready_store(rows=FX-CONN-DAY1)`、(b) `ready_store(rows=FX-CONN-DAYP)`

### 入力

- (a)(b) `find_connections("HND", "SYD", min=60, max=1440, limit=10)`

### 期待結果

- (a): ルート 1 件。1 区間目は 23:00 発・05:00（+1）着（着 300 分）、2 区間目 C05 は 17:00（1020）発。`connection_minutes=720`（1020−300）、`total_duration_minutes=400+720+540=1660`、`arrival_day_offset = 1 + floor((300+720)/1440) + 1 = 2`、`departure_time=23:00`、`arrival_time=02:00`
- (b): ルート 1 件。1 区間目は 06:00 発・18:00（P = -1）着（着 1080 分）。`connection_minutes=(1020−1080) mod 1440 = 1380`、`total_duration_minutes=420+1380+540=2340`、`arrival_day_offset = -1 + floor((1080+1380)/1440) + 1 = 1`、`departure_time=06:00`、`arrival_time=02:00`

## UT-CON-010 並び順の優先順位（同じ合計所要時間）

- **ID**: UT-CON-010
- **観点**: 組み合わせ
- **実行手段**: pytest
- **理由**: -

### 概要

合計所要時間が同じルートが、乗り継ぎ時間 → 1 区間目の出発時刻 → キャリア → 便名の順で並ぶことを確認する（SQL-C01 の `ORDER BY`）。

### 前提条件

- `ready_store(rows=FX-CONN-TIE)`。手計算した全ルート（min=60、max=360）

| ルート | 乗り継ぎ時間 | 合計所要 | 1 区間目の出発 |
|---|---|---|---|
| NH40 + QF50 | 960−900 = 60 | 960 | 540 |
| BA31 + SQ221 | 1020−960 = 60 | 960 | 600 |
| JL31 + SQ221 | 60 | 960 | 600 |
| NH40 + SQ221 | 1020−900 = 120 | 1020 | 540 |

（`JL31+QF50`、`BA31+QF50` は差 0 で 1440 分になり max を超えるため除外）

### 入力

- `find_connections("HND", "SYD", min=60, max=360, limit=10)`

### 期待結果

- ルートの `(first_leg.flight_number, second_leg.flight_number)` が `[("NH40","QF50"), ("BA31","SQ221"), ("JL31","SQ221"), ("NH40","SQ221")]` の順であること
  - 合計 960 の 3 本が先、その中では 1 区間目の出発が早い `NH40`、次に同じ出発 10:00 でキャリアが `BA` < `JL`

## UT-CON-011 limit による件数制限と total_count

- **ID**: UT-CON-011
- **観点**: 境界値
- **実行手段**: pytest
- **理由**: -

### 概要

`limit` が返すルート数を制限し、`total_count` は制限前の総数であることを確認する。

### 前提条件

- `ready_store(rows=FX-CONN-BASE)`（min=60、max=360 で 4 ルート）

### 入力

- `limit` = 1 / 2 / 4 / 5 / 50

### 期待結果

| limit | routes の件数 | total_count | routes の先頭 |
|---|---|---|---|
| 1 | 1 | 4 | JL31+QF82 |
| 2 | 2 | 4 | JL31+QF82 |
| 4 | 4 | 4 | JL31+QF82 |
| 5 | 4 | 4 | JL31+QF82 |
| 50 | 4 | 4 | JL31+QF82 |

- `result_count()` が `routes` の件数（`total_count` ではない）であること

### 3-2. 入力検証と地点の解決

## UT-CON-020 min が max より大きい

- **ID**: UT-CON-020
- **観点**: 異常値
- **実行手段**: pytest
- **理由**: -

### 概要

`min_connection_minutes > max_connection_minutes` が `InvalidArgumentError`（MSG-E002）になり、境界の `min == max` は許されることを確認する。

### 前提条件

- `ready_store(rows=FX-CONN-BASE)`

### 入力

| min | max | 期待 |
|---|---|---|
| 100 | 90 | エラー |
| 61 | 60 | エラー（差 1） |
| 0 | 0 | エラーにならない |
| 90 | 90 | エラーにならない |
| 1440 | 1440 | エラーにならない |

### 期待結果

- エラーの場合、メッセージが `min_connection_minutes (100) must be less than or equal to max_connection_minutes (90).`（および `(61)` / `(60)`）と完全一致すること
- エラーにならない場合は `status=ok` の結果が返ること

## UT-CON-021 min > max の検証は地点の解決より先に行う

- **ID**: UT-CON-021
- **観点**: 条件分岐
- **実行手段**: pytest
- **理由**: -

### 概要

地点が未解決でも空でも、`min > max` なら `InvalidArgumentError`（MSG-E002）になることを確認する（設計 1-7: 最初の手順）。

### 前提条件

- `ready_store(rows=FX-CONN-BASE)`

### 入力

- `find_connections("存在しない地名", "SYD", 100, 90, 10)`、`find_connections("", "SYD", 100, 90, 10)`

### 期待結果

- どちらも `InvalidArgumentError`（`min_connection_minutes (100) must be less than or equal to max_connection_minutes (90).`）。`"origin" must not be empty.` ではないこと

## UT-CON-022 地点が見つからない・あいまい

- **ID**: UT-CON-022
- **観点**: 条件分岐
- **実行手段**: pytest
- **理由**: -

### 概要

出発地または到着地が未解決のとき、検索せずに `status` と `note` を返し、`routes=[]`・`total_count=0` であることを確認する。

### 前提条件

- `ready_store(rows=FX-CONN-BASE)`、`flight_time_mcp.services.connections.fetch_dicts` と `fetch_scalar` をモックにして呼び出しを記録

### 入力

| origin | destination |
|---|---|
| `存在しない地名` | `SYD` |
| `HND` | `存在しない地名` |
| `portland` | `SYD` |
| `portland` | `存在しない地名` |

### 期待結果

- `status` が順に `location_not_found`、`location_not_found`、`ambiguous_location`、`location_not_found`
- `note` が MSG-N004（未解決の側）、MSG-N004、MSG-N005（`portland`）、MSG-N005 + 半角空白 + MSG-N004
- いずれも `routes=[]`、`total_count=0`、`data_date=2023-01-05`
- `fetch_dicts` / `fetch_scalar` が（サービスのモジュール内で）呼ばれないこと

## UT-CON-023 出発地と到着地の空港が重なる

- **ID**: UT-CON-023
- **観点**: 異常値
- **実行手段**: pytest
- **理由**: -

### 概要

出発地と到着地が解決した空港の集合が重なる場合に `InvalidArgumentError`（MSG-E004）になり、重なる空港がコード順で示されることを確認する（設計 2-5 手順 2）。

### 前提条件

- `ready_store(rows=FX-CONN-BASE)`

### 入力

| origin | destination | 期待するメッセージの空港 |
|---|---|---|
| `TYO` | `HND` | `HND` |
| `HND` | `HND` | `HND` |
| `TYO` | `TYO` | `HND, NRT` |
| `NRT` | `TYO` | `NRT` |
| `TYO` | `東京` | `HND, NRT` |

### 期待結果

- すべて `InvalidArgumentError` で、メッセージが `Origin and destination resolve to overlapping airports (<空港>).` と完全一致すること
- 重ならない組み合わせ（`HND`→`NRT` など）ではこのエラーにならないこと

## UT-CON-024 未解決の地点が重複より優先される

- **ID**: UT-CON-024
- **観点**: 条件分岐
- **実行手段**: pytest
- **理由**: -

### 概要

片方が未解決なら、空港の重複の検証は行わず、`status` と `note` を返すことを確認する。

### 前提条件

- `ready_store(rows=FX-CONN-BASE)`

### 入力

- `find_connections("TYO", "存在しない地名", 60, 360, 10)`

### 期待結果

- 例外が発生せず、`status=location_not_found`、`routes=[]`

## UT-CON-025 空文字の入力

- **ID**: UT-CON-025
- **観点**: 異常値
- **実行手段**: pytest
- **理由**: -

### 概要

出発地・到着地が空のとき、項目名つきの `InvalidArgumentError` になることを確認する。

### 前提条件

- `ready_store(rows=FX-CONN-BASE)`

### 入力

- `find_connections("", "SYD", 60, 360, 10)`、`find_connections("HND", "  ", 60, 360, 10)`

### 期待結果

- メッセージが `"origin" must not be empty.`、`"destination" must not be empty.`

## UT-CON-026 データが未読み込み

- **ID**: UT-CON-026
- **観点**: 例外の発生
- **実行手段**: pytest
- **理由**: -

### 概要

ストアが `READY` でないとき、`DataNotReadyError` になることを確認する。

### 前提条件

- 何も読み込んでいない `DataStore`

### 入力

- `find_connections("HND", "SYD", 60, 360, 10)`

### 期待結果

- `DataNotReadyError` が発生すること（min > max のチェックは通過する値）

### 3-3. 除外される経路と note

## UT-CON-030 出発地へ戻る便・出発地の空港から出る便は経路に使わない

- **ID**: UT-CON-030
- **観点**: 条件分岐
- **実行手段**: pytest
- **理由**: -

### 概要

出発地の空港に戻る便（`HND→NRT`、出発地が `TYO` のとき）は 1 区間目に、出発地の空港から出る便（`NRT→SYD`）は 2 区間目に使われないことを確認する（SQL-C01 の `l1` / `l2` の条件）。出発地が `HND` だけなら同じ便が有効な乗り継ぎになる。

### 前提条件

- `ready_store(rows=FX-CONN-RETURN)`

### 入力

- (a) `find_connections("TYO", "SYD", 0, 1440, 10)`
- (b) `find_connections("HND", "SYD", 0, 1440, 10)`

### 期待結果

- (a): `routes=[]`、`total_count=0`、`note` が MSG-N002（`TYO`→`SYD` に直行便 `NH880` がある。MSG-N003 ではない）
- (b): ルート 1 件（`JL500` で `NRT` へ → `NH880` で `SYD` へ）。乗り継ぎ空港 `NRT`、乗り継ぎ時間 `(720−540) mod 1440 = 180`、合計所要 `60+180+570 = 810`、`arrival_day_offset = 0 + floor((540+180)/1440) + 0 = 0`。`note=""`（`HND`→`SYD` の直行便はない）

## UT-CON-031 note: 直行便がある（ルートあり）

- **ID**: UT-CON-031
- **観点**: 条件分岐
- **実行手段**: pytest
- **理由**: -

### 概要

直行便があるとき、ルートがあっても MSG-N002 だけが note になることを確認する（設計 1-7）。

### 前提条件

- `ready_store(rows=FX-CONN-NONSTOP)`

### 入力

- `find_connections("HND", "SYD", 60, 360, 10)`

### 期待結果

- `routes` が 4 件、`note` が `Nonstop flights exist for this route. Use search_flights to list them.` と完全一致すること

## UT-CON-032 note: 直行便がある（ルートなし）

- **ID**: UT-CON-032
- **観点**: 条件分岐
- **実行手段**: pytest
- **理由**: -

### 概要

直行便があってルートが 0 件のとき、MSG-N002（MSG-N003 ではない）になることを確認する。

### 前提条件

- `ready_store(rows=FX-CONN-NONSTOP-ONLY)`

### 入力

- `find_connections("HND", "SYD", 60, 360, 10)`

### 期待結果

- `routes=[]`、`total_count=0`、`note` が MSG-N002 の文言と完全一致すること

## UT-CON-033 note: 直行便がなく、ルートが 0 件

- **ID**: UT-CON-033
- **観点**: 条件分岐
- **実行手段**: pytest
- **理由**: -

### 概要

直行便もルートもないとき、`min`・`max` を埋め込んだ MSG-N003 になることを確認する。

### 前提条件

- `ready_store(rows=FX-CONN-BASE)`

### 入力

| origin | destination | min | max | 備考 |
|---|---|---|---|---|
| `HND` | `SYD` | 10 | 20 | 乗り継ぎ時間が 10〜20 分のルートがない |
| `HND` | `SYD` | 1 | 1 | 乗り継ぎ時間がちょうど 1 分のルートがない |
| `SYD` | `HND` | 60 | 360 | 逆方向は 1 区間目の便がない |

### 期待結果

- 各 `routes=[]`、`total_count=0`、`status=ok`
- `note` が `No connections found within <min>-<max> minutes. Try widening the connection window.`（`10-20`、`1-1`、`60-360`）と完全一致すること

## UT-CON-034 note: 直行便がなく、ルートがある

- **ID**: UT-CON-034
- **観点**: 条件分岐
- **実行手段**: pytest
- **理由**: -

### 概要

直行便がなくルートがあるとき、note が空文字であることを確認する（UT-CON-031 の「直行便あり」との対）。

### 前提条件

- `ready_store(rows=FX-CONN-BASE)`

### 入力

- `find_connections("HND", "SYD", 60, 360, 10)`

### 期待結果

- `note == ""`、`routes` が 4 件

## UT-CON-035 直行便は乗り継ぎ経路に使わない

- **ID**: UT-CON-035
- **観点**: 条件分岐
- **実行手段**: pytest
- **理由**: -

### 概要

出発地から到着地への直行便（1 区間目の到着空港が到着地の空港）が、乗り継ぎの区間として扱われないことを確認する。

### 前提条件

- `ready_store(rows=FX-CONN-NONSTOP)`（`HND→SYD` の直行便 `JL771` がある）

### 入力

- `find_connections("HND", "SYD", 0, 1440, 50)`

### 期待結果

- `routes` に `JL771` が 1 区間目としても 2 区間目としても現れないこと
- どのルートも `connection_airport` が `HND` でも `SYD` でもないこと（`SIN`・`HKG`・`DXB` のいずれか）

## UT-CON-036 経由便（stops ≥ 1）は経路に使わない

- **ID**: UT-CON-036
- **観点**: 条件分岐
- **実行手段**: pytest
- **理由**: -

### 概要

乗り継ぎの各区間は直行便（`stops=0`）だけを使い、経由便が候補にならないことを確認する。

### 前提条件

- FX-CONN-BASE の C01 を `STOPS=1`、`INTAPT=ANC` にし、他は同じ

### 入力

- `find_connections("HND", "SYD", 60, 360, 10)`

### 期待結果

- `JL31`（1 区間目）を使うルートが 1 件もなく、`JL32+CX101` だけが残ること（`total_count=1`）

## UT-CON-037 SQL 断片を含む地点名

- **ID**: UT-CON-037
- **観点**: インジェクション防止
- **実行手段**: pytest
- **理由**: -

### 概要

地点名に SQL の断片を入れても、検索が実行されず（未解決として）安全に処理されることを確認する。

### 前提条件

- `ready_store(rows=FX-CONN-BASE)`

### 入力

- `find_connections("HND'; DROP TABLE flights; --", "SYD", 60, 360, 10)`

### 期待結果

- `status=location_not_found`、`routes=[]`
- 続けて `find_connections("HND", "SYD", 60, 360, 10)` が UT-CON-001 と同じ 4 ルートを返すこと

## 4. 対象外・持ち越し

| 項目 | 扱い |
|---|---|
| ツールの入力スキーマ（`min`/`max` の範囲 0〜1440、`limit` の範囲 1〜50、既定値 60/360/10） | `server-tool-runtime.md` と結合テスト |
| 本物の OAG データでの乗り継ぎ（LON→SYD など）と性能（目標 3,000 ms） | 総合テスト（`-m aws`） |
| 3 区間以上の乗り継ぎ | 要件外（O-01 は 1 回乗り継ぎのみ） |
