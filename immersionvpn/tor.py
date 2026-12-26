"""Tor, for browsing only: runs the Tor program and opens one browser window through it.

Nothing else on the computer is sent through Tor, and no administrator rights
are needed. The program comes from the Tor Project and is downloaded when it is
first used.
"""
from __future__ import annotations

import bisect
import hashlib
import io
import ipaddress
import json
import logging
import os
import re
import shutil
import socket
import ssl
import subprocess
import tarfile
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path

import certifi

from . import system, web
from .engine import _NO_WINDOW, CONNECTED, CONNECTING, DISCONNECTED, FAILED
from .i18n import N_

log = logging.getLogger(__name__)

WEBSITE = "https://www.torproject.org/download/"
# The archive keeps every version. To update Tor, change the version and all checksums: of the
# download, and of the program in it. The Tor Project signs the list of the former:
# https://support.torproject.org/tbb/how-to-verify-signature/
VERSION = "16.0.4"
_SUMS = {
    "windows-x86_64": ("a604c095282582fb7a466a47c945715f0ea148cbe8bbfe71a070970c702dbbd9",
                       "67a4e82af0ff88e04d0cda06d185ce9f140001f182d485295f6e0442925abf43"),
    "linux-x86_64": ("a5ac5838df392c793e98170ff86b4de01d85e9ac11a6471e5c8b6b60c83fc6c7",
                     "b552fc01a8d81f131b5f73cf3bbc88531fccc0af733ff5f18f309db7f688b742"),
    "linux-aarch64": ("e0d3c391e5e94a9052e2a88c3d37548923b6f4a1b6011645d399a0ee7932ce98",
                      "1b7adac3be2d6427afe1b7fdbb52601495ebf6e13383c73921ed9d878c94c139"),
    "macos-x86_64": ("ef8d2b4e251b4649816caccac4b1006c0b44aa1d61ee7f08f3e10bb7724a6fd0",
                     "6feecbe49c5c5f1af57995a56dfa3c2981f0c9e5006b59f92b42ac475ec7fdaf"),
    "macos-aarch64": ("cad68d130daeaa24a10a6dd3c42174f5c20cbc0a91e84a9e0a88422fafebf0c8",
                      "980c40538b7fcb3f1ae7e491d018044f477226763f95a43476e947097259dc4b"),
}
_KIND = ("windows-x86_64" if system.WINDOWS else ("macos-" if system.MAC else "linux-")
         + {"arm64": "aarch64"}.get(system.machine(), "x86_64"))
URL = (f"https://archive.torproject.org/tor-package-archive/torbrowser/{VERSION}/"
       f"tor-expert-bundle-{_KIND}-{VERSION}.tar.gz")
SHA256, PROGRAM_SHA256 = _SUMS[_KIND]

NOT_DOWNLOADED = N_("Tor could not be downloaded.")
NOT_STARTED = N_("Tor could not connect. Some networks block it.")
NO_EXIT = N_("Tor has no way out in this country right now. Choose another, or none.")
NO_BROWSER = N_("Chrome, Edge or Brave is needed to open a Tor window.")
ENDED = N_("Tor has stopped. Pages in its window no longer load.")

_PROGRAM = "tor.exe" if system.WINDOWS else "tor"
_LIBRARIES = () if system.WINDOWS else ("libevent-2.1.7.dylib",) if system.MAC else (
    "libcrypto.so.3", "libevent-2.1.so.7", "libssl.so.3")
_FILES = {**{f"tor/{name}": name for name in (_PROGRAM, *_LIBRARIES)},
          "data/geoip": "geoip", "data/geoip6": "geoip6"}
_CHECK = "check.torproject.org"


class TorError(system.Told):
    pass


def install(folder: Path) -> Path:
    """The Tor program, downloaded if it is not there yet."""
    program = folder / _PROGRAM
    if all((folder / name).is_file() for name in _FILES.values()) \
            and _checksum(program.read_bytes()) == PROGRAM_SHA256:
        return program
    try:
        page = web.get(URL, timeout=60)
    except web.WebError as error:
        raise TorError(NOT_DOWNLOADED) from error
    # Never run a file that is not exactly the one we expect.
    if page.status != 200 or _checksum(page.body) != SHA256:
        raise TorError(NOT_DOWNLOADED)
    folder.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(page.body), mode="r:gz") as bundle:
        for inside, name in _FILES.items():
            (folder / name).write_bytes(bundle.extractfile(inside).read())
    program.chmod(0o700)
    return program


