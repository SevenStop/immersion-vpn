"""Choose which apps use the VPN. Windows only, with administrator rights, and optional.

Windows sends traffic by its destination, not by the app it comes from, so this needs a
driver. We use the one that Mullvad publishes as open source (GPL and MPL) and signs:
https://github.com/mullvad/win-split-tunnel. It is downloaded only if the user turns this
on, and only run if it is exactly the file we expect.

The driver knows two addresses of this computer, and gives chosen apps the second instead
of the first. That covers both choices:

* SKIP: the VPN carries everything, and chosen apps get the normal address instead.
* ONLY: nothing uses the VPN by itself (see ``only_apps`` in config.py), and chosen apps
  get the VPN's address instead.
"""
from __future__ import annotations

import ctypes
import hashlib
import logging
import struct
import subprocess
import threading
from collections.abc import Iterable
from pathlib import Path

from . import layers, system, web
from .engine import _NO_WINDOW
from .i18n import N_
from .killswitch import address_toward

log = logging.getLogger(__name__)

OFF, SKIP, ONLY = "", "skip", "only"
WEBSITE = "https://github.com/mullvad/win-split-tunnel"
# To update the driver, change both lines. The commit in the address never changes.
URL = ("https://raw.githubusercontent.com/mullvad/mullvadvpn-app-binaries/"
       "123905c561566a4da4610a1e04f2380fe55c5afa/x86_64-pc-windows-msvc/split-tunnel/"
       "mullvad-split-tunnel.sys")
SHA256 = "b5c6d9a1c5b467dd82cb4fdb78aaa5314cb8df945088b4457d95d14c03061654"

SERVICE = "ImmersionVPNSplitTunnel"
THEIRS = "mullvad-split-tunnel"  # The same driver, installed by Mullvad's own app.
DEVICE = r"\\.\MULLVADSPLITTUNNEL"

NOT_DOWNLOADED = N_("The driver could not be downloaded.")
NOT_INSTALLED = N_("The driver could not be installed.")
IN_USE = N_("Mullvad VPN is installed and uses the same driver, so choosing apps is not "
            "possible here.")
FAILED = N_("Choosing apps did not work this time, so every app is treated the same.")

_STARTED, _INITIALIZED, _READY, _ENGAGED, _ZOMBIE = 1, 2, 3, 4, 5


class SplitError(system.Told):
    pass


# -- the driver's file and service ------------------------------------------

def _sc(*words: str) -> subprocess.CompletedProcess:
    return subprocess.run([system.windows_program("sc.exe"), *words], capture_output=True,
                          text=True, errors="replace", timeout=30, creationflags=_NO_WINDOW)


def folder() -> Path:
    """Where the driver is kept: only administrators can change what is in Program Files."""
    return Path(system.program_folders()[0]) / "Common Files" / "ImmersionVPN"


def supported() -> bool:
    """The published driver is for ordinary 64-bit computers."""
    return system.WINDOWS and system.machine() == "amd64"


def installed() -> bool:
    return supported() and (folder() / "split-tunnel.sys").is_file()


def install() -> None:
    if _sc("query", THEIRS).returncode == 0:
        raise SplitError(IN_USE)
    try:
        page = web.get(URL, timeout=60)
    except web.WebError as error:
        raise SplitError(NOT_DOWNLOADED) from error
    if page.status != 200 or hashlib.sha256(page.body).hexdigest() != SHA256:
        raise SplitError(NOT_DOWNLOADED)
    remove()
    try:
        folder().mkdir(parents=True, exist_ok=True)
        (folder() / "split-tunnel.sys").write_bytes(page.body)
    except OSError as error:
        raise SplitError(NOT_INSTALLED) from error


def remove() -> None:
    _sc("stop", SERVICE)
    _sc("delete", SERVICE)
    try:
        (folder() / "split-tunnel.sys").unlink(missing_ok=True)
        folder().rmdir()
    except OSError:
        log.info("The driver's folder is still in use")


def _load() -> None:
    if _sc("query", THEIRS).returncode == 0:
        raise SplitError(IN_USE)
    path = folder() / "split-tunnel.sys"
    try:
        if hashlib.sha256(path.read_bytes()).hexdigest() != SHA256:
            raise SplitError(NOT_INSTALLED)
    except OSError as error:
        raise SplitError(NOT_INSTALLED) from error
    if _sc("query", SERVICE).returncode:
        _sc("create", SERVICE, "type=", "kernel", "start=", "demand", "binPath=", str(path),
            "DisplayName=", "Immersion VPN app chooser (driver by Mullvad)")
    done = _sc("start", SERVICE)
    if done.returncode not in (0, 1056):  # 1056: it is running already.
        log.warning("The driver did not start: %s", done.stdout.strip())
        raise SplitError(FAILED)


