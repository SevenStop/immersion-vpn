import hashlib
import io
import os
import socket
import tarfile
import threading
import time

import pytest

from immersionvpn import engine, tor, web


def bundle(program):
    """What the Tor Project's archive looks like, and some files that must be left out."""
    made = io.BytesIO()
    with tarfile.open(fileobj=made, mode="w:gz") as archive:
        for name, data in (*((name, program) for name in tor._FILES if "tor/" in name),
                           ("data/geoip", b"# x\n16,31,DE\n32,40,??\n"),
                           ("data/geoip6", b""), ("../evil.exe", b"evil")):
            item = tarfile.TarInfo(name)
            item.size = len(data)
            archive.addfile(item, io.BytesIO(data))
    return made.getvalue()


def test_only_the_expected_tor_is_run(tmp_path, monkeypatch):
    body, asked = bundle(b"the program"), []
    monkeypatch.setattr(web, "get", lambda *a, **k: asked.append(a) or web.Page(200, "", body))
    with pytest.raises(tor.TorError):
        tor.install(tmp_path / "tor")
    assert not (tmp_path / "tor").exists()
    monkeypatch.setattr(tor, "SHA256", hashlib.sha256(body).hexdigest())
    monkeypatch.setattr(tor, "PROGRAM_SHA256", hashlib.sha256(b"the program").hexdigest())
    program = tor.install(tmp_path / "tor")
    assert program.read_bytes() == b"the program"
    assert sorted(p.name for p in tmp_path.rglob("*") if p.is_file()) == [
        *sorted(tor._FILES.values())]
    tor.install(tmp_path / "tor")
    assert len(asked) == 2  # Not downloaded again ...
    program.write_bytes(b"changed")
    assert tor.install(tmp_path / "tor").read_bytes() == b"the program"  # ... unless changed.


def test_country_of_an_address(tmp_path):
    table = tmp_path / "geoip"
    table.write_text("# comment\n16,31,DE\n32,40,??\n50,60,FR\n")
    found = [tor.country_of(a, table) for a in (
        "0.0.0.1", "0.0.0.16", "0.0.0.31", "0.0.0.35", "0.0.0.45", "0.0.0.60", "0.0.0.61", "::1")]
    assert found == ["", "DE", "DE", "", "", "FR", "", ""]


def test_the_browser_is_given_no_way_around_tor(tmp_path):
    command = tor.browser_command(r"C:\x\msedge.exe", 1234, tmp_path)
    assert "--proxy-server=socks5://127.0.0.1:1234" in command and "--inprivate" in command
    assert "--proxy-bypass-list=<-loopback>" in command
    assert any(part.startswith("--host-resolver-rules=MAP * ~NOTFOUND") for part in command)
    assert "--webrtc-ip-handling-policy=disable_non_proxied_udp" in command
    assert "--incognito" in tor.browser_command(r"C:\x\chrome.exe", 1, tmp_path)


def test_a_proxy_that_says_no(tmp_path):
    with socket.create_server(("127.0.0.1", 0)) as listener:
        def serve():
            connection, _ = listener.accept()
            with connection:
                connection.recv(3)
                connection.sendall(b"\5\0")
                connection.recv(100)
                connection.sendall(b"\5\4\0\1" + bytes(6))

        threading.Thread(target=serve, daemon=True).start()
        with pytest.raises(OSError, match="no way out"):
            tor.fetch(listener.getsockname()[1], "example.com", "/", 5)


class FakeTor:
    """Stands in for both programs that are started."""

    def __init__(self, lines):
        self.lines, self.commands, self.ended = lines, [], threading.Event()

    def __call__(self, command, **options):
        self.commands.append(command)
        self.stdout = self._say()
        return self

    def _say(self):
        yield from self.lines
        self.ended.wait(5)

    def poll(self):
        return 1 if self.ended.is_set() else None

    def wait(self, timeout=None):
        self.ended.wait(5)

    def terminate(self):
        self.ended.set()


LINES = [b"[notice] Opened Socks listener connection (ready) on 127.0.0.1:4321\r\n",
         b"[notice] Opened Control listener connection (ready) on 127.0.0.1:4322\r\n",
         b"[notice] Bootstrapped 50% (loading): x\r\n", b"[notice] Bootstrapped 100% (done): Done\r\n"]


NS = """r a x y 2026-12-22 01:00:00 0.0.0.20 9001 0
s Exit Fast Running Valid
r b x y 2026-12-22 01:00:00 0.0.0.21 9001 0
s BadExit Exit Running Valid
r c x y 2026-12-22 01:00:00 0.0.0.33 9001 0
s Exit Running Valid
r d x y 2026-12-22 01:00:00 0.0.0.17 9001 0
s Fast Guard Running Valid"""


