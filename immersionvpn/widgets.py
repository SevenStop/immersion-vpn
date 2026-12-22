"""Small pieces that both screens use."""
from __future__ import annotations

from PyQt6.QtCore import QPoint, QRect, QRectF, QSize, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QPainter, QPen
from PyQt6.QtWidgets import (
    QFrame, QGridLayout, QHBoxLayout, QLabel, QLayout, QLayoutItem, QMenu, QPushButton, QSizePolicy,
    QVBoxLayout, QWidget,
)

from . import countries, engine, netflix, services, theme
from .i18n import N_, tr

STATUS_NAMES = {
    netflix.FULL: N_("Likely works"), services.COUNTRY: N_("Right country"),
    netflix.ORIGINALS: N_("Originals only"), services.WRONG_COUNTRY: N_("Wrong country"),
    services.UNCONFIRMED: N_("Country unknown"), netflix.BLOCKED: N_("Blocked"),
    netflix.ERROR: N_("Test failed"),
}
_TIPS = {
    netflix.FULL: N_("The service accepts this server. That is no promise that a video plays."),
    services.COUNTRY: N_("The service shows this country, but only says whether it accepts a VPN "
                         "when a video starts."),
    netflix.ORIGINALS: N_("The service has recognised the VPN and offers only its own titles."),
    services.WRONG_COUNTRY: N_("The service sees another country."),
    netflix.BLOCKED: N_("The service has recognised the VPN and refuses it."),
    netflix.ERROR: N_("The service gave no clear answer."),
}


