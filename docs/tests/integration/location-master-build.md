# 結合テスト仕様書: 地点マスタ作成（B-01）とサーバーでの利用（location-master-build）

| 項目 | 内容 |
|---|---|
| 対象機能 | ローカルで動く MCP サーバー一式のうち、地点マスタ作成スクリプト（B-01）（`changes/20261201-local-mcp-server/tasklist.md`） |
| 入力設計書 | `docs/specs/basic-design.md` 0.4（4-2 B-01、5-2 FILE-02 / FILE-03、3-4 解決ルール）、`docs/specs/detailed-design.md` 0.3（1-9、2-3、2-4、6-5、6-6、7 章） |
| 作成日 | 2026-12-02 |
| ID 接頭辞 | `IT-LMB-nnn` |
| 共通テストデータ | `server-startup.md` の 4 章（DS-OAG、DS-LOC）。本書 4 章で B-01 専用のデータ（DS-MB）を追加する |

## 1. テスト方針

- 検証する連携の流れ: **`extract_oag_codes`（DS-OAG の除外前の全行と除外後の行）→ `fetch_ourairports` / `fetch_wikidata`（モック）→ `build_master`（名前の決定・別名の生成）→ 書き出し（`replace_master_files`、3 ファイルをまとめて置換）→ `LocationMasterLoader` でサーバーの DuckDB に読み込み → `LocationResolver` / MCP ツールで検索**。単体で担保済みの `build_master` の個別の規則を繰り返すのではなく、「各段のデータの受け渡しと、作ったファイルをサーバーが実際に読めて期待どおりに検索できること」に寄せる。
- 外部取得（OurAirports の CSV、Wikidata の SPARQL）は、実際のサービスには接続せず、`httpx.MockTransport` で返すレスポンスを固定する。本番の仕様（URL、メソッド、`Accept`、User-Agent、タイムアウト、リトライ間隔）に整合するモックとし、リクエスト内容をモック側で記録して検証する。
- リトライの待ち時間（2、4、8 秒）は、待機関数を差し替えて記録だけし、実際には待たない。
- 失敗時の方針（何も書き出さない、途中で失敗したら元のファイルへ戻す）を、既存ファイルのバイト列の比較で確認する。
- 対象外（総合テストまたは手動確認に持ち越し）: 実際の OurAirports・Wikidata・S3 に対する実行（件数・品質の目視確認）、`scripts/data/manual_aliases.csv` の実ファイルの内容の網羅。

## 2. テスト対象範囲

| 区分 | 内容 |
|---|---|
| 実接続する | `extract_oag_codes`（`flight_time_mcp.data.oag` の再利用部分を含む）、`build_master`、書き出し処理、`with_retry`、`LocationMasterLoader`、`normalize_text`、`LocationResolver`、`create_app`（IT-LMB-021 のみ） |
| モックにする | OurAirports（`https://davidmegginson.github.io/ourairports-data/airports.csv` の HTTP GET）、Wikidata（`https://query.wikidata.org/sparql` の HTTP POST）、リトライの待機（`sleep`）、S3（ローカルの Parquet を OAG の取得元として指定する） |
| 対象外 | 本物の外部サービス、Terraform、デプロイ |

## 3. テスト環境方針

- 実行手段はすべて `pytest`。外部ネットワークに接続しない（ソケット接続を禁止するフィクスチャを有効にし、モック以外の通信はテスト失敗にする）。AWS の認証情報は不要。
- 出力先は `tmp_path` 配下の一時ディレクトリ（実際の `data/locations/` は触らない）。一時ディレクトリは、置き換え元の一時ファイルと**同じファイルシステム**上であること（`os.replace` の前提）を確認する。
- `scripts/build_locations.py` の `main()` を呼ぶ。`main()` に、OAG の取得元（ローカルの Parquet のパス）、出力ディレクトリ、`manual_aliases.csv` のパス、`httpx` のトランスポート、待機関数を渡せる（または環境変数・引数で差し替えられる）ことを前提とする。差し替え口が未実装なら、テスト実装時に注入点を追加する。
- 標準出力は `capsys` で取得する。終了コードは `main()` の戻り値または `SystemExit` から取得する。
- 後始末: `tmp_path` は pytest が破棄する。モック・差し替えは `monkeypatch` で戻す。

## 4. テストデータ方針（DS-MB: B-01 専用）

