# 詳細設計書: flight-time-mcp

| 項目 | 内容 |
|---|---|
| 版 | 0.3（実装・コードレビュー対応を反映。2026-12-02） |
| 作成日 | 2026-12-01 |
| 入力資料 | `docs/specs/requirements-definition.md`（0.3）、`docs/specs/basic-design.md`（0.4）、`docs/specs/api/openapi.yaml` |
| ステータス | 承認済み（2026-12-01） |

### 標準構成からの変更

| セクション | 扱い |
|---|---|
| 画面遷移・コンポーネント設計 | 画面がないため省略 |
| 7. テスト方針 | プロジェクト初期化スキルの構成に合わせて追加 |
| 8. インフラ（Terraform）詳細 | 基本設計で決めた AWS 構成を実装できる粒度にするため追加 |

---

## 1. 処理シーケンス

### 1-1. 起動とデータ読み込み

HTTP の待ち受けを先に始め、データはバックグラウンドで読み込む。読み込みが終わるまでは `/health` と `/mcp` が 503 を返す。

```mermaid
sequenceDiagram
  participant ECS as ECS
  participant Main as __main__
  participant App as Starlette app<br/>(lifespan)
  participant Loader as DataLoader<br/>(別スレッド)
  participant S3 as S3
  participant Store as DataStore<br/>(DuckDB)

  ECS->>Main: コンテナ起動（MCP_API_KEY を環境変数に注入済み）
  Main->>Main: Settings を読み込む
  alt MCP_API_KEY がない
    Main->>Main: CRITICAL ログ、終了コード 1
  end
  Main->>App: uvicorn.run(create_app(settings))
  App->>App: session_manager.run() を開始
  App->>Loader: asyncio.to_thread(loader.run)
  Note over App: ここから HTTP を受け付ける<br/>store.state = LOADING → /health は 503
  Loader->>Store: httpfs・aws 拡張を LOAD、HTTP のタイムアウトを設定、<br/>CREATE SECRET（credential_chain = タスクロールの認証情報）
  Loader->>S3: DuckDB の httpfs が Parquet を直接読む（HEAD・Range GET。ダウンロードしない）
  S3-->>Store: Parquet のメタデータ・列データ
  Loader->>Store: OAG 生データを読み込み、列数（53）を確認
  Loader->>Store: CREATE TABLE flights ...（除外条件・型変換、4-2）
  Loader->>Store: 地点マスタ CSV を読み込み（airports / cities / location_aliases）
  Loader->>Store: 索引を作成、整合性を確認、件数を集計
  Loader->>Store: state = READY、data_date を設定
  Loader-->>App: 完了（INFO data_loaded）
  Note over App: /health は 200 → ALB がターゲットを正常と判定
  alt 読み込み失敗（S3 エラー、列数不一致、CSV がないなど）
    Loader-->>App: 例外
    App->>Store: state = FAILED
    App->>App: CRITICAL data_load_failed → 自プロセスへ SIGTERM
    Note over ECS: タスク終了 → ECS が新しいタスクを起動
  end
```

### 1-2. リクエスト共通処理（認証・準備確認・ログ）

```mermaid
sequenceDiagram
  actor Agent as エージェント
  participant CF as CloudFront
  participant ALB as 内部 ALB
  participant Ctx as RequestContext<br/>Middleware
  participant Auth as ApiKeyAuth<br/>Middleware
  participant Ready as Readiness<br/>Middleware
  participant MCP as MCPServer<br/>(/mcp)
  participant Tool as ツール関数<br/>(server.py)
  participant Svc as サービス<br/>(別スレッド)

  Agent->>CF: POST /mcp（Authorization: Bearer ...）
  CF->>ALB: 転送（キャッシュなし）
  ALB->>Ctx: HTTP 8000
  Ctx->>Ctx: request_id = uuid4() を contextvar に設定
  Ctx->>Auth: 次へ
  alt パスが /health
    Auth->>Ready: 認証をスキップ
  else Authorization が不一致・なし
    Auth-->>Ctx: 401（WARNING auth_failed）
  end
  Auth->>Ready: 次へ
  alt パスが /health 以外 かつ state != READY
    Ready-->>Ctx: 503 not_ready
  end
  Ready->>MCP: 次へ
  MCP->>MCP: JSON-RPC 解析、入力を JSON Schema で検証
  alt 入力スキーマ違反
    MCP-->>Ctx: 200（result.isError = true）
  end
  MCP->>Tool: ツール関数を呼ぶ
  Tool->>Svc: anyio.to_thread.run_sync(サービスのメソッド)
  Svc-->>Tool: 結果モデル
  Tool->>Tool: INFO tool_call（tool, arguments, status, result_count, duration_ms）
  Tool-->>MCP: 結果モデル（structuredContent ＋ content）
  MCP-->>Ctx: 200（JSON-RPC レスポンス）
  Ctx-->>Agent: レスポンス（X-Request-ID ヘッダー付き）
```

ツール関数での例外の扱い:

| 例外 | ツール関数の動作 | ログ |
|---|---|---|
| `InvalidArgumentError` | `ToolError(メッセージ)` を投げ直す → `isError: true` | INFO `tool_call`（`status=invalid_argument`） |
| `DataNotReadyError` | `ToolError(MSG-E003)` | WARNING `tool_call` |
| その他の例外 | `ToolError("Internal error. request_id=...")` | ERROR `tool_error`（スタックトレース付き） |

### 1-3. search_flights（F-01 区間の便一覧）

```mermaid
sequenceDiagram
  participant Tool as search_flights<br/>(server.py)
  participant FS as FlightService
  participant LR as LocationResolver
  participant DB as DuckDB cursor

  Tool->>FS: search_flights(origin, destination, include_stops, carrier, limit)
  FS->>FS: 入力の検証（carrier の形式など）
  FS->>LR: resolve(origin)
  LR->>DB: 地点の照合（1-6）
  LR-->>FS: Resolution（status, ResolvedLocation）
  FS->>LR: resolve(destination)
  LR-->>FS: Resolution
  alt どちらかが ok 以外
    FS-->>Tool: SearchFlightsResult（status = location_not_found / ambiguous_location、flights = []）
  end
  FS->>DB: SQL-F01（4-4）origin_airports, destination_airports, include_stops, carrier, limit
  DB-->>FS: 行（total_count を含む）
  FS->>FS: row_to_flight() で Flight に変換
  alt 0 件 かつ include_stops = false
    FS->>FS: note = MSG-N001（直行便なし）
  end
  FS-->>Tool: SearchFlightsResult（status = ok）
```

### 1-4. get_flight_time（F-02 区間の飛行時間）

```mermaid
sequenceDiagram
  participant Tool as get_flight_time
  participant FS as FlightService
  participant LR as LocationResolver
  participant DB as DuckDB cursor

  Tool->>FS: get_flight_time(origin, destination)
  FS->>LR: resolve(origin), resolve(destination)
  LR-->>FS: Resolution ×2
  alt どちらかが ok 以外
    FS-->>Tool: FlightTimeResult（status ≠ ok、集計項目は null）
  end
  FS->>DB: SQL-F02a 空港ペアごとの集計（直行便のみ）
  DB-->>FS: AirportPairStat の行
  FS->>DB: SQL-F02b 全体の集計（件数・最短・最長・中央値）
  DB-->>FS: 1 行
  alt 直行便 0 件
    FS-->>Tool: FlightTimeResult（nonstop_flight_count = 0、集計 null、note = MSG-N001）
  end
  FS->>DB: SQL-F02c 最短の便
  DB-->>FS: 1 行
  FS-->>Tool: FlightTimeResult（status = ok）
```

### 1-5. search_locations（F-03 地点検索）

```mermaid
sequenceDiagram
  participant Tool as search_locations
  participant LR as LocationResolver
  participant DB as DuckDB cursor

  Tool->>LR: search_locations(query, limit)
  LR->>LR: normalize_text(query)。空なら InvalidArgumentError
  LR->>DB: 照合（1-6 のアクティビティ図）
  DB-->>LR: 候補
  LR->>LR: 空港と都市の統合、並べ替え、limit で切る
  LR-->>Tool: SearchLocationsResult（status = ok、candidates）
```

### 1-6. 地点の照合（LocationResolver、アクティビティ図）

`search_locations()` と `resolve()` が共通で使う `_match(query)` の処理。

```mermaid
flowchart TD
  Start([開始: 入力文字列]) --> Norm[normalize_text:<br/>NFKC → 空白の正規化 → 前後の空白除去 → casefold]
  Norm --> Empty{空文字?}
  Empty -->|はい| Err[InvalidArgumentError<br/>MSG-E001]
  Empty -->|いいえ| IsCode{英字 3 文字?<br/>^[a-z]{3}$}
  IsCode -->|はい| City{cities に<br/>city_code = 大文字 がある?}
  City -->|はい| RetCity[候補: その都市<br/>match = code]
  City -->|いいえ| Apt{airports に<br/>airport_code = 大文字 がある?}
  Apt -->|はい| RetApt[候補: その空港<br/>match = code]
  Apt -->|いいえ| Exact
  IsCode -->|いいえ| Exact[完全一致:<br/>alias_norm = q]
  Exact --> E1{1 件以上?}
  E1 -->|はい| Manual{手作業の別名<br/>source = manual で<br/>当たった候補がある?}
  Manual -->|はい| KeepManual[手作業の別名で<br/>当たった候補だけ残す]
  Manual -->|いいえ| Merge
  KeepManual --> Merge
  E1 -->|いいえ| Prefix[前方一致:<br/>starts_with alias_norm, q]
  Prefix --> P1{1 件以上?}
  P1 -->|はい| Merge
  P1 -->|いいえ| Partial[部分一致:<br/>contains alias_norm, q<br/>※ q が 2 文字以上のときのみ]
  Partial --> Merge
  Merge[(kind, code) で重複除去 →<br/>都市候補に属する空港候補を削除]
  Merge --> Sort[並べ替え:<br/>match の順位 → 便数の多い順 → コード順]
  RetCity --> Done
  RetApt --> Done
  Sort --> Done([候補一覧を返す])
```

`resolve()` は候補の数で `status` を決める（基本設計 3-4）。0 件 → `location_not_found`、1 件 → `ok`、2 件以上 → `ambiguous_location`（`candidates` に上位 10 件）。

部分一致を 2 文字以上に限るのは、1 文字（例: 「東」）で大量に当たるのを防ぐため。

手作業の別名を優先するのは**完全一致の段階だけ**（要件 4-0「同名の地点」）。例: 「ロンドン」は LON（手作業の別名）と YXU（Wikidata）に完全一致するが、LON だけを残す。前方一致・部分一致では絞らない（例: `search_locations("new")` は NYC だけでなく DEL・DOH なども返す）。手作業の別名かどうかは、SQL-LOC03 の `manual_hit` 列（`bool_or(source = 'manual')`）で判定する。

### 1-7. find_connections（O-01 乗り継ぎルート探索）

```mermaid
sequenceDiagram
  participant Tool as find_connections
  participant CS as ConnectionService
  participant LR as LocationResolver
  participant DB as DuckDB cursor

  Tool->>CS: find_connections(origin, destination, min, max, limit)
  CS->>CS: min_connection_minutes ≤ max_connection_minutes を確認<br/>（違反なら InvalidArgumentError MSG-E002）
  CS->>LR: resolve(origin), resolve(destination)
  LR-->>CS: Resolution ×2
  alt どちらかが ok 以外
    CS-->>Tool: FindConnectionsResult（status ≠ ok、routes = []）
  end
  alt 出発地と到着地の空港が重なる
    CS-->>Tool: InvalidArgumentError MSG-E004
  end
  CS->>DB: SQL-C01（4-4）
  DB-->>CS: ルートの行（total_count を含む）
  CS->>CS: Route に変換（各区間は row_to_flight）
  CS->>DB: SQL-F02b と同じ条件で直行便の有無を確認
  alt 直行便がある
    CS->>CS: note = MSG-N002
  else ルート 0 件
    CS->>CS: note = MSG-N003
  end
  CS-->>Tool: FindConnectionsResult（status = ok）
```

### 1-8. ヘルスチェック

