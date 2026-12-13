"""単体テスト: Settings と既定値の定数（docs/tests/unit/config-and-logging.md 3-1）。"""

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from flight_time_mcp import config
from flight_time_mcp.config import Settings
from tests.conftest import DUMMY_OAG_URI

ENV_NAMES = (
    "MCP_API_KEY",
    "OAG_PARQUET_URI",
    "AWS_REGION",
    "LOCATIONS_DIR",
    "HOST",
    "PORT",
    "LOG_LEVEL",
    "DUCKDB_MEMORY_LIMIT",
    "DUCKDB_INSTALL_EXTENSIONS",
)
VALID_KEY = "k" * 32


@pytest.fixture
def clean_env(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    """Settings 関連の環境変数（大文字・小文字の両方）をすべて削除する。"""
    for name in ENV_NAMES:
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.lower(), raising=False)
    return monkeypatch


@pytest.fixture
def make_settings(clean_env: pytest.MonkeyPatch):
    """環境変数を設定して Settings を作る。

    必須の OAG_PARQUET_URI は、指定がなければダミーを入れる（None を渡すと入れない）。
    """

    def _make(**env: str | None) -> Settings:
        env = {"OAG_PARQUET_URI": DUMMY_OAG_URI, **env}
        for key, value in env.items():
            if value is not None:
                clean_env.setenv(key, value)
        return Settings()

    return _make


def test_ut_cfg_001_必須項目だけを指定したときの既定値(make_settings):
    s = make_settings(MCP_API_KEY="k" * 32, OAG_PARQUET_URI=DUMMY_OAG_URI)
    assert s.oag_parquet_uri == DUMMY_OAG_URI
    assert s.aws_region == "ap-northeast-1"
    assert s.host == "0.0.0.0"  # noqa: S104
    assert s.port == 8000
    assert s.log_level == "INFO"
    assert s.duckdb_memory_limit == "512MB"
    assert s.duckdb_install_extensions is False
    assert s.mcp_api_key.get_secret_value() == "k" * 32


def test_ut_cfg_002_すべての項目を環境変数で指定する(make_settings):
    s = make_settings(
        MCP_API_KEY="k" * 40,
        OAG_PARQUET_URI="/data/oag.parquet",
        AWS_REGION="us-east-1",
        LOCATIONS_DIR="/data/locations",
        HOST="127.0.0.1",
        PORT="9000",
        LOG_LEVEL="DEBUG",
        DUCKDB_MEMORY_LIMIT="256MB",
        DUCKDB_INSTALL_EXTENSIONS="true",
    )
    assert s.oag_parquet_uri == "/data/oag.parquet"
    assert s.aws_region == "us-east-1"
    assert s.locations_dir == Path("/data/locations")
    assert isinstance(s.locations_dir, Path)
    assert s.host == "127.0.0.1"
    assert s.port == 9000
    assert isinstance(s.port, int)
    assert s.log_level == "DEBUG"
    assert s.duckdb_memory_limit == "256MB"
    assert s.duckdb_install_extensions is True


@pytest.mark.parametrize("length", [0, 1, 31])
def test_ut_cfg_003_api_キーが短いとエラー(make_settings, length):
    with pytest.raises(ValidationError, match="MCP_API_KEY must be at least 32 characters"):
        make_settings(MCP_API_KEY="k" * length)


@pytest.mark.parametrize("length", [32, 33, 256])
def test_ut_cfg_003_api_キーが十分な長さなら受け付ける(make_settings, length):
    s = make_settings(MCP_API_KEY="k" * length)
    assert s.mcp_api_key.get_secret_value() == "k" * length


def test_ut_cfg_004_api_キーが未設定(clean_env):
    with pytest.raises(ValidationError) as exc_info:
        Settings()
    assert any("mcp_api_key" in err["loc"] for err in exc_info.value.errors())


def test_ut_cfg_005_api_キーの長さは文字単位で数える(make_settings):
    s = make_settings(MCP_API_KEY="あ" * 32)
    assert s.mcp_api_key.get_secret_value() == "あ" * 32
    with pytest.raises(ValidationError):
        make_settings(MCP_API_KEY="あ" * 31)


