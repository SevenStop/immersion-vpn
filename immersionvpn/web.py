"""Fetch web pages over the computer's normal internet connection."""
from __future__ import annotations

import http.client
import ssl
import urllib.error
import urllib.request
import zlib
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache

import certifi


class WebError(OSError):
    """The page could not be fetched."""


@dataclass(frozen=True)
class Page:
    status: int
    url: str  # After any redirects.
    body: bytes

    @property
    def text(self) -> str:
        return self.body.decode("utf-8", "replace")


@lru_cache(maxsize=1)
def _opener() -> urllib.request.OpenerDirector:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_default_certs()  # Includes any certificate added by antivirus software.
    context.load_verify_locations(certifi.where())
    return urllib.request.build_opener(urllib.request.HTTPSHandler(context=context))


def get(
    url: str, headers: dict[str, str] | None = None, timeout: float = 15,
    enough: Callable[[bytearray], object] | None = None, limit: int = 50_000_000,
    data: bytes | None = None,
) -> Page:
    """Fetch a page, or send ``data`` if there is any. Reading stops early
    once ``enough(body)`` is true.
    """
    request = urllib.request.Request(
        url, data, headers={"User-Agent": "ImmersionVPN", "Accept-Encoding": "gzip", **(headers or {})})
    try:
        try:
            response = _opener().open(request, timeout=timeout)
        except urllib.error.HTTPError as error:
            response = error  # Still a page, with a status the caller may want.
        with response:
            unzip = (zlib.decompressobj(31)
                     if response.headers.get("Content-Encoding") == "gzip" else None)
            body = bytearray()
            while data := response.read1(65536):
                body += unzip.decompress(data) if unzip else data
                if (enough and enough(body)) or len(body) > limit:
                    break
            return Page(response.status, response.url, bytes(body))
    except (OSError, http.client.HTTPException, zlib.error) as error:
        raise WebError(str(error)) from error
