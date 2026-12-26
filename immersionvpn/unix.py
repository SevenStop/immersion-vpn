"""What Linux and Mac do in their own way, for the parts of the app that have the rights.

Everything here that changes the system is gone by itself after a restart. The programs used
are the system's own, always by their full path.

=================  ==============================  =====================================
                   Linux                           Mac
=================  ==============================  =====================================
asking for rights  polkit (pkexec)                 the system's password window (osascript)
looking up names   systemd-resolved, or a file     the system's own settings (scutil)
                   laid over /etc/resolv.conf
kill switch        a table of nftables             an anchor of pf
=================  ==============================  =====================================
"""
from __future__ import annotations

import logging
import os
import re
import shlex
import socket
import struct
import subprocess
import tempfile
import time
from collections.abc import Callable, Iterable
from multiprocessing.connection import Connection
from pathlib import Path

from . import system

log = logging.getLogger(__name__)

_PLACES = ("/usr/sbin", "/usr/bin", "/sbin", "/bin")
# In a place that only root can change, that anybody can read, and that a restart empties.
MARK = Path("/var/run/immersionvpn.blocked" if system.MAC else "/run/immersionvpn.blocked")
_NAMES = Path("/run/immersionvpn.resolv.conf")
TABLE = "immersionvpn"
ANCHOR = "com.apple/immersionvpn"  # The system's own rules include everything below com.apple.


def find(name: str) -> str | None:
    """One of the system's own programs, never one that a user has put somewhere."""
    return next((path for place in _PLACES if os.access(path := f"{place}/{name}", os.X_OK)), None)


def run(name: str, *words: str, given: str = "") -> subprocess.CompletedProcess:
    program = find(name)
    if not program:
        raise FileNotFoundError(f"{name} is not installed")
    return subprocess.run([program, *words], input=given, capture_output=True, text=True,
                          errors="replace", timeout=30)


def _must(name: str, *words: str, given: str = "") -> str:
    done = run(name, *words, given=given)
    if done.returncode:
        raise OSError(f"{name}: {(done.stderr or done.stdout).strip()[:300]}")
    return done.stdout


# -- the network ------------------------------------------------------------

def interface_of(address: str) -> str:
    """The network adapter that has this address, or nothing."""
    if system.MAC:
        name = ""
        for line in run("ifconfig").stdout.splitlines():
            if line[:1].strip():
                name = line.split(":")[0]
            elif line.split()[:2] == ["inet", address]:
                return name
        return ""
    for line in run("ip", "-o", "-4", "addr", "show").stdout.splitlines():
        words = line.split()  # 2: eth0 inet 192.168.1.5/24 ... or, for a tunnel, "a peer b/32".
        if len(words) > 3 and words[3].split("/")[0] == address:
            return words[1]
    return ""


def bind_to(probe: socket.socket, address: str) -> None:
    """Let a socket use only the adapter with this address, whatever the routes say."""
    probe.bind((address, 0))
    name = interface_of(address)
    if name and system.MAC:
        ip_bound_if = 25
        probe.setsockopt(socket.IPPROTO_IP, ip_bound_if, socket.if_nametoindex(name))
    elif name:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, name.encode())


def has_ipv6() -> bool:
    """Whether adapters can be given an IPv6 address. Some people turn it off."""
    if system.MAC:
        return True
    try:
        return Path("/proc/sys/net/ipv6/conf/default/disable_ipv6").read_text().strip() == "0"
    except OSError:
        return False


# -- looking up names -------------------------------------------------------

_BACKUP = "State:/Network/Service/ImmersionVPN/DnsBackup"


def _primary() -> str:
    """Where the Mac keeps the name servers of the connection in use."""
    shown = run("scutil", given="show State:/Network/Global/IPv4\n").stdout
    found = re.search(r"PrimaryService : ([0-9A-Fa-f-]+)", shown)
    return f"Setup:/Network/Service/{found[1]}/DNS" if found else ""


def _has_names(tunnel: str) -> bool:
    """Whether systemd-resolved still has what we set: "Link 5 (tun0): 8.8.8.8"."""
    return all(re.search(r"\): *\S", run("resolvectl", what, tunnel).stdout)
               for what in ("dns", "domain"))


def set_dns(servers: Iterable[str], tunnel: str) -> None:
    """Look names up inside the VPN. ``tunnel`` is our address there. Raises OSError."""
    servers = list(servers)
    if system.MAC:
        unset_dns()
        key = _primary()
        if not key:
            raise OSError("the Mac's connection is unknown")
        # What was there is kept, and where it belongs, so that anybody can put it back.
        _must("scutil", given=f"d.init\nget {key}\nd.add ImmersionVPN {key}\nset {_BACKUP}\n"
                              f"d.init\nd.add ServerAddresses * {' '.join(servers)}\nset {key}\n")
        return
    if "resolve" in os.path.realpath("/etc/resolv.conf") and find("resolvectl"):
        name = interface_of(tunnel)
        if not name:
            raise OSError("the VPN's adapter is unknown")
        # When the system has finished registering the new adapter, it may empty these settings
        # again without a word (Ubuntu 22.04). They count once they have stayed for a while.
        until = time.monotonic() + 15
        stayed = 0
        while stayed < 10:
            if time.monotonic() > until:
                raise OSError("the system does not keep the VPN's name servers")
            if stayed and _has_names(name):
                stayed += 1
            else:
                _must("resolvectl", "dns", name, *servers)
                _must("resolvectl", "domain", name, "~.")  # Every name, not only some.
                run("resolvectl", "default-route", name, "yes")
                stayed = 1
            time.sleep(0.1)
        run("resolvectl", "flush-caches")
        return
    unset_dns()
    # Laid over the file, not written into it: a restart, or taking it away, brings it back.
    _NAMES.write_text("# Immersion VPN, while connected\n"
                      + "".join(f"nameserver {server}\n" for server in servers))
    _NAMES.chmod(0o644)
    _must("mount", "--bind", str(_NAMES), os.path.realpath("/etc/resolv.conf"))