```mermaid
sequenceDiagram
  participant ALB as 内部 ALB
  participant H as health ハンドラー
  participant Store as DataStore

  ALB->>H: GET /health（認証なし）
  H->>Store: state, data_date, 件数
  alt state = READY
    H-->>ALB: 200 {status: ok, data_date, flight_rows, location_rows}
  else LOADING
    H-->>ALB: 503 {status: loading}
  else FAILED
    H-->>ALB: 503 {status: error}
  end
```

### 1-9. 地点マスタ作成（B-01、アクティビティ図）

```mermaid
flowchart TD
  Start([開始: uv run python scripts/build_locations.py]) --> Oag[S3 から OAG を取得<br/>OagLoader を再利用]
  Oag --> Codes[除外前の全行から 空港コード→都市コード・国 を抽出<br/>除外後の行から 空港ごとの出発便数 を集計]
  Codes --> OA[OurAirports airports.csv を取得<br/>失敗時 最大 3 回リトライ（2, 4, 8 秒）]
  OA --> WD[Wikidata SPARQL を実行<br/>失敗時 最大 3 回リトライ]
  WD --> Fail{取得失敗?}
  Fail -->|はい| Abort([何も書き出さずに終了コード 1])
  Fail -->|いいえ| JoinA[空港ごとに名前を決める<br/>name_en: OurAirports.name → Wikidata 英語ラベル<br/>name_ja: Wikidata 日本語ラベル]
  JoinA --> JoinC[都市ごとに名前を決める<br/>属する空港の都市名の多数決<br/>同数なら便数の多い空港の都市名<br/>英語: Wikidata 就航都市 → 行政区画名なら municipality<br/>日本語: Wikidata 就航都市（行政区画名は使わない）]
  JoinC --> Manual[manual_aliases.csv を適用<br/>is_primary = true は正式名を上書き]
  Manual --> Alias[別名を生成:<br/>空港 = 正式名 英日 ＋ Wikidata 別名 英日 ＋ 手作業<br/>都市 = 正式名 英日 ＋ Wikidata 就航都市名の元の表記 ＋ 手作業<br/>＋ 全空港で一致する municipality]
  Alias --> Write[出力先と同じファイルシステムの<br/>一時ディレクトリに 3 つの CSV を書き出し]
  Write --> Move[3 ファイルを os.replace で置き換え<br/>途中で失敗したら元に戻す]
  Move --> Report[集計を表示:<br/>件数、日本語名がない空港・都市の数、<br/>OurAirports にない空港の一覧]
  Report --> End([終了])
```

空港の別名に都市名（OurAirports の `municipality`）を**入れない**。入れると、例えば「成田」が都市 `TYO` の別名と空港 `NRT` の両方に当たり、統合によって都市 `TYO`（HND を含む）に解決されてしまうため。同じ理由で、都市の別名に `municipality` を入れるのは、**都市に属する全空港の `municipality` が一致する場合だけ**にする（例: JKT は CGK・HLP とも Jakarta → 入れる。TYO は Tokyo と Narita で不一致 → 入れない）。

行政区画名の判定（`scripts/locations_builder/merge.py`）:

| 言語 | 行政区画名とみなす条件 | 例 |
|---|---|---|
| 英語 | `county` `municipality` `region` `district` `prefecture` `province` `regency` `governorate` `oblast` `metropolitan` `statistical area` `department` `borough` `parish` `census area` を単語として含む | Erie County、Bangkok Metropolitan Region |
| 日本語 | 末尾が「郡」「県」「州」「都市圏」「首都圏」「地方」「地域」「行政区」 | エリー郡 |

語で判定できない地域名（例: Jabodetabek）は、`municipality` の別名と `manual_aliases.csv` の正式名で補う。

---

## 2. クラス設計

### 2-1. クラス図（サーバー）

```mermaid
classDiagram
  direction LR

  class Settings {
    +mcp_api_key: SecretStr
    +oag_parquet_uri: str
    +aws_region: str
    +locations_dir: Path
    +host: str
    +port: int
    +log_level: str
    +duckdb_memory_limit: str
    +duckdb_install_extensions: bool
    +public_dict() dict
  }

  class DataStore {
    -_conn: DuckDBPyConnection
    -_snapshot: StoreSnapshot
    +snapshot() StoreSnapshot
    +is_ready: bool
    +data_date: date | None
    +cursor() ContextManager~DuckDBPyCursor~
    +loading_cursor() ContextManager~DuckDBPyCursor~
    +mark_ready(stats: LoadStats) void
    +mark_failed() void
  }
  class StoreSnapshot {
    +state: StoreState
    +data_date: date | None
    +flight_rows: int
    +location_rows: int
  }

  class DataLoader {
    -settings: Settings
    -oag: OagLoader
    -master: LocationMasterLoader
    +run(store: DataStore) LoadStats
  }
  class OagLoader {
    -aws_region: str
    -install_extensions: bool
    +prepare_source(cur, uri: str) str
    -_load_extensions(cur) void
    +load_flights(cur, source: str) FlightsBuildStats
    +extract_location_codes(cur, source: str) OagLocationCodes
    -_load_raw(cur, source: str) void
    -_build_flights(cur) FlightsBuildStats
  }
  class LocationMasterLoader {
    +load(conn, directory: Path) int
  }

  class LocationResolver {
    -store: DataStore
    +search_locations(query: str, limit: int) SearchLocationsResult
    +resolve(text: str, field: str) Resolution
    -_match(cur, q: str) list~LocationCandidate~
  }
  class FlightService {
    -store: DataStore
    -resolver: LocationResolver
    +search_flights(...) SearchFlightsResult
    +get_flight_time(origin, destination) FlightTimeResult
  }
  class ConnectionService {
    -store: DataStore
    -resolver: LocationResolver
    +find_connections(...) FindConnectionsResult
  }

  class RouteResolution {
    +origin: Resolution
    +destination: Resolution
    +data_date: date | None
    +status: ResultStatus
    +is_resolved: bool
    +note: str
    +result_fields() dict
    +unresolved_fields() dict
  }

  class ToolRuntime {
    +store: DataStore
    +flight_service: FlightService
    +connection_service: ConnectionService
    +resolver: LocationResolver
    +call(tool, args, fn) Result
  }

  DataLoader --> OagLoader
  DataLoader --> LocationMasterLoader
  DataLoader --> DataStore : 書き込み
  DataStore --> StoreSnapshot
  FlightService ..> RouteResolution : resolve_route()
  ConnectionService ..> RouteResolution : resolve_route()
  LocationResolver --> DataStore
  FlightService --> LocationResolver
  FlightService --> DataStore
  ConnectionService --> LocationResolver
  ConnectionService --> DataStore
  ToolRuntime --> FlightService
  ToolRuntime --> ConnectionService
  ToolRuntime --> LocationResolver
```

### 2-2. クラス図（結果モデル、pydantic）

```mermaid
classDiagram
  class ResultBase {
    +status: ResultStatus
    +data_date: date
    +note: str
  }
  class RouteResultBase {
    +origin: ResolvedLocation
    +destination: ResolvedLocation
  }
  class SearchFlightsResult {
    +total_count: int
    +flights: list~Flight~
  }
  class FlightTimeResult {
    +nonstop_flight_count: int
    +min_duration_minutes: int | None
    +max_duration_minutes: int | None
    +median_duration_minutes: int | None
    +fastest_flight: Flight | None
    +by_airport_pair: list~AirportPairStat~
  }
  class SearchLocationsResult {
    +candidates: list~LocationCandidate~
  }
  class FindConnectionsResult {
    +total_count: int
    +routes: list~Route~
  }
  class Flight {
    +carrier: str
    +flight_number: str
    +origin_airport: str
    +origin_terminal: str | None
    +destination_airport: str
    +destination_terminal: str | None
    +departure_time: str
    +arrival_time: str
    +arrival_day_offset: int
    +duration_minutes: int
    +stops: int
    +via_airports: list~str~
    +aircraft: str
    +distance_miles: int | None
    +codeshares: list~str~
  }
  class Route {
    +first_leg: Flight
    +second_leg: Flight
    +connection_airport: str
    +connection_minutes: int
    +total_duration_minutes: int
    +departure_time: str
    +arrival_time: str
    +arrival_day_offset: int
  }
  class ResolvedLocation {
    +input: str
    +type: LocationType | None
    +code: str | None
    +name_en: str | None
    +name_ja: str | None
    +airports: list~str~
    +candidates: list~LocationCandidate~
  }
  class LocationCandidate {
    +type: LocationType
    +code: str
    +city_code: str
    +name_en: str | None
    +name_ja: str | None
    +country: str
    +airports: list~str~
    +departure_flight_count: int
    +match: MatchType
  }
  class AirportPairStat {
    +origin_airport: str
    +destination_airport: str
    +nonstop_flight_count: int
    +min_duration_minutes: int
    +max_duration_minutes: int
    +median_duration_minutes: int
  }
  class Resolution {
    +status: ResultStatus
    +location: ResolvedLocation
  }

  ResultBase <|-- RouteResultBase
  ResultBase <|-- SearchLocationsResult
  RouteResultBase <|-- SearchFlightsResult
  RouteResultBase <|-- FlightTimeResult
  RouteResultBase <|-- FindConnectionsResult
  SearchFlightsResult --> Flight
  FlightTimeResult --> Flight
  FlightTimeResult --> AirportPairStat
  FindConnectionsResult --> Route
  Route --> Flight
  RouteResultBase --> ResolvedLocation
  ResolvedLocation --> LocationCandidate
  SearchLocationsResult --> LocationCandidate
```

`Resolution` は内部用（ツールの出力には含めない）。

### 2-3. クラス・モジュール一覧

パッケージのルートは `src/flight_time_mcp/`。

| クラス / 関数 | モジュール | 責務 | 主な依存 |
| --- | --- | --- | --- |
| `main()` | `__main__.py` | 設定の読み込み、ログ設定、uvicorn の起動 | `Settings`, `create_app` |
| `Settings` | `config.py` | 環境変数の読み込みと検証（pydantic-settings）。`public_dict()` はログに出してよい設定値を返す（API キーを除き、OAG の場所は `mask_uri` で伏せる） | — |
| `create_app()` | `app.py` | Starlette アプリの組み立て（ルート、ミドルウェア、lifespan） | `build_mcp`, ミドルウェア, `DataLoader` |
| `build_mcp()` | `server.py` | `MCPServer` を作り、4 つのツールを登録する。ツール関数は `ToolRuntime.call` を呼ぶだけ | `ToolRuntime` |
| `ToolRuntime` | `server.py` | ツール呼び出しの共通処理（スレッド実行、計測、ログ、例外の変換） | サービス 3 つ |
| `RequestContextMiddleware` | `middleware.py` | リクエスト ID の採番、`X-Request-ID` の付与 | `logging_setup.request_id_var` |
| `ApiKeyAuthMiddleware` | `middleware.py` | Bearer API キーの検証（`/health` を除く） | `Settings` |
| `ReadinessMiddleware` | `middleware.py` | 準備完了前は 503 を返す（`/health` を除く） | `DataStore` |
| `make_health_endpoint()` | `health.py` | `/health` のハンドラーを作る（`DataStore.snapshot()` を読む） | `DataStore` |
| `DataStore`, `StoreState`, `StoreSnapshot` | `data/store.py` | DuckDB 接続の保持、状態管理（状態・日付・件数を `StoreSnapshot` として 1 回の代入で入れ替える）、カーソルの払い出し | duckdb |
| `DataLoader`, `LoadStats` | `data/loader.py` | 起動時の読み込みの全体制御 | `OagLoader`, `LocationMasterLoader` |
| `OagLoader` | `data/oag.py` | `prepare_source` で読み込み元を準備する（`s3://` なら httpfs・aws 拡張の LOAD、タイムアウト設定、S3 シークレットの作成。ローカルパスなら存在確認）。キーワード専用引数 `install_extensions`（既定 `False`、開発専用）が `True` なら、`_load_extensions` で読み込めない拡張を明示的に `INSTALL` してから `LOAD` し直す（6-2）。`load_flights`（起動時: 読み込み → 変換 → 生データ削除 → 索引）と `extract_location_codes`（B-01 用）に処理順を閉じ込める | duckdb（httpfs・aws 拡張）, `sql.py` |
| `OAG_COLUMNS` | `data/oag_schema.py` | OAG の 53 列の名前（`read_s3_parquet.py` から移す） | — |
| `LocationMasterLoader` | `data/master.py` | 地点マスタ CSV の読み込み | `sql.py` |
| SQL 定数 | `data/sql.py` | DDL と検索 SQL（4 章）。SQL はここだけに書く | — |
| `LocationResolver` | `services/locations.py` | 地点の照合・解決、F-03 の結果の組み立て（`search_locations`） | `DataStore`, `normalize_text` |
| `resolve_route()`, `RouteResolution` | `services/resolution.py` | 出発地・到着地の解決と、未解決時の `status`・`note`・結果の共通項目（F-01 / F-02 / O-01 で共通） | `LocationResolver` |
| `FlightService` | `services/flights.py` | F-01, F-02 | `LocationResolver`, `DataStore` |
| `ConnectionService` | `services/connections.py` | O-01 | `LocationResolver`, `DataStore` |
| `normalize_text()` | `services/text.py` | 文字列の正規化（照合と B-01 で共通） | unicodedata |
| `row_to_flight()`, `minutes_to_hhmm()` | `services/mapping.py` | DB の行から `Flight` への変換、時刻の整形 | `models` |
| 結果モデル・列挙型 | `models.py` | 2-2 のモデル、5-2 の列挙型 | pydantic |
| `AppError`, `InvalidArgumentError`, `DataNotReadyError`, `DataLoadError` | `errors.py` | アプリの例外 | — |
| `configure_logging()`, `JsonFormatter`, `request_id_var` | `logging_setup.py` | JSON ログ、リクエスト ID の付与 | logging, contextvars |
| `messages.py` | `messages.py` | 5-3 のメッセージ定数 | — |

