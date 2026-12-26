"""Settings, the connection log, and the first-run notice."""
from __future__ import annotations

import ipaddress
import os
import time
from collections import deque
from pathlib import Path

from PyQt6.QtCore import Qt, QUrl
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QFrame, QGridLayout,
    QHBoxLayout, QInputDialog, QLineEdit, QListWidget, QMenu, QMessageBox, QPlainTextEdit,
    QPushButton, QScrollArea, QSpinBox, QTabWidget, QVBoxLayout, QWidget,
)

from . import (
    APP_NAME, backup, countries, programs, services, sources, splittunnel, system, theme,
)
from .i18n import tr
from .storage import LANGUAGES, Settings, Storage
from .widgets import Flow, color, label, rename


_OTHER = "?"  # A folder that is still to be chosen.


def parse_dns(text: str) -> tuple[str, ...]:
    """Up to two IPv4 addresses. Raises ValueError for anything else."""
    addresses = tuple(str(ipaddress.IPv4Address(part))
                      for part in text.replace(",", " ").split())
    if len(addresses) > 2:
        raise ValueError("too many addresses")
    return addresses


class SettingsDialog(QDialog):
    def __init__(self, storage: Storage, parent: QWidget):
        super().__init__(parent)
        self.setWindowTitle(tr("Settings"))
        self.setMinimumWidth(500)
        self._storage = storage
        self._ticks = storage.settings.services  # On the main screen.
        # What the window should do once this is closed.
        self.remove_driver = self.wants_import = False
        self.profile_program: programs.Program | None = None
        settings = storage.settings
        self._boxes: dict[str, QCheckBox | QSpinBox] = {}

        def check(name: str, text: str, tip: str = "") -> QCheckBox:
            box = QCheckBox(text)
            box.setChecked(getattr(settings, name))
            box.setToolTip(tip)
            self._boxes[name] = box
            return box

        def number(name: str, suffix: str = "", tip: str = "") -> QSpinBox:
            box = QSpinBox()
            box.setRange(*Settings.RANGES[name])
            box.setValue(getattr(settings, name))
            box.setSuffix(suffix)
            box.setToolTip(tip)
            self._boxes[name] = box
            return box

        def choice(value: str, items: tuple[tuple[str, str], ...]) -> QComboBox:
            box = QComboBox()
            for text, data in items:
                box.addItem(text, data)
            box.setCurrentIndex(max(0, box.findData(value)))
            return box

        tabs = QTabWidget()

        def tab(title: str, scrolls: bool = False) -> QFormLayout:
            page = QWidget()
            form = QFormLayout(page)
            form.setContentsMargins(18, 18, 18, 18)
            form.setVerticalSpacing(12)
            if not scrolls:
                tabs.addTab(page, title)
                return form
            area = QScrollArea()
            area.setFrameShape(QFrame.Shape.NoFrame)
            area.setWidgetResizable(True)
            area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            area.setWidget(page)
            # So that the colour of the tab shows through.
            area.viewport().setAutoFillBackground(False)
            page.setAutoFillBackground(False)
            tabs.addTab(area, title)
            return form

        def row(text: str, field: QWidget) -> None:
            title = label(text)
            title.setMinimumHeight(field.sizeHint().height())  # So that both are on one line.
            form.addRow(title, field)

        same = tr("Same as this computer")
        self.language = choice(settings.language, tuple(
            (name or same, code) for code, name in LANGUAGES.items()))
        self.theme = choice(
            settings.theme, ((same, ""), (tr("Light"), "light"), (tr("Dark"), "dark")))
        form = tab(tr("General"))
        row(tr("Language"), self.language)
        row(tr("Appearance"), self.theme)
        form.addRow(check("test_on_start", tr("Test servers by itself when a country is chosen")))
        form.addRow(check("check_after_connect", tr("Check streaming services after connecting")))
        form.addRow(check("check_updates", tr("Tell me when a new version is available")))
        form.addRow(check("keep_in_tray", tr("While connected, closing the window only hides it"),
                          tr("The icon beside the clock opens it again")))
        if system.FROZEN:
            form.addRow(check("start_with_system", tr("Start with Windows, beside the clock")
                              if system.WINDOWS else tr("Start with the computer, beside the clock")))
        form.addRow(check("connect_at_start", tr("Connect when the app starts"),
                          tr("To the last server, or else to the best one")))

        seconds = " " + tr("seconds")
        form = tab(tr("Testing"))
        form.addRow(check("test_speed", tr("Measure real speed"),
                          tr("Downloads a few megabytes through each of the best servers")))
        row(tr("Servers to measure, at most"), number("speed_test_count"))
        row(tr("Servers to test at once"), number(
            "parallel_tests", tip=tr("Lower this if testing disturbs your internet")))
        row(tr("Time limit per server"), number("test_seconds", seconds))
        row(tr("Extra tries when a server is full"), number("full_retries"))

        form = tab(tr("Streaming services"), scrolls=True)
        form.addRow(label(tr(
            "Offer these on the main screen, each with a column in the advanced view:"), wrap=True))
        self.services: dict[str, QCheckBox] = {}
        shown = {service.key for service in services.shown(settings)}
        groups = sorted(services.by_country(), key=lambda group: (
            len(group[0]) > 1, countries.name(min(group[0]))))
        for title, offered in ((tr("In many countries"), list(services.MAJOR)), *(
                (sorted(countries.name(code) for code in places)[0] if len(places) == 1
                 else tr("Several countries"), offered) for places, offered in groups)):
            grid = QGridLayout()
            grid.setHorizontalSpacing(20)
            grid.setVerticalSpacing(12)
            for place, service in enumerate(offered):
                self.services[service.key] = box = QCheckBox(service.name)
                box.setChecked(service.key in shown)
                if len(service.countries) > 1:
                    box.setToolTip(", ".join(sorted(map(countries.name, service.countries))))
                grid.addWidget(box, place // 3, place % 3)
            for column in range(3):
                grid.setColumnMinimumWidth(column, 100)
            grid.setColumnStretch(3, 1)
            form.addRow(label(title, "muted"), grid)
        form.addRow(check("test_local", tr(
            "In the advanced view, test every service of the server's own country")))

        form = tab(tr("Server sources"), scrolls=True)

        def source(box: QWidget, item: sources.Source) -> None:
            site = QPushButton(tr("Open its website"))
            site.setAccessibleName(f"{site.text()}: {item.name}")
            site.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(item.website)))
            line = QHBoxLayout()
            line.addWidget(box, 1)
            line.addWidget(site)
            form.addRow(line)
            form.addRow(label(tr(item.about), "muted", wrap=True))

        form.addRow(check("use_mirrors", tr("Find more VPN Gate servers through its mirror sites")))
        self.sources: dict[str, QCheckBox] = {}
        for item in sources.OPTIONAL:
            self.sources[item.key] = box = QCheckBox(item.name)
            box.setChecked(item.key in settings.sources)
            source(box, item)
        self.tor = check("use_tor", sources.TOR.name)
        self.tor.clicked.connect(self._tor_clicked)
        line = QWidget()
        inside = QHBoxLayout(line)
        inside.setContentsMargins(0, 0, 0, 0)
        inside.addWidget(self.tor)
        warning = label(tr("Only for browsing"))
        color(warning, theme.current.bad)
        inside.addWidget(warning, 1)
        source(line, sources.TOR)
        form.addRow(label(tr("My profiles"), "cardTitle"))
        form.addRow(label(tr(
            "Have an account with a VPN service? Get an OpenVPN or WireGuard file from its website "
            "and import it here. These services give one to everyone with a free account:"),
            "muted", wrap=True))
        for item in sources.WITH_ACCOUNT:
            source(label(item.name), item)
        bring = QPushButton(tr("Import VPN profiles…"))
        bring.clicked.connect(self._import)
        form.addRow(bring)
        if programs.installable() and not programs.find(programs.WIREGUARD):
            wire = QPushButton(tr("Install WireGuard, which most of them need"))
            wire.clicked.connect(self._install_wireguard)
            form.addRow(wire)
        form.addRow(label(tr("Other free networks"), "cardTitle"))
        form.addRow(label(tr("These work only with their own apps."), "muted", wrap=True))
        for item in sources.ELSEWHERE:
            source(label(item.name), item)

        self.dns = QLineEdit(settings.dns)
        self.dns.setPlaceholderText("8.8.8.8, 1.1.1.1")
        form = tab(tr("Connection"))
        form.addRow(check(
            "leak_protection", tr("Prevent location leaks (recommended)"),
            tr("Blocks IPv6 and outside DNS while connected, because either can show websites "
               "your real location. Turn off only if connections do not work.")))
        form.addRow(check("reconnect", tr("If a connection is lost, try the next best server"),
                          tr("Your normal connection is used in between, unless the kill switch "
                             "is on")))
        form.addRow(check(
            "kill_switch", tr("Kill switch: block the internet if the VPN connection drops")))
        form.addRow(label(tr(
            "Nothing then leaves outside the VPN until you connect again or unblock it. "
            "Your home network stays reachable."), "muted", wrap=True))
        row(tr("Servers “Choose for me” tries"), number("fallback_attempts"))
        row(tr("Give up connecting after"), number("connect_seconds", seconds))
        row(tr("DNS servers"), self.dns)

        if splittunnel.supported():
            self._build_apps(tab(tr("Apps")), settings, choice)

        form = tab(tr("Data"))
        form.addRow(label(tr("The same settings on all your computers"), "cardTitle"))
        form.addRow(label(tr(
            "Choose a folder that OneDrive, Google Drive or Dropbox keeps the same on your "
            "computers. The app saves your settings and favourites there. No account is needed, "
            "and nothing goes to the makers of this app."), "muted", wrap=True))
        folders = [(name, path) for name, path in backup.cloud_folders()]
        if settings.sync_folder and settings.sync_folder not in [path for _, path in folders]:
            folders.append((settings.sync_folder, settings.sync_folder))
        self.sync = choice(settings.sync_folder, (
            (tr("Only on this computer"), ""), *folders, (tr("Another folder…"), _OTHER)))
        self.sync.activated.connect(self._sync_chosen)
        self.sync_password = QLineEdit(backup.load_password(storage))
        self.sync_password.setEchoMode(QLineEdit.EchoMode.Password)
        self.sync_password.setPlaceholderText(tr("Leave empty to keep them out"))
        self.sync_password.setToolTip(tr(
            "Your VPN profiles hold keys and passwords, so they are only saved there encrypted "
            "with this password. Use the same one on each computer."))
        row(tr("Folder"), self.sync)
        row(tr("Password for VPN profiles"), self.sync_password)
        form.addRow(label(tr(
            "To do it by hand, use More → Save settings to a file."), "muted", wrap=True))
        form.addRow(label(tr("On this computer"), "cardTitle"))
        self.clear_results = QPushButton(tr("Forget all test results"))
        self.clear_results.clicked.connect(self._clear_results)
        self.clear_hidden = QPushButton(
            tr("Show the {n} servers you chose never to show", n=len(settings.hidden)))
        self.clear_hidden.setEnabled(bool(settings.hidden))
        self.clear_hidden.clicked.connect(self._clear_hidden)
        form.addRow(self.clear_results)
        form.addRow(self.clear_hidden)
        form.addRow(label(tr("Files are kept in {folder}", folder=str(storage.folder)),
                          "muted", wrap=True))

        buttons = QDialogButtonBox()
        save = buttons.addButton(tr("Save"), QDialogButtonBox.ButtonRole.AcceptRole)
        rename(save, "primary")
        buttons.addButton(tr("Cancel"), QDialogButtonBox.ButtonRole.RejectRole)
        defaults = buttons.addButton(tr("Restore defaults"), QDialogButtonBox.ButtonRole.ResetRole)
        defaults.clicked.connect(self._defaults)
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addWidget(tabs)
        layout.addWidget(buttons)
        self.setMinimumWidth(max(500, tabs.tabBar().sizeHint().width() + 40))
        self.setMinimumHeight(500)

    def _build_apps(self, form: QFormLayout, settings: Settings, choice) -> None:
        """Which programs use the VPN. For those who look for it; at first, all of them do."""
        form.addRow(label(tr("Which apps use the VPN?"), "cardTitle"))
        self.split = choice(settings.split_mode, (
            (tr("All apps"), splittunnel.OFF),
            (tr("All except the ones below"), splittunnel.SKIP),
            (tr("Only the ones below"), splittunnel.ONLY)))
        self.split.setAccessibleName(tr("Which apps use the VPN?"))
        self.split.activated.connect(self._split_chosen)
        form.addRow(self.split)
        self.apps = QListWidget()
        self.apps.setAccessibleName(tr("Chosen apps"))
        self.apps.setMinimumHeight(130)
        for path in settings.split_apps:
            self._add_app(path)
        form.addRow(self.apps)
        add = QPushButton(tr("Add a running app") + " ▾")
        menu = QMenu(add)
        menu.aboutToShow.connect(lambda: self._fill_running(menu))
        add.setMenu(menu)
        browse = QPushButton(tr("Choose a program file…"))
        browse.clicked.connect(self._browse_app)
        remove = QPushButton(tr("Remove"))
        remove.clicked.connect(lambda: [self.apps.takeItem(self.apps.row(item))
                                        for item in self.apps.selectedItems()])
        line = Flow()
        for button in (add, browse, remove):
            line.addWidget(button)
        form.addRow(line)
        self._app_parts = (self.apps, add, browse, remove)
        self.split_note = label(name="muted", wrap=True)
        form.addRow(self.split_note)
        if splittunnel.installed():
            self.driver_button = QPushButton(tr("Remove the driver"), objectName="quiet")
            self.driver_button.clicked.connect(self._remove_driver)
            form.addRow(self.driver_button)
        self._show_split()

    def _show_split(self) -> None:
        mode = self.split.currentData()
        for widget in self._app_parts:
            widget.setEnabled(mode != splittunnel.OFF)
        self.split_note.setText({
            splittunnel.OFF: tr("Everything on this computer goes through the VPN while connected."),
            splittunnel.SKIP: tr(
                "Useful for a bank or a game that does not like VPNs. These apps keep your normal "
                "address."),
            splittunnel.ONLY: tr(
                "Useful to watch in one browser and leave everything else as it is. Add that "
                "browser. All other apps keep your normal address."),
        }[mode])

    def _split_chosen(self) -> None:
        if self.split.currentData() and not splittunnel.installed() and not confirm_driver(self):
            self.split.setCurrentIndex(0)
        self.remove_driver = False
        self._show_split()

    def _add_app(self, path: str) -> None:
        if path and not self.apps.findItems(path, Qt.MatchFlag.MatchFixedString):
            self.apps.addItem(path)

    def _fill_running(self, menu: QMenu) -> None:
        menu.clear()
        for path in splittunnel.own_apps():
            action = menu.addAction(Path(path).stem.replace("&", "&&"),
                                    lambda path=path: self._add_app(path))
            action.setToolTip(path)
        menu.setToolTipsVisible(True)

    def _browse_app(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, tr("Choose a program file…").rstrip("…"), "", "(*.exe)")
        self._add_app(os.path.normpath(path) if path else "")

    def _remove_driver(self) -> None:
        self.remove_driver = True
        self.split.setCurrentIndex(0)
        self.driver_button.setEnabled(False)
        self._show_split()

    def _import(self) -> None:
        self.wants_import = True
        self._save()

    def _install_wireguard(self) -> None:
        self.profile_program = programs.WIREGUARD
        self._save()

    def _sync_chosen(self) -> None:
        if self.sync.currentData() != _OTHER:
            return
        path = QFileDialog.getExistingDirectory(self, tr("Another folder…").rstrip("…"))
        if path:
            path = os.path.normpath(path)
            self.sync.insertItem(self.sync.count() - 1, path, path)
        self.sync.setCurrentIndex(max(0, self.sync.findData(path)))

    def _tor_clicked(self, on: bool) -> None:
        if on and not confirm_tor(self):
            self.tor.setChecked(False)

    def _clear_results(self) -> None:
        self._storage.results.clear()
        self._storage.save_results()
        self.clear_results.setEnabled(False)

    def _clear_hidden(self) -> None:
        self._storage.settings.hidden.clear()
        self._storage.save_settings()
        self.clear_hidden.setEnabled(False)

    def _defaults(self) -> None:
        fresh = Settings()
        for name, box in self._boxes.items():
            value = getattr(fresh, name)
            box.setChecked(value) if isinstance(box, QCheckBox) else box.setValue(value)
        shown = {service.key for service in services.shown(fresh)}
        for key, box in self.services.items():
            box.setChecked(key in shown)
        for key, box in self.sources.items():
            box.setChecked(key in fresh.sources)
        self._ticks = fresh.services
        self.language.setCurrentIndex(0)
        self.theme.setCurrentIndex(0)
        self.dns.clear()
        if splittunnel.supported():
            self.split.setCurrentIndex(0)
            self._show_split()

    def _save(self) -> None:
        try:
            dns = parse_dns(self.dns.text())
        except ValueError:
            QMessageBox.warning(self, tr("Settings"), tr(
                "DNS servers must be one or two addresses such as 8.8.8.8."))
            return
        settings = self._storage.settings
        if splittunnel.supported():
            apps = [self.apps.item(n).text() for n in range(self.apps.count())]
            if self.split.currentData() and not apps:
                QMessageBox.warning(self, tr("Settings"), tr(
                    "Add at least one app, or let all apps use the VPN."))
                return
            settings.split_mode, settings.split_apps = self.split.currentData(), apps
        folder = self.sync.currentData()
        if folder and folder != settings.sync_folder:
            self._ask_which_settings(folder)
        settings.sync_folder = folder
        backup.save_password(self._storage, self.sync_password.text() if folder else "")
        for name, box in self._boxes.items():
            setattr(settings, name,
                    box.isChecked() if isinstance(box, QCheckBox) else box.value())
        settings.sources = [key for key, box in self.sources.items() if box.isChecked()]
        before = {service.key for service in services.shown(settings)}
        chosen = [key for key, box in self.services.items() if box.isChecked()]
        major = [service.key for service in services.MAJOR]
        settings.removed_services = [key for key in major if key not in chosen]
        settings.extra_services = [key for key in chosen if key not in major]
        # A service that was just added is ticked on the main screen, if it is offered in
        # the chosen country; a removed one is not.
        settings.services = [
            *(key for key in self._ticks if key in chosen),
            *(key for key in chosen if key not in before and key not in self._ticks
              and (not settings.country or services.offered_in(services.ALL[key], settings.country)))]
        settings.language, settings.theme = self.language.currentData(), self.theme.currentData()
        settings.dns = ", ".join(dns)
        self._storage.save_settings()
        self.accept()

    def _ask_which_settings(self, folder: str) -> None:
        """A folder may already hold the settings of another computer."""
        settings = self._storage.settings
        if not (Path(folder) / backup.NAME).is_file():
            settings.changed = settings.changed or 1
            return
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle(tr("Settings"))
        box.setText(tr("This folder already has settings from another computer."))
        theirs = box.addButton(tr("Use those here"), QMessageBox.ButtonRole.AcceptRole)
        box.addButton(tr("Replace them with mine"), QMessageBox.ButtonRole.DestructiveRole)
        box.setDefaultButton(theirs)
        box.exec()
        settings.changed = 0 if box.clickedButton() is theirs else time.time()


