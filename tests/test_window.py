import csv
import dataclasses
import threading
import time

import pytest
from conftest import profile
from PyQt6.QtCore import Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QLabel, QMessageBox

from immersionvpn import (
    advanced, dialogs, engine, i18n, netcheck, netflix, services, theme, tor, window,
)
from immersionvpn.dialogs import SettingsDialog
from immersionvpn.storage import FULL_UP, LANGUAGES, OFFLINE, OK, Storage, TestResult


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

    def __init__(self, binary, config, on_state, on_log=None, timeout=0, refusals=0):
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
    monkeypatch.setattr(window.tester, "run", fake.run)
    return fake


@pytest.fixture
def win(app, tmp_path, servers, monkeypatch, fake):
    FakeProcess.made = []
    addresses = iter(["192.0.2.1", "192.0.2.9"] * 5)
    monkeypatch.setattr(window.engine, "VpnProcess", FakeProcess)
    monkeypatch.setattr(window.engine, "find_openvpn", lambda: "openvpn")
    monkeypatch.setattr(window.updates, "check", lambda: None)
    monkeypatch.setattr(window.system, "is_admin", lambda: True)
    monkeypatch.setattr(window.netcheck, "current_address",
                        lambda *a: netcheck.PublicAddress(next(addresses), "JP"))
    monkeypatch.setattr(window.services, "ask_all",
                        lambda wanted: {s.key: (netflix.FULL, "JP") for s in wanted})
    monkeypatch.setattr(QMessageBox, "warning", lambda *a: None)
    kept = Storage(tmp_path)
    kept.settings.language = "en"
    win = window.MainWindow(kept)
    win._set_servers(servers)
    win.show()
    yield win
    win._attempt += 1  # Ignore whatever is still on its way.
    win._process = win._cancel = None
    win.close()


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


# -- the simple screen --------------------------------------------------------

def test_choosing_a_country_tests_it_and_offers_the_best(win, fake):
    assert fake.calls == [] and "Choose a country" in win.simple.message.text()
    run_test(win)
    assert fake.calls == [(["vpn1", "vpn3", "vpn4"], True)]
    assert offered(win) == ["vpn3", "vpn1", "vpn4"]
    first = win.simple.cards[0]
    assert first.title.text() == "Very fast · 60 Mbps" and first.button.isEnabled()
    assert marks(first) == ["✓ Netflix", "✓ Disney+", "✓ Prime Video"]


def test_choices_cannot_be_clicked_until_they_stop_moving(win, fake):
    fake.gate.clear()
    choose(win, "JP")
    assert win.simple.progress.isVisible() and win.simple.again_button.text() == "Stop"
    win.storage.add_result(win.servers[0].key, TestResult(
        time=time.time(), status=OK, ping=9, services=seen_in("JP")))
    win.refresh()
    assert offered(win) == ["vpn1"] and not win.simple.cards[0].button.isEnabled()
    win.simple.again_button.click()
    until(lambda: win._cancel is None)
    assert win.simple.cards[0].button.isEnabled()


def test_servers_that_work_with_more_services_come_first(win, fake):
    fake.answers.update(vpn3=(OK, 5, 99, "US"), vpn4=(FULL_UP, 5, 0, ""))
    run_test(win)
    assert offered(win) == ["vpn1", "vpn3"]
    second = win.simple.cards[1]
    assert marks(second) == ["✕ Netflix", "✕ Disney+", "✕ Prime Video"]
    assert "another country" in second.services.labels[0].toolTip()


def test_local_services_stay_out_of_the_simple_view(win, fake):
    run_test(win)
    win.storage.results[win.servers[0].key].services["unext"] = [netflix.FULL, ""]
    win.refresh()
    assert all(len(marks(card)) == 3 for card in win.simple.cards)


def test_says_so_when_nothing_works(win, fake):
    fake.answers = {}
    run_test(win)
    assert offered(win) == [] and "No working server" in win.simple.message.text()


def test_switching_country_during_a_test_starts_over(win, fake):
    fake.gate.clear()
    choose(win, "JP")
    until(lambda: fake.calls)
    choose(win, "KR")
    until(lambda: len(fake.calls) == 2)
    fake.gate.set()
    until(lambda: win._cancel is None)
    assert fake.calls[1] == (["vpn2"], True) and offered(win) == ["vpn2"]


def test_fresh_answers_are_reused(win, fake):
    run_test(win)
    run_test(win, "KR")
    run_test(win, "JP")
    assert len(fake.calls) == 2 and offered(win)
    win.simple.again_button.click()
    until(lambda: len(fake.calls) == 3 and win._cancel is None)


def test_a_new_list_only_adds_untested_servers(win, fake, servers):
    fake.answers = {"vpn1": GOOD["vpn1"]}
    win._set_servers([servers[0]])
    run_test(win)
    win._set_servers(servers)
    until(lambda: win._cancel is None)
    assert fake.calls[-1] == (["vpn3", "vpn4"], True)
    win._set_servers(servers)
    assert win._cancel is None and len(fake.calls) == 2


def tick(win, key):
    win.simple.service_boxes[key].click()


MAJOR = [service.key for service in services.MAJOR]


def add_services(win, monkeypatch, *keys, remove=()):
    """Choose in the settings which extra services the main screen offers."""
    def use(dialog):
        for key, box in dialog.services.items():
            box.setChecked((key in keys or key in MAJOR) and key not in remove)
        dialog._save()
        return True

    monkeypatch.setattr(SettingsDialog, "exec", use)
    win.open_settings()


def test_three_services_are_ticked_at_first(win):
    boxes = win.simple.service_boxes
    assert list(boxes) == ["netflix", "disney", "prime"]
    assert all(box.isChecked() for box in boxes.values())


