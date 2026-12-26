import ipaddress
import tempfile
from pathlib import Path

import pytest

from immersionvpn import killswitch, layers, routes, system


def covered(ranges):
    found = []
    for part in ranges.split(","):
        first, last = part.split("-")
        found.append((int(ipaddress.IPv4Address(first)), int(ipaddress.IPv4Address(last))))
    return found


def inside(ranges, address):
    number = int(ipaddress.IPv4Address(address))
    return any(first <= number <= last for first, last in covered(ranges))


class Places:
    """Stands in for layers.Layers: what the wall is made of now."""
    wall, broken = [], False

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def add(self):
        pass

    remove = add

    def build(self, parts=()):
        if self.broken:
            raise OSError("no luck")
        Places.wall = list(parts)


@pytest.fixture(autouse=True)
def places(monkeypatch):
    monkeypatch.setattr(killswitch.system, "WINDOWS", True)
    monkeypatch.setattr(killswitch.system, "windows_program", lambda name: name)
    monkeypatch.setattr(killswitch.layers, "Layers", Places)
    monkeypatch.setattr(Places, "wall", [])
    return Places


def passes(wall, local, remote, port=443):
    """What Windows makes of the wall: the last part that fits decides."""
    def fits(field, value):
        if field == layers.PORT:
            return port == value
        return ipaddress.ip_address(local if field == layers.LOCAL else remote) in ipaddress.ip_network(value)

    allowed = True
    for action, what in wall:
        fields = {field for field, _ in what}
        if all(any(fits(f, value) for f, value in what if f == field) for field in fields):
            allowed = action == layers._PERMIT
    return allowed


def without_tasks(monkeypatch):
    """Nothing here may really change Windows' list of tasks."""
    ran = []

    def run(*words):
        ran.append(words)
        if words[1] == "/create":
            ran.append(Path(words[-1]).read_text(encoding="utf-16"))
        return killswitch.subprocess.CompletedProcess(words, 0, "", "")

    monkeypatch.setattr(killswitch, "_run", run)
    monkeypatch.setattr(killswitch.system, "admin_only_folder",
                        lambda: Path(tempfile.mkdtemp(prefix="immersionvpn-test-")))
    return ran


def test_everything_but_leaves_out_exactly_what_it_should():
    ranges = killswitch.everything_but(["198.51.100.7/32", *killswitch.NEARBY])
    for address in ("198.51.100.7", "10.1.2.3", "192.168.0.1", "127.0.0.1", "255.255.255.255",
                    "239.255.255.250", "172.20.0.1"):
        assert not inside(ranges, address)
    for address in ("198.51.100.6", "198.51.100.8", "1.1.1.1", "8.8.8.8", "172.32.0.1",
                    "223.255.255.255", "11.0.0.0"):
        assert inside(ranges, address)
    pieces = covered(ranges)
    assert pieces == sorted(pieces)
    assert all(a[1] + 1 < b[0] for a, b in zip(pieces, pieces[1:]))  # Merged where touching.
    assert killswitch.everything_but([]) == "0.0.0.0-255.255.255.255"


class Windows:
    """Keeps firewall rules like netsh does: several of one name are one rule to it."""

    def __init__(self, broken=False):
        self.rules, self.broken, self.least = [], broken, None

    def __call__(self, action, _, name, *words):
        name, known = name.split("=", 1)[1], [rule["name"] for rule in self.rules]
        good = name in known
        if action == "add":
            good = not self.broken
            if good:
                self.rules.append({"name": name, **dict(word.split("=", 1) for word in words)})
        elif action == "delete":
            self.rules = [rule for rule in self.rules if rule["name"] != name]
        if self.least is not None:
            self.least = min(self.least, len(self.rules))
        return killswitch.subprocess.CompletedProcess(words, 0 if good else 1, "", "")


def test_block_lets_only_the_vpn_through(monkeypatch):
    windows = Windows()
    monkeypatch.setattr(killswitch, "_netsh", windows)
    ran = without_tasks(monkeypatch)
    killswitch.block(["198.51.100.7"], "10.211.1.9")
    # A restart ends the block even if nobody else does.
    assert ran[0][1] == "/create" and "BootTrigger" in ran[1]
    assert all(f'name="{rule}"' in ran[1] for rule in killswitch.RULES)
    added = windows.rules
    assert len(added) == 4 and all(rule["action"] == "block" and rule["dir"] == "out"
                                   for rule in added)
    assert not inside(added[0]["localip"], "10.211.1.9") and inside(added[0]["localip"],
                                                                    "192.168.86.55")
    assert not inside(added[0]["remoteip"], "198.51.100.7")
    assert added[1]["remoteip"] == killswitch.GLOBAL_IPV6
    for rule, kind in zip(added[2:], ("UDP", "TCP")):  # Names are looked up inside the VPN only.
        assert rule["protocol"] == kind and rule["remoteport"] == "53,853"
        assert rule["localip"] == added[0]["localip"]


