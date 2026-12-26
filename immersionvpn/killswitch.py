"""Block the internet outside the VPN, so nothing leaks if the connection drops.

It is one Windows Firewall rule. It blocks what leaves from the computer's own
addresses to the internet, except to the VPN server itself; traffic inside the
VPN leaves from the VPN's address, and the home network stays reachable. The
rule outlives this program on purpose: if the connection drops, that is the
point. It is removed when the user disconnects or closes the program, at the next
start if the program ever crashed, and by Windows itself when the computer starts.
While chosen apps go around the VPN, most of it is a wall instead; see layers.py.

On Linux and Mac it is the system's own packet filter, with the same rules; see unix.py.
Needs administrator rights.
"""
from __future__ import annotations

import ipaddress
import logging
import socket
import subprocess
from collections.abc import Iterable
from xml.sax.saxutils import escape

from . import layers, system, unix
from .engine import _NO_WINDOW
from .i18n import N_

log = logging.getLogger(__name__)

RULE = "Immersion VPN - block traffic outside the VPN"
# Two names, so that a new rule is in place before the one it replaces is removed.
RULES = (RULE, RULE + " (2)")
# Never blocked: the home network, multicast and broadcast, and this computer itself.
NEARBY = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16", "100.64.0.0/10",
          "224.0.0.0/4", "255.255.255.255/32", "127.0.0.0/8", "0.0.0.0/32")
GLOBAL_IPV6 = "2000::/3"  # Every public IPv6 address: blocked, as VPN Gate has no IPv6.
_PROBE = ("1.1.1.1", 443)  # Any public address will do.


NOT_ON = N_("The kill switch could not be turned on.")
STILL_BLOCKED = N_("The internet could not be unblocked. Try again and choose Yes when Windows asks, "
                   "or restart the computer.") if system.WINDOWS else N_(
    "The internet could not be unblocked. Try again, or restart the computer.")


class KillSwitchError(system.Told):
    pass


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


def address_toward(server: str) -> str:
    """The address this computer sends from to ``server`` right now. No packet is sent."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.connect((server, 443))
        return probe.getsockname()[0]


def local_address() -> str:
    return address_toward(_PROBE[0])


def _run(program: str, *words: str) -> subprocess.CompletedProcess:
    return subprocess.run([system.windows_program(program), *words], capture_output=True,
                          text=True, errors="replace", timeout=30, creationflags=_NO_WINDOW)


def _netsh(*words: str) -> subprocess.CompletedProcess:
    return _run("netsh.exe", "advfirewall", "firewall", *words)


# Firewall rules outlive a restart, when nobody remembers why there is no internet. So
# while the rule exists, Windows also has a task to remove it when the computer starts.
TASK = "Immersion VPN - unblock after a restart"
_TASK = """\
<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <Triggers><BootTrigger><Enabled>true</Enabled></BootTrigger></Triggers>
  <Principals><Principal id="Author"><UserId>S-1-5-18</UserId></Principal></Principals>
  <Settings>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>true</StartWhenAvailable>
    <ExecutionTimeLimit>PT5M</ExecutionTimeLimit>
  </Settings>
  <Actions Context="Author">{commands}</Actions>
