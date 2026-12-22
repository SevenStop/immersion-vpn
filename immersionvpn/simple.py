"""The first screen: pick a country, then pick one of its best servers."""
from __future__ import annotations

from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtWidgets import (
    QCheckBox, QComboBox, QFrame, QGridLayout, QHBoxLayout, QProgressBar, QPushButton,
    QStackedWidget, QVBoxLayout, QWidget,
)

from . import countries, engine, services, theme
from .i18n import tr
from .servers import Server
from .storage import TestResult
from .tester import CROWDED
from .widgets import Spinner, TorPanel, Verdicts, color, label, rename

CHOICES = 3


def speed_text(result: TestResult) -> str:
    if not result.speed:
        return ""
    return tr("{speed} Mbps", speed=f"{result.speed:.0f}" if result.speed >= 10
              else f"{result.speed:.1f}")


class ServerCard(QFrame):
    """One server to choose, described by what matters to a viewer."""

    chosen = pyqtSignal(object)

    def __init__(self):
        super().__init__(objectName="card")
        self.server: Server | None = None
        self.title = label(name="cardTitle")
        self.services = Verdicts()
        self.detail = label(name="muted")
        self.button = QPushButton(tr("Connect"), objectName="primary")
        self.button.setMinimumWidth(110)
        self.button.clicked.connect(lambda: self.chosen.emit(self.server))
        text = QVBoxLayout()
        text.setSpacing(3)
        for widget in (self.title, self.services, self.detail):
            text.addWidget(widget)
        row = QHBoxLayout(self)
        row.setContentsMargins(16, 12, 16, 12)
        row.addLayout(text, 1)
        row.addWidget(self.button)

    def show_server(self, server: Server, result: TestResult, wanted: list[services.Service],
                    ready: bool) -> None:
        self.server = server
        speed = speed_text(result)
        if speed:
            quality = (tr("Very fast") if result.speed >= 25 else tr("Fast")
                       if result.speed >= 10 else tr("Usable") if result.speed >= 4 else tr("Slow"))
            self.title.setText(f"{quality} · {speed}")
        else:
            self.title.setText(tr("Measuring speed…") if not ready else tr("Speed not measured"))
        self.services.show_results(
            {s.key: result.services[s.key] for s in wanted if s.key in result.services},
            server.country_code)
        details = [tr("{ping} ms away", ping=result.ping), server.hostname]
        if server.sessions > CROWDED:
            details.append(tr("busy"))
        self.detail.setText("  ·  ".join(details))
        self.button.setEnabled(ready)
        self.button.setAccessibleName(f"{tr('Connect')}: {self.title.text()}, {server.hostname}")


