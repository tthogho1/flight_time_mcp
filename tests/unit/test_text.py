"""単体テスト: normalize_text（docs/tests/unit/text-and-mapping.md 3-1）。"""

import pytest

from flight_time_mcp.services.text import normalize_text


@pytest.mark.parametrize(
    ("value", "expected"),
    [("Tokyo", "tokyo"), ("TOKYO", "tokyo"), ("tOkYo", "tokyo"), ("HND", "hnd")],
)
def test_ut_text_001_英字の小文字化(value, expected):
    assert normalize_text(value) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("ＴＯＫＹＯ", "tokyo"),
        ("ＨＥＬＬＯ１２３", "hello123"),
        ("ﾄｳｷｮｳ", "トウキョウ"),
        ("ｶﾞﾄｳｨｯｸ", "ガトウィック"),
        ("ＪＦＫ", "jfk"),
    ],
)
def test_ut_text_002_全角半角の統一(value, expected):
    assert normalize_text(value) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("New  York", "new york"),
        ("New   York", "new york"),
        ("New\tYork", "new york"),
        ("New\nYork", "new york"),
        ("東京　　都", "東京 都"),
        ("a \t\n　b", "a b"),
    ],
)
def test_ut_text_003_連続空白を半角1つにする(value, expected):
    assert normalize_text(value) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [("  Tokyo", "tokyo"), ("Tokyo  ", "tokyo"), ("　東京　", "東京"), ("  New York  ", "new york")],
)
def test_ut_text_004_前後の空白の除去(value, expected):
    assert normalize_text(value) == expected


@pytest.mark.parametrize("value", ["", " ", "　", " \t\n　 "])
def test_ut_text_005_空文字と空白のみは空文字(value):
    assert normalize_text(value) == ""


@pytest.mark.parametrize("value", ["東京", "羽田空港", "ロンドン", "ニューヨーク", "ヒースロー"])
def test_ut_text_006_日本語は保持される(value):
    assert normalize_text(value) == value


def test_ut_text_007_casefold固有の変換():
    assert normalize_text("Straße") == "strasse"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("<b>Tokyo</b>", "<b>tokyo</b>"),
        ("Tokyo'; DROP TABLE airports; --", "tokyo'; drop table airports; --"),
        ("100%_match", "100%_match"),
        ("✈ Tokyo", "✈ tokyo"),
    ],
)
def test_ut_text_008_特殊文字は除去も解釈もされない(value, expected):
    assert normalize_text(value) == expected


@pytest.mark.parametrize("value", ["Tokyo", "ＮＥＷ　　ＹＯＲＫ", "ﾄｳｷｮｳ", "  羽田  空港 ", "Straße"])
def test_ut_text_009_冪等性(value):
    once = normalize_text(value)
    assert normalize_text(once) == once


@pytest.mark.parametrize("length", [100, 10000])
def test_ut_text_010_長い文字列(length):
    assert normalize_text("A" * length) == "a" * length


@pytest.mark.parametrize("value", [None, 123])
def test_ut_text_011_文字列以外はTypeError(value):
    with pytest.raises(TypeError):
        normalize_text(value)  # type: ignore[arg-type]
