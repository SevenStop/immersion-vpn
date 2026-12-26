"""What Linux and Mac do in their own way. Nothing here changes the computer."""
import os
import re
import socket
import subprocess
import sys
import threading

import pytest

from immersionvpn import config, engine, helper, killswitch, programs, rights, tray, unix

unix_only = pytest.mark.skipif(sys.platform == "win32", reason="Linux and Mac only")
HOME, TUNNEL, SERVER = "192.168.1.5", "10.211.1.9", "198.51.100.7"
WG = """[Interface]
PrivateKey = AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=
Address = 10.2.0.2/32, fd00::2/128
DNS = 10.2.0.1
[Peer]
PublicKey = AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=
AllowedIPs = 0.0.0.0/0
Endpoint = 198.51.100.7:51820
"""


class Programs:
    """Answers for the system's own programs, and notes what they were asked."""

    def __init__(self):
        self.asked, self.answers = [], {}

    def __call__(self, name, *words, given=""):
        self.asked.append((name, *words, given))
        code, text = 0, ""
        for (program, part), answer in self.answers.items():
            if program == name and part in " ".join(words) + given:
                code, text = answer if isinstance(answer, tuple) else (0, answer)
        return subprocess.CompletedProcess(words, code, text, "")


@pytest.fixture
def linux(tmp_path, monkeypatch):
    fake = Programs()
    fake.answers["ip", "addr"] = (f"2: eth0    inet {HOME}/24 brd 192.168.1.255 scope global\n"
                                  f"3: tun0    inet {TUNNEL} peer 10.211.1.10/32 scope global\n")
    monkeypatch.setattr(unix, "run", fake)
    monkeypatch.setattr(unix, "MARK", tmp_path / "blocked")
    monkeypatch.setattr(unix, "_NAMES", tmp_path / "names")
    monkeypatch.setattr(unix.system, "WINDOWS", False)
    monkeypatch.setattr(unix.system, "MAC", False)
    return fake


@pytest.fixture
def mac(linux, monkeypatch):
    monkeypatch.setattr(unix.system, "MAC", True)
    linux.answers["ifconfig", ""] = (
        f"en0: flags=8863<UP>\n\tether aa:bb\n\tinet {HOME} netmask 0xffffff00\n"
        f"utun4: flags=8051<UP>\n\tinet {TUNNEL} --> 10.211.1.10 netmask 0xffffffff\n")
    linux.answers["pfctl", "-E"] = "pf enabled\nToken : 1234567\n"
    linux.answers["pfctl", "-s"] = 'Status: Enabled for 0 days\nanchor "com.apple/*" all\n'
    return linux


def test_which_adapter_has_an_address(linux):
    assert unix.interface_of(TUNNEL) == "tun0" and unix.interface_of(HOME) == "eth0"
    assert unix.interface_of("10.211.1.10") == ""  # The other end is not ours.


def test_the_kill_switch_of_linux(linux):
    killswitch.block([SERVER], TUNNEL)
    assert killswitch.exists()
    rules = linux.asked[-1][-1]
    # A table that replaces itself in one step, so that nothing gets out in between.
    assert rules.index("delete table inet immersionvpn") < rules.index("chain wall")
    order = [rules.index(text) for text in (
        'oifname "tun0" accept', f"ip daddr {{ {SERVER} }} accept", "dport { 53, 853 }",
        "192.168.0.0/16", "2000::/3", "meta nfproto ipv4 reject")]
    assert order == sorted(order)
    killswitch.block([SERVER])
    assert "tun0" not in linux.asked[-1][-1]
    killswitch.remove()
    assert not killswitch.exists() and "delete table" in linux.asked[-1][-1]
    killswitch.remove()  # Nothing is there: nobody is asked.