class Flow(QLayout):
    """Places widgets from left to right, and goes on below when a line is full.

    ``columns`` lines them up under each other. Otherwise the widgets that want
    to grow share what is left of their line.
    """

    _BETWEEN = 8  # Lines.

    def __init__(self, spacing: int = 8, columns: bool = False):
        super().__init__()
        self._items: list[QLayoutItem] = []
        self._columns = columns
        self.setSpacing(spacing)
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item: QLayoutItem | None) -> None:
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int) -> QLayoutItem | None:
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index: int) -> QLayoutItem | None:
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def expandingDirections(self) -> Qt.Orientation:
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._place(QRect(0, 0, width, 0), move=False)

    def sizeHint(self) -> QSize:
        return self.minimumSize()

    def minimumSize(self) -> QSize:
        size = QSize()
        for item in self._items:
            if not item.isEmpty():
                size = size.expandedTo(item.sizeHint())
        return size

    def setGeometry(self, rect: QRect) -> None:
        super().setGeometry(rect)
        self._place(rect, move=True)

    def _place(self, rect: QRect, move: bool) -> int:
        gap = self.spacing()
        shown = [(item, item.sizeHint()) for item in self._items if not item.isEmpty()]
        if not shown:
            return 0
        column = 0
        if self._columns:
            widest = max(size.width() for _, size in shown)
            fit = min(len(shown), max(1, (rect.width() + gap) // (widest + gap)))
            column = (rect.width() + gap) // fit - gap
            shown = [(item, QSize(column, size.height())) for item, size in shown]
        lines: list[list[tuple[QLayoutItem, QSize]]] = [[]]
        used = 0
        for item, size in shown:
            if lines[-1] and used + size.width() > rect.width():
                lines.append([])
                used = 0
            lines[-1].append((item, size))
            used += size.width() + gap
        y = rect.y()
        for line in lines:
            tall = max(size.height() for _, size in line)
            if move:
                left = rect.width() + gap - sum(size.width() + gap for _, size in line)
                growing = [item for item, _ in line if not self._columns and item.widget()
                           and item.widget().sizePolicy().horizontalPolicy()
                           == QSizePolicy.Policy.Expanding]
                x = rect.x()
                for item, size in line:
                    width = size.width() + (max(0, left) // len(growing) if item in growing else 0)
                    item.setGeometry(QRect(QPoint(x, y + (tall - size.height()) // 2),
                                           QSize(min(width, rect.width()), size.height())))
                    x += width + gap
            y += tall + self._BETWEEN
        return y - self._BETWEEN - rect.y()


def label(text: str = "", name: str = "", center: bool = False, wrap: bool = False) -> QLabel:
    widget = QLabel(text, objectName=name)
    # Some texts come from volunteers, so none may ever be read as HTML.
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setWordWrap(wrap)
    if center:
        widget.setAlignment(Qt.AlignmentFlag.AlignCenter)
    return widget


def color(widget: QWidget, value: str) -> None:
    widget.setStyleSheet(f"color: {value}")


def rename(widget: QWidget, name: str) -> None:
    """Give a widget that is already visible the style of another name."""
    if widget.objectName() != name:
        widget.setObjectName(name)
        widget.style().unpolish(widget)
        widget.style().polish(widget)


def mark(verdict: str) -> str:
    return ("✓" if verdict in (netflix.FULL, services.COUNTRY) else
            "?" if verdict in (netflix.ERROR, services.UNCONFIRMED) else "✕")


def shade(verdict: str) -> str:
    c = theme.current
    return {"": "", netflix.FULL: c.good, services.COUNTRY: c.good, netflix.BLOCKED: c.bad,
            netflix.ERROR: c.muted}.get(verdict, c.warn)


def status_text(verdict: str, region: str = "") -> str:
    if not verdict:
        return "–"
    text = tr(STATUS_NAMES.get(verdict, verdict))
    if region and verdict == services.WRONG_COUNTRY:
        return f"{text} ({countries.name(region)})"
    return text


def tip(verdict: str) -> str:
    return tr(_TIPS[verdict]) if verdict in _TIPS else ""


class Verdicts(QWidget):
    """What each service said, as short marks in rows or as a small table."""

    def __init__(self, table: bool = False):
        super().__init__()
        self.table = table
        self.labels: list[QLabel] = []
        self._across = 2 if table else 4
        self._layout = QGridLayout(self)
        self._layout.setHorizontalSpacing(24 if table else 14)
        self._layout.setVerticalSpacing(7 if table else 2)
        if not table:
            self._layout.setColumnStretch(self._across, 1)
        self._layout.setContentsMargins(0, 0, 0, 0)

    def show_results(self, found: dict[str, list[str]], country: str) -> None:
        items = []
        for key, service in services.ALL.items():  # Always in the same order.
            answer = found.get(key)
            if not answer:
                continue
            verdict = services.verdict(service, answer, country)
            if self.table:
                items += [(service.name, theme.current.muted, verdict),
                          (f"{mark(verdict)}  {status_text(verdict, answer[1])}",
                           shade(verdict), verdict)]
            else:
                items.append((f"{mark(verdict)} {service.name}", shade(verdict), verdict))
        while len(self.labels) < len(items):
            widget, number = label(), len(self.labels)
            self._layout.addWidget(widget, number // self._across, number % self._across)
            self.labels.append(widget)
        for widget in self.labels[len(items):]:
            widget.hide()
        for widget, (text, value, verdict) in zip(self.labels, items):
            widget.setText(text)
            widget.setToolTip(tip(verdict))
            color(widget, value)
            widget.show()
        self.setVisible(bool(items))


class _StayingMenu(QMenu):
    """A menu that stays open while its items are ticked."""

    def mouseReleaseEvent(self, event) -> None:
        action = self.activeAction()
        if action and action.isCheckable() and action.isEnabled():
            action.trigger()
        else:
            super().mouseReleaseEvent(event)

    def keyPressEvent(self, event) -> None:
        action = self.activeAction()
        if event.key() == Qt.Key.Key_Space and action and action.isCheckable():
            action.trigger()
        else:
            super().keyPressEvent(event)


class CheckMenu(QPushButton):
    """A button that opens a list in which any number of items can be ticked."""
    changed = pyqtSignal()

    def __init__(self, title: str):
        super().__init__(objectName="filter")
        self.title = title
        self.setAccessibleName(title)
        self.actions_by_key: dict[str, object] = {}
        self._ticked: list[str] = []
        self._names: dict[str, str] = {}
        self.list = _StayingMenu(self)
        self.setMenu(self.list)

    def fill(self, groups: list[tuple[str, list[tuple[str, str]]]]) -> None:
        """Groups of keys and names. A group with a title gets a list of its own."""
        self.list.clear()
        self.actions_by_key.clear()
        self._names = {key: name for _, items in groups for key, name in items}
        self._add(tr("Any"), "", self.list)
        self.list.addSeparator()
        for title, items in groups:
            menu = self.list
            if title:
                menu = _StayingMenu(title.replace("&", "&&"), self.list)
                self.list.addMenu(menu)
            for key, name in items:
                self._add(name, key, menu)
        self._show()

    def _add(self, name: str, key: str, menu: QMenu) -> None:
        action = menu.addAction(name.replace("&", "&&"))
        action.setCheckable(True)
        action.triggered.connect(lambda on, k=key: self._tick(k, on))
        self.actions_by_key[key] = action

    def _tick(self, key: str, on: bool) -> None:
        if not key:
            self._ticked = []
        elif on:
            self._ticked = [*(k for k in self._ticked if k != key), key]
        else:
            self._ticked = [k for k in self._ticked if k != key]
        self._show()
        self.changed.emit()

    def ticked(self) -> list[str]:
        return list(self._ticked)

    def set_ticked(self, keys: list[str]) -> None:
        self._ticked = list(dict.fromkeys(keys))
        self._show()

    def _show(self) -> None:
        for key, action in self.actions_by_key.items():
            action.setChecked(key in self._ticked if key else not self._ticked)
        names = [self._names.get(key, key) for key in self._ticked]
        text = (tr("{title}: any", title=self.title) if not names else
                tr("{title}: {value}", title=self.title,
                   value=names[0] if len(names) == 1 else len(names)))
        self.setText(text.replace("&", "&&") + " ▾")
        self.setToolTip(", ".join(names))


class TorPanel(QFrame):
    """Opens a browser window that goes through Tor, and says what it is not."""
    asked = pyqtSignal()

    def __init__(self):
        super().__init__(objectName="card")
        self.warning = label(tr("Only for browsing"), wrap=True)
        self.status = label(name="muted", wrap=True)
        self.button = QPushButton()
        self.button.clicked.connect(self.asked)
        self.spinner = Spinner(20)
        head = QHBoxLayout()
        head.addWidget(label("Tor", "cardTitle"))
        head.addWidget(self.warning, 1)
        head.addWidget(self.spinner)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.addLayout(head)
        layout.addWidget(self.status)
        layout.addWidget(self.button)

    def show_state(self, state: str, message: str) -> None:
        color(self.warning, theme.current.bad)
        self.spinner.setVisible(state == engine.CONNECTING)
        self.button.setText(tr("Open a Tor window") if state in (
            engine.DISCONNECTED, engine.FAILED) else tr("Stop Tor"))
        if state == engine.CONNECTING:
            text = tr("Starting Tor…") + (f" {message} %" if message else "")
        elif state == engine.CONNECTED:
            address, _, code = message.partition(" ")
            text = tr("The Tor window shows you as {address} ({country}). Everything else keeps "
                      "your usual address.", address=address, country=countries.name(code, "?"))
        elif state == engine.FAILED:
            text = tr(message)
        else:
            text = tr("All other windows and apps keep your usual address.")
        self.status.setText(text)


class Spinner(QWidget):
    """A circle that turns for as long as it is visible."""

    def __init__(self, size: int):
        super().__init__()
        self.angle = 0
        self._timer = QTimer(self, interval=16)
        self._timer.timeout.connect(self._turn)
        self.setFixedSize(size, size)

    def _turn(self) -> None:
        self.angle = (self.angle + 6) % 360
        self.update()

    def showEvent(self, event) -> None:
        self._timer.start()

    def hideEvent(self, event) -> None:
        self._timer.stop()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        width = max(2, self.width() // 11)
        area = QRectF(self.rect()).adjusted(width, width, -width, -width)
        painter.setPen(QPen(QColor(theme.current.line), width))
        painter.drawEllipse(area)
        painter.setPen(QPen(QColor(theme.current.accent), width, cap=Qt.PenCapStyle.FlatCap))
        painter.drawArc(area, -self.angle * 16, 100 * 16)