OAG は `server-startup.md` の DS-OAG をそのまま使う。DS-OAG から抽出される空港は 7 つ（HND、NRT、LHR、HKG、SIN、JFK、CGO）。CGO は貨物専用で、除外後の行には現れないが、除外前の全行には現れる。除外後の出発便数は HND=9、NRT=5、HKG=8、JFK=1、LHR=0、SIN=0、CGO=0。

**OurAirports のモック CSV**（使う列: `iata_code`, `name`, `municipality`, `iso_country`, `type`）

| iata_code | name | municipality | iso_country | type |
|---|---|---|---|---|
| HND | Tokyo Haneda International Airport | Tokyo | JP | large_airport |
| HND | Old Haneda Field | Tokyo | JP | closed |
| NRT | Narita International Airport | Narita | JP | large_airport |
| LHR | Heathrow Airport | London | GB | large_airport |
| HKG | Hong Kong International Airport | Hong Kong | HK | large_airport |
| SIN | Singapore Changi Airport | Singapore | SG | large_airport |
| JFK | John F Kennedy International Airport | New York | US | large_airport |
| XXX | Unused Airfield | Nowhere | ZZ | small_airport |

CGO は含まない（OurAirports にない空港）。

**Wikidata のモック応答**（`application/sparql-results+json`。列: item、iata、labelJa、labelEn、altJa、altEn、cityLabelJa、cityLabelEn、dissolved）

| 空港 | 項目 | 日本語名 / 英語名 | 別名（日 / 英） | 就航都市（日 / 英） | 備考 |
|---|---|---|---|---|---|
| HND | Q1 | 東京国際空港 / Tokyo International Airport | 羽田空港 / Haneda Airport、`RJTT` | 東京 / Tokyo | |
| HND | Q99999 | 旧羽田 / Old Haneda | — | — | `dissolved` あり（廃止済み。選ばれないこと） |
| NRT | Q3 | 成田国際空港 / Narita International Airport | `RJAA`、`成`（1 文字） | 東京都 / Tokyo | 日本語都市名が HND と異なる（同数の多数決） |
| LHR | Q4 | ロンドン・ヒースロー空港 / Heathrow Airport | — | ロンドン / London | |
| HKG | Q5 | 香港国際空港 / Hong Kong International Airport | — | 香港 / Hong Kong | |
| SIN | Q6 | （日本語ラベルなし）/ Singapore Changi Airport | — | シンガポール / Singapore | 日本語の空港名がない |
| JFK | Q7 | ジョン・F・ケネディ国際空港 / John F. Kennedy International Airport | — | ニューヨーク郡 / New York County | 行政区画名 |

CGO は含まない。

**手作業の別名（`manual_aliases.csv`、列: kind, code, alias, lang, is_primary）**

| kind | code | alias | lang | is_primary |
|---|---|---|---|---|
| airport | HND | 羽田 | ja | false |
| airport | NRT | 成田 | ja | false |
| city | NYC | ニューヨーク | ja | true |
| city | LON | ロンドン | ja | false |

**追加データ（DS-MB-JKT）**: ジャカルタ用。`extract_oag_codes` の戻り値を直接組み立てる（空港 CGK と HLP、どちらも都市コード JKT、国 ID。OurAirports の `municipality` はどちらも `Jakarta`）。Wikidata の就航都市は両方とも `Jabodetabek`（語で行政区画と判定できない地域名）、手作業の別名に `city JKT Jakarta en true` を加える。

---

## 5. テストケース一覧