# -- what the driver is told ------------------------------------------------

def package(entries: Iterable[tuple[tuple[int, ...], str]], ids: int) -> bytes:
    """A list as the driver reads it: a header, fixed-size entries, and then all the names.

    Each entry has ``ids`` numbers, and where its name starts and how long it is.
    """
    entries = list(entries)
    body, names = b"", b""
    for numbers, name in entries:
        raw = name.encode("utf-16-le")
        body += struct.pack(f"<{ids}QQH6x", *numbers, len(names) if raw else 0, len(raw))
        names += raw
    return struct.pack("<QQ", len(entries), 16 + len(body) + len(names)) + body + names


def addresses(before: str, after: str) -> bytes:
    """Apps that would leave from ``before`` leave from ``after`` instead. IPv4 only:
    IPv6 is blocked while connected."""
    def number(text: str) -> bytes:
        return bytes(map(int, text.split(".")))

    return number(before) + number(after) + bytes(32)


def device_path(path: str) -> str:
    r"""C:\App\app.exe as the driver knows it: \Device\HarddiskVolume3\App\app.exe."""
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.restype = ctypes.c_void_p
    handle = kernel.CreateFileW(str(path), 0, 7, None, 3, 0x02000000, None)
    if handle in (None, ctypes.c_void_p(-1).value):
        return ""
    try:
        buffer = ctypes.create_unicode_buffer(1024)
        volume_name_nt = 2
        length = kernel.GetFinalPathNameByHandleW(
            ctypes.c_void_p(handle), buffer, 1024, volume_name_nt)
        return buffer.value if 0 < length < 1024 else ""
    finally:
        kernel.CloseHandle(ctypes.c_void_p(handle))


def processes() -> list[tuple[int, int, str, int]]:
    """Every running process: its number, its parent's, its program and when it started."""
    from ctypes import wintypes

    class Entry(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("usage", wintypes.DWORD),
                    ("pid", wintypes.DWORD), ("heap", ctypes.c_size_t),
                    ("module", wintypes.DWORD), ("threads", wintypes.DWORD),
                    ("parent", wintypes.DWORD), ("priority", wintypes.LONG),
                    ("flags", wintypes.DWORD), ("name", wintypes.WCHAR * 260)]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    for name in ("CreateToolhelp32Snapshot", "OpenProcess"):
        getattr(kernel, name).restype = ctypes.c_void_p
    snapshot = ctypes.c_void_p(kernel.CreateToolhelp32Snapshot(2, 0))
    entry, found = Entry(size=ctypes.sizeof(Entry)), []
    more = kernel.Process32FirstW(snapshot, ctypes.byref(entry))
    while more:
        path, started = "", 0
        if handle := kernel.OpenProcess(0x1000, False, entry.pid):  # Only to ask about it.
            handle = ctypes.c_void_p(handle)
            buffer = ctypes.create_unicode_buffer(1024)
            if kernel.K32GetProcessImageFileNameW(handle, buffer, 1024):
                path = buffer.value
            times = (ctypes.c_uint64 * 4)()
            if kernel.GetProcessTimes(handle, *(ctypes.byref(times, 8 * n) for n in range(4))):
                started = times[0]
            kernel.CloseHandle(handle)
            found.append((entry.pid, entry.parent, path, started))
        more = kernel.Process32NextW(snapshot, ctypes.byref(entry))
    kernel.CloseHandle(snapshot)
    return found


def family(running: list[tuple[int, int, str, int]]) -> list[tuple[tuple[int, int], str]]:
    """For ``package``. Windows gives numbers of ended processes to new ones, so a parent
    that is younger than its child is not really its parent."""
    started = {pid: when for pid, _, _, when in running}
    return [((pid, parent if started.get(parent) and started[parent] < when else 0), path)
            for pid, parent, path, when in running]


# -- running it -------------------------------------------------------------

