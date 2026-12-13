# flight-time-mcp

An MCP server built on OAG airline schedule data (one day: 2023-01-05). It provides **flight lists for a route, flight times, location search and one-stop connection search**.
It runs over MCP Streamable HTTP (stateless, JSON responses) and authenticates with `Authorization: Bearer <API key>`.

Design documents: `docs/specs/` (requirements, basic design, detailed design, OpenAPI)

## Tools

| Tool | Description |
|---|---|
| `search_flights` | Flights on a route (operating flights only; direct flights by default, add `include_stops=true` for flights with stops) |
| `get_flight_time` | Direct flight duration (min, max, median), the shortest flight, and a breakdown per airport pair |
| `search_locations` | Search airports and cities by code or name (Japanese or English) |
| `find_connections` | One-stop connection search (sorted by shortest total travel time) |

Every tool accepts a location as an airport code (`HND`), a city code (`TYO` = HND + NRT), or a name (「東京」, 「羽田」, "Tokyo", "Heathrow").

## Running locally

Requirements: [uv](https://docs.astral.sh/uv/), Python 3.14, and AWS credentials that can read the data on S3 (`AWS_PROFILE` or similar)

```bash
uv sync
# DuckDB reads the OAG Parquet directly from S3 with its httpfs and aws extensions.
# For local development, let the server install them on first start if they are missing
export DUCKDB_INSTALL_EXTENSIONS=true
export OAG_PARQUET_URI="s3://<your-bucket>/<path-to-oag-parquet>"   # required, no default
export MCP_API_KEY="$(openssl rand -hex 32)"   # at least 32 characters
uv run python -m flight_time_mcp
```

After startup, `/health` returns 200 once the data has loaded from S3 (503 while loading).

```bash
curl -s localhost:8000/health
# {"status":"ok","data_date":"2023-01-05","flight_rows":46444,"location_rows":3502}
```

### Environment variables

| Variable | Default | Description |
|---|---|---|
| `MCP_API_KEY` | (required) | API key for Bearer authentication (at least 32 characters) |
| `OAG_PARQUET_URI` | (required) | Location of the OAG data: `s3://<bucket>/<key>` (read directly by DuckDB httpfs) or a local path. There is no default; the server exits with `config_error` if it is missing |
| `AWS_REGION` | `ap-northeast-1` | Region for the S3 credentials (must look like `ap-northeast-1`) |
| `LOCATIONS_DIR` | `data/locations` | Directory with the location master CSVs |
| `HOST` / `PORT` | `0.0.0.0` / `8000` | |
| `LOG_LEVEL` | `INFO` | |
| `DUCKDB_MEMORY_LIMIT` | `512MB` | |
| `DUCKDB_INSTALL_EXTENSIONS` | `false` | **Development only.** If `true`, install the DuckDB `httpfs`/`aws` extensions when they are missing (once, into `~/.duckdb/extensions`). Leave it unset in production: the Docker image already has them |

### Docker

```bash
docker build -t flight-time-mcp .
docker run --rm -p 8000:8000 \
  -e MCP_API_KEY -e OAG_PARQUET_URI \
  -e AWS_ACCESS_KEY_ID -e AWS_SECRET_ACCESS_KEY -e AWS_SESSION_TOKEN \
  flight-time-mcp
```

## MCP client configuration

Claude Code (`.mcp.json`):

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

Python (MCP SDK 2.x):

```python
import httpx2  # the mcp 2.x client uses httpx2, not httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

headers = {"Authorization": f"Bearer {api_key}"}
async with httpx2.AsyncClient(headers=headers) as http:
    async with streamable_http_client("http://localhost:8000/mcp", http_client=http) as (read, write, *_):
        async with ClientSession(read, write) as session:
            await session.initialize()
            result = await session.call_tool("search_flights", {"origin": "東京", "destination": "LHR"})
            print(result.structured_content)  # attribute names are snake_case in 2.x
```

## Rebuilding the location master

The CSVs in `data/locations/` are built from the OAG data, OurAirports (public domain), Wikidata (CC0) and hand-written aliases (`scripts/data/manual_aliases.csv`).

```bash
OAG_PARQUET_URI="s3://<your-bucket>/<path-to-oag-parquet>" uv run python scripts/build_locations.py
# or: uv run python scripts/build_locations.py --oag-uri "s3://<your-bucket>/<path-to-oag-parquet>"
```

This needs AWS credentials and internet access. Check the summary printed at the end (locations without a Japanese name, airports missing from OurAirports), add entries to `manual_aliases.csv` if needed, and run it again.

## Development

```bash
uv run ruff check . && uv run ruff format --check .
uv run pytest                 # unit and integration tests
OAG_PARQUET_URI="s3://<your-bucket>/<path-to-oag-parquet>" uv run pytest -m aws   # real S3 data (needs AWS credentials; skipped if OAG_PARQUET_URI is unset)
```
