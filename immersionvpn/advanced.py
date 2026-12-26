"""The advanced screen: every server, every measurement, and full control."""
from __future__ import annotations

import csv
import time
from collections.abc import Iterable
from dataclasses import dataclass, replace

from PyQt6.QtCore import QAbstractTableModel, QModelIndex, Qt, pyqtSignal
from PyQt6.QtGui import QAction, QColor, QFont, QFontMetrics, QGuiApplication, QKeySequence
from PyQt6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QFormLayout, QFrame, QHBoxLayout, QHeaderView,
    QLineEdit, QMenu, QProgressBar, QPushButton, QScrollArea, QSizePolicy, QSpinBox, QTableView,
    QVBoxLayout, QWidget,
)

from . import countries, engine, services, sources, theme
from .i18n import N_, tr
from .filters import UNTESTED, UNUSABLE, Filters
from .netflix import FULL
from .servers import Server
from .storage import BROKEN, FULL_UP, OFFLINE, OK, REFUSED, Storage, TestResult
from .tester import cost, verdict, waiting_time, works_with
from .widgets import STATUS_NAMES as SERVICE_NAMES
from .widgets import CheckMenu, Flow, Spinner, TorPanel, Verdicts, color, label, mark, shade, status_text, tip

STATUS_NAMES = {
    OK: N_("Works"), FULL_UP: N_("Server full"), OFFLINE: N_("Offline"), BROKEN: N_("No traffic"),
    REFUSED: N_("Login refused"),
}
_STATUS_TIPS = {
    OK: N_("The server let us in and carried traffic."),
    FULL_UP: N_("The server is running, but every place is taken. It turned us away several times, "
                "so its speed and services could not be tested. Places often free up: try again "
                "later."),
    OFFLINE: N_("The server did not answer."),
    BROKEN: N_("The server answered, but no traffic came through."),
    REFUSED: N_("The server did not accept the user name or password."),
}
_STATUS_ORDER = (OK, FULL_UP, REFUSED, BROKEN, OFFLINE)
_SERVICE_ORDER = tuple(SERVICE_NAMES)
LAST = float("inf")


@dataclass(frozen=True)
class Column:
    key: str
    title: str
    tip: str = ""
    right: bool = False


COLUMNS = (
    Column("star", "★", N_("Favourites")),
    Column("country", N_("Country")),
    Column("name", N_("Server")),
    Column("status", N_("Status"), N_("Whether the server let us in and carried traffic")),
    Column("ping", N_("Ping"), N_("Round trip from this computer. Lower is better."), True),
    Column("speed", N_("Speed"), N_("Measured by downloading through the server"), True),
    *(Column(service.key, service.name, N_("Whether the service accepts this server"))
      for service in services.ALL.values()),  # Only those offered are shown.
    Column("local", N_("Local services"),
           N_("How many services of the server's own country accept it. Select a server to see "
              "which.")),
    Column("users", N_("Users"), N_("Servers with about 90 users or more are often full"), True),
    Column("protocol", N_("Protocol")),
    Column("exit", N_("Exit address"), N_("The address websites see")),
    Column("record", N_("Track record"), N_("How many of our tests it passed"), True),
    Column("claimed", N_("Claimed speed"), N_("VPN Gate's own figure. It is rarely true."), True),
    Column("uptime", N_("Uptime"), "", True),
    Column("operator", N_("Operator")),
    Column("source", N_("Source"), N_("Who offers this server")),
    Column("tested", N_("Tested"), "", True),
)
_SERVICES = services.ALL
_INDEX = {column.key: number for number, column in enumerate(COLUMNS)}


