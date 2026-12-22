"""Find out which public address and country websites see."""
from __future__ import annotations

from dataclasses import dataclass

from . import web

HOST, PATH = "www.cloudflare.com", "/cdn-cgi/trace"


@dataclass(frozen=True)
class PublicAddress:
    ip: str
    country_code: str


def parse_trace(text: str) -> PublicAddress | None:
    fields = dict(line.split("=", 1) for line in text.splitlines() if "=" in line)
    return PublicAddress(fields["ip"], fields.get("loc", "")) if fields.get("ip") else None


def current_address(timeout: float = 8, attempts: int = 2) -> PublicAddress | None:
    for _ in range(attempts):
        try:
            page = web.get(f"https://{HOST}{PATH}", timeout=timeout)
        except web.WebError:
            continue
        if page.status == 200 and (address := parse_trace(page.text)):
            return address
    return None
