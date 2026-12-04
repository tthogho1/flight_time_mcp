# 単体テスト仕様書: location-resolver（LocationResolver）

| 項目 | 内容 |
|---|---|
| 作成日 | 2026-12-02 |
| 入力資料 | `docs/specs/detailed-design.md` 0.3（1-5 search_locations、1-6 地点の照合（アクティビティ図）、2-5、4-4 SQL-LOC01〜03、5-1 定数、5-2 一致の種類、5-3 MSG-E001、9-1 同名の地点） |
| 対象 | `services/locations.py` の `LocationResolver`（`search_locations` / `resolve` / `_match`）、`_merge_and_sort`、`_to_candidate`、`models.MatchType.rank` |
| 実行手段 | すべて pytest（`tests/unit/test_locations.py`） |

## 1. テスト方針

- 照合は SQL（SQL-LOC01〜03）と Python（段階の制御・統合・並べ替え）の組み合わせで成り立つため、**実際の DuckDB（インメモリ）に FX-MASTER を読み込んで**確認する。DuckDB・`normalize_text` はモックしない。
- 設計 1-6 のアクティビティ図の分岐を 1 つずつ通す。
  1. 空文字 → エラー
  2. 英字 3 文字 → 都市コード → 空港コード → 名前へ
  3. 完全一致 → （手作業の別名があれば絞り込み）→ 統合・並べ替え
  4. 完全一致なし → 前方一致
  5. 前方一致なし → 部分一致（2 文字以上のみ）
  6. 統合（`(kind, code)` の重複除去、都市に属する空港の削除）と並べ替え
- 期待値は設計書の規則（FX-MASTER の内容から手計算できるもの）に基づく。
- `resolve()` の戻り値（`ok` / `location_not_found` / `ambiguous_location`、候補 10 件の上限）と `search_locations()` の戻り値（`limit`、常に `status=ok`）を分けて確認する。
- `_merge_and_sort` は非公開関数だが、`match` の順位による並べ替えは公開 API からは観測できない（1 回の照合で返る候補は同じ段階のものだけのため）。このためだけに直接呼び出して確認する。
- 外部通信はない。

## 2. テストデータ方針

### 2-1. FX-MASTER（`tests/fixtures/locations/`）

3 つの CSV を `tests/fixtures/make_fixtures.py` で生成する（UTF-8、BOM なし、ヘッダーあり）。**他の仕様書（data-store-and-loader、flight-service、connection-service）も同じデータを使う**。テストごとに `DataStore().loading_cursor()` へ `LocationMasterLoader().load(...)` で読み込み、`mark_ready` した新しいストア（`master_store` フィクスチャ）を使う。

**cities.csv（15 件）**

| city_code | country | name_en | name_ja | 備考 |
|---|---|---|---|---|
| TYO | JP | Tokyo | 東京 | 空港 HND・NRT |
| LON | GB | London | ロンドン | 空港 LHR・LGW |
| NYC | US | New York | ニューヨーク | 空港 JFK・EWR |
| HOU | US | Houston | ヒューストン | 空港 IAH・HOU（都市コードと空港コードが同じ） |
| PDX | US | Portland | ポートランド | 空港 PDX（オレゴン州） |
| PWM | US | Portland | ポートランド | 空港 PWM（メイン州） |
| SYD | AU | Sydney | シドニー | 空港 SYD（都市コードと空港コードが同じ） |
| DEL | IN | New Delhi | ニューデリー | 空港 DEL |
| YXU | CA | London | ロンドン | 空港 YXU（カナダのロンドン） |
| HNL | US | Honolulu | ホノルル | 空港 HNL |
| SIN | SG | Singapore | シンガポール | 空港 SIN |
| HKG | HK | Hong Kong | 香港 | 空港 HKG |
| DXB | AE | Dubai | ドバイ | 空港 DXB |
| OSA | JP | Osaka | 大阪 | 空港なし |
| ZZZ | ZZ | Zed Town | （空文字） | 空港なし（空港を持たない都市の確認用） |

**airports.csv（17 件）**

| airport_code | city_code | country | name_en | name_ja | departure_flight_count |
|---|---|---|---|---|---|
| HND | TYO | JP | Tokyo Haneda International Airport | 羽田空港 | 100 |
| NRT | TYO | JP | Narita International Airport | 成田国際空港 | 60 |
| LHR | LON | GB | London Heathrow Airport | ヒースロー空港 | 90 |
| LGW | LON | GB | London Gatwick Airport | ガトウィック空港 | 30 |
| JFK | NYC | US | John F Kennedy International Airport | ジョン・F・ケネディ国際空港 | 80 |
| EWR | NYC | US | Newark Liberty International Airport | ニューアーク・リバティー国際空港 | 50 |
| IAH | HOU | US | George Bush Intercontinental Airport | ジョージ・ブッシュ・インターコンチネンタル空港 | 70 |
| HOU | HOU | US | William P Hobby Airport | ウィリアム・P・ホビー空港 | 20 |
| PDX | PDX | US | Portland International Airport | ポートランド国際空港 | 25 |
| PWM | PWM | US | Portland International Jetport | ポートランド国際ジェットポート | 25 |
| SYD | SYD | AU | Sydney Kingsford Smith Airport | シドニー国際空港 | 40 |
| DEL | DEL | IN | Indira Gandhi International Airport | インディラ・ガンディー国際空港 | 35 |
| YXU | YXU | CA | London International Airport | ロンドン国際空港 | 5 |
| HNL | HNL | US | Daniel K Inouye International Airport | ダニエル・K・イノウエ国際空港 | 15 |
| SIN | SIN | SG | Singapore Changi Airport | チャンギ国際空港 | 45 |
| HKG | HKG | HK | Hong Kong International Airport | 香港国際空港 | 42 |
| DXB | DXB | AE | Dubai International Airport | ドバイ国際空港 | 38 |