</Task>
"""
_COMMAND = """<Exec>
    <Command>{netsh}</Command>
    <Arguments>advfirewall firewall delete rule name="{rule}"</Arguments>
  </Exec>"""


def _unblock_after_restart() -> None:
    folder = system.admin_only_folder()
    path = folder / "task.xml"
    try:
        netsh = escape(system.windows_program("netsh.exe"))
        path.write_text(_TASK.format(commands="".join(
            _COMMAND.format(netsh=netsh, rule=escape(rule)) for rule in RULES)), encoding="utf-16")
        done = _run("schtasks.exe", "/create", "/f", "/tn", TASK, "/xml", str(path))
        if done.returncode:
            log.warning("schtasks: %s", (done.stdout + done.stderr).strip())
    finally:
        path.unlink(missing_ok=True)
        folder.rmdir()


def exists(rules: Iterable[str] = RULES) -> bool:
    if not system.WINDOWS:
        return unix.MARK.exists()
    try:
        return any(_netsh("show", "rule", f"name={rule}").returncode == 0 for rule in rules)
    except (OSError, subprocess.SubprocessError):
        return False


def _build(*wall) -> None:
    with layers.Layers() as places:
        if wall:
            places.add()
        places.build(*wall)
        places.remove()  # Unless they are in use.


def remove() -> None:
    if not system.WINDOWS:
        try:
            unix.unblock()
        except (OSError, subprocess.SubprocessError):
            log.exception("The kill switch could not be removed")
        return
    try:
        _build()
    except OSError:
        log.exception("The wall could not be removed")
    try:
        for rule in RULES:
            _netsh("delete", "rule", f"name={rule}")
        _run("schtasks.exe", "/delete", "/f", "/tn", TASK)
    except (OSError, subprocess.SubprocessError):
        log.exception("The kill switch could not be removed")


def block(servers: Iterable[str], tunnel: str = "", programs: Iterable[str] = (),
          around: bool = False) -> None:
    """Block everything but the VPN servers, and the VPN's own address ``tunnel`` if known.

    With ``programs``, only those are kept from going around the VPN; everything else is left
    alone. With ``around``, what the driver sends around the VPN may leave. Called again for
    each new server or tunnel. The old rule goes only once the new one is in place, so nothing
    gets out in between.
    """
    servers = [str(ipaddress.IPv4Address(server)) for server in servers]
    if not system.WINDOWS:
        try:
            unix.block(servers, tunnel, NEARBY, GLOBAL_IPV6)
        except (OSError, subprocess.SubprocessError) as error:
            log.warning("The kill switch: %r", error)
            remove()
            raise KillSwitchError(NOT_ON) from error
        return
    local = everything_but([*([f"{tunnel}/32"] if tunnel else []), "127.0.0.0/8"])
    remote = everything_but([*NEARBY, *(f"{server}/32" for server in servers)])
    old, new = RULES if exists(RULES[:1]) else reversed(RULES)
    _netsh("delete", "rule", f"name={new}")  # In case an earlier change was cut short.
    rules = [[f"localip={local}", f"remoteip={remote}"], ["localip=any", f"remoteip={GLOBAL_IPV6}"]]
    if around:
        del rules[0]  # What is left also shows, without rights, that there is a wall.
        try:
            _build(layers.wall(servers, tunnel, NEARBY))
        except OSError as error:
            log.warning("The wall: %r", error)
            remove()
            raise KillSwitchError(NOT_ON) from error
    elif programs := list(programs):
        rules = [[*words, f"program={program}"] for program in programs for words in rules]
    else:
        # Names looked up outside the VPN, even at the home router, which would pass them
        # on to the internet provider.
        rules += [[f"localip={local}", "remoteip=any", f"protocol={kind}", "remoteport=53,853"]
                  for kind in ("UDP", "TCP")]
    for words in rules:
        done = _netsh("add", "rule", f"name={new}", "dir=out", "action=block", "enable=yes",
                      "profile=any", *words)
        if done.returncode:
            log.warning("netsh: %s", (done.stdout + done.stderr).strip())
            remove()
            raise KillSwitchError(NOT_ON)
    _netsh("delete", "rule", f"name={old}")
    if not around:
        try:
            _build()
        except OSError as error:
            log.warning("An old wall stays: %r", error)
    try:
        _unblock_after_restart()
    except (OSError, subprocess.SubprocessError) as error:
        log.warning("The rule would stay after a restart: %r", error)


def leaks(home: str) -> bool:
    """Whether the internet can still be reached from the computer's own address."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.settimeout(3)
            if system.WINDOWS:
                probe.bind((home, 0))
            else:
                unix.bind_to(probe, home)
            probe.connect(_PROBE)
            return True
    except OSError:
        return False