def test_nothing_gets_out_while_the_rule_is_replaced(monkeypatch):
    windows = Windows()
    monkeypatch.setattr(killswitch, "_netsh", windows)
    without_tasks(monkeypatch)
    killswitch.block(["198.51.100.1"])
    for number in range(2, 5):
        windows.least = 99
        killswitch.block([f"198.51.100.{number}"])
        assert windows.least == 4 == len(windows.rules)  # Always a whole one, and only one left.
        assert not inside(windows.rules[0]["remoteip"], f"198.51.100.{number}")
    assert killswitch.exists()
    killswitch.remove()
    assert not windows.rules and not killswitch.exists()


def test_a_rule_that_cannot_be_added_leaves_nothing_behind(monkeypatch):
    windows = Windows()
    monkeypatch.setattr(killswitch, "_netsh", windows)
    without_tasks(monkeypatch)
    killswitch.block(["198.51.100.7"])
    windows.broken = True
    with pytest.raises(killswitch.KillSwitchError):
        killswitch.block(["198.51.100.8"])
    assert not windows.rules
    with pytest.raises(ValueError):  # Only addresses, never anything netsh could misread.
        killswitch.block(["198.51.100.7 action=allow"])


def test_only_the_chosen_apps_are_blocked(monkeypatch):
    asked = []
    monkeypatch.setattr(killswitch, "_netsh", lambda *words: asked.append(words) or
                        killswitch.subprocess.CompletedProcess(words, 0, "", ""))
    without_tasks(monkeypatch)
    killswitch.block(["198.51.100.7"], "10.211.1.9", [r"C:\b\browser.exe"])
    added = [words for words in asked if words[0] == "add"]
    assert len(added) == 2 and all(words[-1] == r"program=C:\b\browser.exe" for words in added)


def test_apps_that_go_around_the_vpn_get_a_wall_with_room_for_them(monkeypatch, places):
    windows = Windows()
    monkeypatch.setattr(killswitch, "_netsh", windows)
    without_tasks(monkeypatch)
    home, tunnel, server = "192.168.86.55", "10.211.1.9", "198.51.100.7"
    killswitch.block([server], tunnel, around=True)
    # A rule of Windows Firewall would also stop the chosen apps, so there is none for IPv4,
    # but there is one, by which an app without rights sees that the internet is blocked.
    assert [rule["remoteip"] for rule in windows.rules] == [killswitch.GLOBAL_IPV6]
    assert killswitch.exists()
    wall = places.wall
    assert not passes(wall, home, "1.1.1.1") and passes(wall, tunnel, "1.1.1.1")
    assert passes(wall, home, server) and passes(wall, home, "192.168.86.20")
    assert not passes(wall, home, "192.168.86.1", 53) and passes(wall, tunnel, "1.1.1.1", 53)
    assert passes(wall, "127.0.0.1", "127.0.0.1", 53)
    killswitch.block([server])  # Chosen apps no longer go around it.
    assert not places.wall and len(windows.rules) == 4
    killswitch.block([server], tunnel, around=True)
    killswitch.remove()
    assert not places.wall and not windows.rules


def test_a_wall_that_cannot_be_built_leaves_nothing_behind(monkeypatch, places):
    windows = Windows()
    monkeypatch.setattr(killswitch, "_netsh", windows)
    without_tasks(monkeypatch)
    monkeypatch.setattr(places, "broken", True)
    with pytest.raises(killswitch.KillSwitchError):
        killswitch.block(["198.51.100.7"], "10.211.1.9", around=True)
    assert not windows.rules


def test_an_address_this_computer_does_not_have_cannot_leak():
    assert not killswitch.leaks("203.0.113.77")


def test_the_uninstaller_removes_the_same_rules():
    script = (Path(__file__).parent.parent / "packaging" / "installer.iss").read_text("utf-8")
    assert all(f'name=""{rule}""' in script for rule in killswitch.RULES)


def test_only_our_leftover_routes_on_unused_adapters_are_removed():
    def route(adapter, target, gateway="10.1.1.1", protocol=3):
        return routes.Route(adapter, target, gateway, protocol)

    ours = [route(4, "0.0.0.0/1"), route(4, "0.0.0.0/0"), route(4, "2000::/4", "fe80::8"),
            route(7, "9.9.9.9/32")]
    others = [route(7, "0.0.0.0/0"), route(7, "0.0.0.0/1"), route(4, "10.8.0.0/16"),
              route(4, "0.0.0.0/1", "0.0.0.0"), route(4, "0.0.0.0/0", protocol=2),
              route(7, "9.9.9.8/32")]
    assert routes.old(ours + others, {4}, "9.9.9.9") == ours


@pytest.mark.skipif(not system.WINDOWS, reason="Windows only")
def test_windows_own_routes_can_be_read():
    found = routes.current()
    assert any(route.target == "127.0.0.0/8" for route in found)
    assert all(len(route.raw) == 104 for route in found)
    assert isinstance(routes.idle_adapters(), set)
