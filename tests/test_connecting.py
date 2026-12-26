import threading

import pytest
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QMessageBox

from immersionvpn import (
    connecting, engine, killswitch, netcheck, services, system, updates, window,
)


from desk import (  # noqa: F401
    FakeProcess, app, choose, connect, connect_blocked, fake, firewall, offered, run_test, until,
    win,
)


# -- connecting ---------------------------------------------------------------

def test_connect_check_and_disconnect(win):
    process = connect(win)
    assert win.simple.status.text() == "Connecting to Japan…"
    assert win.simple.disconnect_button.text() == "Cancel"
    process.on_state(engine.CONNECTED, "")
    until(lambda: win.services)
    assert win.simple.status.text() == "You are in Japan"
    assert "192.0.2.9" in win.simple.where.text()
    shown = [text.text() for text in win.simple.services.labels]
    assert shown[:2] == ["Netflix", "✓  Likely works"] and len(shown) == 6
    assert not win.advanced.test_button.isEnabled()  # It would test the VPN.
    win.simple.disconnect_button.click()
    until(lambda: win._process is None)
    assert offered(win)


def test_warns_when_address_did_not_change(win, monkeypatch):
    monkeypatch.setattr(netcheck, "current_address",
                        lambda *a: netcheck.PublicAddress("192.0.2.1", "US"))
    connect(win).on_state(engine.CONNECTED, "")
    until(lambda: win.checked)
    assert "problem" in win.simple.status.text() and "normal address" in win.simple.where.text()
    # A service's answer now would be about the user's own connection.
    win.check_services()
    assert not win.checking_services and not win.simple.services_button.isVisible()


def test_something_moves_until_the_connection_is_ready(win, monkeypatch):
    gate = threading.Event()
    monkeypatch.setattr(services, "ask_all", lambda wanted: gate.wait(5) and {})
    process = connect(win)
    spinner = win.simple.spinner
    for state in (engine.CONNECTING, engine.CONNECTED):
        process.on_state(state, "")
        until(lambda: win.state == state)
        angle = spinner.angle
        until(lambda: spinner.angle != angle)
        assert spinner.isVisible()
    until(lambda: win.checking_services)  # Still turning while the services are asked.
    assert spinner.isVisible()
    gate.set()
    until(lambda: not win._is_busy())
    angle = spinner.angle
    QTest.qWait(60)
    assert not spinner.isVisible() and spinner.angle == angle  # And it costs nothing then.


def test_a_chosen_server_is_never_swapped_for_another(win):
    connect(win).on_state(engine.FAILED, "It broke.")
    until(lambda: win._process is None)
    assert len(FakeProcess.made) == 1 and win.simple.message.text() == "It broke."


def test_connecting_abandons_a_running_test(win, fake, servers):
    fake.gate.clear()
    choose(win, "JP")
    win.connect_to(servers[1])
    assert win._cancel is None and win.connected_server is servers[1]
    fake.gate.set()
    QTest.qWait(80)
    assert win.storage.results == {}  # Late answers could be about the VPN.


def test_late_messages_from_an_old_attempt_are_ignored(win, servers):
    win.connect_to(servers[0])
    win.disconnect_vpn()  # Before OpenVPN was even started.
    assert win._process is None and not FakeProcess.made
    process = connect(win)
    win.disconnect_vpn()
    until(lambda: win._process is None)
    win.connect_to(servers[0])
    until(lambda: len(FakeProcess.made) == 2)
    process.on_state(engine.FAILED, "old")
    QTest.qWait(50)
    assert win.state == engine.CONNECTING


def test_lost_connection(win):
    win.storage.settings.reconnect = False
    process = connect(win)
    process.on_state(engine.CONNECTED, "")
    until(lambda: win.verified)
    process.on_state(engine.FAILED, engine.LOST)
    until(lambda: win._process is None)
    win.storage.settings.reconnect = True
    win.simple.cards[0].button.click()
    until(lambda: len(FakeProcess.made) == 2)
    FakeProcess.made[1].on_state(engine.CONNECTED, "")
    FakeProcess.made[1].on_state(engine.FAILED, engine.LOST)
    until(lambda: len(FakeProcess.made) == 3)
    assert win.connected_server.hostname == "vpn1"