def duration(seconds: float) -> str:
    minutes = int(seconds // 60)
    if minutes < 60:
        return tr("{n} min", n=minutes)
    if minutes < 48 * 60:
        return tr("{n} h", n=minutes // 60)
    return tr("{n} days", n=minutes // 1440)


def source_name(key: str) -> str:
    return tr(sources.NAMES[key]) if key == sources.OWN else sources.NAMES[key]


def local_results(server: Server, result: TestResult | None) -> dict[str, list[str]]:
    return {service.key: result.services[service.key]
            for service in services.local_to(server.country_code)
            if result and service.key in result.services}


def local_working(server: Server, result: TestResult | None) -> int:
    return sum(works_with(server, result, services.ALL[key])
               for key in local_results(server, result))


def cell_text(key: str, server: Server, result: TestResult | None, favourite: bool) -> str:
    if key == "star":
        return "★" if favourite else ""
    if key == "country":
        return countries.name(server.country_code, server.country) if server.country_code \
            else tr("Country unknown")
    if key == "source":
        return source_name(server.source)
    if key == "name":
        return server.hostname
    if key == "users":
        return str(server.sessions) if server.source == sources.GATE else "–"
    if key == "protocol":
        kind = "WireGuard" if server.config.proto == "wireguard" else server.config.proto.upper()
        return f"{kind} {server.config.port}"
    if key == "claimed":
        return tr("{speed} Mbps", speed=f"{server.speed_mbps:,.0f}") if server.speed_bps else "–"
    if key == "uptime":
        return duration(server.uptime_ms / 1000) if server.source == sources.GATE else "–"
    if key == "operator":
        return server.operator
    if not result:
        return "–"
    if key == "status":
        return tr(STATUS_NAMES.get(result.status, "–"))
    if key == "ping":
        return tr("{ping} ms", ping=result.ping) if result.ping is not None else "–"
    if key == "speed":
        return tr("{speed} Mbps", speed=f"{result.speed:.1f}") if result.speed else "–"
    if key in _SERVICES:
        found = result.services.get(key)
        return status_text(verdict(server, result, _SERVICES[key]), found[1] if found else "")
    if key == "local":
        tested = local_results(server, result)
        if tested and all(found[0] == services.ERROR for found in tested.values()):
            return tr(SERVICE_NAMES[services.ERROR])
        return f"{local_working(server, result)}/{len(tested)}" if tested else "–"
    if key == "exit":
        return f"{result.address} ({result.country})" if result.address else "–"
    if key == "record":
        return f"{result.good}/{result.tried}" if result.tried else "–"
    return duration(max(0, time.time() - result.time))


def why_empty(key: str, server: Server, result: TestResult | None) -> str:
    """Why a cell has no measurement. Empty if it has one."""
    if key not in ("ping", "speed", "local", "exit", *_SERVICES) \
            or cell_text(key, server, result, False) != "–":
        return ""
    if key in _SERVICES and not services.offered_in(_SERVICES[key], server.country_code):
        return tr("This service is not offered in the server's country.")
    if not result:
        return tr("Not tested yet.")
    if result.status != OK:
        return tr(_STATUS_TIPS.get(result.status, "The server did not answer."))
    if key == "speed":
        return tr("Only the most promising servers are timed, to keep tests short. To measure this "
                  "one, select it and choose “Test selected”.")
    if key == "local" and not services.local_to(server.country_code):
        return tr("We know no service of this country to test.")
    return tr("Not tested yet.")


def sort_value(key: str, server: Server, result: TestResult | None, favourite: bool,
               wanted: Iterable[services.Service] = services.MAJOR):
    """Smaller is better. Unknown values are LAST in either direction."""
    if key == "star":
        return not favourite
    if key in ("country", "name", "operator", "source"):
        return cell_text(key, server, result, favourite).lower() or LAST
    if key in ("users", "uptime") and server.source != sources.GATE:
        return LAST
    if key == "users":
        return server.sessions
    if key == "protocol":
        return server.config.proto, server.config.port
    if key == "claimed":
        return server.speed_bps or LAST
    if key == "uptime":
        return server.uptime_ms
    if not result:
        return LAST
    if key == "status":
        return (_STATUS_ORDER.index(result.status), cost(server, result, wanted)) \
            if result.status in _STATUS_ORDER else LAST
    if key == "ping":
        return LAST if result.ping is None else result.ping
    if key == "speed":
        return result.speed or LAST
    if key in _SERVICES:
        answer = verdict(server, result, _SERVICES[key])
        return (_SERVICE_ORDER.index(answer), waiting_time(server, result)) \
            if answer in _SERVICE_ORDER else LAST
    if key == "local":
        return (-local_working(server, result), waiting_time(server, result)) \
            if local_results(server, result) else LAST
    if key == "exit":
        return result.address or LAST
    if key == "record":
        return (result.good / result.tried, result.good) if result.tried else LAST
    return -result.time


class ServerModel(QAbstractTableModel):
    """The visible rows, already filtered and sorted.

    Doing both here, once per update, is far cheaper than a proxy model that
    calls back into Python for every comparison while results stream in.
    """

    def __init__(self, storage: Storage):
        super().__init__()
        self.storage = storage
        self.rows: list[Server] = []
        self.column, self.descending = _INDEX["status"], False

    def show(self, servers: list[Server]) -> None:
        key = COLUMNS[self.column].key
        favourites = set(self.storage.settings.favourites)
        wanted = services.wanted(self.storage.settings)
        known, unknown = [], []
        for server in servers:
            value = sort_value(
                key, server, self.storage.results.get(server.key), server.key in favourites,
                wanted)
            (unknown if value is LAST else known).append((value, server.hostname, server))
        known.sort(key=lambda item: item[:2], reverse=self.descending)
        rows = [item[2] for item in (*known, *unknown)]
        if [server.key for server in rows] == [server.key for server in self.rows]:
            self.rows = rows
            if rows:
                self.dataChanged.emit(self.index(0, 0), self.index(len(rows) - 1, len(COLUMNS) - 1))
            return
        self.layoutAboutToBeChanged.emit()
        before = self.persistentIndexList()
        keys = [self.rows[index.row()].key for index in before]
        self.rows = rows
        places = {server.key: row for row, server in enumerate(rows)}
        self.changePersistentIndexList(before, [
            self.index(places[key], index.column()) if key in places else QModelIndex()
            for key, index in zip(keys, before)])
        self.layoutChanged.emit()

    def rowCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(COLUMNS)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal:
            column = COLUMNS[section]
            if role == Qt.ItemDataRole.DisplayRole:
                return tr(column.title)
            if role == Qt.ItemDataRole.ToolTipRole:
                return tr(column.tip) if column.tip else None
            if role == Qt.ItemDataRole.TextAlignmentRole:
                return (Qt.AlignmentFlag.AlignRight if column.right
                        else Qt.AlignmentFlag.AlignLeft) | Qt.AlignmentFlag.AlignVCenter
        return None

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or index.row() >= len(self.rows):
            return None
        server, key = self.rows[index.row()], COLUMNS[index.column()].key
        result = self.storage.results.get(server.key)
        if role == Qt.ItemDataRole.DisplayRole:
            return cell_text(key, server, result, server.key in self.storage.settings.favourites)
        if role == Qt.ItemDataRole.ForegroundRole:
            value = self._shade(key, server, result)
            return QColor(value) if value else None
        if role == Qt.ItemDataRole.ToolTipRole:
            if result and key == "status":
                return tr(_STATUS_TIPS.get(result.status, "")) or None
            if key in _SERVICES and (text := tip(verdict(server, result, _SERVICES[key]))):
                return text
            return why_empty(key, server, result) or None
        if role == Qt.ItemDataRole.TextAlignmentRole and COLUMNS[index.column()].right:
            return Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        return None

    @staticmethod
    def _shade(key: str, server: Server, result: TestResult | None) -> str:
        c = theme.current
        if key == "star":
            return c.warn
        if result and key == "status":
            return {OK: c.good, FULL_UP: c.warn}.get(result.status, c.bad)
        if result and key in _SERVICES:
            return shade(verdict(server, result, _SERVICES[key]))
        return ""


class FrozenTable(QTableView):
    """A table whose first columns stay in place while the others scroll sideways.

    A second view of the same rows lies over the left edge and shows only those
    columns; Qt's "frozen column" example does the same.
    """

    FROZEN = 3  # The star, the country and the server's name.

    def __init__(self):
        super().__init__()
        self.frozen = QTableView(self, objectName="frozen")
        self.frozen.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.frozen.verticalHeader().hide()
        self.frozen.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.frozen.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.frozen.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        self.viewport().stackUnder(self.frozen)
        self.horizontalHeader().sectionResized.connect(self._resized)
        self.horizontalHeader().sectionMoved.connect(self._moved)
        self.verticalHeader().sectionResized.connect(
            lambda row, _, size: self.frozen.setRowHeight(row, size))
        self.frozen.verticalScrollBar().valueChanged.connect(self.verticalScrollBar().setValue)
        self.verticalScrollBar().valueChanged.connect(self.frozen.verticalScrollBar().setValue)
        self.frozen.horizontalHeader().sortIndicatorChanged.connect(
            self.horizontalHeader().setSortIndicator)
        self.horizontalHeader().sortIndicatorChanged.connect(
            self.frozen.horizontalHeader().setSortIndicator)

    def setModel(self, model) -> None:
        super().setModel(model)
        self.frozen.setModel(model)
        self.frozen.setSelectionModel(self.selectionModel())
        for column in range(model.columnCount()):
            self.frozen.setColumnHidden(column, column >= self.FROZEN)
        self._place()

    def setColumnHidden(self, column: int, hide: bool) -> None:
        super().setColumnHidden(column, hide)
        if column < self.FROZEN:
            self.frozen.setColumnHidden(column, hide)
            self._place()

    def setFont(self, font) -> None:
        super().setFont(font)
        self.frozen.setFont(font)

    def _resized(self, column: int, _, size: int) -> None:
        if column < self.FROZEN:
            self.frozen.setColumnWidth(column, size)
            self._place()

    def _moved(self, *_) -> None:
        """Keep the frozen columns first, in their own order."""
        header = self.horizontalHeader()
        header.blockSignals(True)
        for column in range(self.FROZEN):
            if header.visualIndex(column) != column:
                header.moveSection(header.visualIndex(column), column)
        header.blockSignals(False)

    def width_frozen(self) -> int:
        return sum(self.columnWidth(c) for c in range(self.FROZEN) if not self.isColumnHidden(c))

    def _place(self) -> None:
        frame = self.frameWidth()
        self.frozen.setGeometry(
            self.verticalHeader().width() + frame, frame, self.width_frozen(),
            self.viewport().height() + self.horizontalHeader().height())

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._place()

    def updateGeometries(self) -> None:
        super().updateGeometries()
        if hasattr(self, "frozen"):
            self._place()

    def scrollTo(self, index, hint=QAbstractItemView.ScrollHint.EnsureVisible) -> None:
        if index.column() >= self.FROZEN:  # Never under the frozen columns.
            super().scrollTo(index, hint)
        else:
            row = self.model().index(index.row(), self.FROZEN)
            super().scrollTo(row if row.isValid() else index, hint)


class AdvancedPage(QWidget):
    connect_asked = pyqtSignal(object)
    connect_best = pyqtSignal()
    disconnect_asked = pyqtSignal()
    test_asked = pyqtSignal(object)  # The servers to test.
    test_selected = pyqtSignal(object)  # The same, and the user wants to know every speed.
    cancel_asked = pyqtSignal()
    refresh_asked = pyqtSignal()
    export_profile = pyqtSignal(object)
    remove_profiles = pyqtSignal(list)
    check_services = pyqtSignal()

    def __init__(self, storage: Storage):
        super().__init__()
        self.storage = storage
        self.servers: list[Server] = []
        self._tested = ""  # How far a test is.
        self._testing = self._active = self._loading = False
        self._build()

    def _build(self) -> None:
        self.filters = Filters.load(self.storage.settings.filters)
        self.country_menu = CheckMenu(tr("Countries"))
        self.service_menu = CheckMenu(tr("Services"))
        self.service_menu.fill([
            ("", [(s.key, s.name) for s in services.MAJOR]),
            *sorted(((countries.name(min(places)) if len(places) == 1
                      else tr("Several countries"), [(s.key, s.name) for s in group])
                     for places, group in services.by_country() if len(places) == 1),
                    key=lambda item: item[0]),
            *((tr("Several countries"), [(s.key, s.name) for s in group])
              for places, group in services.by_country() if len(places) > 1)])
        self.match_box = QComboBox()
        self.match_box.addItem(tr("All of them"), False)
        self.match_box.addItem(tr("At least one"), True)
        self.match_box.setToolTip(tr("Whether a server must work with all of the ticked services"))
        self.match_box.setAccessibleName(self.match_box.toolTip())
        self.search_box = QLineEdit()
        self.search_box.setPlaceholderText(tr("Search"))
        self.search_box.setToolTip(tr(
            "Name, address, operator or port. Every word must match; put - before a word to "
            "leave out what contains it."))
        self.search_box.setMinimumWidth(110)
        self.search_box.setClearButtonEnabled(True)
        self.more_button = QPushButton(objectName="filter")
        self.more_button.setCheckable(True)
        self.clear_button = QPushButton(tr("Clear filters"), objectName="quiet")
        self.clear_button.clicked.connect(self.clear_filters)
        top = Flow()
        for widget in (self.country_menu, self.service_menu, self.match_box, self.search_box,
                       self.more_button, self.clear_button):
            top.addWidget(widget)

        self.status_menu = CheckMenu(tr("Status"))
        self.status_menu.fill([("", [(key, tr(name)) for key, name in (
            *STATUS_NAMES.items(), (UNTESTED, N_("Not tested")))])])
        self.source_menu = CheckMenu(tr("Source"))
        self.source_menu.fill([("", [(key, source_name(key)) for key in sources.NAMES])])
        self.protocol_box = QComboBox()
        for text, value in ((tr("Any"), ""), ("TCP", "tcp"), ("UDP", "udp"),
                            ("WireGuard", "wireguard")):
            self.protocol_box.addItem(text, value)
        self.protocol_box.setAccessibleName(tr("Protocol"))
        self.numbers: dict[str, QSpinBox] = {}
        for name, step, unit in (("min_speed", 5, " Mbps"), ("max_ping", 50, " ms"),
                                 ("max_users", 10, ""), ("min_uptime", 24, " h"),
                                 ("min_record", 10, " %")):
            self.numbers[name] = box = QSpinBox()
            box.setRange(0, Filters.LIMITS[name])
            box.setSingleStep(step)
            box.setSuffix(unit)
            box.setSpecialValueText(tr("Any"))
            box.valueChanged.connect(self._filters_changed)
        widest = max(box.sizeHint().width() for box in self.numbers.values())
        for box in self.numbers.values():
            box.setFixedWidth(max(92, widest))
        self.offline_box = QCheckBox(tr("Hide unusable"))
        self.offline_box.setToolTip(tr("Hide servers that are offline or carried no traffic"))
        self.star_box = QCheckBox(tr("Favourites"))
        self.same_box = QCheckBox(tr("Seen in the listed country"))
        self.same_box.setToolTip(tr("Websites see an address in the country that VPN Gate lists"))
        self.more = QFrame(objectName="card")
        grid = Flow(18, columns=True)
        for text, box in (
            (tr("Speed, at least"), self.numbers["min_speed"]),
            (tr("Ping, at most"), self.numbers["max_ping"]),
            (tr("Users, at most"), self.numbers["max_users"]),
            (tr("Uptime, at least"), self.numbers["min_uptime"]),
            (tr("Tests passed, at least"), self.numbers["min_record"]),
            (tr("Protocol"), self.protocol_box),
        ):
            box.setAccessibleName(text)
            pair = QWidget()
            line = QHBoxLayout(pair)
            line.setContentsMargins(0, 0, 0, 0)
            line.addWidget(label(text, "muted"), 1)
            line.addWidget(box)
            grid.addWidget(pair)
        last = Flow(16)
        for widget in (self.status_menu, self.source_menu, self.offline_box, self.star_box, self.same_box):
            last.addWidget(widget)
        inside = QVBoxLayout(self.more)
        inside.setContentsMargins(12, 10, 12, 10)
        inside.setSpacing(10)
        inside.addLayout(grid)
        inside.addLayout(last)
        self._show_filters()
        self.more.setVisible(self.filters.count_more() > 0)
        self.more_button.setChecked(self.filters.count_more() > 0)
        self.more_button.toggled.connect(self.more.setVisible)
        self.more_button.toggled.connect(lambda *_: self._show_filters())
        for menu in (self.country_menu, self.service_menu, self.status_menu, self.source_menu):
            menu.changed.connect(self._filters_changed)
        for box in (self.match_box, self.protocol_box):
            box.currentIndexChanged.connect(self._filters_changed)
        for box in (self.offline_box, self.star_box, self.same_box):
            box.toggled.connect(self._filters_changed)
        self.search_box.textChanged.connect(self.refresh)

        self.model = ServerModel(self.storage)
        self.table = FrozenTable()
        self.table.setModel(self.model)
        self.table.setFont(QGuiApplication.font())  # Windows would use another for tables.
        frozen = self.table.frozen
        for view in (self.table, frozen):
            view.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
            view.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
            view.setAlternatingRowColors(True)
            view.setShowGrid(False)
            view.setWordWrap(False)
            view.verticalHeader().hide()
            view.verticalHeader().setDefaultSectionSize(30)
            view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            view.doubleClicked.connect(lambda *_: self._connect_selected())
        self.table.customContextMenuRequested.connect(self._menu)
        frozen.customContextMenuRequested.connect(lambda position: self._menu(
            frozen.viewport().mapTo(self.table.viewport(), position)))
        self.table.selectionModel().selectionChanged.connect(lambda *_: self._selection_changed())
        header = self.table.horizontalHeader()
        header.setSectionsMovable(True)
        header.setSectionsClickable(True)
        header.setSortIndicatorShown(True)
        header.setSortIndicator(self.model.column, Qt.SortOrder.AscendingOrder)
        header.sortIndicatorChanged.connect(self._sort)
        header.setMinimumSectionSize(34)
        for key, width in (("star", 34), ("country", 112), ("name", 112), ("status", 78),
                           ("ping", 72), ("speed", 92), *((key, 104) for key in _SERVICES),
                           ("local", 104), ("users", 62),
                           ("protocol", 88), ("exit", 160), ("record", 92), ("claimed", 104),
                           ("uptime", 76), ("operator", 200), ("source", 96),
                           ("tested", 76)):
            self.table.setColumnWidth(_INDEX[key], max(width, self._needed(key)))
        for heading in (header, frozen.horizontalHeader()):
            heading.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            heading.customContextMenuRequested.connect(
                lambda position, h=heading: self._column_menu(h.mapToGlobal(position)))
        frozen.horizontalHeader().setSectionsClickable(True)
        frozen.horizontalHeader().setSortIndicatorShown(True)
        frozen.horizontalHeader().setSortIndicator(self.model.column, Qt.SortOrder.AscendingOrder)
        frozen.horizontalHeader().setMinimumSectionSize(34)
        self._shown = {service.key for service in services.shown(self.storage.settings)}
        for number, column in enumerate(COLUMNS):
            self.table.setColumnHidden(number, not self._offered(column.key)
                                       or column.key in self.storage.settings.hidden_columns)
        self.empty = label(name="muted", center=True, wrap=True)

        self.refresh_button = QPushButton(tr("Update list"))
        self.refresh_button.clicked.connect(self.refresh_asked)
        self.test_button = QPushButton(tr("Test shown servers"))
        self.test_button.clicked.connect(lambda: self.test_asked.emit(list(self._to_test())))
        self.test_selected_button = QPushButton(tr("Test selected"))
        self.test_selected_button.clicked.connect(lambda: self.test_selected.emit(self.selected()))
        self.cancel_button = QPushButton(tr("Stop test"))
        self.cancel_button.clicked.connect(self.cancel_asked)
        self.count = label(name="muted")
        self.unusable_button = QPushButton(objectName="quiet")
        self.unusable_button.clicked.connect(self.offline_box.toggle)
        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        # On a line of its own, which is kept free, so nothing moves when a test begins.
        policy = self.progress.sizePolicy()
        policy.setRetainSizeWhenHidden(True)
        self.progress.setSizePolicy(policy)
        self.count.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.count.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        actions = Flow()
        for widget in (self.refresh_button, self.test_button, self.test_selected_button,
                       self.cancel_button, self.count, self.unusable_button):
            actions.addWidget(widget)

        left = QVBoxLayout()
        left.addLayout(top)
        left.addWidget(self.more)
        left.addWidget(self.table, 1)
        left.addWidget(self.empty, 1)
        left.addWidget(self.progress)
        left.addLayout(actions)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(14)
        layout.addLayout(left, 1)
        layout.addWidget(self._build_side())

        for keys, action in (
            (QKeySequence(Qt.Key.Key_Return), self._connect_selected),
            (QKeySequence("F5"), self.refresh_button.click),
            (QKeySequence("Ctrl+T"), self.test_button.click),
            (QKeySequence("Ctrl+F"), self.search_box.setFocus),
            (QKeySequence("Ctrl+D"), self._toggle_favourite),
        ):
            shortcut = QAction(self)
            shortcut.setShortcut(keys)
            shortcut.setShortcutContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            shortcut.triggered.connect(action)
            # Return must still work normally inside the search box.
            (self.table if keys == QKeySequence(Qt.Key.Key_Return) else self).addAction(shortcut)

    def _offered(self, key: str) -> bool:
        """Whether a column may be shown: one for a service only if the settings offer it."""
        return key not in _SERVICES or key in self._shown

    def _needed(self, key: str) -> int:
        """How wide a column must be for its title and its usual texts in this language."""
        title = QFont(self.table.font())
        title.setBold(True)
        column = COLUMNS[_INDEX[key]]
        needed = QFontMetrics(title).horizontalAdvance(tr(column.title)) + 18
        texts = [tr(name) for name in STATUS_NAMES.values()] if key == "status" else \
            [tr(SERVICE_NAMES[status]) for status in (FULL, services.COUNTRY)] if key in _SERVICES else []
        metrics = self.table.fontMetrics()
        # The status column is sorted at first, so its title also has an arrow.
        return max([needed + (18 if key == "status" else 0),
                    *(metrics.horizontalAdvance(text) + 26 for text in texts)])

    def _build_side(self) -> QWidget:
        side = QWidget()
        layout = QVBoxLayout(side)
        layout.setContentsMargins(16, 16, 16, 16)
        self.status = label(name="cardTitle", wrap=True)
        self.spinner = Spinner(20)
        head = QHBoxLayout()
        head.addWidget(self.status, 1)
        head.addWidget(self.spinner)
        layout.addLayout(head)
        self.status_detail = label(name="muted", wrap=True)
        self.usage = label(name="muted", wrap=True)
        self.usage.setToolTip(tr("Time and data since connecting"))
        self.services = Verdicts(table=True)
        self.best_button = QPushButton(tr("Choose for me"))
        self.best_button.setToolTip(tr("Uses the best server among those shown"))
        self.best_button.clicked.connect(self.connect_best)
        self.connect_button = QPushButton(tr("Connect to selected"), objectName="primary")
        self.connect_button.clicked.connect(self._connect_selected)
        self.disconnect_button = QPushButton(tr("Disconnect"), objectName="danger")
        self.disconnect_button.clicked.connect(self.disconnect_asked)
        self.services_button = QPushButton(tr("Check streaming services again"))
        self.services_button.clicked.connect(self.check_services)
        for widget in (self.status_detail, self.usage, self.services, self.connect_button, self.best_button,
                       self.disconnect_button, self.services_button):
            layout.addWidget(widget)
        self.tor = TorPanel()
        layout.addWidget(self.tor)
        divider = QFrame(objectName="divider")
        divider.setFixedHeight(1)
        layout.addSpacing(8)
        layout.addWidget(divider)
        layout.addSpacing(4)
        layout.addWidget(label(tr("Selected server"), "heading"))
        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft)
        self.details = {}
        for key, title in (
            ("name", tr("Server")), ("address", tr("Address")), ("country", tr("Country")),
            ("protocol", tr("Protocol")), ("exit", tr("Exit address")), ("uptime", tr("Uptime")),
            ("logs", tr("Keeps logs")), ("operator", tr("Operator")), ("message", tr("Message")),
            ("source", tr("Source")),
        ):
            value = label("–", wrap=True)
            value.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            self.details[key] = value
            form.addRow(label(title, "muted"), value)
        layout.addLayout(form)
        layout.addSpacing(8)
        self.selected_services = Verdicts(table=True)
        layout.addWidget(self.selected_services)
        layout.addStretch(1)
        area = QScrollArea(objectName="card")  # On a small screen not everything fits.
        area.setWidget(side)
        area.setWidgetResizable(True)
        area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        # Some languages need more room for the longest button.
        buttons = self.best_button, self.connect_button, self.disconnect_button, self.services_button
        for button in buttons:
            button.ensurePolished()
        area.setFixedWidth(max(290, max(button.sizeHint().width() for button in buttons) + 34))
        side.setAutoFillBackground(False)
        area.viewport().setAutoFillBackground(False)
        return area

    # -- filtering ----------------------------------------------------------

    def set_servers(self, servers: list[Server]) -> None:
        self.servers = servers
        counts: dict[str, list] = {}
        for server in servers:
            counts.setdefault(server.country_code, [server.country, 0])[1] += 1
        ordered = sorted(counts.items(), key=lambda item: (-item[1][1], item[0]))
        # Ticked countries stay in the list even while they have no server.
        missing = [code for code in self.filters.countries if code not in counts]
        self.country_menu.fill([("", [
            *((code, f"{countries.name(code, name)} ({count})") for code, (name, count) in ordered),
            *((code, f"{countries.name(code)} (0)") for code in missing)])])
        self.country_menu.set_ticked(self.filters.countries)
        self.refresh()

    def set_country(self, code: str) -> None:
        """Follow the country chosen on the main screen."""
        self.country_menu.set_ticked([code] if code else [])
        self._filters_changed()

    def _show_filters(self) -> None:
        """Make the widgets show the filters."""
        f = self.filters
        boxes = (self.match_box, self.protocol_box, *self.numbers.values(), self.offline_box,
                 self.star_box, self.same_box)
        for box in boxes:
            box.blockSignals(True)
        self.country_menu.set_ticked(f.countries)
        self.service_menu.set_ticked(f.services)
        self.status_menu.set_ticked(f.statuses)
        self.source_menu.set_ticked(f.sources)
        self.match_box.setCurrentIndex(int(f.any_service))
        self.protocol_box.setCurrentIndex(self.protocol_box.findData(f.protocol))
        for name, box in self.numbers.items():
            box.setValue(getattr(f, name))
        self.offline_box.setChecked(f.hide_unusable)
        self.star_box.setChecked(f.favourites)
        self.same_box.setChecked(f.same_country)
        for box in boxes:
            box.blockSignals(False)
        self.match_box.setVisible(len(f.services) > 1)
        self.offline_box.setEnabled(not f.statuses)  # The chosen statuses decide.
        count = f.count_more() + f.favourites
        arrow = "▴" if self.more_button.isChecked() else "▾"
        self.more_button.setText(
            (tr("More filters ({n})", n=count) if count else tr("More filters")) + " " + arrow)

    def _filters_changed(self, *_) -> None:
        self.filters = Filters(
            countries=self.country_menu.ticked(), services=self.service_menu.ticked(),
            any_service=self.match_box.currentData(), statuses=self.status_menu.ticked(),
            sources=self.source_menu.ticked(),
            hide_unusable=self.offline_box.isChecked(), protocol=self.protocol_box.currentData(),
            same_country=self.same_box.isChecked(), favourites=self.star_box.isChecked(),
            **{name: box.value() for name, box in self.numbers.items()})
        self.storage.settings.filters = self.filters.save()
        self._show_filters()
        self.storage.save_settings()
        self.refresh()

    def clear_filters(self) -> None:
        self.filters = Filters(hide_unusable=self.filters.hide_unusable)
        self._show_filters()
        self.search_box.clear()
        self._filters_changed()

    def _matches(self, unusable: bool = False) -> list[Server]:
        settings = self.storage.settings
        hidden, favourites = set(settings.hidden), set(settings.favourites)
        search, found = self.search_box.text(), []
        for server in self.servers:
            result = self.storage.results.get(server.key)
            if server.key not in hidden and self.filters.fits(
                    server, result, search=search, favourite=server.key in favourites) and (
                    unusable or self.filters.passes(server, result)):
                found.append(server)
        return found

    def _count_unusable(self) -> int:
        """Servers that are, or would be, shown if it were not for "Hide unusable"."""
        everything = replace(self.filters, hide_unusable=False)
        results = self.storage.results
        return sum((result := results.get(server.key)) is not None and result.status in UNUSABLE
                   and everything.passes(server, result) for server in self._matches(unusable=True))

    def _to_test(self) -> list[Server]:
        """Shown servers, and those hidden only because of an earlier result."""
        return self._matches(unusable=True)

    def refresh(self) -> None:
        self.model.show(self._matches())
        count = len(self.model.rows)
        self.count.setText(self._tested or tr(
            "{shown} of {total} servers", shown=count, total=len(self.servers)))
        unusable = 0 if self.filters.statuses or self._testing else self._count_unusable()
        self.unusable_button.setVisible(unusable > 0)
        self.unusable_button.setText(
            tr("Show {n} that did not work", n=unusable) if self.filters.hide_unusable
            else tr("Hide unusable"))
        self.clear_button.setEnabled(bool(self.search_box.text()) or self.filters != Filters(
            hide_unusable=self.filters.hide_unusable))
        self.table.setVisible(count > 0)
        self.empty.setVisible(count == 0)
        self.empty.setText(
            tr("Loading servers…") if self._loading and not self.servers
            else tr("No servers loaded. Check your internet connection, then choose Update list.")
            if not self.servers else self._why_none())
        self._selection_changed()

    def _why_none(self) -> str:
        results = self.storage.results
        if any(self.filters.unanswered(server, results.get(server.key))
               for server in self._to_test()):
            return tr("No tested server matches these filters, but some have not been tested for "
                      "them yet. Choose “Test shown servers”.")
        if self.unusable_button.isVisibleTo(self):
            return tr("None of these servers worked in the latest test. Test them again later, or "
                      "choose another country.")
        return tr("No servers match these filters.")

    def _sort(self, column: int, order: Qt.SortOrder) -> None:
        self.model.column = column
        self.model.descending = order == Qt.SortOrder.DescendingOrder
        self.refresh()

    # -- selection ----------------------------------------------------------

    def selected(self) -> list[Server]:
        return [self.model.rows[index.row()]
                for index in self.table.selectionModel().selectedRows()
                if index.row() < len(self.model.rows)]

    def _selection_changed(self) -> None:
        chosen = self.selected()
        one = chosen[0] if len(chosen) == 1 else None
        result = self.storage.results.get(one.key) if one else None
        values = {} if not one else {
            "name": one.hostname, "address": one.ip, "logs": one.log_policy, "message": one.message,
            **{key: cell_text(key, one, result, False)
               for key in ("country", "protocol", "exit", "uptime", "operator", "source")}}
        self.selected_services.show_results(
            result.services if result else {}, one.country_code if one else "")
        for key, widget in self.details.items():
            widget.setText(values.get(key) or "–")
        self._update_buttons()

    def _update_buttons(self) -> None:
        idle = not self._active and not self._testing
        chosen = self.selected()
        self.connect_button.setVisible(not self._active)
        self.best_button.setVisible(not self._active)
        self.disconnect_button.setVisible(self._active)
        self.connect_button.setEnabled(not self._active and len(chosen) == 1)
        self.best_button.setEnabled(not self._active and bool(self.model.rows))
        self.refresh_button.setEnabled(idle and not self._loading)
        # Through a VPN, the results would describe the wrong connection.
        self.test_button.setEnabled(idle and bool(self._to_test()))
        self.test_selected_button.setEnabled(idle and bool(chosen))
        # What cannot be used during a test makes room for what can.
        for button in (self.refresh_button, self.test_button, self.test_selected_button):
            button.setVisible(not self._testing)
        self.cancel_button.setVisible(self._testing)
        self.progress.setVisible(self._testing or self._loading)

    def _connect_selected(self) -> None:
        chosen = self.selected()
        if len(chosen) == 1 and not self._active:
            self.connect_asked.emit(chosen[0])

    def _toggle(self, name: str, servers: list[Server]) -> None:
        keys = getattr(self.storage.settings, name)
        add = any(server.key not in keys for server in servers)
        for server in servers:
            if add and server.key not in keys:
                keys.append(server.key)
            elif not add and server.key in keys:
                keys.remove(server.key)
        self.storage.save_settings()
        self.refresh()

    def _toggle_favourite(self) -> None:
        self._toggle("favourites", self.selected())

    def _menu(self, position) -> None:
        chosen = self.selected()
        if not chosen:
            return
        idle = not self._active and not self._testing
        menu = QMenu(self)
        connect = menu.addAction(tr("Connect"), self._connect_selected)
        connect.setEnabled(not self._active and len(chosen) == 1)
        menu.addAction(tr("Test"), lambda: self.test_selected.emit(chosen)).setEnabled(idle)
        menu.addSeparator()
        stars = self.storage.settings.favourites
        menu.addAction(tr("Add to favourites") if any(s.key not in stars for s in chosen)
                       else tr("Remove from favourites"), self._toggle_favourite)
        menu.addAction(tr("Never show this server"), lambda: self._toggle("hidden", chosen))
        menu.addSeparator()
        menu.addAction(tr("Copy address"), lambda: QGuiApplication.clipboard().setText(
            "\n".join(server.ip for server in chosen)))
        mine = [server for server in chosen if server.source == sources.OWN]
        if mine:
            menu.addAction(tr("Remove from my profiles"),
                           lambda: self.remove_profiles.emit(mine)).setEnabled(idle)
        export = menu.addAction(tr("Save profile…"),
                                lambda: self.export_profile.emit(chosen[0]))
        export.setEnabled(len(chosen) == 1)
        menu.exec(self.table.viewport().mapToGlobal(position))

    def _column_menu(self, place) -> None:
        menu = QMenu(self)
        for number, column in enumerate(COLUMNS):
            if column.key == "name" or not self._offered(column.key):
                continue  # Something has to stay.
            action = menu.addAction(tr(column.title))
            action.setCheckable(True)
            action.setChecked(not self.table.isColumnHidden(number))
            action.toggled.connect(lambda on, n=number: self._show_column(n, on))
        menu.exec(place)

    def _show_column(self, number: int, on: bool) -> None:
        self.table.setColumnHidden(number, not on)
        settings = self.storage.settings
        # A service taken out in the settings keeps the choice for when it comes back.
        settings.hidden_columns = [
            column.key for n, column in enumerate(COLUMNS)
            if self.table.isColumnHidden(n) and self._offered(column.key)
            or not self._offered(column.key) and column.key in settings.hidden_columns]
        self.storage.save_settings()

    def export_csv(self, path: str) -> None:
        """Write the shown rows. Raises OSError."""
        favourites = self.storage.settings.favourites
        with open(path, "w", newline="", encoding="utf-8-sig") as file:
            writer = csv.writer(file)
            columns = [column for column in COLUMNS if self._offered(column.key)]
            writer.writerow([tr(column.title) for column in columns])
            for server in self.model.rows:
                result = self.storage.results.get(server.key)
                values = [cell_text(c.key, server, result, server.key in favourites)
                          for c in columns]
                values[columns.index(COLUMNS[_INDEX["local"]])] = ", ".join(
                    f"{services.ALL[key].name} {mark(verdict(server, result, services.ALL[key]))}"
                    for key in local_results(server, result))
                # A volunteer's text must not become a formula in a spreadsheet.
                writer.writerow(["'" + v if v[:1] in "=+-@\t" and v else v for v in values])

    # -- what the window tells us to show -----------------------------------

    def show_state(self, *, state: str, detail: str, shade: str, found: dict,
                   code: str, busy: bool, active: bool, testing: bool, loading: bool, done: int,
                   total: int, can_check: bool, usage: str) -> None:
        self._active, self._testing, self._loading = active, testing, loading
        self.status.setText({
            engine.DISCONNECTED: tr("Not connected"), engine.CONNECTING: tr("Connecting…"),
            engine.CONNECTED: tr("Connected"), engine.RECONNECTING: tr("Reconnecting…"),
            engine.FAILED: tr("Could not connect"),
        }[state])
        color(self.status, shade)
        self.status_detail.setText(detail)
        self.status_detail.setVisible(bool(detail))
        self.show_usage(usage)
        self.services.show_results(found, code)
        self.spinner.setVisible(busy)
        self.services_button.setVisible(can_check)
        self.progress.setRange(0, 0 if loading and not testing else total)
        self.progress.setValue(done)
        self._tested = tr("{done} of {total} tested", done=done, total=total) if testing else ""
        self._update_buttons()

    def show_usage(self, text: str) -> None:
        self.usage.setText(text)
        self.usage.setVisible(bool(text))