def _checksum(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def find_browser() -> str | None:
    """A browser that can be told to send everything through Tor."""
    if system.MAC:
        places = [folder / f"{name}.app/Contents/MacOS/{name}"
                  for name in ("Google Chrome", "Microsoft Edge", "Brave Browser", "Chromium")
                  for folder in (Path("/Applications"), Path.home() / "Applications")]
        return next((str(place) for place in places if place.is_file()), None)
    if not system.WINDOWS:
        return next(filter(None, map(shutil.which, (
            "google-chrome", "google-chrome-stable", "microsoft-edge", "microsoft-edge-stable",
            "brave-browser", "brave", "chromium", "chromium-browser"))), None)
    import winreg

    # Any program of the user can change the user's own list, so with administrator rights
    # only the computer's list, which only administrators can change, decides what runs.
    roots = (winreg.HKEY_LOCAL_MACHINE,) if system.is_admin() else (
        winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE)
    for name in ("chrome.exe", "msedge.exe", "brave.exe"):
        for root in roots:
            try:
                path = winreg.QueryValue(
                    root, rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{name}")
            except OSError:
                continue
            if path and Path(path.strip('"')).is_file():
                return path.strip('"')
    return None


def new_profile(folder: Path) -> Path:
    """An empty folder for a browser of its own. Removes those that are no longer used."""
    for old in folder.glob("browser-*"):
        try:
            shutil.rmtree(old.rename(folder / f"old-{time.time_ns()}"), ignore_errors=True)
        except OSError:
            pass  # Its window is still open.
    return Path(tempfile.mkdtemp(prefix="browser-", dir=folder))


def profiles_for(browser: str, folder: Path) -> Path:
    """Where the browser may keep a profile. A snap for Linux may only use a folder of its own."""
    # Ubuntu's "chromium-browser" is only a small script that starts the snap.
    if not ("/snap/" in browser or os.path.realpath(browser) == "/usr/bin/snap"
            or browser.endswith("/chromium-browser") and Path("/snap/bin/chromium").exists()):
        return folder
    name = Path(browser).name.removesuffix("-browser").removesuffix("-stable")
    place = Path.home() / "snap" / name / "common" / "ImmersionVPN"
    place.mkdir(parents=True, exist_ok=True)
    return place


def browser_command(browser: str, port: int, profile: Path) -> list[str]:
    private = "--inprivate" if "msedge" in browser.lower() else "--incognito"
    return [
        browser, f"--user-data-dir={profile}", private, "--no-first-run",
        "--no-default-browser-check", "--disable-sync", "--disable-background-networking",
        f"--proxy-server=socks5://127.0.0.1:{port}",
        "--proxy-bypass-list=<-loopback>",  # No exceptions, not even this computer.
        # Anything that tried to look up a name by itself would fail instead of leaking.
        "--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE 127.0.0.1",
        "--force-webrtc-ip-handling-policy", "--webrtc-ip-handling-policy=disable_non_proxied_udp",
        f"https://{_CHECK}/",
    ]


def open_browser(command: list[str], folder: Path) -> None:
    """Start the browser with the user's normal rights, even if we have administrator rights.

    A browser opens pages from anywhere, so it must never run as administrator. Windows
    Explorer always runs with the user's normal rights, and opens a shortcut as a double
    click would, so it is asked to open one to the browser.
    """
    if not (system.WINDOWS and system.is_admin()):
        subprocess.Popen(command)
        return
    shortcut = folder / "Tor window.lnk"
    made = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command",
         "$link = (New-Object -ComObject WScript.Shell).CreateShortcut($env:TOR_LINK); "
         "$link.TargetPath = $env:TOR_TARGET; $link.Arguments = $env:TOR_ARGUMENTS; $link.Save()"],
        env={**os.environ, "TOR_LINK": str(shortcut), "TOR_TARGET": command[0],
             "TOR_ARGUMENTS": subprocess.list2cmdline(command[1:])},
        capture_output=True, creationflags=_NO_WINDOW, timeout=30)
    if made.returncode or not shortcut.is_file():
        raise TorError(NO_BROWSER)
    subprocess.Popen([str(Path(os.environ.get("SystemRoot", r"C:\Windows")) / "explorer.exe"),
                      str(shortcut)])


def protected_copy(program: Path) -> Path:
    """Tor's files in a folder that only administrators can change, checked once more.

    With administrator rights Tor must not run from the user's own folder, where any of the
    user's programs could swap the program or its settings between the check and the start.
    """
    data = program.read_bytes()
    if _checksum(data) != PROGRAM_SHA256:
        raise TorError(NOT_DOWNLOADED)
    folder = system.admin_only_folder()
    (folder / "tor.exe").write_bytes(data)
    for name in ("geoip", "geoip6"):
        (folder / name).write_bytes((program.parent / name).read_bytes())
    return folder