def test_a_hidden_window_says_when_connecting_again_fails(win, monkeypatch):
    said = []
    monkeypatch.setattr(type(win.tray), "usable", property(lambda self: True))
    monkeypatch.setattr(win.tray, "say", lambda title, text: said.append(text))
    process = connect(win)
    process.on_state(engine.CONNECTED, "")
    until(lambda: win.verified)
    win.hide()
    process.on_state(engine.FAILED, engine.LOST)
    until(lambda: len(FakeProcess.made) == 2)
    assert "Reconnecting" in said[-1]
    while win._process:
        made = len(FakeProcess.made)
        FakeProcess.made[-1].on_state(engine.FAILED, "It did not answer.")
        until(lambda: win._process is None or len(FakeProcess.made) > made)
    assert "no longer going through the VPN" in said[-1]


def test_closing_while_connected_stops_the_vpn_first(win, monkeypatch):
    quits, stopped = [], []
    monkeypatch.setattr(QApplication, "exit", lambda: quits.append(True))
    connect(win)
    real = FakeProcess.stop
    monkeypatch.setattr(FakeProcess, "stop",
                        lambda self, wait=0: stopped.append(len(quits)) or real(self))
    win.close()
    until(lambda: quits)
    assert stopped[0] == 0 and not win.isVisible()


# -- kill switch --------------------------------------------------------------

def test_kill_switch_blocks_after_a_drop_until_unblocked(win, firewall):
    win.storage.settings.reconnect = False
    connect_blocked(win, firewall)
    server = win.connected_server.ip
    assert firewall.calls == [("block", [server], "10.211.1.9"), ("leaks", "192.168.1.5")]
    assert not win.block_bar.isVisibleTo(win)
    FakeProcess.made[0].on_state(engine.FAILED, engine.LOST)
    until(lambda: win._process is None)
    assert win.blocking and firewall.rule and win.block_bar.isVisibleTo(win)
    win.unblock()
    until(lambda: not firewall.rule)
    assert not win.blocking and not win.block_bar.isVisibleTo(win)


def test_kill_switch_lets_only_the_next_server_through(win, firewall):
    win.storage.settings.reconnect = True
    connect_blocked(win, firewall)
    FakeProcess.made[0].on_state(engine.FAILED, engine.LOST)
    until(lambda: len(FakeProcess.made) == 2 and FakeProcess.made[1].started)
    assert firewall.calls[-1] == ("block", [win.connected_server.ip], "")
    firewall.address = "10.211.7.7"
    FakeProcess.made[1].on_state(engine.CONNECTED, "")
    until(lambda: firewall.calls[-1] == ("leaks", "192.168.1.5"))  # The home address is kept.
    assert firewall.calls[-2] == ("block", [win.connected_server.ip], "10.211.7.7")


def test_disconnecting_or_closing_ends_the_kill_switch(win, firewall, monkeypatch):
    connect_blocked(win, firewall)
    win.disconnect_vpn()
    until(lambda: not firewall.rule)
    assert not win.blocking
    monkeypatch.setattr(QApplication, "exit", lambda: None)
    firewall.address = "192.168.1.5"
    win.simple.cards[0].button.click()
    until(lambda: len(FakeProcess.made) == 2 and FakeProcess.made[1].started)
    firewall.address = "10.211.1.9"
    FakeProcess.made[1].on_state(engine.CONNECTED, "")
    until(lambda: win.blocking)
    firewall.calls.clear()
    win.close()
    until(lambda: ("remove",) in firewall.calls)


@pytest.mark.parametrize("reconnect", [True, False])
def test_a_drop_while_the_kill_switch_is_put_in_place(win, firewall, monkeypatch, reconnect):
    checked, asked = threading.Event(), []
    monkeypatch.setattr(killswitch, "leaks", lambda home: checked.wait(5) and False)
    win.storage.settings.reconnect = reconnect
    process = connect(win)
    firewall.address = "10.211.1.9"
    process.on_state(engine.CONNECTED, "")
    until(lambda: firewall.rule and win.verified)
    monkeypatch.setattr(netcheck, "current_address", lambda *a: asked.append(a))
    process.on_state(engine.FAILED, engine.LOST)
    if reconnect:  # The next server is let through, and nobody is asked over a blocked line.
        until(lambda: len(FakeProcess.made) == 2 and FakeProcess.made[1].started)
        assert firewall.calls[-1] == ("block", [win.connected_server.ip], "") and not asked
    checked.set()
    until(lambda: win.blocking)
    assert firewall.rule and win.block_bar.isVisibleTo(win) is not reconnect