def save_settings_file(storage: Storage, parent: QWidget) -> None:
    password = ""
    if storage.profiles:
        password, given = QInputDialog.getText(
            parent, tr("Save settings to a file…").rstrip("…"), tr(
                "To include your VPN profiles, choose a password for the file.\n"
                "Leave it empty to save everything except them."), QLineEdit.EchoMode.Password)
        if not given:
            return
    save_text(parent, backup.NAME, backup.pack(storage, password))


def load_settings_file(storage: Storage, parent: QWidget) -> bool:
    title = tr("Load settings from a file…").rstrip("…")
    path, _ = QFileDialog.getOpenFileName(parent, title, "", "(*.json)")
    if not path:
        return False
    try:
        with open(path, encoding="utf-8") as file:
            text = file.read(backup.LIMIT)
        password = ""
        if backup.has_profiles(text):
            password, given = QInputDialog.getText(
                parent, title, tr("The password for the VPN profiles in this file.\n"
                                  "Leave it empty to load everything except them."),
                QLineEdit.EchoMode.Password)
            if not given:
                return False
        backup.unpack(storage, text, password)
    except (OSError, UnicodeDecodeError, backup.BackupError) as error:
        QMessageBox.warning(parent, title, tr(str(error) if isinstance(
            error, backup.BackupError) else backup.UNREADABLE))
        return False
    return True


