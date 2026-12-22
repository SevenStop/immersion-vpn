"""Settings, the connection log, and the first-run notice."""
from __future__ import annotations

import ipaddress
from collections import deque

from PyQt6.QtCore import Qt, QUrl
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QFrame, QGridLayout,
    QHBoxLayout, QLineEdit, QMessageBox, QPlainTextEdit, QPushButton, QScrollArea, QSpinBox, QTabWidget,
    QVBoxLayout, QWidget,
)

from . import APP_NAME, countries, services, sources, system, theme
from .i18n import tr
from .storage import LANGUAGES, Settings, Storage
from .widgets import color, label, rename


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
        if system.WINDOWS:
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
            "Have an account with a VPN service? Choose More → Import VPN profiles to add its "
            "OpenVPN or WireGuard files."), "muted", wrap=True))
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
        form.addRow(check("auto_reconnect", tr("If a connection is lost, try the next best server"),
                          tr("Your normal connection is used in between, unless the kill switch "
                             "is on")))
        if system.WINDOWS:
            form.addRow(check(
                "kill_switch", tr("Kill switch: block the internet if the VPN connection drops")))
            form.addRow(label(tr(
                "Nothing then leaves outside the VPN until you connect again or unblock it. "
                "Your home network stays reachable. Uses Windows Firewall."), "muted", wrap=True))
        row(tr("Servers “Choose for me” tries"), number("fallback_attempts"))
        row(tr("Give up connecting after"), number("connect_seconds", seconds))
        row(tr("DNS servers"), self.dns)

        form = tab(tr("Data"))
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

    def _save(self) -> None:
        try:
            dns = parse_dns(self.dns.text())
        except ValueError:
            QMessageBox.warning(self, tr("Settings"), tr(
                "DNS servers must be one or two addresses such as 8.8.8.8."))
            return
        settings = self._storage.settings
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
        form.addRow(label(tr("They are saved encrypted, for this Windows user only."),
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
