# 単体テスト仕様書: locations-builder（地点マスタ作成 B-01）

| 項目 | 内容 |
|---|---|
| 作成日 | 2026-12-02 |
| 更新日 | 2026-12-13（OAG の場所の必須化（既定値の廃止）に伴い、UT-REP-013 を更新（a の期待値をダミー URI に、l・m を追加）。OAG の S3 取得を DuckDB httpfs による直接読み込みに変更したことに伴い、UT-ORC-002 を「Python 側で一時ディレクトリを作らない」確認に変更。`print_report` の表示を英語にしたことに伴い、UT-REP-014 の期待する文言を変更。開発時だけ DuckDB 拡張を自動インストールする `install_extensions`（`--install-extensions` / `--no-install-extensions` / `DUCKDB_INSTALL_EXTENSIONS`）に伴い、UT-REP-013 を拡張し UT-ORC-003 を追加） |
| 入力資料 | `docs/specs/detailed-design.md` 0.3（1-9 地点マスタ作成（アクティビティ図・行政区画名の判定表）、2-3 地点マスタ作成のクラス・関数（`extract_oag_codes`）、2-4 共通化、5-1 環境変数 `DUCKDB_INSTALL_EXTENSIONS`、6-2 Amazon S3（拡張の入手）、6-5 OurAirports、6-6 Wikidata、9-1 地点マスタの都市名・書き出し） |
| 対象 | `scripts/locations_builder/merge.py`（`build_master`・`read_manual_aliases`・`write_master`）、`http.py`（`with_retry`・`_retry_after_seconds`・`new_client`）、`ourairports.py`（`parse_ourairports`・`fetch_ourairports`）、`wikidata.py`（`parse_bindings`・`choose_items`・`fetch_wikidata`）、`oag_codes.py`（`extract_oag_codes(uri, region, *, install_extensions=False)`）、`scripts/build_locations.py`（`main`・`_env_flag`・`replace_master_files`・`print_report`） |
| 実行手段 | すべて pytest（`tests/unit/test_locations_builder_*.py`。`scripts/` を `sys.path` に加える設定を `conftest.py` に置く） |

## 1. テスト方針

- B-01 は開発者が手元で実行するスクリプトで、サーバーのイメージには含まれない（設計 2-3）。出力（地点マスタ CSV）の品質がサーバーの検索結果を左右するため、**マスタ組み立てのロジック（`build_master`）を最も重点的に**確認する。
- **外部ネットワーク（S3・OurAirports・Wikidata）には接続しない**。
  - 組み立て（`build_master`）は、`OagAirport` / `OurAirport` / `WikidataAirport` / `ManualAlias` のデータクラスをテスト内で直接作って渡す（HTTP・ファイルは使わない）。
  - HTTP 取得（`with_retry`・`fetch_ourairports`・`fetch_wikidata`）は、`httpx.MockTransport` を持つクライアントに差し替え（`new_client` をパッチ）、`time.sleep` もパッチして待たない。
  - OAG の取得（`extract_oag_codes`）は、ローカルの小さな Parquet（`oag-loader.md` の作り方）を使う。ローカルパスなので S3 の設定（`OagLoader.prepare_source` の S3 分岐）は通らない。`install_extensions` が `OagLoader` にキーワードで渡ることは、`OagLoader` をモックに差し替えて確認する（拡張の実際のインストールは `oag-loader.md` の範囲）。
- `main` の `install_extensions` の既定値（環境変数 `DUCKDB_INSTALL_EXTENSIONS`・コマンドライン引数の優先）は、`monkeypatch` で環境変数を設定・削除し、`sys.argv` を差し替えて確認する。実行環境の環境変数に依存しないよう、各ケースの冒頭で `DUCKDB_INSTALL_EXTENSIONS` を削除する（冪等性）。
- 期待値は設計 1-9 の規則（名前の優先順位、行政区画名の判定、`municipality` の扱い、別名の生成）から手計算する。
- 検証する観点は、設計書の「例」に挙がっている既知の事例（成田、ジャカルタ、エリー郡、バンコク）を再現するデータで確認する。
- 都市名が `municipality`（OurAirports）から決まる場合、その名前も都市の別名になる。`municipality` 由来の**別名の追加ルール**（全空港で一致したときだけ）を確認するケースでは、Wikidata の就航都市名を与えて都市名と切り離す。
- ファイルの置き換え（`replace_master_files`）は、`tmp_path` 上で実際にファイル操作を行い、`Path.replace` の失敗を `monkeypatch` で再現する。

## 2. テストデータ方針

### 2-1. データクラスのヘルパー（テスト内）

| ヘルパー | 作るもの |
|---|---|
| `oag(code, city, country, count)` | `OagAirport(airport_code=code, city_code=city, country=country, departure_flight_count=count)` |
| `oa(iata, name, municipality, country="XX", type="large_airport")` | `OurAirport(iata, name, municipality, country, type)` |
| `wd(iata, qid="Q1", label_ja=None, label_en=None, city_ja=None, city_en=None, dissolved=False, alt_ja=(), alt_en=())` | `WikidataAirport(...)` |
| `man(kind, code, alias, lang="en", primary=False)` | `ManualAlias(kind, code, alias, lang, primary)` |

- `build_master(oag_dict, ourairports_dict, wikidata_dict, manual_list)` の戻り値 `MasterData` の `airports`・`cities`・`aliases`（辞書のリスト）と、集計用リスト（`airports_without_ja` など）を確認する。
- 国コードは 2 文字、空港・都市コードは英字 3 文字。実在の空港名を使うが、個人情報は含まない。

### 2-2. HTTP のスタブ

- `fake_response(status, headers=None)`: `httpx.Response(status, headers=headers, request=httpx.Request("GET", "https://example.test"))`。
- `sleeps`: `time.sleep` のパッチが引数を記録するリスト。
- `new_client` のパッチ: `httpx.Client(transport=httpx.MockTransport(handler))` を返す関数（引数の `timeout_seconds` を記録する）。

## 3. テストケース一覧

### 3-1. build_master: 空港の行と名前

## UT-BLD-001 1 空港・1 都市の基本の組み立て

- **ID**: UT-BLD-001
- **観点**: 正常値
- **実行手段**: pytest
- **理由**: -

### 概要

空港・都市・別名の行が、設計 1-9 の規則どおりに作られることを確認する。

### 前提条件

- `oag = {"HND": oag("HND", "TYO", "JP", 100)}`
- `ourairports = {"HND": oa("HND", "Tokyo Haneda International Airport", "Tokyo", "JP")}`
- `wikidata = {"HND": wd("HND", label_ja="羽田空港", label_en="Haneda Airport", city_ja="東京", city_en="Tokyo", alt_ja=("東京国際空港",), alt_en=("Tokyo International Airport",))}`
- `manual = []`

### 入力

- `build_master(oag, ourairports, wikidata, [])`

### 期待結果

- `airports` が 1 行で `{airport_code: HND, city_code: TYO, country: JP, name_en: "Tokyo Haneda International Airport", name_ja: "羽田空港", departure_flight_count: 100}`
- `cities` が 1 行で `{city_code: TYO, country: JP, name_en: "Tokyo", name_ja: "東京"}`
- `aliases` が次の 7 行（`(kind, code, alias_norm, source)`）で、`(kind, code, alias_norm)` の昇順に並ぶこと
  - `(airport, HND, "haneda airport", wikidata)`、`(airport, HND, "tokyo haneda international airport", ourairports)`、`(airport, HND, "tokyo international airport", wikidata)`、`(airport, HND, "東京国際空港", wikidata)`、`(airport, HND, "羽田空港", wikidata)`
  - `(city, TYO, "tokyo", wikidata)`、`(city, TYO, "東京", wikidata)`
- 集計用リストがすべて空であること
- 各行の `alias` が元の表記（`Tokyo International Airport` など）、`alias_norm` が `normalize_text` の結果であること

## UT-BLD-002 空港名の優先順位

- **ID**: UT-BLD-002
- **観点**: 組み合わせ
- **実行手段**: pytest
- **理由**: -

### 概要

英語名は「手作業の正式名 → OurAirports の名前 → Wikidata の英語ラベル」、日本語名は「手作業の正式名 → Wikidata の日本語ラベル」の順に決まることを確認する（設計 1-9）。

### 前提条件

- 1 空港 `AAA`（都市 `AAA`）。ケースごとに `build_master` を呼び、`name_en` / `name_ja` の候補が次の組み合わせになるよう入力を作る。手作業の別名は `kind=airport`、`code=AAA`

### 入力

| ケース | 手作業の正式名 en / ja（is_primary） | OurAirports の名前 | Wikidata の label_en / label_ja |
|---|---|---|---|
| a | なし | `OA Name` | `WD En` / `WD Ja` |
| b | なし | なし（OurAirports に空港なし） | `WD En` / `WD Ja` |
| c | `Manual En` / `手作業` | `OA Name` | `WD En` / `WD Ja` |
| d | `Manual En` のみ | `OA Name` | `WD En` / `WD Ja` |
| e | primary ではない手作業の別名 `Not Primary` | `OA Name` | `WD En` / `WD Ja` |
| f | なし | `""`（名前が空文字） | `WD En` / なし |
| g | なし | なし | なし / なし |

