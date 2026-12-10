"""/health (for the ALB health check, detailed design 1-8)."""

from collections.abc import Awaitable, Callable

from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from flight_time_mcp.data.store import DataStore, StoreState


def make_health_endpoint(store: DataStore) -> Callable[[Request], Awaitable[Response]]:
    async def health(_request: Request) -> Response:
        snapshot = store.snapshot()
        if snapshot.state is StoreState.READY:
            return JSONResponse(
                {
                    "status": "ok",
                    "data_date": snapshot.data_date.isoformat() if snapshot.data_date else None,
                    "flight_rows": snapshot.flight_rows,
                    "location_rows": snapshot.location_rows,
                }
            )
        status = "loading" if snapshot.state is StoreState.LOADING else "error"
        return JSONResponse({"status": status}, status_code=503)

    return health
