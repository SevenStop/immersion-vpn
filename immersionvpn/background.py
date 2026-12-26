"""Work that takes a while, without freezing the window."""
from __future__ import annotations

import logging
import threading
from collections.abc import Callable

from PyQt6.QtCore import QObject, pyqtSignal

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


def ignore(_=None) -> None:
    """For work whose end changes nothing."""
