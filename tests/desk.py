"""What the tests of the window share: a window with nothing real behind it."""
import threading
import time

import pytest
from PyQt6.QtCore import QEvent
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QMessageBox

from immersionvpn import (
    engine, killswitch, netcheck, netflix, services, system, tester, unix, updates,
    window,
)
from immersionvpn.background import Background
from immersionvpn.storage import OFFLINE, OK, Storage, TestResult


def seen_in(country):
    """The answers of services that all see this country."""
    if not country:
        return {}
    return {"netflix": [netflix.FULL, country], "disney": [netflix.FULL, country],
            "prime": [services.COUNTRY, country]}


@pytest.fixture(scope="session")
def app():
    return QApplication.instance() or QApplication([])


class FakeProcess:
    made = []

    address = ""

    def __init__(self, binary, config, on_state, on_log=None, timeout=0, refusals=0,
                 on_traffic=None):
        self.on_traffic = on_traffic
        self.refusals = refusals
        self.config, self.on_state, self.started = config, on_state, False
        FakeProcess.made.append(self)

    def start(self):
        self.started = True
        self.on_state(engine.CONNECTING, "")

    def stop(self, wait=0):
        self.on_state(engine.DISCONNECTED, "")
        return True


class FakeTester:
    """Stands in for tester.run. ``answers`` maps a host name to a result."""

    def __init__(self):
        self.answers, self.calls, self.also = {}, [], {}
        self.gate = threading.Event()
        self.gate.set()

    def run(self, servers, options, report, cancel):
        self.options = options
        self.calls.append((sorted(s.hostname for s in servers), options.quick))
        while not self.gate.wait(0.01):
            if cancel.is_set():
                return
        for server in servers:
            status, ping, speed, seen = self.answers.get(server.hostname, (OFFLINE, None, 0, ""))
            report(server, TestResult(
                time=time.time(), status=status, ping=ping, speed=speed, country=seen,
                services={**seen_in(seen), **self.also}))


GOOD = {"vpn1": (OK, 130, 12, "JP"), "vpn2": (OK, 140, 50, "KR"), "vpn3": (OK, 150, 60, "JP"),
        "vpn4": (OK, 100, 1, "JP")}


@pytest.fixture
def fake(monkeypatch):
    fake = FakeTester()
    fake.answers = dict(GOOD)
    monkeypatch.setattr(tester, "run", fake.run)
    return fake


@pytest.fixture
def win(app, tmp_path, servers, monkeypatch, fake):
    FakeProcess.made = []
    made = []  # The window, which decides what address websites see.
    monkeypatch.setattr(engine, "VpnProcess", FakeProcess)
    monkeypatch.setattr(engine, "find_openvpn", lambda: "openvpn")
    monkeypatch.setattr(updates, "check", lambda: None)
    monkeypatch.setattr(system, "is_admin", lambda: True)
    for name in ("set_dns", "unset_dns"):  # No test may change this computer.
        monkeypatch.setattr(unix, name, lambda *a: None)
    monkeypatch.setattr(netcheck, "current_address",
                        lambda *a: netcheck.PublicAddress(
                            "192.0.2.9" if made[0].state == engine.CONNECTED else "192.0.2.1", "JP"))
    monkeypatch.setattr(services, "ask_all",
                        lambda wanted: {s.key: (netflix.FULL, "JP") for s in wanted})
    monkeypatch.setattr(QMessageBox, "warning", lambda *a: None)
    kept = Storage(tmp_path)
    kept.settings.language = "en"
    win = window.MainWindow(kept)
    made.append(win)
    win._set_servers(servers)
    win.show()
    yield win
    win._attempt += 1  # Ignore whatever is still on its way.
    win._process = win._cancel = None
    win.close()
    win._test_number += 1
    for _ in range(2):  # Nobody will be left to hear how the work in the background went.
        for job in list(Background._active):
            job._done = job._failed = lambda _: None
            job.blockSignals(True)
        QApplication.processEvents()  # What was already on its way.
    Background._active.clear()
    win.deleteLater()
    free()


def free():
    """Really delete closed windows, which otherwise only happens in a running application. Each
    one left would make every change of the look slower."""
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete.value)


def until(condition):
    deadline = time.monotonic() + 5
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        QTest.qWait(10)


def choose(win, code):
    box = win.simple.country_box
    box.setCurrentIndex(box.findData(code))
    box.activated.emit(box.currentIndex())


def offered(win):
    return [card.server.hostname for card in win.simple.cards if card.isVisible()]


def marks(card):
    return [text.text() for text in card.services.labels if text.isVisible()]


def run_test(win, code="JP"):
    choose(win, code)
    until(lambda: win._cancel is None)


def connect(win):
    run_test(win)
    win.simple.cards[0].button.click()
    until(lambda: FakeProcess.made and FakeProcess.made[0].started)
    return FakeProcess.made[0]


class Firewall:
    def __init__(self):
        self.address, self.calls, self.rule, self.leaky = "192.168.1.5", [], False, False

    def block(self, servers, tunnel="", programs=(), around=False):
        self.calls.append(("block", list(servers), tunnel, *programs))
        self.around = around
        self.rule = True

    def remove(self):
        self.calls.append(("remove",))
        self.rule = False


@pytest.fixture
def firewall(win, monkeypatch):
    wall = Firewall()
    for name in ("block", "remove"):
        monkeypatch.setattr(killswitch, name, getattr(wall, name))
    monkeypatch.setattr(killswitch, "local_address", lambda: wall.address)
    monkeypatch.setattr(killswitch, "leaks", lambda home: wall.calls.append(
        ("leaks", home)) or wall.leaky)
    monkeypatch.setattr(killswitch, "exists", lambda: wall.rule)
    win.storage.settings.kill_switch = True
    return wall


def connect_blocked(win, wall):
    process = connect(win)
    wall.address = "10.211.1.9"  # Now through the VPN.
    process.on_state(engine.CONNECTED, "")
    until(lambda: win.blocking)
    return process
