"""JSON 形式のログとリクエスト ID（詳細設計 3-3）。"""

import json
import logging
import sys
import traceback
from contextvars import ContextVar
from datetime import UTC, datetime

request_id_var: ContextVar[str | None] = ContextVar("request_id", default=None)

# LogRecord の標準属性。これ以外の extra をログの項目として出力する
_RESERVED = set(logging.LogRecord("", 0, "", 0, "", None, None).__dict__) | {"message", "asctime"}

# 誤って extra に渡されても出力しない項目
_FORBIDDEN_KEYS = {"authorization", "api_key", "mcp_api_key"}


def _utc_timestamp(created: float) -> str:
    """ISO 8601（UTC、ミリ秒、末尾 Z）。例: 2026-12-01T00:00:00.123Z"""
    return datetime.fromtimestamp(created, UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class JsonFormatter(logging.Formatter):
    """1 行 1 JSON のフォーマッター。すべてのログに request_id を付ける。"""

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
    """ルートロガーを JSON 出力（stdout）に設定する。"""
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level)
    # ライブラリのログは WARNING 以上に絞る（MCP SDK・boto3 は INFO で大量に出すため）
    for name in ("mcp", "botocore", "boto3", "s3transfer", "urllib3", "uvicorn", "httpx"):
        logging.getLogger(name).setLevel(logging.WARNING)