class LoginDialog(QDialog):
    """Asks for the user name and password that some profiles need."""

    def __init__(self, names: list[str], parent: QWidget):
        super().__init__(parent)
        self.setWindowTitle(tr("Import VPN profiles…").rstrip("…"))
        self.setMinimumWidth(420)
        self.username, self.password = QLineEdit(), QLineEdit()
        self.password.setEchoMode(QLineEdit.EchoMode.Password)
        form = QFormLayout(self)
        form.setContentsMargins(18, 18, 18, 18)
        form.setVerticalSpacing(12)
        shown = ", ".join(names[:5]) + (" …" if len(names) > 5 else "")
        form.addRow(label(shown, "cardTitle", wrap=True))
        form.addRow(label(tr(
            "These profiles need a user name and password. Many VPN services give you special ones "
            "for OpenVPN, so look on the page where you got the files."), wrap=True))
        form.addRow(label(tr("User name")), self.username)
        form.addRow(label(tr("Password")), self.password)
        form.addRow(label(tr("They are saved encrypted, for this Windows user only.")
                          if system.WINDOWS else tr("Only you can read where they are saved."),
                          "muted", wrap=True))
        buttons = QDialogButtonBox()
        save = buttons.addButton(tr("Save"), QDialogButtonBox.ButtonRole.AcceptRole)
        rename(save, "primary")
        buttons.addButton(tr("Cancel"), QDialogButtonBox.ButtonRole.RejectRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)