def fetch(port: int, host: str, path: str, timeout: float = 20) -> bytes:
    """The body of a page, opened through Tor. Raises OSError."""
    context = ssl.create_default_context(cafile=certifi.where())
    with socket.create_connection(("127.0.0.1", port), timeout) as plain:
        name = host.encode()
        plain.sendall(b"\5\1\0")
        if _exactly(plain, 2) != b"\5\0":
            raise OSError("not a proxy")
        plain.sendall(b"\5\1\0\3" + bytes([len(name)]) + name + (443).to_bytes(2, "big"))
        if _exactly(plain, 10)[1]:  # Tor always answers with an IPv4 address.
            raise OSError("no way out")
        with context.wrap_socket(plain, server_hostname=host) as secure:
            secure.sendall(f"GET {path} HTTP/1.0\r\nHost: {host}\r\n\r\n".encode())
            answer = b""
            while data := secure.recv(65536):
                answer += data
                if len(answer) > 1_000_000:
                    break
    head, _, body = answer.partition(b"\r\n\r\n")
    if b" 200 " not in head.split(b"\r\n")[0] + b" ":
        raise OSError("unexpected answer")
    return body


def _exactly(connection: socket.socket, size: int) -> bytes:
    data = b""
    while len(data) < size:
        more = connection.recv(size - len(data))
        if not more:
            raise OSError("the connection was closed")
        data += more
    return data


def countries_of(addresses: list[str], table: Path) -> list[str]:
    """Tor's own idea of where IPv4 addresses are. Empty for those it does not know."""
    ranges = []
    for line in table.read_text("ascii").splitlines():
        if line[:1].isdigit():
            first, last, code = line.split(",")
            ranges.append((int(first), int(last), code))
    starts = [first for first, _, _ in ranges]
    found = []
    for address in addresses:
        try:
            wanted = int(ipaddress.IPv4Address(address))
        except ValueError:
            found.append("")
            continue
        at = bisect.bisect_right(starts, wanted) - 1
        _, last, code = ranges[at] if at >= 0 else (0, -1, "")
        found.append(code if wanted <= last and code != "??" else "")
    return found


def country_of(address: str, table: Path) -> str:
    return countries_of([address], table)[0]


def exits(listing: str) -> list[str]:
    """The addresses of the relays that let traffic out, from Tor's "ns/all" listing."""
    found, address = [], ""
    for line in listing.splitlines():
        words = line.split()
        if words[:1] == ["r"] and len(words) >= 7:
            address = words[6]
        elif words[:1] == ["s"] and address:
            if "Exit" in words and "BadExit" not in words and "Running" in words \
                    and "Valid" in words:
                found.append(address)
            address = ""
    return found


class Control:
    """Tor's control connection, for the few questions this program asks."""

    def __init__(self, port: int, cookie: bytes):
        self._socket = socket.create_connection(("127.0.0.1", port), 10)
        self._file = self._socket.makefile("rb")
        self.ask(f"AUTHENTICATE {cookie.hex()}")

    def ask(self, command: str) -> list[str]:
        """The answer's lines. Raises OSError if Tor says no."""
        self._socket.sendall(command.encode() + b"\r\n")
        lines = []
        while True:
            line = self._file.readline().decode("utf-8", "replace").rstrip("\r\n")
            if not line:
                raise OSError("Tor closed the control connection")
            if line[3:4] == "+":  # A long answer, up to a line with only a dot.
                while (more := self._file.readline().decode("utf-8", "replace")
                       .rstrip("\r\n")) != ".":
                    lines.append(more)
            elif line[3:4] == " ":
                if not line.startswith("250"):
                    raise OSError(f"Tor said: {line}")
                return lines
            else:
                lines.append(line[4:])

    def close(self) -> None:
        self._socket.close()


