"""Find out what Netflix offers at an internet address, and in which country.

This is unofficial. To an address it believes is a VPN, Netflix shows only its
own productions. Its public title pages say so, and they also name the country
the visitor is in, so no account is needed. It does not prove that a video will
play.

The pages are large, but both answers are near the start, so reading stops as
soon as they have been seen.
"""
from __future__ import annotations

import asyncio
import html
import re
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit

from . import web
from .tunnel import Tunnel, TunnelError

FULL, ORIGINALS, BLOCKED, ERROR = "full", "originals", "blocked", "error"

HOST = "www.netflix.com"
ORIGINAL_TITLE = 80018499  # A Netflix test clip, available everywhere.
LICENSED_TITLES = (70143836, 81280792)  # Breaking Bad; LEGO Ninjago

BROWSER = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept-Language": "en",
}
# The notice comes before the main picture ("hero") on a page that has both.
_UNAVAILABLE, _SHOWN = b'data-uia="locally-unavailable"', b'data-uia="hero"'


@dataclass(frozen=True)
class NetflixResult:
    status: str
    region: str = ""
    clip: str = ""  # A trailer on Netflix's own video servers, for a speed test.


@dataclass(frozen=True)
class TitlePage:
    available: bool | None  # None means the page did not say.
    region: str = ""
    clip: str = ""


def _enough(body: bytearray) -> bool:
    return _SHOWN in body or _UNAVAILABLE in body


def read_page(status: int, path: str, body: bytes) -> TitlePage:
    region = re.match(r"/([a-z]{2})(?:-[a-z]{2,4})?/title/", path)
    if not region:
        # Only visitors in the United States stay at an address with no country.
        region = re.search(r'<html[^>]*\blang="[a-z]{2,3}-([A-Z]{2})"',
                           body[:2000].decode("utf-8", "replace"))
    country = region[1].upper() if region else ""
    if status in (403, 404, 451):
        return TitlePage(False, country)
    if status != 200 or not (_SHOWN in body or _UNAVAILABLE in body):
        return TitlePage(None, country)  # A fault or rate limit proves nothing.
    if _UNAVAILABLE in body:
        return TitlePage(False, country)
    clip = re.search(rb'property="og:video" content="(https://[^"]+)"', body)
    return TitlePage(True, country, html.unescape(clip[1].decode("ascii", "ignore")) if clip else "")


def _conclude(licensed: list[bool | None], original: bool | None, region: str) -> NetflixResult:
    if True in licensed:
        return NetflixResult(FULL, region)
    if None in licensed or original is None:
        return NetflixResult(ERROR, region)
    return NetflixResult(ORIGINALS if original else BLOCKED, region)


def check() -> NetflixResult:
    """Check the computer's current internet connection."""
    seen: list[bool | None] = []
    region = ""
    for title in (*LICENSED_TITLES, ORIGINAL_TITLE):
        try:
            page = web.get(f"https://{HOST}/title/{title}", BROWSER, enough=_enough)
        except web.WebError:
            return NetflixResult(ERROR, region)
        found = read_page(page.status, urlsplit(page.url).path, page.body)
        region = region or found.region
        if found.available and title != ORIGINAL_TITLE:
            return NetflixResult(FULL, region)
        seen.append(found.available)
    return _conclude(seen[:-1], seen[-1], region)


async def _open_title(
    tunnel: Tunnel, title: int, country: str = "",
) -> TitlePage:
    path, connection = f"/{country}/title/{title}" if country else f"/title/{title}", None
    try:
        for _ in range(5):
            if connection is None:
                connection = await tunnel.open(HOST)
            response = await connection.get(path, BROWSER, _enough)
            if response.status not in (301, 302, 303, 307, 308):
                return read_page(response.status, path, response.body)
            target = urlsplit(urljoin(f"https://{HOST}{path}", response.headers.get("location", "")))
            if target.hostname != HOST:
                return TitlePage(None)
            path = target.path
            if not connection.reusable:
                connection.close()
                connection = None
        return TitlePage(None)
    finally:
        if connection:
            connection.close()


async def _visitor_country(tunnel: Tunnel) -> str:
    """Where Netflix sends a visitor who does not say which country they want."""
    connection = await tunnel.open(HOST)
    try:
        path = f"/title/{LICENSED_TITLES[0]}"
        response = await connection.get(path, BROWSER, lambda body: len(body) > 500)
        target = urlsplit(urljoin(f"https://{HOST}{path}", response.headers.get("location", "")))
        return read_page(response.status, target.path, response.body).region
    finally:
        connection.close()


async def check_through(tunnel: Tunnel, expected_country: str = "") -> NetflixResult:
    """Check the internet address of a server we are logged in to."""
    async def look(title: int, country: str = "") -> TitlePage:
        page = TitlePage(None)
        for _ in range(2):
            try:
                page = await _open_title(tunnel, title, country)
                if page.available is not None:
                    break
            except TunnelError:
                pass
        return page

    async def visitor_country() -> str:
        try:
            return await _visitor_country(tunnel)
        except TunnelError:
            return ""

    # Ask two things at once instead of following a redirect: which country
    # Netflix sees, and whether that country's page offers the title. There is
    # no such redirect in the United States.
    country = expected_country.lower() if expected_country.isalpha() else ""
    if country == "us":
        country = ""
    region = ""
    if country:
        region, first = await asyncio.gather(
            visitor_country(), look(LICENSED_TITLES[0], country))
    if not country or region.lower() != country:
        country = ""
        first = await look(LICENSED_TITLES[0])
        region = first.region
    if first.available:
        return NetflixResult(FULL, region, first.clip)
    others = await asyncio.gather(
        *(look(title, country) for title in (*LICENSED_TITLES[1:], ORIGINAL_TITLE)))
    region = region or next((page.region for page in others if page.region), "")
    result = _conclude(
        [first.available, *(page.available for page in others[:-1])], others[-1].available, region)
    return NetflixResult(result.status, region, next((p.clip for p in others if p.clip), ""))