都市の `departure_flight_count`（候補に出る値）は所属空港の合計: TYO 160、LON 120、NYC 130、HOU 90、PDX 25、PWM 25、SYD 40、DEL 35、YXU 5、HNL 15、SIN 45、HKG 42、DXB 38、OSA 0、ZZZ 0。都市の `airports` は `departure_flight_count` の降順・同数ならコード順（TYO: `HND, NRT`、NYC: `JFK, EWR`、HOU: `IAH, HOU`、LON: `LHR, LGW`）。

**aliases.csv（`alias_norm` は正規化済み。`alias` は `alias_norm` と同じ表記でよい）**

| kind | code | alias_norm（source） |
|---|---|---|
| city | TYO | tokyo（wikidata）、東京（wikidata）、東京都（wikidata） |
| airport | HND | 羽田（**manual**）、羽田空港（wikidata）、haneda（wikidata）、tokyo haneda international airport（ourairports） |
| airport | NRT | 成田（**manual**）、成田国際空港（wikidata）、narita（wikidata）、narita international airport（ourairports） |
| city | LON | london（wikidata）、ロンドン（**manual**） |
| city | YXU | london（wikidata）、ロンドン（wikidata） |
| airport | LHR | heathrow（wikidata）、ヒースロー（wikidata）、london heathrow airport（ourairports） |
| airport | LGW | gatwick（wikidata）、london gatwick airport（ourairports） |
| airport | YXU | london international airport（ourairports）、ロンドン国際空港（wikidata） |
| city | NYC | new york（wikidata）、ニューヨーク（wikidata） |
| airport | JFK | kennedy（wikidata）、john f kennedy international airport（ourairports） |
| airport | EWR | newark（wikidata）、newark liberty international airport（ourairports） |
| city | DEL | new delhi（wikidata）、ニューデリー（wikidata） |
| airport | DEL | indira gandhi international airport（ourairports） |
| city | HOU | houston（wikidata）、ヒューストン（wikidata） |
| airport | IAH | george bush intercontinental airport（ourairports） |
| airport | HOU | william p hobby airport（ourairports）、hobby（wikidata） |
| city | PDX | portland（wikidata）、ポートランド（wikidata） |
| city | PWM | portland（wikidata）、ポートランド（wikidata） |
| airport | PDX | portland international airport（ourairports） |
| airport | PWM | portland international jetport（ourairports） |
| city | SYD | sydney（wikidata）、シドニー（wikidata） |
| airport | SYD | sydney（wikidata）、sydney kingsford smith airport（ourairports） |
| city | SIN | singapore（wikidata）、シンガポール（wikidata） |
| airport | SIN | singapore changi airport（ourairports） |
| city | HKG | hong kong（wikidata）、香港（wikidata） |
| airport | HKG | hong kong international airport（ourairports） |
| city | DXB | dubai（wikidata）、ドバイ（wikidata） |
| airport | DXB | dubai international airport（ourairports） |
| city | HNL | honolulu（wikidata）、ホノルル（wikidata） |
| airport | HNL | daniel k inouye international airport（ourairports） |
| city | OSA | osaka（wikidata）、大阪（wikidata） |
| city | ZZZ | zed town（wikidata） |

設計上のポイント（データが表している状況）:

- `HOU`: 都市コードと空港コードが同じ（都市優先の確認）。`SYD`: 同上。
- `ロンドン`: LON（manual）と YXU（wikidata）の両方に完全一致する（手作業の別名の優先、設計 1-6）。`london`: LON と YXU の両方（どちらも wikidata）。
- `成田`・`narita`: 空港 NRT にだけ付き、都市 TYO の別名にはない（設計 1-9「Narita が都市別名に入らない」）。
- `portland`: 2 都市（PDX・PWM、同じ便数 25）。
- `ZZZ`: 空港を持たない都市。

### 2-2. FX-MASTER-SPRING（10 件の上限の確認用）

テスト内で `write_master` ヘルパーにより一時ディレクトリへ作る。`cities.csv` に `SP1`〜`SP9`・`SPA`・`SPB`・`SPC`（12 都市、`country=US`）、`airports.csv` はヘッダーのみ、`aliases.csv` に全都市の `springfield`（city、wikidata）。テストにより件数を変える（9・10・11・12 都市）。

### 2-3. その他

- 通常のテストは `master_store` フィクスチャ（FX-MASTER を読み込み済みの `DataStore`）と `LocationResolver(store)` を使う。DB はテストごとに新しく作る（冪等・順序非依存）。
- 状態が `LOADING` のストアは、`DataStore()` に何も読み込まずに作る。

## 3. テストケース一覧

### 3-1. コードとしての照合（英字 3 文字）

## UT-LOC-001 都市コードに一致する（大文字小文字・全角・前後の空白を問わない）