| ID | 観点 | 実行手段 | 内容 |
|---|---|---|---|
| IT-LMB-001 | バッチ-DB連携 | pytest | B-01 の全体（3 CSV の出力と `LocationMasterLoader` での読み込み） |
| IT-LMB-002 | バッチ-DB連携 | pytest | OAG からのコード抽出（除外前の全行）と出発便数（除外後） |
| IT-LMB-003 | データ形式整合性 | pytest | 都市名の決定（多数決・同数のときの便数・Wikidata の優先） |
| IT-LMB-004 | データ形式整合性 | pytest | 行政区画名のときの代替と手作業での補完 |
| IT-LMB-005 | 複数機能連携 | pytest | 都市の別名に入れる `municipality` は全空港で一致する場合だけ |
| IT-LMB-006 | データ形式整合性 | pytest | 空港の別名から除くもの |
| IT-LMB-007 | データ形式整合性 | pytest | 手作業の別名（追加・正式名の上書き） |
| IT-LMB-008 | データ形式整合性 | pytest | 別名の重複排除・出典の優先・正規化の一致 |
| IT-LMB-009 | 部分失敗 | pytest | OurAirports にない空港（名前を空にして収録、集計に出す） |
| IT-LMB-010 | 部分失敗 | pytest | Wikidata に日本語名がない空港 |
| IT-LMB-011 | データ形式整合性 | pytest | 同じ IATA コードが複数ある場合の選択 |
| IT-LMB-012 | データ形式整合性 | pytest | CSV の形式（ヘッダー・文字コード・空欄） |
| IT-LMB-013 | 外部サービス障害 | pytest | OurAirports の一時的な失敗からのリトライ成功 |
| IT-LMB-014 | 外部サービス障害 | pytest | OurAirports の失敗が続く場合は何も書き出さない |
| IT-LMB-015 | 外部サービス障害 | pytest | Wikidata の 429（`Retry-After`）への対応 |
| IT-LMB-016 | 外部サービス障害 | pytest | Wikidata の失敗が続く場合は何も書き出さない |
| IT-LMB-017 | API-外部サービス連携 | pytest | 外部リクエストの内容（URL・ヘッダー・タイムアウト） |
| IT-LMB-018 | API-外部サービス連携 | pytest | Wikidata への問い合わせの分割（500 件ずつ） |
| IT-LMB-019 | コミット/ロールバック | pytest | 3 ファイルの置き換え途中の失敗で元に戻る |
| IT-LMB-020 | 再処理整合性 | pytest | 再実行で既存ファイルを置き換え、同じ入力なら同じ出力 |
| IT-LMB-021 | 複数機能連携 | pytest | 作った地点マスタをサーバーが読み、検索できる |
| IT-LMB-022 | ログ・監査 | pytest | 標準出力の集計（件数・欠け・一覧） |

## IT-LMB-001 B-01 の全体と LocationMasterLoader での読み込み

- **ID**: IT-LMB-001
- **観点**: バッチ-DB連携
- **実行手段**: pytest
- **理由**: -

### 概要

DS-OAG と DS-MB を入力に B-01 を実行し、3 つの CSV が出力され、サーバーの `LocationMasterLoader` がそのまま読み込めることを確認する。

### 前提条件

- OurAirports・Wikidata のモックを用意している（4 章）
- 出力先は空の一時ディレクトリ

### 入力

- OAG: DS-OAG（ローカルの Parquet）
- 手作業の別名: 4 章の `manual_aliases.csv`

### 手順

1. `main()` を実行して終了コードを確認する
2. 出力ディレクトリのファイルを確認する
3. 空の DuckDB（メモリ上）に `LocationMasterLoader.load(conn, 出力ディレクトリ)` を実行する
4. 読み込んだ `airports` / `cities` / `location_aliases` の件数を確認する

### 期待結果

- 終了コード 0。出力ディレクトリに `airports.csv`、`cities.csv`、`aliases.csv` の 3 ファイルだけが存在し、一時ファイルが残らない
- `airports` が 7 行（HND、NRT、LHR、HKG、SIN、JFK、CGO）、`cities` が 6 行（TYO、LON、HKG、SIN、NYC、CGO）
- `LocationMasterLoader.load` が例外なく完了し、戻り値（空港数）が 7
- `airports.city_code` のすべてが `cities.city_code` に存在し、`location_aliases` の (`alias_norm`, `kind`, `code`) に重複がないこと（読み込み時の制約違反が起きない）

## IT-LMB-002 OAG からのコード抽出

- **ID**: IT-LMB-002
- **観点**: バッチ-DB連携
- **実行手段**: pytest
- **理由**: -

### 概要

収録対象の空港・都市・国は除外前の全行から取り、出発便数は除外後の行から数えることを確認する。

### 前提条件

- IT-LMB-001 と同じ

### 入力

- DS-OAG

### 手順

1. B-01 を実行する
2. 出力した `airports.csv` と `cities.csv` を読む

### 期待結果

- CGO（貨物専用で除外後の行にない空港）が `airports.csv` に存在し、`departure_flight_count=0`
- `departure_flight_count` が HND=9、NRT=5、HKG=8、JFK=1、LHR=0、SIN=0
- `country` が OAG の国コード（HND=JP、LHR=GB など）で、CGO の都市 `cities.csv` にも国が入っている
- 除外前の 7 空港以外（OurAirports のみにある XXX）が収録されないこと

## IT-LMB-003 都市名の決定

- **ID**: IT-LMB-003
- **観点**: データ形式整合性
- **実行手段**: pytest
- **理由**: -

### 概要

同じ都市コードに属する空港の都市名の候補から、多数決（同数なら便数の多い空港）で都市名が決まることを確認する。

