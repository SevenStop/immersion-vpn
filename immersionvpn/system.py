"""Administrator rights and other operating system details."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

WINDOWS = sys.platform == "win32"


def is_admin() -> bool:
    if WINDOWS:
        import ctypes

        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    return os.geteuid() == 0


def relaunch_as_admin() -> bool:
    """Start an elevated copy. False if the user said no. Windows only."""
    if not WINDOWS:
        return False
    import ctypes

    program, folder, arguments = sys.executable, None, []
    if not getattr(sys, "frozen", False):
        windowed = Path(program).with_name("pythonw.exe")
        program = str(windowed if windowed.exists() else program)
        arguments = ["-m", "immersionvpn"]
        folder = str(Path(__file__).resolve().parent.parent)
    execute = ctypes.windll.shell32.ShellExecuteW
    execute.restype = ctypes.c_void_p
    code = execute(None, "runas", program, subprocess.list2cmdline(arguments), folder, 1)
    return (code or 0) > 32


FROZEN = bool(getattr(sys, "frozen", False))


def override(name: str) -> str | None:
    """A program chosen by an environment variable, for development only.

    The released app runs programs as administrator, and any program of the user
    can set an environment variable, so there it never decides what runs.
    """
    return None if FROZEN else os.environ.get(name)


def program_folders() -> list[str]:
    """Where programs are installed. Read from where only administrators can change it,
    not from environment variables, which any program of the user can set."""
    if not WINDOWS:
        return []
    import winreg

    found = []
    for name in ("ProgramFilesDir", "ProgramW6432Dir"):
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                                r"SOFTWARE\Microsoft\Windows\CurrentVersion", 0,
                                winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as key:
                folder = winreg.QueryValueEx(key, name)[0]
        except OSError:
            continue
        if folder and folder not in found:
            found.append(folder)
    return found


_ADMINS_AND_SYSTEM = ("*S-1-5-32-544:(OI)(CI)F", "*S-1-5-18:(OI)(CI)F")


def admin_only_folder() -> Path:
    """A new, empty folder that only administrators and Windows itself can open.

    It is made in Windows' own temporary folder, where other users' programs may
    add things but cannot remove or rename what is not theirs, so nothing can be
    swapped in while a program running as administrator uses it.
    """
    import tempfile

    if not WINDOWS:
        return Path(tempfile.mkdtemp(prefix="immersionvpn-"))  # Only its owner, root.
    import ctypes

    buffer = ctypes.create_unicode_buffer(260)
    if not ctypes.windll.kernel32.GetSystemWindowsDirectoryW(buffer, 260):
        raise OSError("Windows' folder is unknown")
    folder = Path(tempfile.mkdtemp(prefix="immersionvpn-", dir=Path(buffer.value) / "Temp"))
    done = subprocess.run(["icacls", str(folder), "/inheritance:r", "/grant:r",
                           *_ADMINS_AND_SYSTEM], capture_output=True, creationflags=0x08000000)
    if done.returncode:
        folder.rmdir()
        raise OSError("The folder could not be protected")
    return folder


def set_taskbar_identity() -> None:
    """Show our own icon in the taskbar instead of Python's."""
    if WINDOWS:
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("ImmersionVPN")


def asset(name: str) -> str:
    return str(Path(__file__).resolve().parent / "assets" / name)


def _crypt(name: str, data: bytes) -> bytes:
    import ctypes
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_char))]

    given, found = Blob(len(data), ctypes.create_string_buffer(data, len(data))), Blob()
    no_window = 1
    call = getattr(ctypes.WinDLL("crypt32", use_last_error=True), name)
    if not call(ctypes.byref(given), None, None, None, None, no_window, ctypes.byref(found)):
        raise OSError(f"{name} failed")
    try:
        return ctypes.string_at(found.data, found.size)
    finally:
        free = ctypes.WinDLL("kernel32").LocalFree
        free.argtypes = [ctypes.c_void_p]
        free(ctypes.cast(found.data, ctypes.c_void_p))


def protect(data: bytes) -> bytes:
    """Encrypt something so that only this user, on this computer, can read it."""
    return _crypt("CryptProtectData", data) if WINDOWS else data


def unprotect(data: bytes) -> bytes:
    return _crypt("CryptUnprotectData", data) if WINDOWS else data