- **ID**: UT-LOC-001
- **観点**: 正常値
- **実行手段**: pytest
- **理由**: -

### 概要

英字 3 文字が `cities.city_code` に一致すれば、その都市が `match=code` の 1 候補として返ることを確認する（設計 1-6）。

### 前提条件

- `master_store`

### 入力

- `search_locations(q, limit=10)` を、`q` = `TYO` / `tyo` / `Tyo` / `ＴＹＯ` / ` tyo `（前後の空白）で呼ぶ

### 期待結果

- いずれも `status=ok`、候補が 1 件で次の値であること
  - `type=city`、`code=TYO`、`city_code=TYO`、`name_en=Tokyo`、`name_ja=東京`、`country=JP`
  - `airports=["HND", "NRT"]`、`departure_flight_count=160`、`match=code`

## UT-LOC-002 空港コードに一致する

- **ID**: UT-LOC-002
- **観点**: 正常値
- **実行手段**: pytest
- **理由**: -

### 概要

都市に一致せず、空港コードに一致する場合は、その空港が `match=code` で返ることを確認する。

### 前提条件

- `master_store`

### 入力

- `search_locations(q, 10)`: `nrt` / `HND` / `iah` / `Lhr`

### 期待結果

- それぞれ 1 件で `type=airport`、`code` が入力の大文字、`airports` が `[code]`、`match=code`
- `nrt` の場合: `city_code=TYO`、`name_en=Narita International Airport`、`name_ja=成田国際空港`、`departure_flight_count=60`、`country=JP`

## UT-LOC-003 コードが都市と空港の両方にあれば都市を優先する

- **ID**: UT-LOC-003
- **観点**: 条件分岐
- **実行手段**: pytest
- **理由**: -

### 概要

`HOU`（都市 HOU と空港 HOU）、`SYD`（都市 SYD と空港 SYD）で都市だけが返ることを確認する（設計 7-3「都市優先（`HOU`）」）。

### 前提条件

- `master_store`

### 入力

- `search_locations("hou", 10)`、`search_locations("SYD", 10)`

### 期待結果

- 候補は各 1 件で `type=city`、`match=code`
- `hou`: `airports=["IAH", "HOU"]`（便数の降順）、`departure_flight_count=90`
- `SYD`: `airports=["SYD"]`、`departure_flight_count=40`
- 空港 HOU・空港 SYD の候補は含まれないこと

## UT-LOC-004 空港を持たない都市

- **ID**: UT-LOC-004
- **観点**: 境界値
- **実行手段**: pytest
- **理由**: -

### 概要

空港が 1 つもない都市がコードで一致したとき、`airports=[]`・便数 0 で返ることを確認する（SQL-LOC01 の LEFT JOIN）。

### 前提条件

- `master_store`

### 入力

- `search_locations("zzz", 10)`、`resolve("ZZZ")`、`search_locations("osa", 10)`

### 期待結果

- `zzz`: 候補 1 件、`type=city`、`code=ZZZ`、`name_ja=None`（空文字が NULL になっている）、`airports=[]`、`departure_flight_count=0`、`match=code`
- `resolve("ZZZ")` は `status=ok`、`location.airports == []`
- `osa` も同様に `airports=[]`、`name_ja=大阪`

## UT-LOC-005 コードに一致しない英字 3 文字は名前として照合する

- **ID**: UT-LOC-005
- **観点**: 条件分岐
- **実行手段**: pytest
- **理由**: -

### 概要

英字 3 文字でも、都市コード・空港コードのどちらにもなければ名前の照合に進むことを確認する（設計 1-6 の「いいえ」の分岐）。

### 前提条件

- `master_store`

### 入力

| 入力 | 備考 |
|---|---|
| `new` | コードにない。前方一致で `new york` などに当たる |
| `abc` | コードにも名前にもない |

### 期待結果

- `new`: 候補が `NYC`（city）と `DEL`（city）の 2 件、どちらも `match=prefix`（UT-LOC-020 と同じ）
- `abc`: 候補が 0 件

## UT-LOC-006 コードの形式でない入力は名前として扱う

- **ID**: UT-LOC-006
- **観点**: 異常値
- **実行手段**: pytest
- **理由**: -

### 概要

英字 3 文字ちょうど（`^[a-z]{3}$`）でない入力にはコード照合を適用しないことを確認する。

### 前提条件

- `master_store`

### 入力

| 入力 | 理由 |
|---|---|
| `hn1` | 数字を含む（`HNL` に解決されない） |
| `tyoo` | 4 文字（`TYO` に解決されない） |
| `zq` | 2 文字（前方一致・部分一致のどちらにも当たらない） |
| `ＴＹＯ１` | 正規化後に `tyo1`（数字を含む。`TYO` に解決されない） |

### 期待結果

- いずれも候補が 0 件（`resolve` は `location_not_found`）であること

### 3-2. 名前としての照合（完全 → 前方 → 部分）

## UT-LOC-010 完全一致（大文字小文字・全角・空白の違いを吸収する）

- **ID**: UT-LOC-010
- **観点**: 正常値
- **実行手段**: pytest
- **理由**: -

### 概要

`alias_norm` との完全一致で 1 件に絞られ、`match=exact` になることを確認する。

### 前提条件

- `master_store`

### 入力