def unset_dns() -> None:
    """Also after a crash. With systemd-resolved it ends together with the VPN's adapter."""
    if system.MAC:
        shown = run("scutil", given=f"show {_BACKUP}\n").stdout
        if found := re.search(r"ImmersionVPN : (Setup:\S+)", shown):
            nothing = "ServerAddresses" not in shown and "SearchDomains" not in shown \
                and "DomainName" not in shown
            back = f"remove {found[1]}\n" if nothing else \
                f"d.init\nget {_BACKUP}\nd.remove ImmersionVPN\nset {found[1]}\n"
            run("scutil", given=f"{back}remove {_BACKUP}\n")
        return
    if _NAMES.exists():
        run("umount", os.path.realpath("/etc/resolv.conf"))
        _NAMES.unlink(missing_ok=True)


# -- the kill switch --------------------------------------------------------

def _set(items: Iterable[str], between: str = ", ") -> str:
    return "{ " + between.join(items) + " }"


def nft_rules(servers: list[str], adapter: str, nearby: Iterable[str], ipv6: str) -> str:
    """Replaces any earlier table in one step, so nothing gets out in between."""
    vpn = f'    oifname "{adapter}" accept\n' if adapter else ""
    return f"""\
table inet {TABLE} {{}}
delete table inet {TABLE}
table inet {TABLE} {{
  chain out {{
    type filter hook output priority 0; policy accept;
    oifname "lo" accept
    jump wall
  }}
  chain through {{
    type filter hook forward priority 0; policy accept;
    jump wall
  }}
  chain wall {{
{vpn}    ip daddr {_set(servers)} accept
    meta l4proto {{ tcp, udp }} th dport {{ 53, 853 }} reject
    ip daddr {_set(nearby)} accept
    ip6 daddr {ipv6} reject
    meta nfproto ipv4 reject
  }}
}}
"""


def pf_rules(servers: list[str], adapter: str, nearby: Iterable[str], ipv6: str) -> str:
    """The first of these that fits decides, because all are "quick". Without "no state", pf
    would let only new connections pass, and cut off the VPN, whose own exists already."""
    vpn = f"pass quick on {adapter} all no state\n" if adapter else ""
    return f"""\
pass quick on lo0 all no state
{vpn}pass out quick inet from any to {_set(servers)} no state
block return out quick proto {{ tcp, udp }} from any to any port {{ 53, 853 }}
pass out quick inet from any to {_set(nearby)} no state
block return out quick inet6 from any to {ipv6}
block return out quick inet all
"""


def block(servers: list[str], tunnel: str, nearby: Iterable[str], ipv6: str) -> None:
    """Raises OSError. See killswitch.block."""
    adapter = interface_of(tunnel) if tunnel else ""
    if tunnel and not adapter:
        raise OSError("the VPN's adapter is unknown")
    if not system.MAC:
        # First the mark: if we crash, the app must know that there may be a table.
        MARK.touch()
        _must("nft", "-f", "-", given=nft_rules(servers, adapter, nearby, ipv6))
        return
    before = MARK.read_text() if MARK.exists() else ""
    MARK.write_text(before)
    _must("pfctl", "-a", ANCHOR, "-f", "-", given=pf_rules(servers, adapter, nearby, ipv6))
    if not before:
        done = run("pfctl", "-E")  # pf stays on until everybody who asked for it has let go.
        found = re.search(r"Token : (\d+)", done.stdout + done.stderr)
        if done.returncode or not found:
            raise OSError("pf could not be turned on")
        MARK.write_text(found[1])
    # Trying to get out proves nothing here: while connected, a Mac has no other way anyway.
    # Some people have rules of their own, which leave ours out.
    if "Status: Enabled" not in run("pfctl", "-s", "info").stdout \
            or f'anchor "{ANCHOR.split("/")[0]}/*"' not in run("pfctl", "-s", "rules").stdout:
        raise OSError("pf does not use our rules")
    run("pfctl", "-F", "states")  # Connections from before would otherwise be let through.


