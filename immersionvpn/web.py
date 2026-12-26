"""Fetch web pages over the computer's internet connection."""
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


# The address to ask from; nothing for the usual one. If only chosen apps use the VPN, what we
# ask while connected must still go through it.
source = ""


class _Handler(urllib.request.HTTPSHandler):
    def __init__(self, context: ssl.SSLContext):
        super().__init__(context=context)
        self._ours = context

    def https_open(self, request):
        return self.do_open(http.client.HTTPSConnection, request, context=self._ours,
                            source_address=(source, 0) if source else None)


@lru_cache(maxsize=1)
def _opener() -> urllib.request.OpenerDirector:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_default_certs()  # Includes any certificate added by antivirus software.
    context.load_verify_locations(certifi.where())
    return urllib.request.build_opener(_Handler(context))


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