### 期待結果

| ケース | name_en | name_ja |
|---|---|---|
| a | `OA Name` | `WD Ja` |
| b | `WD En` | `WD Ja` |
| c | `Manual En` | `手作業` |
| d | `Manual En` | `WD Ja` |
| e | `OA Name` | `WD Ja` |
| f | `WD En` | `""` |
| g | `""`（空文字） | `""` |

- `airports_without_ja` に含まれるのは f・g、`airports_without_name` に含まれるのは g だけ、`airports_not_in_ourairports` に含まれるのは b・g であること

## UT-BLD-003 空港行の項目（国・都市・便数・並び）

- **ID**: UT-BLD-003
- **観点**: 出力の正確性
- **実行手段**: pytest
- **理由**: -

### 概要

`city_code`・`country`・`departure_flight_count` が OAG から転記され、空港・都市がコード順に並ぶことを確認する。

### 前提条件

- `oag` に `ZZ1`（都市 `CC2`、国 `US`、便数 5）、`AA1`（都市 `CC1`、国 `JP`、便数 0）、`MM1`（都市 `CC1`、国 `JP`、便数 7）を、この順に辞書へ入れる

### 入力

- `build_master(oag, {}, {}, [])`

### 期待結果

- `airports` の `airport_code` が `["AA1", "MM1", "ZZ1"]` の順（入力順に依存しない）、各行の `city_code`・`country`・`departure_flight_count` が OAG の値と一致
- `cities` の `city_code` が `["CC1", "CC2"]` の順

### 3-2. build_master: 都市名の決め方

## UT-BLD-010 都市名は空港の多数決（同数なら便数の多い空港の名前）

- **ID**: UT-BLD-010
- **観点**: 条件分岐
- **実行手段**: pytest
- **理由**: -

### 概要

都市に属する空港の都市名の候補から、空港の数が多い名前、同数なら便数の合計が多い名前が選ばれることを確認する（設計 1-9）。

### 前提条件

- 都市 `TYO` に属する空港 3 つ。各空港の `wd(...)` の `city_en` を変える（OurAirports は使わない）

### 入力

| ケース | 空港（便数）: city_en | 期待する都市の name_en |
|---|---|---|
| a | A（10）: `Tokyo`、B（10）: `Tokyo`、C（10）: `Narita` | `Tokyo`（2 票 vs 1 票） |
| b | A（100）: `Tokyo`、B（60）: `Narita` | `Tokyo`（1 票ずつ、便数が多い） |
| c | A（60）: `Tokyo`、B（100）: `Narita` | `Narita` |
| d | A（10）: `Tokyo`、B（10）: `Tokyo`、C（500）: `Narita` | `Tokyo`（空港数が便数より優先） |
| e | A（500）: なし、B（10）: `Tokyo` | `Tokyo`（名前のない空港は票にならない） |
| f | A（10）: `Alpha`、B（10）: `Beta` | `Beta`（空港数・便数とも同数。名前の辞書順で後ろ。決定が毎回同じになること） |

### 期待結果

- 上表のとおり。同じ入力で 2 回呼んでも、辞書の挿入順を変えても同じ結果になること

### 備考

f の「辞書順で後ろ」は設計の規定ではなく、実装（同数のときの決定を安定させる処理）の挙動を固定する。

## UT-BLD-011 英語の都市名: 行政区画名なら municipality を使う

- **ID**: UT-BLD-011
- **観点**: 条件分岐
- **実行手段**: pytest
- **理由**: -

### 概要

Wikidata の就航都市名が行政区画名なら使わず、OurAirports の `municipality` を使うことを確認する（設計 1-9 の判定表、9-1）。

### 前提条件

- 1 空港 `XXX`。`oa("XXX", "Some Airport", "MUNI")`、`wd("XXX", city_en=<下表の値>)`

### 入力

| city_en | 行政区画名か | 期待する都市の name_en |
|---|---|---|
| `Erie County` | はい（county） | `MUNI` |
| `ERIE COUNTY` | はい（大文字小文字を問わない） | `MUNI` |
| `Bangkok Metropolitan Region` | はい（metropolitan / region） | `MUNI` |
| `Greater Tokyo Metropolitan Area` | はい（metropolitan） | `MUNI` |
| `Seattle metropolitan statistical area` | はい（statistical area） | `MUNI` |
| `Tokyo Prefecture` / `Hyogo Prefecture` | はい（prefecture） | `MUNI` |
| `Kanto Region` | はい（region） | `MUNI` |
| `Central District` | はい（district） | `MUNI` |
| `Bali Province` | はい（province） | `MUNI` |
| `Bandung Regency` | はい（regency） | `MUNI` |
| `Riyadh Governorate` | はい（governorate） | `MUNI` |
| `Moscow Oblast` | はい（oblast） | `MUNI` |
| `Manila Municipality` | はい（municipality） | `MUNI` |
| `Ile-de-France Department` | はい（department） | `MUNI` |
| `Haringey Borough` | はい（borough） | `MUNI` |
| `Orleans Parish` | はい（parish） | `MUNI` |
| `Nome Census Area` | はい（census area） | `MUNI` |
| `Tokyo` / `New York` / `London` | いいえ | そのまま（`Tokyo` など） |
| `Jabodetabek` | いいえ（語で判定できない地域名） | `Jabodetabek` |
| `Countyline` / `Regional Hub` / `Provincetown` / `Districtville` | いいえ（単語としては含まない） | そのまま |

### 期待結果

- 上表のとおり（行政区画名の判定は単語単位）

## UT-BLD-012 英語の都市名のフォールバック

- **ID**: UT-BLD-012
- **観点**: 条件分岐
- **実行手段**: pytest
- **理由**: -

### 概要

Wikidata・OurAirports の一方または両方がないときの都市名の決まり方を確認する。

### 前提条件

- 1 空港 `XXX`

### 入力

| ケース | Wikidata の city_en | OurAirports の municipality | 期待する都市の name_en |
|---|---|---|---|
| a | `Erie County`（行政区画名） | なし（OurAirports に空港なし） | `Erie County`（代わりがないため行政区画名のまま） |
| b | `Erie County` | `""`（空文字） | `Erie County` |
| c | なし | `Tokyo` | `Tokyo` |
| d | なし | なし | `""`（空文字） |
| e | `Tokyo` | `Tokio` | `Tokyo`（Wikidata が優先） |

### 期待結果

- 上表のとおり

## UT-BLD-013 日本語の都市名: 行政区画名は使わない

- **ID**: UT-BLD-013
- **観点**: 条件分岐
- **実行手段**: pytest
- **理由**: -

### 概要

Wikidata の日本語の就航都市名が、末尾「郡」「県」「州」「都市圏」「首都圏」「地方」「地域」「行政区」のとき使われず、それ以外は使われることを確認する（設計 1-9 の判定表）。

### 前提条件

- 1 空港 `XXX`、`wd("XXX", city_ja=<下表の値>)`

### 入力

| city_ja | 行政区画名か | 期待する都市の name_ja |
|---|---|---|
| `エリー郡` | はい（郡） | `""`（使わない） |
| `神奈川県` | はい（県） | `""` |
| `カリフォルニア州` | はい（州） | `""` |
| `東京都市圏` | はい（都市圏） | `""` |
| `バンコク首都圏` | はい（首都圏） | `""` |
| `関東地方` | はい（地方） | `""` |
| `中部地域` | はい（地域） | `""` |
| `千代田行政区` | はい（行政区） | `""` |
| `東京` | いいえ | `東京` |
| `東京都` | いいえ（末尾が「都」は判定語にない） | `東京都` |
| `大阪府` | いいえ | `大阪府` |
| `郡山`（「郡」が先頭にあるだけ） | いいえ（末尾でない） | `郡山` |
| `県庁所在地` | いいえ（末尾でない） | `県庁所在地` |

### 期待結果

- 上表のとおり。`""` のケースでは `cities_without_ja` に都市コードが含まれること

## UT-BLD-014 手作業の正式名が都市名を上書きする

- **ID**: UT-BLD-014
- **観点**: 条件分岐
- **実行手段**: pytest
- **理由**: -

### 概要

`manual_aliases.csv` の `is_primary = true` の都市名が、外部データの都市名より優先されることを確認する（設計 1-9、ジャカルタの例）。

### 前提条件

- `oag`: `CGK`（都市 `JKT`、国 `ID`、便数 200）、`HLP`（都市 `JKT`、便数 50）
- `ourairports`: 両方とも `municipality = "Jakarta"`
- `wikidata`: 両方とも `city_en = "Jabodetabek"`（語で判定できない地域名）、`city_ja = "ジャボデタベック"`

