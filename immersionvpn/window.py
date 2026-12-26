"""The main window: holds both screens, and shows what is going on.

What it does is in three other files: choosing.py finds and tests servers, connecting.py
connects and looks after the connection, and updating.py installs new versions.
"""
from __future__ import annotations

import logging
import os
import shutil
import threading
from collections import deque

from PyQt6.QtCore import QFileSystemWatcher, QSize, Qt, QTimer, QUrl, pyqtSignal
from PyQt6.QtGui import QDesktopServices, QGuiApplication, QIcon
from PyQt6.QtWidgets import (
    QApplication, QFileDialog, QFrame, QHBoxLayout, QLabel, QMainWindow, QMenu, QMessageBox,
    QPushButton, QScrollArea, QStackedWidget, QVBoxLayout, QWidget,
)

from . import (
    APP_NAME, __version__, backup, countries, engine, i18n, netcheck, problems, rights, services,
    sources, splittunnel, system, theme, tor, tray, updates,
)
from .advanced import AdvancedPage
from .background import Background, ignore
from .choosing import Choosing
from .config import ConfigError
from .connecting import Connecting
from .dialogs import (
    LogDialog, LoginDialog, SettingsDialog, load_settings_file, save_settings_file, save_text,
    show_notice,
)
from .i18n import tr
from .servers import Server
from .simple import SimplePage
from .storage import Profile, Storage
from .updating import Updating
from .widgets import color, label

log = logging.getLogger(__name__)


