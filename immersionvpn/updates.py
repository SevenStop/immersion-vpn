"""Find, download and install a newer version, from this project's GitHub releases.

A file is only ever run if its SHA-256 matches the one GitHub lists for it. The
installer then replaces the app and starts it again; the portable version
replaces its own program file.
"""
from __future__ import annotations

import ctypes
import hashlib
import io
import json
import logging
import os
import re
import subprocess
import sys
import tarfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from . import __version__, system, web
from .i18n import N_

log = logging.getLogger(__name__)

# The newest release that is not a draft or a pre-release.
URL = "https://api.github.com/repos/SevenStop/immersion-vpn/releases/latest"
PAGES = "https://github.com/SevenStop/immersion-vpn/releases/"
DOWNLOADS = "https://github.com/SevenStop/immersion-vpn/releases/download/"
LIMIT = 300_000_000

NOT_DOWNLOADED = N_("The update could not be downloaded. Try again later.")
NOT_STARTED = N_("The update could not be started.")


class UpdateError(system.Told):
    pass


@dataclass(frozen=True)
class Asset:
    name: str
    url: str
    sha256: str
    size: int


@dataclass(frozen=True)
class Release:
    version: str
    page: str
    notes: str = ""
    assets: tuple[Asset, ...] = field(default=())

    def file_for(self, portable: bool) -> Asset | None:
        """The file that replaces this kind of copy, if the release has it."""
        kind = "Portable" if portable else "Setup"
        wanted = f"ImmersionVPN-{kind}-{self.version}.exe".lower() if system.WINDOWS else \
            f"ImmersionVPN-{kind}-{self.version}-linux-{system.machine()}.tar.gz".lower()
        return next((a for a in self.assets if a.name.lower() == wanted), None)


def parse_version(text: str) -> tuple[int, ...] | None:
    found = re.fullmatch(r"v?(\d+)\.(\d+)(?:\.(\d+))?", text.strip())
    return tuple(int(part or 0) for part in found.groups()) if found else None


def _assets(found: dict) -> tuple[Asset, ...]:
    assets = []
    for item in found.get("assets") or []:
        try:
            url, digest = str(item["browser_download_url"]), str(item.get("digest") or "")
            sha256 = digest.removeprefix("sha256:").lower()
            # Only this project's own downloads, and only with a checksum to compare.
            if url.startswith(DOWNLOADS) and re.fullmatch(r"[0-9a-f]{64}", sha256):
                assets.append(Asset(str(item["name"]), url, sha256, int(item.get("size") or 0)))
        except (KeyError, TypeError, ValueError):
            continue
    return tuple(assets)


def newer(body: bytes, current: str = __version__) -> Release | None:
    """The release GitHub describes, if it is newer than this one."""
    try:
        found = json.loads(body)
        tag, page = str(found["tag_name"]), str(found["html_url"])
    except (ValueError, KeyError, TypeError):
        return None
    version, mine = parse_version(tag), parse_version(current)
    # Only ever offer a page of this project's own releases.
    if not version or not mine or version <= mine or not page.startswith(PAGES):
        return None
    notes = str(found.get("body") or "")[:4000]
    return Release(".".join(map(str, version)), page, notes, _assets(found))


def check() -> Release | None:
    try:
        page = web.get(URL, {"Accept": "application/vnd.github+json"}, timeout=10,
                       limit=1_000_000)
    except web.WebError:
        return None
    return newer(page.body) if page.status == 200 else None


def is_portable() -> bool:
    return bool(getattr(sys, "frozen", False)) and "portable" in Path(sys.executable).stem.lower()


def can_install() -> bool:
    """Only the built app replaces itself; a copy run from the source code does not. On Linux
    a package belongs to the system, and the app for Mac is replaced by hand."""
    return bool(getattr(sys, "frozen", False)) and (
        system.WINDOWS or not system.MAC and is_portable())


