"""Administrator rights and other operating system details."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

WINDOWS, MAC = sys.platform == "win32", sys.platform == "darwin"


class Told(Exception):
    """An error whose message is meant for the user."""


def is_admin() -> bool:
    if WINDOWS:
        import ctypes

        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    return os.geteuid() == 0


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


def windows_folder() -> Path:
    """Asked of Windows itself, not read from a variable that any program can set."""
    import ctypes

    buffer = ctypes.create_unicode_buffer(260)
    if not ctypes.windll.kernel32.GetSystemWindowsDirectoryW(buffer, 260):
        raise OSError("Windows' folder is unknown")
    return Path(buffer.value)


def windows_program(name: str) -> str:
    """One of Windows' own programs, by its full path, so that no other is found first."""
    return str(windows_folder() / "System32" / name) if WINDOWS else name


def machine() -> str:
    """The kind of processor: "amd64" or "arm64"."""
    import platform

    name = platform.machine().lower()
    return {"x86_64": "amd64", "aarch64": "arm64"}.get(name, name)


def leave_no_libraries() -> None:
    """The built app for Linux finds its own libraries through a variable, which programs it
    starts, such as OpenVPN or a browser, must not inherit: they need the system's."""
    if FROZEN and not WINDOWS and not MAC:
        before = os.environ.pop("LD_LIBRARY_PATH_ORIG", None)
        os.environ.pop("LD_LIBRARY_PATH", None)
        if before:
            os.environ["LD_LIBRARY_PATH"] = before


def own_program() -> str:
    """The program file this process really runs from."""
    if not WINDOWS:
        return sys.executable
    import ctypes

    buffer = ctypes.create_unicode_buffer(1024)
    ctypes.windll.kernel32.GetModuleFileNameW(None, buffer, 1024)
    return buffer.value


def command(*arguments: str) -> tuple[str, list[str], str | None]:
    """How to start another copy of this app: program, arguments and folder."""
    if FROZEN:
        return sys.executable, list(arguments), None
    windowed = Path(sys.executable).with_name("pythonw.exe")
    return (str(windowed if windowed.exists() else sys.executable),
            ["-m", "immersionvpn", *arguments], str(Path(__file__).resolve().parent.parent))


def run_as_admin(*arguments: str) -> int:
    """Start another copy with administrator rights. Its process number, or 0 if the user
    said no. Windows only."""
    import ctypes
    from ctypes import wintypes

    class Info(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("mask", wintypes.ULONG), ("window", wintypes.HWND),
                    ("verb", wintypes.LPCWSTR), ("file", wintypes.LPCWSTR),
                    ("parameters", wintypes.LPCWSTR), ("folder", wintypes.LPCWSTR),
                    ("show", ctypes.c_int), ("instance", wintypes.HINSTANCE),
                    ("list", ctypes.c_void_p), ("kind", wintypes.LPCWSTR),
                    ("key", wintypes.HKEY), ("hotkey", wintypes.DWORD),
                    ("icon", wintypes.HANDLE), ("process", wintypes.HANDLE)]

    program, words, folder = command(*arguments)
    keep_process, no_window = 0x40, 0
    info = Info(size=ctypes.sizeof(Info), mask=keep_process, verb="runas", file=program,
                parameters=subprocess.list2cmdline(words), folder=folder, show=no_window)
    if not ctypes.windll.shell32.ShellExecuteExW(ctypes.byref(info)) or not info.process:
        return 0
    kernel = ctypes.windll.kernel32
    kernel.GetProcessId.argtypes = kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    number = kernel.GetProcessId(info.process)
    kernel.CloseHandle(info.process)
    return number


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
    folder = Path(tempfile.mkdtemp(prefix="immersionvpn-", dir=windows_folder() / "Temp"))
    done = subprocess.run([windows_program("icacls.exe"), str(folder), "/inheritance:r", "/grant:r",
                           *_ADMINS_AND_SYSTEM], capture_output=True, creationflags=0x08000000)
    if done.returncode:
        folder.rmdir()
        raise OSError("The folder could not be protected")
    return folder


def show_running() -> None:
    """Lets the uninstaller see that the app is open. Windows forgets this when it closes."""
    if WINDOWS and FROZEN:
        import ctypes

        ctypes.windll.kernel32.CreateMutexW(None, False, "ImmersionVPN")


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