def unblock() -> None:
    """Raises OSError if it is still there."""
    if not MARK.exists():
        return
    if system.MAC:
        _must("pfctl", "-a", ANCHOR, "-F", "all")
        if (token := MARK.read_text().strip()).isdigit():
            run("pfctl", "-X", token)
    else:
        _must("nft", "-f", "-", given=f"table inet {TABLE} {{}}\ndelete table inet {TABLE}\n")
    MARK.unlink(missing_ok=True)


# -- the helper -------------------------------------------------------------

class Line(Connection):
    """Between the app and its helper. Closing it wakes a thread that waits for a message."""

    def __init__(self, link: socket.socket):
        self._link = link.dup()  # Only to end it: Connection keeps the number of the other.
        super().__init__(link.detach())

    def close(self) -> None:
        try:
            self._link.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass  # The other side was first.
        self._link.close()
        super().close()


def other_side(link: socket.socket) -> tuple[int, int]:
    """Who is at the other end: the user's number, and the process's where it is known."""
    if system.MAC:
        local_peercred, size = 1, struct.calcsize("=IIh")
        _, user, _ = struct.unpack("=IIh", link.getsockopt(0, local_peercred, 76)[:size])
        return user, 0
    process, user, _ = struct.unpack(
        "3i", link.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
    return user, process


def ask_for_rights(words: list[str], reason: str) -> subprocess.Popen:
    """Start a program as root. The system asks the user, and we never see the password."""
    if system.MAC:
        # In the background, so that the window closes at once. Its output goes nowhere.
        command = " ".join(map(shlex.quote, words)) + " >/dev/null 2>&1 &"
        text = [part.replace("\\", "\\\\").replace('"', '\\"') for part in (command, reason)]
        words = ["osascript", "-e", f'do shell script "{text[0]}" with prompt "{text[1]}" '
                                    "with administrator privileges"]
    else:
        words = ["pkexec", "--disable-internal-agent", *words]
    program = find(words[0])
    if not program:
        raise FileNotFoundError(words[0])
    return subprocess.Popen([program, *words[1:]], stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def start_helper(words: Callable[[str], list[str]], reason: str, seconds: float) -> Line | None:
    """Start the helper and wait until it calls. None if the user said no. Raises OSError.

    It calls us, not the other way round: our folder is closed to every other user, and the
    system tells us that whoever calls is root.
    """
    folder = Path(tempfile.mkdtemp(prefix="immersionvpn-"))
    path = folder / "helper"
    asked = None
    try:
        with socket.socket(socket.AF_UNIX) as listener:
            listener.bind(str(path))
            listener.listen(1)
            listener.settimeout(0.25)
            asked = ask_for_rights(words(str(path)), reason)
            until = None  # Take as long as you like to find your password.
            while until is None or time.monotonic() < until:
                try:
                    link, _ = listener.accept()
                except TimeoutError:
                    code = asked.poll()
                    if code in ((1,) if system.MAC else (126, 127)):
                        return None
                    if code:
                        raise OSError(f"the helper ended with {code}")
                    if code == 0 and until is None:
                        until = time.monotonic() + seconds  # Allowed; now it only has to start.
                    continue
                if other_side(link)[0] == 0:
                    link.settimeout(None)
                    return Line(link)
                log.warning("Another program pretends to be the helper")
                link.close()
            raise OSError("the helper did not call")
    finally:
        path.unlink(missing_ok=True)
        folder.rmdir()


def call_app(path: str, expected: int) -> Line | None:
    """In the helper: reach the app that started us, and make sure that it is that one."""
    link = socket.socket(socket.AF_UNIX)
    link.connect(path)
    user, process = other_side(link)
    asked_by = os.environ.get("PKEXEC_UID")
    wrong = (asked_by is not None and int(asked_by) != user) or (process and process != expected)
    if not wrong and process and system.FROZEN:
        try:  # The copy that was installed, and no other program.
            wrong = not os.path.samefile(f"/proc/{process}/exe", "/proc/self/exe")
        except OSError:
            wrong = True
    if wrong:
        log.warning("Helper: another program was turned away")
        link.close()
        return None
    return Line(link)


# -- installing -------------------------------------------------------------

_MANAGERS = (("apt-get", ["install", "-y"]), ("dnf", ["install", "-y"]),
             ("zypper", ["--non-interactive", "install"]),
             ("pacman", ["-S", "--noconfirm", "--needed"]))
_PACKAGES = {"openvpn": ["openvpn", "nftables"], "wireguard": ["wireguard-tools"]}


def can_install() -> bool:
    return not system.MAC and any(find(name) for name, _ in _MANAGERS)


def install(key: str) -> bool:
    """With the system's own package manager, which checks what it downloads."""
    environment = {"PATH": ":".join(_PLACES), "DEBIAN_FRONTEND": "noninteractive", "LC_ALL": "C"}
    for name, words in _MANAGERS:
        if not find(name):
            continue
        steps = [[*words, *_PACKAGES[key]]]
        if name == "apt-get":
            steps.insert(0, ["update"])  # A fresh system does not know any packages yet.
        for step in steps:
            done = subprocess.run([find(name), *step], capture_output=True, text=True,
                                  errors="replace", env=environment)
        log.info("%s ended with %s: %s", name, done.returncode, done.stderr.strip()[-500:])
        return done.returncode == 0
    return False