def test_unticking_a_service_changes_the_order_at_once(win, fake):
    run_test(win)
    win.storage.results[win.servers[2].key].services["disney"] = [netflix.BLOCKED, ""]
    win.refresh()
    assert offered(win)[0] == "vpn1"
    tick(win, "disney")
    assert offered(win)[0] == "vpn3"
    assert marks(win.simple.cards[0]) == ["✓ Netflix", "✓ Prime Video"]
    QTest.qWait(700)
    assert len(fake.calls) == 1  # Everything needed was already known.
    assert Storage(win.storage.folder).settings.services == ["netflix", "prime"]
    tick(win, "disney")
    QTest.qWait(700)
    assert len(fake.calls) == 1 and offered(win)[0] == "vpn1"


def test_nothing_has_to_be_ticked(win, fake):
    for key in ("netflix", "disney", "prime"):
        tick(win, key)
    run_test(win)
    assert offered(win) == ["vpn3", "vpn1", "vpn4"] and marks(win.simple.cards[0]) == []


def test_a_service_added_in_the_settings_is_tested(win, fake, monkeypatch):
    run_test(win)
    fake.also = {"unext": [netflix.FULL, ""]}
    add_services(win, monkeypatch, "unext")
    assert win.simple.service_boxes["unext"].isChecked()
    until(lambda: len(fake.calls) == 2 and win._cancel is None and offered(win))
    assert "unext" in [s.key for s in fake.options.services]
    assert marks(win.simple.cards[0])[-1] == "✓ U-NEXT"
    choose(win, "KR")  # It does not exist there, so it has no say.
    until(lambda: len(fake.calls) == 3 and win._cancel is None)
    assert not win.simple.service_boxes["unext"].isEnabled() and offered(win) == ["vpn2"]
    add_services(win, monkeypatch)
    assert "unext" not in win.simple.service_boxes
    assert win.storage.settings.services == ["netflix", "disney", "prime"]


def test_ticking_during_a_test_starts_over_once(win, fake):
    tick(win, "netflix"), tick(win, "disney")
    fake.gate.clear()
    choose(win, "JP")
    until(lambda: fake.calls)
    tick(win, "netflix"), tick(win, "disney")
    until(lambda: len(fake.calls) == 2)
    fake.gate.set()
    until(lambda: win._cancel is None)
    assert len(fake.calls) == 2 and len(fake.options.services) == 3


def test_choosing_for_the_user_goes_where_the_services_are(win, fake, monkeypatch):
    fake.also = {"unext": [netflix.FULL, ""]}
    add_services(win, monkeypatch, "unext")
    win.simple.choose_button.click()
    until(lambda: win._process is not None)
    assert fake.calls == [(["vpn1", "vpn3", "vpn4"], True)]


def test_choosing_survives_a_changed_tick(win, fake):
    tick(win, "disney")
    fake.gate.clear()
    choose(win, "JP")
    until(lambda: fake.calls)
    tick(win, "disney")
    win.simple.choose_button.click()
    until(lambda: len(fake.calls) == 2)
    fake.gate.set()
    until(lambda: win._process is not None)


def test_restored_defaults_undo_the_main_screens_choice(win):
    win.storage.settings.extra_services = ["unext"]
    win.storage.settings.services = ["unext"]
    dialog = SettingsDialog(win.storage, win)
    dialog._defaults()
    dialog._save()
    assert win.storage.settings.services == ["netflix", "disney", "prime"]
    assert win.storage.settings.extra_services == []


def test_restored_defaults_bring_back_the_main_services(win):
    win.storage.settings.removed_services = ["netflix", "prime"]
    win.storage.settings.services = ["disney"]
    dialog = SettingsDialog(win.storage, win)
    assert not dialog.services["netflix"].isChecked() and dialog.services["disney"].isChecked()
    dialog._defaults()
    dialog._save()
    assert win.storage.settings.removed_services == []
    assert win.storage.settings.services == MAJOR


def offered_columns(win):
    table = win.advanced.table
    return [c.key for n, c in enumerate(advanced.COLUMNS) if c.key in services.ALL
            and not table.isColumnHidden(n)]


def test_main_services_can_be_removed_and_columns_follow(win, fake, monkeypatch, tmp_path):
    assert offered_columns(win) == MAJOR
    add_services(win, monkeypatch, "unext", "abema", remove=["netflix"])
    settings = win.storage.settings
    assert settings.removed_services == ["netflix"]
    assert sorted(settings.extra_services) == ["abema", "unext"]
    assert "netflix" not in settings.services and {"unext", "abema"} <= set(settings.services)
    assert "netflix" not in win.simple.service_boxes and "unext" in win.simple.service_boxes
    assert set(offered_columns(win)) == {"disney", "prime", "unext", "abema"}
    win.set_advanced(True)
    win.advanced.test_button.click()
    until(lambda: win._cancel is None)
    tested = {s.key for s in (*fake.options.services, *fake.options.also)}
    assert "netflix" not in tested and {"disney", "prime", "unext", "abema"} <= tested
    path = tmp_path / "servers.csv"
    win.advanced.export_csv(str(path))
    with open(path, encoding="utf-8-sig") as file:
        titles = next(csv.reader(file))
    assert "Netflix" not in titles and "U-NEXT" in titles and "Local services" in titles
    add_services(win, monkeypatch)
    assert offered_columns(win) == MAJOR and settings.removed_services == []
    assert "netflix" in settings.services


def test_a_new_service_is_ticked_only_where_it_is_offered(win, fake, monkeypatch):
    choose(win, "KR")
    add_services(win, monkeypatch, "abema", "kbs")
    assert "kbs" in win.storage.settings.services
    assert "abema" not in win.storage.settings.services  # Japan only.
    assert not win.simple.service_boxes["abema"].isEnabled()


