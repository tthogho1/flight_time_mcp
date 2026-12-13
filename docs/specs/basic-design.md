# 基本設計書: flight-time-mcp

| 項目 | 内容 |
|---|---|
| 版 | 0.4（実装を反映: 照合ルール、B-01 の都市名、GET /mcp の 405、WAF。2026-12-02） |
| 作成日 | 2026-12-01 |
| 入力資料 | `docs/specs/requirements-definition.md`（版 0.2、承認済み） |
| 関連資料 | `docs/specs/api/openapi.yaml`（HTTP 入口の仕様） |
| ステータス | 承認済み（2026-12-01） |

### 標準構成からの変更

| セクション | 扱い | 理由 |
|---|---|---|
| 2. 画面設計 | **省略** | 画面がない（MCP ツールのみ）。ユーザー確認済み |
| 3. API 設計 | HTTP 入口は OpenAPI、**MCP ツールの入出力は本書 3-3〜3-5** | MCP は 1 つのエンドポイントで JSON-RPC を使うため |
| 4. バッチ処理設計 | 定期バッチはなし。**地点マスタ作成スクリプト**（開発時に手動で 1 回実行）を記載 | |
| 5. 帳票・ファイル設計 | 帳票はなし。**入力データ・地点マスタのファイル形式**を記載 | |

---

## 1. アーキテクチャ設計

### 1-1. システム構成

本人の AI エージェント（MCP クライアント）が、HTTPS で CloudFront（`*.cloudfront.net` の既定ドメイン）に接続し、CloudFront が VPC オリジン経由で内部 ALB に、内部 ALB が ECS Fargate 上の MCP サーバーに転送する。独自ドメインと ACM 証明書は使わない（BD-Q01）。MCP サーバーは起動時に S3 から OAG データ（Parquet）を 1 回だけ読み込み、除外条件を適用したうえで DuckDB のインメモリ DB に置く。地点マスタ（CSV）はコンテナイメージに同梱し、起動時に同じ DuckDB に読み込む。リクエスト処理中は S3 や外部サービスにアクセスしない。

地点マスタは開発時に手元の PC で作成スクリプトを実行して作り、リポジトリにコミットする（4 章）。

```mermaid
graph TB
  subgraph Client[クライアント（本人）]
    Agent[AI エージェント<br/>travelagent / flights-mcp<br/>Claude Desktop / Code]
  end

  subgraph AWS[AWS ap-northeast-1]
    CF[CloudFront<br/>HTTPS 443 / *.cloudfront.net<br/>キャッシュ無効]
    ALB[内部 ALB<br/>HTTP 80]
    subgraph ECS[ECS Fargate タスク ×1]
      Server[MCP サーバー<br/>Python / MCPServer / uvicorn]
      DuckDB[(DuckDB<br/>インメモリ)]
      Master[地点マスタ CSV<br/>イメージに同梱]
      Server --> DuckDB
      Master -->|起動時に読み込み| DuckDB
    end
    S3[(S3<br/>OAG Parquet)]
    SM[Secrets Manager<br/>API キー]
    CW[CloudWatch Logs]
    ECR[ECR<br/>コンテナイメージ]
  end

  Agent -->|HTTPS + Bearer API キー<br/>POST /mcp| CF
  CF -->|VPC オリジン<br/>AWS ネットワーク内 HTTP 80| ALB
  ALB -->|HTTP 8000| Server
  S3 -->|起動時に 1 回読み込み| DuckDB
  SM -->|タスク起動時に環境変数へ注入| Server
  Server -->|stdout ログ| CW
  ECR -->|イメージ取得| ECS

  subgraph Dev[開発 PC（手動・1 回）]
    Builder[地点マスタ作成スクリプト]
    OA[OurAirports CSV]
    WD[Wikidata SPARQL]
    OA --> Builder
    WD --> Builder
  end
  S3 -.->|空港・都市コードの対応| Builder
  Builder -.->|CSV をリポジトリにコミット| Master
```

#### 処理の流れ（起動時）

1. ECS がタスクを起動する。Secrets Manager の API キーが環境変数 `MCP_API_KEY` に入る
2. サーバーが HTTP の待ち受けを開始する。この時点では `/health` は 503、`/mcp` も 503 を返す
3. S3 から OAG データを読み込み、カラム名を割り当て、除外条件と型変換を適用して `flights` テーブルを作る（5-3）
4. 地点マスタ CSV を読み込み、`airports` / `cities` / `location_aliases` テーブルを作る
5. 読み込みが終わったら準備完了とし、`/health` が 200 を返す。内部 ALB がターゲットを正常と判定し、通信を流し始める
6. 読み込みに失敗した場合はエラーログを出してプロセスを終了する（ECS が再起動する）

#### 処理の流れ（ツール呼び出し）

1. エージェントが `POST https://<配布ID>.cloudfront.net/mcp` に JSON-RPC（`tools/call`）を送る。CloudFront はキャッシュせず、`Authorization` ヘッダーを含めて内部 ALB に転送する
2. 認証ミドルウェアが `Authorization: Bearer` を検証する。不一致なら 401 を返して終了
3. MCP 層が入力を JSON Schema で検証し、ツール関数を呼ぶ
4. ツール関数が地点を解決し（3-4）、DuckDB にパラメータ付き SQL を発行して結果を組み立てる
5. 構造化結果（`structuredContent`）とテキスト表現（`content`）を返す。アクセスログを 1 行出す

### 1-2. ソフトウェア構成

| コンポーネント | 製品・技術 | バージョン | 役割 |
| --- | --- | --- | --- |
| 実行基盤 | AWS ECS on Fargate | — | コンテナの実行。異常終了時の自動再起動 |
| CDN / HTTPS 入口 | Amazon CloudFront（VPC オリジン） | — | HTTPS の終端（既定ドメイン `*.cloudfront.net` の証明書）、HTTP→HTTPS リダイレクト。キャッシュは無効 |
| ロードバランサー | AWS Application Load Balancer（内部） | — | CloudFront からの転送先、タスクへの振り分け、ヘルスチェック。インターネットには公開しない |
| コンテナ | Docker（ベースイメージ `python:3.14-slim`） | — | 実行環境の統一 |
| 言語 | Python | 3.14 | サーバー実装 |
| MCP フレームワーク | 公式 Python MCP SDK（`mcp`、`MCPServer`） | 2.x（`mcp>=2.3,<3`。2.3.0 で動作確認済み。`uv.lock` で固定） | MCP プロトコル処理、ツール登録、入力スキーマ生成、Streamable HTTP |
| ASGI サーバー | uvicorn | 実装時に固定 | HTTP の待ち受け |
| 認証ミドルウェア | Starlette ミドルウェア（自作） | — | Bearer API キーの検証 |
| データ処理 | DuckDB（Python パッケージ、`httpfs` 拡張） | 実装時に固定 | S3 の Parquet 読み込み、インメモリでの検索・集計 |
| 機密情報 | AWS Secrets Manager | — | API キーの保管 |
| ログ | AWS CloudWatch Logs（`awslogs` ドライバー） | — | アクセスログ・エラーログ |
| イメージ置き場 | AWS ECR | — | コンテナイメージの保管と脆弱性スキャン |