地点マスタ作成（`scripts/`、サーバーのイメージには含めない）:

| クラス / 関数 | モジュール | 責務 |
| --- | --- | --- |
| `main()` | `scripts/build_locations.py` | B-01 の全体制御。OAG の場所は `--oag-uri` → 環境変数 `OAG_PARQUET_URI` の順に決め、どちらもなければ `parser.error`（終了コード 2、メッセージ `the OAG data location is required: pass --oag-uri or set OAG_PARQUET_URI`）。空文字は未指定と同じ |
| `fetch_ourairports()` | `scripts/locations_builder/ourairports.py` | OurAirports CSV の取得 |
| `fetch_wikidata()` | `scripts/locations_builder/wikidata.py` | SPARQL の実行（6-5） |
| `extract_oag_codes()` | `scripts/locations_builder/oag_codes.py` | OAG から空港・都市・国・便数を抽出（`flight_time_mcp.data.oag` を再利用）。キーワード専用引数 `install_extensions` を `OagLoader` に渡す。`main()` は `--install-extensions` / `--no-install-extensions` で指定し、指定がなければ環境変数 `DUCKDB_INSTALL_EXTENSIONS` を `Settings` と同じ規則（pydantic の真偽値）で読む |
| `build_master()` | `scripts/locations_builder/merge.py` | 名前の決定、手作業の別名の適用、別名の生成 |
| `with_retry()` | `scripts/locations_builder/http.py` | リトライ付きの HTTP 取得 |

### 2-4. 共通化するもの

| 共通機能 | 置き場所 | 使う場所 |
|---|---|---|
| 文字列の正規化 `normalize_text` | `services/text.py` | `LocationResolver`、B-01 の別名生成（同じ関数を使わないと照合がずれる） |
| OAG の取得・変換 | `data/oag.py` | サーバーの起動時、B-01 |
| `row_to_flight` | `services/mapping.py` | F-01、F-02（最短の便）、O-01（各区間） |
| `Flight` 用の SELECT 列 `FLIGHT_COLUMNS` | `data/sql.py` | SQL-F01、F-02c、C-01 |
| ツール呼び出しの共通処理 `ToolRuntime.call` | `server.py` | 4 つのツール |
| 出発地・到着地の解決 `resolve_route` | `services/resolution.py` | F-01、F-02、O-01 |
| 結果の件数 `ResultBase.result_count()` | `models.py` | `ToolRuntime` のログ（各結果モデルで上書き） |
| 既定値 `DEFAULT_AWS_REGION`（OAG の場所は既定値を持たない） | `config.py` | `Settings`、B-01 |

### 2-5. 主要メソッドの仕様

#### `DataStore.cursor()`

- `READY` でなければ `DataNotReadyError`（読み込み処理は `loading_cursor()` を使う。こちらは `READY` 後は使えない）
- ロックを取って `self._conn.cursor()` で新しいカーソルを作って返し、終了時に閉じる（コンテキストマネージャー。共通部分は `_new_cursor()`）
- DuckDB の接続はスレッド間で共有できないため、**リクエストごとに必ずカーソルを作る**

#### `ToolRuntime.call(tool, args, fn)`

`fn(**args)` をスレッドで実行する。`args` はログにもそのまま出す（ログとサービス呼び出しで同じ辞書を使い、引数の書き漏れを防ぐ）。そのため、**サービスのメソッドの引数名はツールの引数名と一致させる**。

```python
async def call[R: ResultBase](self, tool: str, args: dict[str, Any], fn: Callable[..., R]) -> R:
    started = time.perf_counter()
    try:
        result = await anyio.to_thread.run_sync(lambda: fn(**args))  # contextvars（request_id）は引き継がれる
    except InvalidArgumentError as e:
        self._log(tool, args, started, status="invalid_argument", message=str(e))
        raise ToolError(str(e)) from e
    except DataNotReadyError as e:
        self._log(tool, args, started, status="not_ready", level=logging.WARNING)
        raise ToolError(messages.E003_NOT_READY) from e
    except Exception as e:
        logger.exception("unexpected error in tool", extra={"event": "tool_error", ...})
        raise ToolError(messages.E999_INTERNAL.format(request_id=request_id_var.get())) from e
    self._log(tool, args, started, status=result.status.value, result_count=result.result_count())
    return result
```

- 処理時間が目標（F-01〜F-03: 1,000 ms、O-01: 3,000 ms）を超えたら、`tool_call` を WARNING にし `slow=true` を付ける

#### MCP サーバーの組み立て（`server.py`、`app.py`）

MCP Python SDK **2.x** の API を使う（2.3.0 で動作確認済み）。1.x の `FastMCP` とは import 先と引数の渡し方が違うので注意する。

```python
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings

# server.py
def build_mcp(runtime: ToolRuntime) -> MCPServer:
    mcp = MCPServer("flight-time-mcp", instructions=INSTRUCTIONS)
    ...  # 4 つのツールを登録（下の定義例）
    return mcp

# app.py
def create_app(settings: Settings) -> Starlette:
    store = DataStore(...)
    mcp = build_mcp(ToolRuntime(...))
    mcp_app = mcp.streamable_http_app(
        streamable_http_path="/mcp",
        stateless_http=True,           # セッションを持たない
        json_response=True,            # SSE を使わない
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=False,  # 理由は基本設計 3-2
        ),
    )

    @contextlib.asynccontextmanager
    async def lifespan(app):
        async with mcp.session_manager.run():       # 1 インスタンスにつき 1 回しか呼べない
            loader_task = asyncio.create_task(run_loader(store, settings))  # 1-1
            yield
            loader_task.cancel()

    return Starlette(
        routes=[
            Route("/health", make_health_endpoint(store), methods=["GET"]),
            Route("/mcp", _method_not_allowed, methods=["GET"]),  # 405（下の注意を参照）
            Mount("/", app=mcp_app),
        ],
        middleware=[...],  # RequestContext → ApiKeyAuth → Readiness（純粋な ASGI）
        lifespan=lifespan,
    )
```

- `stateless_http`・`json_response`・`transport_security` は `MCPServer()` のコンストラクタではなく **`streamable_http_app()`** に渡す
- `session_manager.run()` は 1 つのアプリにつき 1 回しか呼べない。テストではテストごとに `create_app()` で新しいアプリを作る
- `ToolError` のメッセージは、SDK が先頭に `Error executing tool <ツール名>: ` を付けて `content` に入れる
- MCP SDK 2.3 は、ステートレス・JSON 応答モードでも `GET /mcp` で SSE のストリームを開いたまま応答を返さない。OpenAPI どおり 405 を返すため、`Mount` より前に `GET /mcp` 用の `Route` を置く（Starlette はパスが合ってもメソッドが違うルートを飛ばすので、`POST /mcp` は MCP に届く）
- データ読み込みは `anyio.to_thread.run_sync(loader.run, store, abandon_on_cancel=True)` で実行する。読み込み中にシャットダウンされても、スレッドの終了を待たずに抜ける
- クライアント側（テスト・README の例）は、mcp 2.x では `httpx` ではなく **`httpx2`** の `AsyncClient` を `streamable_http_client(url, http_client=...)` に渡す。結果の属性名はスネークケース（`structured_content`、`is_error`、`output_schema`）

#### ツール関数の定義例（`server.py`）

```python
@mcp.tool(name=SEARCH_FLIGHTS, description=DESCRIPTIONS[SEARCH_FLIGHTS])  # ツール名は定数
async def search_flights(
    origin: Annotated[str, Field(min_length=1, max_length=100, description="...")],
    destination: Annotated[str, Field(min_length=1, max_length=100, description="...")],
    include_stops: Annotated[bool, Field(description="...")] = False,
    carrier: Annotated[str | None, Field(pattern=r"^[A-Za-z0-9]{2}$", description="...")] = None,
    limit: Annotated[int, Field(ge=1, le=200, description="...")] = 50,
) -> SearchFlightsResult:
    args = {
        "origin": origin,
        "destination": destination,
        "include_stops": include_stops,
        "carrier": carrier,
        "limit": limit,
    }
    return await runtime.call(SEARCH_FLIGHTS, args, runtime.flight_service.search_flights)
```

- 入力の範囲は `Field` で宣言し、MCP SDK に検証させる（`inputSchema` にも反映される）
- 戻り値の型を pydantic モデルにすることで、`outputSchema` と `structuredContent` が自動で付く
- `description` は英語で、基本設計 3-3 の 4 点を含める（`server.py` 内の `DESCRIPTIONS` 辞書にまとめる）

#### `FlightService.search_flights`

1. `carrier` を大文字にする
2. `resolve_route()` で `origin` と `destination` を解決する。`is_resolved` でなければ、検索せずに `SearchFlightsResult(**route.unresolved_fields())` を返す（`flights=[]`, `total_count=0`）
3. SQL-F01 を実行し、`total_count` は 1 行目の `total_count` 列（0 件なら 0）
4. 0 件かつ `include_stops=False` なら `note=MSG-N001`

#### `FlightService.get_flight_time`

1. 地点の解決は `search_flights` と同じ
2. SQL-F02a → `by_airport_pair`、SQL-F02b → 集計値、SQL-F02c → `fastest_flight`
3. 中央値は SQL の `round(median(duration_minutes))`（DuckDB の `round` は 0.5 を 0 から遠い方へ丸める）を `int` にする

#### `ConnectionService.find_connections`

1. `min_connection_minutes > max_connection_minutes` なら `InvalidArgumentError(MSG-E002)`
2. `resolve_route()` で地点を解決する。出発地と到着地の空港の集合が重なれば `InvalidArgumentError(MSG-E004)`
3. SQL-C01 を実行する。各行を `Route` に変換する
   - `first_leg` / `second_leg`: 列の接頭辞 `l1_` / `l2_` を外して `row_to_flight`
   - `departure_time` = `first_leg.departure_time`、`arrival_time` = `second_leg.arrival_time`
   - `arrival_day_offset` = SQL で計算した `route_day_offset`
4. 直行便の有無（SQL-F02b の件数 > 0）で `note` を決める

#### `row_to_flight(row: dict, prefix: str = "") -> Flight`

| Flight の項目 | 変換 |
|---|---|
| `departure_time` / `arrival_time` | `minutes_to_hhmm(m)` = `f"{m // 60:02d}:{m % 60:02d}"` |
| `via_airports` / `codeshares` | DuckDB の LIST をそのまま `list[str]` |
| その他 | 同名の列をそのまま |

