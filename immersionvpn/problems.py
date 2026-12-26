"""What happens when something goes wrong that nobody expected.

The user is told, and can open a filled-in report on the app's GitHub page. They see all of
it there before anything is sent. Addresses, names and logins are taken out first.
"""
from __future__ import annotations

import logging
import os
import platform
import re
import sys
import threading
import traceback
from collections.abc import Callable
from urllib.parse import urlencode

from . import __version__

log = logging.getLogger(__name__)

REPORTS = "https://github.com/SevenStop/immersion-vpn/issues/new"
_LONGEST = 5000  # GitHub refuses addresses of more than about 8,000 characters.

_HIDDEN = (
    (re.compile(r"-----BEGIN .*?(?:-----END [^-]*-----|$)", re.S), "(key)"),
    (re.compile(r"(?i)\b(pass\w*|user\w*|login|token|secret|key|psk)\b(\s*[=:]\s*|\s+)"
                r"(\"[^\"]*\"|'[^']*'|\S+)"), r"\1\2(hidden)"),
    (re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+"), "(e-mail)"),
    (re.compile(r"(?i)\b(https?://)[^\s\"'<>]+"), r"\1(address)"),
    (re.compile(r"\b\d{1,3}(\.\d{1,3}){3}\b"), "(address)"),
    (re.compile(r"(?i)(?<![\w:])(?=[0-9a-f:]*[0-9a-f]:[0-9a-f:]*:)[0-9a-f:]{6,39}(?![\w:])"),
     "(address)"),
    (re.compile(r"(?i)([a-z]:\\+users\\+|/home/|/Users/)[^\\/\"'\n]+"), r"\1(name)"),
    (re.compile(r"\b(?:[a-z0-9-]+\.)+(?:net|com|org|jp|kr|io|info|xyz|ru|de|fr|uk|me|tv|co)\b",
                re.I), "(site)"),
    (re.compile(r"\b[A-Za-z0-9+/]{40,}={0,2}"), "(data)"),
)
_TIME = re.compile(r"\d{4}-\d\d-\d\d[ T]\d\d:\d\d:\d\d(,\d+)?")


def clean(text: str) -> str:
    """Take out what could say who or where the user is, or let someone use their account."""
    times: list[str] = []

    def keep(found) -> str:
        times.append(found[0])
        return f"\0{len(times) - 1}\0"

    text = _TIME.sub(keep, text)  # Clock times look a little like addresses.
    for name in {os.environ.get("USERNAME", ""), os.environ.get("COMPUTERNAME", "")}:
        if len(name) > 2:
            text = re.sub(re.escape(name), "(name)", text, flags=re.I)
    for pattern, instead in _HIDDEN:
        text = pattern.sub(instead, text)
    return re.sub("\0(\\d+)\0", lambda found: times[int(found[1])], text)


def report_url(what: str = "", lines: list[str] = ()) -> str:
    """The page for a new report, filled in with the error and the end of the log."""
    what = clean(what).strip()
    title = what.splitlines()[-1][:100] if what else ""
    parts = ["**What did you do, and what happened?**\n\n\n",
             f"Version {__version__}, {platform.system()} {platform.release()} "
             f"({platform.version()})"]
    if what:
        parts.append(f"```\n{what[-2500:]}\n```")
    body = "\n\n".join(parts)
    recent: list[str] = []
    for line in reversed([clean(line)[:300] for line in lines]):
        if len(urlencode({"b": "\n".join([body, line, *recent])})) > _LONGEST:
            break
        recent.insert(0, line)
    if recent:
        body += "\n\nConnection log:\n```\n" + "\n".join(recent) + "\n```"
    return REPORTS + "?" + urlencode({"title": title, "body": body})


def watch(tell: Callable[[str], None]) -> None:
    """Call ``tell`` with the details of every unexpected error, in any thread. The same
    error is told only once, because some would come back many times a second."""
    told: set[str] = set()

    def note(kind, error, trace) -> None:
        if issubclass(kind, KeyboardInterrupt):
            return
        log.critical("Unexpected error", exc_info=(kind, error, trace))
        frames = traceback.extract_tb(trace)
        place = f"{kind.__name__} {frames[-1].filename}:{frames[-1].lineno}" if frames else str(kind)
        if place not in told:
            told.add(place)
            try:
                tell("".join(traceback.format_exception(kind, error, trace)))
            except Exception:
                log.exception("The error could not be shown")

    # Without this, PyQt ends the whole program on any unexpected error.
    sys.excepthook = note
    threading.excepthook = lambda args: note(args.exc_type, args.exc_value, args.exc_traceback)