class LogDialog(QDialog):
    def __init__(self, lines: deque[str], parent: QWidget):
        super().__init__(parent)
        self.setWindowTitle(tr("Connection log"))
        self.resize(820, 460)
        text = QPlainTextEdit("\n".join(lines) or tr("Nothing has been logged yet."))
        text.setReadOnly(True)
        save = QPushButton(tr("Save to a file…"))
        save.clicked.connect(lambda: save_text(self, "connection-log.txt", text.toPlainText()))
        layout = QVBoxLayout(self)
        layout.addWidget(text)
        layout.addWidget(save)


def save_text(parent: QWidget, name: str, text: str) -> None:
    path, _ = QFileDialog.getSaveFileName(parent, tr("Save"), name)
    if path:
        try:
            with open(path, "w", encoding="utf-8", newline="\n") as file:
                file.write(text)
        except OSError as error:
            QMessageBox.warning(parent, tr("Save"), str(error))


def confirm_tor(parent: QWidget) -> bool:
    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Icon.Warning)
    box.setWindowTitle("Tor")
    box.setText(tr("Tor is only for browsing. It is not a VPN."))
    box.setInformativeText(tr(
        "Only the browser window that this app opens goes through Tor. Your other windows, apps "
        "and games keep using your normal connection and show your real address.\n\nTor is slow, "
        "and most streaming services refuse it."))
    accept = box.addButton(tr("Turn on"), QMessageBox.ButtonRole.AcceptRole)
    box.setDefaultButton(box.addButton(tr("Cancel"), QMessageBox.ButtonRole.RejectRole))
    box.exec()
    return box.clickedButton() is accept


