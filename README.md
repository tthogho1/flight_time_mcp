# flight-time-mcp

OAG の航空スケジュールデータ（2023-01-05 の 1 日分）から、**区間の便一覧・飛行時間・地点検索・乗り継ぎ探索**を提供する MCP サーバーです。
MCP の Streamable HTTP（ステートレス、JSON レスポンス）で動き、`Authorization: Bearer <API キー>` で認証します。

設計書: `docs/specs/`（要件定義・基本設計・詳細設計・OpenAPI）

## 提供するツール

| ツール | 内容 |
|---|---|
| `search_flights` | 区間の便一覧（実運航便のみ。既定は直行便のみ、`include_stops=true` で経由便も） |
| `get_flight_time` | 直行便の所要時間（最短・最長・中央値）、最短の便、空港ペアごとの内訳 |
| `search_locations` | 空港・都市をコードまたは名前（日本語・英語）で検索 |
| `find_connections` | 1 回乗り継ぎのルート探索（総所要時間の短い順） |

地点はどのツールでも、空港コード（`HND`）、都市コード（`TYO` = HND + NRT）、名前（「東京」「羽田」「Tokyo」「Heathrow」）で指定できます。

## ローカルで動かす

必要なもの: [uv](https://docs.astral.sh/uv/)、Python 3.14、S3 のデータを読める AWS の認証情報（`AWS_PROFILE` など）

```bash
uv sync
export MCP_API_KEY="$(openssl rand -hex 32)"   # 32 文字以上
uv run python -m flight_time_mcp
```

起動後、S3 からデータを読み込み終わると `/health` が 200 を返します（読み込み中は 503）。

```bash
curl -s localhost:8000/health
# {"status":"ok","data_date":"2023-01-05","flight_rows":46444,"location_rows":3502}
```

### 環境変数

| 変数 | 既定値 | 説明 |
|---|---|---|
| `MCP_API_KEY` | （必須） | Bearer 認証の API キー（32 文字以上） |
| `OAG_PARQUET_URI` | `s3://wikivoyage-bucket/pages/oag-export/data` | OAG データの場所（`s3://` またはローカルパス） |
| `AWS_REGION` | `ap-northeast-1` | |
| `LOCATIONS_DIR` | `data/locations` | 地点マスタ CSV のディレクトリ |
| `HOST` / `PORT` | `0.0.0.0` / `8000` | |
| `LOG_LEVEL` | `INFO` | |
| `DUCKDB_MEMORY_LIMIT` | `512MB` | |

### Docker

```bash
docker build -t flight-time-mcp .
docker run --rm -p 8000:8000 \
  -e MCP_API_KEY \
  -e AWS_ACCESS_KEY_ID -e AWS_SECRET_ACCESS_KEY -e AWS_SESSION_TOKEN \
  flight-time-mcp
```

## MCP クライアントの設定例

Claude Code（`.mcp.json`）:

```json
{
  "mcpServers": {
    "flight-time": {
      "type": "http",
      "url": "http://localhost:8000/mcp",
      "headers": { "Authorization": "Bearer ${FLIGHT_TIME_MCP_API_KEY}" }
    }
  }
}
```

Python（MCP SDK 2.x）:

```python
import httpx2  # mcp 2.x のクライアントは httpx ではなく httpx2 を使う
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

headers = {"Authorization": f"Bearer {api_key}"}
async with httpx2.AsyncClient(headers=headers) as http:
    async with streamable_http_client("http://localhost:8000/mcp", http_client=http) as (read, write, *_):
        async with ClientSession(read, write) as session:
            await session.initialize()
            result = await session.call_tool("search_flights", {"origin": "東京", "destination": "LHR"})
            print(result.structured_content)  # 2.x の属性名はスネークケース
```

## 地点マスタを作り直す

`data/locations/` の CSV は、OAG データ・OurAirports（パブリックドメイン）・Wikidata（CC0）・手作業の別名（`scripts/data/manual_aliases.csv`）から作ります。

```bash
uv run python scripts/build_locations.py
```

AWS の認証情報とインターネット接続が必要です。最後に表示される集計（日本語名がない地点、OurAirports にない空港）を確認し、必要なら `manual_aliases.csv` に追記して再実行してください。

## 開発

```bash
uv run ruff check . && uv run ruff format --check .
uv run pytest                 # 単体・結合テスト
uv run pytest -m aws          # 本物の S3 データを使うテスト（AWS の認証情報が必要）
```