### 入力

- (a) `manual = []`
- (b) `manual = [man("city","JKT","Jakarta","en",True), man("city","JKT","ジャカルタ","ja",True)]`
- (c) `manual = [man("city","JKT","Jakarta","en",False)]`（primary でない）

### 期待結果

- (a) `cities` の `JKT` が `name_en="Jabodetabek"`、`name_ja="ジャボデタベック"`
- (b) `name_en="Jakarta"`、`name_ja="ジャカルタ"`
- (c) `name_en="Jabodetabek"`（別名としては追加されるが正式名は変わらない）

## UT-BLD-015 都市の国と日本語名の集計

- **ID**: UT-BLD-015
- **観点**: 出力の正確性
- **実行手段**: pytest
- **理由**: -

### 概要

都市の国が空港の多数決（同数なら便数）で決まること、日本語名がない都市が一覧に入ることを確認する。

### 前提条件

- 都市 `C01` に空港 `A01`（`US`、便数 10）、`A02`（`US`、便数 10）、`A03`（`CA`、便数 500）。いずれも Wikidata・OurAirports なし。都市 `C02` に空港 `B01`（`JP`）で `wd(city_ja="東京")`

### 入力

- `build_master(oag, {}, {"B01": wd(...)}, [])`

### 期待結果

- `C01` の `country == "US"`（2 票 > 1 票）、`name_ja == ""`、`C02` の `name_ja == "東京"`
- `cities_without_ja == ["C01"]`

### 3-3. build_master: 別名の生成

## UT-BLD-020 municipality は都市の全空港で一致するときだけ都市の別名にする

- **ID**: UT-BLD-020
- **観点**: 条件分岐
- **実行手段**: pytest
- **理由**: -

### 概要

「成田」が都市 `TYO` に解決されて `NRT` を指定できなくなる問題を防ぐため、OurAirports の `municipality` を都市の別名にするのは全空港で一致する場合だけであることを確認する（設計 1-9、9-1）。

### 前提条件

- 各空港に `oag(...)` と `oa(...)`（`municipality` は下表）を作る
- 都市名が `municipality` から決まって別名が混ざらないよう、各空港の `wd(...)` に**行政区画名でない固定の都市名**（`city_en`）を付ける（下表）。`wd` の他の項目は空

### 入力

| ケース | 都市と空港 | 各空港の municipality | wd の city_en | 期待する都市の別名（`alias_norm`、source） |
|---|---|---|---|---|
| a | `TYO`: `HND`（便数 100）、`NRT`（便数 60） | `Tokyo`、`Narita` | `Tokyo` | `tokyo`（wikidata）のみ。**`narita` は入らない** |
| b | `JKT`: `CGK`、`HLP` | `Jakarta`、`Jakarta` | `Greater Jakarta` | `greater jakarta`（wikidata）、`jakarta`（ourairports） |
| c | `OSA`: `KIX`（1 空港） | `Osaka` | `Osaka City` | `osaka city`（wikidata）、`osaka`（ourairports。空港が 1 つなら一致とみなす） |
| d | `BBB`: `B01`、`B02` | `Foo`、なし（OurAirports に空港なし） | `Bar` | `bar` のみ（欠けている空港があれば不一致） |
| e | `CCC`: `C01`、`C02` | `Foo`、`""`（空文字） | `Bar` | `bar` のみ |
| f | `DDD`: `D01`、`D02` | `Foo`、`foo`（表記違い） | `Bar` | `bar` のみ（完全一致のみ） |

### 期待結果

- 上表のとおり（都市の別名が表の集合と一致すること）
- どのケースでも、空港（kind=airport）の別名に `municipality` 由来の行が追加されないこと（空港名・Wikidata の名前・別名以外が入らない）

## UT-BLD-021 空港の別名に municipality を入れず、成田が都市の別名にならない

- **ID**: UT-BLD-021
- **観点**: 条件分岐
- **実行手段**: pytest
- **理由**: -

### 概要

空港の別名が「正式名（英日）＋ Wikidata の別名（英日）＋手作業」だけであること、および成田（`NRT`）に関する語が都市 `TYO` の別名に入らないことを確認する（設計 1-9）。

### 前提条件

- `oag`: `HND`（都市 `TYO`、国 `JP`、便数 100）、`NRT`（都市 `TYO`、国 `JP`、便数 60）
- `ourairports`: `oa("HND", "Tokyo Haneda International Airport", "Tokyo")`、`oa("NRT", "Narita International Airport", "Narita")`
- `wikidata`: `wd("HND", city_en="Tokyo", city_ja="東京")`、`wd("NRT", label_ja="成田国際空港", label_en="Narita Airport", city_en="Tokyo", city_ja="東京", alt_ja=("成田空港",), alt_en=("Narita",))`

### 入力

- `build_master(...)`

### 期待結果

- `kind=airport, code=NRT` の別名の `alias_norm` が `{"narita international airport", "成田国際空港", "narita airport", "成田空港", "narita"}` の 5 つだけであること（`narita` は Wikidata の別名 `alt_en` 由来で source=`wikidata`）
- `kind=airport, code=NRT` の別名に `tokyo`・`東京` が含まれないこと
- `kind=city, code=TYO` の別名が `{"tokyo", "東京"}` だけで、`narita` を含まないこと（空港 2 つの `municipality` が `Tokyo` と `Narita` で不一致のため）

## UT-BLD-022 Wikidata の就航都市名は元の表記も別名に残す

- **ID**: UT-BLD-022
- **観点**: 出力の正確性
- **実行手段**: pytest
- **理由**: -

### 概要

行政区画名で都市名として採用されなかった Wikidata の就航都市名（元の表記）も、都市の別名として残る（検索で当たる）ことを確認する（設計 1-9「Wikidata 就航都市名の元の表記」）。

### 前提条件

- `oag`: `ERI`（都市 `ERI`、国 `US`）。`ourairports`: `oa("ERI", "Erie International Airport", "Erie", "US")`。`wikidata`: `wd("ERI", label_en="Erie International Airport", city_en="Erie County", city_ja="エリー郡")`

### 入力

- `build_master(...)`

### 期待結果

- `cities` の `ERI` が `name_en="Erie"`、`name_ja=""`
- 都市 `ERI` の別名が `{"erie county"（wikidata）, "エリー郡"（wikidata）, "erie"（ourairports）}`（`erie` は都市名として決まった `Erie` で、Wikidata の就航都市名ではないため source=`ourairports`。`municipality` と同じ `Erie` は重複行にならない）
- `alias` の表記が `Erie County` のまま残っていること

## UT-BLD-023 コードに似た別名は除外する

- **ID**: UT-BLD-023
- **観点**: 境界値
- **実行手段**: pytest
- **理由**: -

### 概要

空港コード・ICAO コードのような別名（大文字英数字の 3〜4 文字）が別名に入らないこと、それ以外は入ることを確認する（コードでの照合は別に行うため）。

### 前提条件

- 空港 `HND`（都市 `TYO`）に、手作業の別名として次の語を付ける（`man("airport","HND",<alias>)`）

### 入力

| alias | 期待 |
|---|---|
| `HND` / `RJTT` / `KIX` / `747` / `B747` / `T1A2` | 除外（大文字英数字の 3〜4 文字） |
| `HND ` / ` RJTT `（前後に空白） | 除外（空白を除いて判定） |
| `ABCDE`（5 文字） | 入る |
| `AB`（2 文字） | 入る（`alias_norm` = `ab`、長さ 2） |
| `Hnd` / `hnd`（大文字だけではない） | 入る |
| `A`（1 文字） | 入らない（正規化後 2 文字未満） |
| `東`（1 文字） | 入らない |
| `東京`（2 文字） | 入る |
| `Haneda` | 入る |

### 期待結果

- 上表のとおり。除外された別名は `skipped_manual` ではなく単に別名の行に現れないこと

## UT-BLD-024 別名の正規化と重複の除去

- **ID**: UT-BLD-024
- **観点**: 条件分岐
- **実行手段**: pytest
- **理由**: -

### 概要

別名が `normalize_text` で正規化されて保存され（`alias_norm`）、同じ地点・同じ正規化後の文字列は 1 行にまとまり、先に入れた方が残ることを確認する。

### 前提条件

- `oag`: `HND`（都市 `TYO`）。`wikidata`: `wd("HND", alt_en=("haneda",))`
- 手作業の別名（空港 `HND`）: `Haneda`、`HANEDA`、` haneda `、`ＨＡＮＥＤＡ`（全角）

### 入力

- `build_master(...)`

### 期待結果

- `kind=airport, code=HND, alias_norm="haneda"` の行がちょうど 1 つで、`alias == "Haneda"`（最初に入れた手作業の表記）、`source == "manual"`
- 全角入力の `alias_norm` も `haneda` に正規化されていること（`normalize_text` を使っていること）
- 同じ `alias_norm` でも、別の空港（`code` が違う）や別の `kind` なら別の行として残ること（空港 `NRT` にも `Haneda` を付けた別ケースで確認）