def test_a_silent_server_is_given_up_sooner_if_others_wait(win):
    connect(win)
    waits = []
    real = win.rights.vpn
    win.rights.vpn = lambda *a, **kw: waits.append(kw["seconds"]) or real(*a, **kw)
    win.disconnect_vpn()
    until(lambda: not win._process)
    one, two = win.servers[0], win.servers[2]
    win._start_connection([one, two])
    win.disconnect_vpn()
    until(lambda: not win._process)
    win._start_connection([one])
    assert waits == [20, 40]


def test_closing_while_the_kill_switch_is_put_in_place_removes_it(win, firewall, monkeypatch):
    quits, checked = [], threading.Event()
    monkeypatch.setattr(QApplication, "exit", lambda: quits.append(True))
    monkeypatch.setattr(killswitch, "leaks", lambda home: checked.wait(5) and False)
    process = connect(win)
    firewall.address = "10.211.1.9"
    process.on_state(engine.CONNECTED, "")
    until(lambda: firewall.rule)
    assert not win.blocking  # Not known to work yet, but it blocks.
    win.quit()
    until(lambda: quits)
    assert not firewall.rule
    checked.set()


def test_a_kill_switch_that_leaks_is_turned_off_and_said(win, firewall, monkeypatch):
    said = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a: said.append(a[2]))
    firewall.leaky = True
    process = connect(win)
    firewall.address = "10.211.1.9"
    process.on_state(engine.CONNECTED, "")
    until(lambda: said)
    assert "did not block" in said[0] and not win.blocking


def test_kill_switch_needs_to_tell_the_vpn_apart(win, firewall, monkeypatch):
    said = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a: said.append(a[2]))
    process = connect(win)
    process.on_state(engine.CONNECTED, "")  # Still the home address: nothing to tell apart.
    until(lambda: said)
    assert "could not tell" in said[0] and not firewall.rule and not win.blocking


def test_an_old_block_is_cleared_at_start(win, firewall, monkeypatch):
    firewall.rule = True
    win._check_at_start()
    until(lambda: not firewall.rule)
    assert not win.blocked_before
    firewall.rule = True
    monkeypatch.setattr(system, "is_admin", lambda: False)  # It cannot be removed.
    win._check_at_start()
    until(lambda: win.blocked_before)
    assert win.block_bar.isVisibleTo(win) and "earlier session" in win.block_text.text()


# -- updates ------------------------------------------------------------------

PAGE = "https://github.com/SevenStop/immersion-vpn/releases/tag/v9.0.0"


def test_a_new_version_is_offered_and_survives_a_new_language(win, monkeypatch):
    opened = []
    monkeypatch.setattr(window.QDesktopServices, "openUrl", lambda url: opened.append(url))
    assert not win.update_button.isVisibleTo(win)
    win._found_release(updates.Release("9.0.0", PAGE))
    assert win.update_button.isVisibleTo(win) and "9.0.0" in win.update_button.text()
    win._build()
    assert not win.update_button.isHidden()  # The rebuilt window is not shown in tests.
    win.update_button.click()  # Run from the source code: it cannot replace itself.
    assert [url.toString() for url in opened] == [PAGE]


@pytest.mark.parametrize("portable", [False, True])
def test_an_update_is_installed_from_inside_the_app(win, monkeypatch, portable):
    monkeypatch.setattr(system, "WINDOWS", True)
    setup = updates.Asset("ImmersionVPN-Setup-9.0.0.exe", "u", "0" * 64, 10)
    small = updates.Asset("ImmersionVPN-Portable-9.0.0.exe", "u", "0" * 64, 10)
    win._found_release(updates.Release("9.0.0", PAGE, "Notes", (setup, small)))
    done, closed = [], []
    monkeypatch.setattr(updates, "can_install", lambda: True)
    monkeypatch.setattr(updates, "is_portable", lambda: portable)
    monkeypatch.setattr(QMessageBox, "exec", lambda box: box.setProperty(
        "asked", box.text()) or [b for b in box.buttons() if b.text() == "Update now"][0].click())
    monkeypatch.setattr(updates, "download", lambda asset, report: (
        done.append(("download", asset.name)), report(5), b"data")[-1])
    monkeypatch.setattr(updates, "run_installer",
                        lambda data, folder: done.append(("installer", data)))
    monkeypatch.setattr(updates, "replace_portable",
                        lambda data: done.append(("replace", data)) or "new.exe")
    monkeypatch.setattr(updates, "start", lambda program: done.append(("start", program)))
    monkeypatch.setattr(win, "close", lambda: closed.append(True))
    win.update_button.click()
    until(lambda: closed)
    if portable:
        assert done == [("download", small.name), ("replace", b"data"), ("start", "new.exe")]
    else:
        assert done == [("download", setup.name), ("installer", b"data")]


