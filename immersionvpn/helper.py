"""The small part of the app that has administrator rights.

The app itself runs like any other program. What only an administrator may do is on the
short list in ``Tasks``: start and stop a VPN connection, the kill switch, choosing apps, and
installing the programs these need. ``rights.py`` asks for them.

An installed app has this as a Windows service that starts when it is needed. A portable
one starts it once, when the user first connects, and Windows asks for permission. On Linux
and Mac the system starts it as root, and asks for a password unless the installer of the
app has arranged otherwise; see unix.py.

It trusts nothing it is sent. A server's settings are checked value by value and written
into a profile of our own (see config.py), programs are only ever run from where only
administrators can change them, and nothing it is sent is ever used as a command.
"""
from __future__ import annotations

import ctypes
import ipaddress
import json
import logging
import os
import re
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path

from . import engine, killswitch, programs, routes, splittunnel, system, unix, wireguard
from .config import DEFAULT_DNS, ConfigError, build_config, build_wireguard, from_plain

log = logging.getLogger(__name__)

SERVICE = "ImmersionVPNHelper"
PIPE = "\\\\.\\pipe\\ImmersionVPN-"
SERVICE_PIPE = "helper"
NOBODY_SECONDS = 30  # It ends if nobody has come by then.
LONGEST = 1_000_000


class Refused(Exception):
    """What was asked for is not allowed."""


def _apps(paths: object) -> list[str]:
    """Only whole paths of program files."""
    if not isinstance(paths, list) or len(paths) > 200:
        raise Refused("programs")
    for path in paths:
        if type(path) is not str or '"' in path or not path.isprintable() \
                or not path.lower().endswith(".exe") or not Path(path).is_absolute() \
                or path.startswith("\\\\"):
            raise Refused("program")
    return paths


def _within(value: object, low: float, high: float) -> float:
    if type(value) not in (int, float) or not low <= value <= high:
        raise Refused("number")
    return value


