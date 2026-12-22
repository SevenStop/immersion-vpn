"""Start the application: ``python -m immersionvpn``."""
from __future__ import annotations

import argparse
import logging
import os
import sys
from logging.handlers import RotatingFileHandler

from PyQt6.QtCore import QLockFile, QTimer
from PyQt6.QtWidgets import QApplication, QMessageBox

from immersionvpn import APP_NAME, __version__, engine, i18n, system, theme, updates
from immersionvpn.storage import Storage
from immersionvpn.window import MainWindow

log = logging.getLogger("immersionvpn")


def _set_up_logging(storage: Storage) -> None:
    handler = RotatingFileHandler(
        storage.folder / "app.log", maxBytes=1_000_000, backupCount=1, encoding="utf-8")
    logging.basicConfig(
        level=logging.INFO, handlers=[handler],
        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    # Without this, PyQt ends the whole program on any unexpected error.
    sys.excepthook = lambda *error: log.critical("Unexpected error", exc_info=error)


def main() -> int:
    parser = argparse.ArgumentParser(prog="immersionvpn", description=APP_NAME)
    parser.add_argument("--version", action="version", version=__version__)
    parser.parse_args()

    storage = Storage()
    _set_up_logging(storage)
    log.info("Starting %s, administrator: %s", __version__, system.is_admin())

    system.set_taskbar_identity()
    app = QApplication(sys.argv[:1])
    app.setApplicationName(APP_NAME)
    i18n.set_language(storage.settings.language)
    theme.apply(app, storage.settings.theme)

    lock = QLockFile(str(storage.folder / "app.lock"))
    lock.setStaleLockTime(0)
    if not lock.tryLock(5000):  # Allow time for the copy that restarted us to close.
        QMessageBox.information(None, APP_NAME, i18n.tr("{app} is already running.", app=APP_NAME))
        return 0

    updates.remove_old_portable()
    window = MainWindow(storage)
    window.show()

    def begin() -> None:
        if not window.show_notice():
            window.close()
            return
        window.start()
        if not engine.find_openvpn():
            window.show_openvpn_missing()

    QTimer.singleShot(0, begin)
    code = app.exec()
    # Everything is saved and disconnected by now. Waiting for downloads that nobody needs
    # any more would keep a closed app running, and in the way of a new one.
    lock.unlock()
    logging.shutdown()
    os._exit(code)


if __name__ == "__main__":
    sys.exit(main())
