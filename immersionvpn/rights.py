"""Ask for what needs administrator rights, without having them ourselves.

``Rights`` sends each request to the helper (see helper.py) and starts that when it is first
needed. An app that has the rights anyway, because the user started it that way, does the
same work itself.
"""
from __future__ import annotations

import ctypes
import functools
import itertools
import json
import logging
import os
import secrets
import threading
import time
from collections.abc import Callable
from pathlib import Path

from . import APP_NAME, helper, splittunnel, system, unix
from .config import ServerConfig, to_plain
from .engine import CONNECTED, CONNECTING, DISCONNECTED, FAILED, LOST
from .i18n import N_, tr
from .system import Told

log = logging.getLogger(__name__)

DECLINED = N_("Windows was not allowed to make changes, which connecting needs. Try again and "
              "choose Yes.") if system.WINDOWS else N_(
    "The permission that connecting needs was not given. Try again and enter your password.")
NO_HELPER = N_("The part of the app that connects could not be started. Restart the app and try "
               "again.")
ASKING = N_("Windows asks for permission. Choose Yes.") if system.WINDOWS else N_(
    "Enter your password in the system's window.")
# See packaging/linux.py.
INSTALLED = Path("/opt/immersion-vpn")
POLICY = Path("/usr/share/polkit-1/actions/com.immersionvpn.helper.policy")
HELPER_SECONDS = 30  # A portable copy has to unpack itself first.


class RightsError(Told):
    pass


class Connection:
    """One VPN connection. The same methods and reports as engine.VpnProcess."""

    _numbers = itertools.count(1)

    def __init__(self, rights: Rights, config: ServerConfig,
                 on_state: Callable[[str, str], None], on_log: Callable[[str], None],
                 on_traffic: Callable[[int, int], None], options: dict):
        self.number = next(self._numbers)
        self.started = False
        self.address = ""  # Ours inside the VPN, once connected.
        self._rights, self._config, self._options = rights, config, options
        self.on_state, self.on_log, self.on_traffic = on_state, on_log, on_traffic
        self.ended = threading.Event()
        self._stopping = False

    def start(self) -> None:
        self.started = True
        self._rights.in_background(self._start)

    def _start(self) -> None:
        self._rights.connections[self.number] = self
        if not self._rights.quiet():
            self.told(CONNECTING, ASKING)
        try:
            self._rights.ask("connect", number=self.number, server=to_plain(self._config),
                             **self._options)
            if self._stopping:
                self._rights.ask("disconnect")
        except Exception as error:
            if not isinstance(error, Told):
                log.exception("The connection could not be started")
            self.told(FAILED, str(error) if isinstance(error, Told) else NO_HELPER)

    def told(self, state: str, message: str) -> None:
        if self.ended.is_set():
            return
        if state in (DISCONNECTED, FAILED):
            self.ended.set()
            self._rights.connections.pop(self.number, None)
            if self._stopping:
                state, message = DISCONNECTED, ""
        self.on_state(state, message)

    def stop(self, wait: float = 0) -> bool:
        """Ask for a clean end. Returns True once it has ended."""
        if not self._stopping:
            self._stopping = True
            self._rights.in_background(self._stop)
        if wait:
            self.ended.wait(wait)
        return self.ended.is_set()

    def _stop(self) -> None:
        try:
            if self.number in self._rights.connections:
                self._rights.ask("disconnect")
        except Told:
            pass  # The helper is gone, and the connection with it.