### 前提条件

- IT-LMB-001 と同じ

### 入力

- TYO に属する HND（候補 日本語「東京」/ 英語「Tokyo」）と NRT（候補 日本語「東京都」/ 英語「Tokyo」）

### 手順

1. B-01 を実行する
2. `cities.csv` の TYO の行と、`aliases.csv` の都市 TYO の行を読む

### 期待結果

- TYO の `name_en` が `Tokyo`、`name_ja` が `東京`（日本語は 1 対 1 の同数で、出発便数の多い HND＝9 の候補が採用される。NRT＝5 の「東京都」ではない）
- 「東京都」が都市 TYO の別名（`kind=city`、`source=wikidata`）として入っていること（就航都市名の元の表記）
- LON、HKG、SIN の都市名が Wikidata の就航都市（`London`/`ロンドン`、`Hong Kong`/`香港`、`Singapore`/`シンガポール`）になること
- OurAirports の `municipality`（NRT の `Narita`）が都市名として使われないこと

## IT-LMB-004 行政区画名の代替と手作業での補完

- **ID**: IT-LMB-004
- **観点**: データ形式整合性
- **実行手段**: pytest
- **理由**: -

### 概要

Wikidata の就航都市が行政区画名のとき、英語は OurAirports の `municipality` に代え、日本語は使わず（手作業の別名の正式名で補完する）ことを確認する。

### 前提条件

- IT-LMB-001 と同じ。JFK の就航都市は「New York County」/「ニューヨーク郡」

### 入力

- 手作業の別名 `city NYC ニューヨーク ja true`

### 手順

1. 手作業の別名ありで B-01 を実行し、`cities.csv` の NYC の行を読む
2. 手作業の別名から NYC の行を除いて B-01 を再実行し、同じ行を読む

### 期待結果

- 手順 1: NYC の `name_en=New York`（行政区画名「New York County」ではなく OurAirports の `municipality`）、`name_ja=ニューヨーク`（手作業の `is_primary=true` による）
- 手順 2: NYC の `name_en=New York`、`name_ja` が空（「ニューヨーク郡」は使われない）
- どちらの場合も「New York County」と「ニューヨーク郡」が都市 NYC の別名（`source=wikidata`）として入っていること

## IT-LMB-005 都市の別名に入れる municipality

- **ID**: IT-LMB-005
- **観点**: 複数機能連携
- **実行手段**: pytest
- **理由**: -

### 概要

OurAirports の `municipality` は、都市に属する全空港で一致する場合だけ都市の別名にすること、その結果が検索でも正しく働く（「成田」「Narita」が NRT に解決される）ことを確認する。

### 前提条件

- DS-MB と DS-MB-JKT の 2 通りで B-01 を実行する

### 入力

- DS-MB: TYO の `municipality` は Tokyo（HND）と Narita（NRT）で不一致
- DS-MB-JKT: JKT の `municipality` は CGK・HLP とも Jakarta。Wikidata の就航都市名は Jabodetabek。手作業の正式名 `Jakarta`（`is_primary=true`）

### 手順

1. 各データで B-01 を実行する
2. `aliases.csv` の都市の別名を確認する
3. 生成した地点マスタを `LocationMasterLoader` で読み込み、`LocationResolver.search_locations` で `narita`、`jakarta`、`jabodetabek` を検索する

### 期待結果

- DS-MB: `narita` を都市 TYO の別名にする行がない。`search_locations(narita)` の候補が NRT（空港）の 1 件で、TYO は含まれない（NRT を指定できなくなる不具合の回帰確認）
- DS-MB-JKT: `jakarta` が都市 JKT の別名として入り、`jakarta` の検索で JKT（`type=city`）が 1 件返ること。都市名 `name_en` が `Jakarta`（手作業の正式名）で、`Jabodetabek` は別名として検索できること

## IT-LMB-006 空港の別名から除くもの

- **ID**: IT-LMB-006
- **観点**: データ形式整合性
- **実行手段**: pytest
- **理由**: -

### 概要

空港の別名に、空港コード・ICAO コードの形をしたもの、1 文字のもの、都市名（`municipality`）が入らないことを確認する。

### 前提条件

- IT-LMB-001 と同じ

### 入力

- Wikidata の別名 `RJTT`（HND）、`RJAA`（NRT）、`成`（NRT、1 文字）

### 手順

1. B-01 を実行する
2. `aliases.csv` の `kind=airport` の行を確認する

### 期待結果