- `search_locations(q, 10)`: `tokyo` / `TOKYO` / `ＴＯＫＹＯ` / `  Tokyo  ` / `東京`

### 期待結果

- いずれも候補 1 件で `type=city`、`code=TYO`、`match=exact`、`airports=["HND", "NRT"]`

## UT-LOC-011 日本語の空港名・「成田」は空港 NRT に解決される

- **ID**: UT-LOC-011
- **観点**: 出力の正確性
- **実行手段**: pytest
- **理由**: -

### 概要

「羽田」「成田」が都市 TYO ではなく空港に解決されることを確認する（設計 1-9「成田が NRT になる」、7-3）。

### 前提条件

- `master_store`

### 入力

- `resolve("成田")`、`resolve("羽田")`、`resolve("narita")`、`resolve("ヒースロー")`、`resolve("hobby")`

### 期待結果

- すべて `status=ok`
- `成田` と `narita`: `type=airport`、`code=NRT`、`airports=["NRT"]`（`TYO` ではない）
- `羽田`: `code=HND`、`airports=["HND"]`
- `ヒースロー`: `code=LHR`、`hobby`: `code=HOU`（`airports=["HOU"]`。都市 HOU の候補は出ない）

## UT-LOC-012 完全一致が見つかれば前方・部分一致は試さない

- **ID**: UT-LOC-012
- **観点**: 条件分岐
- **実行手段**: pytest
- **理由**: -

### 概要

`tokyo` は完全一致（TYO）と前方一致（`tokyo haneda international airport` = HND）の両方に当たりうるが、完全一致の段階で打ち切られることを確認する。

### 前提条件

- `master_store`

### 入力

- `search_locations("tokyo", 10)`

### 期待結果

- 候補が `TYO`（city、`match=exact`）の 1 件だけであること（`HND` を含まない）

## UT-LOC-013 完全一致で手作業の別名があれば、それで当たった候補だけを残す

- **ID**: UT-LOC-013
- **観点**: 条件分岐
- **実行手段**: pytest
- **理由**: -

### 概要

「ロンドン」は LON（manual）と YXU（wikidata）に完全一致するが、手作業の別名で当たった LON だけを残すことを確認する（設計 1-6、9-1「同名の地点」、要件 4-0）。

### 前提条件

- `master_store`

### 入力

- `search_locations("ロンドン", 10)`、`resolve("ロンドン")`

### 期待結果

- 候補が `LON`（city、`match=exact`、`airports=["LHR", "LGW"]`）の 1 件だけで、`YXU` を含まないこと
- `resolve` は `status=ok`、`location.code == "LON"`

## UT-LOC-014 手作業の別名がなければ、完全一致の候補はすべて残る

- **ID**: UT-LOC-014
- **観点**: 条件分岐
- **実行手段**: pytest
- **理由**: -

### 概要

`london` は LON・YXU のどちらも手作業でない別名で当たるため、絞り込まれず 2 件とも返ることを確認する。

### 前提条件

- `master_store`

### 入力

- `resolve("london")`、`search_locations("London", 10)`

### 期待結果

- `resolve`: `status=ambiguous_location`、`location.code is None`、`location.candidates` が `[LON, YXU]`（`departure_flight_count` 120、5 の降順）で、どちらも `match=exact`
- `search_locations`: `status=ok`、候補は同じ 2 件

## UT-LOC-015 手作業の別名で絞るのは完全一致の段階だけ

- **ID**: UT-LOC-015
- **観点**: 条件分岐
- **実行手段**: pytest
- **理由**: -

### 概要

前方一致・部分一致では手作業の別名があっても絞り込まないことを確認する（設計 1-6「前方一致・部分一致では絞らない」）。

### 前提条件

- `master_store`

### 入力

- `resolve("ロンド")`（`ロンドン`（LON、manual）と `ロンドン`（YXU）・`ロンドン国際空港`（YXU 空港）に前方一致）

### 期待結果

- `status=ambiguous_location`、`candidates` が `[LON, YXU]`（city、`match=prefix`）の 2 件であること（LON だけに絞られない。YXU 空港は都市 YXU に統合される）

## UT-LOC-016 手作業の別名が複数の候補にある場合は、それらがすべて残る

- **ID**: UT-LOC-016
- **観点**: 組み合わせ
- **実行手段**: pytest
- **理由**: -

### 概要

完全一致で手作業の別名が複数の候補にあるとき、手作業の候補どうしは絞り込まれず、手作業でない候補だけが外れることを確認する。

### 前提条件

- `write_master` で一時ディレクトリに 3 都市 `AA1`・`AA2`・`AA3`（空港なし、`country=US`）を作る。`aliases.csv`: `springfield` を `AA1`（manual）、`AA2`（manual）、`AA3`（wikidata）に付ける

### 入力

- `resolve("springfield")`

### 期待結果

- `status=ambiguous_location`、`candidates` が `AA1`・`AA2` の 2 件（コード順）で、`AA3` を含まないこと

## UT-LOC-017 空港と都市への統合（同じ名前が都市と空港に付いている）

- **ID**: UT-LOC-017
- **観点**: 条件分岐
- **実行手段**: pytest
- **理由**: -

### 概要

`sydney` が都市 SYD と空港 SYD の両方の別名であるとき、都市に属する空港の候補が削除され都市 1 件になることを確認する（設計 1-6 のマージ）。