#### `normalize_text(s: str) -> str`

1. `unicodedata.normalize("NFKC", s)`（全角英数字・半角カナを統一）
2. 連続する空白（全角空白を含む）を半角空白 1 つにする
3. 前後の空白を除く
4. `casefold()`

---

## 3. 実装方針

命名規則・インデント・フォーマットは ruff（`ruff check` と `ruff format`）に任せる。ここではツールで強制できない判断基準を定義する。

### 3-1. プロジェクト構成

```
flight-time-mcp/
├── pyproject.toml              # 依存、ruff・pytest の設定
├── uv.lock
├── Dockerfile
├── .dockerignore
├── README.md
├── read_s3_parquet.py          # 既存のサンプル（参考用に残す。本体からは使わない）
├── src/flight_time_mcp/
│   ├── __init__.py
│   ├── __main__.py             # エントリーポイント（python -m flight_time_mcp）
│   ├── config.py
│   ├── app.py                  # Starlette アプリの組み立て
│   ├── server.py               # MCP ツールの定義（薄い層）
│   ├── middleware.py
│   ├── health.py
│   ├── models.py               # pydantic の結果モデル・列挙型
│   ├── errors.py
│   ├── messages.py
│   ├── logging_setup.py
│   ├── data/                   # データ層: DuckDB と読み込み
│   │   ├── store.py
│   │   ├── loader.py
│   │   ├── oag.py
│   │   ├── oag_schema.py
│   │   ├── master.py
│   │   └── sql.py              # SQL はすべてここ
│   └── services/               # 業務ロジック層
│       ├── resolution.py       # 出発地・到着地の解決（F-01 / F-02 / O-01 で共通）
│       ├── locations.py
│       ├── flights.py
│       ├── connections.py
│       ├── mapping.py
│       └── text.py
├── data/locations/             # 地点マスタ（B-01 の出力、コミットする）
│   ├── airports.csv
│   ├── cities.csv
│   └── aliases.csv
├── scripts/
│   ├── build_locations.py      # B-01
│   ├── locations_builder/
│   └── data/manual_aliases.csv
├── tests/
│   ├── conftest.py
│   ├── fixtures/               # テスト用 OAG Parquet・地点マスタ CSV と、その生成スクリプト
│   ├── unit/
│   ├── integration/
│   └── system/
├── infra/                      # Terraform（8 章）
└── .github/workflows/
    ├── ci.yml                  # Lint・テスト
    └── image.yml               # イメージのビルドと ECR への push
```

**レイヤー分割の方針**

| 層 | モジュール | やってよいこと | やってはいけないこと |
|---|---|---|---|
| 入口層 | `app.py`, `server.py`, `middleware.py`, `health.py` | HTTP・MCP の処理、入力スキーマの宣言、サービスの呼び出し、ログ | SQL を書く、業務ロジックを書く |
| 業務ロジック層 | `services/` | 地点の解決、検索条件の組み立て、結果の整形、業務上の入力検証 | MCP・Starlette を import する、SQL 文字列を組み立てる |
| データ層 | `data/` | DuckDB の接続管理、読み込み、SQL 定数 | 業務ロジック（例: note の決定） |

サービスは `data/sql.py` の SQL 定数をパラメータ付きで実行する。

### 3-2. エラー処理

#### 例外の種類

| 例外 | 発生場所 | 意味 | 最終的な返し方 |
|---|---|---|---|
| `InvalidArgumentError(AppError)` | サービス | 業務上の入力不正（範囲の矛盾、空文字など） | `isError: true`、メッセージは 5-3 |
| `DataNotReadyError(AppError)` | `DataStore.cursor()` | データ未読み込み（通常はミドルウェアで 503 になるため、競合時のみ） | `isError: true`（MSG-E003） |
| `DataLoadError(AppError)` | データ層 | 起動時の読み込み失敗 | プロセス終了（1-1） |
| pydantic `ValidationError` | MCP SDK | 入力スキーマ違反 | SDK が `isError: true` を返す |
| その他の例外 | どこでも | 想定外 | `isError: true`（MSG-E999）、ERROR ログ |

#### HTTP レベル

| 状況 | ステータス | ボディ | 返す場所 |
|---|---|---|---|
| 認証失敗 | 401、`WWW-Authenticate: Bearer` | `{"code":"unauthorized","message":"Invalid or missing API key"}` | `ApiKeyAuthMiddleware` |
| 準備中 | 503 | `{"code":"not_ready","message":"Data is still loading"}` | `ReadinessMiddleware` |
| JSON-RPC の形式不正 | 400 など | MCP SDK の JSON-RPC エラー | `MCPServer` |

#### 方針

- 「地点が見つからない」「便がない」はエラーにしない（基本設計 3-5）。エージェントが次の行動を選べるよう、`status` と `note` で知らせる
- 例外を握りつぶさない。`except Exception` は `ToolRuntime.call` と `DataLoader` の呼び出し元（lifespan）の 2 か所だけに置く
- エラーメッセージは英語（エージェントが読むため）。内部の詳細（SQL、パス、スタックトレース）はクライアントに返さず、ログにだけ出す

### 3-3. ログ設計

#### 出力方式

- Python 標準の `logging` を使い、`JsonFormatter` で 1 行 1 JSON にして stdout に出す。ECS の `awslogs` ドライバーで CloudWatch Logs に送る
- uvicorn のアクセスログは無効にする（`access_log=False`）。代わりに `tool_call` と `http_request` を自前で出す
- 本番のログレベルは `INFO`（環境変数 `LOG_LEVEL`）

#### リクエストトレーシング

- `RequestContextMiddleware` がリクエストごとに UUID v4 を採番し、`contextvars.ContextVar` の `request_id_var` に入れる
- `JsonFormatter` が `request_id_var` の値をすべてのログに付ける（リクエスト外は `null`）
- レスポンスヘッダー `X-Request-ID` で返す。想定外エラーのメッセージ（MSG-E999）にも含め、エージェントの出力からログを探せるようにする
- `anyio.to_thread.run_sync` はコンテキストを引き継ぐため、サービス層のログにも同じ ID が付く
- CloudFront のリクエスト ID（`X-Amz-Cf-Id` ヘッダー）があれば、`http_request` ログに `cf_id` として残す

#### ログレベルの定義

運用者は開発者本人だけで、常時監視はしない。CloudWatch のメトリクスフィルターで ERROR と CRITICAL を数え、アラームでメール通知する（8 章）。

| レベル | 意味 | 対応 | 本システムでの出力例 |
| --- | --- | --- | --- |
| DEBUG | 調査用の詳細。本番では出さない | 対応不要 | 実行した SQL の ID とパラメータ、地点照合の各段階の件数 |
| INFO | 正常の記録 | 対応不要 | `startup`、`data_loaded`（件数・所要時間）、`tool_call`（成功・地点なし・入力不正） |
| WARNING | すぐには困らないが、続くと問題になる | 次に作業するときに確認する | `auth_failed`（キー漏えいや誤設定の兆候）、`tool_call` の `slow=true`、読み込み時に不正な行を除外した、`flights` のコードが地点マスタにない |
| ERROR | ツールが失敗した | メール通知。当日中に確認する | `tool_error`（想定外の例外） |
| CRITICAL | サーバーが動けない | メール通知。すぐに確認する（ECS の再起動が繰り返されていないか） | `config_error`（MCP_API_KEY・OAG_PARQUET_URI がないなど）、`data_load_failed` |

#### ログに含める項目

| 項目 | 形式 | 必須 | 説明 |
| --- | --- | --- | --- |
| `timestamp` | ISO 8601（UTC、ミリ秒まで） | ○ | |
| `level` | `DEBUG` / `INFO` / `WARNING` / `ERROR` / `CRITICAL` | ○ | |
| `request_id` | UUID v4 | ○（リクエスト外は null） | |
| `event` | 5-2 のイベント種別 | ○ | |
| `message` | 文字列 | ○ | 人が読む説明 |
| `tool`, `arguments`, `status`, `result_count`, `duration_ms`, `slow` | — | `tool_call` のみ | `arguments` はツールの入力そのもの（個人情報を含まないため出してよい） |
| `detail` | 文字列 | `tool_call` の `invalid_argument` のみ | 利用者に返したエラーメッセージ（MSG-E001 など）。`message` は固定の `tool call completed` |
| `sql_id`, `params`, `row_count`, `duration_ms` | — | `sql_executed`（DEBUG）のみ | `sql_id` は `data/sql.py` の定数名（例: `SEARCH_FLIGHTS`） |
| `query`, `match_type`, `row_count` | — | `location_match`（DEBUG）のみ | 地点照合の段階（`code` / `exact` / `prefix` / `partial`）ごとの件数 |
| `method`, `path`, `status_code`, `duration_ms`, `cf_id` | — | `http_request` のみ | |
| `error_code` | 5-2 のエラーコード | エラー時 | |
| `stack_trace` | 文字列 | ERROR / CRITICAL 時 | |

**出力しないもの**: `Authorization` ヘッダー、API キー（`Settings.mcp_api_key` は `SecretStr` にし、`repr` で隠す）、AWS の認証情報。起動ログ（`startup`）の OAG の場所は `mask_uri`（`config.py`）でバケットとキーを伏せる。読み込み失敗時のエラーメッセージ（`DataLoadError`）は原因の特定のため URI をそのまま含める。

```json
{"timestamp":"2026-12-01T09:00:00.123Z","level":"INFO","request_id":"550e8400-e29b-41d4-a716-446655440000","event":"tool_call","message":"tool call completed","tool":"search_flights","arguments":{"origin":"東京","destination":"LHR","include_stops":false,"carrier":null,"limit":50},"status":"ok","result_count":4,"duration_ms":12,"slow":false}
```

### 3-4. 禁止事項

1. **SQL に入力値を文字列として埋め込まない**（f-string・`format`・`+` での連結は禁止）。値は必ず `?` パラメータで渡す。SQL の構造（列名、並び順）を変えたい場合は、`data/sql.py` に別の定数を用意する
2. **SQL を `data/sql.py` 以外に書かない**
3. **リクエスト処理中に外部（S3、インターネット）へアクセスしない**。必要なデータは起動時に読み込む
4. **READY になった後にテーブルへ書き込まない**（DuckDB は読み取り専用として使う）
5. **DuckDB の接続・カーソルをスレッド間で共有しない**。`DataStore.cursor()` で毎回作る
6. **DuckDB の処理をイベントループのスレッドで実行しない**。`ToolRuntime.call` 経由でスレッドに逃がす
7. **時刻計算に `datetime` やタイムゾーンを使わない**。データの時刻は現地時刻なので、「0 時からの分」の整数で計算する
8. **Starlette の `BaseHTTPMiddleware` を使わない**（ストリーミング応答と相性が悪いため）。ミドルウェアは純粋な ASGI で書く
9. **API キーをコード・イメージ・Terraform の状態ファイルに入れない**。Secrets Manager の値は Terraform 外で設定する（8 章）
10. **`print()` を使わない**（`scripts/` の集計表示を除く）。ロガーを使う
11. **データの日付（2023-01-05）をコードに直書きしない**。`flights` の `FLIGHT_DATE` から求める
12. **業務ロジック層（`services/`）から `mcp` や `starlette` を import しない**

---

## 4. ストレージ物理設計

すべて DuckDB のインメモリ DB（`duckdb.connect(":memory:")`）に作る。命名は snake_case、テーブル名は複数形。

### 4-1. DDL

