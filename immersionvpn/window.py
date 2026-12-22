"""The main window: holds both screens and decides what happens when."""
from __future__ import annotations

import ipaddress
import logging
import os
import socket
import tempfile
import threading
import time
from collections import deque
from collections.abc import Callable
from pathlib import Path

from PyQt6.QtCore import QObject, QSize, Qt, QTimer, QUrl, pyqtSignal
from PyQt6.QtGui import QDesktopServices, QIcon
from PyQt6.QtWidgets import (
    QApplication, QFileDialog, QFrame, QHBoxLayout, QLabel, QMainWindow, QMenu, QMessageBox,
    QProgressDialog, QPushButton, QScrollArea, QStackedWidget, QVBoxLayout, QWidget,
)

from . import (
    APP_NAME, __version__, countries, engine, i18n, netcheck, netflix, openvpn_setup, services,
    killswitch, sources, system, tester, theme, tor, tunnel, updates, wireguard,
)
from .advanced import AdvancedPage
from .config import ConfigError, build_config, build_wireguard
from .dialogs import LogDialog, LoginDialog, SettingsDialog, parse_dns, save_text, show_notice
from .i18n import N_, tr
from .servers import FeedError, Server, parse_feed
from .simple import CHOICES, SimplePage
from .storage import FULL_UP, OK, Profile, Storage, TestResult
from .widgets import color, label

log = logging.getLogger(__name__)


class Background(QObject):
    """Runs a function in a thread and reports back on the interface thread."""

    _active: set[Background] = set()
    progress = pyqtSignal(object)
    _finished = pyqtSignal(object, object)

    def __init__(
        self, work: Callable[[Callable], object], done: Callable[[object], None],
        failed: Callable[[Exception], None], progress: Callable[[object], None] | None = None,
    ):
        super().__init__()
        self._done, self._failed = done, failed
        self._finished.connect(self._on_finished)
        if progress:
            self.progress.connect(progress)
        Background._active.add(self)
        threading.Thread(target=self._run, args=(work,), daemon=True).start()

    def _run(self, work) -> None:
        try:
            result, error = work(self._report), None
        except Exception as caught:
            log.exception("Background task failed")
            result, error = None, caught
        try:
            self._finished.emit(result, error)
        except RuntimeError:
            pass  # The application has already closed.

    def _report(self, item) -> None:
        try:
            self.progress.emit(item)
        except RuntimeError:
            pass

    def _on_finished(self, result, error) -> None:
        Background._active.discard(self)
        if error:
            self._failed(error)
        else:
            self._done(result)