## UT-BLD-025 別名の出典の優先順位と並び順

- **ID**: UT-BLD-025
- **観点**: 出力の正確性
- **実行手段**: pytest
- **理由**: -

### 概要

別名は「手作業 → 正式名 → Wikidata の別名」の順に追加され、重複は先のものが残ること、最終的に `(kind, code, alias_norm)` の昇順に並ぶことを確認する。

### 前提条件

- 空港 `HND`: OurAirports の名前が `Haneda Airport`、Wikidata の `label_en` も `Haneda Airport`（同じ）、Wikidata の別名 `alt_en=("Haneda Airport",)`。(a) 手作業の別名にも `Haneda Airport` を付ける、(b) 付けない

### 入力

- `build_master(...)`（(a)・(b) それぞれ）

### 期待結果

- (a) `haneda airport` の行が 1 つで `source == "manual"`（手作業が最優先）
- (b) `haneda airport` の行が 1 つで `source == "ourairports"`（正式名の英語は OurAirports の名前があれば `ourairports`、なければ `wikidata`）
- `aliases` 全体が `(kind, code, alias_norm)` の昇順で、`kind` が `airport` の行が `city` の行より先であること

## UT-BLD-026 手作業の別名の適用範囲

- **ID**: UT-BLD-026
- **観点**: 異常値
- **実行手段**: pytest
- **理由**: -

### 概要

手作業の別名が、マスタにある空港・都市にだけ適用され、ないもの・種別が不正なものは使われずに記録されることを確認する。

### 前提条件

- `oag` に空港 `HND`（都市 `TYO`）がある

### 入力

| 手作業の別名 | 期待 |
|---|---|
| `airport` / `HND` / `羽田` | 適用（source=`manual`） |
| `city` / `TYO` / `東京都` | 適用 |
| `airport` / `XXX` / `どこか`（`XXX` はマスタにない） | 使わない。`skipped_manual` に `airport:XXX:どこか` |
| `city` / `ZZZ` / `どこか` | 使わない。`skipped_manual` に `city:ZZZ:どこか` |
| `station` / `HND` / `駅` | 使わない（種別が不正）。`skipped_manual` に `station:HND:駅` |
| `airport` / `TYO` / `東京空港`（種別と対象の取り違え） | 使わない（`TYO` は空港でない）。`skipped_manual` に `airport:TYO:東京空港` |

### 期待結果

- 上表のとおり。例外が発生しないこと

## UT-BLD-027 同じ別名が複数の地点に付く

- **ID**: UT-BLD-027
- **観点**: 組み合わせ
- **実行手段**: pytest
- **理由**: -

### 概要

「ロンドン」のように、同じ名前が別の地点（都市）にも付くとき、どちらも別名として残る（絞り込みは検索側の責務）ことを確認する。

### 前提条件

- `oag`: `LHR`（都市 `LON`、国 `GB`）、`YXU`（都市 `YXU`、国 `CA`）
- `wikidata`: `wd("LHR", city_ja="ロンドン")`、`wd("YXU", city_ja="ロンドン")`
- 手作業の別名: `man("city", "LON", "ロンドン", "ja")`

### 入力

- `build_master(...)`

### 期待結果

- `alias_norm="ロンドン"` の行が `(city, LON, manual)` と `(city, YXU, wikidata)` の 2 行あること

## UT-BLD-028 空の入力と決定性

- **ID**: UT-BLD-028
- **観点**: 境界値
- **実行手段**: pytest
- **理由**: -

### 概要

入力が空でも例外にならず、同じ入力から同じ出力が得られること（順序に依存しないこと）を確認する。

### 前提条件

- なし

### 入力

- (a) `build_master({}, {}, {}, [])`
- (b) UT-BLD-001〜025 の入力を、辞書の挿入順・リストの順を入れ替えて 2 回呼ぶ

### 期待結果

- (a) `airports`・`cities`・`aliases` とすべての集計用リストが空
- (b) 2 回の出力（`airports`・`cities`・`aliases`）が完全に一致すること

### 3-4. read_manual_aliases / write_master

## UT-MAN-001 手作業の別名 CSV の読み込み

- **ID**: UT-MAN-001
- **観点**: 正常値
- **実行手段**: pytest
- **理由**: -

### 概要

列 `kind, code, alias, lang, is_primary` が読み込まれ、コードが大文字に、各値が前後の空白を除かれることを確認する。

### 前提条件

- UTF-8 の CSV（ヘッダーあり）。行: `airport, hnd , 羽田 ,ja,true` / `city,tyo,Tokyo,en,false`

### 入力

- `read_manual_aliases(path)`

### 期待結果

- `[ManualAlias("airport","HND","羽田","ja",True), ManualAlias("city","TYO","Tokyo","en",False)]`

## UT-MAN-002 is_primary の解釈と空の別名

- **ID**: UT-MAN-002
- **観点**: 条件分岐
- **実行手段**: pytest
- **理由**: -

### 概要

`is_primary` の真偽の解釈と、別名が空の行の除外を確認する。

### 前提条件

- なし

### 入力

| is_primary | 期待 |
|---|---|
| `true` / `TRUE` / `True` / ` true ` | True |
| `false` / `FALSE` / `""` / `yes` / `1` | False（`true` だけが真） |

- alias が `""` または空白だけの行

### 期待結果

- 上表のとおり。alias が空・空白だけの行は結果に含まれない（行数が減る）

## UT-MAN-003 ヘッダーだけ・列がない

- **ID**: UT-MAN-003
- **観点**: 異常値
- **実行手段**: pytest
- **理由**: -

### 概要

ヘッダーのみの CSV は空のリスト、必要な列がない CSV は例外になることを確認する。

### 前提条件

- (a) ヘッダーのみ、(b) `kind,code,alias` の 3 列だけのヘッダー + 1 行

### 入力

- `read_manual_aliases(path)`

### 期待結果

- (a) `[]`、(b) `KeyError`（欠けた列名）が発生すること（暗黙の既定値で補わない）

## UT-WRT-001 3 つの CSV の書き出し

- **ID**: UT-WRT-001
- **観点**: 出力の正確性
- **実行手段**: pytest
- **理由**: -

### 概要

`write_master` が 3 ファイルを、UTF-8（BOM なし）・LF 改行・ヘッダーつきで書き出すことを確認する（設計 1-9）。

### 前提条件

- UT-BLD-001 の `MasterData`、出力先 `tmp_path / "out"`（存在しない）

### 入力

- `write_master(data, out)`

### 期待結果

- `out` が作られ、`airports.csv`・`cities.csv`・`aliases.csv` ができること
- ヘッダー行が順に `airport_code,city_code,country,name_en,name_ja,departure_flight_count` / `city_code,country,name_en,name_ja` / `alias_norm,alias,kind,code,source`
- データ行の件数が `MasterData` の行数と一致、先頭バイトが BOM（`EF BB BF`）でなく、`\r` を含まないこと
- `羽田空港` などの日本語がそのまま UTF-8 で読めること

## UT-WRT-002 カンマ・引用符・空値

- **ID**: UT-WRT-002
- **観点**: 文字コード・特殊文字
- **実行手段**: pytest
- **理由**: -

### 概要

カンマ・二重引用符・日本語を含む値が正しくエスケープされ、`csv` で読み戻すと同じ値になることを確認する。

### 前提条件

- 空港 1 行の `name_en = 'Foo, "Bar" Airport'`、`name_ja = "ジョン・F・ケネディ"`、別名 `alias = "O'Hare"`、`name_en` が空の別の行

### 入力

- `write_master` → `csv.DictReader` で読み戻す

### 期待結果

- 読み戻した値が元の値と完全一致し、空の値は空文字であること

## UT-WRT-003 書き出したマスタはサーバーの読み込みに通る

- **ID**: UT-WRT-003
- **観点**: 組み合わせ
- **実行手段**: pytest
- **理由**: -

### 概要

B-01 の出力が、サーバー側の `LocationMasterLoader` の制約（DDL の CHECK、主キー）を満たすことを確認する（形式の契約）。

### 前提条件

- UT-BLD-001・014・020 の入力で組み立てた `MasterData`（複数都市・複数空港）を `write_master`

### 入力

- `LocationMasterLoader().load(cur, out)`

### 期待結果

- `DataLoadError` が発生せず、読み込んだ空港・都市・別名の件数が `MasterData` の行数と一致すること
- 空文字の名前が NULL として読まれること

### 3-5. replace_master_files / main（build_locations.py）

## UT-REP-001 新規の出力先への書き出し

- **ID**: UT-REP-001
- **観点**: 正常値
- **実行手段**: pytest
- **理由**: -

### 概要

出力先が存在しないとき、作成して 3 ファイルを置き、作業用の一時ディレクトリが残らないことを確認する。

