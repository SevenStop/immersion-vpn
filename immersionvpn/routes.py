"""Removing routes that an OpenVPN for Windows left behind when it ended abruptly.

It leaves them on its network adapter, where they stay until the computer restarts. Once the
adapter is used again, Windows tries them too, although nobody answers there any more: the
connection is slow at first, and apps chosen to use the VPN may get none at all.
"""
from __future__ import annotations

import ctypes
import ipaddress
import logging
from typing import Iterable, NamedTuple

log = logging.getLogger(__name__)

# What OpenVPN adds for our profiles; see config.build_config.
_OURS = {"0.0.0.0/0", "0.0.0.0/1", "128.0.0.0/1", "::/3", "2000::/4", "3000::/4", "fc00::/7"}
_ADAPTERS = ("TAP-Windows Adapter", "OpenVPN Data Channel Offload")
_BY_ADMINISTRATOR = 3  # MIB_IPPROTO_NETMGMT: added by a program, not by Windows itself.
_UP = 1

# Sizes and places in MIB_IPFORWARD_ROW2 and MIB_IF_ROW2. A table begins with their number.
_ROUTE, _ADAPTER, _FIRST = 104, 1352, 8


class Route(NamedTuple):
    adapter: int
    target: str
    gateway: str
    protocol: int
    raw: bytes = b""


def _number(data: bytes, at: int) -> int:
    return int.from_bytes(data[at:at + 4], "little")


def _address(data: bytes) -> str:
    """From a SOCKADDR_INET."""
    family = int.from_bytes(data[:2], "little")
    return str(ipaddress.ip_address(data[4:8] if family == 2 else data[8:24]))


def _parse(row: bytes) -> Route:
    return Route(_number(row, 8), f"{_address(row[12:40])}/{row[40]}", _address(row[44:72]),
                 _number(row, 88), row)


def old(routes: Iterable[Route], idle: set[int], host: str = "") -> list[Route]:
    """Those of ours on adapters no VPN is using now, and an old way to the server itself."""
    return [route for route in routes if route.protocol == _BY_ADMINISTRATOR
            and not ipaddress.ip_address(route.gateway).is_unspecified
            and (route.target in _OURS and route.adapter in idle or route.target == f"{host}/32")]


def _rows(name: str, size: int, *options: int) -> list[bytes]:
    api, table = ctypes.WinDLL("iphlpapi"), ctypes.c_void_p()
    if error := getattr(api, name)(*options, ctypes.byref(table)):
        raise ctypes.WinError(error)
    try:
        count = ctypes.c_uint32.from_address(table.value).value
        data = ctypes.string_at(table.value + _FIRST, count * size)
    finally:
        api.FreeMibTable(table)
    return [data[at:at + size] for at in range(0, len(data), size)]


def current() -> list[Route]:
    return [_parse(row) for row in _rows("GetIpForwardTable2", _ROUTE, 0)]


def idle_adapters() -> set[int]:
    """OpenVPN's adapters without a connection."""
    return {_number(row, 8) for row in _rows("GetIfTable2", _ADAPTER)
            if row[542:1056].decode("utf-16-le", "replace").startswith(_ADAPTERS)
            and _number(row, 1156) != _UP}


def clean(host: str = "") -> None:
    """Before connecting to this server. Never stops a connection from being tried."""
    try:
        found = old(current(), idle_adapters(), host)
        api = ctypes.WinDLL("iphlpapi")
        failed = [error for route in found if (error := api.DeleteIpForwardEntry2(route.raw))]
        if found:
            log.info("Old routes: %s found, %s not removed %s", len(found), len(failed), failed[:1])
    except (OSError, ValueError):
        log.warning("Old routes could not be removed", exc_info=True)
