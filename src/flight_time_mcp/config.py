"""環境変数から読み込む設定（詳細設計 5-1）。"""

from pathlib import Path

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

MIN_API_KEY_LENGTH = 32

# 既定値。地点マスタ作成スクリプト（scripts/build_locations.py）も同じ値を使う
DEFAULT_OAG_PARQUET_URI = "s3://wikivoyage-bucket/pages/oag-export/data"
DEFAULT_AWS_REGION = "ap-northeast-1"
DEFAULT_LOG_LEVEL = "INFO"
LOG_LEVELS = frozenset({"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"})


class Settings(BaseSettings):
    """サーバーの設定。値はすべて環境変数から読み込む。"""

    model_config = SettingsConfigDict(env_prefix="", case_sensitive=False, extra="ignore")

    mcp_api_key: SecretStr = Field(description="Bearer 認証の API キー（32 文字以上）")
    oag_parquet_uri: str = DEFAULT_OAG_PARQUET_URI
    aws_region: str = DEFAULT_AWS_REGION
    locations_dir: Path = Path("data/locations")
    host: str = "0.0.0.0"  # noqa: S104 コンテナ内で ALB からの通信を受けるため
    port: int = Field(default=8000, ge=1, le=65535)
    log_level: str = DEFAULT_LOG_LEVEL
    duckdb_memory_limit: str = "512MB"

    @field_validator("mcp_api_key")
    @classmethod
    def _check_api_key_length(cls, value: SecretStr) -> SecretStr:
        if len(value.get_secret_value()) < MIN_API_KEY_LENGTH:
            raise ValueError(f"MCP_API_KEY must be at least {MIN_API_KEY_LENGTH} characters")
        return value

    @field_validator("log_level")
    @classmethod
    def _check_log_level(cls, value: str) -> str:
        upper = value.upper()
        if upper not in LOG_LEVELS:
            raise ValueError(f"LOG_LEVEL must be one of {'/'.join(sorted(LOG_LEVELS))}")
        return upper

    def public_dict(self) -> dict[str, object]:
        """ログに出してよい設定値（API キーを除く）。"""
        return {
            "oag_parquet_uri": self.oag_parquet_uri,
            "aws_region": self.aws_region,
            "locations_dir": str(self.locations_dir),
            "host": self.host,
            "port": self.port,
            "log_level": self.log_level,
            "duckdb_memory_limit": self.duckdb_memory_limit,
        }