- `rjtt`、`rjaa`、`成` が空港の別名にない
- 空港 HND の別名に `tokyo`（`municipality`）がない。空港 NRT の別名に `narita`（単独）がない
- 空港の別名に、正式名（英・日）、Wikidata の英語ラベルと別名（英・日）、手作業の別名が入っている（例: HND に `tokyo haneda international airport`、`東京国際空港`、`tokyo international airport`、`羽田空港`、`haneda airport`、`羽田`）

## IT-LMB-007 手作業の別名

- **ID**: IT-LMB-007
- **観点**: データ形式整合性
- **実行手段**: pytest
- **理由**: -

### 概要

`manual_aliases.csv` の行が、別名として追加され、`is_primary=true` なら正式名を上書きすることを確認する。

### 前提条件

- IT-LMB-001 と同じ

### 入力

- 4 章の `manual_aliases.csv`

### 手順

1. B-01 を実行する
2. `aliases.csv` と `cities.csv`、`airports.csv` を読む

### 期待結果

- `羽田`（HND）、`成田`（NRT）、`ロンドン`（都市 LON）が `source=manual` で別名に入っている
- `ニューヨーク` が NYC の `name_ja`（`is_primary=true` による）と、別名の両方に入っている
- `is_primary=false` の行は `name_ja` / `name_en` を変更しない（HND の `name_ja` は `東京国際空港` のまま）
- `aliases.csv` の `alias_norm` が `normalize_text(alias)` と一致する

## IT-LMB-008 別名の重複排除と正規化の一致

- **ID**: IT-LMB-008
- **観点**: データ形式整合性
- **実行手段**: pytest
- **理由**: -

### 概要

重複する別名では先に登録した出典（手作業 → 正式名 → Wikidata の別名）を残すこと、正規化がサーバーの照合と同じ関数であることを確認する。

### 前提条件

- IT-LMB-001 と同じ。LON の `ロンドン` が手作業と Wikidata の就航都市名の両方から生成される

### 入力

- 手作業の別名に全角・大文字を含む行（例: `airport,HND,ＨＡＮＥＤＡ,en,false`）を 1 行加える

### 手順

1. B-01 を実行する
2. `aliases.csv` から (`alias_norm`, `kind`, `code`) ごとの行数と `source` を調べる
3. 生成した地点マスタを読み込み、`search_locations(query=haneda)` と `search_locations(query=ＨＡＮＥＤＡ)` を呼ぶ

### 期待結果

- (`alias_norm`, `kind`, `code`) の重複が 0 件
- `ロンドン`（都市 LON）が 1 行で `source=manual`
- `ＨＡＮＥＤＡ` の `alias_norm` が `haneda`（NFKC・小文字化済み）
- 2 つの検索がどちらも HND（空港）を返し、同じ結果になること（B-01 とサーバーで正規化がずれない）

## IT-LMB-009 OurAirports にない空港

- **ID**: IT-LMB-009
- **観点**: 部分失敗
- **実行手段**: pytest
- **理由**: -

### 概要

OurAirports にない空港（CGO）が名前を空にして収録され、集計に出ることを確認する。

### 前提条件

- IT-LMB-001 と同じ

### 入力

- CGO は OurAirports にも Wikidata にもない

### 手順

1. B-01 を実行して標準出力を取得する
2. `airports.csv`、`cities.csv` の CGO の行を読む
3. `LocationMasterLoader` で読み込み、`airports` の CGO の行を SELECT する

### 期待結果

- `airports.csv` の CGO の `name_en` と `name_ja` が空、`departure_flight_count=0`、`city_code` が CGO の都市コード
- 標準出力の「OurAirports にない空港の一覧」に `CGO` が含まれること
- 読み込み後の DuckDB で CGO の `name_en` / `name_ja` が NULL であること

## IT-LMB-010 Wikidata に日本語名がない空港

- **ID**: IT-LMB-010
- **観点**: 部分失敗
- **実行手段**: pytest
- **理由**: -

### 概要

日本語名がない空港が、英語名だけで収録され、集計に数が出ることを確認する。

### 前提条件

- IT-LMB-001 と同じ（SIN の日本語ラベルなし）

### 入力

- SIN（`labelJa` なし）

### 手順

1. B-01 を実行して標準出力を取得する
2. `airports.csv` の SIN の行を読む

### 期待結果

- SIN の `name_en=Singapore Changi Airport`（OurAirports の名前）、`name_ja` が空
- 標準出力の「日本語名がない空港の数」に SIN が含まれる数（CGO も含めて 2 以上）が出ること
- 終了コード 0（日本語名がなくても失敗にならない）