def test_a_kill_switch_that_fails_leaves_nothing_behind(linux):
    linux.answers["nft", "chain wall"] = (1, "not permitted")
    with pytest.raises(killswitch.KillSwitchError):
        killswitch.block([SERVER], TUNNEL)
    assert not killswitch.exists()
    del linux.answers["nft", "chain wall"]
    with pytest.raises(killswitch.KillSwitchError):
        killswitch.block([SERVER], "10.9.9.9")  # An address that no adapter has.
    killswitch.block([SERVER], TUNNEL)
    linux.answers["nft", "delete"] = (1, "busy")
    killswitch.remove()
    assert killswitch.exists()  # The app must know that it still blocks.


def test_the_kill_switch_of_the_mac(mac):
    killswitch.block([SERVER], TUNNEL)
    rules = next(words[-1] for words in mac.asked if words[:2] == ("pfctl", "-a"))
    lines = rules.splitlines()
    assert lines[1] == "pass quick on utun4 all no state" and all(" quick " in line for line in lines)
    assert all(line.endswith("no state") for line in lines if line.startswith("pass"))
    assert lines[-1] == "block return out quick inet all"
    killswitch.block([SERVER], TUNNEL)
    assert sum(words[1] == "-E" for words in mac.asked if words[0] == "pfctl") == 1
    killswitch.remove()
    assert ("pfctl", "-X", "1234567", "") in mac.asked and not killswitch.exists()


@pytest.mark.parametrize("said", ["Status: Disabled\nanchor \"com.apple/*\" all", "Status: Enabled"])
def test_a_firewall_of_the_mac_that_ignores_our_rules_is_noticed(mac, said):
    mac.answers["pfctl", "-s"] = said
    with pytest.raises(killswitch.KillSwitchError):
        killswitch.block([SERVER], TUNNEL)
    assert not killswitch.exists()


def test_names_on_a_mac_are_looked_up_as_before_afterwards(mac):
    key = "Setup:/Network/Service/AB-12/DNS"
    mac.answers["scutil", "show State:/Network/Global/IPv4"] = "  PrimaryService : AB-12\n"
    unix.set_dns(["8.8.8.8", "1.1.1.1"], TUNNEL)
    assert f"d.add ServerAddresses * 8.8.8.8 1.1.1.1\nset {key}" in mac.asked[-1][-1]
    assert f"get {key}\nd.add ImmersionVPN {key}\nset {unix._BACKUP}" in mac.asked[-1][-1]
    # It had none of its own, so none are left; or it had some, which come back.
    mac.answers["scutil", f"show {unix._BACKUP}"] = f"  ImmersionVPN : {key}\n"
    unix.unset_dns()
    assert mac.asked[-1][-1].startswith(f"remove {key}\n")
    mac.answers["scutil", f"show {unix._BACKUP}"] = (
        f"  ImmersionVPN : {key}\n  ServerAddresses : <array> {{\n")
    unix.unset_dns()
    assert f"d.remove ImmersionVPN\nset {key}\n" in mac.asked[-1][-1]