def download(asset: Asset, progress: Callable[[int], None] = lambda done: None) -> bytes:
    """The file, checked against its SHA-256. Raises UpdateError."""
    def read(body: bytearray) -> bool:
        progress(len(body))
        return False

    try:
        page = web.get(asset.url, timeout=60, enough=read, limit=LIMIT)
    except web.WebError as error:
        raise UpdateError(NOT_DOWNLOADED) from error
    if page.status != 200 or hashlib.sha256(page.body).hexdigest() != asset.sha256:
        log.warning("Update %s: status %s, wrong checksum or size", asset.name, page.status)
        raise UpdateError(NOT_DOWNLOADED)
    return page.body


def _locked_file(path: Path, data: bytes):
    """Write a file and keep it open so that no other program can change, move or delete
    it until the returned handle is closed. Windows only."""
    from ctypes import wintypes

    create = ctypes.windll.kernel32.CreateFileW
    create.restype = wintypes.HANDLE
    create.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                       wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    generic_read_write, share_read, create_always = 0xC0000000, 0x1, 2
    handle = create(str(path), generic_read_write, share_read, None, create_always, 0x80, None)
    if handle in (None, wintypes.HANDLE(-1).value):
        raise OSError("the file could not be made")
    written = wintypes.DWORD()
    buffer = ctypes.create_string_buffer(data, len(data))
    if not ctypes.windll.kernel32.WriteFile(handle, buffer, len(data), ctypes.byref(written),
                                            None) or written.value != len(data):
        ctypes.windll.kernel32.CloseHandle(handle)
        raise OSError("the file could not be written")
    return handle


def run_installer(data: bytes, folder: Path) -> None:
    """Start the installer, which closes this app, replaces it and starts it again.

    The installer runs with administrator rights. Until it has started, the file stays
    locked, so no other program can swap it in between.
    """
    path = folder / "ImmersionVPN-Update.exe"
    path.unlink(missing_ok=True)
    try:
        handle = _locked_file(path, data)
    except OSError as error:
        raise UpdateError(NOT_STARTED) from error
    arguments = "/SILENT /SUPPRESSMSGBOXES /NORESTART /CLOSEAPPLICATIONS"
    try:
        execute = ctypes.windll.shell32.ShellExecuteW
        execute.restype = ctypes.c_void_p
        # "runas" asks Windows for administrator rights, unless the app already has them.
        code = execute(None, "runas", str(path), arguments, None, 1)
        if (code or 0) <= 32:
            raise UpdateError(NOT_STARTED)
    finally:
        ctypes.windll.kernel32.CloseHandle(handle)


def replace_portable(data: bytes) -> Path:
    """Put the new portable program where this one is. Returns its path.

    A running program cannot be overwritten, but it can be renamed: this one moves aside,
    and is deleted at the next start (see remove_old_portable).
    """
    if not system.WINDOWS:  # Packed, so that it stays a program when it is downloaded by hand.
        try:
            with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as bundle:
                data = bundle.extractfile("ImmersionVPN-Portable").read()
        except (tarfile.TarError, KeyError, AttributeError, EOFError) as error:
            raise UpdateError(NOT_STARTED) from error
    program = Path(sys.executable)
    old = program.with_name(program.stem + ".old.exe")
    old.unlink(missing_ok=True)
    fresh = program.with_name(program.stem + ".new.exe")
    try:
        fresh.write_bytes(data)
        fresh.chmod(0o755)
        program.rename(old)
        try:
            fresh.rename(program)
        except OSError:
            old.rename(program)  # Put it back, so the user still has a working app.
            raise
    except OSError as error:
        fresh.unlink(missing_ok=True)
        raise UpdateError(NOT_STARTED) from error
    return program


def remove_old_portable() -> None:
    if is_portable():
        program = Path(sys.executable)
        try:
            program.with_name(program.stem + ".old.exe").unlink(missing_ok=True)
        except OSError:
            pass  # Still closing; next time.


def start(program: Path) -> None:
    """Start the new portable program. It waits for this one to close (see __main__.py)."""
    if not system.WINDOWS:
        subprocess.Popen([str(program)], start_new_session=True)
        return
    os.startfile(str(program))  # Asks Windows for administrator rights, as a double click.