class MainWindow(Choosing, Connecting, Updating, QMainWindow):
    # Emitted from other threads. The number says which attempt it is about.
    _vpn_state = pyqtSignal(int, str, str)
    _vpn_traffic = pyqtSignal(int, object, object)  # Too large for what Qt calls an int.
    _vpn_log = pyqtSignal(str)
    _tor_state = pyqtSignal(int, str, str)
    _problem = pyqtSignal(str)

    def __init__(self, storage: Storage):
        super().__init__()
        self.storage = storage
        self.rights = rights.Rights()
        self.servers: list[Server] = []
        self._lists: dict[str, list[Server]] = {}  # The same, by source.
        self.log_lines: deque[str] = deque(maxlen=1000)
        # The connection
        self.state = engine.DISCONNECTED
        self.connected_server: Server | None = None
        self.address: netcheck.PublicAddress | None = None
        self.home_address: netcheck.PublicAddress | None = None
        self._home_learned = 0.0
        self.verified = False  # Websites were seen to get the VPN's address.
        self.checked = False  # An answer about that has arrived.
        self.services: dict[str, list[str]] = {}  # Checked over the real connection.
        self.checking_services = False
        self.problem = ""
        self.step = ""  # What connecting is waiting for.
        self.apps_problem = ""  # Why chosen apps are not treated differently.
        self.since = 0.0  # When the connection began, and what went through it since.
        self.traffic = 0, 0
        self._process: rights.Connection | None = None
        self._attempt = 0
        self._fallbacks: list[Server] = []
        self._dropped = False  # Connecting again because the last connection was lost.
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
        self._at_start = False  # Connect as soon as there are servers.
        self._loading = False
        self.started = False  # Not before the user has agreed to the first notice.
        self._closing = self._quitting = False
        self.release: updates.Release | None = None  # A newer version, if there is one.
        self.old_program = ""  # The version of OpenVPN, if it is out of date.
        # The kill switch: the firewall rule is in place, and what it lets through.
        self.blocking = False
        self._engaging = False  # It is being put in place, or already is.
        self.blocked_before = False  # Left by an earlier run, which we cannot remove.
        self._home_ip = self._server_ip = ""

        self._refresh_timer = QTimer(self, singleShot=True, interval=100)
        self._refresh_timer.timeout.connect(self.refresh)
        self._service_timer = QTimer(self, singleShot=True, interval=600)
        self._service_timer.timeout.connect(self._test_anew)
        self._usage_timer = QTimer(self, interval=1000)
        self._usage_timer.timeout.connect(self._show_usage)
        self._vpn_state.connect(self._on_vpn_state)
        self._vpn_traffic.connect(self._on_traffic)
        self._problem.connect(self.report)
        self._tor_state.connect(self._on_tor_state)
        self._vpn_log.connect(self.log_lines.append)
        # The same settings on the user's other computers; see backup.py.
        self._shared = backup.shared(storage.settings)
        self._sync_timer = QTimer(self, singleShot=True, interval=2000)
        self._sync_timer.timeout.connect(self._sync)
        storage.saved = self._sync_timer.start
        self.tray = tray.Tray(self)
        self.tray.opened.connect(self.bring_up)
        self.tray.connect_asked.connect(self.connect_again)
        self.tray.disconnect_asked.connect(self.disconnect_vpn)
        self.tray.quit_asked.connect(self.quit)
        self._watcher: QFileSystemWatcher | None = None
        # Windows is shutting down, or an installer wants to replace this program.
        QGuiApplication.instance().commitDataRequest.connect(self._must_quit)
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
        menu.addAction(tr("Save settings to a file…"), self.save_settings_file)
        menu.addAction(tr("Load settings from a file…"), self.load_settings_file)
        menu.addSeparator()
        menu.addAction(tr("Connection log"), lambda: LogDialog(self.log_lines, self).exec())
        menu.addAction(tr("Export shown servers…"), self._export_csv)
        menu.addAction(tr("Open data folder"), lambda: QDesktopServices.openUrl(
            QUrl.fromLocalFile(str(self.storage.folder))))
        menu.addSeparator()
        menu.addAction(tr("Report a problem…"), self.open_report)
        menu.addAction(tr("About"), self._about)
        menu.addAction(tr("Quit"), self.quit)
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
        self.simple.watch_chosen.connect(self.watch)
        self.simple.starred.connect(self._star)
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
        layout.addWidget(self._build_program_bar())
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
        self._show_old_program(self.old_program)
        self._show_tray()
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

    def _show_connection(self) -> None:
        server = self.connected_server
        detail, problem = self._connection_detail()
        code = self._seen_country()
        self.simple.show_connection(
            self.state, countries.name(code, server.country), code, detail, server,
            {s.key: self.services[s.key] for s in self._wanted() if s.key in self.services},
            problem=problem, busy=self._is_busy(),
            can_check=self.verified and not self.checking_services, usage=self._usage(),
            favourite=server.key in self.storage.settings.favourites)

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
            can_check=self.verified and not self.checking_services, usage=self._usage())
        self.advanced.refresh()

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
            message = (tr("Loading servers…") if self._loading or not self.started else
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
        self.simple.show_known(self._known(), ready=not self._choosing)
        self.simple.show_choices(
            [(server, results[server.key]) for server in choices], self._wanted(),
            self.storage.settings.favourites, message=message,
            testing=testing, done=len(self._tested), total=max(1, len(self._testing)),
            can_test=bool(code and self._in_country()),
            can_choose=bool(self.servers) and not self._choosing)

    def _show_usage(self) -> None:
        """Once a second, so nothing else is brought up to date for it."""
        if self.isVisible() and not self.isMinimized():
            (self.advanced if self.storage.settings.advanced else self.simple).show_usage(
                self._usage())

    def _show_tray(self) -> None:
        connected = self.state == engine.CONNECTED and self._process is not None
        if connected != self._usage_timer.isActive():
            self._usage_timer.start() if connected else self._usage_timer.stop()
        if connected:
            text = tr("You are in {country}", country=countries.name(
                self._seen_country(), self.connected_server.country))
        else:
            text = {engine.CONNECTING: tr("Connecting…"), engine.RECONNECTING: tr("Reconnecting…"),
                    }.get(self.state, tr("Not connected"))
        self.tray.show_state(self.state, text)

    def _star(self, server: Server) -> None:
        stars = self.storage.settings.favourites
        stars.remove(server.key) if server.key in stars else stars.append(server.key)
        self.storage.save_settings()
        self.refresh()

    # -- the window and the icon beside the clock ---------------------------

    def say(self, title: str, text: str, warning: bool = False, only_hidden: bool = False) -> None:
        """Tell the user something: beside the clock if the window is hidden."""
        if self.isVisible() and not self.isMinimized():
            if not only_hidden:
                (QMessageBox.warning if warning else QMessageBox.information)(self, title, text)
        elif self.tray.usable:
            self.tray.say(title, text)

    def bring_up(self) -> None:
        self.setWindowState(self.windowState() & ~Qt.WindowState.WindowMinimized)
        self.show()
        self.raise_()
        self.activateWindow()
        self.refresh()

    def listen_for_others(self) -> None:
        """When the app is started a second time, that copy asks this one to come up."""
        folder = self.storage.folder / "open"
        folder.mkdir(exist_ok=True)
        self._watcher = QFileSystemWatcher([str(folder)], self)
        self._watcher.directoryChanged.connect(self.bring_up)

    def stop_listening(self) -> None:
        if self._watcher:
            self._watcher.deleteLater()
            self._watcher = None
            shutil.rmtree(self.storage.folder / "open", ignore_errors=True)

    def _must_quit(self, _=None) -> None:
        self._quitting = True

    def quit(self) -> None:
        self._quitting = True
        self.close()

    # -- unexpected errors --------------------------------------------------

    def watch_problems(self) -> None:
        problems.watch(lambda text: self._send(self._problem, text))

    def report(self, details: str) -> None:
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle(APP_NAME)
        box.setText(tr("Something went wrong that should not have."))
        box.setInformativeText(tr(
            "You can probably go on. If it keeps happening, please report it. The report opens on "
            "a web page, where you see all of it before you send it. Addresses and logins are "
            "taken out."))
        box.setDetailedText(problems.clean(details))
        send = box.addButton(tr("Report a problem…").rstrip("…"), QMessageBox.ButtonRole.ActionRole)
        box.addButton(tr("Close"), QMessageBox.ButtonRole.RejectRole)
        box.exec()
        if box.clickedButton() is send:
            self.open_report(details)

    def open_report(self, details: str = "") -> None:
        QDesktopServices.openUrl(QUrl(problems.report_url(details or "", list(self.log_lines))))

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
        wanted, apps = set(settings.services), (settings.split_mode, list(settings.split_apps))
        start, folder = settings.start_with_system, settings.sync_folder
        dialog = SettingsDialog(self.storage, self)
        if dialog.exec():
            if (settings.language, settings.theme, settings.extra_services,
                    settings.removed_services) != before:
                self._rebuild()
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
            if settings.start_with_system != start:
                tray.set_start_with_system(settings.start_with_system)
            if settings.sync_folder != folder:
                self.start_sync()
            if dialog.remove_driver:
                Background(lambda _: self.rights.remove_driver(), ignore, ignore)
            elif settings.split_mode and not splittunnel.installed():
                self._install_driver()
            elif (settings.split_mode, settings.split_apps) != apps and self._process:
                self.say(APP_NAME, tr("Your choice of apps counts from the next connection."))
            if dialog.profile_program:  # What the user asked for in the dialog comes last.
                self.install_program(dialog.profile_program)
            elif dialog.wants_import:
                self.import_profiles()
        self.refresh()

    def _rebuild(self) -> None:
        """After a change to something that is only read when the window is made."""
        i18n.set_language(self.storage.settings.language)
        theme.apply(QApplication.instance(), self.storage.settings.theme)  # Also picks the fonts.
        self._build()

    def _install_driver(self) -> None:
        def failed(_) -> None:
            self.storage.settings.split_mode = splittunnel.OFF
            self.storage.save_settings()

        self.install("driver", tr("Installing the driver for choosing apps…"), ignore, failed)

    # -- taking the settings elsewhere --------------------------------------

    def save_settings_file(self) -> None:
        save_settings_file(self.storage, self)

    def load_settings_file(self) -> None:
        if load_settings_file(self.storage, self):
            self._settings_arrived()

    def _settings_arrived(self) -> None:
        self._shared = backup.shared(self.storage.settings)
        self._lists[sources.OWN] = sources.own(self.storage)
        self._rebuild()
        self._use_lists()
        self.load_servers()

    def start_sync(self) -> None:
        """At the start, and when the user chooses a folder."""
        if self.storage.settings.sync_folder:
            Background(lambda _: backup.fetch(self.storage),
                       lambda new: self._settings_arrived() if new else self._send_settings(), ignore)

    def _sync(self) -> None:
        """A little after something was saved."""
        if backup.note_changes(self.storage, self._shared):
            self._shared = backup.shared(self.storage.settings)
            self._send_settings()

    def _send_settings(self) -> None:
        if self.storage.settings.sync_folder:
            Background(lambda _: backup.send(self.storage), ignore, ignore)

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
        settings = self.storage.settings
        if self._process and not self._quitting and not self._closing and settings.keep_in_tray \
                and self.tray.usable:
            event.ignore()
            self.hide()
            if not settings.tray_explained:
                settings.tray_explained = True
                self.storage.save_settings()
                self.tray.say(tr("Still connected"), tr(
                    "{app} keeps running here, beside the clock. Click the icon to open it, or "
                    "right-click it to disconnect or quit.", app=APP_NAME))
            return
        if self._cancel:
            self._cancel.set()
        if self._sync_timer.isActive():  # The last change must not be lost.
            self._sync_timer.stop()
            if backup.note_changes(self.storage, self._shared) and settings.sync_folder:
                try:
                    backup.send(self.storage)
                except OSError as error:
                    log.warning("Sync: %s", error)
        process = self._process
        self.stop_listening()
        if self.tor:
            self.tor.stop()
        if self._closing or not process and not self._walled:
            self.tray.hide()
            self.rights.close()
            event.accept()
            QApplication.exit()  # A hidden window would otherwise keep the program running.
            return
        # Finish disconnecting in the background so the window never freezes.
        self._closing = True
        unblock, self.blocking, self._engaging = self._walled, False, False
        if process and not process.started:
            self._attempt += 1  # It must not start any more.
        event.ignore()
        self.hide()

        def end(_) -> None:
            if process and process.started:
                process.stop(wait=12)
            if unblock:  # Closing means the user no longer wants it.
                self.rights.unblock()

        done = lambda *_: QTimer.singleShot(0, self.close)
        Background(end, done, done)