def test_ut_cfg_006_api_キーは_repr_str_に出ない(make_settings):
    key = "secret-" + "x" * 30
    s = make_settings(MCP_API_KEY=key)
    outputs = [
        repr(s),
        str(s),
        repr(s.mcp_api_key),
        str(s.mcp_api_key),
        s.model_dump_json(),
        json.dumps(s.model_dump(), default=str),
    ]
    for text in outputs:
        assert key not in text
    assert s.mcp_api_key.get_secret_value() == key


def test_ut_cfg_007_public_dict(make_settings):
    s = make_settings(MCP_API_KEY="k" * 32, LOCATIONS_DIR="/data/locations", PORT="9000")
    d = s.public_dict()
    assert set(d) == {
        "oag_parquet_uri",
        "aws_region",
        "locations_dir",
        "host",
        "port",
        "log_level",
        "duckdb_memory_limit",
        "duckdb_install_extensions",
    }
    assert "mcp_api_key" not in d
    assert d["locations_dir"] == "/data/locations"
    assert isinstance(d["locations_dir"], str)
    assert d["port"] == 9000
    assert isinstance(d["port"], int)
    dumped = json.dumps(d)
    assert "k" * 32 not in dumped
    assert d["duckdb_install_extensions"] is False
    assert d["oag_parquet_uri"] == "s3://***"  # 実際のバケットとキーはログに出さない
    assert "example-bucket" not in dumped
    with_flag = make_settings(MCP_API_KEY="k" * 32, DUCKDB_INSTALL_EXTENSIONS="true").public_dict()
    assert with_flag["duckdb_install_extensions"] is True


@pytest.mark.parametrize("port", ["0", "65536", "-1", "abc", "80.5", ""])
def test_ut_cfg_008_port_の範囲外はエラー(make_settings, port):
    with pytest.raises(ValidationError):
        make_settings(MCP_API_KEY=VALID_KEY, PORT=port)


@pytest.mark.parametrize("port", [1, 8000, 65535])
def test_ut_cfg_008_port_の有効値(make_settings, port):
    s = make_settings(MCP_API_KEY=VALID_KEY, PORT=str(port))
    assert s.port == port
    assert isinstance(s.port, int)


@pytest.mark.parametrize("level", ["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"])
def test_ut_cfg_009_log_level_大文字はそのまま(make_settings, level):
    assert make_settings(MCP_API_KEY=VALID_KEY, LOG_LEVEL=level).log_level == level


@pytest.mark.parametrize(
    ("value", "expected"), [("debug", "DEBUG"), ("Info", "INFO"), ("warning", "WARNING")]
)
def test_ut_cfg_009_log_level_は大文字に正規化される(make_settings, value, expected):
    assert make_settings(MCP_API_KEY=VALID_KEY, LOG_LEVEL=value).log_level == expected


@pytest.mark.parametrize("value", ["TRACE", "WARN", "FATAL", "", " INFO"])
def test_ut_cfg_009_log_level_不正な値はエラー(make_settings, value):
    with pytest.raises(ValidationError) as exc_info:
        make_settings(MCP_API_KEY=VALID_KEY, LOG_LEVEL=value)
    text = str(exc_info.value)
    assert "LOG_LEVEL must be one of" in text
    for level in ("CRITICAL", "DEBUG", "ERROR", "INFO", "WARNING"):
        assert level in text


def test_ut_cfg_010_環境変数名は大文字小文字を区別しない(clean_env):
    clean_env.setenv("mcp_api_key", "k" * 32)
    clean_env.setenv("oag_parquet_uri", DUMMY_OAG_URI)
    clean_env.setenv("port", "9001")
    s = Settings()
    assert s.mcp_api_key.get_secret_value() == "k" * 32
    assert s.port == 9001


def test_ut_cfg_010_未知の環境変数は無視される(clean_env):
    clean_env.setenv("MCP_API_KEY", VALID_KEY)
    clean_env.setenv("OAG_PARQUET_URI", DUMMY_OAG_URI)
    clean_env.setenv("UNRELATED_VAR", "1")
    clean_env.setenv("AWS_PROFILE", "dev")
    clean_env.setenv("HOME", "/x")
    s = Settings()
    assert not hasattr(s, "unrelated_var")