### 1-3. ネットワーク構成

インターネットに公開する入口は **CloudFront だけ**とする。ALB は内部 ALB（スキーム `internal`）とし、CloudFront の **VPC オリジン**機能で接続する。CloudFront から内部 ALB への通信は AWS のネットワーク内を通るため、ALB 側に証明書がなくても API キーがインターネットに平文で流れることはない。

費用を抑えるため NAT ゲートウェイは使わず、ECS タスクはパブリックサブネットに置いてパブリック IP を付ける（Secrets Manager・ECR・CloudWatch Logs への接続用）。ただし、タスクのセキュリティグループで**受信は ALB からの 8000 番のみ**に限るため、インターネットから直接タスクには届かない。S3 へは VPC のゲートウェイエンドポイント経由で接続する。

```mermaid
graph TB
  Internet[インターネット<br/>本人のエージェント] -->|HTTPS 443| CF[CloudFront<br/>*.cloudfront.net]
  CF -->|VPC オリジン<br/>HTTP 80| ALB

  subgraph VPC[VPC]
    subgraph PubA[サブネット AZ-a]
      ALB[内部 ALB<br/>SG: 80 を CloudFront VPC オリジンの<br/>マネージド SG からのみ許可]
      Task[ECS タスク<br/>SG: 8000 を ALB の SG からのみ許可<br/>パブリック IP あり]
    end
    subgraph PubC[サブネット AZ-c]
      ALB2[内部 ALB（2 AZ 目）<br/>ALB の作成要件のため]
    end
    S3EP[S3 ゲートウェイ<br/>エンドポイント]
  end

  ALB -->|HTTP 8000| Task
  Task -->|HTTPS| S3EP --> S3[(S3)]
  Task -->|HTTPS 443（インターネット経由）| AWSAPI[Secrets Manager<br/>CloudWatch Logs / ECR]
```

| 通信 | 経路 | プロトコル / ポート | 備考 |
|---|---|---|---|
| エージェント → CloudFront | インターネット | HTTPS 443 | HTTP 80 は 443 へリダイレクト。TLS 1.2 以上 |
| CloudFront → 内部 ALB | VPC オリジン（AWS ネットワーク内） | HTTP 80 | ALB はインターネットに公開しない |
| ALB → タスク | VPC 内 | HTTP 8000 | VPC 内のため TLS なし |
| タスク → S3 | ゲートウェイエンドポイント | HTTPS 443 | 起動時のみ |
| タスク → Secrets Manager / ECR / CloudWatch Logs | インターネット | HTTPS 443 | パブリック IP で接続 |

#### CloudFront の設定

| 項目 | 値 | 理由 |
|---|---|---|
| ドメイン | 既定の `<配布ID>.cloudfront.net` | 独自ドメインを使わない（BD-Q01） |
| ビューワープロトコル | Redirect HTTP to HTTPS | 通信の保護 |
| 許可メソッド | GET, HEAD, OPTIONS, PUT, POST, PATCH, DELETE | MCP は POST を使う |
| キャッシュポリシー | `Managed-CachingDisabled` | ツールの結果をキャッシュしない |
| オリジンリクエストポリシー | `Managed-AllViewerExceptHostHeader` | `Authorization`・`Accept`・`MCP-Protocol-Version` などのヘッダーとボディを ALB へ転送する |
| オリジン | VPC オリジン（内部 ALB）、HTTP 80 | ALB に証明書が不要 |
| オリジンの応答タイムアウト | 30 秒（既定） | ツールは最長 3 秒の想定 |
| 価格クラス | `PriceClass_200`（日本を含む） | 費用を抑える |
| `/health` | CloudFront からも到達できる（認証不要、内容はデータ件数のみ） | 動作確認用。機密情報は返さない |

### 1-4. アプリケーション機能構成

| ID | 機能名 | 概要 | 実装方式 | 要件 |
| --- | --- | --- | --- | --- |
| F-01 | 区間の便一覧 | 出発地から到着地への便の一覧を返す | MCP ツール `search_flights` | F-01 |
| F-02 | 区間の飛行時間 | 直行便の所要時間を集計して返す | MCP ツール `get_flight_time` | F-02 |
| F-03 | 地点検索 | コード・名前から空港・都市を探す | MCP ツール `search_locations` | F-03 |
| O-01 | 乗り継ぎルート探索 | 1 回乗り継ぐルートを探す | MCP ツール `find_connections` | O-01 |
| C-01 | 地点の解決 | 各ツールの出発地・到着地の入力（コード・名前）を空港コードの集合に変換する | 内部モジュール（全ツール共通） | 4-0 地点の指定 |
| C-02 | データ読み込み | 起動時に OAG データと地点マスタを読み込み、前処理する | 内部モジュール（起動時） | 4-0、5-2-3 |
| C-03 | 認証 | Bearer API キーを検証する | HTTP ミドルウェア | 5-3-1 |
| C-04 | ヘルスチェック | データ読み込み状態を返す | HTTP エンドポイント `/health` | 5-1-3 |
| C-05 | アクセスログ | ツール呼び出しごとにログを出す | 内部モジュール | 5-3-3 |
| B-01 | 地点マスタ作成 | OurAirports・Wikidata・OAG から地点マスタ CSV を作る | 開発用スクリプト（手動） | 4-3 地点マスタ |

### 1-5. 技術スタック

プロジェクト固有のツール選定の正本。テスト／自動化ツールもここに記載する（CLAUDE.md には書かない）。

