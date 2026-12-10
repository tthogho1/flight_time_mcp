"""HTTP fetching with retries (detailed design 6-5, 6-6)."""

import time
from collections.abc import Callable

import httpx

USER_AGENT = "flight-time-mcp-location-builder/1.0"
RETRY_WAITS_SECONDS = (2, 4, 8)


def with_retry(request: Callable[[], httpx.Response], what: str) -> httpx.Response:
    """Retry request() up to 3 times. On 429, wait as Retry-After says."""
    last_error: Exception | None = None
    rate_limited = False
    for attempt, wait in enumerate((0, *RETRY_WAITS_SECONDS)):
        # If the last response was 429 we already waited for Retry-After, so skip the normal backoff
        if wait and not rate_limited:
            time.sleep(wait)
        rate_limited = False
        try:
            response = request()
        except httpx.HTTPError as e:
            last_error = e
            print(f"  {what}: request failed (attempt {attempt + 1}): {e}")
            continue
        if response.status_code == 429:
            retry_after = _retry_after_seconds(response.headers.get("Retry-After"))
            print(f"  {what}: rate limited, waiting {retry_after}s")
            time.sleep(retry_after)
            rate_limited = True
            last_error = httpx.HTTPStatusError("429", request=response.request, response=response)
            continue
        if response.status_code >= 500:
            last_error = httpx.HTTPStatusError(
                str(response.status_code), request=response.request, response=response
            )
            print(f"  {what}: HTTP {response.status_code} (attempt {attempt + 1})")
            continue
        response.raise_for_status()
        return response
    raise RuntimeError(f"{what}: giving up after retries") from last_error


def _retry_after_seconds(value: str | None, default: int = 10, maximum: int = 120) -> int:
    """Read Retry-After (seconds). Fall back to the default if it is not a number (e.g. a date)."""
    try:
        return min(max(int(value or default), 0), maximum)
    except ValueError:
        return default


def new_client(timeout_seconds: float) -> httpx.Client:
    return httpx.Client(timeout=timeout_seconds, headers={"User-Agent": USER_AGENT}, follow_redirects=True)
