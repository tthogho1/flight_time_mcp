"""Settings read from environment variables (detailed design 5-1)."""

import re
from pathlib import Path

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

MIN_API_KEY_LENGTH = 32

# Defaults. The location master build script (scripts/build_locations.py) uses the same values
DEFAULT_OAG_PARQUET_URI = "s3://wikivoyage-bucket/pages/oag-export/data"
DEFAULT_AWS_REGION = "ap-northeast-1"
DEFAULT_LOG_LEVEL = "INFO"
LOG_LEVELS = frozenset({"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"})
# AWS region names such as ap-northeast-1 or us-gov-west-1
AWS_REGION_PATTERN = re.compile(r"[a-z]{2}(-[a-z]+)+-[0-9]")


class Settings(BaseSettings):
    """Server settings. All values are read from environment variables."""

    model_config = SettingsConfigDict(env_prefix="", case_sensitive=False, extra="ignore")

    mcp_api_key: SecretStr = Field(description="API key for Bearer authentication (at least 32 characters)")
    oag_parquet_uri: str = DEFAULT_OAG_PARQUET_URI
    aws_region: str = DEFAULT_AWS_REGION
    locations_dir: Path = Path("data/locations")
    host: str = "0.0.0.0"  # noqa: S104 inside the container it must accept traffic from the ALB
    port: int = Field(default=8000, ge=1, le=65535)
    log_level: str = DEFAULT_LOG_LEVEL
    duckdb_memory_limit: str = "512MB"
    # Development only: install the DuckDB httpfs/aws extensions if they are missing.
    # Never set in production, where the image already has them (detailed design 6-2)
    duckdb_install_extensions: bool = False

    @field_validator("mcp_api_key")
    @classmethod
    def _check_api_key_length(cls, value: SecretStr) -> SecretStr:
        if len(value.get_secret_value()) < MIN_API_KEY_LENGTH:
            raise ValueError(f"MCP_API_KEY must be at least {MIN_API_KEY_LENGTH} characters")
        return value

    @field_validator("aws_region")
    @classmethod
    def _check_aws_region(cls, value: str) -> str:
        if not AWS_REGION_PATTERN.fullmatch(value):
            raise ValueError("AWS_REGION must be an AWS region name such as ap-northeast-1")
        return value

    @field_validator("log_level")
    @classmethod
    def _check_log_level(cls, value: str) -> str:
        upper = value.upper()
        if upper not in LOG_LEVELS:
            raise ValueError(f"LOG_LEVEL must be one of {'/'.join(sorted(LOG_LEVELS))}")
        return upper

    def public_dict(self) -> dict[str, object]:
        """Settings that are safe to log (everything except the API key)."""
        return {
            "oag_parquet_uri": self.oag_parquet_uri,
            "aws_region": self.aws_region,
            "locations_dir": str(self.locations_dir),
            "host": self.host,
            "port": self.port,
            "log_level": self.log_level,
            "duckdb_memory_limit": self.duckdb_memory_limit,
            "duckdb_install_extensions": self.duckdb_install_extensions,
        }