### 前提条件

- `master_store`

### 入力

- `resolve("sydney")`

### 期待結果

- `status=ok`、`location.type=city`、`location.code=SYD`、`airports=["SYD"]`

## UT-LOC-020 前方一致（都市に統合され、便数の降順に並ぶ）

- **ID**: UT-LOC-020
- **観点**: 正常値
- **実行手段**: pytest
- **理由**: -

### 概要

`new` が `new york`（NYC）・`newark`（空港 EWR、NYC に統合）・`new delhi`（DEL）に前方一致し、EWR が NYC に統合されて 2 件になることを確認する（設計 1-6 の例「`search_locations("new")` は NYC だけでなく DEL も返す」）。

### 前提条件

- `master_store`

### 入力

- `search_locations("new", 10)`

### 期待結果

- 候補が `[NYC, DEL]` の順で 2 件、どちらも `type=city`、`match=prefix`
- `NYC` の `departure_flight_count=130`、`airports=["JFK", "EWR"]`、`DEL` は 35
- 空港 EWR の候補が含まれないこと

## UT-LOC-021 前方一致: 都市名と空港名の両方に当たっても都市 1 件にまとまる

- **ID**: UT-LOC-021
- **観点**: 条件分岐
- **実行手段**: pytest
- **理由**: -

### 概要

`toky` が `tokyo`（TYO）と `tokyo haneda international airport`（HND）に前方一致しても、HND が TYO に統合されることを確認する。

### 前提条件

- `master_store`

### 入力

- `resolve("toky")`

### 期待結果

- `status=ok`、`location.code=TYO`、`type=city`

## UT-LOC-022 前方一致: 都市が候補にない空港は統合されず残る

- **ID**: UT-LOC-022
- **観点**: 条件分岐
- **実行手段**: pytest
- **理由**: -

### 概要

`heath` が空港 LHR の別名 `heathrow` だけに前方一致する場合、都市 LON は候補にないため空港 LHR が残ることを確認する。

### 前提条件

- `master_store`

### 入力

- `resolve("heath")`、`resolve("k")`（`kennedy` に前方一致。1 文字でも前方一致は有効）

### 期待結果

- `heath`: `status=ok`、`type=airport`、`code=LHR`、`airports=["LHR"]`
- `k`: `status=ok`、`type=airport`、`code=JFK`、`match=prefix`

## UT-LOC-023 前方一致: 日本語

- **ID**: UT-LOC-023
- **観点**: 文字コード・特殊文字
- **実行手段**: pytest
- **理由**: -

### 概要

日本語の 1 文字の前方一致が有効で、同じ都市の複数の別名に当たっても重複が除かれることを確認する（部分一致のみ 2 文字以上、設計 1-6）。

### 前提条件

- `master_store`

### 入力

- `resolve("東")`

### 期待結果

- `東京` と `東京都`（どちらも TYO の別名）に前方一致し、重複が除かれて `status=ok`、`code=TYO`、`match=prefix`

## UT-LOC-024 前方一致で見つかれば部分一致は試さない

- **ID**: UT-LOC-024
- **観点**: 条件分岐
- **実行手段**: pytest
- **理由**: -

### 概要

`ne` は前方一致（`new york`、`newark`、`new delhi`）に当たる。部分一致なら `sydney`・`kennedy` にも当たるが、前方一致の段階で打ち切られることを確認する。

### 前提条件

- `master_store`

### 入力

- `search_locations("ne", 10)`

### 期待結果

- 候補が `[NYC, DEL]` の 2 件で、`SYD` を含まないこと（`match` はどちらも `prefix`）

## UT-LOC-030 部分一致（2 文字以上）

- **ID**: UT-LOC-030
- **観点**: 境界値
- **実行手段**: pytest
- **理由**: -

### 概要

前方一致でも見つからなければ部分一致を行い、2 文字以上なら有効であることを確認する。

### 前提条件

- `master_store`

### 入力

| 入力 | 期待する候補 |
|---|---|
| `york` | `NYC`（city、`match=partial`）の 1 件 |
| `ew`（2 文字、境界値） | `[NYC, DEL]`（EWR は NYC に統合） |
| `yo`（2 文字） | `[TYO, NYC]`（`tokyo` と `new york` に当たる。TYO の便数 160 > NYC の 130） |

### 期待結果

- 上表のとおり（すべて `match=partial`）

## UT-LOC-031 部分一致: 都市が候補にない空港は統合されず残る

- **ID**: UT-LOC-031
- **観点**: 条件分岐
- **実行手段**: pytest
- **理由**: -

### 概要

`kingsford` が空港 SYD の別名 `sydney kingsford smith airport` だけに当たるとき、都市 SYD は候補にないため空港として返ることを確認する。

### 前提条件

- `master_store`

### 入力

- `resolve("kingsford")`

### 期待結果

- `status=ok`、`type=airport`、`code=SYD`、`city_code=SYD`、`airports=["SYD"]`

## UT-LOC-032 部分一致は 1 文字では行わない

- **ID**: UT-LOC-032
- **観点**: 境界値
- **実行手段**: pytest
- **理由**: -

### 概要

1 文字では部分一致を行わないため、前方一致で見つからない 1 文字は「該当なし」になることを確認する（設計 1-6「大量に当たるのを防ぐ」）。