def confirm_driver(parent: QWidget) -> bool:
    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Icon.Question)
    box.setWindowTitle(tr("Which apps use the VPN?"))
    box.setText(tr("This needs a driver, a small part of Windows itself."))
    box.setInformativeText(tr(
        "It was made and signed by Mullvad, another VPN service, and is downloaded when you save "
        "the settings. It only runs while you are connected, and you can remove it here at any "
        "time."))
    accept = box.addButton(tr("Install it"), QMessageBox.ButtonRole.AcceptRole)
    box.addButton(tr("Cancel"), QMessageBox.ButtonRole.RejectRole)
    box.exec()
    return box.clickedButton() is accept


def show_notice(storage: Storage, parent: QWidget) -> bool:
    """Explain, once, whose servers these are. False if the user declines."""
    if storage.settings.notice_accepted:
        return True
    box = QMessageBox(parent)
    box.setWindowTitle(tr("Welcome to {app}", app=APP_NAME))
    box.setText(tr("These servers are run by volunteers."))
    box.setInformativeText(tr(
        "They let you see the internet as it looks in another country. The people running them "
        "can see which sites you visit, and many keep logs.\n\nDo not use them for anything "
        "private, and follow the law where you live."))
    accept = box.addButton(tr("I understand"), QMessageBox.ButtonRole.AcceptRole)
    box.addButton(tr("Quit"), QMessageBox.ButtonRole.RejectRole)
    box.exec()
    if box.clickedButton() is not accept:
        return False
    storage.settings.notice_accepted = True
    storage.save_settings()
    return True
