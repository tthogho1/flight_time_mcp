"""String normalization (detailed design 2-5). Shared by location matching and the master build (B-01)."""

import re
import unicodedata

_WHITESPACE = re.compile(r"\s+")


def normalize_text(value: str) -> str:
    """NFKC normalization -> unify whitespace -> strip -> casefold."""
    normalized = unicodedata.normalize("NFKC", value)
    normalized = _WHITESPACE.sub(" ", normalized)
    return normalized.strip().casefold()
