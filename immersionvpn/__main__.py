"""Start the application: ``python -m immersionvpn``."""
from __future__ import annotations

import argparse
import logging
import os
import signal
import socket
import sys
import time
from collections.abc import Callable
from logging.handlers import RotatingFileHandler

from immersionvpn import helper, system

system.leave_no_libraries()
if __name__ == "__main__" and sys.argv[1:2] and sys.argv[1] in helper.JOBS:
    helper.run(sys.argv[1:])  # Never returns, and never loads what draws windows.

from PyQt6.QtCore import QEvent, QEventLoop, QLockFile, QObject, QSocketNotifier, QTimer
from PyQt6.QtWidgets import QApplication, QMessageBox

from immersionvpn import APP_NAME, __version__, i18n, programs, system, theme, tray, updates
from immersionvpn.storage import Storage
from immersionvpn.window import MainWindow

log = logging.getLogger("immersionvpn")


def _set_up_logging(storage: Storage) -> None:
    handler = RotatingFileHandler(
        storage.folder / "app.log", maxBytes=1_000_000, backupCount=1, encoding="utf-8")
    logging.basicConfig(
        level=logging.INFO, handlers=[handler],
        format="%(asctime)s %(levelname)s %(name)s: %(message)s")


def _show_other_copy(storage: Storage) -> bool:
    """Ask the copy that is already running to show its window. See listen_for_others."""
    try:
        note = storage.folder / "open" / str(os.getpid())
        note.touch()
        note.unlink()
        return True
    except OSError:
        return False


class _Asked(QObject):
    """What Linux and Mac ask of the whole app, and not of its window."""

    def __init__(self, app: QApplication, window: MainWindow, end: Callable[[], None]):
        super().__init__(app)
        self._end = end
        self._window, self._began = window, time.monotonic()
        app.installEventFilter(self)
        # The user logs out, or the computer shuts down: end the connection properly.
        ours, theirs = socket.socketpair()
        ours.setblocking(False)
        theirs.setblocking(False)
        self._pair = ours, theirs
        signal.set_wakeup_fd(theirs.fileno())
        for number in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            signal.signal(number, lambda *_: None)  # It arrives below.
        self._notifier = QSocketNotifier(ours.fileno(), QSocketNotifier.Type.Read, self)
        self._notifier.activated.connect(self._told)

    def _told(self) -> None:
        self._pair[0].recv(100)
        self._window.quit()

    def eventFilter(self, _watched, event) -> bool:
        if event.type() == QEvent.Type.Quit:  # Mac: Quit in the menu or the Dock, or Cmd+Q.
            self._window.quit()  # Closing the window may only hide it.
            # Disconnecting takes a moment. An answer before the end would mean "no" to a Mac,
            # which would then not log out or shut down.
            wait = QEventLoop()
            QTimer.singleShot(20_000, wait.quit)
            wait.exec()
            self._end()
            return True
        if system.MAC and event.type() == QEvent.Type.ApplicationActivate \
                and not self._window.isVisible() and time.monotonic() - self._began > 3:
            self._window.show()  # A click in the Dock.
        return False


def main() -> int:
    parser = argparse.ArgumentParser(prog="immersionvpn", description=APP_NAME)
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument(tray.HIDDEN, action="store_true",
                        help="start with only the icon beside the clock")
    hidden = parser.parse_args().hidden

    storage = Storage()
    _set_up_logging(storage)
    log.info("Starting %s, administrator: %s", __version__, system.is_admin())

    system.set_taskbar_identity()
    app = QApplication(sys.argv[:1])
    app.setApplicationName(APP_NAME)
    app.setDesktopFileName("immersionvpn")  # Linux finds the icon and name by this.
    app.setQuitOnLastWindowClosed(False)  # A message may appear while the window is hidden.
    i18n.set_language(storage.settings.language)
    theme.apply(app, storage.settings.theme)

    lock = QLockFile(str(storage.folder / "app.lock"))
    lock.setStaleLockTime(0)
    if not lock.tryLock(300):
        # A copy that is closing no longer listens, and may need a moment to disconnect.
        if _show_other_copy(storage):
            return 0
        if not lock.tryLock(15000):
            QMessageBox.information(
                None, APP_NAME, i18n.tr("{app} is already running.", app=APP_NAME))
            return 0

    def end(code: int = 0) -> None:
        # Everything is saved and disconnected by now. Waiting for downloads that nobody needs
        # any more would keep a closed app running, and in the way of a new one.
        lock.unlock()
        logging.shutdown()
        os._exit(code)

    system.show_running()
    updates.remove_old_portable()
    window = MainWindow(storage)
    window.watch_problems()
    window.listen_for_others()
    window.tray.show()
    if not system.WINDOWS:
        window.asked = _Asked(app, window, end)
    hidden = hidden and window.tray.usable and storage.settings.notice_accepted
    if not hidden:
        window.show()

    def begin() -> None:
        if not window.show_notice():
            window.quit()
            return
        window.start()
        window.start_sync()
        if not hidden and not programs.find(programs.OPENVPN):
            window.show_missing(programs.OPENVPN)

    QTimer.singleShot(0, begin)
    end(app.exec())


if __name__ == "__main__":
    sys.exit(main())