class Tasks:
    """Everything that can be asked for. ``tell(event)`` reports what happens meanwhile.

    The public methods are the whole list; see ``ALLOWED``.
    """

    ALLOWED = ("connect", "disconnect", "block", "unblock", "install", "remove_driver")

    def __init__(self, tell: Callable[[dict], None]):
        self._tell = tell
        self._process = None
        self._split: splittunnel.SplitTunnel | None = None
        self._blocked = False
        self._state = engine.DISCONNECTED
        self._lock = threading.Lock()
        self._firewall = threading.Lock()  # "unblock" must not overtake "block".

    # -- the connection -----------------------------------------------------

    def connect(self, number: int, server: dict, *, leak_protection: bool = True,
                dns: list[str] = (), seconds: float = 40, refusals: int = 0, mode: str = "",
                apps: list[str] = ()) -> None:
        """Start connecting. Everything after that is told as events with this number."""
        config = from_plain(server)
        dns = tuple(str(ipaddress.IPv4Address(address)) for address in dns)
        apps = _apps(list(apps))
        if mode not in (splittunnel.OFF, splittunnel.SKIP, splittunnel.ONLY):
            raise Refused("mode")
        seconds, refusals = _within(seconds, 1, 600), int(_within(refusals, 0, 100))
        only = mode == splittunnel.ONLY and bool(apps)
        with self._lock:
            if self._process:
                self._process.stop(wait=12)
            self._end_split()
            if system.WINDOWS:
                routes.clean(config.host)
            home = "" if not mode else self._address()
            unnamed = False  # Whether names would be looked up outside the VPN.

            def state(state: str, message: str) -> None:
                nonlocal unnamed
                if not system.WINDOWS:
                    if state == engine.CONNECTED and not self._names_inside(
                            dns or config.dns or DEFAULT_DNS, config, process) and leak_protection is True:
                        unnamed = True
                        process.stop()
                        return
                    if state in (engine.FAILED, engine.DISCONNECTED):
                        self._names_outside()
                        if unnamed:
                            state, message = engine.FAILED, engine.NO_DNS
                if state == engine.CONNECTED and mode and apps:
                    message = self._start_split(mode, apps, home, config, process)
                elif state == engine.FAILED and not self._blocked \
                        or state == engine.DISCONNECTED:
                    # While the kill switch blocks, chosen apps must keep their way out.
                    self._end_split()
                self._state = state
                self._tell({"event": "state", "number": number, "state": state,
                            "message": message, "address": self._inside(config, process)})

            def line(text: str) -> None:
                self._tell({"event": "log", "number": number, "line": text})

            def traffic(down: int, up: int) -> None:
                self._tell({"event": "traffic", "number": number, "down": down, "up": up})

            ipv6 = system.WINDOWS or unix.has_ipv6()
            if config.proto == "wireguard":
                binary = wireguard.find_wireguard()
                text = build_wireguard(config, leak_protection=leak_protection is True, dns=dns,
                                       only_apps=only, ipv6=ipv6)
                if not system.WINDOWS:  # We do that ourselves; its way needs another program.
                    text = re.sub(r"(?m)^DNS = .*\n", "", text)
                make = lambda: wireguard.WireGuardProcess(
                    binary, text, state, line, seconds, on_traffic=traffic)
            else:
                binary = engine.find_openvpn()
                text = build_config(config, leak_protection=leak_protection is True,
                                    windows=system.WINDOWS, dns=dns, only_apps=only, ipv6=ipv6)
                if not system.WINDOWS:  # We do that ourselves, for every version of OpenVPN.
                    text += "setenv opt dns-updown disable\n"
                make = lambda: engine.VpnProcess(
                    binary, text, state, line, seconds, refusals, on_traffic=traffic)
            if not binary:
                raise Refused("the VPN program is not installed")
            process = self._process = make()
        process.start()

    def disconnect(self, wait: float = 0) -> bool:
        """Whether it has ended by now."""
        process = self._process
        return process.stop(wait=_within(wait, 0, 30)) if process else True

    def _names_inside(self, dns: tuple[str, ...], config, process) -> bool:
        try:
            unix.set_dns(dns, self._inside(config, process))
            return True
        except (OSError, subprocess.SubprocessError) as error:
            log.warning("Looking up names: %r", error)
            return False

    @staticmethod
    def _names_outside() -> None:
        try:
            unix.unset_dns()
        except (OSError, subprocess.SubprocessError) as error:
            log.warning("Looking up names again as before: %r", error)

    @staticmethod
    def _address() -> str:
        try:
            return killswitch.local_address()
        except OSError:
            return ""

    @staticmethod
    def _inside(config, process) -> str:
        """Our own address inside the VPN, if it is known."""
        fixed = next((a.split("/")[0] for a in config.addresses if ":" not in a), "")
        return getattr(process, "address", "") or fixed

    def _start_split(self, mode: str, apps: list[str], home: str, config, process) -> str:
        """Empty, or why every app is treated the same."""
        if self._split:
            return ""
        tunnel = self._inside(config, process)
        server = config.host if config.proto != "wireguard" else ""
        split = splittunnel.SplitTunnel(mode, apps)
        try:
            if not home or not tunnel or home == tunnel:
                raise splittunnel.SplitError(splittunnel.FAILED)
            try:
                server = str(ipaddress.IPv4Address(server))
            except ValueError:
                server = ""  # A name; looking it up now would ask through the VPN.
            split.start(home, tunnel, server)
        except splittunnel.SplitError as error:
            return str(error)
        self._split = split
        return ""

    def _end_split(self) -> None:
        split, self._split = self._split, None
        if split:
            split.stop()

    # -- the kill switch ----------------------------------------------------

    def block(self, servers: list[str], tunnel: str = "", programs: list[str] = (),
              around: bool = False) -> None:
        if tunnel:
            tunnel = str(ipaddress.IPv4Address(tunnel))
        servers = [str(ipaddress.IPv4Address(server)) for server in servers]
        programs = _apps(list(programs))
        with self._firewall:
            killswitch.block(servers, tunnel, programs, around is True)
            self._blocked = True

    def unblock(self) -> None:
        with self._firewall:
            killswitch.remove()
            self._blocked = False
        if self._state not in engine.ACTIVE:
            self._end_split()

    # -- installing ---------------------------------------------------------

    def install(self, name: str) -> None:
        if name == "driver":
            splittunnel.install()
        elif name in programs.ALL and not system.WINDOWS:
            if not unix.install(name) or not programs.find(programs.ALL[name]):
                raise programs.SetupError(programs.NOT_INSTALLED)
        elif name in programs.ALL:
            programs.install(programs.ALL[name])
        else:
            raise Refused("program")

    def remove_driver(self) -> None:
        self._end_split()
        splittunnel.remove()

    def close(self) -> None:
        """Nothing may be left running. The kill switch's rule may; see killswitch.py."""
        if self._process:
            self._process.stop(wait=12)
        self._end_split()


def answer(tasks: Tasks, message: object) -> dict:
    """Do what one message asks for."""
    number = message.get("id") if isinstance(message, dict) else None
    try:
        name, values = message["task"], message["values"]
        if name not in Tasks.ALLOWED or not isinstance(values, dict):
            raise Refused("task")
        return {"id": number, "result": getattr(tasks, name)(**values)}
    except system.Told as error:
        return {"id": number, "problem": str(error)}
    except Exception as error:  # Whatever it was, the app must get an answer.
        log.warning("Helper: %r", error)
        return {"id": number, "error": repr(error) if isinstance(
            error, (Refused, ConfigError)) else type(error).__name__}