| 区分 | 採用技術 | 備考 |
| --- | --- | --- |
| 言語 | Python 3.14 | 必要なライブラリ（mcp 2.3.0、duckdb 2.0.1（httpfs・aws 拡張）、uvicorn、pydantic 2.14）が 3.14.7 で動くことを確認済み |
| パッケージ管理 | uv | `pyproject.toml` と `uv.lock` |
| MCP フレームワーク | `mcp` 2.x（公式 Python SDK、`MCPServer`） | Streamable HTTP、ステートレス、JSON レスポンス。1.x の `FastMCP` は 2.x で `MCPServer` に名前が変わり、API も一部変わっている |
| ASGI サーバー | uvicorn | |
| データ処理 | DuckDB（`httpfs` 拡張） | インメモリ |
| 永続 DB | なし | |
| 地点マスタ作成 | Python スクリプト（`httpx` で OurAirports CSV と Wikidata SPARQL を取得） | 開発時のみ |
| インフラ | AWS（CloudFront、ECS Fargate、内部 ALB、ECR、Secrets Manager、CloudWatch Logs、S3、VPC） | ACM・Route 53 は使わない |
| IaC | Terraform（AWS プロバイダー） | `infra/` に配置。状態ファイルの置き場所は詳細設計で決める |
| 単体・結合テスト（実行手段） | pytest | 小さなテスト用 Parquet・地点マスタを使う |
| 総合テスト（実行手段） | pytest ＋ MCP Python SDK のクライアント | サーバーを起動し、Streamable HTTP 経由でツールを呼ぶ。画面がないため Playwright は使わない |
| Lint / フォーマッタ | ruff | 編集後フックで検査 |
| 型チェック | 未定（候補: mypy / pyright） | 任意 |
| CI | GitHub Actions | Lint・テスト、`main` へのマージ時に ECR へイメージを push |

> テストレベル（単体・結合・総合）と実行ツールは 1 対 1 ではない。ツールは各テストケースの実行手段として選ぶ。

### 1-6. 非機能要件の実現方針

| 要件 | 実現方針 |
|---|---|
| 可用性: 停止を許容し、自動で再起動する（5-1） | ECS サービスの希望タスク数 1。内部 ALB のヘルスチェック（`/health`、30 秒間隔、2 回失敗で異常）と ECS のタスク再起動。データ読み込みに失敗したらプロセスを終了して再起動させる |
| 可用性: バックアップ不要（5-1-3） | サーバーは状態を持たない。正本は S3（OAG）とリポジトリ（地点マスタ CSV） |
| 性能: 検索 1 秒、乗り継ぎ 3 秒以内（5-2-2） | 起動時に全データをインメモリ DuckDB に置く。除外条件適用後は約 4.6 万行と小さいため、索引なしでも全件走査で間に合う。時刻・所要時間は読み込み時に「分」の整数へ変換しておく |
| 性能: 起動 60 秒以内（5-2-2） | Parquet 1 ファイル（約 11 万行）を同一リージョンの S3 から 1 回読むだけ。タスクサイズは 0.5 vCPU / 1 GB |
| 性能: 応答の肥大化防止（5-2-3） | 一覧系ツールに件数の上限（既定値と最大値）を設ける（3-3） |
| セキュリティ: API キー認証（5-3-1） | Starlette ミドルウェアで `Authorization: Bearer` を定数時間比較（`hmac.compare_digest`）。`/health` 以外のすべてのパスに適用 |
| セキュリティ: 最小権限（5-3-1） | タスクロール: 対象 S3 オブジェクトへの `s3:GetObject` のみ。タスク実行ロール: ECR からの取得、CloudWatch Logs への書き込み、対象シークレットの `secretsmanager:GetSecretValue` のみ |
| セキュリティ: HTTPS（5-3-2） | CloudFront で TLS を終端（既定ドメインの証明書）。HTTP は HTTPS へリダイレクト。CloudFront から先は VPC オリジンで AWS ネットワーク内に閉じ、ALB はインターネットに公開しない。要件 5-3-2 の「ALB と ACM 証明書などで終端する」は、この構成で満たす |
| セキュリティ: SQL インジェクション対策（5-3-3） | SQL は固定文字列とし、入力値は必ずパラメータ（`?`）で渡す。ソート順など SQL の構造に関わる値は、許可リストから選ぶ |
| セキュリティ: ログ（5-3-3） | JSON 形式の構造化ログを stdout へ出し、CloudWatch Logs（保持 30 日）に送る。`Authorization` ヘッダーはログに出さない |
| セキュリティ: 脆弱性対策（5-3-3） | ECR のプッシュ時イメージスキャン。依存ライブラリは GitHub の Dependabot で更新を通知する |

---

## 2. 画面設計

本システムには画面がないため省略する（ユーザー確認済み）。

---

## 3. API 設計

### 3-1. HTTP エンドポイント一覧

詳細仕様は `docs/specs/api/openapi.yaml` を参照。

| パス | メソッド | 認証 | 概要 |
| --- | --- | --- | --- |
| `/mcp` | POST | 要 | MCP の JSON-RPC リクエスト（`initialize`、`tools/list`、`tools/call` など） |
| `/mcp` | GET | 要 | 未対応（405、`Allow: POST`）。ステートレスモードのため SSE ストリームは提供しない。MCP SDK 2.3 はステートレス・JSON 応答モードでも GET でストリームを開いたままにするため、アプリ側で MCP より先に 405 を返す（WebSocket のアップグレード要求もこれで 405 になる） |
| `/health` | GET | 不要 | ヘルスチェック。データ読み込み済みなら 200、それ以外は 503 |

### 3-2. MCP サーバーの設定

| 項目 | 値 | 理由 |
|---|---|---|
| サーバー名 | `flight-time-mcp` | |
| トランスポート | Streamable HTTP | 要件（HTTP 接続） |
| セッション | ステートレス（`streamable_http_app(stateless_http=True)`） | タスクを再起動してもクライアント側の再接続が不要。サーバーに状態を持たない |
| レスポンス形式 | JSON（`streamable_http_app(json_response=True)`） | ツールはすぐ終わるため、SSE は不要 |
| Host ヘッダーの検証（DNS リバインディング対策） | **無効**（`TransportSecuritySettings(enable_dns_rebinding_protection=False)`） | SDK の既定では、localhost 以外の Host ヘッダーを 421 で拒否する。CloudFront・ALB 経由では Host が ALB のドメイン名になるため、有効のままだと全リクエストが失敗する。この対策は、ブラウザから localhost のサーバーを狙う攻撃を防ぐもので、本システム（インターネット側に置き、API キーで認証する）には当てはまらない |
| ツールの結果 | `structuredContent`（構造化）と `content`（同じ内容の JSON テキスト）の両方を返す | `structuredContent` を読まないクライアントにも対応するため |
| 出力スキーマ | 各ツールに `outputSchema` を定義する | エージェントが結果の形を事前に知れるようにするため |

### 3-3. MCP ツール一覧