def test_a_failed_update_says_so_and_keeps_the_app(win, monkeypatch):
    monkeypatch.setattr(system, "WINDOWS", True)
    setup = updates.Asset("ImmersionVPN-Setup-9.0.0.exe", "u", "0" * 64, 10)
    win._found_release(updates.Release("9.0.0", PAGE, "", (setup,)))
    said, closed = [], []
    monkeypatch.setattr(updates, "can_install", lambda: True)
    monkeypatch.setattr(updates, "is_portable", lambda: False)
    monkeypatch.setattr(QMessageBox, "exec", lambda box: [
        b for b in box.buttons() if b.text() == "Update now"][0].click())
    monkeypatch.setattr(QMessageBox, "warning", lambda *a: said.append(a[2]))

    def fail(asset, report):
        raise updates.UpdateError(updates.NOT_DOWNLOADED)

    monkeypatch.setattr(updates, "download", fail)
    monkeypatch.setattr(win, "close", lambda: closed.append(True))
    win.update_button.click()
    until(lambda: said)
    assert "could not be downloaded" in said[0] and not closed


def test_updates_are_not_asked_for_when_turned_off(win, monkeypatch):
    asked = []
    monkeypatch.setattr(updates, "check", lambda: asked.append(1))
    win.storage.settings.check_updates = False
    win._check_at_start()
    QTest.qWait(50)
    assert not asked


def test_a_server_that_stays_silent_is_left_for_the_next(win, monkeypatch):
    monkeypatch.setattr(netcheck, "current_address", lambda *a: None)
    run_test(win)
    win.choose_for_me()
    until(lambda: FakeProcess.made and FakeProcess.made[0].started)
    first, waiting = win.connected_server, len(win._fallbacks)
    assert waiting
    FakeProcess.made[0].on_state(engine.CONNECTED, "")
    until(lambda: len(FakeProcess.made) == 2 and FakeProcess.made[1].started)
    assert win.connected_server != first and len(win._fallbacks) == waiting - 1
    # Once one works, a later loss must not go back to this list.
    monkeypatch.setattr(netcheck, "current_address",
                        lambda *a: netcheck.PublicAddress("192.0.2.9", "JP"))
    FakeProcess.made[1].on_state(engine.CONNECTED, "")
    until(lambda: win.checked)
    assert win._fallbacks == [] and win.state == engine.CONNECTED


def test_a_silent_server_the_user_chose_is_asked_again(win, monkeypatch):
    monkeypatch.setattr(connecting, "SILENT_SECONDS", 0.05)
    monkeypatch.setattr(netcheck, "current_address", lambda *a: None)
    connect(win).on_state(engine.CONNECTED, "")
    until(lambda: win.checked)
    assert "No internet" in win._connection_detail()[0] and len(FakeProcess.made) == 1
    win.home_address = netcheck.PublicAddress("192.0.2.1", "US")
    monkeypatch.setattr(netcheck, "current_address",
                        lambda *a: netcheck.PublicAddress("192.0.2.9", "JP"))
    until(lambda: win.verified)


def test_the_user_can_end_it_while_a_silent_server_is_left(win, monkeypatch):
    monkeypatch.setattr(netcheck, "current_address", lambda *a: None)
    run_test(win)
    win.choose_for_me()
    until(lambda: FakeProcess.made and FakeProcess.made[0].started)
    win.disconnect_vpn()
    until(lambda: win._process is None)
    assert len(FakeProcess.made) == 1