def test_every_service_can_be_taken_off(win, fake, monkeypatch):
    add_services(win, monkeypatch, remove=MAJOR)
    assert win.storage.settings.services == [] and not win.simple.service_boxes
    assert not any(isinstance(w, QLabel) and w.text() == "Should work with:"
                   for w in win.simple.findChildren(QLabel))
    assert offered_columns(win) == []
    win.simple.choose_button.click()  # Still finds a server by speed alone.
    until(lambda: win._process is not None)


def test_a_hidden_service_column_stays_hidden_when_it_comes_back(win, monkeypatch):
    adv = win.advanced
    adv._show_column(advanced.COLUMNS.index(
        next(c for c in advanced.COLUMNS if c.key == "prime")), False)
    add_services(win, monkeypatch, remove=["prime"])
    assert "prime" in win.storage.settings.hidden_columns
    add_services(win, monkeypatch)
    assert "prime" not in offered_columns(win)


def test_services_of_other_countries_say_why_they_are_empty(win, monkeypatch, servers):
    add_services(win, monkeypatch, "abema", "cw")
    win.set_advanced(True)
    adv = win.advanced
    adv.offline_box.setChecked(False)
    columns = [c.key for c in advanced.COLUMNS]
    row = names(win).index("vpn1")
    index = adv.model.index(row, columns.index("cw"))
    assert index.data() == "–"
    assert "not offered" in adv.model.data(index, Qt.ItemDataRole.ToolTipRole)


# -- choose for me ------------------------------------------------------------

def test_choosing_for_the_user_uses_known_answers(win):
    run_test(win)
    win.simple.choose_button.click()
    assert win.connected_server.hostname == "vpn3"
    assert [s.hostname for s in win._fallbacks] == ["vpn1", "vpn4"]
    assert FakeProcess.made[0].refusals  # So a full server does not hold things up.


def test_choosing_for_the_user_waits_for_the_running_test(win, fake):
    fake.gate.clear()
    choose(win, "JP")
    win.simple.choose_button.click()
    assert "Finding" in win.simple.message.text() and win._process is None
    fake.gate.set()
    until(lambda: win._process is not None)
    assert win.connected_server.hostname == "vpn3"


def test_choosing_for_the_user_without_a_country_tests_everywhere_but_home(win, fake):
    win.home_address = netcheck.PublicAddress("192.0.2.1", "KR")
    win.simple.choose_button.click()
    until(lambda: win._process is not None)
    assert fake.calls == [(["vpn1", "vpn3", "vpn4"], True)]


def test_choosing_for_the_user_can_be_stopped(win, fake):
    fake.gate.clear()
    win.simple.choose_button.click()
    win.simple.again_button.click()
    until(lambda: win._cancel is None)
    QTest.qWait(50)
    assert win._process is None and win.simple.choose_button.isEnabled()


def test_choosing_for_the_user_tries_the_next_server_then_gives_up(win):
    run_test(win)
    win.simple.choose_button.click()
    for number in range(3):
        until(lambda: len(FakeProcess.made) > number and FakeProcess.made[number].started)
        FakeProcess.made[number].on_state(engine.FAILED, "The server did not respond.")
    until(lambda: win._process is None)
    assert len(FakeProcess.made) == 3
    assert win.simple.message.text() == "The server did not respond."


# -- connecting ---------------------------------------------------------------

def connect(win):
    run_test(win)
    win.simple.cards[0].button.click()
    until(lambda: FakeProcess.made and FakeProcess.made[0].started)
    return FakeProcess.made[0]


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
    monkeypatch.setattr(window.netcheck, "current_address",
                        lambda *a: netcheck.PublicAddress("192.0.2.1", "US"))
    connect(win).on_state(engine.CONNECTED, "")
    until(lambda: win.checked)
    assert "problem" in win.simple.status.text() and "normal address" in win.simple.where.text()
    # A service's answer now would be about the user's own connection.
    win.check_services()
    assert not win.checking_services and not win.simple.services_button.isVisible()


def test_something_moves_until_the_connection_is_ready(win, monkeypatch):
    gate = threading.Event()
    monkeypatch.setattr(window.services, "ask_all", lambda wanted: gate.wait(5) and {})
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
    assert win._process is None
    win.connect_to(servers[0])
    until(lambda: FakeProcess.made[1].started)
    FakeProcess.made[0].on_state(engine.FAILED, "old")
    QTest.qWait(50)
    assert win.state == engine.CONNECTING and not FakeProcess.made[0].started


def test_lost_connection(win):
    process = connect(win)
    process.on_state(engine.CONNECTED, "")
    until(lambda: win.verified)
    process.on_state(engine.FAILED, engine.LOST)
    until(lambda: win._process is None)
    win.storage.settings.auto_reconnect = True
    win.simple.cards[0].button.click()
    until(lambda: FakeProcess.made[1].started)
    FakeProcess.made[1].on_state(engine.CONNECTED, "")
    FakeProcess.made[1].on_state(engine.FAILED, engine.LOST)
    until(lambda: len(FakeProcess.made) == 3)
    assert win.connected_server.hostname == "vpn1"


def test_closing_while_connected_stops_the_vpn_first(win, monkeypatch):
    quits, stopped = [], []
    monkeypatch.setattr(QApplication, "quit", lambda: quits.append(True))
    connect(win)
    monkeypatch.setattr(FakeProcess, "stop", lambda self, wait=0: stopped.append(wait) or True)
    win.close()
    until(lambda: quits)
    assert stopped and stopped[0] > 0


# -- the advanced screen ------------------------------------------------------

def names(win):
    return [server.hostname for server in win.advanced.model.rows]


@pytest.fixture
def adv(win, fake):
    fake.answers["vpn4"] = (OFFLINE, None, 0, "")
    win.set_advanced(True)
    win.advanced.test_button.click()
    until(lambda: win._cancel is None)
    return win.advanced


def test_advanced_test_is_thorough(win, adv, fake):
    assert fake.calls == [(["vpn1", "vpn2", "vpn3", "vpn4"], False)]


