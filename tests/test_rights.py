"""The app's side and the helper's side, talking through a real pipe between two processes."""
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from conftest import profile

from immersionvpn import config, engine, helper, killswitch, rights, splittunnel, system

ROOT = Path(__file__).parent.parent
SERVER = config.parse_config(profile("good 443"))
OURS = f"test-{os.getpid()}"  # The whole computer shares the names of pipes.

# A helper without administrator rights, whose OpenVPN and firewall are not the real ones.
CHILD = """
import subprocess, sys
sys.path[:0] = [{root!r}]
from immersionvpn import engine, helper, killswitch, system
real = subprocess.Popen
fake = lambda command, **kw: real([sys.executable, {fake!r}], **kw)
engine.subprocess = type("S", (), dict(vars(subprocess), Popen=staticmethod(fake)))
engine.find_openvpn = lambda: "openvpn"
killswitch.remove = lambda: None
def block(servers, tunnel, programs, around):
    if tunnel == "192.0.2.66":
        raise killswitch.KillSwitchError("no luck")
killswitch.block = block
helper.wireguard.clean_up = lambda: None
helper.serve(sys.argv[1], expected=int(sys.argv[2]))
"""

windows = pytest.mark.skipif(sys.platform != "win32", reason="Windows only")


@pytest.fixture
def remote(monkeypatch):
    children = []

    def run_as_admin(job, name, expected):
        children.append(subprocess.Popen([sys.executable, "-c", CHILD.format(
            root=str(ROOT), fake=str(ROOT / "tests" / "fake_openvpn.py")), name, expected]))
        return children[-1].pid

    monkeypatch.setattr(system, "is_admin", lambda: False)
    monkeypatch.setattr(system, "run_as_admin", run_as_admin)
    monkeypatch.setattr(rights, "owner_of", lambda handle: "S-1-5-32-544")
    found = rights.Rights()
    found.children = children
    yield found
    found.close()
    for child in children:
        child.wait(20)


def connect(remote, server=SERVER, **options):
    seen, moved = [], []
    connection = remote.vpn(server, lambda *state: seen.append(state), lambda line: None,
                            lambda *bytes_: moved.append(bytes_), **options)
    connection.start()
    return connection, seen, moved


def until(condition, seconds=15):
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.01)


@windows
def test_a_connection_through_the_helper(remote):
    connection, seen, moved = connect(remote, seconds=10)
    until(lambda: (engine.CONNECTED, "") in seen and moved)
    assert moved[0] == (2000, 300) and connection.address == "10.8.0.6"
    remote.block(["198.51.100.1"], connection.address)
    with pytest.raises(rights.RightsError, match="no luck"):  # What the user should know.
        remote.block(["198.51.100.1"], "192.0.2.66")
    with pytest.raises(RuntimeError):  # Never passed on.
        remote.ask("block", servers=["198.51.100.1 action=allow"])
    for task in ("close", "_end_split", "nothing"):
        with pytest.raises(RuntimeError):
            remote.ask(task)
    assert connection.stop(wait=10) and seen[-1] == (engine.DISCONNECTED, "")
    again, seen, _ = connect(remote)
    until(lambda: (engine.CONNECTED, "") in seen)
    assert len(remote.children) == 1  # Asked for permission only once.


@windows
def test_a_helper_that_dies_ends_the_connection(remote):
    _, seen, _ = connect(remote)
    until(lambda: (engine.CONNECTED, "") in seen)
    remote.children[0].kill()
    until(lambda: seen[-1] == (engine.FAILED, engine.LOST))
    _, seen, _ = connect(remote)  # The next one starts a new helper.
    until(lambda: (engine.CONNECTED, "") in seen)


@windows
def test_the_helper_ends_with_the_app(remote):
    connect(remote)
    until(lambda: remote.children and remote.connections and remote._pipe)
    remote.close()
    assert remote.children[0].wait(20) == 0


@windows
def test_saying_no_to_windows_is_explained(remote, monkeypatch):
    monkeypatch.setattr(system, "run_as_admin", lambda *a: 0)
    _, seen, _ = connect(remote)
    until(lambda: len(seen) == 2)
    assert seen == [(engine.CONNECTING, rights.ASKING), (engine.FAILED, rights.DECLINED)]


@windows
def test_a_stranger_is_turned_away_and_a_false_helper_noticed(remote, monkeypatch):
    real = system.run_as_admin
    monkeypatch.setattr(system, "run_as_admin", lambda job, name, pid: real(job, name, "4"))
    _, seen, _ = connect(remote)
    until(lambda: len(seen) > 1)
    assert seen[1][0] == engine.FAILED
    monkeypatch.setattr(system, "run_as_admin", real)
    monkeypatch.setattr(rights, "owner_of", lambda handle: "S-1-5-21-1-2-3-1001")
    _, seen, _ = connect(remote)
    until(lambda: len(seen) > 1)
    assert seen[1:] == [(engine.FAILED, rights.NO_HELPER)]