### 前提条件

- `output = tmp_path / "data" / "locations"`（存在しない）

### 入力

- `replace_master_files(data, output)`

### 期待結果

- `output` に `airports.csv`・`cities.csv`・`aliases.csv` ができ、内容が `write_master` の出力と同じ
- `tmp_path / "data"` の下に `.locations-` で始まるディレクトリが残っていないこと

## UT-REP-002 既存のファイルの置き換え

- **ID**: UT-REP-002
- **観点**: 正常値
- **実行手段**: pytest
- **理由**: -

### 概要

既存の 3 ファイルが新しい内容に置き換わることを確認する。

### 前提条件

- `output` に古い内容（`old`）の 3 ファイル

### 入力

- `replace_master_files(data, output)`

### 期待結果

- 3 ファイルがすべて新しい内容になり、`old` が残っていないこと。他のファイル（`output/README.txt` など）は変更されないこと

## UT-REP-003 途中で失敗したら元に戻す

- **ID**: UT-REP-003
- **観点**: 例外ハンドリング
- **実行手段**: pytest
- **理由**: -

### 概要

3 ファイルの置き換えの途中で `OSError` が起きたとき、元のファイルに戻り、新旧が混在しないことを確認する（設計 1-9「途中で失敗したら元に戻す」、9-1）。

### 前提条件

- `output` に古い内容の 3 ファイル
- `pathlib.Path.replace` を、「一時ディレクトリの `cities.csv`（新しいファイル）を `output` へ置く」呼び出しだけ `OSError` を送出するようにパッチする（それ以外は本物を呼ぶ。元に戻す処理の呼び出しは失敗させない）

### 入力

- `replace_master_files(data, output)`

### 期待結果

- `OSError` が呼び出し元に伝わること
- `output` の 3 ファイルがすべて**古い内容**に戻っていること（先に置き換えた `airports.csv` も元に戻る）
- 一時ディレクトリ（`.locations-*`）が残っていないこと

## UT-REP-004 元のファイルがなかった場合の失敗

- **ID**: UT-REP-004
- **観点**: 例外ハンドリング
- **実行手段**: pytest
- **理由**: -

### 概要

もともとファイルがない出力先で途中の置き換えが失敗したとき、すでに置いた新しいファイルが削除され、中途半端なマスタが残らないことを確認する。

### 前提条件

- 空の `output`、UT-REP-003 と同じパッチ（`cities.csv` を置く呼び出しで失敗）

### 入力

- `replace_master_files(data, output)`

### 期待結果

- `OSError` が伝わり、`output` にマスタの CSV が 1 つも残っていないこと（先に置いた `airports.csv` も削除される）

## UT-REP-005 一部のファイルだけがあった場合の失敗

- **ID**: UT-REP-005
- **観点**: 例外ハンドリング
- **実行手段**: pytest
- **理由**: -

### 概要

3 ファイルのうち一部だけが既存のとき、失敗後に既存のものは復元され、なかったものは作られたままにならないことを確認する。

### 前提条件

- `output` に古い内容の `airports.csv` だけがある。3 つ目（`aliases.csv`）を置く呼び出しで失敗するようにパッチ

### 入力

- `replace_master_files(data, output)`

### 期待結果

- `airports.csv` が古い内容、`cities.csv` と `aliases.csv` が存在しないこと

## UT-REP-006 作業ディレクトリは出力先と同じ場所に作る

- **ID**: UT-REP-006
- **観点**: 条件分岐
- **実行手段**: pytest
- **理由**: -

### 概要

`os.replace` が同じファイルシステム上で行われるよう、一時ディレクトリを出力先の親に作ることを確認する（設計 1-9）。

### 前提条件

- `tempfile.TemporaryDirectory` を呼び出し引数を記録するラッパーに差し替える

### 入力

- `replace_master_files(data, output)`

### 期待結果

- 一時ディレクトリが `dir=output.parent`、`prefix=".locations-"` で作られること

## UT-REP-007 書き出しに失敗したら既存のファイルに触れない

- **ID**: UT-REP-007
- **観点**: 例外ハンドリング
- **実行手段**: pytest
- **理由**: -

### 概要

一時ディレクトリへの書き出し（`write_master`）が失敗した場合、出力先の既存ファイルが変更されないことを確認する。

### 前提条件

- `output` に古い内容の 3 ファイル。`write_master` を `OSError` を送出するモックに差し替える

### 入力

- `replace_master_files(data, output)`

### 期待結果

- `OSError` が伝わり、`output` の 3 ファイルが古い内容のままであること

## UT-REP-010 main: 正常終了

- **ID**: UT-REP-010
- **観点**: 正常値
- **実行手段**: pytest
- **理由**: -

### 概要

外部取得がすべて成功したとき、3 ファイルが書き出されて終了コード 0 を返し、集計が表示されることを確認する。

### 前提条件

- `extract_oag_codes` が `{"HND": oag(...)}`、`fetch_ourairports` が `{"HND": oa(...)}`、`fetch_wikidata` が `{"HND": wd(...)}` を返すモック（呼び出しを記録）
- `sys.argv = ["build_locations.py", "--manual", <tmp の CSV>, "--output", <tmp の出力先>]`、`capsys`

### 入力

- `main()`

### 期待結果

- 戻り値が `0`、出力先に 3 ファイルができること
- `fetch_wikidata` が OAG の空港コード（`dict.keys()`）で呼ばれること
- 標準出力に `airports.csv`・`cities.csv`・`aliases.csv` の件数が含まれること

## UT-REP-011 main: OurAirports の取得失敗

- **ID**: UT-REP-011
- **観点**: 例外ハンドリング
- **実行手段**: pytest
- **理由**: -

### 概要

OurAirports の取得に失敗したとき、何も書き出さずに終了コード 1 を返すことを確認する（設計 1-9）。

### 前提条件

- UT-REP-010 と同じ。`fetch_ourairports` が `RuntimeError("giving up")` を送出。出力先には古い内容の 3 ファイルがある。`capsys`

### 入力

- `main()`

### 期待結果

- 戻り値が `1`
- 標準エラーに失敗したことを示すメッセージ（`giving up` を含む）が出ること
- `fetch_wikidata` が呼ばれないこと、出力先の 3 ファイルが古い内容のままであること

## UT-REP-012 main: Wikidata の取得失敗

- **ID**: UT-REP-012
- **観点**: 例外ハンドリング
- **実行手段**: pytest
- **理由**: -

### 概要

Wikidata の取得に失敗したとき、何も書き出さずに終了コード 1 を返すことを確認する。

### 前提条件

- UT-REP-010 と同じ。`fetch_wikidata` が `RuntimeError("giving up")` を送出。出力先は存在しない

### 入力

- `main()`

### 期待結果

- 戻り値が `1`、出力先ディレクトリが作られないこと（何も書き出さない）

## UT-REP-013 main: OAG の URI・リージョン・拡張の自動インストールの既定値（2026-12-13 更新）

- **ID**: UT-REP-013
- **観点**: 条件分岐
- **実行手段**: pytest
- **理由**: -

### 概要

`--oag-uri` は、コマンドライン引数 → 環境変数 `OAG_PARQUET_URI` の順に決まり、既定値はないこと（どちらもない・空文字なら終了コード 2 で終了）、`--aws-region` は引数 → 環境変数 → 既定値 `DEFAULT_AWS_REGION` の順に決まることを確認する（設計 2-4）。あわせて、開発時だけ DuckDB 拡張を自動インストールする `install_extensions` が、既定 `False`、環境変数 `DUCKDB_INSTALL_EXTENSIONS`、`--install-extensions` / `--no-install-extensions` の順に決まり（引数 → 環境変数 → `False`）、`extract_oag_codes` にキーワード引数で渡ることを確認する（設計 5-1、6-2「拡張の入手」）。

### 前提条件

- UT-REP-010 と同じモック。`extract_oag_codes` の呼び出し（位置引数とキーワード引数）を記録する
- 各ケースの冒頭で環境変数 `DUCKDB_INSTALL_EXTENSIONS`・`AWS_REGION` を削除し、`OAG_PARQUET_URI` にはダミー `s3://example-bucket/oag/data.parquet` を設定する（必須のため。a・d〜k はこの値を使う）。ケースごとの環境変数は `monkeypatch.setenv` で設定・上書きし、l・m は `OAG_PARQUET_URI` を削除または空文字にする
- `capsys`（メッセージの確認用）

### 入力

OAG の URI・リージョン（ケース a〜c）。`--oag-uri` の未指定・空は l、引数だけの指定は m

| ケース | 環境変数 | コマンドライン |
|---|---|---|
| a | `OAG_PARQUET_URI=s3://example-bucket/oag/data.parquet`（`AWS_REGION` なし） | なし |
| b | `OAG_PARQUET_URI=/e/oag.parquet`、`AWS_REGION=us-east-1` | なし |
| c | 上と同じ | `--oag-uri /c/oag.parquet --aws-region eu-west-1` |
| l | `OAG_PARQUET_URI` が (1) 未設定、(2) 空文字 | なし（`--oag-uri` なし） |
| m | `OAG_PARQUET_URI` なし | `--oag-uri /c/oag.parquet` |