def test_filters(win, adv):
    assert set(names(win)) == {"vpn1", "vpn2", "vpn3"}
    adv.offline_box.setChecked(False)
    assert "vpn4" in names(win)
    adv.search_box.setText("korea")
    assert names(win) == ["vpn2"]
    adv.search_box.clear()
    adv.numbers["min_speed"].setValue(50)
    assert set(names(win)) == {"vpn2", "vpn3"}
    adv.numbers["min_speed"].setValue(0)
    adv.protocol_box.setCurrentIndex(adv.protocol_box.findData("udp"))
    assert names(win) == [] and adv.empty.isVisible() and not adv.best_button.isEnabled()


def test_filter_by_service(win, adv, servers):
    win.storage.results[servers[0].key].services["unext"] = [netflix.FULL, ""]
    win.storage.results[servers[2].key].services["disney"] = [netflix.BLOCKED, ""]
    adv.service_menu.actions_by_key["unext"].trigger()
    assert names(win) == ["vpn1"]
    adv.service_menu.actions_by_key["disney"].trigger()
    assert names(win) == ["vpn1"] and adv.match_box.isVisible()  # Both at once.
    adv.match_box.setCurrentIndex(1)
    assert set(names(win)) == {"vpn1", "vpn2"}  # Either of them.
    adv.service_menu.actions_by_key["unext"].trigger()
    assert set(names(win)) == {"vpn1", "vpn2"} and not adv.match_box.isVisible()
    adv.service_menu.actions_by_key[""].trigger()  # "Any"
    assert set(names(win)) == {"vpn1", "vpn2", "vpn3"}


def test_filters_are_remembered_and_cleared(win, adv):
    adv.country_menu.actions_by_key["JP"].trigger()
    adv.country_menu.actions_by_key["KR"].trigger()
    adv.status_menu.actions_by_key[OFFLINE].trigger()  # Stronger than "Hide unusable".
    assert names(win) == ["vpn4"] and not adv.offline_box.isEnabled()
    adv.numbers["max_users"].setValue(3)
    assert names(win) == []
    again = advanced.AdvancedPage(Storage(win.storage.folder))
    assert again.filters == adv.filters and again.numbers["max_users"].value() == 3
    assert again.country_menu.ticked() == ["JP", "KR"] and again.more_button.isChecked()
    adv.clear_button.click()
    assert set(names(win)) == {"vpn1", "vpn2", "vpn3"} and not adv.clear_button.isEnabled()


def test_a_filter_for_untested_servers_says_how_to_go_on(win, adv, fake):
    adv.service_menu.actions_by_key["unext"].trigger()
    assert names(win) == [] and "Test shown servers" in adv.empty.text()
    adv.test_button.click()
    until(lambda: win._cancel is None)
    assert services.ALL["unext"] in fake.options.also  # So that the test settles it.
    adv.search_box.setText("nothing is called this")
    assert adv.empty.text() == "No servers match these filters."


def test_empty_cells_say_why(win, adv, servers):
    win.storage.results[servers[0].key] = TestResult(time.time(), FULL_UP, 20)
    win.storage.results[servers[2].key].speed = 0
    win.refresh()
    columns = [c.key for c in advanced.COLUMNS]

    def why(name, key):
        index = adv.model.index(names(win).index(name), columns.index(key))
        return adv.model.data(index), adv.model.data(index, Qt.ItemDataRole.ToolTipRole)

    for key in ("speed", "netflix", "local"):
        text, reason = why("vpn1", key)
        assert text == "–" and "every place is taken" in reason
    assert why("vpn1", "status")[0] == "Server full"
    assert "Test selected" in why("vpn3", "speed")[1]


def test_selected_servers_are_all_timed(win, adv, fake):
    win.storage.settings.speed_test_count = 1
    adv.table.selectAll()
    adv.test_selected_button.click()
    until(lambda: win._cancel is None)
    assert fake.options.speed_count == 3
    adv.test_button.click()
    until(lambda: win._cancel is None)
    assert fake.options.speed_count == 1


@pytest.mark.parametrize("language", ["en", "de", "fr", "ja"])
def test_nothing_overlaps_during_a_test(win, fake, language):
    win.storage.settings.language = language
    win._build()
    win.set_advanced(True)
    win.resize(win.minimumWidth(), 620)
    adv = win.advanced
    fake.gate.clear()
    adv.test_button.click()
    QTest.qWait(60)
    shown = [w for w in (adv.progress, adv.count, adv.cancel_button, adv.refresh_button,
                         adv.test_button, adv.test_selected_button, adv.table) if w.isVisible()]
    assert adv.progress in shown and adv.cancel_button in shown and "0" in adv.count.text()
    for number, one in enumerate(shown):
        assert adv.rect().contains(one.geometry())
        assert not any(one.geometry().intersects(other.geometry()) for other in shown[:number])
    assert win.width() == win.minimumWidth()
    fake.gate.set()
    until(lambda: win._cancel is None)


def test_local_services_are_counted_and_listed(win, adv, servers):
    result = win.storage.results[servers[0].key]
    result.services.update(unext=[netflix.FULL, ""], dmm=[services.WRONG_COUNTRY, ""])
    win.refresh()
    row = names(win).index("vpn1")
    column = [c.key for c in advanced.COLUMNS].index("local")
    assert adv.model.index(row, column).data() == "1/2"
    adv.table.selectRow(row)
    until(lambda: any("U-NEXT" == text.text() for text in adv.selected_services.labels))


def test_hidden_offline_servers_are_still_retested(win, adv, fake):
    adv.test_button.click()
    until(lambda: win._cancel is None)
    assert "vpn4" in fake.calls[-1][0]


