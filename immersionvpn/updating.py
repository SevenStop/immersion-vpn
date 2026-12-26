"""New versions of the app and of OpenVPN. A part of the main window."""
from __future__ import annotations

import tempfile
from pathlib import Path

from PyQt6.QtCore import Qt, QUrl
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import QFrame, QHBoxLayout, QMessageBox, QProgressDialog, QPushButton, QWidget

from . import APP_NAME, programs, system, updates
from .background import Background, ignore
from .connecting import told
from .i18n import tr
from .widgets import label


class Updating:
    """Used only as a part of window.MainWindow, which holds the state."""

    def _check_at_start(self) -> None:
        """For newer versions, and for a kill switch that a crash left blocking."""
        if self.storage.settings.check_updates:
            Background(lambda _: updates.check(), self._found_release, ignore)
        Background(lambda _: self._clear_old_block(), self._found_old_block, ignore)
        if system.WINDOWS:  # Elsewhere the system keeps it up to date, or we bring it.
            if self.storage.settings.skipped_program != programs.OPENVPN.version:
                Background(lambda _: programs.outdated(), self._show_old_program, ignore)

    # -- the app itself -----------------------------------------------------

    def _found_release(self, release) -> None:
        self.release = release
        self._show_release()

    def _show_release(self) -> None:
        if self.release:
            self.update_button.setText(tr("Version {version} is available",
                                          version=self.release.version))
            self.update_button.setToolTip(tr("Download and install it"))
        self.update_button.setVisible(bool(self.release))

    def install_update(self) -> None:
        """Download the new version, check it, and let it replace this one."""
        release = self.release
        if not release:
            return
        asset = release.file_for(updates.is_portable())
        if not updates.can_install() or not asset:
            QDesktopServices.openUrl(QUrl(release.page))  # Run from source, or no such file.
            return
        box = QMessageBox(self)
        box.setWindowTitle(APP_NAME)
        box.setText(tr("Install version {version}?", version=release.version))
        box.setInformativeText(
            tr("{app} closes, updates itself and starts again in about a minute.", app=APP_NAME)
            + ("\n\n" + tr("This ends your VPN connection.") if self._process else ""))
        if release.notes:
            box.setDetailedText(release.notes)
        install = box.addButton(tr("Update now"), QMessageBox.ButtonRole.AcceptRole)
        box.addButton(tr("Later"), QMessageBox.ButtonRole.RejectRole)
        box.exec()
        if box.clickedButton() is not install:
            return
        wait = QProgressDialog(tr("Downloading version {version}…", version=release.version),
                               "", 0, max(asset.size, 1), self)
        wait.setCancelButton(None)
        wait.setWindowTitle(APP_NAME)
        wait.setWindowModality(Qt.WindowModality.WindowModal)
        wait.setMinimumDuration(0)
        portable = updates.is_portable()

        def work(report):
            data = updates.download(asset, report)
            if portable:
                return updates.replace_portable(data)
            updates.run_installer(data, Path(tempfile.gettempdir()))
            return None

        def done(program) -> None:
            wait.close()
            if program:
                self.stop_listening()
                updates.start(program)  # It waits for this copy to close.
            self.quit()  # The installer replaces it and starts the new one.

        def failed(error) -> None:
            wait.close()
            QMessageBox.warning(self, APP_NAME, told(error, updates.NOT_STARTED))

        Background(work, done, failed, lambda done_bytes: wait.setValue(min(done_bytes, asset.size)))

    # -- OpenVPN ------------------------------------------------------------

    def _build_program_bar(self) -> QWidget:
        """Says that the installed OpenVPN is old, and offers the current one."""
        self.program_bar = QFrame(objectName="card")
        line = QHBoxLayout(self.program_bar)
        line.setContentsMargins(16, 8, 12, 8)
        self.program_text = label(wrap=True)
        update = QPushButton(tr("Update"), objectName="primary")
        update.clicked.connect(lambda: self.install_program(programs.OPENVPN))
        later = QPushButton(tr("Not now"), objectName="quiet")
        later.clicked.connect(self._skip_program)
        line.addWidget(self.program_text, 1)
        line.addWidget(update)
        line.addWidget(later)
        self._show_old_program(self.old_program)
        return self.program_bar

    def _show_old_program(self, version: str) -> None:
        self.old_program = version or ""
        self.program_text.setText(tr(
            "Your OpenVPN ({old}) is out of date. The current version is {new}, and updates often fix "
            "security problems.",
            old=self.old_program, new=programs.OPENVPN.version))
        # Installing it would end a connection.
        self.program_bar.setVisible(bool(self.old_program) and not self._process)

    def _skip_program(self) -> None:
        self.storage.settings.skipped_program = programs.OPENVPN.version
        self.storage.save_settings()
        self._show_old_program("")
