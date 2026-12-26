"""Run OpenVPN and follow what it is doing. Contains no user interface code."""
from __future__ import annotations

import logging
import os
import re
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path

from . import system

log = logging.getLogger(__name__)

CONNECTING, CONNECTED, RECONNECTING, DISCONNECTED, FAILED = (
    "connecting", "connected", "reconnecting", "disconnected", "failed",
)
LOST = "The VPN connection was lost."
REFUSED = "The server refused the connection. It may be full."
ACTIVE = {CONNECTING, CONNECTED, RECONNECTING}

NO_DNS = "DNS leak protection could not be turned on."

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# Text in OpenVPN's log -> what to tell the user. The first match wins.
_REASONS = (
    ("AUTH_FAILED", REFUSED),
    ("block_dns", NO_DNS),
    ("no tap-windows", "OpenVPN's network adapter is missing. Reinstalling OpenVPN should fix it."),
    ("adapters on this system are currently in use",
     "OpenVPN's network adapter is in use by another VPN. Disconnect it and try again."),
    ("access is denied", "Administrator rights are needed to connect."),
    ("requires elevation", "Administrator rights are needed to connect."),
    ("operation not permitted", "Administrator rights are needed to connect."),
    ("completed with errors", "Your traffic could not be sent through the VPN."),
    ("certificate verify failed", "The server's security certificate is not valid."),
    ("verify eku error", "The server's security certificate is not valid."),
    ("verify error", "The server's security certificate is not valid."),
    ("cannot resolve host", "The server's address could not be found."),
    ("tls key negotiation failed", "The server did not respond."),
    ("connection failed", "The server did not respond."),
    ("connection reset", "The server closed the connection."),
    ("options error", "OpenVPN did not accept the settings for this server."),
)


def find_openvpn() -> str | None:
    """Path to the OpenVPN program, or None if it is not installed."""
    candidates = [system.override("OPENVPN_BIN")]
    if sys.platform == "win32":
        import winreg

        for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
            try:
                with winreg.OpenKey(
                    winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\OpenVPN", 0, winreg.KEY_READ | view
                ) as key:
                    candidates.append(winreg.QueryValueEx(key, "exe_path")[0])
            except OSError:
                pass
        candidates += [os.path.join(folder, "OpenVPN", "bin", "openvpn.exe")
                       for folder in system.program_folders()]
    elif system.MAC:
        # The app brings its own. Homebrew's could be changed by any program of the user, and
        # it would run with all rights, so only a copy run from the source code uses that.
        candidates += [str(Path(__file__).resolve().parent / "openvpn")] if system.FROZEN else [
            "/opt/homebrew/sbin/openvpn", "/usr/local/sbin/openvpn"]
    else:
        candidates += ["/usr/sbin/openvpn", "/usr/bin/openvpn"]
    return next((path for path in candidates if path and Path(path).is_file()), None)


class _Cancelled(Exception):
    """Stopped, or out of time, before OpenVPN was started."""


