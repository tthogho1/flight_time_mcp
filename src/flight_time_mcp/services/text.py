"""文字列の正規化（詳細設計 2-5）。地点の照合と地点マスタ作成（B-01）で共通に使う。"""

import re
import unicodedata

_WHITESPACE = re.compile(r"\s+")


def normalize_text(value: str) -> str:
    """NFKC 正規化 → 空白の統一 → 前後の空白除去 → casefold。"""
    normalized = unicodedata.normalize("NFKC", value)
    normalized = _WHITESPACE.sub(" ", normalized)
    return normalized.strip().casefold()