| ツール名 | 機能 | 概要 |
|---|---|---|
| `search_flights` | F-01 | 区間の便一覧 |
| `get_flight_time` | F-02 | 区間の飛行時間（直行便の集計） |
| `search_locations` | F-03 | 地点検索 |
| `find_connections` | O-01 | 1 回乗り継ぎのルート探索 |

ツールの説明文（`description`）には、エージェントが使い分けられるよう、次の内容を英語で書く。

- 何を返すか
- データが 2023-01-05 の 1 日分であり、日付は指定できないこと
- 地点はコードまたは名前（日本語・英語）で指定できること
- 直行便がないときは `find_connections` を使うこと（`search_flights` と `get_flight_time` のみ）

#### 共通の入力項目

| 項目 | 型 | 必須 | 制約 | 説明 |
|---|---|---|---|---|
| `origin` | string | ○ | 1〜100 文字 | 出発地。空港コード（`HND`）、都市コード（`TYO`）、または名前（「東京」「Tokyo」「羽田」） |
| `destination` | string | ○ | 1〜100 文字 | 到着地。`origin` と同じ形式 |

#### 共通の出力項目

すべてのツールの結果は、次の共通項目を持つ。

| 項目 | 型 | 説明 |
|---|---|---|
| `status` | string | `ok` / `location_not_found` / `ambiguous_location`（3-4） |
| `data_date` | string（日付） | データの日付。常に `2023-01-05` |
| `note` | string | 補足メッセージ（例: 「直行便がありません。find_connections を使ってください」）。ない場合は空文字 |

`origin` / `destination` を持つツールは、さらに次の項目を返す。

| 項目 | 型 | 説明 |
|---|---|---|
| `origin` | ResolvedLocation | 出発地の解決結果 |
| `destination` | ResolvedLocation | 到着地の解決結果 |

**ResolvedLocation**

| 項目 | 型 | 説明 |
|---|---|---|
| `input` | string | 入力された文字列 |
| `type` | string | `airport` / `city`。解決できなかった場合は `null` |
| `code` | string | 解決後の IATA コード（空港コードまたは都市コード） |
| `name_en` / `name_ja` | string | 地点の名前（英語・日本語）。日本語名がない場合は `null` |
| `airports` | string[] | 検索対象とする空港コードの一覧 |
| `candidates` | LocationCandidate[] | `status` が `ambiguous_location` のときの候補（`search_locations` の結果と同じ形）。それ以外は空 |

#### `search_flights`（F-01 区間の便一覧）

**入力**

| 項目 | 型 | 必須 | 既定値 | 制約 | 説明 |
|---|---|---|---|---|---|
| `origin` | string | ○ | — | 共通 | 出発地 |
| `destination` | string | ○ | — | 共通 | 到着地 |
| `include_stops` | boolean | | `false` | | `true` にすると、同じ便名で途中に着陸する便（経由便）も含める |
| `carrier` | string | | なし | 英数字 2 文字 | 航空会社の IATA コードで絞り込む（例: `JL`） |
| `limit` | integer | | 50 | 1〜200 | 返す最大件数 |

**出力**（共通項目に加えて）

| 項目 | 型 | 説明 |
|---|---|---|
| `total_count` | integer | 条件に合う便の総数（`limit` で切る前） |
| `flights` | Flight[] | 便の一覧。出発時刻順（同じなら所要時間の短い順、さらに航空会社・便名順） |

**Flight**

| 項目 | 型 | 例 | 説明 |
|---|---|---|---|
| `carrier` | string | `JL` | 運航航空会社の IATA コード |
| `flight_number` | string | `JL43` | 航空会社コード＋便番号（先頭の 0 は除く）＋サフィックス |
| `origin_airport` / `destination_airport` | string | `HND` / `LHR` | 空港コード |
| `origin_terminal` / `destination_terminal` | string \| null | `3` / `3` | ターミナル。不明なら `null` |
| `departure_time` / `arrival_time` | string | `09:35` / `15:00` | 現地時刻（`HH:MM`） |
| `arrival_day_offset` | integer | `0` | 到着日のずれ（-1〜2）。前日着は -1 |
| `duration_minutes` | integer | `865` | 所要時間（分）。経由便は途中の地上時間を含む |
| `stops` | integer | `0` | 途中で着陸する回数 |
| `via_airports` | string[] | `[]` | 途中で着陸する空港 |
| `aircraft` | string | `77W` | 機材の IATA コード |
| `distance_miles` | integer | `5974` | 距離（マイル） |
| `codeshares` | string[] | `["BA4603", "LA8911"]` | 提携便名 |

#### `get_flight_time`（F-02 区間の飛行時間）

**入力**: `origin`、`destination`（共通）

**出力**（共通項目に加えて）

| 項目 | 型 | 説明 |
|---|---|---|
| `nonstop_flight_count` | integer | 直行便の便数。0 のときは以下の集計項目が `null` になり、`note` で `find_connections` を案内する |
| `min_duration_minutes` | integer \| null | 所要時間の最短（分） |
| `max_duration_minutes` | integer \| null | 所要時間の最長（分） |
| `median_duration_minutes` | integer \| null | 所要時間の中央値（分、四捨五入） |
| `fastest_flight` | Flight \| null | 最短の便（同じなら出発時刻の早い便） |
| `by_airport_pair` | AirportPairStat[] | 空港ペアごとの内訳（便数の多い順）。空港どうしの指定でも 1 件入る |

**AirportPairStat**: `origin_airport`、`destination_airport`、`nonstop_flight_count`、`min_duration_minutes`、`max_duration_minutes`、`median_duration_minutes`

#### `search_locations`（F-03 地点検索）

**入力**

| 項目 | 型 | 必須 | 既定値 | 制約 | 説明 |
|---|---|---|---|---|---|
| `query` | string | ○ | — | 1〜100 文字 | コードまたは名前 |
| `limit` | integer | | 10 | 1〜50 | 返す最大件数 |

**出力**（共通項目に加えて）

| 項目 | 型 | 説明 |
|---|---|---|
| `candidates` | LocationCandidate[] | 一致度の高い順、同じなら便の数の多い順。該当なしなら空配列（`status` は `ok`） |

**LocationCandidate**

| 項目 | 型 | 例 | 説明 |
|---|---|---|---|
| `type` | string | `city` | `airport` / `city` |
| `code` | string | `TYO` | IATA コード |
| `city_code` | string | `TYO` | 属する都市コード（都市の場合は自分自身） |
| `name_en` / `name_ja` | string \| null | `Tokyo` / `東京` | 名前 |
| `country` | string | `JP` | 国コード（ISO 3166-1 alpha-2） |
| `airports` | string[] | `["HND", "NRT"]` | 属する空港（空港の場合は自分自身） |
| `departure_flight_count` | integer | `1234` | その地点から出る便の数（除外条件適用後） |
| `match` | string | `exact` | 一致の種類（`code` / `exact` / `prefix` / `partial`） |

