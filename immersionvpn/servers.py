"""Download and parse the public VPN Gate server list."""
from __future__ import annotations

import base64
import binascii
import csv
from dataclasses import dataclass

from . import web
from .config import ConfigError, ServerConfig, parse_config

FEED_URL = "https://www.vpngate.net/api/iphone/"


class FeedError(Exception):
    """The server list could not be downloaded or understood."""


@dataclass(frozen=True)
class Server:
    hostname: str
    ip: str
    country: str
    country_code: str
    score: int
    speed_bps: int
    sessions: int
    uptime_ms: int
    total_users: int
    log_policy: str
    operator: str
    message: str
    config: ServerConfig
    source: str = "vpngate"  # See sources.py.

    @property
    def key(self) -> str:
        """Identifies a server in saved test results."""
        return f"{self.hostname}|{self.ip}"

    @property
    def speed_mbps(self) -> float:
        return self.speed_bps / 1_000_000


def _number(text: str | None) -> int:
    # The feed writes "-" when it has no measurement.
    try:
        return max(0, int(text or 0))
    except ValueError:
        return 0


def parse_feed(text: str) -> list[Server]:
    lines = [line.strip() for line in text.splitlines()]
    try:
        header_at = next(i for i, line in enumerate(lines) if line.startswith("#HostName"))
    except StopIteration:
        raise FeedError("The server list was not in the expected format.") from None

    headers = lines[header_at][1:].split(",")
    rows = (line for line in lines[header_at + 1:] if line and line[0] not in "*#")
    servers: dict[str, Server] = {}
    for row in csv.reader(rows):
        if len(row) != len(headers):
            continue
        data = dict(zip(headers, row))
        try:
            raw = base64.b64decode(data["OpenVPN_ConfigData_Base64"], validate=True)
            config = parse_config(raw.decode("utf-8", errors="replace"))
        except (KeyError, binascii.Error, ValueError, ConfigError):
            continue  # One unusable entry should not hide the others.
        server = Server(
            hostname=data.get("HostName", ""),
            ip=data.get("IP", ""),
            country=data.get("CountryLong", "") or "Unknown",
            country_code=data.get("CountryShort", ""),
            score=_number(data.get("Score")),
            speed_bps=_number(data.get("Speed")),
            sessions=_number(data.get("NumVpnSessions")),
            uptime_ms=_number(data.get("Uptime")),
            total_users=_number(data.get("TotalUsers")),
            log_policy=data.get("LogType", ""),
            operator=data.get("Operator", ""),
            message=data.get("Message", ""),
            config=config,
        )
        servers[server.key] = server
    if not servers:
        raise FeedError("The server list did not contain any usable servers.")
    return list(servers.values())


def download_feed(url: str = FEED_URL, timeout: float = 20, attempts: int = 2) -> str:
    for _ in range(attempts):  # VPN Gate's website is often slow to answer.
        try:
            page = web.get(url, timeout=timeout)
        except web.WebError:
            continue
        # A hotel's login page, for example, must not replace the remembered list.
        if page.status == 200 and "#HostName" in page.text:
            return page.text
    raise FeedError("Could not reach VPN Gate. Check your internet connection.")


def split_feed(text: str) -> tuple[str, dict[str, str]]:
    """The header line, and each server's line by its key, without parsing further."""
    header, rows = "", {}
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("#HostName"):
            header = line
        elif header and line and line[0] not in "*#":
            rows["|".join(line.split(",", 2)[:2])] = line
    return header, rows