# -- the pipe ---------------------------------------------------------------

class _Attributes(ctypes.Structure):
    _fields_ = [("length", ctypes.c_uint32), ("descriptor", ctypes.c_void_p),
                ("inherit", ctypes.c_int)]


# Windows itself and administrators may do anything, people at this computer may talk to it,
# nobody may reach it over the network, and programs with normal rights are let in.
_WHO = "D:P(D;;GA;;;NU)(A;;GA;;;SY)(A;;GA;;;BA)(A;;0x12019f;;;IU)S:(ML;;NW;;;ME)"


def _listen(name: str) -> int:
    """A pipe for exactly one visitor. Fails if any program already has one of that name."""
    advapi, kernel = ctypes.WinDLL("advapi32"), ctypes.WinDLL("kernel32", use_last_error=True)
    descriptor = ctypes.c_void_p()
    if not advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW(
            _WHO, 1, ctypes.byref(descriptor), None):
        raise OSError("the pipe could not be protected")
    attributes = _Attributes(ctypes.sizeof(_Attributes), descriptor, 0)
    both_ways, overlapped, only_one = 3, 0x40000000, 0x80000
    messages = 4 | 2
    kernel.CreateNamedPipeW.restype = ctypes.c_void_p
    handle = kernel.CreateNamedPipeW(
        PIPE + name, both_ways | overlapped | only_one, messages, 1, 65536, 65536, 0,
        ctypes.byref(attributes))
    if handle in (None, ctypes.c_void_p(-1).value):
        raise ctypes.WinError(ctypes.get_last_error())
    return handle


_ending = threading.Lock()


def hang_up(pipe) -> None:
    """Close our end. One thread may do that while another notices that the other end is
    gone, and Windows must be asked only once."""
    with _ending:
        try:
            pipe.close()
        except OSError:
            log.info("The pipe was closed already")


def visitor(handle: int) -> int:
    number = ctypes.c_uint32()
    ctypes.windll.kernel32.GetNamedPipeClientProcessId(
        ctypes.c_void_p(handle), ctypes.byref(number))
    return number.value


def program_of(process: int) -> str:
    kernel = ctypes.WinDLL("kernel32")
    kernel.OpenProcess.restype = ctypes.c_void_p
    handle = ctypes.c_void_p(kernel.OpenProcess(0x1000, False, process))
    if not handle:
        return ""
    try:
        buffer, size = ctypes.create_unicode_buffer(1024), ctypes.c_uint32(1024)
        done = kernel.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size))
        return buffer.value if done else ""
    finally:
        kernel.CloseHandle(handle)


def serve(name: str, expected: int = 0, stop: threading.Event | None = None) -> None:
    """Wait for the app, and work for it until it goes away.

    ``expected`` is the process that may use this helper; a service accepts any copy of the
    installed app. The app's program file is the same as ours.
    """
    if not system.WINDOWS:
        os.setuid(0)
        if pipe := unix.call_app(name, expected):
            unix.unset_dns()  # A crash may have left it.
            _work(pipe)
        return
    import _winapi
    from multiprocessing.connection import PipeConnection

    handle = _listen(name)
    waiting = _winapi.ConnectNamedPipe(handle, overlapped=True)
    until = time.monotonic() + NOBODY_SECONDS
    while _winapi.WaitForMultipleObjects([waiting.event], False, 250) != 0:
        if time.monotonic() > until or (stop and stop.is_set()):
            waiting.cancel()
            _winapi.CloseHandle(handle)
            return
    pipe = PipeConnection(handle)
    who = visitor(handle)
    if (expected and who != expected) or (
            system.FROZEN and program_of(who).lower() != system.own_program().lower()):
        log.warning("Helper: another program (%s) was turned away", program_of(who))
        hang_up(pipe)
        return
    _work(pipe, stop)


def _work(pipe, stop: threading.Event | None = None) -> None:
    writing = threading.Lock()

    def tell(message: dict) -> None:
        try:
            with writing:
                pipe.send_bytes(json.dumps(message).encode())
        except (OSError, ValueError):
            pass  # The app is gone, which the loop below notices.

    tasks = Tasks(tell)
    wireguard.clean_up()
    if stop:
        threading.Thread(target=lambda: (stop.wait(), hang_up(pipe)), daemon=True).start()
    try:
        while True:
            message = json.loads(pipe.recv_bytes(LONGEST))
            # Each on its own, so that "disconnect" never waits for "connect".
            threading.Thread(target=lambda m=message: tell(answer(tasks, m)), daemon=True).start()
    except (EOFError, OSError, ValueError):
        pass
    finally:
        tasks.close()
        hang_up(pipe)