```sql
-- 地点マスタ
CREATE TABLE cities (
  city_code  VARCHAR PRIMARY KEY CHECK (regexp_full_match(city_code, '[A-Z0-9]{3}')),
  country    VARCHAR NOT NULL CHECK (length(country) = 2),
  name_en    VARCHAR,
  name_ja    VARCHAR
);

CREATE TABLE airports (
  airport_code           VARCHAR PRIMARY KEY CHECK (regexp_full_match(airport_code, '[A-Z0-9]{3}')),
  city_code              VARCHAR NOT NULL,
  country                VARCHAR NOT NULL CHECK (length(country) = 2),
  name_en                VARCHAR,
  name_ja                VARCHAR,
  departure_flight_count INTEGER NOT NULL DEFAULT 0 CHECK (departure_flight_count >= 0)
);

CREATE TABLE location_aliases (
  alias_norm VARCHAR NOT NULL CHECK (length(alias_norm) > 0),
  alias      VARCHAR NOT NULL,
  kind       VARCHAR NOT NULL CHECK (kind IN ('airport', 'city')),
  code       VARCHAR NOT NULL,
  source     VARCHAR NOT NULL CHECK (source IN ('ourairports', 'wikidata', 'manual')),
  PRIMARY KEY (alias_norm, kind, code)
);

-- 便データ（OAG 生データ oag_raw から作る。4-2）
CREATE TABLE flights (
  carrier              VARCHAR  NOT NULL,
  flight_no            VARCHAR  NOT NULL,
  flight_suffix        VARCHAR  NOT NULL DEFAULT '',  -- サフィックスなしは空文字
  flight_number        VARCHAR  NOT NULL,
  origin_airport       VARCHAR  NOT NULL,
  origin_city          VARCHAR  NOT NULL,
  origin_terminal      VARCHAR,
  destination_airport  VARCHAR  NOT NULL,
  destination_city     VARCHAR  NOT NULL,
  destination_terminal VARCHAR,
  departure_minute     SMALLINT NOT NULL CHECK (departure_minute BETWEEN 0 AND 1439),
  arrival_minute       SMALLINT NOT NULL CHECK (arrival_minute BETWEEN 0 AND 1439),
  arrival_day_offset   SMALLINT NOT NULL CHECK (arrival_day_offset BETWEEN -1 AND 2),
  duration_minutes     SMALLINT NOT NULL CHECK (duration_minutes > 0),
  stops                SMALLINT NOT NULL CHECK (stops >= 0),
  via_airports         VARCHAR[] NOT NULL,
  aircraft             VARCHAR  NOT NULL,
  distance_miles       INTEGER,
  codeshares           VARCHAR[] NOT NULL,
  flight_date          DATE     NOT NULL,
  CHECK (origin_airport <> destination_airport),
  PRIMARY KEY (carrier, flight_no, flight_suffix, origin_airport, destination_airport)
);
```

- 外部キー制約は付けない（DuckDB の FK は読み込み順の制約が強く、マスタが古い場合に起動できなくなるため）。代わりに 4-3 の整合性確認を行う
- `flights` の主キーに含む `flight_suffix` は、DuckDB が主キー列に NULL を許さないため、サフィックスなしを空文字 `''` で持つ（出力の `flight_number` にはそのまま連結される）
- `flight_date` は `data_date` を求めるために持つ（出力はしない）

### 4-2. OAG 生データからの変換

`OagLoader._load_raw` は、`prepare_source` が返した読み込み元（`s3://` の URI、またはローカルパス）の Parquet を `oag_raw` テーブルとして読み込む。S3 の場合は DuckDB の httpfs 拡張が直接読む（6-2）。カラム名は `OAG_COLUMNS` を割り当てる。

```sql
-- SQL-L01（列名の割り当て。SELECT 句は OAG_COLUMNS から生成する。列名は定数なので埋め込んでよい）
CREATE TEMP TABLE oag_raw AS
SELECT _COL_0 AS "CARRIER", _COL_1 AS "CARRIER_CD_ICAO", ..., _COL_52 AS "FILE_DATE"
FROM read_parquet(?);
```

列数を `SELECT count(*) FROM parquet_schema(?) WHERE name LIKE '\_COL\_%' ESCAPE '\'` で確認し、53 でなければ `DataLoadError`。

```sql
-- SQL-L02（flights の作成。除外条件と型変換）
INSERT INTO flights
WITH src AS (
  SELECT *,
    try_cast(substr(DEPTIM, 1, 2) AS INTEGER) * 60 + try_cast(substr(DEPTIM, 3, 2) AS INTEGER) AS dep_m,
    try_cast(substr(ARRTIM, 1, 2) AS INTEGER) * 60 + try_cast(substr(ARRTIM, 3, 2) AS INTEGER) AS arr_m,
    try_cast(substr(ELPTIM, 1, 3) AS INTEGER) * 60 + try_cast(substr(ELPTIM, 4, 2) AS INTEGER) AS dur_m,
    CASE ARRDAY WHEN '' THEN 0 WHEN 'P' THEN -1 ELSE try_cast(ARRDAY AS INTEGER) END AS day_off
  FROM oag_raw
  WHERE SERVICE IN ('J', 'S', 'G', 'Q', 'C')
    AND OPERATING <> 'N'
    AND GENACFT NOT IN ('TRN', 'BUS', 'LCH', 'TRS')
    AND DEPAPT <> ARRAPT
)
SELECT
  CARRIER,
  coalesce(nullif(ltrim(FLTNO, '0'), ''), '0')                         AS flight_no,
  FLTSUFFX                                                            AS flight_suffix,   -- 空文字のまま
  CARRIER || coalesce(nullif(ltrim(FLTNO, '0'), ''), '0') || FLTSUFFX AS flight_number,
  DEPAPT, DEPCITY, nullif(DEPTERM, ''),
  ARRAPT, ARRCITY, nullif(ARRTERM, ''),
  dep_m, arr_m, day_off, dur_m,
  CAST(STOPS AS SMALLINT),
  regexp_extract_all(INTAPT, '[A-Z0-9]{3}')                           AS via_airports,
  GENACFT,
  CAST(DISTANCE AS INTEGER),
  CASE WHEN DUPCARFL = '' OR DUPCARFL IS NULL THEN []::VARCHAR[]
       ELSE list_transform(string_split(DUPCARFL, '/'),
              lambda x: split_part(x, ':', 1) || coalesce(nullif(ltrim(split_part(x, ':', 2), '0'), ''), '0'))
  END                                                                 AS codeshares,
  FLIGHT_DATE
FROM src
WHERE dep_m BETWEEN 0 AND 1439
  AND arr_m BETWEEN 0 AND 1439
  AND dur_m > 0
  AND day_off BETWEEN -1 AND 2
ORDER BY DEPAPT, ARRAPT, dep_m;
```

- 時刻・所要時間・日のずれが不正な行は `WHERE` で落とす。落とした件数（除外条件に合う行数 − 挿入件数）が 1 件以上なら WARNING `rows_dropped`
- 2023-01-05 のデータでは、除外条件適用後 46,444 行になる（基本設計 6-3）。読み込み後の件数をテストで確認する（7 章）
- `ORDER BY` で物理的に並べておくと、DuckDB の zonemap により空港での絞り込みが速くなる
- 読み込み後に `DROP TABLE oag_raw` する（S3 から直接読むので、一時ファイルは作らない）

### 4-3. 読み込み後の処理

```sql
-- SQL-L03 地点マスタ（3 ファイル）
INSERT INTO cities           SELECT * FROM read_csv(?, header = true, all_varchar = true);  -- 型は INSERT 時に変換
INSERT INTO airports         SELECT ... FROM read_csv(?, header = true);
INSERT INTO location_aliases SELECT * FROM read_csv(?, header = true, all_varchar = true);
-- 空文字は NULL にする（name_en, name_ja）

-- SQL-L04 整合性確認（件数が 0 でなければ WARNING master_mismatch。起動は続ける）
SELECT count(DISTINCT origin_airport) FROM flights f
WHERE NOT EXISTS (SELECT 1 FROM airports a WHERE a.airport_code = f.origin_airport);
-- destination_airport、origin_city / destination_city（cities）も同様

-- SQL-L05 data_date
SELECT min(flight_date), max(flight_date) FROM flights;  -- min ≠ max なら WARNING、data_date は max
```

### 4-4. 検索 SQL

すべて `data/sql.py` の定数で、**`data/sql.py` が正本**（以下は設計時点の SQL。実装ではパラメータを位置指定の `?` ではなく名前付きの `$name` にした。同じ値を何度も使う SQL-C01 で、取り違えを防ぐため）。空港の集合は `VARCHAR[]` で渡し、`list_contains` で絞る。

| SQL | 実装のパラメータ |
|---|---|
| SQL-F01 | `$origins`, `$destinations`, `$include_stops`, `$carrier`, `$limit` |
| SQL-F02a / F02b / F02c | `$origins`, `$destinations` |
| SQL-C01 | `$origins`, `$destinations`, `$min_connection`, `$max_connection`, `$limit` |
| SQL-LOC01 / LOC02 | `$code` |
| SQL-LOC03（EXACT / PREFIX / PARTIAL） | `$q`。結果に `manual_hit`（手作業の別名で当たったか）を含む |

```sql
-- FLIGHT_COLUMNS（Flight に変換する列。接頭辞なし）
carrier, flight_number, origin_airport, origin_terminal, destination_airport, destination_terminal,
departure_minute, arrival_minute, arrival_day_offset, duration_minutes, stops, via_airports,
aircraft, distance_miles, codeshares

-- SQL-F01 便一覧  params: [origins, destinations, include_stops, carrier, carrier, limit]
SELECT {FLIGHT_COLUMNS}, count(*) OVER () AS total_count
FROM flights
WHERE list_contains(?, origin_airport)
  AND list_contains(?, destination_airport)
  AND (? OR stops = 0)
  AND (? IS NULL OR carrier = ?)
ORDER BY departure_minute, duration_minutes, carrier, flight_no
LIMIT ?;

-- SQL-F02a 空港ペアごと  params: [origins, destinations]
SELECT origin_airport, destination_airport,
       count(*) AS nonstop_flight_count,
       min(duration_minutes) AS min_duration_minutes,
       max(duration_minutes) AS max_duration_minutes,
       CAST(round(median(duration_minutes)) AS INTEGER) AS median_duration_minutes
FROM flights
WHERE list_contains(?, origin_airport) AND list_contains(?, destination_airport) AND stops = 0
GROUP BY ALL
ORDER BY nonstop_flight_count DESC, origin_airport, destination_airport;

-- SQL-F02b 全体  params: [origins, destinations]
SELECT count(*), min(duration_minutes), max(duration_minutes),
       CAST(round(median(duration_minutes)) AS INTEGER)
FROM flights
WHERE list_contains(?, origin_airport) AND list_contains(?, destination_airport) AND stops = 0;

-- SQL-F02c 最短の便  params: [origins, destinations]
SELECT {FLIGHT_COLUMNS}
FROM flights
WHERE list_contains(?, origin_airport) AND list_contains(?, destination_airport) AND stops = 0
ORDER BY duration_minutes, departure_minute, carrier, flight_no
LIMIT 1;
```

```sql
-- SQL-C01 乗り継ぎ  params: [origins, destinations, origins, destinations, destinations, origins,
--                           min, min, min, max, limit]
WITH l1 AS (
  SELECT * FROM flights
  WHERE stops = 0
    AND list_contains(?, origin_airport)                 -- origins
    AND NOT list_contains(?, destination_airport)        -- destinations（直行便は対象外）
    AND NOT list_contains(?, destination_airport)        -- origins（出発地へ戻る便は対象外）
),
l2 AS (
  SELECT * FROM flights
  WHERE stops = 0
    AND list_contains(?, destination_airport)            -- destinations
    AND NOT list_contains(?, origin_airport)             -- destinations
    AND NOT list_contains(?, origin_airport)             -- origins
),
pairs AS (
  SELECT l1.*  -- 実際は l1.carrier AS l1_carrier, ... と FLIGHT_COLUMNS に接頭辞を付けて列挙する
       , l2.*  -- 同様に l2_ 接頭辞
       , ((l2.departure_minute - l1.arrival_minute) % 1440 + 1440) % 1440 AS base_gap
       , l1.arrival_minute AS l1_arr_m
  FROM l1 JOIN l2 ON l1.destination_airport = l2.origin_airport
  WHERE NOT (l1.carrier = l2.carrier AND l1.flight_no = l2.flight_no AND l1.flight_suffix = l2.flight_suffix)
),
gaps AS (
  SELECT *,
    CASE WHEN base_gap >= ? THEN base_gap                               -- min
         ELSE base_gap + 1440 * CAST(ceil((? - base_gap) / 1440.0) AS INTEGER)  -- min
    END AS connection_minutes
  FROM pairs
)
SELECT *,
  l1_duration_minutes + connection_minutes + l2_duration_minutes AS total_duration_minutes,
  l1_arrival_day_offset + CAST(floor((l1_arr_m + connection_minutes) / 1440) AS INTEGER)
    + l2_arrival_day_offset AS route_day_offset,
  count(*) OVER () AS total_count
FROM gaps
WHERE connection_minutes >= ? AND connection_minutes <= ?               -- min, max
ORDER BY total_duration_minutes, connection_minutes, l1_departure_minute, l1_carrier, l1_flight_number
LIMIT ?;
```