#### `find_connections`（O-01 乗り継ぎルート探索）

**入力**

| 項目 | 型 | 必須 | 既定値 | 制約 | 説明 |
|---|---|---|---|---|---|
| `origin` | string | ○ | — | 共通 | 出発地 |
| `destination` | string | ○ | — | 共通 | 到着地 |
| `min_connection_minutes` | integer | | 60 | 0〜1440 | 最短の乗り継ぎ時間（分） |
| `max_connection_minutes` | integer | | 360 | 0〜1440、`min_connection_minutes` 以上 | 最長の乗り継ぎ時間（分） |
| `limit` | integer | | 10 | 1〜50 | 返す最大件数 |

**出力**（共通項目に加えて）

| 項目 | 型 | 説明 |
|---|---|---|
| `total_count` | integer | 条件に合うルートの総数 |
| `routes` | Route[] | 総所要時間の短い順（同じなら乗り継ぎ時間の短い順） |

**Route**

| 項目 | 型 | 説明 |
|---|---|---|
| `first_leg` | Flight | 1 区間目（直行便） |
| `second_leg` | Flight | 2 区間目（直行便） |
| `connection_airport` | string | 乗り継ぎ空港 |
| `connection_minutes` | integer | 乗り継ぎ時間（分） |
| `total_duration_minutes` | integer | 総所要時間（分）= 1 区間目の所要時間＋乗り継ぎ時間＋2 区間目の所要時間 |
| `departure_time` | string | 出発時刻（出発地の現地時刻） |
| `arrival_time` | string | 到着時刻（到着地の現地時刻） |
| `arrival_day_offset` | integer | 出発日から見た到着日のずれ |

**探索ルール**

| ルール | 内容 |
|---|---|
| 区間に使う便 | 直行便（`stops = 0`）のみ |
| 乗り継ぎ空港 | 1 区間目の到着空港 = 2 区間目の出発空港。乗り継ぎ空港は出発地・到着地の空港に含まれないこと |
| 乗り継ぎ時間 | 1 区間目の到着時刻と 2 区間目の出発時刻はどちらも乗り継ぎ空港の現地時刻なので、時差の計算は不要。`(2 区間目出発 − 1 区間目到着) mod 1440` を基本とし、最短乗り継ぎ時間に満たなければ 1440 分（1 日）ずつ足す。最長乗り継ぎ時間を超えたら対象外。毎日同じダイヤとみなすため、翌日の便につなぐこともある |
| 除外 | 1 区間目と 2 区間目が同じ便名（航空会社＋便番号）の組み合わせは、経由便として `search_flights` の `include_stops` で取れるため除外する |
| 総所要時間 | 各便の所要時間（`duration_minutes`）と乗り継ぎ時間の合計。時刻の差からは計算しない（時差があるため） |
| 到着日のずれ | 1 区間目の `arrival_day_offset` ＋ 乗り継ぎで足した日数 ＋ 2 区間目の `arrival_day_offset` |
| 直行便がある区間 | 探索する（エラーにしない）。`note` で直行便があることを知らせる |

### 3-4. 地点の解決ルール（C-01）

各ツールの `origin` / `destination`、および `search_locations` の `query` は、次の順で解決する。

1. **正規化**: Unicode NFKC 正規化（全角英数字→半角）→ 前後の空白除去 → 小文字化。正規化後に空なら入力エラー
2. **コードとして照合**（入力が英字 3 文字の場合）:
   1. 都市コード（`cities.city_code`）に一致すれば、その都市（属する空港すべて）
   2. 空港コード（`airports.airport_code`）に一致すれば、その空港
   - 都市コードを優先する。そのため、都市コードと空港コードが同じもの（例: `HOU` は都市 = IAH + HOU、空港 = ヒューストン・ホビー）は都市として扱う。結果の `airports` でどの空港が対象かわかるようにする
3. **名前として照合**（`location_aliases.alias_norm` に対して）:
   1. 完全一致（`match = exact`）
   2. 前方一致（`prefix`）
   3. 部分一致（`partial`）
   - 上の段階で 1 件以上見つかれば、下の段階は見ない
   - **完全一致の段階に限り**、手作業の別名（`location_aliases.source = 'manual'`）で当たった候補があれば、それ以外の候補を外す（例: 「ロンドン」→ `LON` だけにし、`YXU` は外す）。前方一致・部分一致では外さない（候補を広く返すため）
   - 同じ都市に属する空港と都市が両方当たった場合は、都市にまとめる（例: 「東京」→ `TYO`）
4. **結果の判定**（`origin` / `destination` の場合）:

| 照合結果 | `status` | 動作 |
|---|---|---|
| 1 件に決まった | `ok` | 検索を実行する |
| 0 件 | `location_not_found` | 検索せずに返す。`note` に「`search_locations` で地点を探してください」 |
| 2 件以上 | `ambiguous_location` | 検索せずに返す。`candidates` に上位 10 件。`note` に「コードで指定し直してください」 |

`search_locations` は、上の 1〜3 の結果を判定せずにそのまま候補一覧として返す。

### 3-5. エラーの返し方

| 種類 | 例 | 返し方 |
|---|---|---|
| 認証エラー | API キーがない・違う | HTTP 401（MCP 層まで届かない） |
| 準備中 | データ読み込み中 | HTTP 503 |
| 入力スキーマ違反 | 必須項目がない、型が違う | MCP SDK が検証し、`tools/call` の結果で `isError: true` |
| 入力値の業務エラー | `limit` が範囲外、`min_connection_minutes > max_connection_minutes`、空文字 | ツール内で検証し、`isError: true`。メッセージに項目名と許される範囲を書く |
| 地点が見つからない・1 つに決まらない | 「Portland」 | `isError: false`、`status` で知らせる（3-4） |
| 便がない | 直行便のない区間 | `isError: false`、`status: ok`、空の一覧と `note` |
| 想定外のエラー | DuckDB の例外など | `isError: true`、メッセージは「Internal error」のみ（詳細はログ）。エラーログにスタックトレースを出す |

---

## 4. バッチ処理設計

### 4-1. バッチ処理一覧

定期的に実行するバッチはない。

| ID | バッチ名 | 実行タイミング | 概要 |
| --- | --- | --- | --- |
| B-01 | 地点マスタ作成 | 開発時に手動で 1 回（データを作り直したいときのみ再実行） | OAG データ、OurAirports、Wikidata、手作業の別名から地点マスタ CSV を作る |