### 前提条件

- `master_store`

### 入力

| 入力 | 備考 |
|---|---|
| `y` | `tokyo` `sydney` などに含まれるが、先頭が `y` の別名はない |
| `京` | `東京` などに含まれるが、先頭が `京` の別名はない |
| `-`、`.` | 記号 1 文字 |

### 期待結果

- いずれも `resolve` が `status=location_not_found`、`search_locations` が候補 0 件であること

## UT-LOC-033 該当なし・特殊な入力

- **ID**: UT-LOC-033
- **観点**: 文字コード・特殊文字
- **実行手段**: pytest
- **理由**: -

### 概要

どの別名にも当たらない入力が、例外にならず「該当なし」になることを確認する。

### 前提条件

- `master_store`

### 入力

| 入力 |
|---|
| `xyz123` |
| `'a' * 1000`（長い文字列） |
| `✈🛫`（絵文字） |
| `<script>alert(1)</script>` |
| `tokyo​`（末尾にゼロ幅スペース。空白として除去されず、`tokyo` と一致しない） |

### 期待結果

- `resolve` が `status=location_not_found`、`search_locations` が候補 0 件で、例外が発生しないこと

## UT-LOC-034 SQL・LIKE の特殊文字はリテラルとして扱われる

- **ID**: UT-LOC-034
- **観点**: インジェクション防止
- **実行手段**: pytest
- **理由**: -

### 概要

SQL 断片やワイルドカード文字（`%`、`_`）が SQL・パターンとして解釈されず、そのままの文字列として照合されることを確認する（設計 3-4 禁止事項 1。前方・部分一致は `starts_with` / `contains` を使う）。

### 前提条件

- `master_store`

### 入力

| 入力 | 備考 |
|---|---|
| `tokyo'; DROP TABLE airports; --` | SQL インジェクション |
| `' OR '1'='1` | 同上 |
| `%%`、`__` | LIKE のワイルドカード（全件に当たってはならない） |
| `to_yo`、`t%o` | ワイルドカードを含み、`tokyo` に当たってはならない |

### 期待結果

- いずれも候補 0 件（`location_not_found`）であること
- 実行後に `SELECT count(*) FROM airports` が 17、`location_aliases` が読み込み時の件数のままであること

### 3-3. 並べ替え・統合・候補の項目

## UT-LOC-040 並べ替え: 便数の降順 → コード順

- **ID**: UT-LOC-040
- **観点**: 組み合わせ
- **実行手段**: pytest
- **理由**: -

### 概要

同じ段階の候補が、出発便数の降順、同数ならコード順に並ぶことを確認する（設計 1-6）。

### 前提条件

- `master_store`

### 入力

- `search_locations("london", 10)`（LON 120、YXU 5）
- `search_locations("portland", 10)`（PDX 25、PWM 25）

### 期待結果

- `london`: `[LON, YXU]`
- `portland`: `[PDX, PWM]`（同数のためコードの昇順）。`type` はどちらも `city`（空港 PDX・PWM は統合される）、`match=exact`

## UT-LOC-041 都市の便数と空港の並び

- **ID**: UT-LOC-041
- **観点**: 出力の正確性
- **実行手段**: pytest
- **理由**: -

### 概要

都市の `departure_flight_count` が所属空港の合計で、`airports` が便数の降順・同数ならコード順に並ぶことを確認する（SQL-LOC01）。

### 前提条件

- `master_store`

### 入力

- `search_locations(q, 10)`: `TYO` / `NYC` / `hou` / `LON`

### 期待結果

| q | airports | departure_flight_count |
|---|---|---|
| TYO | `["HND", "NRT"]` | 160 |
| NYC | `["JFK", "EWR"]` | 130 |
| hou | `["IAH", "HOU"]` | 90 |
| LON | `["LHR", "LGW"]` | 120 |

## UT-LOC-042 _merge_and_sort: match の順位による並べ替え

- **ID**: UT-LOC-042
- **観点**: 組み合わせ
- **実行手段**: pytest
- **理由**: -

### 概要

`match` の順位（`code` < `exact` < `prefix` < `partial`）が便数より優先されることを確認する（設計 5-2 一致の種類。公開 API では 1 回に 1 段階の候補しか返らないため、`_merge_and_sort` を直接呼ぶ）。

### 前提条件

- `LocationCandidate` を 4 件作る。`type=airport`、`city_code` は互いに異なる値、`departure_flight_count` と `match` は次のとおり

| code | departure_flight_count | match |
|---|---|---|
| AAA | 1 | partial |
| BBB | 500 | prefix |
| CCC | 10 | exact |
| DDD | 5 | code |

### 入力

- `_merge_and_sort(candidates)`（入力順は AAA, BBB, CCC, DDD）

### 期待結果

- 戻り値の `code` が `["DDD", "CCC", "BBB", "AAA"]` の順であること
- `MatchType.CODE.rank` ～ `PARTIAL.rank` が 1、2、3、4 であること

## UT-LOC-043 _merge_and_sort: 重複の除去と空港の統合

- **ID**: UT-LOC-043
- **観点**: 条件分岐
- **実行手段**: pytest
- **理由**: -

### 概要

`(type, code)` が同じ候補が 1 つになること、都市候補に属する空港候補が除かれ、属さない空港候補は残ることを確認する。