拡張の自動インストール（ケース d〜k。OAG の URI は環境変数のダミー、リージョンは既定のまま）

| ケース | 環境変数 `DUCKDB_INSTALL_EXTENSIONS` | コマンドライン | 期待する `install_extensions` |
|---|---|---|---|
| d | なし | なし | `False`（既定） |
| e | `true` | なし | `True` |
| f | なし | `--install-extensions` | `True` |
| g | `true` | `--no-install-extensions` | `False`（引数が環境変数より優先） |
| h | `false` | `--install-extensions` | `True`（引数が環境変数より優先） |
| i | `maybe`（不正値） | `--no-install-extensions` | `False`（環境変数が不正でも引数があれば終了しない） |
| j | `maybe`（不正値） | `--install-extensions` | `True`（同上） |
| k | `maybe`（不正値） | なし | 終了する（下記） |

- 環境変数の真偽値の表記（`true` / `1` / `yes` が真、`false` / `0` が偽）は `Settings` と同じ解釈であること。追加で `1` → `True`、`0` → `False` を e・d の変形として確認する

### 期待結果

- a〜c: `extract_oag_codes` の位置引数が順に `("s3://example-bucket/oag/data.parquet", "ap-northeast-1")`、`("/e/oag.parquet", "us-east-1")`、`("/c/oag.parquet", "eu-west-1")`
- d〜j: `extract_oag_codes` が、位置引数 2 つ（URI・リージョン）に加えて、**キーワード引数** `install_extensions=<上表の値>` で 1 回呼ばれること（`call.kwargs["install_extensions"]` で確認。位置引数では渡されない）。a〜c も `install_extensions=False` で呼ばれること
- k: `SystemExit` が発生し、メッセージに `DUCKDB_INSTALL_EXTENSIONS must be a boolean` が含まれること。`extract_oag_codes`・`fetch_ourairports`・`fetch_wikidata` は呼ばれず、出力先に何も書き出されないこと
- l: (1)(2) とも `SystemExit` が発生し、終了コード（`code`）が `2`、標準エラー出力（`capsys` の `err`）に `--oag-uri or set OAG_PARQUET_URI` が含まれること。`extract_oag_codes` は呼ばれないこと（既定値の S3 に取りにいかない）
- m: 環境変数がなくても `--oag-uri` だけで `main()` が `0` を返し、`extract_oag_codes` の第 1 位置引数が `/c/oag.parquet` であること

## UT-REP-014 print_report

- **ID**: UT-REP-014
- **観点**: 出力の正確性
- **実行手段**: pytest
- **理由**: -

### 概要

集計の表示が件数と、日本語名がない空港・都市の数、OurAirports にない空港を含み、使わなかった手作業の別名は 1 件以上あるときだけ表示されることを確認する。

### 前提条件

- `capsys`。`MasterData` に空港 2 件・都市 1 件・別名 5 件、`airports_without_ja=["A"]`、`cities_without_ja=[]`、`airports_not_in_ourairports=["B"]`

### 入力

- (a) `skipped_manual=[]`、(b) `skipped_manual=["airport:XXX:どこか"]` で `print_report(data, output)`

### 期待結果

- 両方の標準出力に、出力先、各ファイルの件数（`airports.csv : 2 rows` / `cities.csv   : 1 rows` / `aliases.csv  : 5 rows`）、`Airports without a Japanese name: 1`・`Cities without a Japanese name: 0`、`Airports not in OurAirports: 1` と `B` が含まれること（表示は英語）
- `airport:XXX:どこか` は (b) にだけ含まれること

### 3-6. HTTP のリトライ（http.py）

## UT-HTTP-001 1 回で成功する

- **ID**: UT-HTTP-001
- **観点**: 正常値
- **実行手段**: pytest
- **理由**: -

### 概要

成功時は待たずに 1 回で返ることを確認する。

### 前提条件

- `time.sleep` をパッチ。`request` が `fake_response(200)` を返す

### 入力

- `with_retry(request, "test")`

### 期待結果

- 戻り値が 200 のレスポンス、`request` の呼び出し 1 回、`sleep` の呼び出しなし

## UT-HTTP-002 サーバーエラーは 2・4・8 秒の間隔でリトライする

- **ID**: UT-HTTP-002
- **観点**: 繰り返し処理
- **実行手段**: pytest
- **理由**: -

### 概要

HTTP 5xx で最大 3 回リトライ（合計 4 回の試行）し、待ち時間が 2・4・8 秒であることを確認する（設計 6-5）。

### 前提条件

- `time.sleep` をパッチ（待たない）。`request` が呼び出しごとに下表のレスポンスを返す

### 入力

| ケース | 応答の並び | 期待する結果 | 期待する sleep |
|---|---|---|---|
| a | 500 → 200 | 成功（2 回目） | `[2]` |
| b | 503 → 502 → 200 | 成功（3 回目） | `[2, 4]` |
| c | 500 → 500 → 500 → 200 | 成功（4 回目） | `[2, 4, 8]` |
| d | 500 × 4 | `RuntimeError`（`test: giving up after retries`）、`__cause__` が `httpx.HTTPStatusError` | `[2, 4, 8]`、呼び出し 4 回 |

### 期待結果

- 上表のとおり。試行回数が 4 回を超えないこと

## UT-HTTP-003 通信エラー（接続・タイムアウト）もリトライする

- **ID**: UT-HTTP-003
- **観点**: 例外ハンドリング
- **実行手段**: pytest
- **理由**: -

### 概要

`httpx.HTTPError` の派生（接続失敗・タイムアウト）が送出されても同じ間隔でリトライし、最後まで失敗すれば `RuntimeError` になることを確認する。

### 前提条件

- `request` が `httpx.ConnectError("x")`、`httpx.ReadTimeout("x")` を順に送出し、その後 200 を返す／4 回とも送出する

### 入力

- (a) 例外 2 回 → 200、(b) `ConnectError` × 4

### 期待結果

- (a) 成功（3 回目）、`sleep` が `[2, 4]`
- (b) `RuntimeError`（`giving up after retries`）、`__cause__` が `httpx.ConnectError`、呼び出し 4 回

## UT-HTTP-004 クライアントエラー（4xx）はリトライしない

- **ID**: UT-HTTP-004
- **観点**: 条件分岐
- **実行手段**: pytest
- **理由**: -

### 概要

429 以外の 4xx は、リトライせず直ちに例外になることを確認する。

### 前提条件

- `request` が `fake_response(<code>)` を返す

### 入力

- `<code>` = 400 / 401 / 403 / 404

### 期待結果

- `httpx.HTTPStatusError` が発生し、`request` の呼び出しは 1 回、`sleep` の呼び出しなし

## UT-HTTP-005 429 は Retry-After に従って待つ

- **ID**: UT-HTTP-005
- **観点**: 条件分岐
- **実行手段**: pytest
- **理由**: -

### 概要

429（レート制限）では `Retry-After` の秒数だけ待ってからリトライし、続けて 429 が返れば最後は `RuntimeError` になることを確認する（設計 6-6）。

### 前提条件

- `time.sleep` をパッチ

### 入力

| ケース | 応答の並び | 期待 |
|---|---|---|
| a | 429（`Retry-After: 5`）→ 200 | 成功。`sleep` の引数に `5` が含まれる。呼び出し 2 回 |
| b | 429（ヘッダーなし）→ 200 | 成功。`sleep` の引数に `10`（既定値）が含まれる |
| c | 500 → 429（`Retry-After: 3`）→ 200 | 成功（3 回目）。`sleep` の引数に `3` が含まれる |
| d | 429（`Retry-After: 1`）× 4 | `RuntimeError`（`giving up after retries`）、`__cause__` が `HTTPStatusError`（429）。呼び出し 4 回 |

### 期待結果

- 上表のとおり

## UT-HTTP-006 Retry-After の解釈

- **ID**: UT-HTTP-006
- **観点**: 境界値
- **実行手段**: pytest
- **理由**: -

### 概要

`_retry_after_seconds` が数値の秒数を読み、数値でない・欠落・負数・大きすぎる値を安全な範囲に収めることを確認する。

### 前提条件

- なし

### 入力

| value | 期待する戻り値 |
|---|---|
| `"5"` | 5 |
| `" 7 "` | 7 |
| `"0"` | 0 |
| `"-5"` | 0（負数は 0） |
| `"120"` | 120（上限ちょうど） |
| `"121"` | 120（上限を超えたら 120） |
| `"3600"` | 120 |
| `None` | 10（既定値） |
| `""` | 10 |
| `"abc"` | 10 |
| `"1.5"` | 10（整数でない） |
| `"Wed, 21 Oct 2015 07:28:00 GMT"`（日付形式） | 10 |

