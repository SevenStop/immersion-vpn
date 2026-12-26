"""Download and install the programs that make the actual connection.

On Linux the system's own package manager does that (see unix.py), and the app for Mac brings
OpenVPN with it.
"""
from __future__ import annotations

import hashlib
import logging
import re
import shutil
import subprocess
from dataclasses import dataclass

from . import engine, system, unix, web, wireguard
from .i18n import N_

log = logging.getLogger(__name__)

_DONE = (0, 3010)  # 3010: finished, but Windows would like a restart.
_CANCELLED = (1602, 1223)

NOT_DOWNLOADED = N_("It could not be downloaded.")
NOT_INSTALLED = N_("It could not be installed.")
CANCELLED = N_("The installation was cancelled.")


class SetupError(system.Told):
    """Installing did not work."""


@dataclass(frozen=True)
class Program:
    key: str
    name: str
    version: str
    url: str
    sha256: str
    website: str


# To update one, change its version, address and checksum together, and for OpenVPN also
# packaging/installer.iss.
OPENVPN = Program(
    "openvpn", "OpenVPN", "2.7.10",
    "https://swupdate.openvpn.org/community/releases/OpenVPN-2.7.10-I001-amd64.msi",
    "77b20c83628280422ca04d8979ff61e5871592283231b258eec63afd1e8f3bc3",
    "https://openvpn.net/community-downloads/")
WIREGUARD = Program(
    "wireguard", "WireGuard", "1.1.1",
    "https://download.wireguard.com/windows-client/wireguard-amd64-1.1.1.msi",
    "f64b88dea419f57cd8068c3a2284aedd2f33fb5656985dbdaf4bb6001168ac8b",
    "https://www.wireguard.com/install/")
ALL = {program.key: program for program in (OPENVPN, WIREGUARD)}


def install(program: Program) -> None:
    try:
        page = web.get(program.url, timeout=60)
    except web.WebError as error:
        raise SetupError(NOT_DOWNLOADED) from error
    # Never run a file that is not exactly the one we expect.
    if page.status != 200 or hashlib.sha256(page.body).hexdigest() != program.sha256:
        raise SetupError(NOT_DOWNLOADED)
    # Windows Installer runs it with full rights, so no other program may be able to swap
    # it between the check above and then.
    folder = system.admin_only_folder()
    try:
        path = folder / f"{program.key}.msi"
        path.write_bytes(page.body)
        code = subprocess.run([system.windows_program("msiexec.exe"), "/i", str(path), "/qn",
                               "/norestart", "DO_NOT_LAUNCH=1"]).returncode
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    log.info("%s setup ended with %s", program.name, code)
    if code in _CANCELLED:
        raise SetupError(CANCELLED)
    if code not in _DONE:
        raise SetupError(NOT_INSTALLED)


def installable() -> bool:
    return system.WINDOWS or unix.can_install()


def find(program: Program) -> str | None:
    return engine.find_openvpn() if program is OPENVPN else wireguard.find_wireguard()


def _numbers(version: str) -> tuple[int, ...]:
    return tuple(map(int, version.split(".")))


def outdated(program: Program = OPENVPN) -> str:
    """The installed version if it is older than the one we would install. Otherwise empty."""
    binary = find(program)
    if not binary:
        return ""
    try:
        said = subprocess.run([binary, "--version"], capture_output=True, text=True,
                              errors="replace", timeout=10, creationflags=engine._NO_WINDOW).stdout
    except (OSError, subprocess.SubprocessError):
        return ""
    found = re.match(r"OpenVPN (\d+(?:\.\d+)+)", said)
    return found[1] if found and _numbers(found[1]) < _numbers(program.version) else ""