### 4-2. バッチ処理仕様

#### B-01: 地点マスタ作成

**実行方法**: 開発 PC で `uv run python scripts/build_locations.py --oag-uri s3://<oag-bucket>/<oag-key>` を実行する（`--oag-uri` を省くなら環境変数 `OAG_PARQUET_URI` が必須）。AWS の認証情報（S3 の読み取り）とインターネット接続が必要。出力された CSV を確認してからリポジトリにコミットする。

**処理内容**

1. S3 から OAG データを読み込み、**除外条件適用前の全行**から、空港コードと都市コードの組（`DEPAPT`/`DEPCITY`、`ARRAPT`/`ARRCITY`）と国コードを取り出す。これが収録対象の空港・都市になる
2. 除外条件適用後のデータから、空港ごとの出発便数を数える（`departure_flight_count`）
3. OurAirports の `airports.csv` をダウンロードし、`iata_code` で 1. の空港と結合して、空港名（英語）、都市名（`municipality`、英語）、国コードを得る
4. Wikidata の SPARQL エンドポイントに、IATA 空港コード（プロパティ P238）を持つ項目の日本語ラベルと、就航都市（P931）の日本語ラベル・英語ラベルを問い合わせ、空港コードで結合する
5. 都市の名前を決める。空港ごとに都市名の候補を出し、同じ都市コードに属する空港の候補のうち、最も多いもの（同数なら便数の多い空港のもの）を採用する（英語・日本語それぞれ）
   - 英語の候補: Wikidata の就航都市（P931）の英語ラベル。ただし行政区画名（`County`、`Municipality`、`Region`、`Metropolitan` などを含む）の場合や、ない場合は OurAirports の `municipality`。OurAirports を優先しないのは、成田の `municipality` が「Narita」で、都市 TYO の名前として不適切なため
   - 日本語の候補: Wikidata の就航都市の日本語ラベル。行政区画名（末尾が「郡」「県」「州」「都市圏」「地方」など）の場合は使わない（英語名で検索できる）
6. 手作業の別名ファイル `scripts/data/manual_aliases.csv` を読み込み、名前の欠けを補い、別名を追加する
7. 別名テーブルを作る（正規化は 3-4 の 1.）。重複した場合は先に登録した出典を残す（手作業 → 正式名 → Wikidata の別名の順）
   - 空港: 正式名（英・日）、Wikidata の英語ラベルと別名（英・日）、手作業の別名。空港コード・ICAO コードの形をした別名（例: `RJTT`）と 1 文字の別名は除く
   - 都市: 正式名（英・日）、Wikidata の就航都市名の元の表記（例: 東京都、Bangkok Metropolitan Region）、手作業の別名。OurAirports の `municipality` は、**都市に属する全空港で一致する場合だけ**別名にする（例: JKT は CGK・HLP とも Jakarta → 登録。TYO は Tokyo と Narita で不一致 → 登録しない。登録すると「Narita」が都市 TYO に解決され、NRT を指定できなくなる）
   - 書き出しは出力先と同じファイルシステム上で行い、3 ファイルをまとめて置き換える。途中で失敗したら元のファイルに戻す
8. 3 つの CSV（5-2）を `data/locations/` に書き出し、件数と欠けの集計（日本語名がない空港の数、OurAirports にない空港の一覧）を表示する

**入出力**

| 種別 | 名称 | 説明 |
| --- | --- | --- |
| 入力 | OAG データ（S3） | 空港・都市コードの対応、便数 |
| 入力 | OurAirports `airports.csv` | `https://davidmegginson.github.io/ourairports-data/airports.csv`（パブリックドメイン） |
| 入力 | Wikidata SPARQL | `https://query.wikidata.org/sparql`（CC0） |
| 入力 | `scripts/data/manual_aliases.csv` | 手作業の別名（FILE-03） |
| 出力 | `data/locations/airports.csv` 他 | 地点マスタ（FILE-02） |
| 出力 | 標準出力 | 件数と欠けの集計 |

**エラー時の挙動**

- OurAirports・Wikidata の取得に失敗した場合: 最大 3 回、間隔を空けてリトライし、それでも失敗したら何も書き出さずに終了する（中途半端な CSV を残さない）
- OurAirports にない空港: 名前を空にして収録し、集計に出す。必要なら `manual_aliases.csv` で補う
- Wikidata に日本語名がない空港: 英語名だけで収録する（要件 4-3 のとおり）
- Wikidata で同じ IATA コードに複数の項目がある場合: 稼働中の空港を優先し、それでも複数なら最初の 1 件を使う（詳細は詳細設計で決める）
- Wikidata への問い合わせでは、User-Agent に一般的なクライアント名を入れる（個人情報は含めない）

---

## 5. 帳票・ファイル設計

### 5-1. ファイル一覧

帳票は出力しない。扱うファイルは次のとおり。

| ID | 名称 | 種別 | 置き場所 | フォーマット | 概要 |
| --- | --- | --- | --- | --- | --- |
| FILE-01 | OAG スケジュールデータ | 入力（読み取り専用） | `s3://<oag-bucket>/<oag-key>`（環境変数 `OAG_PARQUET_URI` で必ず指定する。既定値はなく、リポジトリには書かない） | Parquet（カラム名なし、53 列） | 便データの正本 |
| FILE-02 | 地点マスタ | B-01 が出力 / サーバーが入力 | `data/locations/{airports,cities,aliases}.csv`（リポジトリとイメージに同梱） | CSV（UTF-8、BOM なし、ヘッダー行あり、カンマ区切り） | 地点名検索用 |
| FILE-03 | 手作業の別名 | B-01 の入力 | `scripts/data/manual_aliases.csv` | CSV（同上） | 主要都市・空港の日本語名の補完と別名 |
| FILE-04 | アプリケーションログ | 出力 | stdout → CloudWatch Logs | JSON Lines | アクセスログ・エラーログ |

### 5-2. ファイル仕様

#### FILE-01: OAG スケジュールデータ

- カラム名がないため、読み込み時に `read_s3_parquet.py` の `OAG_COLUMNS`（53 列）を順番に割り当てる。列数が 53 でなければ読み込み失敗とする
- 使用する列と変換方法は 6-3 の `flights` テーブルの定義を参照

#### FILE-02: 地点マスタ

**`airports.csv`**

