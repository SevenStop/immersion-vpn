import os
import subprocess
import sys
import time
from pathlib import Path

PROGRAM = """
import threading, time
from concurrent.futures import ThreadPoolExecutor
from PyQt6.QtCore import QTimer
from immersionvpn import __main__ as app, window

def download(self):
    def work():
        with ThreadPoolExecutor(1) as pool:
            pool.submit(time.sleep, 20).result()
    threading.Thread(target=work, daemon=True).start()
    QTimer.singleShot(200, self.close)

window.MainWindow.start = download
app.programs.find = lambda program: "openvpn"
app.main()
"""


def test_a_download_does_not_keep_the_closed_app_running(tmp_path):
    folder = tmp_path / {"win32": "ImmersionVPN", "darwin": "Library/Application Support/ImmersionVPN"
                         }.get(sys.platform, "immersionvpn")
    folder.mkdir(parents=True)
    (folder / "settings.json").write_text('{"notice_accepted": true}')
    started = time.monotonic()
    done = subprocess.run(
        [sys.executable, "-c", PROGRAM], cwd=Path(__file__).parent.parent, timeout=40,
        env={**os.environ, "LOCALAPPDATA": str(tmp_path), "QT_QPA_PLATFORM": "offscreen",
             "XDG_DATA_HOME": str(tmp_path), "HOME": str(tmp_path)})
    assert done.returncode == 0 and time.monotonic() - started < 15