## IT-LMB-011 同じ IATA コードが複数ある場合

- **ID**: IT-LMB-011
- **観点**: データ形式整合性
- **実行手段**: pytest
- **理由**: -

### 概要

OurAirports と Wikidata で同じ IATA コードの項目が複数あるとき、設計の優先順位で 1 件が選ばれることを確認する。

### 前提条件

- IT-LMB-001 と同じ（HND が OurAirports に 2 行〈large_airport と closed〉、Wikidata に 2 項目〈Q1 と、廃止日ありの Q99999〉）
- 追加として、Wikidata に同じ IATA コードで廃止日がない項目が 2 つある空港を 1 つ用意する（QID の番号が小さいほうが選ばれることの確認。コードは DS-OAG の空港から 1 つ使い、他の確認とは別の実行にする）

### 入力

- 上記のデータ

### 手順

1. B-01 を実行する
2. HND の空港名と別名を `airports.csv`、`aliases.csv` から読む
3. 追加データの空港について同じ確認をする

### 期待結果

- HND の `name_en` が `Tokyo Haneda International Airport`（`closed` の `Old Haneda Field` ではない）
- `旧羽田`、`old haneda` が HND の別名にない（廃止済みの Q99999 が使われない）
- 追加データの空港では、廃止日のない項目のうち QID の番号が小さい項目のラベルが使われる

## IT-LMB-012 CSV の形式

- **ID**: IT-LMB-012
- **観点**: データ形式整合性
- **実行手段**: pytest
- **理由**: -

### 概要

出力ファイルがサーバーの読み込みと整合する形式（FILE-02）であることを、バイト列と列名で確認する。

### 前提条件

- IT-LMB-001 と同じ

### 入力

- なし

### 手順

1. B-01 を実行する
2. 3 ファイルをバイト列で読む
3. ヘッダー行と全行を CSV として解析する

### 期待結果

- UTF-8 で BOM がなく、区切りがカンマ、1 行目がヘッダーであること
- ヘッダーが、`airports.csv`: `airport_code,city_code,country,name_en,name_ja,departure_flight_count`、`cities.csv`: `city_code,country,name_en,name_ja`、`aliases.csv`: `alias_norm,alias,kind,code,source`
- `airports.csv` の `airport_code`、`cities.csv` の `city_code` がそれぞれ一意で、`city_code` が英数字 3 文字、`country` が 2 文字
- `aliases.csv` の `kind` が `airport` / `city`、`source` が `ourairports` / `wikidata` / `manual` のいずれか
- 日本語（「東京」など）が文字化けせず、`「ニューヨーク」` のような全角中点・長音を含む値も保持される

## IT-LMB-013 OurAirports の一時的な失敗

- **ID**: IT-LMB-013
- **観点**: 外部サービス障害
- **実行手段**: pytest
- **理由**: -

### 概要

OurAirports の取得が 2 回失敗しても、3 回目で成功すれば完了し、リトライの間隔が設計どおりであることを確認する。

### 前提条件

- OurAirports のモックが、1・2 回目に HTTP 503 を返し、3 回目に正常な CSV を返す
- 待機関数を差し替えて、待機時間を記録する（実際には待たない）

### 入力

- 4 章のデータ

### 手順

1. B-01 を実行する
2. OurAirports のモックが受けたリクエスト回数と待機時間の記録を確認する
3. 出力ファイルを確認する

### 期待結果

- 終了コード 0 で、3 ファイルが出力される
- OurAirports への GET が 3 回、待機が 2 秒、4 秒の順で記録されている
- 出力は、1 回目で成功した場合（IT-LMB-001）と同じ内容

## IT-LMB-014 OurAirports の失敗が続く場合

- **ID**: IT-LMB-014
- **観点**: 外部サービス障害
- **実行手段**: pytest
- **理由**: -

### 概要

OurAirports の取得が最大回数失敗した場合、何も書き出さずに終了し、既存の地点マスタを壊さないことを確認する。

### 前提条件

- 出力ディレクトリに、既存の `airports.csv`、`cities.csv`、`aliases.csv`（DS-LOC をコピーしたもの）がある。バイト列を控えておく
- OurAirports のモックが常に HTTP 503（または接続エラー）を返す

### 入力

- 4 章のデータ

### 手順

1. B-01 を実行する
2. 終了コード、標準出力・標準エラー、出力ディレクトリを確認する
3. Wikidata のモックへのリクエスト有無を確認する