def test_sorting_keeps_unknown_last_and_the_selection(win, adv):
    adv.offline_box.setChecked(False)
    ping = [c.key for c in advanced.COLUMNS].index("ping")
    header = adv.table.horizontalHeader()
    header.setSortIndicator(ping, Qt.SortOrder.AscendingOrder)
    assert names(win) == ["vpn1", "vpn2", "vpn3", "vpn4"]
    adv.table.selectRow(0)
    header.setSortIndicator(ping, Qt.SortOrder.DescendingOrder)
    assert names(win) == ["vpn3", "vpn2", "vpn1", "vpn4"]
    assert [s.hostname for s in adv.selected()] == ["vpn1"]
    for column in range(len(advanced.COLUMNS)):
        for order in Qt.SortOrder:
            header.setSortIndicator(column, order)
            assert len(names(win)) == 4
            for row in range(4):
                assert adv.model.index(row, 2).data() == adv.model.rows[row].hostname


def test_favourites_hidden_and_columns_are_remembered(win, adv, servers):
    adv._toggle("favourites", [servers[0]])
    adv.star_box.setChecked(True)
    assert names(win) == ["vpn1"]
    adv.star_box.setChecked(False)
    adv._toggle("hidden", [servers[0]])
    assert "vpn1" not in names(win)
    adv._show_column(4, False)
    again = Storage(win.storage.folder).settings
    assert again.favourites == again.hidden == [servers[0].key]
    assert again.hidden_columns == ["ping"]


def test_best_uses_only_shown_servers(win, adv):
    adv.search_box.setText("korea")
    adv.best_button.click()
    assert win.connected_server.hostname == "vpn2"


def test_csv_cannot_smuggle_formulas(win, adv, servers, tmp_path):
    import dataclasses

    adv.set_servers([dataclasses.replace(servers[0], operator="=HYPERLINK(1)")])
    adv.export_csv(str(tmp_path / "out.csv"))
    with open(tmp_path / "out.csv", encoding="utf-8-sig", newline="") as file:
        header, line = csv.reader(file)
    assert line[header.index("Operator")] == "'=HYPERLINK(1)"


# -- language, theme and settings ---------------------------------------------

def pick_language(win, monkeypatch, code):
    """Use the language selector in the settings, as a user would."""
    def use(dialog):
        dialog.language.setCurrentIndex(dialog.language.findData(code))
        dialog._save()
        return True

    monkeypatch.setattr(SettingsDialog, "exec", use)
    win.open_settings()


def test_every_language_can_be_selected(win, monkeypatch):
    run_test(win)
    for code in filter(None, LANGUAGES):
        pick_language(win, monkeypatch, code)
        button = win.simple.cards[0].button.text()
        assert button == i18n.load(code)["texts"].get("Connect", "Connect")
        until(lambda: offered(win))
        assert offered(win)[0] == "vpn3"  # Nothing else was lost.
        assert win.simple.country_box.currentText().startswith(i18n.load(code)["countries"]["JP"])
    assert Storage(win.storage.folder).settings.language == code


def test_the_selector_names_each_language_in_itself(win):
    box = SettingsDialog(win.storage, win).language
    shown = [box.itemText(number) for number in range(box.count())]
    assert shown[0] == "Same as this computer" and {"English", "Español", "日本語"} < set(shown)


def test_language_switch_while_connected(win, monkeypatch):
    connect(win).on_state(engine.CONNECTED, "")
    until(lambda: win.services)
    pick_language(win, monkeypatch, "ja")
    assert win.simple.status.text() == "日本につながりました"
    assert win.advanced.disconnect_button.isVisibleTo(win.advanced)