class FakeControl:
    asked = []

    def __init__(self, port, cookie):
        assert port == 4322 and cookie == b"cookie"

    def ask(self, command):
        FakeControl.asked.append(command)
        return NS.splitlines() if command == "GETINFO ns/all" else []

    def close(self):
        pass


@pytest.fixture
def run(tmp_path, monkeypatch):
    FakeControl.asked = []
    monkeypatch.setattr(tor, "Control", FakeControl)
    monkeypatch.setattr(tor.system, "is_admin", lambda: False)
    (tmp_path / "control.cookie").write_bytes(b"cookie")
    monkeypatch.setattr(tor, "install", lambda folder: folder / "tor.exe")
    monkeypatch.setattr(tor, "find_browser", lambda: "chrome.exe")
    monkeypatch.setattr(tor, "fetch", lambda *a: b'{"IsTor": true, "IP": "0.0.0.20"}')
    (tmp_path / "geoip").write_text("16,31,DE\n")

    def start(country="DE", lines=LINES):
        fake, states = FakeTor(lines), []
        monkeypatch.setattr(tor.subprocess, "Popen", fake)
        opened = tor.TorWindow(tmp_path, country, lambda *state: states.append(state))
        opened.start()
        return opened, fake, states

    return start


def until(condition):
    deadline = time.monotonic() + 5
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.01)


def test_window_opens_only_when_tor_works(run, tmp_path):
    opened, fake, states = run()
    until(lambda: states[-1][0] == engine.CONNECTED)
    assert states == [(engine.CONNECTING, ""), (engine.CONNECTING, "50"),
                      (engine.CONNECTING, "100"), (engine.CONNECTED, "0.0.0.20 DE")]
    assert "ExitNodes" not in (tmp_path / "torrc").read_text()  # Only once it runs.
    assert FakeControl.asked == ["GETINFO ns/all", "SETCONF ExitNodes={de} StrictNodes=1",
                                 "SIGNAL NEWNYM"]
    assert "--proxy-server=socks5://127.0.0.1:4321" in fake.commands[1]
    opened.stop()
    until(lambda: states[-1][0] == engine.DISCONNECTED)

    opened, fake, states = run()
    until(lambda: states[-1][0] == engine.CONNECTED)
    fake.ended.set()  # Tor ends by itself.
    until(lambda: states[-1] == (engine.FAILED, tor.ENDED))


def test_no_window_without_tor(run, monkeypatch, tmp_path):
    monkeypatch.setattr(tor.TorWindow, "EXIT_SECONDS", 0.2)
    monkeypatch.setattr(tor.TorWindow, "START_SECONDS", 0.3)

    def unreachable(*_):
        raise OSError("no way out")

    for country, reason in (("DE", tor.NO_EXIT), ("", tor.NOT_STARTED)):
        monkeypatch.setattr(tor, "fetch", unreachable)
        _, fake, states = run(country)
        until(lambda: states[-1] == (engine.FAILED, reason))
        assert len(fake.commands) == 1 and fake.ended.is_set()
    assert "ExitNodes" not in (tmp_path / "torrc").read_text()
    monkeypatch.setattr(tor, "fetch", lambda *a: b'{"IsTor": false, "IP": "0.0.0.20"}')
    _, fake, states = run()
    until(lambda: states[-1] == (engine.FAILED, tor.NO_EXIT))
    _, fake, states = run(lines=LINES[:2])  # It never finishes connecting.
    until(lambda: states[-1] == (engine.FAILED, tor.NOT_STARTED))
    assert len(fake.commands) == 1
    monkeypatch.setattr(tor, "find_browser", lambda: None)
    _, fake, states = run()
    until(lambda: states[-1] == (engine.FAILED, tor.NO_BROWSER))
    assert not fake.commands


@pytest.mark.skipif(os.name != "nt", reason="Others let open files be moved")
def test_each_window_gets_a_browser_of_its_own(tmp_path):
    used, unused = tor.new_profile(tmp_path), tor.new_profile(tmp_path)
    assert not used.exists()  # Nothing had it open.
    used = unused
    with open(used / "open", "w"):
        third = tor.new_profile(tmp_path)
        assert used.exists() and third != used
    assert tor.new_profile(tmp_path).exists() and not used.exists() and not third.exists()