def test_names_on_linux(linux, tmp_path, monkeypatch):
    monkeypatch.setattr(unix, "find", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(unix.os.path, "realpath", lambda path: "/run/systemd/resolve/stub.conf")
    with monkeypatch.context() as patch:
        patch.setattr(unix.time, "sleep", lambda seconds: None)
        kept = iter([True, False] + [True] * 20)  # The system empties them once.
        patch.setattr(unix, "_has_names", lambda tunnel: next(kept))
        unix.set_dns(["8.8.8.8"], TUNNEL)
        assert linux.asked.count(("resolvectl", "domain", "tun0", "~.", "")) == 2
        assert linux.asked[-1][1] == "flush-caches"
        clock = iter(range(100))
        patch.setattr(unix.time, "monotonic", lambda: next(clock))
        patch.setattr(unix, "_has_names", lambda tunnel: False)
        with pytest.raises(OSError, match="does not keep"):
            unix.set_dns(["8.8.8.8"], TUNNEL)
    monkeypatch.setattr(unix.os.path, "realpath", lambda path: "/etc/resolv.conf")
    unix.set_dns(["8.8.8.8"], TUNNEL)
    assert "nameserver 8.8.8.8" in (tmp_path / "names").read_text()
    assert linux.asked[-1][:2] == ("mount", "--bind")
    unix.unset_dns()
    assert linux.asked[-1][0] == "umount" and not (tmp_path / "names").exists()


@pytest.mark.parametrize("dns, domain, kept", [
    ("Link 5 (tun0): 8.8.8.8 1.1.1.1", "Link 5 (tun0): ~.", True),
    ("Link 5 (tun0):", "Link 5 (tun0):", False), ("Link 5 (tun0): 8.8.8.8", "Link 5 (tun0):", False),
    ("", "", False),
])
def test_noticing_that_the_system_emptied_the_name_servers(monkeypatch, dns, domain, kept):
    import types
    said = {"dns": dns, "domain": domain}
    monkeypatch.setattr(unix, "run", lambda name, what, tunnel: types.SimpleNamespace(stdout=said[what]))
    assert unix._has_names("tun0") is kept


class Process:
    """A connection that says what it is told to say."""
    address = TUNNEL

    def __init__(self, binary, text, state, *rest, **more):
        self.text, self.state, self.stopped = text, state, False
        Process.last = self

    def start(self):
        pass

    def stop(self, wait=0):
        self.stopped = True
        return True


@pytest.mark.parametrize("protect", [True, False])
def test_names_that_cannot_be_looked_up_inside_end_the_connection(linux, monkeypatch, protect):
    said = []
    monkeypatch.setattr(engine, "VpnProcess", Process)
    monkeypatch.setattr(engine, "find_openvpn", lambda: "openvpn")
    monkeypatch.setattr(unix, "has_ipv6", lambda: False)
    monkeypatch.setattr(unix, "unset_dns", lambda: None)

    def fail(*_):
        raise OSError("no")

    monkeypatch.setattr(unix, "set_dns", fail)
    tasks = helper.Tasks(said.append)
    server = config.ServerConfig(SERVER, 443, "tcp", "AES-128-CBC", "SHA1", "")
    monkeypatch.setattr(helper, "from_plain", lambda data: server)
    tasks.connect(1, {}, leak_protection=protect)
    assert "dns-updown disable" in Process.last.text and "ifconfig-ipv6 fd" not in Process.last.text
    Process.last.state(engine.CONNECTED, "")
    assert Process.last.stopped is protect
    if protect:
        assert not said  # Never "connected".
        Process.last.state(engine.DISCONNECTED, "")
        assert said[0]["state"] == engine.FAILED and said[0]["message"] == engine.NO_DNS
    else:
        assert said[0]["state"] == engine.CONNECTED


def test_wireguard_for_linux_leaves_names_to_us(linux, monkeypatch):
    monkeypatch.setattr(helper.wireguard, "WireGuardProcess", Process)
    monkeypatch.setattr(helper.wireguard, "find_wireguard", lambda: "wg-quick")
    monkeypatch.setattr(unix, "has_ipv6", lambda: False)
    asked = []
    monkeypatch.setattr(unix, "set_dns", lambda servers, tunnel: asked.append(servers))
    tasks = helper.Tasks(lambda event: None)
    tasks.connect(1, config.to_plain(config.parse_wireguard(WG)))
    assert "DNS" not in Process.last.text and "::" not in Process.last.text
    Process.last.state(engine.CONNECTED, "")
    assert asked == [("10.2.0.1",)]  # What the profile says, if the user has not chosen.


def test_the_password_is_asked_for_by_the_system(linux, monkeypatch):
    started = []
    monkeypatch.setattr(unix, "find", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(unix.subprocess, "Popen", lambda words, **more: started.append(words))
    unix.ask_for_rights(["/opt/a b/App", "--helper", "x"], "why")
    assert started[0] == ["/usr/bin/pkexec", "--disable-internal-agent", "/opt/a b/App",
                          "--helper", "x"]
    monkeypatch.setattr(unix.system, "MAC", True)
    unix.ask_for_rights(['/Applications/A "b".app/x', "--helper", "y"], 'Say "yes"')
    script = started[1][2]
    assert started[1][:2] == ["/usr/bin/osascript", "-e"]
    assert r"""'/Applications/A \"b\".app/x' --helper y""" in script
    assert r'with prompt "Say \"yes\""' in script and script.endswith("administrator privileges")


@unix_only
def test_the_helper_calls_and_only_root_is_believed(monkeypatch):
    """Everything but the password: a real process calls over a real socket."""
    def ask(words, reason):
        return subprocess.Popen([sys.executable, "-c", (
            "import socket, sys\nlink = socket.socket(socket.AF_UNIX)\nlink.connect(sys.argv[1])\n"
            "link.recv(1)\n"), words[0]])

    monkeypatch.setattr(unix, "ask_for_rights", ask)
    monkeypatch.setattr(unix, "other_side", lambda link: (0, 0))
    line = unix.start_helper(lambda path: [path], "", 5)
    waiting = threading.Thread(target=lambda: pytest.raises((EOFError, OSError), line.recv_bytes))
    waiting.start()
    helper.hang_up(line)  # Also ends the wait in the other thread.
    waiting.join(5)
    assert not waiting.is_alive()
    monkeypatch.setattr(unix, "other_side", lambda link: (os.getuid() or 1000, 0))
    with pytest.raises(OSError):
        unix.start_helper(lambda path: [path], "", 0.5)


@unix_only
@pytest.mark.parametrize("code, error", [(126, rights.DECLINED), (3, rights.NO_HELPER)])
def test_no_password_or_a_helper_that_fails(monkeypatch, code, error):
    if unix.system.MAC and code == 126:
        code = 1
    monkeypatch.setattr(unix, "ask_for_rights", lambda *_: subprocess.Popen(["sh", "-c", f"exit {code}"]))
    with pytest.raises(rights.RightsError, match=re.escape(error)):
        rights._start_helper()


@unix_only
def test_who_is_at_the_other_end():
    ours, theirs = socket.socketpair(socket.AF_UNIX)
    user, process = unix.other_side(ours)
    assert user == os.getuid() and process in (0, os.getpid())
    ours.close()
    theirs.close()


def test_openvpn_comes_from_the_systems_package_manager(linux, monkeypatch):
    ran = []
    monkeypatch.setattr(unix, "find", lambda name: f"/usr/bin/{name}" if name == "apt-get" else None)
    monkeypatch.setattr(unix.subprocess, "run", lambda words, **more: ran.append(words) or
                        subprocess.CompletedProcess(words, 0, "", ""))
    monkeypatch.setattr(programs, "find", lambda program: "/usr/sbin/openvpn")
    assert programs.installable()
    helper.Tasks(lambda event: None).install("openvpn")
    assert ran == [["/usr/bin/apt-get", "update"],
                   ["/usr/bin/apt-get", "install", "-y", "openvpn", "nftables"]]
    monkeypatch.setattr(unix, "find", lambda name: None)
    assert not programs.installable()
    with pytest.raises(programs.SetupError):
        helper.Tasks(lambda event: None).install("openvpn")


@pytest.mark.parametrize("is_mac", [True, False])
def test_starting_with_the_computer(tmp_path, monkeypatch, is_mac):
    monkeypatch.setattr(tray.system, "WINDOWS", False)
    monkeypatch.setattr(tray.system, "MAC", is_mac)
    monkeypatch.setattr(tray.system, "FROZEN", True)
    monkeypatch.setattr(tray.system, "command", lambda *words: ("/opt/A b/App", list(words), None))
    monkeypatch.setattr(tray.Path, "home", lambda: tmp_path)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    tray.set_start_with_system(True)
    path, = [path for path in tmp_path.rglob("*") if path.is_file()]
    text = path.read_text()
    assert "/opt/A b/App" in text and tray.HIDDEN in text
    assert path.name == ("com.immersionvpn.app.plist" if is_mac else "immersionvpn.desktop")
    tray.set_start_with_system(False)
    assert not path.exists()