**乗り継ぎ時間の計算例**: 1 区間目が乗り継ぎ空港に 23:30（1410）着、2 区間目が 01:00（60）発、min = 60 の場合、`base_gap = (60 − 1410) mod 1440 = 90` → 90 分（翌日の便につながる）。`route_day_offset` には `floor((1410 + 90) / 1440) = 1` が加わる。

```sql
-- SQL-LOC01 コードとして照合（都市）  params: [code]
SELECT 'city' AS type, c.city_code AS code, c.city_code, c.name_en, c.name_ja, c.country,
       list(a.airport_code ORDER BY a.departure_flight_count DESC, a.airport_code) AS airports,
       coalesce(sum(a.departure_flight_count), 0) AS departure_flight_count
FROM cities c LEFT JOIN airports a ON a.city_code = c.city_code
WHERE c.city_code = ?
GROUP BY ALL;

-- SQL-LOC02 コードとして照合（空港）  params: [code]
SELECT 'airport' AS type, airport_code AS code, city_code, name_en, name_ja, country,
       [airport_code] AS airports, departure_flight_count
FROM airports WHERE airport_code = ?;

-- SQL-LOC03 名前として照合  params: [q, q, q]（段階ごとに別定数: EXACT / PREFIX / PARTIAL）
--   EXACT:   WHERE la.alias_norm = ?
--   PREFIX:  WHERE starts_with(la.alias_norm, ?)
--   PARTIAL: WHERE contains(la.alias_norm, ?)
SELECT DISTINCT la.kind, la.code FROM location_aliases la WHERE ...;
-- 得た (kind, code) ごとに SQL-LOC01 / LOC02 と同じ列を一括で取る（list_contains で IN 相当）
```

### 4-5. インデックス設計

DuckDB の ART 索引は等価条件の絞り込みに使われる。データが小さい（最大 4.6 万行）ため、全件走査でも目標時間を満たすが、地点の照合と区間の絞り込みは頻度が高いので索引を張る。

| テーブル | インデックス名 | 対象カラム | 種別 | 目的 |
| --- | --- | --- | --- | --- |
| `cities` | （主キー） | `city_code` | UNIQUE | SQL-LOC01 のコード照合 |
| `airports` | （主キー） | `airport_code` | UNIQUE | SQL-LOC02 のコード照合 |
| `airports` | `idx_airports_city_code` | `city_code` | 通常 | 都市に属する空港の取得（SQL-LOC01 の結合） |
| `location_aliases` | （主キー） | `alias_norm, kind, code` | UNIQUE | 重複防止 |
| `location_aliases` | `idx_location_aliases_alias_norm` | `alias_norm` | 通常 | 完全一致（EXACT）。前方・部分一致は全件走査（約 2 万行） |
| `flights` | （主キー） | `carrier, flight_no, flight_suffix, origin_airport, destination_airport` | UNIQUE | 行の一意性の確認 |
| `flights` | `idx_flights_origin_dest` | `origin_airport, destination_airport` | 通常 | F-01、F-02 の区間の絞り込み |
| `flights` | `idx_flights_destination` | `destination_airport` | 通常 | O-01 の 2 区間目（到着地での絞り込み） |

- `list_contains` での絞り込みでは ART 索引が使われない場合がある。その場合でも、`ORDER BY DEPAPT, ARRAPT` による物理的な並びと zonemap で、走査の範囲は小さくなる。性能は 7 章の性能テストで確認する
- 索引は `INSERT` の後に作る（読み込みが速くなるため）

### 4-6. パーティショニング・アーカイブ

不要（データは固定で小さく、永続化もしない）。

### 4-7. メモリ

- `SET memory_limit = '512MB'`（環境変数 `DUCKDB_MEMORY_LIMIT`）、`SET threads = 2`
- タスクのメモリは 1 GB。Python・DuckDB・データで 400 MB 程度を想定し、余裕を持たせる

---

## 5. 各種一覧

### 5-1. パラメータ一覧（環境変数）

| パラメータ名 | 説明 | 既定値 | 必須 | 本番の設定元 |
| --- | --- | --- | --- | --- |
| `MCP_API_KEY` | Bearer 認証の API キー（32 文字以上） | — | ○ | Secrets Manager（ECS タスク定義の `secrets`） |
| `OAG_PARQUET_URI` | OAG データの場所。`s3://<oag-bucket>/<oag-key>` またはローカルパス（テスト用）。空文字は不可。環境ごとに違うため既定値を持たず、実際の値はリポジトリに書かない | — | ○ | タスク定義（Terraform の `oag_bucket` / `oag_key` から組み立てる） |
| `AWS_REGION` | AWS リージョン（S3 シークレットのリージョン。`ap-northeast-1` のような形式でなければ設定エラー） | `ap-northeast-1` | | タスク定義 |
| `LOCATIONS_DIR` | 地点マスタ CSV のディレクトリ | `data/locations`（作業ディレクトリからの相対パス） | | コード（Docker イメージでは `ENV LOCATIONS_DIR=/app/data/locations`） |
| `HOST` | 待ち受けアドレス | `0.0.0.0` | | — |
| `PORT` | 待ち受けポート | `8000` | | — |
| `LOG_LEVEL` | ログレベル | `INFO` | | タスク定義 |
| `DUCKDB_MEMORY_LIMIT` | DuckDB のメモリ上限 | `512MB` | | — |
| `DUCKDB_INSTALL_EXTENSIONS` | **開発専用**。`true` なら、httpfs・aws 拡張が読み込めないときに明示的に `INSTALL` してから読み込む（6-2）。値は真偽値（`true` / `false` / `1` / `0` など。不正な値は設定エラー） | `false` | | 設定しない（イメージに拡張が入っている） |

`Settings` の検証: `MCP_API_KEY` が 32 文字未満、または `OAG_PARQUET_URI` が未設定・空文字なら CRITICAL `config_error` で終了する（ログには項目名と理由だけを出し、値は出さない）。

**定数（コード内）**

| 定数 | 値 | 置き場所 |
|---|---|---|
| `EXPECTED_OAG_COLUMN_COUNT` | 53 | `data/oag_schema.py` |
| 各ツールの `limit` の既定値・最大値 | F-01: 50 / 200、F-03: 10 / 50、O-01: 10 / 50 | `server.py`（`Field`） |
| 乗り継ぎ時間の既定値 | min 60、max 360、範囲 0〜1440 | `server.py` |
| あいまいなときに返す候補数 | 10 | `services/locations.py` |
| 部分一致の最小文字数 | 2 | `services/locations.py` |
| 遅いとみなす処理時間 | F-01〜F-03: 1,000 ms、O-01: 3,000 ms | `server.py`（`SLOW_THRESHOLD_MS`） |
| ツール名 | `SEARCH_FLIGHTS` / `GET_FLIGHT_TIME` / `SEARCH_LOCATIONS` / `FIND_CONNECTIONS` | `server.py`（デコレーター・`ToolRuntime.call`・`DESCRIPTIONS` で共通に使う） |
| S3 読み込みのタイムアウト | `http_timeout` 10 秒、`http_retries` 2 回（初回＋再試行 2 回。応答がなければ約 30 秒で失敗） | `data/sql.py`（`S3_HTTP_TIMEOUT_SECONDS`・`S3_HTTP_RETRIES`） |
| S3 シークレット名 | `oag_s3` | `data/sql.py`（`S3_SECRET_NAME`） |
| 環境変数の既定値 | `DEFAULT_AWS_REGION`、`DEFAULT_LOG_LEVEL`（`OAG_PARQUET_URI` は既定値なし） | `config.py`（`Settings` と B-01 で共通） |

### 5-2. コード一覧

#### 結果のステータス（`status`）

| 値 | 意味 |
|---|---|
| `ok` | 検索を実行した（結果 0 件も含む） |
| `location_not_found` | 地点が見つからない |
| `ambiguous_location` | 地点が 1 つに決まらない（`candidates` を参照） |

#### 地点の種別（`LocationType`、`location_aliases.kind`）

| 値 | 意味 |
|---|---|
| `airport` | 空港 |
| `city` | 都市（複数の空港を含みうる） |

#### 一致の種類（`MatchType`）

| 値 | 優先順位 | 意味 |
|---|---|---|
| `code` | 1 | IATA コードと一致 |
| `exact` | 2 | 名前と完全一致 |
| `prefix` | 3 | 名前と前方一致 |
| `partial` | 4 | 名前と部分一致 |

#### 別名の出典（`location_aliases.source`）

| 値 | 意味 |
|---|---|
| `ourairports` | OurAirports の空港名 |
| `wikidata` | Wikidata のラベル・別名 |
| `manual` | `manual_aliases.csv` |

#### データ状態（`StoreState`）

| 値 | `/health` | `/mcp` |
|---|---|---|
| `LOADING` | 503 `loading` | 503 |
| `READY` | 200 `ok` | 処理する |
| `FAILED` | 503 `error` | 503 |

#### OAG のコード値（変換・除外に使うもの）

| 列 | 値 | 扱い |
|---|---|---|
| `SERVICE` | `J` 定期旅客、`S` シャトル、`G` 追加旅客便、`Q` 旅客・貨物混載、`C` チャーター旅客 | 残す |
| `SERVICE` | `F` `A` `M`（貨物・郵便）、`U`（陸上交通）、`V`（トラック輸送） | 除外 |
| `OPERATING` | `O` 実運航側、空欄 コードシェアなし | 残す |
| `OPERATING` | `N` 販売のみ | 除外 |
| `GENACFT` | `TRN` 列車、`BUS` バス、`LCH` ボート、`TRS` 陸上交通 | 除外 |
| `ARRDAY` | 空欄 → 0、`1` → 1、`2` → 2、`P` → -1 | 変換（`3` 以上はトラック輸送のみで、除外済み） |

#### ログのイベント種別（`event`）

| 値 | レベル | 出すタイミング |
|---|---|---|
| `startup` | INFO | 起動時（設定値 `Settings.public_dict()`。API キーは除く。`oag_parquet_uri` は URL なら `s3://***` のようにスキーム以外を伏せる。ローカルパスはそのまま） |
| `data_loaded` | INFO | 読み込み完了（各テーブルの件数、所要時間） |
| `rows_dropped` | WARNING | 変換で不正な行を落とした |
| `duckdb_extension_installed` | WARNING | 開発時（`DUCKDB_INSTALL_EXTENSIONS=true`）に、見つからない DuckDB 拡張をインストールした（`extension` に拡張名） |
| `master_mismatch` | WARNING | `flights` のコードが地点マスタにない |
| `data_load_failed` | CRITICAL | 読み込み失敗 |
| `config_error` | CRITICAL | 設定不正 |
| `http_request` | INFO | HTTP リクエストの完了（`/health` は DEBUG） |
| `auth_failed` | WARNING | 認証失敗 |
| `tool_call` | INFO / WARNING | ツール呼び出しの完了 |
| `tool_error` | ERROR | ツールで想定外の例外 |
| `sql_executed` | DEBUG | SQL を 1 回実行した（`sql_id`・パラメータ・件数・所要時間） |
| `location_match` | DEBUG | 地点照合の 1 段階（段階と件数） |

#### エラーコード（`error_code`、HTTP のエラーボディの `code`）

| 値 | 意味 |
|---|---|
| `unauthorized` | 認証失敗 |
| `not_ready` | データ読み込み中 |
| `invalid_argument` | 入力不正 |
| `internal_error` | 想定外のエラー |
| `method_not_allowed` | `GET /mcp`（405） |
| `data_load_failed` | データ読み込み失敗 |
| `config_error` | 設定不正 |