| 列 | 例 | 説明 |
|---|---|---|
| `airport_code` | `HND` | 空港の IATA コード（一意） |
| `city_code` | `TYO` | 都市の IATA コード |
| `country` | `JP` | 国コード |
| `name_en` | `Tokyo Haneda International Airport` | 空港名（英語）。不明なら空 |
| `name_ja` | `東京国際空港` | 空港名（日本語）。不明なら空 |
| `departure_flight_count` | `512` | 出発便数（除外条件適用後） |

**`cities.csv`**

| 列 | 例 | 説明 |
|---|---|---|
| `city_code` | `TYO` | 都市の IATA コード（一意） |
| `country` | `JP` | 国コード |
| `name_en` | `Tokyo` | 都市名（英語）。不明なら空 |
| `name_ja` | `東京` | 都市名（日本語）。不明なら空 |

**`aliases.csv`**

| 列 | 例 | 説明 |
|---|---|---|
| `alias_norm` | `羽田` | 正規化済みの名前（3-4 の 1.） |
| `alias` | `羽田` | 元の表記 |
| `kind` | `airport` | `airport` / `city` |
| `code` | `HND` | 空港コードまたは都市コード |
| `source` | `manual` | `ourairports` / `wikidata` / `manual` |

#### FILE-03: 手作業の別名

| 列 | 例 | 説明 |
|---|---|---|
| `kind` | `airport` | `airport` / `city` |
| `code` | `HND` | 空港コードまたは都市コード |
| `alias` | `羽田` | 追加する名前 |
| `lang` | `ja` | `ja` / `en` |
| `is_primary` | `false` | `true` なら、その言語の正式名（`name_ja` / `name_en`）として使う（欠けの補完） |

初版では、日本国内の主要空港の通称（「羽田」「成田」「関空」「伊丹」など）と、主要都市の日本語名で Wikidata から取れなかったものを登録する。

#### FILE-04: アプリケーションログ

1 行 1 イベントの JSON。

| 項目 | 説明 |
|---|---|
| `timestamp` | ISO 8601（UTC） |
| `level` | `INFO` / `WARNING` / `ERROR` |
| `event` | `tool_call` / `auth_failed` / `startup` / `data_loaded` / `error` |
| `tool` | ツール名（`tool_call` のみ） |
| `arguments` | ツールの入力（`tool_call` のみ） |
| `status` | 結果の `status`、または `error` |
| `result_count` | 結果の件数 |
| `duration_ms` | 処理時間（ミリ秒） |
| `message` | エラーメッセージなど |

`Authorization` ヘッダーと API キーは出力しない。

---

## 6. ストレージ設計

### 6-1. 使用ストレージ

| ストレージ種別 | 製品・技術 | 用途 | 選定理由 |
| --- | --- | --- | --- |
| インメモリ分析 DB | DuckDB（プロセス内、インメモリ） | 便データと地点マスタの検索・集計 | S3 の Parquet を直接読める。データが小さく（約 4.6 万行）読み取り専用のため、永続 DB が不要。SQL で集計・結合ができる |
| オブジェクトストレージ | Amazon S3 | OAG データの正本（読み取り専用） | 既存 |
| ファイル（イメージ同梱） | CSV | 地点マスタの正本 | 内容をリポジトリで差分確認できる。サイズが小さい |

永続的に書き込むデータはない。すべてのテーブルは起動時に作り、プロセス終了とともに消える。

### 6-2. データモデル（ER 図）

```mermaid
erDiagram
  cities {
    varchar city_code PK
    varchar country
    varchar name_en
    varchar name_ja
  }
  airports {
    varchar airport_code PK
    varchar city_code FK
    varchar country
    varchar name_en
    varchar name_ja
    integer departure_flight_count
  }
  location_aliases {
    varchar alias_norm
    varchar alias
    varchar kind
    varchar code
    varchar source
  }
  flights {
    varchar carrier
    varchar flight_number
    varchar origin_airport FK
    varchar destination_airport FK
    smallint departure_minute
    smallint arrival_minute
    smallint arrival_day_offset
    smallint duration_minutes
    smallint stops
  }

  cities ||--|{ airports : "属する"
  airports ||--o{ flights : "出発（origin_airport）"
  airports ||--o{ flights : "到着（destination_airport）"
  airports ||--o{ location_aliases : "別名（kind=airport）"
  cities ||--o{ location_aliases : "別名（kind=city）"
```

（`flights` は主要な列のみ表示。全列は 6-3 を参照）

### 6-3. スキーマ定義

DuckDB には外部キー制約を付けない（読み込み時に整合性を確認する）。以下の「FK」は論理的な参照関係を表す。

#### テーブル名: flights

OAG データ（FILE-01）に除外条件を適用し、型を変換したもの。1 行が 1 つの便（直行便の 1 区間、または同じ便名の経由便の全区間）を表す。

**除外条件（Q-05 確定）**: 次のすべてを満たす行だけを残す（2023-01-05 のデータで 109,179 行 → 46,444 行）。

| 条件 | 理由 |
|---|---|
| `SERVICE IN ('J', 'S', 'G', 'Q', 'C')` | 旅客便のみ（J: 定期旅客、S: シャトル、G: 追加旅客便、Q: 旅客・貨物混載、C: チャーター旅客）。F/A/M（貨物・郵便）、U（陸上交通）、V（トラック輸送）を除く |
| `OPERATING <> 'N'` | コードシェアの販売便を除き、実運航便のみ残す（`O` = 実運航側、空欄 = コードシェアなし） |
| `GENACFT NOT IN ('TRN', 'BUS', 'LCH', 'TRS')` | 列車・バス・ボートなどの陸上・水上交通を除く（念のため `SERVICE` と二重に確認） |
| `DEPAPT <> ARRAPT` | 出発空港に戻る周回便（例: `DFW→JAN→DFW`）の行を除く |

**経由便の扱い（Q-06 確定）**: OAG では、行は（航空会社・便名・サフィックス・出発空港・到着空港）の組み合わせで一意である。`STOPS = 0` の行は直行の 1 区間、`STOPS > 0` の行は同じ便名で途中に着陸する便の全区間を表す。両方を残し、`stops` の値で直行便と経由便を区別する（重複にはならない）。`LONGEST` 列は使わない。

