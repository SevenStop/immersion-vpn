"""Download and install OpenVPN, for people who do not have it yet. Windows only."""
from __future__ import annotations

import hashlib
import logging
import subprocess
import tempfile
from pathlib import Path

from . import web

log = logging.getLogger(__name__)

WEBSITE = "https://openvpn.net/community-downloads/"
# To update OpenVPN, change both lines here and in packaging/installer.iss.
URL = "https://swupdate.openvpn.org/community/releases/OpenVPN-2.7.10-I001-amd64.msi"
SHA256 = "77b20c83628280422ca04d8979ff61e5871592283231b258eec63afd1e8f3bc3"

_DONE = (0, 3010)  # 3010: finished, but Windows would like a restart.
_CANCELLED = (1602, 1223)


class SetupError(Exception):
    """Installing did not work; the message is meant for the user."""


def install() -> None:
    try:
        page = web.get(URL, timeout=60)
    except web.WebError as error:
        raise SetupError("OpenVPN could not be downloaded.") from error
    # Never run a file that is not exactly the one we expect.
    if page.status != 200 or hashlib.sha256(page.body).hexdigest() != SHA256:
        raise SetupError("OpenVPN could not be downloaded.")
    with tempfile.TemporaryDirectory(prefix="immersionvpn-") as folder:
        path = Path(folder) / "openvpn.msi"
        path.write_bytes(page.body)
        code = subprocess.run(["msiexec.exe", "/i", str(path), "/qb", "/norestart"]).returncode
    log.info("OpenVPN setup ended with %s", code)
    if code in _CANCELLED:
        raise SetupError("The installation was cancelled.")
    if code not in _DONE:
        raise SetupError("OpenVPN could not be installed.")