@pytest.mark.parametrize("colors", [theme.LIGHT, theme.DARK])
def test_text_is_readable_in_both_themes(colors):
    def light(color):
        values = [int(color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        r, g, b = (v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in values)
        return 0.2126 * r + 0.7152 * g + 0.0722 * b

    def contrast(a, b):
        high, low = sorted((light(a), light(b)), reverse=True)
        return (high + 0.05) / (low + 0.05)

    for text in (colors.text, colors.muted, colors.good, colors.warn, colors.bad, colors.accent):
        for behind in (colors.window, colors.surface, colors.raised):
            assert contrast(text, behind) >= 4.5, (text, behind)
    for button in (colors.action, colors.action_hover, colors.danger, colors.danger_hover):
        assert contrast("#ffffff", button) >= 4.5, button


def test_settings_dialog(win, monkeypatch):
    dialog = SettingsDialog(win.storage, win)
    dialog._boxes["parallel_tests"].setValue(20)
    dialog._boxes["leak_protection"].setChecked(False)
    dialog.theme.setCurrentIndex(dialog.theme.findData("dark"))
    dialog.dns.setText("not an address")
    dialog._save()
    assert win.storage.settings.parallel_tests == 64  # Nothing is saved half-way.
    dialog.dns.setText("9.9.9.9")
    dialog._save()
    settings = Storage(win.storage.folder).settings
    assert (settings.parallel_tests, settings.leak_protection, settings.theme, settings.dns) == (
        20, False, "dark", "9.9.9.9")
    assert "dhcp-option DNS 9.9.9.9\n" in win._config_for(win.servers[0])
    assert "block-ipv6" not in win._config_for(win.servers[0])


def test_no_label_reads_html(win):
    assert all(widget.textFormat() == Qt.TextFormat.PlainText or not widget.text()
               for widget in win.centralWidget().findChildren(QLabel))


WIREGUARD = ("[Interface]\nPrivateKey = {0}\nAddress = 10.2.0.2/32\n[Peer]\nPublicKey = {0}\n"
             "AllowedIPs = 0.0.0.0/0\nEndpoint = 198.51.100.7:51820\n").format("AAAA" * 10 + "AAA=")


def test_importing_and_removing_profiles(win, adv, fake, tmp_path, monkeypatch):
    (tmp_path / "Tokyo home.conf").write_text(WIREGUARD)
    (tmp_path / "work.ovpn").write_text(profile("203.0.113.8 443", extra="auth-user-pass"))
    (tmp_path / "bad.ovpn").write_text("remote nothing")
    fake.answers.update({"Tokyo home": (OK, 9, 9, "JP"), "work": (OK, 9, 9, "FR")})
    paths = [str(path) for path in tmp_path.iterdir() if path.suffix != ".json"]
    said = []
    monkeypatch.setattr(window.QFileDialog, "getOpenFileNames", lambda *_: (paths, ""))
    monkeypatch.setattr(QMessageBox, "warning", lambda *words: said.append(words[2]))

    def sign_in(dialog):
        dialog.username.setText("me")
        dialog.password.setText("hush")
        return 1

    monkeypatch.setattr(window.LoginDialog, "exec", sign_in)
    win.import_profiles()
    until(lambda: win._cancel is None)
    assert "bad.ovpn" in said[0] and "work" not in said[0]
    assert set(win.storage.profiles) == {"Tokyo home", "work"}
    assert win.storage.profiles["work"].password == "hush"
    own = {s.hostname: s for s in win.servers if s.source == "own"}
    assert set(own) == {"Tokyo home", "work"} == set(fake.calls[-1][0])
    assert all(s.country_code for s in own.values())  # Learned from the test.
    assert Storage(win.storage.folder).profiles == win.storage.profiles

    adv.source_menu.actions_by_key["own"].trigger()
    assert set(names(win)) == {"Tokyo home", "work"}
    monkeypatch.setattr(QMessageBox, "question",
                        lambda *_: QMessageBox.StandardButton.Yes)
    win.remove_profiles([own["work"]])
    assert names(win) == ["Tokyo home"] and list(win.storage.profiles) == ["Tokyo home"]


def test_cancelling_the_login_adds_nothing(win, tmp_path, monkeypatch):
    path = tmp_path / "work.ovpn"
    path.write_text(profile("203.0.113.8 443", extra="auth-user-pass"))
    monkeypatch.setattr(window.QFileDialog, "getOpenFileNames", lambda *_: ([str(path)], ""))
    monkeypatch.setattr(window.LoginDialog, "exec", lambda dialog: 0)
    win.import_profiles()
    assert win.storage.profiles == {} and win._cancel is None


def test_sources_are_chosen_in_the_settings(win, monkeypatch, servers):
    asked = []
    monkeypatch.setattr(window.sources, "collect", lambda storage, report: (
        asked.append(list(storage.settings.sources)),
        report(("vpngate", servers)),
        "riseup" in storage.settings.sources and report(("riseup", [dataclasses.replace(
            servers[0], hostname="paris", country_code="FR", source="riseup")]))))

    def choose(on):
        def run(dialog):
            dialog.sources["riseup"].setChecked(on)
            dialog._save()
            return 1
        monkeypatch.setattr(SettingsDialog, "exec", run)
        win.open_settings()
        until(lambda: not win._loading and win._cancel is None)

    choose(True)
    assert asked == [["riseup"]] and "paris" in [s.hostname for s in win.servers]
    choose(False)
    assert asked[-1] == [] and "paris" not in [s.hostname for s in win.servers]
    count = len(asked)
    choose(False)  # Nothing changed, so nothing is asked.
    assert len(asked) == count


def test_a_wrong_login_is_not_called_a_full_server(win, servers):
    config = dataclasses.replace(servers[0].config, needs_login=True, username="a", password="b")
    win.connected_server = dataclasses.replace(servers[0], config=config, source="own")
    win._process, win._attempt = object(), 7
    win._on_vpn_state(7, engine.FAILED, engine.REFUSED)
    assert win.problem == "The server did not accept the user name or password."


def test_wireguard_is_only_used_if_installed(win, servers, monkeypatch):
    config = dataclasses.replace(servers[0].config, proto="wireguard")
    server = dataclasses.replace(servers[0], config=config, source="own")
    asked = []
    monkeypatch.setattr(window.wireguard, "find_wireguard", lambda: None)
    monkeypatch.setattr(QMessageBox, "question", lambda *words: asked.append(words[2]))
    win.connect_to(server)
    assert "WireGuard" in asked[0] and win._process is None


# -- Tor ----------------------------------------------------------------------

class FakeTorWindow:
    made = []

    def __init__(self, folder, country, on_state):
        self.country, self.on_state, self.stopped = country, on_state, False
        FakeTorWindow.made.append(self)

    def start(self):
        self.on_state(engine.CONNECTING, "")

    def stop(self):
        self.stopped = True


def tick_tor(win, monkeypatch, answer):
    asked = []

    def use(dialog):
        dialog.tor.click()
        ticked = dialog.tor.isChecked()
        dialog._save()
        return asked.append(ticked) or True

    monkeypatch.setattr(dialogs, "confirm_tor", lambda parent: asked.append("warned") or answer)
    monkeypatch.setattr(window.SettingsDialog, "exec", use)
    monkeypatch.setattr(win, "load_servers", lambda: None)
    win.open_settings()
    return asked


def test_tor_warns_before_it_can_be_used(win, monkeypatch):
    FakeTorWindow.made = []
    monkeypatch.setattr(window.tor, "TorWindow", FakeTorWindow)
    panel = win.simple.tor
    assert not panel.isVisible()
    assert tick_tor(win, monkeypatch, False) == ["warned", False] and not panel.isVisible()
    assert tick_tor(win, monkeypatch, True) == ["warned", True] and panel.isVisible()
    assert panel.warning.text() == "Only for browsing"
    assert theme.current.bad in panel.warning.styleSheet()

    choose(win, "JP")
    panel.button.click()
    (opened,) = FakeTorWindow.made
    assert opened.country == "JP" and panel.button.text() == "Stop Tor"
    opened.on_state(engine.CONNECTING, "45")
    until(lambda: "45 %" in panel.status.text())
    opened.on_state(engine.CONNECTED, "192.0.2.7 JP")
    until(lambda: "192.0.2.7 (Japan)" in panel.status.text())
    assert win.state == engine.DISCONNECTED  # It is not a VPN connection.
    opened.on_state(engine.FAILED, tor.ENDED)
    until(lambda: panel.status.text() == tor.ENDED)
    panel.button.click()
    assert len(FakeTorWindow.made) == 2
    assert tick_tor(win, monkeypatch, True) == [False]  # Turning it off needs no warning ...
    assert FakeTorWindow.made[1].stopped and not panel.isVisible()  # ... and ends it.


def test_the_warning_about_tor(win, monkeypatch):
    said = []
    monkeypatch.setattr(QMessageBox, "exec", lambda box: said.append(
        box.text() + box.informativeText()) or box.buttons()[0].click())
    dialogs.confirm_tor(win)
    assert "only for browsing" in said[0] and "real address" in said[0]


# -- things that once went wrong ----------------------------------------------

def test_says_how_many_servers_are_hidden_because_they_do_not_work(win, adv):
    """The list of countries said 21 servers, but only one was shown."""
    assert names(win) and "vpn4" not in names(win)
    assert adv.unusable_button.text() == "Show 1 that did not work"
    adv.unusable_button.click()
    assert "vpn4" in names(win) and adv.unusable_button.text() == "Hide unusable"
    adv.unusable_button.click()
    assert "vpn4" not in names(win)
    adv.search_box.setText("vpn4")
    assert not names(win) and "worked in the latest test" in adv.empty.text()


def test_an_unknown_home_address_is_no_proof_either_way(win, monkeypatch):
    answers = iter([None, netcheck.PublicAddress("192.0.2.1", "US")])
    monkeypatch.setattr(window.netcheck, "current_address", lambda *a: next(answers))
    win.home_address = None
    connect(win).on_state(engine.CONNECTED, "")
    until(lambda: win.checked)
    assert not win.verified and "Could not check" in win.simple.where.text()


def test_the_servers_own_address_is_proof_enough(win, monkeypatch, servers):
    answers = iter([None, netcheck.PublicAddress("198.51.100.1", "JP")])
    monkeypatch.setattr(window.netcheck, "current_address", lambda *a: next(answers))
    win.connect_to(servers[0])
    until(lambda: FakeProcess.made and FakeProcess.made[0].started)
    FakeProcess.made[0].on_state(engine.CONNECTED, "")
    until(lambda: win.checked)
    assert win.verified


def test_reconnecting_respects_hidden_servers(win, servers):
    win.storage.settings.auto_reconnect = True
    connect(win).on_state(engine.CONNECTED, "")
    until(lambda: win.verified)
    win.storage.settings.hidden = [s.key for s in servers if s.key != win.connected_server.key]
    FakeProcess.made[0].on_state(engine.FAILED, engine.LOST)
    until(lambda: win._process is None)
    assert len(FakeProcess.made) == 1


def test_profiles_imported_during_a_test_are_tested_next(win, fake, tmp_path, monkeypatch):
    fake.gate.clear()
    choose(win, "JP")
    path = tmp_path / "mine.ovpn"
    path.write_text(profile("203.0.113.8 443"))
    monkeypatch.setattr(window.QFileDialog, "getOpenFileNames", lambda *a: ([str(path)], ""))
    win.import_profiles()
    until(lambda: len(fake.calls) == 2)
    fake.gate.set()
    assert fake.calls[1][0] == ["mine"]


def test_forgotten_results_are_not_remembered_as_failures(win, fake, monkeypatch):
    run_test(win)
    monkeypatch.setattr(window.SettingsDialog, "exec",
                        lambda dialog: dialog._clear_results() or True)
    win.open_settings()
    assert "No working server" not in win.simple.message.text() and not win._attempted


def test_servers_that_worked_are_tested_first(win, servers):
    for server, status in zip(servers, (OFFLINE, OK, FULL_UP)):
        win.storage.results[server.key] = TestResult(time=time.time(), status=status)
    assert [s.hostname for s in win._likeliest(servers)] == ["vpn2", "vpn3", "vpn4", "vpn1"]


def test_closing_before_openvpn_started(win, monkeypatch, servers):
    quits = []
    monkeypatch.setattr(QApplication, "quit", lambda: quits.append(True))
    win.connect_to(servers[0])
    win.close()
    until(lambda: quits)
    QTest.qWait(50)
    assert not FakeProcess.made[0].started


def test_a_new_list_does_not_disturb_an_open_menu(win, servers):
    box = win.simple.country_box
    box.showPopup()
    win._set_servers(servers[:1])
    assert box.count() == 3  # "Choose a country", Japan and South Korea.
    box.hidePopup()
    until(lambda: box.count() == 2)


# -- updates ------------------------------------------------------------------

PAGE = "https://github.com/SevenStop/immersion-vpn/releases/tag/v9.0.0"


def test_a_new_version_is_offered_and_survives_a_new_language(win, monkeypatch):
    opened = []
    monkeypatch.setattr(window.QDesktopServices, "openUrl", lambda url: opened.append(url))
    assert not win.update_button.isVisibleTo(win)
    win._found_release(window.updates.Release("9.0.0", PAGE))
    assert win.update_button.isVisibleTo(win) and "9.0.0" in win.update_button.text()
    win._build()
    assert not win.update_button.isHidden()  # The rebuilt window is not shown in tests.
    win.update_button.click()  # Run from the source code: it cannot replace itself.
    assert [url.toString() for url in opened] == [PAGE]


@pytest.mark.parametrize("portable", [False, True])
def test_an_update_is_installed_from_inside_the_app(win, monkeypatch, portable):
    setup = window.updates.Asset("ImmersionVPN-Setup-9.0.0.exe", "u", "0" * 64, 10)
    small = window.updates.Asset("ImmersionVPN-Portable-9.0.0.exe", "u", "0" * 64, 10)
    win._found_release(window.updates.Release("9.0.0", PAGE, "Notes", (setup, small)))
    done, closed = [], []
    monkeypatch.setattr(window.updates, "can_install", lambda: True)
    monkeypatch.setattr(window.updates, "is_portable", lambda: portable)
    monkeypatch.setattr(window.QMessageBox, "exec", lambda box: box.setProperty(
        "asked", box.text()) or [b for b in box.buttons() if b.text() == "Update now"][0].click())
    monkeypatch.setattr(window.updates, "download", lambda asset, report: (
        done.append(("download", asset.name)), report(5), b"data")[-1])
    monkeypatch.setattr(window.updates, "run_installer",
                        lambda data, folder: done.append(("installer", data)))
    monkeypatch.setattr(window.updates, "replace_portable",
                        lambda data: done.append(("replace", data)) or "new.exe")
    monkeypatch.setattr(window.updates, "start", lambda program: done.append(("start", program)))
    monkeypatch.setattr(win, "close", lambda: closed.append(True))
    win.update_button.click()
    until(lambda: closed)
    if portable:
        assert done == [("download", small.name), ("replace", b"data"), ("start", "new.exe")]
    else:
        assert done == [("download", setup.name), ("installer", b"data")]


def test_a_failed_update_says_so_and_keeps_the_app(win, monkeypatch):
    setup = window.updates.Asset("ImmersionVPN-Setup-9.0.0.exe", "u", "0" * 64, 10)
    win._found_release(window.updates.Release("9.0.0", PAGE, "", (setup,)))
    said, closed = [], []
    monkeypatch.setattr(window.updates, "can_install", lambda: True)
    monkeypatch.setattr(window.updates, "is_portable", lambda: False)
    monkeypatch.setattr(window.QMessageBox, "exec", lambda box: [
        b for b in box.buttons() if b.text() == "Update now"][0].click())
    monkeypatch.setattr(QMessageBox, "warning", lambda *a: said.append(a[2]))

    def fail(asset, report):
        raise window.updates.UpdateError(window.updates.NOT_DOWNLOADED)

    monkeypatch.setattr(window.updates, "download", fail)
    monkeypatch.setattr(win, "close", lambda: closed.append(True))
    win.update_button.click()
    until(lambda: said)
    assert "could not be downloaded" in said[0] and not closed


def test_updates_are_not_asked_for_when_turned_off(win, monkeypatch):
    asked = []
    monkeypatch.setattr(window.updates, "check", lambda: asked.append(1))
    win.storage.settings.check_updates = False
    win._check_at_start()
    QTest.qWait(50)
    assert not asked


# -- kill switch --------------------------------------------------------------

class Firewall:
    def __init__(self):
        self.address, self.calls, self.rule, self.leaky = "192.168.1.5", [], False, False

    def block(self, servers, tunnel=""):
        self.calls.append(("block", list(servers), tunnel))
        self.rule = True

    def remove(self):
        self.calls.append(("remove",))
        self.rule = False


@pytest.fixture
def firewall(win, monkeypatch):
    wall = Firewall()
    for name in ("block", "remove"):
        monkeypatch.setattr(window.killswitch, name, getattr(wall, name))
    monkeypatch.setattr(window.killswitch, "local_address", lambda: wall.address)
    monkeypatch.setattr(window.killswitch, "leaks", lambda home: wall.calls.append(
        ("leaks", home)) or wall.leaky)
    monkeypatch.setattr(window.killswitch, "exists", lambda: wall.rule)
    monkeypatch.setattr(window.system, "WINDOWS", True)
    win.storage.settings.kill_switch = True
    return wall


def connect_blocked(win, wall):
    process = connect(win)
    wall.address = "10.211.1.9"  # Now through the VPN.
    process.on_state(engine.CONNECTED, "")
    until(lambda: win.blocking)
    return process


def test_kill_switch_blocks_after_a_drop_until_unblocked(win, firewall):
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
    win.storage.settings.auto_reconnect = True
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
    monkeypatch.setattr(QApplication, "quit", lambda: None)
    firewall.address = "192.168.1.5"
    win.simple.cards[0].button.click()
    until(lambda: len(FakeProcess.made) == 2 and FakeProcess.made[1].started)
    firewall.address = "10.211.1.9"
    FakeProcess.made[1].on_state(engine.CONNECTED, "")
    until(lambda: win.blocking)
    firewall.calls.clear()
    win.close()
    assert ("remove",) in firewall.calls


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
    monkeypatch.setattr(window.system, "is_admin", lambda: False)  # It cannot be removed.
    win._check_at_start()
    until(lambda: win.blocked_before)
    assert win.block_bar.isVisibleTo(win) and "earlier session" in win.block_text.text()



def test_saving_a_profile_with_secrets_asks_first(win, servers, monkeypatch):
    asked, saved = [], []
    monkeypatch.setattr(window, "save_text", lambda parent, name, text: saved.append(name))
    monkeypatch.setattr(QMessageBox, "warning", lambda *a: asked.append(a[2]) or
                        QMessageBox.StandardButton.Cancel)
    win._export_profile(servers[0])  # VPN Gate's: its key is published for everyone.
    assert not asked and len(saved) == 1
    mine = dataclasses.replace(servers[0], source=window.sources.OWN, config=dataclasses.replace(
        servers[0].config, username="me", password="secret"))
    win._export_profile(mine)
    assert "password" in asked[0] and len(saved) == 1
    monkeypatch.setattr(QMessageBox, "warning", lambda *a: QMessageBox.StandardButton.Save)
    win._export_profile(mine)
    assert len(saved) == 2