| カラム名 | 型 | 制約 | 元の列と変換 | 説明 |
| --- | --- | --- | --- | --- |
| `carrier` | varchar | NOT NULL | `CARRIER` | 運航航空会社の IATA コード |
| `flight_no` | varchar | NOT NULL | `FLTNO` の先頭の 0 を除く | 便番号（例: `43`） |
| `flight_suffix` | varchar | NULL 可 | `FLTSUFFX`（空なら NULL） | 便サフィックス |
| `flight_number` | varchar | NOT NULL | `carrier ‖ flight_no ‖ flight_suffix` | 表示用便名（例: `JL43`） |
| `origin_airport` | varchar | NOT NULL, FK → airports | `DEPAPT` | 出発空港 |
| `origin_city` | varchar | NOT NULL, FK → cities | `DEPCITY` | 出発都市 |
| `origin_terminal` | varchar | NULL 可 | `DEPTERM`（空なら NULL） | 出発ターミナル |
| `destination_airport` | varchar | NOT NULL, FK → airports | `ARRAPT` | 到着空港 |
| `destination_city` | varchar | NOT NULL, FK → cities | `ARRCITY` | 到着都市 |
| `destination_terminal` | varchar | NULL 可 | `ARRTERM`（空なら NULL） | 到着ターミナル |
| `departure_minute` | smallint | NOT NULL, 0〜1439 | `DEPTIM`（`HHMM`）→ 時×60＋分 | 出発時刻（現地、0 時からの分） |
| `arrival_minute` | smallint | NOT NULL, 0〜1439 | `ARRTIM`（`HHMM`）→ 時×60＋分 | 到着時刻（現地、0 時からの分） |
| `arrival_day_offset` | smallint | NOT NULL, -1〜2 | `ARRDAY`: 空 → 0、`1`〜`2` → その数、`P` → -1 | 到着日のずれ |
| `duration_minutes` | smallint | NOT NULL, > 0 | `ELPTIM`（`HHHMM`）→ 時×60＋分 | 所要時間（分） |
| `stops` | smallint | NOT NULL, ≥ 0 | `STOPS` | 途中で着陸する回数 |
| `via_airports` | varchar[] | NOT NULL（空配列可） | `INTAPT` を 3 文字ずつに分割 | 途中で着陸する空港 |
| `aircraft` | varchar | NOT NULL | `GENACFT` | 機材の IATA コード |
| `distance_miles` | integer | NULL 可 | `DISTANCE` | 距離（マイル） |
| `codeshares` | varchar[] | NOT NULL（空配列可） | `DUPCARFL`（例: `BA:4603/LA:8911`）を `/` で分割し、`:` を除いて先頭の 0 を除く | 提携便名（例: `BA4603`） |

読み込み時の検証: 時刻・所要時間の形式が不正な行、`arrival_day_offset` が範囲外の行は除外し、件数を警告ログに出す。

#### テーブル名: airports

地点マスタ `airports.csv`（FILE-02）をそのまま読み込む。列の定義は 5-2 を参照。

| カラム名 | 型 | 制約 | 説明 |
| --- | --- | --- | --- |
| `airport_code` | varchar | PRIMARY KEY | 空港の IATA コード |
| `city_code` | varchar | NOT NULL, FK → cities | 都市の IATA コード |
| `country` | varchar | NOT NULL | 国コード |
| `name_en` | varchar | NULL 可 | 空港名（英語） |
| `name_ja` | varchar | NULL 可 | 空港名（日本語） |
| `departure_flight_count` | integer | NOT NULL, ≥ 0 | 出発便数 |

#### テーブル名: cities

| カラム名 | 型 | 制約 | 説明 |
| --- | --- | --- | --- |
| `city_code` | varchar | PRIMARY KEY | 都市の IATA コード |
| `country` | varchar | NOT NULL | 国コード |
| `name_en` | varchar | NULL 可 | 都市名（英語） |
| `name_ja` | varchar | NULL 可 | 都市名（日本語） |

#### テーブル名: location_aliases

| カラム名 | 型 | 制約 | 説明 |
| --- | --- | --- | --- |
| `alias_norm` | varchar | NOT NULL | 正規化済みの名前（照合に使う） |
| `alias` | varchar | NOT NULL | 元の表記 |
| `kind` | varchar | NOT NULL, `airport` / `city` | 種別 |
| `code` | varchar | NOT NULL | 空港コード（`kind = airport`）または都市コード（`kind = city`） |
| `source` | varchar | NOT NULL | `ourairports` / `wikidata` / `manual` |

一意制約: (`alias_norm`, `kind`, `code`)

起動時の整合性確認: `flights` の空港・都市コードがすべて `airports` / `cities` にあること。ない場合は警告ログを出す（地点マスタが古い可能性。起動は続ける）。

---

## 7. 要件との対応

| 要件 | 対応する設計 |
|---|---|
| F-01 区間の便一覧 | `search_flights`（3-3）、`flights`（6-3） |
| F-02 区間の飛行時間 | `get_flight_time`（3-3） |
| F-03 地点検索 | `search_locations`（3-3）、地点の解決ルール（3-4）、地点マスタ（5-2、6-3） |
| O-01 乗り継ぎルート探索 | `find_connections`（3-3、探索ルール） |
| 4-0 対象とする便 | `flights` の除外条件（6-3） |
| 4-0 地点の指定・照合 | 地点の解決ルール（3-4） |
| 4-0 現地時刻・日のずれ | `Flight` の `departure_time` / `arrival_time` / `arrival_day_offset`（3-3） |
| 4-3 地点マスタ | B-01（4 章）、FILE-02 / FILE-03（5 章） |
| 5-1 可用性 | 1-6、`/health`（3-1） |
| 5-2 性能 | 1-6 |
| 5-3 セキュリティ | 1-3、1-6、3-5、FILE-04 |
| Q-05 除外ルール | **確定**（6-3） |
| Q-06 経由便の扱い | **確定**（6-3） |
| Q-07 地点マスタ作成手順 | **確定**（4-2 B-01） |

## 8. 未確定事項

| ID | 内容 | 推奨案 | 確認先 |
|---|---|---|---|
| BD-Q01 | 本番のドメイン名 | **確定**: 独自ドメインは使わない。CloudFront の既定ドメイン（`*.cloudfront.net`）で HTTPS を提供し、内部 ALB へ VPC オリジンで接続する（1-3） | ユーザー（2026-12-01 確定） |
| BD-Q02 | IaC の方式 | **確定**: Terraform | ユーザー（2026-12-01 確定） |
| BD-Q03 | 型チェックを入れるか | **確定**: 導入しない（ruff のみ。詳細設計 9 章） | 詳細設計で決定済み |
| BD-Q04 | 認証失敗が大量に来たときの対策（コードレビューのセキュリティ・低の指摘） | アプリでは対応せず、CloudFront に AWS WAF を付けてレートベースのルール（例: 同一 IP から 5 分間に 300 リクエストを超えたらブロック）を設定する。**次の機能（Terraform・デプロイ）のタスクとする** | 次の機能で実装 |
