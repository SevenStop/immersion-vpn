"""Try a real connection on Linux or a Mac: does it connect, and does nothing get around it?

    sudo -E python tools/check_connecting.py

It uses the app's own helper, but no window. For about a minute it changes how this whole
computer reaches the internet, and puts everything back at the end.
"""
import socket
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
from immersionvpn import engine, helper, killswitch, system, unix  # noqa: E402
from immersionvpn.config import to_plain  # noqa: E402
from immersionvpn.servers import download_feed, parse_feed  # noqa: E402

SITE = "api.ipify.org"
began, failed, events = time.monotonic(), [], []


def note(*words) -> None:
    print(f"{time.monotonic() - began:6.1f}", *words, flush=True)


def check(what: str, good: bool, more: object = "") -> None:
    note("ok  " if good else "FAIL", what, more)
    if not good:
        failed.append(what)


def curl(*words: str) -> str:
    """Asked of another program, because that is what has to go through the VPN."""
    return subprocess.run(["curl", "-s", "-m", "8", *words], capture_output=True,
                          text=True).stdout.strip()


def seen() -> str:
    """Which address websites see, without showing it: logs may be public."""
    # The first question through a new connection is sometimes lost.
    address = curl("-4", f"https://{SITE}") or curl("-4", f"https://{SITE}")
    return "home" if address == home else "vpn" if address else "none"


def connect(servers) -> tuple[str, str]:
    for server in servers:
        events.clear()
        tasks.connect(1, to_plain(server.config), seconds=20)
        until = time.monotonic() + 25
        while time.monotonic() < until:
            states = [e for e in events if e["event"] == "state"]
            if states and states[-1]["state"] == engine.CONNECTED:
                note("connected to", server.hostname)
                good[:] = [server]
                return server.config.host, states[-1]["address"]
            if states and states[-1]["state"] == engine.FAILED:
                break
            time.sleep(0.1)
        note("no luck with", server.hostname, [e.get("message") for e in events][-1:])
        if server is servers[0]:
            print(*[e["line"] for e in events if e["event"] == "log"][-25:], sep="\n")
    sys.exit("No server could be reached")


home, address = curl("-4", f"https://{SITE}"), socket.gethostbyname(SITE)
inside_only = [f"--resolve={SITE}:443:{address}", "-4", f"https://{SITE}"]
ours = killswitch.local_address()
tasks, good = helper.Tasks(events.append), []
listed = sorted(parse_feed(download_feed(timeout=60)), key=lambda s: (s.config.port != 443, -s.score))
note(sys.platform, "with", engine.find_openvpn(), "and", len(listed), "servers")
check("the check for leaks can see one", killswitch.leaks(ours))
try:
    server, tunnel = connect(listed[:12])
    check("websites see the VPN", seen() == "vpn")
    if system.MAC:
        names = unix.run("scutil", "--dns").stdout
    else:
        names = Path("/etc/resolv.conf").read_text() + (
            unix.run("resolvectl", "dns").stdout if unix.find("resolvectl") else "")
    check("names are looked up inside", "8.8.8.8" in names, "" if "8.8.8.8" in names else names[:600])
    check("IPv6 has no way out", not curl("-6", "https://api6.ipify.org"))
    tasks.block([s.config.host for s in listed[:12]], tunnel)  # Any of them may take over.
    check("the kill switch leaves the VPN alone", seen() == "vpn")
    check("nothing gets around the VPN", not killswitch.leaks(ours))
    subprocess.run(["pkill", "-9", "-f", "openvpn.*--config stdin"])
    time.sleep(2)
    check("after a drop everything is blocked",
          seen() == "none" and not curl(*inside_only) and not killswitch.leaks(ours))
    server, tunnel = connect(good + listed[:12])
    tasks.block([server], tunnel)
    check("it connects again while blocked", seen() == "vpn")
    tasks.disconnect(wait=10)
    time.sleep(1)
    check("after disconnecting it still blocks", not curl(*inside_only))
    tasks.unblock()
    time.sleep(1)
    check("everything is as before", seen() == "home" and not killswitch.exists())
finally:
    tasks.close()
    killswitch.remove()
    unix.unset_dns()
sys.exit(f"{len(failed)} failed" if failed else 0)