class _Device:
    def __init__(self):
        self._kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self._kernel.CreateFileW.restype = ctypes.c_void_p
        read_write, existing = 0xC0000000, 3
        handle = self._kernel.CreateFileW(DEVICE, read_write, 0, None, existing, 0, None)
        if handle in (None, ctypes.c_void_p(-1).value):
            raise ctypes.WinError(ctypes.get_last_error())
        self._handle = ctypes.c_void_p(handle)

    def ask(self, number: int, data: bytes = b"", neither: bool = False) -> bytes:
        code = 0x8000 << 16 | number << 2 | (3 if neither else 0)
        answer, size = ctypes.create_string_buffer(8), ctypes.c_uint32()
        if not self._kernel.DeviceIoControl(
                self._handle, code, data or None, len(data), None if data or neither else answer,
                0 if data or neither else 8, ctypes.byref(size), None):
            raise ctypes.WinError(ctypes.get_last_error())
        return answer.raw[:size.value]

    @property
    def state(self) -> int:
        return int.from_bytes(self.ask(9), "little")

    def reset(self) -> None:
        self.ask(11, neither=True)

    def close(self) -> None:
        self._kernel.CloseHandle(self._handle)


class SplitTunnel:
    """The driver at work, for as long as the VPN is connected."""

    CHECK_SECONDS = 3

    def __init__(self, mode: str, apps: Iterable[str]):
        self.mode, self.apps = mode, list(apps)
        self._device: _Device | None = None
        self._layers = False  # Whether the driver has been given its places.
        self._lock = threading.RLock()
        self._ended = threading.Event()
        self._home = self._tunnel = ""

    def start(self, home: str, tunnel: str, server: str = "") -> None:
        """Raises SplitError. ``server`` tells when this computer's own address changes."""
        paths = [path for path in map(device_path, self.apps) if path]
        if not paths:
            return  # The apps are gone; nothing to do.
        self._home, self._tunnel = home, tunnel
        try:
            _load()
            self._device = _Device()
            if self._device.state != _STARTED:
                self._device.reset()  # A crash left it at work.
            with layers.Layers() as places:
                places.add()
            self._layers = True
            self._device.ask(1, layers.KEYS)
            self._device.ask(3, package(family(processes()), 2))
            self._tell_addresses()
            self._device.ask(6, package([((), path) for path in paths], 0))
            if self._device.state != _ENGAGED:
                raise OSError("the driver is not at work")
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            log.warning("Choosing apps failed: %r", error)
            self.stop()
            raise SplitError(FAILED) from error
        except SplitError:
            self.stop()
            raise
        if server:
            threading.Thread(target=self._watch, args=(server,), daemon=True).start()

    def _tell_addresses(self) -> None:
        pair = (self._tunnel, self._home) if self.mode == SKIP else (self._home, self._tunnel)
        self._device.ask(4, addresses(*pair))

    def _watch(self, server: str) -> None:
        """Another network, such as other Wi-Fi, gives this computer another address."""
        while not self._ended.wait(self.CHECK_SECONDS):
            try:
                home = address_toward(server)
                with self._lock:
                    if home in (self._home, self._tunnel) or self._ended.is_set():
                        continue
                    self._home = home
                    self._tell_addresses()
            except OSError as error:
                log.info("Choosing apps: %r", error)

    def stop(self) -> None:
        self._ended.set()
        with self._lock:
            if self._device:
                try:
                    if self._device.state > _STARTED:
                        self._device.reset()
                except OSError as error:
                    log.warning("The driver could not be reset: %r", error)
                self._device.close()
                self._device = None
                _sc("stop", SERVICE)
            if self._layers:
                self._layers = False
                try:
                    with layers.Layers() as places:
                        places.remove()
                except OSError as error:
                    log.info("The driver's places stay until the next time: %r", error)


def own_apps() -> list[str]:
    """The programs of this user that are running now, by their full paths."""
    from ctypes import wintypes

    if not system.WINDOWS:
        return []
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.restype = ctypes.c_void_p
    windows, found = str(system.windows_folder()).lower() + "\\", {}
    for number, _, path, _ in processes():
        if not path:
            continue
        if handle := kernel.OpenProcess(0x1000, False, number):
            handle = ctypes.c_void_p(handle)
            buffer, size = ctypes.create_unicode_buffer(1024), wintypes.DWORD(1024)
            if kernel.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
                name = buffer.value
                if not name.lower().startswith(windows) and name != system.own_program():
                    found[name.lower()] = name
            kernel.CloseHandle(handle)
    return sorted(found.values(), key=lambda path: path.rsplit("\\", 1)[-1].lower())
