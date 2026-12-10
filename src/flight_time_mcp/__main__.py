"""Entry point: python -m flight_time_mcp"""

import logging
import sys

import uvicorn
from pydantic import ValidationError

from flight_time_mcp.app import create_app
from flight_time_mcp.config import DEFAULT_LOG_LEVEL, Settings
from flight_time_mcp.logging_setup import configure_logging

logger = logging.getLogger("flight_time_mcp")


def main() -> int:
    # Configure logging at the default level before reading Settings, so validation errors are JSON too.
    # Don't read env vars here so a bad LOG_LEVEL can't crash this step (reconfigured after validation)
    configure_logging(DEFAULT_LOG_LEVEL)
    try:
        settings = Settings()
    except ValidationError as e:
        # Log only field names and reasons, never the input values (they may contain the API key)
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
        log_config=None,  # use the JSON output from configure_logging
        timeout_graceful_shutdown=10,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
