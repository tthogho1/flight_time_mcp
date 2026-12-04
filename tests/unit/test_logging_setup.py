"""単体テスト: JsonFormatter / request_id_var / configure_logging（config-and-logging.md 3-2, 3-3）。"""

import json
import logging
import re
import sys
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from flight_time_mcp.logging_setup import JsonFormatter, configure_logging, request_id_var

LIBRARY_LOGGERS = ("mcp", "botocore", "boto3", "s3transfer", "urllib3", "uvicorn", "httpx")


class _Capture(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


@pytest.fixture
def emit():
    """ロガー経由でレコードを作り、JsonFormatter で整形した辞書（と生の文字列）を返す。"""
    captures: dict[str, _Capture] = {}

    def _emit(level: int, msg: str, *args, name: str = "test.logfmt", extra=None, exc: bool = False):
        logger = logging.getLogger(name)
        if name not in captures:
            logger.setLevel(logging.DEBUG)
            logger.propagate = False
            captures[name] = _Capture()
            logger.addHandler(captures[name])
        cap = captures[name]
        before = len(cap.records)
        logger.log(level, msg, *args, extra=extra, exc_info=exc or None)
        text = JsonFormatter().format(cap.records[before])
        return json.loads(text), text

    yield _emit
    for name, cap in captures.items():
        logger = logging.getLogger(name)
        logger.removeHandler(cap)
        logger.propagate = True


@pytest.fixture
def restore_logging() -> Iterator[None]:
    root = logging.getLogger()
    saved_handlers = list(root.handlers)
    saved_level = root.level
    saved_lib = {n: logging.getLogger(n).level for n in LIBRARY_LOGGERS}
    yield
    root.handlers[:] = saved_handlers
    root.setLevel(saved_level)
    for n, lv in saved_lib.items():
        logging.getLogger(n).setLevel(lv)


def _make_record(**kwargs) -> logging.LogRecord:
    record = logging.LogRecord("x", logging.INFO, __file__, 1, "hello", None, None)
    for k, v in kwargs.items():
        setattr(record, k, v)
    return record


# --------------------------------------------------------------------------
# JsonFormatter / request_id_var
# --------------------------------------------------------------------------


def test_ut_log_001_1行1json_と必須項目():
    record = _make_record(created=1700000000.5)
    text = JsonFormatter().format(record)
    assert "\n" not in text
    data = json.loads(text)
    assert data["level"] == "INFO"
    assert data["message"] == "hello"
    assert data["request_id"] is None
    assert data["event"] == "hello"
    ts = datetime.fromisoformat(data["timestamp"])
    assert ts.utcoffset() == timedelta(0)
    assert ts == datetime(2023, 11, 14, 22, 13, 20, 500000, tzinfo=UTC)
    # UTC（末尾 Z）、小数部はミリ秒（3 桁）
    assert re.fullmatch(r"2023-11-14T22:13:20\.500Z", data["timestamp"])


def test_ut_log_002_request_id_の付与とリセット(emit):
    assert request_id_var.get() is None
    request_id = "550e8400-e29b-41d4-a716-446655440000"
    token = request_id_var.set(request_id)
    try:
        first, _ = emit(logging.INFO, "a", name="test.a")
        second, _ = emit(logging.INFO, "b", name="test.b")
        assert first["request_id"] == request_id
        assert second["request_id"] == request_id
    finally:
        request_id_var.reset(token)
    after, text = emit(logging.INFO, "c", name="test.c")
    assert after["request_id"] is None
    assert '"request_id": null' in text
    assert request_id_var.get() is None


def test_ut_log_003_event_と追加項目(emit):
    extra = {
        "event": "tool_call",
        "tool": "search_flights",
        "arguments": {
            "origin": "東京",
            "destination": "LHR",
            "include_stops": False,
            "carrier": None,
            "limit": 50,
        },
        "status": "ok",
        "result_count": 4,
        "duration_ms": 12,
        "slow": False,
    }
    data, _ = emit(logging.INFO, "tool call completed", extra=extra)
    assert data["event"] == "tool_call"
    assert data["message"] == "tool call completed"
    for key in ("tool", "arguments", "status", "result_count", "duration_ms", "slow"):
        assert data[key] == extra[key]
    assert data["arguments"]["carrier"] is None
    assert data["arguments"]["include_stops"] is False
    assert data["slow"] is False


@pytest.mark.parametrize(
    "message",
    ["検索 東京→ロンドン", "line1\nline2", 'quote " and \\ backslash', "tab\there", "\x00 null"],
)
def test_ut_log_004_日本語と特殊文字の出力(emit, message):
    data, text = emit(logging.INFO, "%s", message, extra={"arguments": {"origin": "東京"}})
    assert "\n" not in text
    assert data["message"] == message
    assert data["arguments"] == {"origin": "東京"}
    assert "東京" in text
    assert "\\u6771" not in text


@pytest.mark.parametrize(
    "key",
    [
        "authorization",
        "Authorization",
        "AUTHORIZATION",
        "api_key",
        "API_KEY",
        "mcp_api_key",
        "Mcp_Api_Key",
    ],
)
def test_ut_log_005_認証情報の項目は出力しない(emit, key):
    data, text = emit(logging.INFO, "m", extra={key: "Bearer secret-token", "tool": "x"})
    assert key not in data
    assert not any(k.lower() in {"authorization", "api_key", "mcp_api_key"} for k in data)
    assert "secret-token" not in text
    assert data["tool"] == "x"


def test_ut_log_005_すべての認証項目を同時に渡しても出力しない(emit):
    extra = {
        k: "Bearer secret-token"
        for k in (
            "authorization",
            "Authorization",
            "AUTHORIZATION",
            "api_key",
            "API_KEY",
            "mcp_api_key",
            "Mcp_Api_Key",
        )
    }
    extra["tool"] = "x"
    data, text = emit(logging.INFO, "m", extra=extra)
    assert "secret-token" not in text
    assert not any(k.lower() in {"authorization", "api_key", "mcp_api_key"} for k in data)
    assert data["tool"] == "x"


def test_ut_log_006_標準の項目を_extra_で上書きできない(emit):
    token = request_id_var.set("req-1")
    try:
        data, _ = emit(
            logging.WARNING,
            "m",
            extra={"level": "FAKE", "timestamp": "FAKE", "request_id": "FAKE", "event": "e1"},
        )
    finally:
        request_id_var.reset(token)
    assert data["level"] == "WARNING"
    assert data["request_id"] == "req-1"
    assert data["timestamp"] != "FAKE"
    datetime.fromisoformat(data["timestamp"])
    assert data["event"] == "e1"


def test_ut_log_007_json_にできない値(emit):
    class Custom:
        def __str__(self) -> str:
            return "custom"

    extra = {"d": date(2023, 1, 5), "p": Path("/x/y"), "s": {1}, "o": Custom()}
    data, _ = emit(logging.INFO, "m", extra=extra)
    assert data["d"] == "2023-01-05"
    assert data["p"] == "/x/y"
    assert data["o"] == "custom"
    assert isinstance(data["s"], str)


def test_ut_log_008_例外情報_stack_trace(emit):
    try:
        raise ValueError("boom")
    except ValueError:
        data, _ = emit(logging.ERROR, "failed", extra={"event": "tool_error"}, exc=True)
    assert data["level"] == "ERROR"
    assert data["event"] == "tool_error"
    assert "Traceback" in data["stack_trace"]
    assert "ValueError" in data["stack_trace"]
    assert "boom" in data["stack_trace"]

    data_no_exc, _ = emit(logging.ERROR, "failed")
    assert "stack_trace" not in data_no_exc


@pytest.mark.parametrize(
    ("level", "name"),
    [
        (logging.DEBUG, "DEBUG"),
        (logging.INFO, "INFO"),
        (logging.WARNING, "WARNING"),
        (logging.ERROR, "ERROR"),
        (logging.CRITICAL, "CRITICAL"),
    ],
)
def test_ut_log_009_ログレベル名(emit, level, name):
    data, _ = emit(level, "m")
    assert data["level"] == name


def test_ut_log_010_メッセージの書式引数(emit):
    data, _ = emit(logging.INFO, "loaded %d rows in %s", 15, "2s")
    assert data["message"] == "loaded 15 rows in 2s"
    assert data["event"] == "loaded 15 rows in 2s"


# --------------------------------------------------------------------------
# configure_logging
# --------------------------------------------------------------------------


def test_ut_log_020_json_形式で_stdout_に出力される(restore_logging, capsys):
    configure_logging("INFO")
    logging.getLogger("flight_time_mcp.test").info("hello", extra={"event": "startup"})
    captured = capsys.readouterr()
    lines = captured.out.splitlines()
    assert len(lines) == 1
    data = json.loads(lines[0])
    assert data["event"] == "startup"
    assert data["level"] == "INFO"
    assert data["message"] == "hello"
    assert captured.err == ""


def test_ut_log_021_ルートロガーの設定(restore_logging):
    root = logging.getLogger()
    root.addHandler(logging.NullHandler())
    for level_name, level in (("DEBUG", logging.DEBUG), ("WARNING", logging.WARNING)):
        configure_logging(level_name)
        assert len(root.handlers) == 1
        handler = root.handlers[0]
        assert isinstance(handler, logging.StreamHandler)
        assert handler.stream is sys.stdout
        assert isinstance(handler.formatter, JsonFormatter)
        assert root.level == level


def test_ut_log_022_レベルによる出力の抑制(restore_logging, capsys):
    configure_logging("WARNING")
    logger = logging.getLogger("flight_time_mcp.test")
    logger.info("i")
    logger.warning("w")
    logger.error("e")
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 2
    assert [json.loads(line)["message"] for line in lines] == ["w", "e"]


def test_ut_log_023_ライブラリのログは_warning_以上に絞る(restore_logging):
    configure_logging("DEBUG")
    for name in LIBRARY_LOGGERS:
        assert logging.getLogger(name).level == logging.WARNING
    assert logging.getLogger("flight_time_mcp").getEffectiveLevel() == logging.DEBUG
