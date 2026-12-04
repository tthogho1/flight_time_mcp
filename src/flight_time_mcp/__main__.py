"""エントリーポイント: python -m flight_time_mcp"""

import logging
import sys

import uvicorn
from pydantic import ValidationError

from flight_time_mcp.app import create_app
from flight_time_mcp.config import DEFAULT_LOG_LEVEL, Settings
from flight_time_mcp.logging_setup import configure_logging

logger = logging.getLogger("flight_time_mcp")


def main() -> int:
    # 設定の検証エラーも JSON で出せるよう、Settings を読む前に既定のレベルで設定しておく。
    # LOG_LEVEL がここで不正な値でも落ちないよう、環境変数は読まない（検証後に設定し直す）
    configure_logging(DEFAULT_LOG_LEVEL)
    try:
        settings = Settings()
    except ValidationError as e:
        # 入力値（API キーを含みうる）は出さず、項目名と理由だけを出す
        problems = [{"field": ".".join(map(str, err["loc"])), "reason": err["msg"]} for err in e.errors()]
        logger.critical(
            "invalid configuration",
            extra={"event": "config_error", "error_code": "config_error", "problems": problems},
        )
        return 1

    configure_logging(settings.log_level)
    logger.info("starting server", extra={"event": "startup", "settings": settings.public_dict()})
    uvicorn.run(
        create_app(settings),
        host=settings.host,
        port=settings.port,
        access_log=False,
        log_config=None,  # configure_logging の JSON 出力を使う
        timeout_graceful_shutdown=10,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