class TorWindow:
    """Tor and its browser window.

    ``on_state(state, message)`` is called from a background thread, with engine's states.
    While connecting, the message is the progress in percent; afterwards "address country".
    """

    START_SECONDS, EXIT_SECONDS = 90, 60

    def __init__(self, folder: Path, country: str, on_state: Callable[[str, str], None]):
        self._folder, self._country, self._on_state = folder, country, on_state
        self._work = folder  # Where Tor runs: elsewhere with administrator rights.
        self._process: subprocess.Popen | None = None
        self._stopping = threading.Event()
        self._lock = threading.Lock()
        self._port = self._control = 0
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._run, name="tor", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        with self._lock:
            self._stopping.set()
            if self._process and self._process.poll() is None:
                self._process.terminate()
        self._ready.set()

    def _run(self) -> None:
        reason = ""
        try:
            self._on_state(CONNECTING, "")
            browser = find_browser()
            if not browser:
                raise TorError(NO_BROWSER)
            program = install(self._folder)
            if system.WINDOWS and system.is_admin():
                self._work = protected_copy(program)
                program = self._work / "tor.exe"
            self._launch(program)
            self._ready.wait(self.START_SECONDS)
            if not self._stopping.is_set():
                if not self._port or self._process.poll() is not None or not self._ready.is_set():
                    raise TorError(NOT_STARTED)
                if re.fullmatch(r"[A-Za-z]{2}", self._country):
                    self._leave_from(self._country.upper())
                seen = self._look()
                if not self._stopping.is_set():
                    # A browser that is still open would keep using the Tor it began with.
                    profile = new_profile(profiles_for(browser, self._folder))
                    open_browser(browser_command(browser, self._port, profile), self._folder)
                    self._on_state(CONNECTED, seen)
                    self._process.wait()
                    reason = ENDED
        except TorError as error:
            reason = str(error)
        except (OSError, tarfile.TarError, KeyError):
            log.exception("Tor could not be used")
            reason = NOT_STARTED
        stopped = self._stopping.is_set()
        self.stop()
        if self._work != self._folder:
            if self._process:
                try:
                    self._process.wait(10)
                except (subprocess.TimeoutExpired, OSError):
                    pass
            shutil.rmtree(self._work, ignore_errors=True)
        self._on_state(*((DISCONNECTED, "") if stopped else (FAILED, reason)))

    def _launch(self, program: Path) -> None:
        # Paths are relative, because Tor does not accept every character in a user's name.
        # The country is chosen only once Tor is running: told at the start to leave from a
        # country with few or no exits, it would wait forever without saying why.
        options = ["SocksPort 127.0.0.1:auto", "ControlPort 127.0.0.1:auto",
                   "CookieAuthentication 1", "CookieAuthFile control.cookie",
                   "DataDirectory state", "GeoIPFile geoip",
                   "GeoIPv6File geoip6", "Log notice stdout", "ClientOnly 1",
                   f"__OwningControllerProcess {os.getpid()}"]  # It ends when we do.
        (self._work / "torrc").write_text("\n".join(options) + "\n", encoding="ascii")
        (self._work / "defaults").write_text("", encoding="ascii")
        with self._lock:
            if self._stopping.is_set():
                return
            self._process = subprocess.Popen(
                [str(program), "--defaults-torrc", "defaults", "-f", "torrc"], cwd=self._work,
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                creationflags=_NO_WINDOW,
                env=None if system.WINDOWS else {**os.environ, "LD_LIBRARY_PATH": str(self._work)})
        threading.Thread(target=self._read, name="tor-log", daemon=True).start()

    def _read(self) -> None:
        for raw in self._process.stdout:
            line = raw.decode("utf-8", "replace").rstrip()
            log.info("tor: %s", line)
            if found := re.search(r"Opened Socks listener .* on 127\.0\.0\.1:(\d+)", line):
                self._port = int(found[1])
            if found := re.search(r"Opened Control listener .* on 127\.0\.0\.1:(\d+)", line):
                self._control = int(found[1])
            if found := re.search(r"Bootstrapped (\d+)%", line):
                if not self._ready.is_set():
                    self._on_state(CONNECTING, found[1])
                if found[1] == "100":
                    self._ready.set()
        self._ready.set()  # It has ended.

    def _leave_from(self, country: str) -> None:
        """Make Tor's traffic leave from this country, if it has a way out."""
        control = Control(self._control, (self._work / "control.cookie").read_bytes())
        try:
            listed = exits("\n".join(control.ask("GETINFO ns/all")))
            places = countries_of(listed, self._work / "geoip")
            count = places.count(country)
            log.info("tor: %d of %d exits are in %s", count, len(listed), country)
            if not count:
                raise TorError(NO_EXIT)
            control.ask(f"SETCONF ExitNodes={{{country.lower()}}} StrictNodes=1")
            control.ask("SIGNAL NEWNYM")  # So that no circuit from before is used.
        finally:
            control.close()

    def _look(self) -> str:
        """Prove that pages open through Tor, and say what they see."""
        until = time.monotonic() + self.EXIT_SECONDS
        while time.monotonic() < until and not self._stopping.is_set() \
                and self._process.poll() is None:
            try:
                answer = json.loads(fetch(self._port, _CHECK, "/api/ip"))
                if answer["IsTor"] is True:
                    address = str(ipaddress.ip_address(answer["IP"]))
                    return f"{address} {country_of(address, self._work / 'geoip')}".strip()
            except (OSError, ValueError, KeyError, TypeError) as error:
                log.info("tor: not yet: %r", error)
            self._stopping.wait(1)
        if self._stopping.is_set():
            return ""
        raise TorError(NO_EXIT if self._country else NOT_STARTED)