### 期待結果

- 終了コード 1
- 既存の 3 ファイルがバイト単位で変わっていないこと。一時ファイル・一時ディレクトリが残っていないこと
- リトライが最大 3 回で打ち切られ、待機が 2 秒、4 秒（および設計どおりの回数）で記録されていること
- 失敗の理由が標準出力または標準エラーに出ること

## IT-LMB-015 Wikidata の 429 への対応

- **ID**: IT-LMB-015
- **観点**: 外部サービス障害
- **実行手段**: pytest
- **理由**: -

### 概要

Wikidata が 429 と `Retry-After` を返したとき、その指示に従って待ってから再試行することを確認する。

### 前提条件

- Wikidata のモックが、1 回目に HTTP 429（`Retry-After: 7`）を返し、2 回目に正常な応答を返す
- 待機関数を差し替えて記録する

### 入力

- 4 章のデータ

### 手順

1. B-01 を実行する
2. 待機の記録とリクエスト回数を確認する

### 期待結果

- 終了コード 0
- 待機が 7 秒で記録される（既定の 2 秒ではなく `Retry-After` に従う）
- Wikidata への POST が 2 回

## IT-LMB-016 Wikidata の失敗が続く場合

- **ID**: IT-LMB-016
- **観点**: 外部サービス障害
- **実行手段**: pytest
- **理由**: -

### 概要

OurAirports は成功し、Wikidata が失敗し続けた場合も、何も書き出さないことを確認する（片方だけ取れた状態で出力しない）。

### 前提条件

- IT-LMB-014 と同じ既存ファイル。OurAirports のモックは正常、Wikidata のモックは常に HTTP 500

### 入力

- 4 章のデータ

### 手順

1. B-01 を実行する
2. 出力ディレクトリと終了コードを確認する

### 期待結果

- 終了コード 1
- 既存の 3 ファイルがバイト単位で変わっていない。新しいファイルや一時ファイルが残らない
- Wikidata への POST が最大 3 回で打ち切られる

## IT-LMB-017 外部リクエストの内容

- **ID**: IT-LMB-017
- **観点**: API-外部サービス連携
- **実行手段**: pytest
- **理由**: -

### 概要

外部サービスに送るリクエストが設計の仕様（URL、メソッド、ヘッダー、タイムアウト）と一致し、個人を特定できる情報を含まないことを確認する。

### 前提条件

- モックがリクエストの URL・メソッド・ヘッダー・ボディ・タイムアウト設定を記録する
- 実行環境の環境変数に、ダミーのユーザー名・メールアドレス・ホスト名を設定しておく

### 入力

- 4 章のデータ

### 手順

1. B-01 を実行する
2. 記録されたリクエストを確認する

### 期待結果

- OurAirports: `GET https://davidmegginson.github.io/ourairports-data/airports.csv`、タイムアウト 60 秒
- Wikidata: `POST https://query.wikidata.org/sparql`、`Accept: application/sparql-results+json`、`User-Agent: flight-time-mcp-location-builder/1.0`、タイムアウト 120 秒。クエリに IATA 空港コードのプロパティ（P238）、就航都市（P931）、廃止日（P576）が含まれる
- どのリクエストのヘッダー・ボディにも、ダミーのユーザー名・メールアドレス・ホスト名が含まれない
- モック以外への通信が発生しない

## IT-LMB-018 Wikidata への問い合わせの分割

- **ID**: IT-LMB-018
- **観点**: API-外部サービス連携
- **実行手段**: pytest
- **理由**: -

### 概要

OAG の空港が多いとき、IATA コードを 500 件ずつに分けて問い合わせ、結果が統合されることを確認する。

### 前提条件

- `extract_oag_codes` の戻り値を直接組み立て、空港 1,200 件（合成のコード。`AAA` 〜 の 3 文字の組み合わせ）を渡す
- Wikidata のモックが、`VALUES` に含まれるコードごとに 1 行ずつ返す

### 入力

- 上記の 1,200 空港

### 手順

1. B-01 の取得・統合の部分を実行する
2. Wikidata のモックが受けたリクエストの `VALUES` の件数を確認する
3. 出力した `airports.csv` の件数を確認する

### 期待結果

- Wikidata への問い合わせが 3 回で、`VALUES` の件数が 500、500、200
- `airports.csv` が 1,200 行で、どの空港も欠けていないこと

## IT-LMB-019 置き換え途中の失敗

- **ID**: IT-LMB-019
- **観点**: コミット/ロールバック
- **実行手段**: pytest
- **理由**: -

