"""Translations. English text is the key, so a missing one still reads well.

Each language is a file in the folder "languages", with the app's texts and the
names of countries.
"""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

from .storage import LANGUAGES

FOLDER = Path(__file__).resolve().parent / "languages"
_language = "en"


@lru_cache(maxsize=None)
def load(language: str) -> dict[str, dict[str, str]]:
    return json.loads((FOLDER / f"{language}.json").read_text(encoding="utf-8"))


def system_language() -> str:
    """The closest language we have to the computer's own."""
    from PyQt6.QtCore import QLocale  # Not needed by the helper, which shows nothing.

    for wanted in QLocale.system().uiLanguages():  # The best comes first, such as "zh-Hant-TW".
        parts = wanted.replace("_", "-").split("-")
        if parts[0] == "zh":
            return "zh_TW" if {"Hant", "TW", "HK", "MO"} & set(parts) else "zh_CN"
        if parts[0] in LANGUAGES:
            return parts[0]
    return "en"


def set_language(choice: str) -> None:
    """``choice`` is one of LANGUAGES, where "" follows the computer."""
    global _language
    _language = choice or system_language()


def language() -> str:
    return _language


def N_(text: str) -> str:
    """Marks text that is translated later, when it is shown."""
    return text


def tr(text: str, **values) -> str:
    text = load(_language)["texts"].get(text, text)
    return text.format(**values) if values else text
