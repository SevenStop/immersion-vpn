"""The small icon beside the clock, and starting together with the computer."""
from __future__ import annotations

import logging
import os
import plistlib
import subprocess
from pathlib import Path

from PyQt6.QtCore import QObject, QPointF, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QIcon, QPainter, QPixmap
from PyQt6.QtWidgets import QMenu, QSystemTrayIcon

from . import APP_NAME, engine, system, theme
from .i18n import tr

log = logging.getLogger(__name__)

HIDDEN = "--hidden"  # Start with only the icon beside the clock.
_RUN = r"Software\Microsoft\Windows\CurrentVersion\Run"
_NAME = "ImmersionVPN"


class Tray(QObject):
    opened = pyqtSignal()
    connect_asked = pyqtSignal()
    disconnect_asked = pyqtSignal()
    quit_asked = pyqtSignal()

    def __init__(self, parent: QObject):
        super().__init__(parent)
        self._shade = None
        self.icon = QSystemTrayIcon(self)
        self.icon.activated.connect(self._clicked)
        self.icon.messageClicked.connect(self.opened)
        self.menu = QMenu()
        self.status = self.menu.addAction("")
        self.status.setEnabled(False)
        self.menu.addSeparator()
        self.open = self.menu.addAction("", self.opened.emit)
        self.connect_action = self.menu.addAction("", self.connect_asked.emit)
        self.disconnect_action = self.menu.addAction("", self.disconnect_asked.emit)
        self.menu.addSeparator()
        self.quit = self.menu.addAction("", self.quit_asked.emit)
        self.icon.setContextMenu(self.menu)

    @property
    def usable(self) -> bool:
        return self.icon.isVisible()

    def show(self) -> None:
        if QSystemTrayIcon.isSystemTrayAvailable():
            self.icon.show()

    def hide(self) -> None:
        self.icon.hide()

    def _clicked(self, how) -> None:
        if how in (QSystemTrayIcon.ActivationReason.Trigger,
                   QSystemTrayIcon.ActivationReason.DoubleClick):
            self.opened.emit()

    def show_state(self, state: str, text: str) -> None:
        active = state in engine.ACTIVE
        self.status.setText(text)
        self.open.setText(tr("Open {app}", app=APP_NAME))
        self.connect_action.setText(tr("Connect"))
        self.disconnect_action.setText(tr("Disconnect"))
        self.quit.setText(tr("Quit"))
        self.connect_action.setVisible(not active)
        self.disconnect_action.setVisible(active)
        self.icon.setToolTip(f"{APP_NAME}\n{text}")
        c = theme.LIGHT  # The dot has a white rim, so it can be seen on any taskbar.
        shade = {engine.CONNECTED: c.good, engine.DISCONNECTED: "",
                 engine.FAILED: ""}.get(state, "#d98a00")
        if shade != self._shade:
            self._shade = shade
            self.icon.setIcon(_icon(shade))

    def say(self, title: str, text: str) -> None:
        self.icon.showMessage(title, text, QIcon(system.asset("immersionvpn.png")))


def _icon(shade: str) -> QIcon:
    """The app's icon, with a dot in the corner while something is going on."""
    size = 64
    picture = QIcon(system.asset("immersionvpn.png")).pixmap(size, size)
    if not shade:
        return QIcon(picture)
    drawn = QPixmap(picture)
    painter = QPainter(drawn)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    middle = QPointF(drawn.width() * 0.74, drawn.height() * 0.74)
    for part, value in ((0.26, "#ffffff"), (0.20, shade)):
        painter.setBrush(QColor(value))
        painter.drawEllipse(middle, drawn.width() * part, drawn.height() * part)
    painter.end()
    return QIcon(drawn)


def _starter() -> tuple[Path, bytes]:
    """The file that makes Linux or a Mac start the app when the user logs in."""
    program, words, _ = system.command(HIDDEN)
    if system.MAC:
        name = "com.immersionvpn.app"
        return Path.home() / f"Library/LaunchAgents/{name}.plist", plistlib.dumps(
            {"Label": name, "ProgramArguments": [program, *words], "RunAtLoad": True})
    folder = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "autostart"
    quoted = "".join("\\" + letter if letter in '\\"`$' else letter for letter in program)
    return folder / "immersionvpn.desktop", (
        f"[Desktop Entry]\nType=Application\nName={APP_NAME}\n"
        f'Exec="{quoted.replace("%", "%%")}" {" ".join(words)}\n').encode()


def set_start_with_system(on: bool) -> None:
    """Only the built app: a copy run from the source code would open Python."""
    if not system.FROZEN:
        return
    if not system.WINDOWS:
        path, data = _starter()
        try:
            if on:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
            else:
                path.unlink(missing_ok=True)
        except OSError:
            log.exception("Starting with the computer could not be changed")
        return
    import winreg

    try:
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, _RUN) as key:
            if on:
                program, words, _ = system.command(HIDDEN)
                winreg.SetValueEx(key, _NAME, 0, winreg.REG_SZ,
                                  subprocess.list2cmdline([program, *words]))
            else:
                try:
                    winreg.DeleteValue(key, _NAME)
                except FileNotFoundError:
                    pass
    except OSError:
        log.exception("Starting with Windows could not be changed")