### 期待結果

- 上表のとおり

## UT-HTTP-007 クライアントの設定

- **ID**: UT-HTTP-007
- **観点**: センシティブデータ
- **実行手段**: pytest
- **理由**: -

### 概要

`new_client` が、個人を特定できない固定の User-Agent・指定のタイムアウト・リダイレクト追従で作られることを確認する（設計 6-6）。

### 前提条件

- なし

### 入力

- `new_client(60)`、`new_client(120)`

### 期待結果

- `headers["User-Agent"] == "flight-time-mcp-location-builder/1.0"`（この値だけ。連絡先などを含まない）
- `timeout` が 60 秒・120 秒、`follow_redirects` が真
- 使い終わったクライアントを閉じられること

### 3-7. OurAirports（ourairports.py）

## UT-OUR-001 CSV の読み込みと項目の対応

- **ID**: UT-OUR-001
- **観点**: 正常値
- **実行手段**: pytest
- **理由**: -

### 概要

必要な列（`iata_code, name, municipality, iso_country, type`）が読まれ、IATA コードをキーに `OurAirport` ができることを確認する。

### 前提条件

- ヘッダー: `id,ident,type,name,municipality,iso_country,iata_code`（他の列は無視される）。データ: `1,RJTT,large_airport,"Tokyo Haneda, International Airport",Tokyo,JP,HND`

### 入力

- `parse_ourairports(text)`

### 期待結果

- `{"HND": OurAirport("HND", 'Tokyo Haneda, International Airport', "Tokyo", "JP", "large_airport")}`（引用符内のカンマが保持される）

## UT-OUR-002 同じ IATA コードの空港の優先順位

- **ID**: UT-OUR-002
- **観点**: 条件分岐
- **実行手段**: pytest
- **理由**: -

### 概要

同じ IATA コードが複数あるとき、`closed` 以外を優先し、`large_airport` → `medium_airport` → `small_airport` → その他の順で 1 件になることを確認する（設計 6-5）。

### 前提条件

- 同じ `iata_code=XXX` の 2 行（`name` で区別）。行の順序を入れ替えた 2 通りで確認する

### 入力

| 行 A の type | 行 B の type | 期待する採用 |
|---|---|---|
| `closed` | `small_airport` | B |
| `closed` | `heliport` | B（closed は最下位） |
| `large_airport` | `medium_airport` | A |
| `medium_airport` | `small_airport` | A |
| `small_airport` | `heliport` | A（small が「その他」より優先） |
| `heliport` | `seaplane_base` | 先に現れた方（同順位は先勝ち） |
| `large_airport` | `large_airport` | 先に現れた方 |
| `closed` | `closed` | 先に現れた方 |
| `closed`（1 行のみ） | なし | A（closed しかなければ採用） |

### 期待結果

- 上表のとおり（A・B の並びを入れ替えても、優先順位が違う組は同じ結果になること）

## UT-OUR-003 IATA コードの正規化と除外

- **ID**: UT-OUR-003
- **観点**: 境界値
- **実行手段**: pytest
- **理由**: -

### 概要

IATA コードが空・3 文字でない行は無視され、小文字・空白つきのコードは正規化されることを確認する。

### 前提条件

- なし

### 入力

| iata_code | 期待 |
|---|---|
| `""` | 無視 |
| `AB`（2 文字） | 無視 |
| `ABCD`（4 文字） | 無視 |
| `hnd` | `HND` として採用 |
| ` HND `（前後の空白） | `HND` として採用 |

### 期待結果

- 上表のとおり。ヘッダーだけの CSV は `{}`

## UT-OUR-004 欠けた列の扱い

- **ID**: UT-OUR-004
- **観点**: NULL/None処理
- **実行手段**: pytest
- **理由**: -

### 概要

`name`・`municipality`・`iso_country`・`type` の値が空、または列そのものがない行が、空文字で扱われ例外にならないことを確認する。

### 前提条件

- ヘッダーに `iata_code` と `name` だけがある CSV

### 入力

- `parse_ourairports(text)`

### 期待結果

- `municipality`・`country`・`type` が `""` の `OurAirport` ができること

## UT-OUR-005 fetch_ourairports（HTTP はスタブ）

- **ID**: UT-OUR-005
- **観点**: 正常値
- **実行手段**: pytest
- **理由**: -

### 概要

正しい URL を GET し、タイムアウト 60 秒でリトライつきに取得して、結果をパースして返すことを確認する（設計 6-5）。

### 前提条件

- `new_client` のパッチ（`MockTransport`）、`time.sleep` のパッチ。ハンドラーは UT-OUR-001 の CSV を 200 で返し、受け取ったリクエストを記録する

### 入力

- `fetch_ourairports()`、別ケースとしてハンドラーが 500 を 4 回返す場合

### 期待結果

- リクエストが `GET https://davidmegginson.github.io/ourairports-data/airports.csv` の 1 回、`new_client` に渡されたタイムアウトが 60
- 戻り値が UT-OUR-001 の辞書
- 500 × 4 のときは `RuntimeError`（`OurAirports: giving up after retries`）

### 3-8. Wikidata（wikidata.py）

## UT-WD-001 SPARQL の結果の読み取り

- **ID**: UT-WD-001
- **観点**: 正常値
- **実行手段**: pytest
- **理由**: -

### 概要

SPARQL の `bindings` が `WikidataAirport` に変換されることを確認する（QID、ラベル、別名の `|` 区切り、廃止日の有無）。

### 前提条件

- bindings の例: `{"item": {"value": "http://www.wikidata.org/entity/Q17490"}, "iata": {"value": "HND"}, "labelJa": {"value": "羽田空港"}, "labelEn": {"value": "Haneda Airport"}, "cityJa": {"value": "東京"}, "cityEn": {"value": "Tokyo"}, "altJa": {"value": "東京国際空港|羽田"}, "altEn": {"value": "Tokyo International Airport"}}`（`dissolved` なし）

### 入力

- `parse_bindings([binding])`

### 期待結果

- `qid == "Q17490"`、`qid_number == 17490`、`iata == "HND"`、`label_ja == "羽田空港"`、`label_en == "Haneda Airport"`、`city_ja == "東京"`、`city_en == "Tokyo"`
- `alt_ja == ("東京国際空港", "羽田")`、`alt_en == ("Tokyo International Airport",)`、`dissolved is False`

## UT-WD-002 欠けた項目・空の値・廃止日

- **ID**: UT-WD-002
- **観点**: NULL/None処理
- **実行手段**: pytest
- **理由**: -

### 概要

項目がない・値が空文字のとき `None` や空のタプルになり、`dissolved`（廃止日）があれば真になることを確認する。

### 前提条件

- なし

### 入力

- (a) `item` と `iata` だけの binding
- (b) `labelJa: {"value": ""}`、`altJa: {"value": ""}`、`altEn: {"value": "a||b|"}`
- (c) `dissolved: {"value": "2010-10-21T00:00:00Z"}` つき

### 期待結果

- (a) `label_ja`・`label_en`・`city_ja`・`city_en` が `None`、`alt_ja == ()`、`alt_en == ()`、`dissolved is False`
- (b) `label_ja is None`、`alt_ja == ()`、`alt_en == ("a", "b")`（空の要素を除く）
- (c) `dissolved is True`
- binding が空リストなら `[]`

## UT-WD-003 同じ IATA コードの項目の選び方

- **ID**: UT-WD-003
- **観点**: 条件分岐
- **実行手段**: pytest
- **理由**: -

### 概要

同じ IATA コードに複数の項目があるとき、廃止されていないもの → QID の数値が小さいものが選ばれることを確認する（設計 6-6）。

### 前提条件

- 同じ `iata="XXX"` の 2 項目（A、B）。順序を入れ替えた 2 通りで確認する

### 入力

| A | B | 期待する採用 |
|---|---|---|
| `Q1`（廃止） | `Q99`（廃止なし） | B（廃止なしを優先。QID が大きくても） |
| `Q10`（廃止なし） | `Q5`（廃止なし） | B（QID が小さい） |
| `Q10`（廃止なし） | `Q9`（廃止なし） | B（`Q9` < `Q10`。文字列順なら `Q10` が先になるが数値で比較する） |
| `Q3`（廃止） | `Q2`（廃止） | B（どちらも廃止なら QID が小さい） |
| `Q7`（廃止なし） | `Q7`（廃止なし、ラベルだけ違う） | 先に現れた方 |
| 3 項目: `Q50`（廃止）、`Q40`（廃止なし）、`Q30`（廃止なし） | | `Q30` |

### 期待結果

- 上表のとおり。別の IATA コードの項目は互いに影響せず、それぞれ 1 件ずつ残ること。空のリストは `{}`

## UT-WD-004 fetch_wikidata のコードの絞り込みと分割

- **ID**: UT-WD-004
- **観点**: 境界値
- **実行手段**: pytest
- **理由**: -