### 概要

3 ファイルを置き換える途中で失敗した場合に、元のファイルへ戻り、新旧が混在しないことを確認する。

### 前提条件

- 出力ディレクトリに既存の 3 ファイル（DS-LOC のコピー）がある。バイト列を控えておく
- `os.replace` を差し替え、2 番目のファイルの置き換えで例外を投げる

### 入力

- 4 章のデータ（外部取得は成功する）

### 手順

1. B-01 を実行する
2. 置き換えの呼び出し記録、終了コード、出力ディレクトリを確認する

### 期待結果

- 終了コードが 0 以外
- 3 ファイルすべてが、置き換え前のバイト列と一致すること（新しいファイルが 1 つも残らない）
- 一時ファイル・一時ディレクトリが出力ディレクトリに残らないこと
- 置き換えの対象と一時ファイルが同じファイルシステム上（一時ファイルが出力先と同じディレクトリ配下）であること

## IT-LMB-020 再実行

- **ID**: IT-LMB-020
- **観点**: 再処理整合性
- **実行手段**: pytest
- **理由**: -

### 概要

既存ファイルがある状態で再実行しても正しく置き換えられ、同じ入力なら同じ出力になること（冪等）を確認する。

### 前提条件

- 出力ディレクトリに、IT-LMB-001 の実行結果が入っている

### 入力

- 同じ入力（DS-OAG、DS-MB）、続けて Wikidata の応答の一部を変えた入力（SIN の日本語ラベルを追加）

### 手順

1. 同じ入力で B-01 を再実行し、3 ファイルのバイト列を前回と比較する
2. 応答を変えて再実行し、SIN の行を確認する

### 期待結果

- 手順 1: 3 ファイルとも前回とバイト単位で一致する（出力の並び順が決まっていること）
- 手順 2: SIN の `name_ja` が追加した日本語名に変わり、他の行は変わらない
- どちらも一時ファイルが残らない

## IT-LMB-021 作った地点マスタをサーバーが読んで検索できる

- **ID**: IT-LMB-021
- **観点**: 複数機能連携
- **実行手段**: pytest
- **理由**: -

### 概要

B-01 が出力した地点マスタを `LOCATIONS_DIR` に指定してサーバーを起動し、MCP クライアントから期待どおりに地点を検索できること、`flights` と整合することを確認する。

### 前提条件

- IT-LMB-001 の出力ディレクトリを `LOCATIONS_DIR` にして `create_app`（DS-OAG を使用）を起動する

### 入力

- `search_locations`（`東京`、`羽田`、`成田`、`narita`、`ロンドン`、`ニューヨーク`、`香港`、`CGO`）、`search_flights(origin=東京, destination=ロンドン)`

### 手順

1. アプリを起動して READY まで待つ。起動ログを取得する
2. 各 `search_locations` を呼ぶ
3. `search_flights` を呼ぶ

### 期待結果

- READY になり、`master_mismatch` の WARNING が出ない（DS-OAG の空港コードがすべて地点マスタにある）
- `東京` → TYO（`type=city`）、`羽田` → HND、`成田` → NRT（TYO ではない）、`narita` → NRT、`ロンドン` → LON、`ニューヨーク` → NYC、`香港` → HKG、`CGO` → 空港 CGO（名前が空でも `name_en` / `name_ja` が null で返る）
- `search_locations(HND)` の `departure_flight_count` が 9（地点マスタの値）で、`flights` テーブルの HND 発の行数（9）と一致すること
- `search_flights(東京, ロンドン)` が `total_count=5` で成功すること（B-01 で作った地点マスタで地点が解決され、IT-MCP-005 と同じ結果）

## IT-LMB-022 標準出力の集計

- **ID**: IT-LMB-022
- **観点**: ログ・監査
- **実行手段**: pytest
- **理由**: -

### 概要

B-01 の終了時に、件数と欠けの集計が標準出力に表示されることを確認する。

### 前提条件

- IT-LMB-001 と同じ

### 入力

- 4 章のデータ

### 手順

1. B-01 を実行して標準出力を取得する

### 期待結果

- 空港数 7、都市数 6、別名の件数が表示される（別名の件数は `aliases.csv` の行数と一致する）
- 日本語名がない空港の数（SIN と CGO で 2）、日本語名がない都市の数（CGO で 1 以上）が表示される
- OurAirports にない空港の一覧に `CGO` だけが出る
- 標準出力に、外部サービスの応答の本文全体や個人を特定できる情報が出力されない
