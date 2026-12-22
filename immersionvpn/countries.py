"""Country names by two-letter code."""
from __future__ import annotations

from . import i18n


def name(code: str, fallback: str = "") -> str:
    for language in (i18n.language(), "en"):
        if found := i18n.load(language)["countries"].get(code.upper()):
            return found
    return fallback or code