def test_ut_cfg_011_env_ファイルは読み込まない(clean_env, tmp_path):
    (tmp_path / ".env").write_text(f"MCP_API_KEY={'e' * 40}\nPORT=1234\n", encoding="utf-8")
    clean_env.chdir(tmp_path)
    with pytest.raises(ValidationError):
        Settings()
    clean_env.setenv("MCP_API_KEY", VALID_KEY)
    clean_env.setenv("OAG_PARQUET_URI", DUMMY_OAG_URI)
    assert Settings().port == 8000


def test_ut_cfg_012_locations_dir_の既定値(make_settings):
    s = make_settings(MCP_API_KEY=VALID_KEY)
    assert s.locations_dir == Path("data/locations")
    assert isinstance(s.locations_dir, Path)


def test_ut_cfg_012_locations_dir_を環境変数で指定する(make_settings):
    s = make_settings(MCP_API_KEY=VALID_KEY, LOCATIONS_DIR="/app/data/locations")
    assert s.locations_dir == Path("/app/data/locations")


@pytest.mark.parametrize("region", ["ap-northeast-1", "us-east-1", "us-gov-west-1", "cn-north-1"])
def test_ut_cfg_014_aws_region_の形式_受け付ける(make_settings, region):
    s = make_settings(MCP_API_KEY=VALID_KEY, AWS_REGION=region)
    assert s.aws_region == region


@pytest.mark.parametrize(
    "region",
    ["", "AP-NORTHEAST-1", "ap-northeast", "ap-northeast-1x", "ap-northeast-1'; DROP", "evil.com/"],
    ids=["empty", "upper", "no-digit", "suffix", "sql", "host"],
)
def test_ut_cfg_014_aws_region_の形式_エラー(make_settings, region):
    with pytest.raises(ValidationError, match="AWS_REGION must be an AWS region name"):
        make_settings(MCP_API_KEY=VALID_KEY, AWS_REGION=region)


@pytest.mark.parametrize(
    ("value", "expected"),
    [(None, False), ("true", True), ("1", True), ("yes", True), ("false", False), ("0", False)],
    ids=["unset", "true", "1", "yes", "false", "0"],
)
def test_ut_cfg_015_duckdb_install_extensions(make_settings, value, expected):
    env = {"MCP_API_KEY": VALID_KEY}
    if value is not None:
        env["DUCKDB_INSTALL_EXTENSIONS"] = value
    assert make_settings(**env).duckdb_install_extensions is expected


def test_ut_cfg_015_duckdb_install_extensions_不正値(make_settings):
    with pytest.raises(ValidationError, match="duckdb_install_extensions"):
        make_settings(MCP_API_KEY=VALID_KEY, DUCKDB_INSTALL_EXTENSIONS="maybe")


def test_ut_cfg_015_duckdb_install_extensions_小文字の環境変数名(clean_env):
    clean_env.setenv("MCP_API_KEY", VALID_KEY)
    clean_env.setenv("OAG_PARQUET_URI", DUMMY_OAG_URI)
    clean_env.setenv("duckdb_install_extensions", "true")
    assert Settings().duckdb_install_extensions is True


@pytest.mark.parametrize("value", [None, ""], ids=["unset", "empty"])
def test_ut_cfg_016_oag_parquet_uri_は必須(make_settings, value):
    with pytest.raises(ValidationError) as exc_info:
        make_settings(MCP_API_KEY=VALID_KEY, OAG_PARQUET_URI=value)
    assert [".".join(map(str, e["loc"])) for e in exc_info.value.errors()] == ["oag_parquet_uri"]


def test_ut_cfg_013_既定値の定数():
    # OAG の場所は環境ごとに違うため、既定値を持たない（リポジトリに実データの場所を書かない）
    assert not hasattr(config, "DEFAULT_OAG_PARQUET_URI")
    assert config.DEFAULT_AWS_REGION == "ap-northeast-1"
    assert config.DEFAULT_LOG_LEVEL == "INFO"
    assert config.MIN_API_KEY_LENGTH == 32
    assert {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"} == set(config.LOG_LEVELS)


@pytest.mark.parametrize(
    ("uri", "expected"),
    [
        ("s3://example-bucket/oag/data.parquet", "s3://***"),
        ("s3://example-bucket", "s3://***"),
        ("https://example.com/oag.parquet", "https://***"),
        ("/data/oag.parquet", "/data/oag.parquet"),
        ("oag.parquet", "oag.parquet"),
    ],
)
def test_ut_cfg_017_mask_uri(uri, expected):
    assert config.mask_uri(uri) == expected
