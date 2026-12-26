"""WireGuard: a small client for testing, and running the real program.

Like tunnel.py, the client lives inside this program and changes nothing on the
computer. It knows the one handshake that WireGuard has, as described at
https://www.wireguard.com/protocol/, and leaves the rest to Tunnel.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import ipaddress
import logging
import os
import shutil
import struct
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305

from . import system, unix
from .config import APPS_METRIC, ServerConfig
from .engine import _NO_WINDOW, CONNECTED, CONNECTING, DISCONNECTED, FAILED, LOST, RECONNECTING
from .i18n import N_
from .tunnel import _ANSWER_SECONDS, Tunnel, TunnelError, _Udp

log = logging.getLogger(__name__)

WEBSITE = "https://www.wireguard.com/install/"
TUNNEL = "ImmersionVPN"
NO_ANSWER = "The server did not respond."
NOT_STARTED = N_("WireGuard could not start the connection.")
_PLACE = Path("/run/immersionvpn-wireguard")  # Closed to everybody but root.
_FIRST, _SECOND, _DATA = b"\1\0\0\0", b"\2\0\0\0", b"\4\0\0\0"
_TAI = 0x400000000000000A


# -- testing ----------------------------------------------------------------

def _hash(data: bytes) -> bytes:
    return hashlib.blake2s(data).digest()


def _mac(key: bytes, data: bytes) -> bytes:
    return hashlib.blake2s(data, digest_size=16, key=key).digest()


def _derive(chain: bytes, data: bytes, count: int) -> list[bytes]:
    secret = hmac.digest(chain, data, "blake2s")
    found, last = [], b""
    for number in range(1, count + 1):
        last = hmac.digest(secret, last + bytes([number]), "blake2s")
        found.append(last)
    return found


class Handshake:
    """The mixing that both sides do, each from its own end."""

    def __init__(self, server: bytes):
        self.chain = _hash(b"Noise_IKpsk2_25519_ChaChaPoly_BLAKE2s")
        self.hash = _hash(self.chain + b"WireGuard v1 zx2c4 Jason@zx2c4.com")
        self.mix_hash(server)

    def mix_hash(self, data: bytes) -> None:
        self.hash = _hash(self.hash + data)

    def mix(self, data: bytes) -> None:
        self.chain, = _derive(self.chain, data, 1)

    def mix_key(self, data: bytes) -> bytes:
        self.chain, key = _derive(self.chain, data, 2)
        return key

    def mix_shared(self, shared: bytes) -> bytes:
        self.chain, middle, key = _derive(self.chain, shared, 3)
        self.mix_hash(middle)
        return key

    def seal(self, key: bytes, data: bytes) -> bytes:
        sealed = ChaCha20Poly1305(key).encrypt(bytes(12), data, self.hash)
        self.mix_hash(sealed)
        return sealed

    def unseal(self, key: bytes, sealed: bytes) -> bytes:
        data = ChaCha20Poly1305(key).decrypt(bytes(12), sealed, self.hash)
        self.mix_hash(sealed)
        return data


class WireGuardTunnel(Tunnel):
    """Offers the same as a Tunnel does."""

    def __init__(self, config: ServerConfig, *, on_answer: Callable[[float], None] | None = None):
        self.config = config
        self.latency = None
        self.address = next(
            str(ipaddress.ip_interface(a).ip) for a in config.addresses if "." in a)
        self._source = ipaddress.IPv4Address(self.address).packed
        self._on_answer = on_answer
        self._transport = self._timer = self._error = self._keys = None
        self._wake = asyncio.Event()
        self._unacked: dict = {}
        self._flows: dict = {}
        self._dns: dict[str, str] = {}
        self._resolvers = [a for a in config.dns if "." in a] or ["8.8.8.8", "1.1.1.1"]
        self._answer = b""
        self._counter = 0
        self._there = b""

    async def _open(self) -> None:
        try:
            async with asyncio.timeout(_ANSWER_SECONDS * 2):
                loop = asyncio.get_running_loop()
                self._transport, _ = await loop.create_datagram_endpoint(
                    lambda: _Udp(self), remote_addr=(self.config.host, self.config.port))
                while not self._keys:
                    # The server accepts each greeting only once, so a lost one is made anew.
                    try:
                        async with asyncio.timeout(1.5):
                            await self._shake_hands()
                    except TimeoutError:
                        continue
        except (OSError, TimeoutError) as error:
            raise TunnelError("The server did not answer.") from error
        if self._on_answer:
            self._on_answer(self.latency)
        self._send_data(b"")  # Lets the server start sending.
        self._timer = asyncio.create_task(self._tick())

    async def _shake_hands(self) -> None:
        own = X25519PrivateKey.from_private_bytes(base64.b64decode(self.config.key))
        server = base64.b64decode(self.config.ca)
        peer = X25519PublicKey.from_public_bytes(server)
        once = X25519PrivateKey.generate()
        public = once.public_key().public_bytes_raw()
        noise, index = Handshake(server), os.urandom(4)
        noise.mix(public)
        noise.mix_hash(public)
        who = noise.seal(noise.mix_key(once.exchange(peer)), own.public_key().public_bytes_raw())
        now = time.time_ns()
        stamp = struct.pack("!QI", _TAI + now // 10**9, now % 10**9)
        when = noise.seal(noise.mix_key(own.exchange(peer)), stamp)
        greeting = _FIRST + index + public + who + when
        greeting += _mac(_hash(b"mac1----" + server), greeting) + bytes(16)
        self._answer = b""
        started = time.perf_counter()
        self._transport.sendto(greeting)
        await self._until(lambda: self._answer[8:12] == index)
        answer = self._answer
        theirs = X25519PublicKey.from_public_bytes(answer[12:44])
        noise.mix(answer[12:44])
        noise.mix_hash(answer[12:44])
        noise.mix(once.exchange(theirs))
        noise.mix(own.exchange(theirs))
        key = noise.mix_shared(
            base64.b64decode(self.config.psk) if self.config.psk else bytes(32))
        try:
            noise.unseal(key, answer[44:60])
        except InvalidTag as error:
            raise TunnelError("The server is not the one in the profile.") from error
        self.latency = (time.perf_counter() - started) * 1000
        out, back = _derive(noise.chain, b"", 2)
        self._there = answer[4:8]
        self._keys = ChaCha20Poly1305(out), ChaCha20Poly1305(back)

    def _packets(self, packets: list[bytes]) -> None:
        for packet in packets:
            if packet[:4] == _SECOND and len(packet) == 92:
                self._answer = packet
                self._wake.set()
            elif packet[:4] == _DATA and len(packet) >= 32 and self._keys:
                try:
                    ip = self._keys[1].decrypt(bytes(4) + packet[8:16], packet[16:], None)
                except InvalidTag:
                    continue
                self._arrived(ip)
        for flow in list(self._flows.values()):
            flow.flush()

    def _send_data(self, payload: bytes) -> None:
        if self._transport.is_closing():
            return
        if payload and payload[0] >> 4 != 4:
            payload = b""  # OpenVPN's ping and goodbye. Empty packets do that job here.
        counter = struct.pack("<Q", self._counter)
        self._counter += 1
        payload += bytes(-len(payload) % 16)
        self._transport.sendto(
            _DATA + self._there + counter
            + self._keys[0].encrypt(bytes(4) + counter, payload, None))


# -- connecting -------------------------------------------------------------

def find_wireguard() -> str | None:
    """Path to WireGuard for Windows, or to its tool for Linux, or None if it is not installed."""
    if not system.WINDOWS:
        return None if system.MAC else unix.find("wg-quick")
    candidates = [system.override("WIREGUARD_BIN")]
    candidates += [os.path.join(folder, "WireGuard", "wireguard.exe")
                   for folder in system.program_folders()]
    return next((path for path in candidates if path and Path(path).is_file()), None)


def _run(*command: str) -> subprocess.CompletedProcess:
    return subprocess.run(command, capture_output=True, text=True, errors="replace",
                          timeout=30, creationflags=_NO_WINDOW)


def remove_tunnel(binary: str) -> None:
    """WireGuard runs as a service, which would outlive this program if it crashed."""
    if not system.WINDOWS:  # In Linux it is a part of the system, and outlives us as well.
        path = _PLACE / f"{TUNNEL}.conf"
        if path.exists():
            unix.run("wg-quick", "down", str(path))
        shutil.rmtree(_PLACE, ignore_errors=True)
        return
    _run(binary, "/uninstalltunnelservice", TUNNEL)


def clean_up() -> None:
    """End a connection that a crash left running. Needs administrator rights."""
    binary = find_wireguard()
    try:
        if binary and not system.WINDOWS:
            remove_tunnel(binary)
        elif binary and _run(system.windows_program("sc.exe"), "query",
                           f"WireGuardTunnel${TUNNEL}").returncode == 0:
            remove_tunnel(binary)
    except (OSError, subprocess.SubprocessError):
        log.exception("An old WireGuard connection could not be ended")


class WireGuardProcess:
    """One connection, with the same methods and reports as engine.VpnProcess."""

    POLL = 0.5
    SILENT = 200  # A live connection renews its keys every two minutes.

    def __init__(self, binary: str, config_text: str,
                 on_state: Callable[[str, str], None],
                 on_log: Callable[[str], None] = lambda line: None, timeout: float = 40,
                 on_traffic: Callable[[int, int], None] = lambda down, up: None):
        self._binary, self._config = binary, config_text
        self._on_state, self._on_log, self._timeout = on_state, on_log, timeout
        self._on_traffic = on_traffic
        self._stopping = threading.Event()
        self._thread = threading.Thread(target=self._run, name="wireguard", daemon=True)

    @property
    def started(self) -> bool:
        return self._thread.ident is not None

    def start(self) -> None:
        self._thread.start()

    def stop(self, wait: float = 0) -> bool:
        self._stopping.set()
        if wait:
            self._thread.join(wait)
        return not self._thread.is_alive()

    def _run(self) -> None:
        self._on_state(CONNECTING, "")
        reason, private = NOT_STARTED, None
        path = Path(TUNNEL + ".conf")
        try:
            remove_tunnel(self._binary)
            # It holds the key, and WireGuard runs it with full rights, so it is never kept
            # where other programs could read or change it.
            private = system.admin_only_folder() if system.WINDOWS else _PLACE
            private.mkdir(mode=0o700, exist_ok=True)
            path = private / f"{TUNNEL}.conf"  # The tunnel is named after the file.
            path.write_text(self._config, encoding="utf-8")
            done = _run(self._binary, "/installtunnelservice", str(path)) if system.WINDOWS \
                else unix.run("wg-quick", "up", str(path))
            if done.returncode:
                self._on_log(f"wireguard: {done.stderr.strip() or done.returncode}")
            else:
                if sys.platform == "win32":  # Never by itself when the computer starts.
                    _run(system.windows_program("sc.exe"), "config", f"WireGuardTunnel${TUNNEL}", "start=", "demand")
                reason = self._watch(path)
        except (OSError, subprocess.SubprocessError) as error:
            log.warning("WireGuard: %s", error)
        finally:
            try:
                if private and system.WINDOWS:
                    shutil.rmtree(private, ignore_errors=True)
                remove_tunnel(self._binary)
            except (OSError, subprocess.SubprocessError):
                log.exception("WireGuard could not be stopped")
        if self._stopping.is_set():
            self._on_state(DISCONNECTED, "")
        else:
            self._on_state(FAILED, reason)

    def _watch(self, path: Path) -> str:
        """Report on the running connection. Returns why it ended."""
        state, began = CONNECTING, time.monotonic()
        while not self._stopping.wait(self.POLL):
            seen = self._last_handshake()
            if not seen:
                if state != CONNECTING:
                    return LOST  # The service has ended.
                if time.monotonic() - began > self._timeout:
                    return NO_ANSWER
                continue
            if system.WINDOWS:  # Elsewhere it is needed to end the connection.
                path.unlink(missing_ok=True)  # It holds the key, and is no longer needed.
            self._count()
            now = CONNECTED if time.time() - seen < self.SILENT else RECONNECTING
            if now != state:
                if state == CONNECTING and "Table = off" in self._config:
                    # Only chosen apps use the VPN: a way for them that nothing else prefers.
                    _run(system.windows_program("netsh.exe"), "interface", "ipv4", "add", "route",
                         "0.0.0.0/0", TUNNEL, f"metric={APPS_METRIC}", "store=active")
                state = now
                self._on_log(f"wireguard: {state}")
                self._on_state(state, "")
        return ""

    def _show(self, what: str) -> subprocess.CompletedProcess:
        if not system.WINDOWS:
            return unix.run("wg", "show", TUNNEL, what)
        return _run(str(Path(self._binary).with_name("wg.exe")), "show", TUNNEL, what)

    def _count(self) -> None:
        words = self._show("transfer").stdout.split()
        if len(words) == 3 and words[1].isdigit() and words[2].isdigit():
            self._on_traffic(int(words[1]), int(words[2]))

    def _last_handshake(self) -> int:
        """When the server last answered, or 0."""
        done = self._show("latest-handshakes")
        words = done.stdout.split()
        return int(words[-1]) if not done.returncode and words and words[-1].isdigit() else 0