### 5-3. メッセージ一覧

エージェント（LLM）が読むため英語にする。`messages.py` の定数として持つ。

| メッセージ ID | 種別 | 内容 | 出すとき |
| --- | --- | --- | --- |
| MSG-E001 | エラー | `"{field}" must not be empty.` | 地点・キーワードが正規化後に空 |
| MSG-E002 | エラー | `min_connection_minutes ({min}) must be less than or equal to max_connection_minutes ({max}).` | O-01 の範囲が逆 |
| MSG-E003 | エラー | `Flight data is still loading. Please retry in a few seconds.` | データ未読み込み |
| MSG-E004 | エラー | `Origin and destination resolve to overlapping airports ({airports}).` | O-01 で出発地と到着地が重なる |
| MSG-E999 | エラー | `Internal error. request_id={request_id}` | 想定外のエラー |
| MSG-N001 | 補足（note） | `No nonstop flights found for this route. Try find_connections, or search_flights with include_stops=true.` | F-01（`include_stops=false`）・F-02 で直行便が 0 件 |
| MSG-N002 | 補足 | `Nonstop flights exist for this route. Use search_flights to list them.` | O-01 で直行便がある |
| MSG-N003 | 補足 | `No connections found within {min}-{max} minutes. Try widening the connection window.` | O-01 で 0 件 |
| MSG-N004 | 補足 | `Location not found: "{input}". Use search_locations to look it up.` | `location_not_found` |
| MSG-N005 | 補足 | `Location "{input}" is ambiguous. Choose one of the candidates and retry with its code.` | `ambiguous_location` |

`note` が複数該当する場合は、空白 1 つで連結する。

---

## 6. 外部インターフェース設計

### 6-1. MCP クライアント（受信）

| 項目 | 内容 |
|---|---|
| 接続元 | 本人のエージェント（`travelagent` / `flights-mcp` など）、Claude Desktop / Claude Code |
| 接続先 | `https://<配布ID>.cloudfront.net/mcp` |
| プロトコル | MCP Streamable HTTP（ステートレス、JSON レスポンス）。詳細は `docs/specs/api/openapi.yaml` |
| 認証 | `Authorization: Bearer <MCP_API_KEY>` |
| クライアント設定例 | `{"type": "http", "url": "https://<配布ID>.cloudfront.net/mcp", "headers": {"Authorization": "Bearer <キー>"}}` |
| エラー時 | 401 はキーの誤り、503 は数秒〜1 分後に再試行（起動中） |

### 6-2. Amazon S3（OAG データの取得）

| 項目 | 内容 |
|---|---|
| 接続先 | `s3://<oag-bucket>/<oag-key>`（必須の環境変数 `OAG_PARQUET_URI`。実際の値はリポジトリに書かない） |
| 操作 | 起動時のみ。DuckDB の `httpfs` 拡張が `read_parquet('s3://...')` で直接読む（`HeadObject` 相当の HEAD と、Range 付きの `GetObject`）。ファイルにはダウンロードしない。IAM は `s3:GetObject` だけで足りる |
| プロトコル・形式 | HTTPS（VPC ゲートウェイエンドポイント経由）、Parquet |
| 認証 | `CREATE SECRET (TYPE s3, PROVIDER credential_chain, REGION $region)`（`aws` 拡張）。ECS ではタスクロール、ローカルでは `AWS_PROFILE` や環境変数。リージョンは `AWS_REGION`（形式を `Settings` で検証し、SQL にはパラメータで渡す） |
| 拡張の入手 | `httpfs`・`aws` 拡張はイメージのビルド時にインストールする（8-4）。実行時は `SET autoinstall_known_extensions = false` にして `LOAD` だけ行い、ネットワークから拡張を取得しない。読み込めなければ `DataLoadError`。**開発時だけ**、`DUCKDB_INSTALL_EXTENSIONS=true` なら読み込めない拡張を明示的に `INSTALL`（DuckDB 公式リポジトリ、署名検証あり）してから `LOAD` し直し、WARNING `duckdb_extension_installed` を出す。`INSTALL` の失敗は `DataLoadError`。インストール先は `~/.duckdb/extensions` なので、2 回目以降の起動ではダウンロードしない。本番では設定しない |
| エラー | `http_timeout` 10 秒、`http_retries` 2 回（初回＋再試行 2 回）。S3 が応答しなくても 1 リクエストあたり約 30 秒で失敗し、起動 60 秒以内の要件（5-2-2）の範囲で止まる。403 / 404 / タイムアウトなどは `DataLoadError` → プロセス終了 → ECS が再起動 |

boto3 でダウンロードせず httpfs で直接読む理由: 基本設計（技術スタック・6-5）どおり DuckDB だけで S3 を読め、一時ファイルと boto3 への依存が要らない。旧方式で懸念した「実行時の拡張ダウンロード」はビルド時のインストールで、「タスクロールの認証」は `credential_chain` で解消する。

### 6-3. AWS Secrets Manager（API キー）

| 項目 | 内容 |
|---|---|
| 接続方法 | アプリからは呼ばない。ECS がタスク起動時に取得し、環境変数 `MCP_API_KEY` に入れる（タスク定義の `secrets`） |
| シークレット名 | `flight-time-mcp/api-key`（文字列 1 つ） |
| 認証 | タスク実行ロールの `secretsmanager:GetSecretValue` |
| 値の設定・変更 | `aws secretsmanager put-secret-value` で手動。変更後は ECS サービスを再デプロイ（`--force-new-deployment`） |
| エラー | 取得できないとタスクが起動しない（ECS のイベントに出る） |

### 6-4. CloudWatch Logs

| 項目 | 内容 |
|---|---|
| 接続方法 | ECS の `awslogs` ログドライバー（アプリは stdout に出すだけ） |
| ロググループ | `/ecs/flight-time-mcp`（保持 30 日） |
| 形式 | JSON Lines（3-3） |

### 6-5. OurAirports（B-01 のみ）

| 項目 | 内容 |
|---|---|
| 接続先 | `https://davidmegginson.github.io/ourairports-data/airports.csv` |
| 操作 | HTTP GET 1 回（httpx、タイムアウト 60 秒） |
| 形式 | CSV（UTF-8）。使う列: `iata_code`, `name`, `municipality`, `iso_country`, `type` |
| ライセンス | パブリックドメイン |
| 認証 | なし |
| エラー | 2, 4, 8 秒の間隔で最大 3 回リトライ。失敗したら何も書き出さずに終了 |
| 同じ IATA コードの空港が複数ある場合 | `type` が `closed` 以外を優先し、次に `large_airport` → `medium_airport` → `small_airport` → その他の順で 1 件にする |

### 6-6. Wikidata（B-01 のみ）

| 項目 | 内容 |
|---|---|
| 接続先 | `https://query.wikidata.org/sparql`（POST、`Accept: application/sparql-results+json`） |
| User-Agent | `flight-time-mcp-location-builder/1.0`（個人を特定できる情報は入れない） |
| タイムアウト | 120 秒 |
| ライセンス | CC0 |
| エラー | 429 は `Retry-After` に従って待つ。その他は OurAirports と同じリトライ |

```sparql
SELECT ?item ?iata ?labelJa ?labelEn ?altJa ?altEn ?cityLabelJa ?cityLabelEn ?dissolved WHERE {
  ?item wdt:P238 ?iata .
  OPTIONAL { ?item rdfs:label ?labelJa FILTER(LANG(?labelJa) = "ja") }
  OPTIONAL { ?item rdfs:label ?labelEn FILTER(LANG(?labelEn) = "en") }
  OPTIONAL { ?item skos:altLabel ?altJa FILTER(LANG(?altJa) = "ja") }
  OPTIONAL { ?item skos:altLabel ?altEn FILTER(LANG(?altEn) = "en") }
  OPTIONAL { ?item wdt:P931 ?city .
             OPTIONAL { ?city rdfs:label ?cityLabelJa FILTER(LANG(?cityLabelJa) = "ja") }
             OPTIONAL { ?city rdfs:label ?cityLabelEn FILTER(LANG(?cityLabelEn) = "en") } }
  OPTIONAL { ?item wdt:P576 ?dissolved }
}
```

- `P238` = IATA 空港コード、`P931` = 就航する都市、`P576` = 廃止日
- 同じ IATA コードに複数の項目がある場合: 廃止日（`P576`）がない項目を優先し、それでも複数なら QID の番号が小さい項目を使う
- 結果が重い場合は、`VALUES ?iata { ... }` で OAG の空港コードを 500 件ずつに分けて問い合わせる

---

## 7. テスト方針

### 7-1. テストレベルと実行手段

| レベル | 対象 | 実行手段 | 置き場所 | データ |
|---|---|---|---|---|
| 単体 | `normalize_text`、`minutes_to_hhmm`、`row_to_flight`、`LocationResolver`、`FlightService`、`ConnectionService`、`OagLoader.build_flights`、B-01 の `build_master` | pytest | `tests/unit/` | テスト用の小さな OAG Parquet と地点マスタ CSV（7-2） |
| 結合 | `create_app` 全体（ミドルウェア、`/health`、MCP 経由のツール呼び出し）、`DataLoader` | pytest ＋ httpx（ASGI）＋ MCP SDK のクライアント | `tests/integration/` | 同上（`OAG_PARQUET_URI` にローカルパスを指定） |
| 総合 | 起動したサーバーに HTTP で接続し、要件の利用シーンを確認 | pytest ＋ MCP SDK のクライアント（`mcp.client.streamable_http.streamable_http_client` に `httpx2.AsyncClient` を渡す。結果は `structured_content`） | `tests/system/` | ローカル: 本物の OAG データ（S3、要 AWS 認証。`-m aws` で明示実行）。本番: CloudFront の URL に対して手動で実行 |

### 7-2. テストデータ

- `tests/fixtures/make_fixtures.py` で、**本物と同じ形（カラム名なし `_COL_0`〜`_COL_52`）**の Parquet を作る。行は手で設計し、次を必ず含める
  - 除外条件ごとに 1 行以上（`SERVICE = F/U/V`、`OPERATING = N`、`GENACFT = TRN`、`DEPAPT = ARRAPT`）
  - 不正な時刻の行（`rows_dropped` の確認）
  - `ARRDAY` の空欄・`1`・`P`
  - 経由便（`STOPS = 1`）と、その各区間の行
  - 都市コード `TYO`（HND・NRT）、`LON`（LHR・LGW）を含む区間
  - 乗り継ぎ: 日付をまたぐ組み合わせ、同じ便名の組み合わせ（除外の確認）、min ちょうど・max ちょうど
- 地点マスタも `tests/fixtures/locations/` に小さく作る（「東京」「羽田」「Portland」（2 都市）など）

### 7-3. 重点的に確認すること

| 観点 | 例 |
|---|---|
| 除外条件 | 除外対象の行が結果に出ない。本物のデータで 46,444 行になる（総合、`-m aws`） |
| 時刻・日のずれ | `HHMM`・`HHHMM` の変換、`P` → -1 |
| 地点の照合 | コード優先、都市優先（`HOU`）、完全→前方→部分の順、都市への統合、「成田」が `NRT` になる、あいまいな場合の候補 |
| 乗り継ぎ | 日付をまたぐ計算、min を満たすまで 1 日足す、max を超えたら除外、同じ便名の除外、`route_day_offset` |
| 認証 | キーなし・不一致で 401、`/health` は認証なしで通る |
| 準備中 | 読み込み中に `/mcp` が 503、`/health` が 503 |
| 入力不正 | `limit` 範囲外、min > max で `isError: true` |
| ログ | `request_id` が全ログに付く、API キーがログに出ない |
| 性能 | 本物のデータで、主要区間（TYO→LON、NYC→TYO、LON→SYD の乗り継ぎ）が目標時間内（総合、`-m aws`） |

### 7-4. 合格基準

- すべてのテストが通る
- `services/` と `data/` の行カバレッジが 80% 以上（`pytest-cov`）
- ruff の指摘が 0 件

---

## 8. インフラ（Terraform）詳細

### 8-1. ファイル構成

