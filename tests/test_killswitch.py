import ipaddress

import pytest

from immersionvpn import killswitch


def covered(ranges):
    found = []
    for part in ranges.split(","):
        first, last = part.split("-")
        found.append((int(ipaddress.IPv4Address(first)), int(ipaddress.IPv4Address(last))))
    return found


def inside(ranges, address):
    number = int(ipaddress.IPv4Address(address))
    return any(first <= number <= last for first, last in covered(ranges))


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


def test_block_replaces_the_rule_and_lets_the_vpn_through(monkeypatch):
    asked = []
    monkeypatch.setattr(killswitch, "_netsh", lambda *words: asked.append(words) or
                        killswitch.subprocess.CompletedProcess(words, 0, "", ""))
    killswitch.block(["198.51.100.7"], "10.211.1.9")
    assert asked[0][0] == "delete"  # Never two rules.
    added = [dict(word.split("=", 1) for word in words[2:]) for words in asked[1:]]
    assert len(added) == 4 and all(rule["action"] == "block" and rule["dir"] == "out"
                                   and rule["name"] == killswitch.RULE for rule in added)
    assert not inside(added[0]["localip"], "10.211.1.9") and inside(added[0]["localip"],
                                                                    "192.168.86.55")
    assert not inside(added[0]["remoteip"], "198.51.100.7")
    assert added[1]["remoteip"] == killswitch.GLOBAL_IPV6
    for rule, kind in zip(added[2:], ("UDP", "TCP")):  # Names are looked up inside the VPN only.
        assert rule["protocol"] == kind and rule["remoteport"] == "53,853"
        assert rule["localip"] == added[0]["localip"]


def test_a_rule_that_cannot_be_added_is_removed_again(monkeypatch):
    asked = []

    def netsh(*words):
        asked.append(words[0])
        return killswitch.subprocess.CompletedProcess(words, 1 if words[0] == "add" else 0,
                                                      "", "")

    monkeypatch.setattr(killswitch, "_netsh", netsh)
    with pytest.raises(killswitch.KillSwitchError):
        killswitch.block(["198.51.100.7"])
    assert asked == ["delete", "add", "delete"]
    with pytest.raises(ValueError):  # Only addresses, never anything netsh could misread.
        killswitch.block(["198.51.100.7 action=allow"])


def test_an_address_this_computer_does_not_have_cannot_leak():
    assert not killswitch.leaks("203.0.113.77")


def test_the_uninstaller_removes_the_same_rule():
    from pathlib import Path

    script = (Path(__file__).parent.parent / "packaging" / "installer.iss").read_text("utf-8")
    assert f'name=""{killswitch.RULE}""' in script
