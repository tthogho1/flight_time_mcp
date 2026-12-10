"""JSON logging and request IDs (detailed design 3-3)."""

import json
import logging
import sys
import traceback
from contextvars import ContextVar
from datetime import UTC, datetime

request_id_var: ContextVar[str | None] = ContextVar("request_id", default=None)

# Standard LogRecord attributes. Any other extra is written as a log field
_RESERVED = set(logging.LogRecord("", 0, "", 0, "", None, None).__dict__) | {"message", "asctime"}

# Fields never written even if passed in extra by mistake
_FORBIDDEN_KEYS = {"authorization", "api_key", "mcp_api_key"}


def _utc_timestamp(created: float) -> str:
    """ISO 8601 (UTC, milliseconds, trailing Z). Example: 2026-12-01T00:00:00.123Z"""
    return datetime.fromtimestamp(created, UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class JsonFormatter(logging.Formatter):
    """One-JSON-object-per-line formatter. Adds request_id to every log."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, object] = {
            "timestamp": _utc_timestamp(record.created),
            "level": record.levelname,
            "request_id": request_id_var.get(),
            "event": getattr(record, "event", None) or record.getMessage(),
            "message": record.getMessage(),
            "logger": record.name,
        }
        for key, value in record.__dict__.items():
            if key in _RESERVED or key in payload or key.lower() in _FORBIDDEN_KEYS:
                continue
            payload[key] = value
        if record.exc_info:
            payload["stack_trace"] = "".join(traceback.format_exception(*record.exc_info))
        return json.dumps(payload, ensure_ascii=False, default=str)


def configure_logging(level: str = "INFO") -> None:
    """Configure the root logger for JSON output (stdout)."""
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level)
    # Limit library logs to WARNING and above (the MCP SDK and boto3 are very noisy at INFO)
    for name in ("mcp", "botocore", "boto3", "s3transfer", "urllib3", "uvicorn", "httpx"):
        logging.getLogger(name).setLevel(logging.WARNING)