def test_a_country_without_exits_is_said_at_once(run):
    _, fake, states = run("FR")
    until(lambda: states[-1][0] == engine.FAILED)
    assert states[-1] == (engine.FAILED, tor.NO_EXIT)
    assert len(fake.commands) == 1  # No browser.
    assert not any(command.startswith("SETCONF") for command in FakeControl.asked)


def test_exits_and_their_countries(tmp_path):
    assert tor.exits(NS) == ["0.0.0.20", "0.0.0.33"]  # Not a bad exit, nor a guard.
    (tmp_path / "geoip").write_text("# x\n16,31,DE\n32,40,??\n50,60,JP\n")
    assert tor.countries_of(["0.0.0.20", "0.0.0.33", "0.0.0.55", "0.0.0.99", "x"],
                            tmp_path / "geoip") == ["DE", "", "JP", "", ""]


def test_the_control_connection(tmp_path):
    with socket.create_server(("127.0.0.1", 0)) as listener:
        heard = []

        def serve():
            connection, _ = listener.accept()
            with connection, connection.makefile("rb") as lines:
                for answer in (b"250 OK\r\n", b"250+ns/all=\r\nr a\r\ns Exit\r\n.\r\n250 OK\r\n",
                               b"552 Unrecognized option\r\n"):
                    heard.append(lines.readline().strip())
                    connection.sendall(answer)

        threading.Thread(target=serve, daemon=True).start()
        control = tor.Control(listener.getsockname()[1], b"\x01\xff")
        assert control.ask("GETINFO ns/all") == ["r a", "s Exit"]
        with pytest.raises(OSError, match="552"):
            control.ask("SETCONF Nonsense=1")
        control.close()
    assert heard == [b"AUTHENTICATE 01ff", b"GETINFO ns/all", b"SETCONF Nonsense=1"]


def test_with_administrator_rights_tor_runs_from_a_protected_copy(run, tmp_path, monkeypatch):
    program = b"the real tor"
    monkeypatch.setattr(tor, "PROGRAM_SHA256", hashlib.sha256(program).hexdigest())
    monkeypatch.setattr(tor.system, "is_admin", lambda: True)
    monkeypatch.setattr(tor.system, "WINDOWS", True)
    protected = tmp_path / "protected"

    def admin_only():
        protected.mkdir()
        (protected / "control.cookie").write_bytes(b"cookie")  # Tor would write it there.
        return protected

    monkeypatch.setattr(tor.system, "admin_only_folder", admin_only)
    opened_with = []
    monkeypatch.setattr(tor, "open_browser", lambda command, folder: opened_with.append(command))
    (tmp_path / "tor.exe").write_bytes(program)
    (tmp_path / "geoip6").write_text("")
    opened, fake, states = run()
    until(lambda: states[-1][0] == engine.CONNECTED)
    assert fake.commands[0][0] == str(protected / "tor.exe")
    assert (protected / "torrc").is_file() and not (tmp_path / "torrc").exists()
    assert opened_with and "--proxy-server=socks5://127.0.0.1:4321" in opened_with[0]
    opened.stop()
    until(lambda: not protected.exists())  # Removed once Tor has ended.

    (tmp_path / "tor.exe").write_bytes(b"swapped by another program")
    _, fake, states = run()
    until(lambda: states[-1][0] == engine.FAILED)
    assert states[-1] == (engine.FAILED, tor.NOT_DOWNLOADED) and not fake.commands


def test_the_browser_never_gets_administrator_rights(tmp_path, monkeypatch):
    ran, started = [], []
    monkeypatch.setattr(tor.system, "WINDOWS", True)
    monkeypatch.setattr(tor.system, "is_admin", lambda: True)

    def run(command, env, **options):
        ran.append(env)
        (tmp_path / "Tor window.lnk").write_bytes(b"shortcut")
        return tor.subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(tor.subprocess, "run", run)
    monkeypatch.setattr(tor.subprocess, "Popen", lambda command: started.append(command))
    tor.open_browser(["C:/chrome.exe", "--incognito", "https://x/"], tmp_path)
    assert ran[0]["TOR_TARGET"] == "C:/chrome.exe"
    assert ran[0]["TOR_ARGUMENTS"] == "--incognito https://x/"
    assert started[0][0].lower().endswith("explorer.exe")  # Explorer opens it, as the user.
    assert started[0][1] == str(tmp_path / "Tor window.lnk")
    monkeypatch.setattr(tor.system, "is_admin", lambda: False)
    tor.open_browser(["C:/chrome.exe"], tmp_path)
    assert started[-1] == ["C:/chrome.exe"]