### 前提条件

- `LocationCandidate` を作る（`match=exact`）

| type | code | city_code | 備考 |
|---|---|---|---|
| city | TYO | TYO | |
| airport | HND | TYO | 都市 TYO が候補にあるため削除される |
| airport | HND | TYO | 上の重複（そもそも 1 件になる） |
| airport | LHR | LON | 都市 LON が候補にないため残る |
| city | HOU | HOU | |
| airport | HOU | HOU | 同じコードでも種別が違う。都市 HOU が候補にあるため削除される |

### 入力

- `_merge_and_sort(candidates)`

### 期待結果

- 戻り値が `(type, code)` の集合として `{("city","TYO"), ("airport","LHR"), ("city","HOU")}` であること
- 同じ `(type, code)` が 2 回現れないこと
- 空のリストを渡すと `[]` が返ること

## UT-LOC-044 候補の項目の対応

- **ID**: UT-LOC-044
- **観点**: 出力の正確性
- **実行手段**: pytest
- **理由**: -

### 概要

DB の行から `LocationCandidate` の各項目が正しく作られることを確認する（`name_ja` の NULL を含む）。

### 前提条件

- `master_store`

### 入力

- `search_locations("zed town", 10)`（`name_ja` が NULL の都市 ZZZ）、`search_locations("jfk", 10)`

### 期待結果

- ZZZ: `type=city`、`code=ZZZ`、`city_code=ZZZ`、`name_en=Zed Town`、`name_ja=None`、`country=ZZ`、`airports=[]`、`departure_flight_count=0`、`match=exact`
- JFK: `type=airport`、`code=JFK`、`city_code=NYC`、`name_en=John F Kennedy International Airport`、`name_ja=ジョン・F・ケネディ国際空港`、`country=US`、`airports=["JFK"]`、`departure_flight_count=80`、`match=code`

### 3-4. search_locations

## UT-LOC-050 結果の構造（status と data_date）

- **ID**: UT-LOC-050
- **観点**: 出力の正確性
- **実行手段**: pytest
- **理由**: -

### 概要

`search_locations` が `SearchLocationsResult` を `status=ok` で返し、`data_date` にストアの日付が入ることを確認する（設計 1-5）。

### 前提条件

- `master_store`（`mark_ready` の `data_date` は `2023-01-05`）

### 入力

- `search_locations("tokyo", 10)`、`search_locations("存在しない地名", 10)`

### 期待結果

- 両方とも `status == ResultStatus.OK`、`data_date == date(2023, 1, 5)`、`note == ""`
- 1 つ目は候補 1 件、2 つ目は候補 0 件（該当なしはエラーにしない、設計 3-2）
- `result_count()` が候補の件数と一致すること

## UT-LOC-051 limit による切り詰め

- **ID**: UT-LOC-051
- **観点**: 境界値
- **実行手段**: pytest
- **理由**: -

### 概要

`limit` が並べ替え後の先頭からの件数になることを確認する。

### 前提条件

- `master_store`。`london`（2 件: LON、YXU）で照合する

### 入力

- `search_locations("london", limit)`: `limit` = 1 / 2 / 3 / 50

### 期待結果

- 候補数が順に 1 / 2 / 2 / 2 で、1 件のときは `LON`（先頭）であること

## UT-LOC-052 空文字・空白だけのクエリ

- **ID**: UT-LOC-052
- **観点**: 異常値
- **実行手段**: pytest
- **理由**: -

### 概要

正規化後に空になる入力が `InvalidArgumentError`（MSG-E001）になることを確認する（設計 1-5、5-3）。

### 前提条件

- `master_store`

### 入力

- `search_locations(q, 10)`: `""` / `" "` / `"　"` / `"\t\n"`

### 期待結果

- いずれも `InvalidArgumentError` が発生し、メッセージが `"query" must not be empty.` と完全一致すること

## UT-LOC-053 データが未読み込み

- **ID**: UT-LOC-053
- **観点**: 例外の発生
- **実行手段**: pytest
- **理由**: -

### 概要

ストアが `READY` でない場合に、検索せず `DataNotReadyError` になることを確認する。

### 前提条件

- 何も読み込んでいない（`LOADING` の）`DataStore`

### 入力

- `search_locations("tokyo", 10)`、`resolve("tokyo")`

### 期待結果

- どちらも `DataNotReadyError` が発生すること

## UT-LOC-054 search_locations と resolve は同じ照合を使う

- **ID**: UT-LOC-054
- **観点**: 組み合わせ
- **実行手段**: pytest
- **理由**: -

### 概要

両者が共通の `_match` を使うこと（設計 1-6）を、同じ入力で同じ候補が得られることで確認する。

### 前提条件

- `master_store`

### 入力

- `tokyo` / `london` / `ロンドン` / `new` / `abc` / `hou` を両方に渡す

### 期待結果

- `search_locations(q, 50).candidates` が、`resolve(q)` の結果から導かれる候補（ok なら 1 件、ambiguous なら `location.candidates`、not_found なら空）と等しいこと

### 3-5. resolve

## UT-LOC-060 解決できた場合（ok）

- **ID**: UT-LOC-060
- **観点**: 正常値
- **実行手段**: pytest
- **理由**: -

### 概要

候補が 1 件なら `status=ok` で、候補の項目が `ResolvedLocation` に入ることを確認する。