# -- as a Windows service ---------------------------------------------------

class _Status(ctypes.Structure):
    _fields_ = [(name, ctypes.c_uint32) for name in (
        "kind", "state", "accepts", "code", "own_code", "step", "patience")]


def run_service() -> int:
    """Called by Windows. Works for one copy of the app, then ends."""
    from ctypes import wintypes

    api = ctypes.WinDLL("advapi32", use_last_error=True)
    api.RegisterServiceCtrlHandlerExW.restype = wintypes.HANDLE
    own_process, stopped, running = 0x10, 1, 4
    accept_stop_and_shutdown = 1 | 4
    stop = threading.Event()
    Handler = ctypes.WINFUNCTYPE(wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
                                 ctypes.c_void_p, ctypes.c_void_p)
    Main = ctypes.WINFUNCTYPE(None, wintypes.DWORD, ctypes.POINTER(wintypes.LPWSTR))

    @Handler
    def control(code, _kind, _data, _context):
        if code in (1, 5):  # Stop, or the computer shuts down.
            stop.set()
        return 0

    @Main
    def main(_count, _words):
        handle = wintypes.HANDLE(api.RegisterServiceCtrlHandlerExW(SERVICE, control, None))

        def say(state: int) -> None:
            api.SetServiceStatus(handle, ctypes.byref(_Status(
                own_process, state, accept_stop_and_shutdown if state == running else 0)))

        say(running)
        try:
            serve(SERVICE_PIPE, stop=stop)
        except Exception:
            log.exception("The helper failed")
        say(stopped)

    class Entry(ctypes.Structure):
        _fields_ = [("name", wintypes.LPWSTR), ("main", Main)]

    table = (Entry * 2)(Entry(SERVICE, main), Entry(None, Main()))
    return 0 if api.StartServiceCtrlDispatcherW(table) else 1


# People at this computer may start it and ask about it; only administrators may change it.
_SERVICE_RIGHTS = ("D:(A;;CCLCSWRPWPDTLOCRRC;;;SY)(A;;CCDCLCSWRPWPDTLOCRSDRCWDWO;;;BA)"
                   "(A;;CCLCSWRPLOCRRC;;;IU)")


def install_service() -> int:
    """For the installer, which has put the app where only administrators can change it."""
    run = splittunnel._sc
    run("stop", SERVICE)
    run("delete", SERVICE)
    done = run("create", SERVICE, "type=", "own", "start=", "demand",
               "binPath=", f'"{system.own_program()}" --service',
               "DisplayName=", "Immersion VPN helper")
    run("description", SERVICE, "Connects and disconnects the VPN for Immersion VPN, so that "
                                "the app itself needs no administrator rights.")
    run("sdset", SERVICE, _SERVICE_RIGHTS)
    return done.returncode


def remove_service() -> int:
    """For the uninstaller: everything that is outside the app's own folder."""
    if not system.WINDOWS:
        killswitch.remove()
        unix.unset_dns()
        return 0
    splittunnel._sc("stop", SERVICE)
    splittunnel._sc("delete", SERVICE)
    splittunnel.remove()
    killswitch.remove()
    return 0


def _set_up_logging() -> None:
    """In a folder of the system, because other places could be tampered with."""
    from logging.handlers import RotatingFileHandler

    try:
        folder = system.windows_folder() / "Temp" if system.WINDOWS else Path("/var/log")
        handler = RotatingFileHandler(
            folder / "ImmersionVPN-helper.log", maxBytes=500_000,
            backupCount=1, encoding="utf-8")
        logging.basicConfig(level=logging.INFO, handlers=[handler],
                            format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    except OSError:
        pass


def run(words: list[str]) -> int:
    """What the app was started to do instead of showing its window."""
    _set_up_logging()
    job = words[0]
    try:
        if job == "--service":
            code = run_service()
        elif job == "--install-service":
            code = install_service()
        elif job == "--remove-service":
            code = remove_service()
        elif job == "--install-driver":
            splittunnel.install()
            code = 0
        else:
            serve(words[1], expected=int(words[2]))
            code = 0
    except Exception:
        log.exception("%s failed", job)
        code = 1
    logging.shutdown()
    sys.stdout and sys.stdout.flush()
    os._exit(code)  # Threads that still wait for something must not keep it alive.


JOBS = ("--helper", "--service", "--install-service", "--remove-service", "--install-driver")