```
infra/
├── versions.tf        # Terraform >= 1.10、AWS プロバイダー（実装時の最新 6.x）
├── backend.tf         # S3 バックエンド（use_lockfile = true）
├── variables.tf
├── outputs.tf         # cloudfront_domain_name, ecr_repository_url
├── network.tf         # VPC、サブネット ×2、IGW、ルートテーブル、S3 ゲートウェイエンドポイント
├── alb.tf             # 内部 ALB、ターゲットグループ、リスナー、SG
├── cloudfront.tf      # VPC オリジン、ディストリビューション
├── ecs.tf             # クラスター、タスク定義、サービス、SG
├── iam.tf             # タスク実行ロール、タスクロール、GitHub Actions 用 OIDC ロール
├── ecr.tf
├── secrets.tf         # シークレットの「入れ物」だけ作る（値は作らない）
└── monitoring.tf      # ロググループ、メトリクスフィルター、アラーム、SNS
```

状態ファイルは、別途手動で作る S3 バケット（`backend.tf` で指定）に置く。

### 8-2. 主要な変数

| 変数 | 既定値 | 説明 |
|---|---|---|
| `aws_region` | `ap-northeast-1` | |
| `project` | `flight-time-mcp` | リソース名の接頭辞 |
| `image_tag` | — | デプロイするイメージのタグ（Git のコミット SHA） |
| `oag_bucket` / `oag_key` | —（必須。`terraform.tfvars` で指定し、コミットしない） | タスクロールの権限と `OAG_PARQUET_URI`（`s3://${oag_bucket}/${oag_key}`） |
| `vpc_cidr` | `10.20.0.0/16` | |
| `alarm_email` | `""` | 空ならアラーム通知を作らない |
| `github_repository` | `""` | 空なら GitHub Actions 用のロールを作らない |

### 8-3. 主要リソースの設定

| リソース | 設定 |
|---|---|
| サブネット | パブリック ×2（`10.20.1.0/24` AZ-a、`10.20.2.0/24` AZ-c） |
| S3 ゲートウェイエンドポイント | パブリックサブネットのルートテーブルに関連付け |
| 内部 ALB | `internal = true`、2 サブネット。リスナー HTTP 80 → ターゲットグループ |
| ALB の SG | 受信: TCP 80、送信元はマネージドプレフィックスリスト `com.amazonaws.global.cloudfront.origin-facing`（VPC オリジンからの通信）。送信: タスクの SG へ 8000 |
| ターゲットグループ | `target_type = ip`、ポート 8000、ヘルスチェック `GET /health`、間隔 30 秒、タイムアウト 5 秒、正常 2 回、異常 2 回、`deregistration_delay = 30` |
| CloudFront VPC オリジン | `aws_cloudfront_vpc_origin`（内部 ALB の ARN、HTTP 80、`origin_protocol_policy = http-only`） |
| CloudFront ディストリビューション | 基本設計 1-3 の表のとおり。既定の証明書（`cloudfront_default_certificate = true`）、`minimum_protocol_version` は既定証明書で使える最大 |
| ECS クラスター | Fargate のみ、Container Insights 無効（費用） |
| タスク定義 | `ARM64`（Graviton）、0.5 vCPU / 1 GB、コンテナポート 8000、`secrets` で `MCP_API_KEY`、環境変数（5-1）、`awslogs`、`stopTimeout = 30` |
| ECS サービス | 希望数 1、パブリック IP あり、`health_check_grace_period_seconds = 120`、`deployment_minimum_healthy_percent = 100`、`deployment_maximum_percent = 200`、デプロイサーキットブレーカー（ロールバック有効） |
| タスクの SG | 受信: TCP 8000、ALB の SG からのみ。送信: すべて（S3・Secrets Manager・ECR・CloudWatch） |
| タスク実行ロール | `AmazonECSTaskExecutionRolePolicy` ＋ 対象シークレットの `secretsmanager:GetSecretValue` |
| タスクロール | `s3:GetObject`（`arn:aws:s3:::${oag_bucket}/${oag_key}` のみ） |
| ECR | `scan_on_push = true`、タグ不変（`IMMUTABLE`）、ライフサイクルで最新 10 個を残す |
| ロググループ | `/ecs/flight-time-mcp`、保持 30 日 |
| メトリクスフィルター | `{ $.level = "ERROR" || $.level = "CRITICAL" }` → カスタムメトリクス `flight-time-mcp/Errors` |
| アラーム | `Errors` の 5 分間合計 ≥ 1 → SNS（`alarm_email`）。ECS サービスの実行中タスク数 < 1 が 10 分続いた場合も通知 |
| GitHub Actions 用 OIDC ロール | ECR への push のみ許可 |

VPC オリジンに関する設定（SG・プレフィックスリスト）は、実装時に AWS の最新ドキュメントで確認する。

### 8-4. コンテナイメージ

```dockerfile
FROM python:3.14-slim
COPY --from=ghcr.io/astral-sh/uv:<固定バージョン> /uv /bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY src/ ./src/
COPY data/locations/ ./data/locations/
RUN uv sync --frozen --no-dev
RUN useradd --create-home --uid 10001 app
USER app
# OAG を S3 から直接読むための DuckDB 拡張（6-2）。実行ユーザーのホーム（~/.duckdb/extensions）に入れる
RUN /app/.venv/bin/python -c "import duckdb; duckdb.execute('INSTALL httpfs; INSTALL aws')"
ENV PATH="/app/.venv/bin:$PATH" LOCATIONS_DIR=/app/data/locations PYTHONUNBUFFERED=1
EXPOSE 8000
CMD ["python", "-m", "flight_time_mcp"]
```

- `linux/arm64` でビルドする
- `scripts/`、`tests/`、`infra/`、`.venv` は `.dockerignore` で除く

### 8-5. デプロイの流れ

1. `main` への push で GitHub Actions の `ci.yml`（ruff・pytest）が走る
2. 成功したら `image.yml` が `linux/arm64` のイメージをビルドし、`<ECR>/flight-time-mcp:<コミット SHA>` として push する
3. 開発者が手元で `terraform apply -var image_tag=<コミット SHA>` を実行する（タスク定義が更新され、ECS がローリング更新する）
4. 初回だけ: `terraform apply` の後に `aws secretsmanager put-secret-value` で API キーを設定し、サービスを再デプロイする

---

## 9. 基本設計からの追加・変更点

| 項目 | 内容 | 理由 |
|---|---|---|
| OAG の取得方法 | DuckDB の `httpfs` 拡張で S3 から直接読む（6-2）。拡張はイメージのビルド時に入れ、認証は `credential_chain`。boto3 は使わない（2026-12-13 変更、`changes/20261213-duckdb-httpfs-s3/`） | 基本設計どおり DuckDB だけで S3 を読める。一時ファイルと boto3 が不要。当初 boto3 にした理由（実行時の拡張ダウンロード、タスクロールの認証）は、ビルド時のインストールと `credential_chain` で解消した |
| ログのイベント | `http_request`、`rows_dropped`、`master_mismatch`、`config_error` を追加 | 運用時の確認のため |
| メッセージ | `note` の文言を MSG-N001〜N005 として定義 | 基本設計では例のみだったため |
| `flight_suffix` | 主キーのため NULL ではなく空文字で持つ | DuckDB の主キー制約 |
| 部分一致 | 2 文字以上に限定 | 1 文字での大量ヒットを防ぐ |
| CPU アーキテクチャ | ARM64（Graviton） | 費用が x86 より安い |
| Python のバージョン | 3.13 → **3.14**（基本設計も修正） | 必要なライブラリが 3.14 で動くことを確認したため。3.13 にしておく理由がない |
| MCP SDK | 1.x（`FastMCP`）→ **2.x（`MCPServer`）**（基本設計も修正） | 現在の最新が 2.x のため。2.x では引数の渡し方が変わり、Host ヘッダーの検証を外さないと ALB 経由のリクエストが 421 になることを確認した（2-5、基本設計 3-2） |
| 監視 | ERROR / CRITICAL のメール通知（任意） | ログレベル定義の対応方針を実行できるようにするため |
| 型チェック（BD-Q03） | 導入しない（ruff のみ）。必要になったら pyright を追加する | 個人プロジェクトで、pydantic とテストで十分と判断 |

### 9-1. 実装・コードレビューで変えた点（2026-12-02）

| 項目 | 内容 | 理由 |
|---|---|---|
| 依存パッケージ | `pydantic-settings` を直接の依存に追加。地点マスタ作成用の `httpx` は開発用の依存 | mcp 2.x は `pydantic-settings`・`httpx` に依存しなくなった（クライアントは `httpx2`） |
| SQL のパラメータ | 位置指定の `?` → 名前付きの `$name`（4-4） | 同じ値を何度も渡す SQL-C01 で取り違えを防ぐ |
| 同名の地点 | 完全一致の段階で、手作業の別名で当たった候補を優先（1-6、要件 4-0） | 「ロンドン」が LON と YXU に当たり、直接検索できなかった（ユーザー決定） |
| 地点マスタの都市名 | 英語名は Wikidata の就航都市を優先し、行政区画名なら OurAirports の `municipality`。全空港で一致する `municipality` は都市の別名にする（1-9） | 成田の `municipality` が「Narita」で不適切。一方で Wikidata の名前が「Jabodetabek」「Erie County」のような行政区画名になり、「Jakarta」が見つからなかった（コードレビュー・正確性） |
| 地点マスタの書き出し | 出力先と同じファイルシステム上で 3 ファイルを置き換え、失敗したら元に戻す | 新旧の CSV が混在するのを防ぐ（コードレビュー・正確性） |
| `GET /mcp` | アプリ側で 405 を返す（2-5） | MCP SDK 2.3 は GET でストリームを開いたままにし、設計（405）と食い違っていた |
| WebSocket | 認証ミドルウェアで WebSocket スコープを拒否する | 将来ルートを足しても認証なしで通らないようにする（コードレビュー・セキュリティ） |
| 起動時のログ設定 | `Settings` を読む前は既定の `INFO` で設定し、環境変数 `LOG_LEVEL` は読まない | 不正な `LOG_LEVEL` でスタックトレースのまま落ちるのを防ぐ（コードレビュー・正確性） |
| S3 のタイムアウト・読み込みスレッド | タイムアウトを付け（httpfs への変更後は `http_timeout` 10 秒・`http_retries` 2 回。コードレビュー・パフォーマンス）、シャットダウン時は読み込みスレッドを待たない（`abandon_on_cancel=True`） | 起動 60 秒以内の要件、シャットダウンの妨げ（コードレビュー・パフォーマンス） |
| 構造の整理 | `services/resolution.py`（`resolve_route`）、`LocationResolver.search_locations`、`ResultBase.result_count()`、`StoreSnapshot`、`OagLoader.load_flights` / `extract_location_codes`、ツール名の定数 | 重複と暗黙の前提をなくす（コードレビュー・保守性） |
| 開発時の拡張インストール | 環境変数 `DUCKDB_INSTALL_EXTENSIONS=true` のときだけ、読み込めない httpfs・aws 拡張を明示的にインストールする（6-2）。既定は無効で、本番では設定しない（2026-12-13、`changes/20261213-duckdb-dev-extension-install/`） | ローカル開発で手作業の `INSTALL` をなくす。実行時に拡張をダウンロードしないという本番の方針は変えない |
| OAG の場所の必須化 | `OAG_PARQUET_URI` の既定値（実際のバケットとキー）を削除して必須の設定にし、B-01 も `--oag-uri` か環境変数を必須にした。起動ログでは場所を伏せる。設計書・README・テスト仕様書の例はプレースホルダー `s3://<oag-bucket>/<oag-key>` にした（2026-12-13、`changes/20261213-oag-uri-required/`） | 公開リポジトリに実際のデータの場所を載せない。設定し忘れたときに、気づかず特定のバケットを読みに行くのも防ぐ。Git の履歴は書き換えない（バケット名は秘密ではなく、守りはパブリックアクセスのブロックと IAM で行う） |
| 認証失敗のレート制限 | アプリでは対応せず、CloudFront の AWS WAF（レートベースのルール）で対応する。次の機能（Terraform）のタスク（基本設計 BD-Q04） | アプリで持つより、入口でまとめて止めるほうが効果的（コードレビュー・セキュリティ） |