@windows
def test_a_service_that_is_still_ending_is_started_again(monkeypatch):
    started = []

    def sc(*words):
        started.append(words)
        if len(started) == 2:  # Until then, Windows says that it is running already.
            threading.Thread(target=helper.serve, args=(OURS,)).start()

    monkeypatch.setattr(rights, "service_installed", lambda: True)
    monkeypatch.setattr(helper, "SERVICE_PIPE", OURS)
    monkeypatch.setattr(helper.wireguard, "clean_up", lambda: None)
    monkeypatch.setattr(splittunnel, "_sc", sc)
    monkeypatch.setattr(rights, "owner_of", lambda handle: "S-1-5-18")
    rights._start_helper().close()
    assert started == [("start", helper.SERVICE)] * 2


@windows
def test_only_one_pipe_of_a_name():
    first = helper._listen(OURS)
    with pytest.raises(OSError):
        helper._listen(OURS)
    assert rights.owner_of(first).startswith("S-1-5-")
    system_kernel = __import__("ctypes").windll.kernel32
    system_kernel.CloseHandle(__import__("ctypes").c_void_p(first))


def test_settings_survive_the_way_to_the_helper():
    wg = config.parse_wireguard(
        "[Interface]\nPrivateKey = " + "A" * 43 + "=\nAddress = 10.1.2.3/32, fd00::2/128\n"
        "DNS = 1.1.1.1\n[Peer]\nPublicKey = " + "B" * 42 + "A=\nEndpoint = vpn.example:51820\n"
        "AllowedIPs = 0.0.0.0/0\n")
    for one in (SERVER, wg):
        assert config.from_plain(json.loads(json.dumps(config.to_plain(one)))) == one


@pytest.mark.parametrize("name, value", [
    ("host", "a.example\nup evil"), ("host", 5), ("port", 0), ("port", "443"), ("port", True),
    ("proto", "tcp\nplugin x"), ("cipher", "none"), ("auth", "x"), ("ca", ""),
    ("ca", "-----BEGIN CERTIFICATE-----\nQQ==\n-----END CERTIFICATE-----\n</ca>\nup evil"),
    ("cert", "up evil"), ("username", "me\n</auth-user-pass>"), ("static_key", "00"),
    ("key_direction", "1\nup evil"), ("name", "x y"), ("plugin", "evil"), ("dns", "8.8.8.8"),
])
def test_the_helper_checks_every_value_again(name, value):
    with pytest.raises(config.ConfigError):
        config.from_plain({**config.to_plain(SERVER), name: value})


@pytest.mark.parametrize("path", [
    "evil.exe", "C:\\a.dll", 'C:\\a" b.exe', "\\\\host\\share\\a.exe", "C:\\a\n.exe", 3])
def test_only_whole_paths_of_programs_are_accepted(path):
    with pytest.raises(helper.Refused):
        helper._apps([path])


def test_chosen_apps_are_split_and_let_go(monkeypatch):
    monkeypatch.setattr(system, "WINDOWS", True)
    monkeypatch.setattr(helper, "_apps", lambda apps: apps)
    done, processes = [], []

    class Process:
        address = "10.8.0.6"

        def __init__(self, binary, text, state, *rest, **more):
            self.text, self.state = text, state
            processes.append(self)

        def start(self):
            pass

        def stop(self, wait=0):
            return True

    class Split:
        def __init__(self, mode, apps):
            self.what = mode, tuple(apps)

        def start(self, home, tunnel, server):
            done.append((*self.what, home, tunnel, server))

        def stop(self):
            done.append("stop")

    monkeypatch.setattr(engine, "VpnProcess", Process)
    monkeypatch.setattr(engine, "find_openvpn", lambda: "openvpn")
    monkeypatch.setattr(splittunnel, "SplitTunnel", Split)
    cleaned = []
    monkeypatch.setattr(helper.routes, "clean", cleaned.append)
    monkeypatch.setattr(killswitch, "local_address", lambda: "192.168.1.5")
    for name in ("block", "remove"):
        monkeypatch.setattr(killswitch, name, lambda *a: None)
    told = []
    tasks = helper.Tasks(told.append)
    server = config.to_plain(config.parse_config(profile("198.51.100.1 443")))
    app = "C:\\App\\app.exe"
    tasks.connect(1, server, mode="only", apps=[app])
    assert "redirect-gateway def1" not in processes[0].text and "vpn_gateway 9000" in processes[0].text
    assert cleaned == ["198.51.100.1"]
    processes[0].state(engine.CONNECTED, "")
    assert done == [("only", (app,), "192.168.1.5", "10.8.0.6", "198.51.100.1")]
    assert told[-1]["address"] == "10.8.0.6" and told[-1]["message"] == ""
    processes[0].state(engine.FAILED, engine.LOST)
    assert done[-1] == "stop"

    tasks.connect(2, server, mode="skip", apps=[app])
    assert "redirect-gateway def1" in processes[1].text
    processes[1].state(engine.CONNECTED, "")
    tasks.block(["198.51.100.1"], "10.8.0.6")
    processes[1].state(engine.FAILED, engine.LOST)
    assert done[-1] != "stop"  # The kill switch blocks, and chosen apps keep their way out.
    tasks.unblock()
    assert done[-1] == "stop"
    tasks.connect(3, server, mode="skip", apps=[])  # Nothing chosen: an ordinary connection.
    processes[2].state(engine.CONNECTED, "")
    assert told[-1]["message"] == "" and done[-1] == "stop"