class SimplePage(QWidget):
    country_chosen = pyqtSignal(str)
    server_chosen = pyqtSignal(object)
    choose_for_me = pyqtSignal()
    again = pyqtSignal()
    stop = pyqtSignal()
    disconnect_asked = pyqtSignal()
    check_services = pyqtSignal()
    service_ticked = pyqtSignal(str, bool)

    def __init__(self, shown: list[services.Service]):
        """``shown`` are the services that can be ticked."""
        super().__init__()
        self._shown = shown
        self._testing = False
        self.pages = QStackedWidget()
        self.pages.addWidget(self._build_choose())
        self.pages.addWidget(self._build_connected())
        column = QWidget()
        column.setMaximumWidth(620)
        inner = QVBoxLayout(column)
        inner.setContentsMargins(0, 0, 0, 0)
        inner.addWidget(self.pages)
        self.tor = TorPanel()
        inner.addWidget(self.tor)
        row = QHBoxLayout(self)
        row.setContentsMargins(28, 20, 28, 24)
        row.addStretch(1)
        row.addWidget(column, 20)
        row.addStretch(1)

    def _build_choose(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        self.country_box = QComboBox(objectName="country")
        self.country_box.setAccessibleName(tr("Country"))
        self.country_box.setMaxVisibleItems(16)
        self.country_box.activated.connect(
            lambda: self.country_chosen.emit(self.country_box.currentData() or ""))
        self.service_boxes: dict[str, QCheckBox] = {}
        ticks = QGridLayout()
        ticks.setHorizontalSpacing(18)
        ticks.setVerticalSpacing(8)
        if self._shown:  # Every service can be taken off in the settings.
            ticks.addWidget(label(tr("Should work with:"), "muted"), 0, 0)
        for number, service in enumerate(self._shown):
            self.service_boxes[service.key] = box = QCheckBox(service.name)
            box.clicked.connect(
                lambda on, key=service.key: self.service_ticked.emit(key, on))
            ticks.addWidget(box, number // 3, 1 + number % 3)
        ticks.setColumnStretch(4, 1)
        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        keep = self.progress.sizePolicy()
        keep.setRetainSizeWhenHidden(True)  # So that nothing jumps.
        self.progress.setSizePolicy(keep)
        self.message = label(name="muted", wrap=True)
        self.again_button = QPushButton(tr("Test again"), objectName="quiet")
        self.again_button.clicked.connect(
            lambda: (self.stop if self._testing else self.again).emit())
        line = QHBoxLayout()
        line.addWidget(self.message, 1)
        line.addWidget(self.again_button)
        self.cards = [ServerCard() for _ in range(CHOICES)]
        self.choose_button = QPushButton(tr("Choose for me"), objectName="choose")
        self.choose_button.setToolTip(
            tr("Connects to the best server, and tries the next one if it fails"))
        self.choose_button.clicked.connect(self.choose_for_me)

        layout.addWidget(label(tr("Where do you want to be?"), "title"))
        row = QHBoxLayout()
        row.addWidget(self.country_box, 1)
        row.addWidget(self.choose_button)
        layout.addLayout(row)
        layout.addLayout(ticks)
        layout.addWidget(self.progress)
        layout.addLayout(line)
        for card in self.cards:
            card.chosen.connect(self.server_chosen)
            layout.addWidget(card)
        layout.addStretch(1)
        return page

    def _build_connected(self) -> QWidget:
        page = QWidget()
        outer = QVBoxLayout(page)
        outer.setContentsMargins(0, 0, 0, 0)
        card = QFrame(objectName="card")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(32, 36, 32, 32)
        layout.setSpacing(12)
        self.status = label(name="status", center=True, wrap=True)
        self.where = label(center=True, wrap=True)
        self.spinner = Spinner(44)
        self.services = Verdicts(table=True)
        self.server_line = label(name="muted", center=True, wrap=True)
        self.services_button = QPushButton(tr("Check streaming services again"), objectName="quiet")
        self.services_button.clicked.connect(self.check_services)
        self.disconnect_button = QPushButton(tr("Disconnect"), objectName="danger")
        self.disconnect_button.setMinimumSize(220, 38)
        self.disconnect_button.clicked.connect(self.disconnect_asked)
        center = Qt.AlignmentFlag.AlignCenter
        layout.addWidget(self.spinner, alignment=center)
        for widget in (self.status, self.where, self.server_line):
            layout.addWidget(widget)
        layout.addSpacing(4)
        layout.addWidget(self.services, alignment=center)
        layout.addSpacing(14)
        layout.addWidget(self.disconnect_button, alignment=center)
        layout.addWidget(self.services_button, alignment=center)
        outer.addStretch(1)
        outer.addWidget(card)
        outer.addStretch(2)
        return page

    # -- what the window tells us to show -----------------------------------

    def set_countries(self, counts: dict[str, tuple[str, int]], chosen: str) -> None:
        """``counts`` maps a code to the feed's own name and how many servers it has."""
        if self.country_box.view().isVisible():  # Do not take the list away from a reader.
            later = QTimer(self, singleShot=True)
            later.timeout.connect(lambda: self.set_countries(
                counts, self.country_box.currentData() or ""))
            later.start(500)
            return
        self.country_box.clear()
        self.country_box.addItem(tr("Choose a country"), "")
        for code, (fallback, count) in sorted(
                counts.items(), key=lambda item: (-item[1][1], item[0])):
            self.country_box.addItem(
                f"{countries.name(code, fallback)}   ({count})", code)
        self.country_box.setCurrentIndex(max(0, self.country_box.findData(chosen)))

    def show_services(self, wanted: list[services.Service], country: str) -> None:
        for service in self._shown:
            box = self.service_boxes[service.key]
            usable = not country or services.offered_in(service, country)
            box.setChecked(service in wanted)
            box.setEnabled(usable)
            box.setToolTip("" if usable else tr("Does not exist in the chosen country"))

    def show_choices(self, choices: list[tuple[Server, TestResult]],
                     wanted: list[services.Service], *, message: str,
                     testing: bool, done: int, total: int, can_test: bool,
                     can_choose: bool) -> None:
        self.pages.setCurrentIndex(0)
        self.message.setText(message)
        self.progress.setVisible(testing)
        self.progress.setRange(0, total if done else 0)  # Moving until the first result.
        self.progress.setValue(done)
        self._testing = testing
        self.again_button.setText(tr("Stop") if testing else tr("Test again"))
        self.again_button.setVisible(can_test or testing)
        for number, card in enumerate(self.cards):
            card.setVisible(number < len(choices))
            if number < len(choices):
                card.show_server(*choices[number], wanted, ready=not testing)
        self.choose_button.setEnabled(can_choose)

    def show_connection(self, state: str, country: str, code: str, detail: str, server: str,
                        found: dict[str, list[str]], *, problem: bool, busy: bool,
                        can_check: bool) -> None:
        if self.pages.currentIndex() != 1:
            self.pages.setCurrentIndex(1)
            self.pages.currentWidget().setFocus()  # Not on the button that ends it all.
        c = theme.current
        text, shade = {
            engine.CONNECTING: (tr("Connecting to {country}…", country=country), c.text),
            engine.RECONNECTING: (tr("Reconnecting…"), c.warn),
        }.get(state, (tr("You are in {country}", country=country), c.good))
        if problem:
            text, shade = tr("Connected, but there is a problem"), c.bad
        self.status.setText(text)
        color(self.status, shade)
        self.where.setText(detail)
        self.where.setVisible(bool(detail))
        self.spinner.setVisible(busy)
        self.services.show_results(found, code)
        self.server_line.setText(server)
        self.services_button.setVisible(can_check)
        connecting = state == engine.CONNECTING
        self.disconnect_button.setText(tr("Cancel") if connecting else tr("Disconnect"))
        rename(self.disconnect_button, "" if connecting else "danger")