class Rights:
    def __init__(self):
        self.connections: dict[int, Connection] = {}
        self._tasks: helper.Tasks | None = None  # If we have the rights ourselves.
        self._pipe = None
        self._opening, self._writing = threading.Lock(), threading.Lock()
        self._waiting: dict[int, tuple[threading.Event, dict]] = {}
        self._ids = itertools.count(1)

    @property
    def direct(self) -> bool:
        return system.is_admin()

    def quiet(self) -> bool:
        """Whether nothing has to be confirmed first."""
        return self.direct or self._pipe is not None or service_installed()

    def in_background(self, work: Callable[[], None]) -> None:
        if self.direct:
            work()  # It only starts something, and returns at once.
        else:
            threading.Thread(target=work, name="rights", daemon=True).start()

    # -- what can be asked for ----------------------------------------------

    def vpn(self, config: ServerConfig, on_state, on_log, on_traffic, **options) -> Connection:
        return Connection(self, config, on_state, on_log, on_traffic, options)

    def block(self, servers: list[str], tunnel: str = "", programs: list[str] = (),
              around: bool = False) -> None:
        self.ask("block", servers=list(servers), tunnel=tunnel, programs=list(programs),
                 around=around)

    def unblock(self) -> None:
        self.ask("unblock")

    def install(self, name: str) -> None:
        self.ask("install", name=name)

    def remove_driver(self) -> None:
        self.ask("remove_driver")

    def close(self) -> None:
        if self._tasks:
            self._tasks.close()
        if pipe := self._pipe:
            helper.hang_up(pipe)

    # -- asking -------------------------------------------------------------

    def ask(self, task: str, **values):
        """Wait for the answer. Raises Told if the user should know why it failed."""
        message, began = {"id": next(self._ids), "task": task, "values": values}, time.monotonic()
        if self.direct:
            if not self._tasks:
                self._tasks = helper.Tasks(self._event)
            answer = helper.answer(self._tasks, message)
        else:
            answer = self._send(message)
        if (took := time.monotonic() - began) > 2:
            log.info("%s took %.1f s", task, took)
        if "problem" in answer:
            raise RightsError(answer["problem"])
        if "error" in answer:
            raise RuntimeError(f"{task}: {answer['error']}")
        return answer.get("result")

    def _send(self, message: dict) -> dict:
        pipe = self._open()
        done, box = threading.Event(), {}
        self._waiting[message["id"]] = done, box
        try:
            with self._writing:
                pipe.send_bytes(json.dumps(message).encode())
        except (OSError, ValueError) as error:
            self._waiting.pop(message["id"], None)
            raise RightsError(NO_HELPER) from error
        done.wait()  # Set by the answer, or when the helper ends.
        if not box:
            raise RightsError(NO_HELPER)
        return box

    def _open(self):
        with self._opening:
            if not self._pipe:
                self._pipe = _start_helper()
                threading.Thread(target=self._listen, args=(self._pipe,), name="helper",
                                 daemon=True).start()
            return self._pipe

    def _listen(self, pipe) -> None:
        try:
            while True:
                message = json.loads(pipe.recv_bytes())
                if "event" in message:
                    self._event(message)
                elif found := self._waiting.pop(message.get("id"), None):
                    found[1].update(message)
                    found[0].set()
        except (EOFError, OSError, ValueError):
            log.info("The helper has ended")
        self._pipe = None
        helper.hang_up(pipe)
        for number in list(self._waiting):
            if found := self._waiting.pop(number, None):
                found[0].set()
        for connection in list(self.connections.values()):
            connection.told(FAILED, LOST)

    def _event(self, event: dict) -> None:
        connection = self.connections.get(event.get("number"))
        if not connection:
            return
        if event["event"] == "state":
            if event["state"] == CONNECTED:
                connection.address = event.get("address", "")
            connection.told(event["state"], event["message"])
        elif event["event"] == "log":
            connection.on_log(event["line"])
        elif event["event"] == "traffic":
            connection.on_traffic(event["down"], event["up"])


@functools.cache  # Only an installer changes it, and that closes the app.
def service_installed() -> bool:
    """Whether the installer has set up the service, and for this very copy of the app."""
    if not system.FROZEN:
        return False
    if not system.WINDOWS:  # The package for Linux says that nobody has to be asked.
        return Path(system.own_program()).parent == INSTALLED and POLICY.is_file()
    try:
        return system.own_program().lower() in splittunnel._sc("qc", helper.SERVICE).stdout.lower()
    except OSError:
        return False


def _start_helper():
    """Start the helper, connect to it, and make sure that it is the real one."""
    if not system.WINDOWS:
        def words(path: str) -> list[str]:
            program, rest, folder = system.command("--helper", path, str(os.getpid()))
            # A copy run from the source code: root starts elsewhere, and would not find it.
            return [*(["/usr/bin/env", f"PYTHONPATH={folder}"] if folder else []), program, *rest]

        try:
            line = unix.start_helper(
                words, tr("{app} needs your password to connect.", app=APP_NAME), HELPER_SECONDS)
        except OSError as error:
            log.warning("The helper did not start: %r", error)
            raise RightsError(NO_HELPER) from error
        if not line:
            raise RightsError(DECLINED)
        return line
    from multiprocessing.connection import Client

    service = service_installed()
    if service:
        name = helper.SERVICE_PIPE
    else:
        name = secrets.token_hex(16)
        if not system.run_as_admin("--helper", name, str(os.getpid())):
            raise RightsError(DECLINED)
    until, start_at = time.monotonic() + HELPER_SECONDS, 0.0
    while True:
        if service and time.monotonic() >= start_at:
            # Again and again: one that still ends the last connection cannot be started yet.
            splittunnel._sc("start", helper.SERVICE)
            start_at = time.monotonic() + 1
        try:
            pipe = Client(helper.PIPE + name, family="AF_PIPE")
            break
        except OSError as error:
            if time.monotonic() > until:
                log.warning("The helper did not answer: %r", error)
                raise RightsError(NO_HELPER) from error
            time.sleep(0.05)
    if owner_of(pipe.fileno()) not in ("S-1-5-18", "S-1-5-32-544"):  # Windows, administrators.
        helper.hang_up(pipe)
        log.warning("Another program pretends to be the helper")
        raise RightsError(NO_HELPER)
    return pipe


def owner_of(handle: int) -> str:
    """Who made a pipe. Programs without administrator rights cannot pretend to be them."""
    advapi, kernel = ctypes.WinDLL("advapi32"), ctypes.WinDLL("kernel32")
    owner, descriptor, text = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_wchar_p()
    kernel_object, only_owner = 6, 1
    if advapi.GetSecurityInfo(ctypes.c_void_p(handle), kernel_object, only_owner,
                              ctypes.byref(owner), None, None, None, ctypes.byref(descriptor)):
        return ""
    try:
        if not advapi.ConvertSidToStringSidW(owner, ctypes.byref(text)):
            return ""
        found = text.value
        kernel.LocalFree(text)
        return found
    finally:
        kernel.LocalFree(descriptor)
