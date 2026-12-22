"""Block the internet outside the VPN, so nothing leaks if the connection drops.

It is one Windows Firewall rule. It blocks what leaves from the computer's own
addresses to the internet, except to the VPN server itself; traffic inside the
VPN leaves from the VPN's address, and the home network stays reachable. The
rule outlives this program on purpose: if the connection drops, that is the
point. It is removed when the user disconnects or closes the program, and at the
next start if the program ever crashed. Windows only, with administrator rights.
"""
from __future__ import annotations

import ipaddress
import logging
import socket
import subprocess
from collections.abc import Iterable

from .engine import _NO_WINDOW
from .i18n import N_

log = logging.getLogger(__name__)

RULE = "Immersion VPN - block traffic outside the VPN"
# Never blocked: the home network, multicast and broadcast, and this computer itself.
NEARBY = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16", "100.64.0.0/10",
          "224.0.0.0/4", "255.255.255.255/32", "127.0.0.0/8", "0.0.0.0/32")
GLOBAL_IPV6 = "2000::/3"  # Every public IPv6 address: blocked, as VPN Gate has no IPv6.
_PROBE = ("1.1.1.1", 443)  # Any public address will do.


class KillSwitchError(Exception):
    """The message is meant for the user."""


def everything_but(excluded: Iterable[str]) -> str:
    """All IPv4 addresses except these, as the ranges netsh accepts."""
    rest = [ipaddress.IPv4Network("0.0.0.0/0")]
    for text in excluded:
        cut = ipaddress.IPv4Network(text)
        rest = [piece for network in rest for piece in (
            network.address_exclude(cut) if cut.subnet_of(network) else
            () if network.subnet_of(cut) else (network,))]
    rest.sort()
    ranges: list[list[int]] = []
    for network in rest:
        first, last = int(network.network_address), int(network.broadcast_address)
        if ranges and ranges[-1][1] + 1 == first:
            ranges[-1][1] = last
        else:
            ranges.append([first, last])
    return ",".join(f"{ipaddress.IPv4Address(a)}-{ipaddress.IPv4Address(b)}" for a, b in ranges)


def local_address() -> str:
    """The address this computer sends from to the internet right now. No packet is sent."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.connect(_PROBE)
        return probe.getsockname()[0]


def _netsh(*words: str) -> subprocess.CompletedProcess:
    return subprocess.run(["netsh", "advfirewall", "firewall", *words], capture_output=True,
                          text=True, errors="replace", timeout=30, creationflags=_NO_WINDOW)


def exists() -> bool:
    try:
        return _netsh("show", "rule", f"name={RULE}").returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def remove() -> None:
    try:
        _netsh("delete", "rule", f"name={RULE}")
    except (OSError, subprocess.SubprocessError):
        log.exception("The kill switch could not be removed")


def block(servers: Iterable[str], tunnel: str = "") -> None:
    """Block everything but the VPN servers, and the VPN's own address ``tunnel`` if known.

    Called again for each new server or tunnel; the rule is replaced, never doubled.
    """
    servers = [str(ipaddress.IPv4Address(server)) for server in servers]
    local = everything_but([*([f"{tunnel}/32"] if tunnel else []), "127.0.0.0/8"])
    remote = everything_but([*NEARBY, *(f"{server}/32" for server in servers)])
    remove()
    rules = [[f"localip={local}", f"remoteip={remote}"], ["localip=any", f"remoteip={GLOBAL_IPV6}"],
             # Names looked up outside the VPN, even at the home router, which would pass them
             # on to the internet provider.
             *([f"localip={local}", "remoteip=any", f"protocol={kind}", "remoteport=53,853"]
               for kind in ("UDP", "TCP"))]
    for words in rules:
        done = _netsh("add", "rule", f"name={RULE}", "dir=out", "action=block", "enable=yes",
                      "profile=any", *words)
        if done.returncode:
            log.warning("netsh: %s", (done.stdout + done.stderr).strip())
            remove()
            raise KillSwitchError(N_("The kill switch could not be turned on."))


def leaks(home: str) -> bool:
    """Whether the internet can still be reached from the computer's own address."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.settimeout(3)
            probe.bind((home, 0))
            probe.connect(_PROBE)
            return True
    except OSError:
        return False