### 概要

英数字 3 文字以外のコードを問い合わせに含めないこと（SPARQL への埋め込み防止）、重複を除くこと、500 件ずつに分けて問い合わせることを確認する（設計 6-6）。

### 前提条件

- `new_client` のパッチ（`MockTransport`。ハンドラーはリクエスト本文を記録し、`{"results": {"bindings": []}}` を返す）、`time.sleep` のパッチ

### 入力

- (a) `fetch_wikidata(["HND", "NRT", "HND", "A1B", "AB", "ABCD", 'A"B', "A B", "", "A}B"])`
- (b) 重複のない英数字 3 文字のコード 1,200 件
- (c) 500 件ちょうど、501 件、空のリスト

### 期待結果

- (a) リクエストが 1 回で、`VALUES ?iata { ... }` に `"A1B"`・`"HND"`・`"NRT"`（重複なし、ソート済み）の 3 つだけが入り、`AB`・`ABCD`・`A"B`・`A B`・空文字・`A}B` が含まれないこと
- (b) リクエストが 3 回で、各回のコード数が 500・500・200
- (c) 500 件は 1 回、501 件は 2 回（500 + 1）、空のリストはリクエスト 0 回で `{}`

## UT-WD-005 fetch_wikidata のリクエストの形式と結果の統合

- **ID**: UT-WD-005
- **観点**: 出力の正確性
- **実行手段**: pytest
- **理由**: -

### 概要

POST・ヘッダー・タイムアウトが設計どおりで、複数回の結果が統合され、同じコードは選び方の規則で 1 件になることを確認する。

### 前提条件

- 2 回の問い合わせに対して、ハンドラーが 1 回目に `HND`（`Q100`、廃止なし）・`NRT` を返し、2 回目に `XXX` を `Q9`（廃止あり）と `Q8`（廃止なし）の 2 項目で返す
- `time.sleep` のパッチ。`new_client` に渡された `timeout_seconds` を記録

### 入力

- `fetch_wikidata(codes)`（501 件以上にして 2 回に分ける）

### 期待結果

- すべてのリクエストが `POST https://query.wikidata.org/sparql`、`Accept: application/sparql-results+json`、本文が `query=...` のフォーム、`User-Agent: flight-time-mcp-location-builder/1.0`
- `new_client` のタイムアウトが 120
- 戻り値のキーが `HND`・`NRT`・`XXX`、`XXX` は `Q8`（廃止なしを優先）

## UT-WD-006 Wikidata の取得に失敗する

- **ID**: UT-WD-006
- **観点**: 例外の発生
- **実行手段**: pytest
- **理由**: -

### 概要

リトライしても失敗するとき、`RuntimeError` が呼び出し元へ伝わる（`main` が終了コード 1 にする）ことを確認する。

### 前提条件

- ハンドラーが常に 500 を返す。`time.sleep` のパッチ

### 入力

- `fetch_wikidata(["HND"])`

### 期待結果

- `RuntimeError`（`Wikidata batch 1: giving up after retries`）が発生すること

### 3-9. extract_oag_codes（oag_codes.py）

## UT-ORC-001 空港コード・都市・国・出発便数の抽出

- **ID**: UT-ORC-001
- **観点**: 出力の正確性
- **実行手段**: pytest
- **理由**: -

### 概要

OAG の Parquet（ローカル）から、空港ごとに「出現回数が最も多い都市・国」と「除外後の出発便数」が `OagAirport` として得られることを確認する（設計 1-9）。

### 前提条件

- `oag-loader.md` の UT-OAG-060 の 7 行の Parquet（`HND`・`LEJ`・`LHR`・`NRT` の 4 空港、`NRT` は都市コードが食い違う）

### 入力

- `extract_oag_codes(<パス>, "ap-northeast-1")`

### 期待結果

- 戻り値が次の 4 件であること
  - `HND`: `OagAirport("HND", "TYO", "JP", 2)`
  - `LEJ`: `OagAirport("LEJ", "LEJ", "DE", 0)`（除外前の行にだけ現れ、出発便数は 0）
  - `LHR`: `OagAirport("LHR", "LON", "GB", 1)`
  - `NRT`: `OagAirport("NRT", "TYO", "JP", 3)`（`TYO` が 2 回、`NRT` が 1 回のため `TYO`）
- 外部通信が発生しないこと（ローカルパス）
- `install_extensions` を省略しても（既定 `False`）同じ結果になること（ローカルパスでは拡張を使わない）

## UT-ORC-002 取得の失敗と一時ディレクトリ

- **ID**: UT-ORC-002
- **観点**: 例外ハンドリング
- **実行手段**: pytest
- **理由**: -

### 概要

OAG ファイルがないとき `DataLoadError` が伝わること、および成功時・失敗時のどちらでも Python 側で一時ディレクトリを作らないことを確認する。S3 のデータは DuckDB（httpfs）が直接読む構成に変わり、ダウンロード用の一時ディレクトリは不要になった（設計 1-9、6-2）。

確認範囲は **Python の `tempfile` を通る一時ディレクトリだけ**である。DuckDB（C++）が内部で使う一時領域は `tempfile` を通らないため、このケースでは検出できず対象外とする。

### 前提条件

- `tempfile.tempdir` を `tmp_path` 配下の空ディレクトリに設定する（`monkeypatch`）

### 入力

- (a) `extract_oag_codes(str(tmp_path / "none.parquet"), "ap-northeast-1")`
- (b) UT-ORC-001 の正常な入力

### 期待結果

- (a) `DataLoadError`（`OAG file not found`）
- (a)(b) どちらも実行後に、設定した一時ディレクトリの中に `flight-time-mcp-b01-` で始まるディレクトリが作られていないこと（Python 側で一時ディレクトリを作らない）

## UT-ORC-003 install_extensions が OagLoader にキーワードで渡る（2026-12-13 追加）

- **ID**: UT-ORC-003
- **観点**: 組み合わせ
- **実行手段**: pytest
- **理由**: -

### 概要

`extract_oag_codes(uri, region, *, install_extensions=False)` が、`OagLoader(region, install_extensions=<値>)` をキーワード引数で生成して使うことを確認する。`install_extensions` 自体がキーワード専用であることも確認する（設計 2-3、6-2「拡張の入手」）。拡張の実際のインストールは `oag-loader.md`（UT-OAG-063〜066）の範囲で、ここでは引数の受け渡しだけを見る。

### 前提条件

- `flight_time_mcp.data.oag.OagLoader`（`oag_codes.py` が参照している名前）をモックに差し替える。`extract_location_codes` は空の結果（`airport_city_pairs=[]`、`departure_counts={}`）を返し、`prepare_source` は入力の URI をそのまま返す
- `DataStore().loading_cursor()` は実物を使う（外部通信なし）

### 入力

| ケース | 呼び出し |
|---|---|
| a | `extract_oag_codes("s3://b/k", "us-east-1")` |
| b | `extract_oag_codes("s3://b/k", "us-east-1", install_extensions=True)` |
| c | `extract_oag_codes("s3://b/k", "us-east-1", install_extensions=False)` |
| d | `extract_oag_codes("s3://b/k", "us-east-1", True)`（位置引数） |

### 期待結果

- a: `OagLoader` が 1 回、`("us-east-1", install_extensions=False)` で生成されること（既定は無効）
- b: `OagLoader` が 1 回、`("us-east-1", install_extensions=True)` で生成されること
- c: a と同じ（`install_extensions=False`）
- a〜c で `install_extensions` がキーワード引数として渡されること（`call_args.kwargs["install_extensions"]`）。`prepare_source` が URI `"s3://b/k"` で呼ばれ、その戻り値が `extract_location_codes` の読み込み元に渡されること
- d: `TypeError` が発生し、`OagLoader` が生成されないこと

## 4. 対象外・持ち越し

| 項目 | 扱い |
|---|---|
| 本物の OurAirports・Wikidata・OAG（S3）への接続と、取得結果の品質 | 外部サービスのため単体では行わない。`uv run python scripts/build_locations.py` を実行して出力 CSV を目視確認する（手動の運用手順） |
| DuckDB 内部の一時領域（スピルファイル等）が作られないこと | `tempfile` を通らず Python からは観測できないため、UT-ORC-002 の対象外 |
| 拡張（httpfs・aws）の実際のインストール・読み込み | 外部ネットワークが必要なため単体では確認しない。`OagLoader` の SQL の順序・ログは `oag-loader.md`（UT-OAG-062〜067）、引数の受け渡しは UT-REP-013・UT-ORC-003 で確認する |
| 本物の地点マスタ（`data/locations/*.csv`）の内容 | 総合テスト（利用シーン）で確認する |
| `manual_aliases.csv`（実データ）の内容の妥当性 | 作成時のレビューで確認する |
| SPARQL クエリ文そのものの構文 | 本物の Wikidata でしか検証できないため、手動実行の確認とする |