class VpnProcess:
    """One OpenVPN connection attempt.

    ``on_state(state, message)`` is called from a background thread. The last
    call is always DISCONNECTED (the user asked for it) or FAILED. A full server
    is asked again until ``timeout``, or until it has refused ``refusals`` times.
    """

    def __init__(
        self, binary: str, config_text: str,
        on_state: Callable[[str, str], None],
        on_log: Callable[[str], None] = lambda line: None,
        timeout: float = 40,
        refusals: int = 0,
        on_traffic: Callable[[int, int], None] = lambda down, up: None,
    ):
        self._binary = binary
        self._config = config_text
        self._on_state = on_state
        self._on_log = on_log
        self._timeout = timeout
        self._refusals_allowed = refusals
        self._on_traffic = on_traffic
        self.address = ""  # Ours inside the VPN, once connected.
        self._address_known = threading.Event()
        self._refused = 0
        self._giving_up = False
        self._ask_again = False
        self._process: subprocess.Popen | None = None
        self._management: socket.socket | None = None
        self._lock = threading.Lock()
        self._stopping = False
        self._was_connected = False
        self._timed_out = False
        self._reason = ""
        self._thread = threading.Thread(target=self._run, name="openvpn", daemon=True)

    @property
    def started(self) -> bool:
        return self._thread.ident is not None

    def start(self) -> None:
        self._thread.start()

    def stop(self, wait: float = 0) -> bool:
        """Ask OpenVPN to close cleanly. Returns True once it has ended."""
        with self._lock:
            first = not self._stopping
            self._stopping = True
        if first:
            threading.Thread(target=self._shut_down, name="openvpn-stop", daemon=True).start()
        if wait:
            self._thread.join(wait)
        return not self._thread.is_alive()

    # -- background threads -------------------------------------------------

    def _run(self) -> None:
        self._on_state(CONNECTING, "")
        timer = threading.Timer(self._timeout, self._give_up)
        timer.daemon = True
        try:
            timer.start()
            while True:
                self._ask_again = False
                self._launch()
                for raw in self._process.stdout:
                    self._read_line(raw.decode("utf-8", errors="replace").rstrip(), timer)
                self._process.wait()
                if not self._ask_again:
                    break
                self._close_management()
                time.sleep(0.3)
        except _Cancelled:
            pass
        except OSError as error:
            log.exception("OpenVPN could not be started")
            self._reason = self._reason or f"OpenVPN could not be started ({error.strerror})."
        finally:
            timer.cancel()
            self._close_management()
        self._finish()

    def _launch(self) -> None:
        # OpenVPN connects back to this socket. It lets us ask for a clean
        # shutdown, and OpenVPN exits by itself if this program ever crashes.
        listener = socket.create_server(("127.0.0.1", 0), backlog=1)
        port = listener.getsockname()[1]
        config = (
            f"management 127.0.0.1 {port}\nmanagement-client\n" + self._config
        )
        threading.Thread(
            target=self._accept_management, args=(listener,),
            name="openvpn-management", daemon=True,
        ).start()
        with self._lock:
            if self._stopping or self._timed_out:
                listener.close()
                raise _Cancelled
            # The profile goes through stdin, so it is never written to disk
            # where another program could change it.
            self._process = subprocess.Popen(
                [self._binary, "--config", "stdin"],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                creationflags=_NO_WINDOW,
            )
        try:
            self._process.stdin.write(config.encode())
            self._process.stdin.close()
        except OSError:
            log.warning("OpenVPN ended before reading its settings")

    def _accept_management(self, listener: socket.socket) -> None:
        with listener:
            listener.settimeout(15)
            try:
                connection, _ = listener.accept()
            except OSError:
                return
        connection.settimeout(None)
        self._management = connection
        # Also keeps OpenVPN from blocking on a full buffer.
        try:
            connection.sendall(b"state on\nbytecount 2\n")
            for raw in connection.makefile("rb"):
                self._read_management(raw.decode("ascii", "replace").strip())
        except OSError:
            pass

    def _read_management(self, line: str) -> None:
        if found := re.match(r">BYTECOUNT:(\d+),(\d+)", line):
            self._on_traffic(int(found[1]), int(found[2]))
        elif line.startswith(">STATE:"):  # time, state, details, our address, ...
            parts = line.split(",")
            if len(parts) > 3 and parts[1] in ("ASSIGN_IP", "CONNECTED") and parts[3]:
                self.address = parts[3]
                self._address_known.set()

    def _read_line(self, line: str, timer: threading.Timer) -> None:
        self._on_log(line)
        if self._giving_up or self._ask_again:
            self._process.terminate()  # OpenVPN may miss this while it restarts by itself.
            return
        lowered = line.lower()
        for text, reason in _REASONS:
            if text.lower() in lowered:
                self._reason = reason
                break
        if "soft,auth-failure" in lowered and not self._was_connected:
            self._refused += 1
            self._giving_up = self._refused == self._refusals_allowed
            if self._giving_up:
                self._process.terminate()  # Nothing on the computer was changed yet.
                return
        pause = re.search(r"Restart pause, (\d+) second", line)
        if pause and int(pause[1]) > 1 and self._refused and not self._was_connected:
            # OpenVPN 2.7 insists on waiting ten seconds after a refusal, but a
            # place usually frees up much sooner. Starting it again skips that.
            self._ask_again = True
            self._process.terminate()
            return
        if "Initialization Sequence Completed" in line:
            if "With Errors" in line:
                threading.Thread(target=self._shut_down, daemon=True).start()
                return
            timer.cancel()
            self._reason = ""
            self._was_connected = True
            if not self._stopping:
                self._address_known.wait(1)  # It arrives another way, and may be a bit later.
                self._on_state(CONNECTED, "")
        elif "process restarting" in line and self._was_connected and not self._stopping:
            self._on_state(RECONNECTING, "")

    def _give_up(self) -> None:
        with self._lock:
            self._timed_out = True
        self._shut_down()

    def _shut_down(self) -> None:
        process, management = self._process, self._management
        if not process or process.poll() is not None:
            return
        if management:
            try:
                management.sendall(b"signal SIGTERM\n")
                process.wait(6)
                return
            except (OSError, subprocess.TimeoutExpired):
                log.warning("OpenVPN did not close when asked; ending it")
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(3)
            except subprocess.TimeoutExpired:
                process.kill()

    def _close_management(self) -> None:
        if self._management:
            try:
                self._management.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            self._management.close()
            self._management = None

    def _finish(self) -> None:
        if self._stopping:
            self._on_state(DISCONNECTED, "")
        elif self._was_connected:
            self._on_state(FAILED, LOST)
        elif self._timed_out and not self._refused:
            self._on_state(FAILED, "The server took too long to respond.")
        else:
            self._on_state(FAILED, self._reason or "OpenVPN stopped unexpectedly.")