class MainWindow(QMainWindow):
    # Emitted from OpenVPN's thread. The number says which attempt it is about.
    _vpn_state = pyqtSignal(int, str, str)
    _vpn_log = pyqtSignal(str)
    _tor_state = pyqtSignal(int, str, str)

    def __init__(self, storage: Storage):
        super().__init__()
        self.storage = storage
        self.servers: list[Server] = []
        self._lists: dict[str, list[Server]] = {}  # The same, by source.
        self.log_lines: deque[str] = deque(maxlen=1000)
        # The connection
        self.state = engine.DISCONNECTED
        self.connected_server: Server | None = None
        self.address: netcheck.PublicAddress | None = None
        self.home_address: netcheck.PublicAddress | None = None
        self.verified = False  # Websites were seen to get the VPN's address.
        self.checked = False  # An answer about that has arrived.
        self.services: dict[str, list[str]] = {}  # Checked over the real connection.
        self.checking_services = False
        self.problem = ""
        self._process: engine.VpnProcess | None = None
        self._attempt = 0
        self._fallbacks: list[Server] = []
        # The Tor window, which has nothing to do with the connection
        self.tor: tor.TorWindow | None = None
        self._tor_number = 0
        self._tor_shown = engine.DISCONNECTED, ""
        # Tests
        self._cancel: threading.Event | None = None  # Set while a test is running.
        self._test_number = 0
        self._testing: list[Server] = []
        self._tested: set[str] = set()
        self._attempted: set[str] = set()  # Tried since the start, even if unfinished.
        self._restart = False
        self._next: list[Server] = []  # To test as soon as the running test has ended.
        self._late = False  # Servers were listed while a test was running.
        self._moved = False  # A test learned where one of the user's own servers is.
        self._choosing = False  # Connect as soon as the best server is known.
        self._loading = False
        self._closing = False
        self.release: updates.Release | None = None  # A newer version, if there is one.
        # The kill switch: the firewall rule is in place, and what it lets through.
        self.blocking = False
        self.blocked_before = False  # Left by an earlier run, which we cannot remove.
        self._home_ip = self._server_ip = ""

        self._refresh_timer = QTimer(self, singleShot=True, interval=100)
        self._refresh_timer.timeout.connect(self.refresh)
        self._service_timer = QTimer(self, singleShot=True, interval=600)
        self._service_timer.timeout.connect(self._test_anew)
        self._vpn_state.connect(self._on_vpn_state)
        self._tor_state.connect(self._on_tor_state)
        self._vpn_log.connect(self.log_lines.append)
        self.setWindowTitle(APP_NAME)
        self.setWindowIcon(QIcon(system.asset("immersionvpn.png")))
        self.setMinimumSize(560, 560)
        self.resize(760, 620)
        hints = QApplication.styleHints()
        hints.colorSchemeChanged.connect(self._system_colors_changed)
        self._build()

    # -- layout -------------------------------------------------------------

    def _build(self) -> None:
        """Create everything visible. Called again when the language changes."""
        i18n.set_language(self.storage.settings.language)
        logo = QLabel()
        logo.setPixmap(QIcon(system.asset("immersionvpn.png")).pixmap(QSize(28, 28)))
        self.mode_button = QPushButton(objectName="quiet")
        self.mode_button.clicked.connect(
            lambda: self.set_advanced(not self.storage.settings.advanced))
        settings = QPushButton(tr("Settings"), objectName="quiet")
        settings.clicked.connect(self.open_settings)
        more = QPushButton(tr("More") + " ▾", objectName="quiet")
        menu = QMenu(more)
        menu.addAction(tr("Import VPN profiles…"), self.import_profiles)
        menu.addSeparator()
        menu.addAction(tr("Connection log"), lambda: LogDialog(self.log_lines, self).exec())
        menu.addAction(tr("Export shown servers…"), self._export_csv)
        menu.addAction(tr("Open data folder"), lambda: QDesktopServices.openUrl(
            QUrl.fromLocalFile(str(self.storage.folder))))
        menu.addSeparator()
        menu.addAction(tr("About"), self._about)
        more.setMenu(menu)
        header = QFrame(objectName="header")
        top = QHBoxLayout(header)
        top.setContentsMargins(16, 8, 12, 8)
        top.setSpacing(6)
        top.addWidget(logo)
        top.addWidget(label(APP_NAME, "cardTitle"))
        top.addStretch(1)
        self.update_button = QPushButton(objectName="quiet")
        self.update_button.clicked.connect(self.install_update)
        color(self.update_button, theme.current.accent)
        for widget in (self.update_button, self.mode_button, settings, more):
            top.addWidget(widget)
        self._show_release()  # Once it has a place, or it would be a window of its own.

        self.simple = SimplePage(services.shown(self.storage.settings))
        self.simple.service_ticked.connect(self._service_ticked)
        self.simple.country_chosen.connect(self._country_chosen)
        self.simple.server_chosen.connect(self.connect_to)
        self.simple.choose_for_me.connect(self.choose_for_me)
        self.simple.again.connect(self._test_again)
        self.simple.stop.connect(self.cancel_test)
        self.simple.disconnect_asked.connect(self.disconnect_vpn)
        self.simple.check_services.connect(self.check_services)
        self.advanced = AdvancedPage(self.storage)
        self.advanced.connect_asked.connect(self.connect_to)
        self.advanced.connect_best.connect(self._connect_best_shown)
        self.advanced.disconnect_asked.connect(self.disconnect_vpn)
        self.advanced.test_asked.connect(self.test)
        self.advanced.test_selected.connect(lambda servers: self.test(servers, time_all=True))
        self.advanced.cancel_asked.connect(self.cancel_test)
        self.advanced.refresh_asked.connect(self.load_servers)
        self.advanced.export_profile.connect(self._export_profile)
        self.advanced.remove_profiles.connect(self.remove_profiles)
        self.advanced.check_services.connect(self.check_services)
        for page in (self.simple, self.advanced):
            page.tor.asked.connect(self._tor_clicked)
        self.pages = QStackedWidget()
        area = QScrollArea()  # With many services added, a small window is too low.
        area.setFrameShape(QFrame.Shape.NoFrame)
        area.setWidgetResizable(True)
        area.setWidget(self.simple)
        area.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.pages.addWidget(area)
        self.pages.addWidget(self.advanced)
        central = QWidget()
        layout = QVBoxLayout(central)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(header)
        layout.addWidget(self._build_block_bar())
        layout.addWidget(self.pages, 1)
        self.setCentralWidget(central)
        self._fill()
        if not self.storage.settings.filters:  # Otherwise it remembers its own.
            self.advanced.set_country(self.storage.settings.country)
        self.set_advanced(self.storage.settings.advanced, save=False)
        (self.advanced.table if self.storage.settings.advanced
         else self.simple.country_box).setFocus()

    def set_advanced(self, on: bool, save: bool = True) -> None:
        self.storage.settings.advanced = on
        if save:
            self.storage.save_settings()
        self.mode_button.setText(tr("Simple view") if on else tr("Advanced view"))
        self.pages.setCurrentIndex(int(on))
        self.setMinimumWidth(900 if on else 560)
        if on and not self.isMaximized():
            room = self.screen().availableGeometry() if self.screen() else self.geometry()
            self.resize(min(max(self.width(), 1280), room.width()),
                        min(max(self.height(), 780), room.height() - 40))
            if self.isVisible() and self.frameGeometry().right() > room.right():
                self.move(max(room.left(), room.right() - self.frameGeometry().width()),
                          self.frameGeometry().top())
        self.refresh()

    def _system_colors_changed(self) -> None:
        if not self.storage.settings.theme:
            dark = QApplication.styleHints().colorScheme() == Qt.ColorScheme.Dark
            if dark != (theme.current is theme.DARK):
                theme.apply(QApplication.instance(), "")
                self.refresh()

    # -- showing state ------------------------------------------------------

    def refresh(self) -> None:
        """Bring both screens up to date."""
        self._refresh_timer.stop()
        self._show_block()
        testing, active = self._cancel is not None, self._process is not None
        for page in (self.simple, self.advanced):
            page.tor.setVisible(self.storage.settings.use_tor)
            page.tor.show_state(*self._tor_shown)
        self._show_advanced(testing, active)
        if active:
            self._show_connection()
        else:
            self._show_choices(testing)

    def _refresh_soon(self) -> None:
        if not self._refresh_timer.isActive():
            self._refresh_timer.start()

    def _country_name(self, server: Server) -> str:
        return countries.name(server.country_code, server.country)

    def _connection_detail(self) -> tuple[str, bool]:
        """What to say about the connection, and whether it is a problem."""
        if self.state != engine.CONNECTED:
            return "", False
        if not self.checked:
            return tr("Checking what websites see…"), False
        if not self.address:
            return tr("No internet through this server. Try another."), True
        if not self.verified and not self.home_address:
            return tr("Could not check whether your address changed."), True
        if not self.verified:
            return tr("Websites still see your normal address."), True
        if self.checking_services:
            return tr("Checking streaming services…"), False
        return tr("Websites see {address} ({country})", address=self.address.ip,
                  country=countries.name(self.address.country_code, "?")), False

    def _is_busy(self) -> bool:
        """Whether something about the connection is still being worked on."""
        return self._process is not None and (
            self.state != engine.CONNECTED or not self.checked or self.checking_services)

    def _seen_country(self) -> str:
        """Where we are, as websites see it if that is known."""
        seen = self.address.country_code if self.verified and self.address else ""
        return seen or self.connected_server.country_code

    def _show_connection(self) -> None:
        server = self.connected_server
        detail, problem = self._connection_detail()
        code = self._seen_country()
        self.simple.show_connection(
            self.state, countries.name(code, server.country), code, detail, server.hostname,
            {s.key: self.services[s.key] for s in self._wanted() if s.key in self.services},
            problem=problem, busy=self._is_busy(),
            can_check=self.verified and not self.checking_services)

    def _show_advanced(self, testing: bool, active: bool) -> None:
        detail, problem = self._connection_detail()
        server = self.connected_server
        if active:
            detail = f"{server.hostname}, {self._country_name(server)}\n{detail}".strip()
        else:
            detail = tr(self.problem) if self.problem else ""
        c = theme.current
        shade = c.bad if problem else {
            engine.CONNECTED: c.good, engine.DISCONNECTED: c.text, engine.FAILED: c.bad,
        }.get(self.state, c.warn)
        self.advanced.show_state(
            state=self.state, detail=detail, shade=shade, found=self.services if active else {},
            code=self._seen_country() if active else "", busy=self._is_busy(), active=active,
            testing=testing, loading=self._loading, done=len(self._tested),
            total=max(1, len(self._testing)),
            can_check=self.verified and not self.checking_services)
        self.advanced.refresh()

    def _in_country(self) -> list[Server]:
        code, hidden = self.storage.settings.country, self.storage.settings.hidden
        return [s for s in self.servers if s.country_code == code and s.key not in hidden]

    def _fresh_results(self) -> dict[str, TestResult]:
        """By server: recent results that say everything the user wants to know."""
        wanted, results = self._wanted(), self.storage.results
        return {s.key: r for s in self.servers if (r := results.get(s.key)) and r.fresh
                and tester.answers_all(s, r, wanted)}

    def _wanted(self) -> list[services.Service]:
        return services.wanted(self.storage.settings)

    def _rank(self, servers: list[Server], results: dict[str, TestResult]) -> list[Server]:
        return tester.rank(servers, results, self._wanted())

    def _choices(self) -> list[Server]:
        return self._rank(self._in_country(), self._fresh_results())[:CHOICES]

    def _count_good(self) -> int:
        """Servers in the chosen country that work with every service the user wants."""
        fresh, wanted = self._fresh_results(), self._wanted()
        return sum(s.key in fresh and fresh[s.key].status == OK
                   and not tester.missing(s, fresh[s.key], wanted)
                   for s in self._in_country())

    def _show_choices(self, testing: bool) -> None:
        code = self.storage.settings.country
        place = countries.name(code)
        choices = self._choices() if code else []
        results = self.storage.results
        if self._choosing:
            message = tr("Finding the best server for you…")
        elif testing and code:
            count = self._count_good()
            message = (tr("Testing servers in {country}… Good ones so far: {n}",
                          country=place, n=count) if count else
                       tr("Testing servers in {country}. This takes about 10 seconds.",
                          country=place))
        elif self.problem:
            message = tr(self.problem)
        elif not self.servers:
            message = (tr("Loading servers…") if self._loading else
                       tr("The server list could not be loaded. Check your internet connection."))
        elif not code:
            message = tr("Choose a country. Its servers are then tested for you.")
        elif not self._in_country():
            message = tr("No servers in {country} are listed right now.", country=place)
        elif choices:
            message = tr("The best servers in {country} right now:", country=place)
        elif any(s.key in self._attempted for s in self._in_country()):
            message = tr("No working server was found. Try again soon, or choose another country.")
        else:
            message = tr("Choose “Test again” to find the fastest servers.")
        self.simple.show_services(self._wanted(), code)
        self.simple.show_choices(
            [(server, results[server.key]) for server in choices], self._wanted(), message=message,
            testing=testing, done=len(self._tested), total=max(1, len(self._testing)),
            can_test=bool(code and self._in_country()),
            can_choose=bool(self.servers) and not self._choosing)

    # -- the server list ----------------------------------------------------

    def start(self) -> None:
        """Begin with the remembered list, and fetch a new one meanwhile."""
        def remembered(_):
            tunnel.warm_up()
            wireguard.clean_up(self.storage.folder)
            text = self.storage.load_listed()
            try:
                return parse_feed(text) if text else []
            except FeedError:
                return []

        def loaded(servers) -> None:
            self._lists[sources.OWN] = sources.own(self.storage)
            if (servers or self._lists[sources.OWN]) and not self.servers:
                self._listed((sources.GATE, servers))
            self._loading = False
            self.load_servers()

        self._loading = True
        self.refresh()
        Background(remembered, loaded, lambda error: loaded([]))

        def home(address) -> None:  # So that "Choose for me" can avoid this country.
            if not self._process and not self.home_address:
                self.home_address = address

        Background(lambda _: netcheck.current_address(8, 1), home, lambda error: None)
        self._check_at_start()

    def _check_at_start(self) -> None:
        """For a newer version, and for a kill switch that a crash left blocking."""
        if self.storage.settings.check_updates:
            Background(lambda _: updates.check(), self._found_release, lambda error: None)
        if system.WINDOWS:
            Background(lambda _: self._clear_old_block(), self._found_old_block, lambda error: None)

    @staticmethod
    def _clear_old_block() -> bool:
        """After a crash the rule may still block the internet. True if it is still there."""
        if not killswitch.exists():
            return False
        if system.is_admin():
            killswitch.remove()
        return killswitch.exists()

    def _found_old_block(self, still) -> None:
        self.blocked_before = bool(still) and not self.blocking
        self._show_block()

    def _build_block_bar(self) -> QWidget:
        """Says that the kill switch is blocking the internet, and lets the user end that."""
        self.block_bar = QFrame(objectName="card")
        line = QHBoxLayout(self.block_bar)
        line.setContentsMargins(16, 8, 12, 8)
        self.block_text = label(wrap=True)
        color(self.block_text, theme.current.warn)
        unblock = QPushButton(tr("Unblock the internet"))
        unblock.clicked.connect(self.unblock)
        line.addWidget(self.block_text, 1)
        line.addWidget(unblock)
        self._show_block()
        return self.block_bar

    def _show_block(self) -> None:
        dropped = self.blocking and self.state not in engine.ACTIVE
        self.block_text.setText(
            tr("The internet is blocked by the kill switch of an earlier session.")
            if self.blocked_before and not dropped else
            tr("The internet is blocked so that nothing leaks outside the VPN. Connect again, "
               "or unblock it."))
        self.block_bar.setVisible(dropped or self.blocked_before)

    def _kill_switch_wanted(self) -> bool:
        return self.storage.settings.kill_switch and system.WINDOWS and system.is_admin()

    def unblock(self) -> None:
        if self.blocked_before and not system.is_admin():
            if system.relaunch_as_admin():  # Which removes it as it starts.
                self.close()
            return
        self.blocking = self.blocked_before = False
        self._show_block()
        Background(lambda _: killswitch.remove(), lambda _: None, lambda error: None)

    def _engage_kill_switch(self, attempt: int) -> None:
        """Once connected: block everything but the VPN, and prove that it is blocked."""
        home, server = self._home_ip, self._server_ip

        def work(_):
            tunnel = killswitch.local_address()
            if not home or not server or tunnel == home:
                raise killswitch.KillSwitchError(N_(
                    "The kill switch could not tell the VPN from your normal connection, so it "
                    "is off."))
            killswitch.block([server], tunnel)
            if killswitch.leaks(home):
                killswitch.remove()
                raise killswitch.KillSwitchError(N_(
                    "The kill switch did not block your normal connection, so it is off. Your "
                    "firewall may be turned off or managed by another program."))

        def done(_) -> None:
            if attempt == self._attempt and self.state in engine.ACTIVE:
                self.blocking = True
            elif self.state not in engine.ACTIVE and not self.blocking:
                Background(lambda _: killswitch.remove(), lambda _: None, lambda error: None)
            self.refresh()

        def failed(error) -> None:
            self.blocking = False
            if attempt == self._attempt:
                QMessageBox.warning(self, APP_NAME, tr(str(error)) if isinstance(
                    error, killswitch.KillSwitchError) else tr("The kill switch could not be turned on."))
            self.refresh()

        Background(work, done, failed)

    def _found_release(self, release) -> None:
        self.release = release
        self._show_release()

    def install_update(self) -> None:
        """Download the new version, check it, and let it replace this one."""
        release = self.release
        if not release:
            return
        asset = release.file_for(updates.is_portable())
        if not updates.can_install() or not asset:
            QDesktopServices.openUrl(QUrl(release.page))  # Run from source, or no such file.
            return
        box = QMessageBox(self)
        box.setWindowTitle(APP_NAME)
        box.setText(tr("Install version {version}?", version=release.version))
        box.setInformativeText(
            tr("{app} closes, updates itself and starts again in about a minute.", app=APP_NAME)
            + ("\n\n" + tr("This ends your VPN connection.") if self._process else ""))
        if release.notes:
            box.setDetailedText(release.notes)
        install = box.addButton(tr("Update now"), QMessageBox.ButtonRole.AcceptRole)
        box.addButton(tr("Later"), QMessageBox.ButtonRole.RejectRole)
        box.exec()
        if box.clickedButton() is not install:
            return
        wait = QProgressDialog(tr("Downloading version {version}…", version=release.version),
                               "", 0, max(asset.size, 1), self)
        wait.setCancelButton(None)
        wait.setWindowTitle(APP_NAME)
        wait.setWindowModality(Qt.WindowModality.WindowModal)
        wait.setMinimumDuration(0)
        portable = updates.is_portable()

        def work(report):
            data = updates.download(asset, report)
            if portable:
                return updates.replace_portable(data)
            updates.run_installer(data, Path(tempfile.gettempdir()))
            return None

        def done(program) -> None:
            wait.close()
            if program:
                updates.start(program)  # It waits for this copy to close.
            self.close()  # The installer replaces it and starts the new one.

        def failed(error) -> None:
            wait.close()
            QMessageBox.warning(self, APP_NAME, tr(str(error)) if isinstance(
                error, updates.UpdateError) else tr(updates.NOT_STARTED))

        Background(work, done, failed, lambda done_bytes: wait.setValue(min(done_bytes, asset.size)))

    def _show_release(self) -> None:
        if self.release:
            self.update_button.setText(tr("Version {version} is available",
                                          version=self.release.version))
            self.update_button.setToolTip(tr("Download and install it"))
        self.update_button.setVisible(bool(self.release))

    def load_servers(self) -> None:
        if self._loading or self._process:
            return
        self._loading = True
        self.refresh()

        def ended(_) -> None:
            self._loading = False
            self.refresh()

        Background(lambda report: sources.collect(self.storage, report), ended, ended, self._listed)

    def _listed(self, item: tuple[str, list[Server]]) -> None:
        """One source has sent its servers."""
        self._lists[item[0]] = item[1]
        self._use_lists()

    def _use_lists(self) -> None:
        chosen = {sources.GATE, sources.OWN, *self.storage.settings.sources}
        self._late = self._cancel is not None
        self._set_servers([server for key in sources.NAMES if key in chosen
                           for server in self._lists.get(key, ())])

    def _set_servers(self, servers: list[Server]) -> None:
        self.servers = servers
        country = self.storage.settings.country
        if len(country) > 2:  # Saved by an older version, which stored the name.
            self.storage.settings.country = next(
                (s.country_code for s in servers if s.country == country), "")
        self._fill()
        self._auto_test()

    def _fill(self) -> None:
        counts: dict[str, tuple[str, int]] = {}
        for server in self.servers:
            if not server.country_code:
                continue  # A profile that has not been tested yet.
            counts[server.country_code] = (
                server.country, counts.get(server.country_code, ("", 0))[1] + 1)
        self.simple.set_countries(counts, self.storage.settings.country)
        self.advanced.set_servers(self.servers)
        self.refresh()

    def _country_chosen(self, code: str) -> None:
        self.storage.settings.country = code
        self.storage.save_settings()
        self.problem = ""
        self._choosing = False
        self.advanced.set_country(code)
        self._test_anew()

    def _service_ticked(self, key: str, on: bool) -> None:
        """The main screen's choice of services decides what is tested and what is best."""
        chosen = self.storage.settings.services
        if on and key not in chosen:
            chosen.append(key)
        elif not on and key in chosen:
            chosen.remove(key)
        self.storage.save_settings()
        self.problem = ""
        if on:  # Servers already tested may not have been asked about this one.
            self._attempted.clear()
            self._choosing = False
            self._service_timer.start()  # The user may tick several.
        self.refresh()

    def _test_anew(self) -> None:
        """Start over because something else is now wanted."""
        if self._cancel:
            self._restart = True
            self._cancel.set()
        else:
            self._auto_test()
        self.refresh()

    # -- testing ------------------------------------------------------------

    def _auto_test(self) -> None:
        """Test the chosen country, unless good answers are already known."""
        if not self.storage.settings.test_on_start or self._cancel or self._process:
            return
        fresh = self._fresh_results()
        servers = self._in_country()
        new = [s for s in servers if s.key not in fresh and s.key not in self._attempted]
        if self._count_good() < CHOICES and new:
            self.test(self._likeliest(new), quick=True)

    def _test_again(self) -> None:
        if self._cancel:
            self.cancel_test()
        else:
            self.test(self._likeliest(self._in_country()), quick=True)

    def _likeliest(self, servers: list[Server]) -> list[Server]:
        """Those that worked before first, because not all can be tested at the same moment."""
        results = self.storage.results

        def place(server: Server) -> int:
            result = results.get(server.key)
            return 1 if not result else {OK: 0, FULL_UP: 1}.get(result.status, 2)

        return sorted(servers, key=place)

    def test(self, servers: list[Server], quick: bool = False, time_all: bool = False) -> None:
        """``time_all`` measures the speed of every server, not just of the likeliest."""
        if self._cancel or self._process or not servers:
            return
        self.problem = ""
        self._service_timer.stop()  # This test already asks for what was just ticked.
        self._cancel = cancel = threading.Event()
        self._test_number += 1
        number = self._test_number
        self._testing, self._tested = list(servers), set()
        self._attempted.update(server.key for server in servers)
        options = tester.Options.from_settings(
            self.storage.settings, quick, () if quick else self.advanced.filters.wanted())
        if time_all:
            most = self.storage.settings.RANGES["speed_test_count"][1]
            options.speed_count = max(options.speed_count, min(most, len(servers)))

        def result(item) -> None:
            server, outcome = item
            if number != self._test_number:
                return  # From a test that was abandoned, perhaps to connect.
            self.storage.add_result(server.key, outcome)
            profile = self.storage.profiles.get(server.hostname)
            if server.source == sources.OWN and profile and outcome.country \
                    and profile.country != outcome.country:
                profile.country, self._moved = outcome.country, True
            self._tested.add(server.key)
            self._refresh_soon()

        def finished(_) -> None:
            if number == self._test_number:
                self._test_ended()

        started = time.monotonic()
        log.info("Testing %d servers", len(servers))
        Background(
            lambda report: tester.run(
                servers, options, lambda server, outcome: report((server, outcome)), cancel),
            lambda _: (log.info("Test took %.1f s", time.monotonic() - started), finished(_)),
            finished, result)
        self.refresh()

    def _test_ended(self) -> None:
        cancelled = self._cancel is not None and self._cancel.is_set()
        self._cancel = None
        self.storage.save_results()
        if self._moved:
            self._moved = False
            self.storage.save_profiles()
            self._lists[sources.OWN] = sources.own(self.storage)
            self._use_lists()
        late, self._late = self._late, False
        waiting, self._next = self._next, []
        if waiting:
            self._restart = self._choosing = False
            self.test(waiting)
        elif self._restart:
            self._restart = False
            if self._choosing:
                self._choosing = False
                self.choose_for_me()
            else:
                self._auto_test()
        elif self._choosing:
            self._choosing = False
            if not cancelled:
                self._connect_best(self._choose_from())
        elif late and not cancelled:
            self._auto_test()
        self.refresh()

    def cancel_test(self) -> None:
        self._choosing = False
        if self._cancel:
            self._cancel.set()
        self.refresh()

    def _abandon_test(self) -> None:
        """Stop listening to a test at once, because the network is about to change."""
        self._choosing = self._restart = False
        self._next = []
        if self._cancel:
            self._cancel.set()
            self._cancel = None
            self._test_number += 1
            self.storage.save_results()

    # -- choosing for the user ----------------------------------------------

    def _choose_from(self) -> list[Server]:
        if self.storage.settings.country:
            return self._in_country()
        # With no country chosen, anywhere but home is worth showing.
        home = self.home_address.country_code if self.home_address else ""
        servers = [s for s in self.servers
                   if s.country_code != home and s.key not in self.storage.settings.hidden]
        if not servers:
            return []

        def offers(server: Server) -> int:
            return sum(services.offered_in(s, server.country_code) for s in self._wanted())

        # Wanted services that exist only in some countries narrow that down.
        most = max(map(offers, servers))
        return [server for server in servers if offers(server) == most]

    def choose_for_me(self) -> None:
        """Choose and connect without asking anything else."""
        if self._process or self._choosing or not self._ready_to_connect():
            return
        servers, fresh = self._choose_from(), self._fresh_results()
        self.problem = ""
        if self._cancel:
            self._choosing = True  # The running test will end with a connection.
        elif self._rank(servers, fresh):
            self._connect_best(servers)
        else:
            self._choosing = True
            self.test(servers, quick=True)
        self.refresh()

    @staticmethod
    def _connectable(servers: list[Server]) -> list[Server]:
        if wireguard.find_wireguard():
            return servers
        return [server for server in servers if server.config.proto != "wireguard"]

    def _connect_best(self, servers: list[Server]) -> None:
        best = self._rank(self._connectable(servers), self._fresh_results())
        if best:
            self._start_connection(best[:self.storage.settings.fallback_attempts])
        else:
            self.problem = "No working server was found. Try again soon, or choose another country."
            self.refresh()

    def _connect_best_shown(self) -> None:
        if self._process or not self._ready_to_connect():
            return
        shown = list(self.advanced.model.rows)
        if self._rank(shown, self._fresh_results()):
            self._connect_best(shown)
        else:
            self.problem = "Test the servers first, so that the best one is known."
            self.refresh()

    # -- connecting ---------------------------------------------------------

    def _ready_to_connect(self, server: Server | None = None) -> bool:
        if server and server.config.proto == "wireguard":
            if not wireguard.find_wireguard():
                self._show_wireguard_missing()
                return False
        elif not engine.find_openvpn():
            self.show_openvpn_missing()
            return False
        if system.is_admin():
            return True
        if not system.WINDOWS:
            QMessageBox.information(
                self, tr("Administrator rights needed"),
                tr("Start {app} with sudo to connect to a VPN.", app=APP_NAME))
            return False
        answer = QMessageBox.question(
            self, tr("Administrator rights needed"),
            tr("{app} needs administrator rights to connect.\n\nRestart it and ask Windows "
               "for permission?", app=APP_NAME))
        if answer == QMessageBox.StandardButton.Yes and system.relaunch_as_admin():
            self.close()
        return False

    def _show_wireguard_missing(self) -> None:
        answer = QMessageBox.question(
            self, APP_NAME,
            tr("This profile needs WireGuard, a free program that is not installed.\n\n"
               "Open its website?"))
        if answer == QMessageBox.StandardButton.Yes:
            QDesktopServices.openUrl(QUrl(wireguard.WEBSITE))

    def show_openvpn_missing(self) -> None:
        box = QMessageBox(self)
        box.setWindowTitle(tr("OpenVPN is needed"))
        box.setIconPixmap(QIcon(system.asset("openvpnwarning.png")).pixmap(QSize(72, 72)))
        box.setText(tr("OpenVPN is not installed."))
        box.setInformativeText(tr("This free program makes the actual connection. You can test "
                                  "servers without it, but not connect."))
        install = (box.addButton(tr("Install it now"), QMessageBox.ButtonRole.AcceptRole)
                   if system.WINDOWS else None)
        website = box.addButton(tr("Open its website"), QMessageBox.ButtonRole.ActionRole)
        box.addButton(tr("Not now"), QMessageBox.ButtonRole.RejectRole)
        box.exec()
        if box.clickedButton() is website:
            QDesktopServices.openUrl(QUrl(openvpn_setup.WEBSITE))
        elif install and box.clickedButton() is install:
            self._install_openvpn()

    def _install_openvpn(self) -> None:
        wait = QProgressDialog(tr("Downloading and installing OpenVPN…"), "", 0, 0, self)
        wait.setCancelButton(None)
        wait.setWindowTitle(APP_NAME)
        wait.setWindowModality(Qt.WindowModality.WindowModal)
        wait.setMinimumDuration(0)

        def done(_) -> None:
            wait.close()
            QMessageBox.information(self, APP_NAME, tr("OpenVPN is ready. You can connect now."))

        def failed(error) -> None:
            wait.close()
            text = (tr(str(error)) if isinstance(error, openvpn_setup.SetupError)
                    else tr("OpenVPN could not be installed."))
            QMessageBox.warning(self, APP_NAME, text)

        Background(lambda _: openvpn_setup.install(), done, failed)

    def _config_for(self, server: Server) -> str:
        settings = self.storage.settings
        try:
            dns = parse_dns(settings.dns)
        except ValueError:
            dns = ()
        if server.config.proto == "wireguard":
            return build_wireguard(
                server.config, leak_protection=settings.leak_protection, dns=dns)
        return build_config(server.config, leak_protection=settings.leak_protection,
                            windows=system.WINDOWS, dns=dns)

    def _log_line(self, line: str) -> None:
        log.info("openvpn: %s", line)
        try:
            self._vpn_log.emit(line)
        except RuntimeError:
            pass  # The window has already closed.

    def connect_to(self, server: Server) -> None:
        """Connect to exactly this server, as the user asked."""
        if not self._process and self._ready_to_connect(server):
            self._start_connection([server])

    def _start_connection(self, servers: list[Server]) -> None:
        self._abandon_test()
        self._fallbacks = servers[1:]
        self._connect(servers[0])

    def _connect(self, server: Server) -> None:
        self._attempt += 1
        attempt = self._attempt
        self.connected_server = server
        self.address, self.services = None, {}
        self.verified = self.checked = self.checking_services = False
        self.problem = ""
        self.state = engine.CONNECTING
        self._log_line(f"--- {server.hostname} ({server.country}) ---")

        def report(state: str, message: str) -> None:
            try:
                self._vpn_state.emit(attempt, state, message)
            except RuntimeError:
                pass

        # Learn the normal address first, to prove later that it changed.
        def found(address) -> None:
            if attempt != self._attempt or self.state != engine.CONNECTING:
                return
            self.home_address = address
            if self._kill_switch_wanted():
                Background(lambda _: self._prepare_block(server), ready, lambda error: start())
            else:
                start()

        def ready(addresses) -> None:
            self._home_ip, self._server_ip = addresses
            start()

        def start() -> None:
            if attempt == self._attempt and self.state == engine.CONNECTING:
                self._process.start()

        seconds = self.storage.settings.connect_seconds
        if server.config.proto == "wireguard":
            self._process = wireguard.WireGuardProcess(
                wireguard.find_wireguard(), self._config_for(server), self.storage.folder,
                report, self._log_line, seconds)
        else:
            # With other good servers waiting, do not queue for long at a full one.
            # Asking again does not help if the login is wrong.
            refusals = 1 if server.config.needs_login else 3 if self._fallbacks else 0
            self._process = engine.VpnProcess(
                engine.find_openvpn(), self._config_for(server), report, self._log_line,
                seconds, refusals)
        self.refresh()
        Background(lambda _: netcheck.current_address(4, 1), found, lambda error: found(None))

    def _prepare_block(self, server: Server) -> tuple[str, str]:
        """In the background, before connecting: what the kill switch must tell apart."""
        home = self._home_ip if self.blocking else killswitch.local_address()
        try:
            address = socket.gethostbyname(server.config.host)
        except OSError:  # Names cannot be looked up while blocked; use the one known before.
            address = str(ipaddress.IPv4Address(server.ip))
        if self.blocking:  # Still blocked after a drop: let only the next server through.
            killswitch.block([address])
        return home, address

    def disconnect_vpn(self) -> None:
        process = self._process
        if not process:
            return
        self._fallbacks = []
        if process.started:
            process.stop()
        else:
            self._on_vpn_state(self._attempt, engine.DISCONNECTED, "")

    def _on_vpn_state(self, attempt: int, state: str, message: str) -> None:
        if attempt != self._attempt or self._closing:
            return
        self.state = state
        self.verified = self.checked = False
        if state in engine.ACTIVE:
            if state == engine.CONNECTED:
                self._fallbacks = []
                self._verify(attempt)
                if self._kill_switch_wanted():
                    self._engage_kill_switch(attempt)
            self.refresh()
            return
        self._process = None
        if state == engine.DISCONNECTED and self.blocking:  # The user chose to end it.
            self.unblock()
        if state == engine.FAILED and self._fallbacks:
            self._connect(self._fallbacks.pop(0))
            return
        if state == engine.FAILED:
            refused = message == engine.REFUSED and self.connected_server.config.needs_login
            self.problem = "The server did not accept the user name or password." if refused \
                else message
            if refused and self.connected_server.source != sources.OWN:
                self.load_servers()  # Published passwords change now and then.
            if message == engine.LOST:
                self._connection_lost()
                return
        self.refresh()

    def _connection_lost(self) -> None:
        lost = self.connected_server
        self.refresh()
        if self.storage.settings.auto_reconnect:
            others = [s for s in self.servers
                      if s.country_code == lost.country_code and s.key != lost.key
                      and s.key not in self.storage.settings.hidden]
            best = self._rank(self._connectable(others), self.storage.results)
            if best:
                self._start_connection(best[:self.storage.settings.fallback_attempts])
                return
        QMessageBox.warning(
            self, tr("VPN disconnected"),
            tr("The VPN connection was lost. The kill switch blocks the internet until you "
               "connect again or unblock it.") if self.blocking else
            tr("The VPN connection was lost. Your traffic is no longer going through the VPN."))

    def _verify(self, attempt: int) -> None:
        """Confirm that websites really see the VPN's address."""
        def found(address) -> None:
            if attempt != self._attempt or self.state != engine.CONNECTED:
                return
            self.address, self.checked = address, True
            if address and self.home_address:
                self.verified = address.ip != self.home_address.ip
            elif address:  # Our own address is unknown, but the server's may be.
                server = self.connected_server
                tested = self.storage.results.get(server.key)
                self.verified = address.ip in (server.ip, tested and tested.address)
            if self.verified and self.storage.settings.check_after_connect:
                self.check_services()
            self.refresh()

        Background(lambda _: netcheck.current_address(), found, lambda error: found(None))

    def check_services(self) -> None:
        """Ask over the real connection, as a browser would."""
        settings, server = self.storage.settings, self.connected_server
        wanted = [s for s in self._wanted() if services.offered_in(s, server.country_code)]
        if settings.advanced:
            extra = services.local_to(server.country_code) if settings.test_local else []
            wanted = list({s.key: s for s in (*wanted, *(
                s for s in (*services.shown(settings), *extra)
                if services.offered_in(s, server.country_code)))}.values())
        if not self.verified or self.checking_services or not wanted:
            return
        attempt = self._attempt
        self.checking_services = True
        self.refresh()

        def finished(found) -> None:
            if attempt != self._attempt:
                return
            self.checking_services = False
            if self.verified:
                self.services = {key: list(answer) for key, answer in found.items()}
                result = self.storage.results.get(server.key)
                if result:
                    result.services.update({key: answer for key, answer in self.services.items()
                                            if answer[0] != netflix.ERROR})
                    self.storage.save_results()
            self.refresh()

        Background(lambda _: services.ask_all(wanted), finished, lambda error: finished({}))

    # -- Tor ----------------------------------------------------------------

    def _tor_clicked(self) -> None:
        if self.tor:
            self.stop_tor()
            return
        self._tor_number += 1
        number = self._tor_number

        def report(state: str, message: str) -> None:
            try:
                self._tor_state.emit(number, state, message)
            except RuntimeError:
                pass  # The window has already closed.

        self.tor = tor.TorWindow(self.storage.folder / "tor", self.storage.settings.country, report)
        self._tor_shown = engine.CONNECTING, ""
        self.tor.start()
        self.refresh()

    def stop_tor(self) -> None:
        if self.tor:
            self.tor.stop()
            self._tor_number += 1
            self.tor, self._tor_shown = None, (engine.DISCONNECTED, "")
            self.refresh()

    def _on_tor_state(self, number: int, state: str, message: str) -> None:
        if number != self._tor_number:
            return
        self._tor_shown = state, message
        if state in (engine.DISCONNECTED, engine.FAILED):
            self.tor = None
        self.refresh()

    # -- other windows ------------------------------------------------------

    def open_settings(self) -> None:
        settings = self.storage.settings
        before = (settings.language, settings.theme, list(settings.extra_services),
                  list(settings.removed_services))
        asked = settings.use_mirrors, list(settings.sources)
        wanted = set(settings.services)
        if SettingsDialog(self.storage, self).exec():
            if (settings.language, settings.theme, settings.extra_services,
                    settings.removed_services) != before:
                i18n.set_language(settings.language)
                theme.apply(QApplication.instance(), settings.theme)  # Also picks the fonts.
                self._build()
            if not settings.use_tor:
                self.stop_tor()
            if not settings.kill_switch and self.blocking:
                self.unblock()
            if not self.storage.results:  # The user may have just told us to forget them.
                self._attempted.clear()
            if set(settings.services) - wanted:
                self._attempted.clear()
                self._test_anew()
            if (settings.use_mirrors, settings.sources) != asked:
                self._use_lists()
                self.load_servers()
        self.refresh()

    def import_profiles(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(
            self, tr("Import VPN profiles…").rstrip("…"), "",
            "OpenVPN, WireGuard (*.ovpn *.conf)")
        found: dict[str, Profile] = {}
        unusable, locked = [], []
        for path in paths:
            name = " ".join(os.path.splitext(os.path.basename(path))[0].split())[:60] or "VPN"
            try:
                with open(path, encoding="utf-8-sig", errors="replace") as file:
                    profile = Profile(text=file.read(200_000))
                config = sources.read_profile(profile)
            except (OSError, ConfigError) as error:
                self._log_line(f"{os.path.basename(path)}: {error}")
                unusable.append(os.path.basename(path))
                continue
            number, unique = 2, name
            while unique in found or unique in self.storage.profiles:
                unique, number = f"{name} ({number})", number + 1
            found[unique] = profile
            if config.needs_login and not config.username:
                locked.append(unique)
        if locked:
            dialog = LoginDialog(locked, self)
            accepted = dialog.exec()
            for name in locked:
                found[name].username = dialog.username.text().strip()
                found[name].password = dialog.password.text()
                try:
                    if accepted:
                        sources.read_profile(found[name])
                        if found[name].username:
                            continue
                except ConfigError:
                    unusable.append(name)
                del found[name]
        if unusable:
            QMessageBox.warning(self, APP_NAME, tr(
                "These files could not be used:\n{files}\n\nA profile must hold everything in "
                "one file, and use OpenVPN or WireGuard for all traffic. More → Connection log "
                "says what is wrong.", files="\n".join(unusable[:10])))
        if not found:
            return
        self.storage.profiles.update(found)
        self.storage.save_profiles()
        self._lists[sources.OWN] = sources.own(self.storage)
        self._use_lists()
        # Only a test shows which country a server is in.
        new = [s for s in self._lists[sources.OWN] if s.hostname in found]
        if self._cancel:
            self._next = new
            self._cancel.set()
        else:
            self.test(new)
        self.set_advanced(True)

    def remove_profiles(self, servers: list[Server]) -> None:
        names = "\n".join(server.hostname for server in servers[:10])
        if QMessageBox.question(self, APP_NAME, tr(
                "Remove these profiles?\n{names}", names=names)) != QMessageBox.StandardButton.Yes:
            return
        for server in servers:
            self.storage.profiles.pop(server.hostname, None)
            self.storage.results.pop(server.key, None)
        self.storage.save_profiles()
        self.storage.save_results()
        self._lists[sources.OWN] = sources.own(self.storage)
        self._use_lists()

    def _export_csv(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self, tr("Export shown servers…"), "servers.csv",
                                              "CSV (*.csv)")
        if path:
            try:
                self.advanced.export_csv(path)
            except OSError as error:
                QMessageBox.warning(self, tr("Save"), str(error))

    def _export_profile(self, server: Server) -> None:
        config = server.config
        # VPN Gate's keys are published for everyone; the user's own are not.
        if config.password or (server.source == sources.OWN and config.key):
            answer = QMessageBox.warning(
                self, tr("Save profile…").rstrip("…"),
                tr("This profile holds your password or private key. In the saved file, anyone "
                   "who can open it can read them and use your VPN account.\n\nSave it anyway?"),
                QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel)
            if answer != QMessageBox.StandardButton.Save:
                return
        ending = "conf" if config.proto == "wireguard" else "ovpn"
        save_text(self, f"{server.hostname}.{ending}", self._config_for(server))

    def _about(self) -> None:
        QMessageBox.about(self, tr("About"), (
            f"<b>{APP_NAME} {__version__}</b><p>"
            + tr("A simple way to use the free volunteer servers of the VPN Gate academic project. "
                 "Not affiliated with VPN Gate, OpenVPN or any streaming service.")
            + '</p><p><a href="https://www.vpngate.net/">vpngate.net</a></p>'))

    def show_notice(self) -> bool:
        return show_notice(self.storage, self)

    def closeEvent(self, event) -> None:
        if self._cancel:
            self._cancel.set()
        if self.blocking:  # Closing means the user no longer wants it.
            self.blocking = False
            killswitch.remove()
        process = self._process
        if self.tor:
            self.tor.stop()
        if self._closing or not process:
            event.accept()
            return
        # Finish disconnecting in the background so the window never freezes.
        self._closing = True
        if not process.started:
            self._attempt += 1  # It must not start any more.
        event.ignore()
        self.hide()
        done = lambda *_: QTimer.singleShot(0, self._finish_closing)
        Background(lambda _: process.started and process.stop(wait=12), done, done)

    def _finish_closing(self) -> None:
        self.close()
        QApplication.quit()