### 前提条件

- `master_store`

### 入力

- `resolve("tokyo")`、`resolve("HND")`

### 期待結果

- `tokyo`: `status=ok`、`location` が `input="tokyo"`、`type=city`、`code=TYO`、`name_en=Tokyo`、`name_ja=東京`、`airports=["HND","NRT"]`、`candidates=[]`
- `HND`: `type=airport`、`code=HND`、`name_en=Tokyo Haneda International Airport`、`name_ja=羽田空港`、`airports=["HND"]`、`candidates=[]`

## UT-LOC-061 入力文字列は加工せずに `input` に残す

- **ID**: UT-LOC-061
- **観点**: 出力の正確性
- **実行手段**: pytest
- **理由**: -

### 概要

照合は正規化後の文字列で行うが、結果の `input` は元の入力のままであることを確認する（note に元の文字列を出すため）。

### 前提条件

- `master_store`

### 入力

- `resolve("  ＴＯＫＹＯ ")`、`resolve("  存在しない  ")`

### 期待結果

- 1 つ目: `status=ok`、`location.input == "  ＴＯＫＹＯ "`（前後の空白・全角のまま）
- 2 つ目: `status=location_not_found`、`location.input == "  存在しない  "`

## UT-LOC-062 該当なし（location_not_found）

- **ID**: UT-LOC-062
- **観点**: 条件分岐
- **実行手段**: pytest
- **理由**: -

### 概要

候補が 0 件なら `location_not_found` になり、`ResolvedLocation` は `input` 以外が空であることを確認する。

### 前提条件

- `master_store`

### 入力

- `resolve("存在しない地名")`

### 期待結果

- `status=location_not_found`
- `location` が `input="存在しない地名"`、`type=None`、`code=None`、`name_en=None`、`name_ja=None`、`airports=[]`、`candidates=[]`

## UT-LOC-063 あいまい（ambiguous_location）

- **ID**: UT-LOC-063
- **観点**: 条件分岐
- **実行手段**: pytest
- **理由**: -

### 概要

候補が 2 件以上なら `ambiguous_location` になり、`candidates` に候補が入り、確定した値（`code` など）は空であることを確認する。

### 前提条件

- `master_store`

### 入力

- `resolve("portland")`

### 期待結果

- `status=ambiguous_location`
- `location.input == "portland"`、`location.code is None`、`location.type is None`、`location.airports == []`
- `location.candidates` が `[PDX, PWM]` の 2 件で、各候補が `type=city`、`match=exact`、`name_en=Portland` であること

## UT-LOC-064 あいまいなときの候補は最大 10 件

- **ID**: UT-LOC-064
- **観点**: 境界値
- **実行手段**: pytest
- **理由**: -

### 概要

`ambiguous_location` の `candidates` が上位 10 件に制限され、`search_locations` はこの制限を受けないことを確認する（設計 1-6、5-1 定数「あいまいなときに返す候補数 10」）。

### 前提条件

- FX-MASTER-SPRING（都市数 N を 9 / 10 / 11 / 12 にしてケースを分ける）

### 入力

- `resolve("springfield")` と `search_locations("springfield", 50)`

### 期待結果

| N | resolve の candidates 数 | search_locations(limit=50) の件数 |
|---|---|---|
| 9 | 9 | 9 |
| 10 | 10 | 10 |
| 11 | 10（先頭 10 件: `SP1`〜`SP9`、`SPA`） | 11 |
| 12 | 10 | 12 |

- すべて `resolve` は `status=ambiguous_location`。`search_locations("springfield", 11)` は N=12 のとき 11 件

## UT-LOC-065 resolve の field 名が MSG-E001 に入る

- **ID**: UT-LOC-065
- **観点**: エラー出力
- **実行手段**: pytest
- **理由**: -

### 概要

空文字の入力が、呼び出し側から渡された項目名つきの `InvalidArgumentError` になることを確認する（設計 5-3 MSG-E001 `"{field}" must not be empty.`）。

### 前提条件

- `master_store`

### 入力

- `resolve("", "origin")`、`resolve("  ", "destination")`、`resolve("")`（`field` 省略）

### 期待結果

- メッセージがそれぞれ `"origin" must not be empty.`、`"destination" must not be empty.`、`"location" must not be empty.` と完全一致すること

## UT-LOC-066 定数

- **ID**: UT-LOC-066
- **観点**: 正常値
- **実行手段**: pytest
- **理由**: -

### 概要

設計 5-1 の定数値を確認する。

### 前提条件

- なし

### 入力

- `AMBIGUOUS_CANDIDATE_LIMIT`、`PARTIAL_MATCH_MIN_LENGTH`

### 期待結果

- それぞれ 10、2 であること

## 4. 対象外・持ち越し

| 項目 | 扱い |
|---|---|
| 本物の地点マスタでの照合（「東京」「羽田」「成田」「ロンドン」「ジャカルタ」など） | 総合テスト（要件の利用シーン）で確認する |
| 地点マスタを作る側の別名生成（`narita` が都市 TYO に入らないこと） | `locations-builder.md`（UT-BLD-*） |
| 複数スレッドからの同時照合 | `data-store-and-loader.md`（UT-STORE-012）でカーソルの分離を確認済み |
| 照合の性能（目標 1,000 ms） | 総合テストの性能確認 |
