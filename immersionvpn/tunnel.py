"""A small OpenVPN client that lives entirely inside this program.

It is used only for testing. It logs in to a server and carries a few web
requests through it without creating a network adapter or changing any route,
so it needs no administrator rights, never interrupts the user's internet, and
can test many servers at the same moment. Real connections use OpenVPN itself.

Supported: what VPN Gate servers use, which is a TLS control channel without
tls-auth, AES-CBC data packets with an HMAC, and IPv4. For other servers also a
login, tls-auth, tls-crypt and the newer ciphers. wireguard.py builds on this.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import ipaddress
import os
import random
import ssl
import struct
import tempfile
import time
import zlib
from collections import deque
from collections.abc import Callable
from functools import lru_cache

import certifi
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM, ChaCha20Poly1305

from .config import ServerConfig

_CONTROL, _ACK, _DATA_V1, _DATA_V2 = 4, 5, 6, 9
_CLIENT_RESET, _SERVER_RESET = 7, 8
_PING = bytes.fromhex("2a187bf3641eb4cb07ed2d0a981fc748")
_GOODBYE = bytes.fromhex("287f346bd4ef7a812d56b8d3afc5459c06")
_MSS = 1340
_WINDOW_SHIFT = 7
_WINDOW = 4 << 20
_CONNECT_SECONDS, _ANSWER_SECONDS = 3, 3
_KEY_SIZES = {"AES-128-CBC": 16, "AES-192-CBC": 24, "AES-256-CBC": 32,
              "AES-128-GCM": 16, "AES-192-GCM": 24, "AES-256-GCM": 32, "CHACHA20-POLY1305": 32}
_NO_PEER = 0xFFFFFF
_ABOUT_US = ("IV_VER=2.6.0\nIV_PROTO=2\nIV_NCP=2\n"
             "IV_CIPHERS=AES-256-GCM:AES-128-GCM:CHACHA20-POLY1305:AES-256-CBC:AES-128-CBC\n")


class TunnelError(Exception):
    """The server could not be used."""


class Refused(TunnelError):
    """The server answered but did not let us in."""


# -- key exchange -----------------------------------------------------------

def _p_hash(digest: str, secret: bytes, seed: bytes, length: int) -> bytes:
    output, block = b"", seed
    while len(output) < length:
        block = hmac.digest(secret, block, digest)
        output += hmac.digest(secret, block + seed, digest)
    return output[:length]


def prf(secret: bytes, label: bytes, seed: bytes, length: int) -> bytes:
    """The TLS 1.0 pseudo-random function, which OpenVPN derives its keys with."""
    half = (len(secret) + 1) // 2
    md5 = _p_hash("md5", secret[:half], label + seed, length)
    sha = _p_hash("sha1", secret[-half:], label + seed, length)
    return bytes(a ^ b for a, b in zip(md5, sha))


@lru_cache(maxsize=64)
def _vpn_tls(ca: str) -> ssl.SSLContext:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False  # OpenVPN checks the issuer, not the name.
    context.load_verify_locations(cadata=ca)
    return context


def _own_tls(config: ServerConfig) -> ssl.SSLContext:
    """Like the above, for a server that may want to see our certificate."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    try:
        context.load_verify_locations(cadata=config.ca)
        if config.cert:
            # Python reads certificates of our own only from a file.
            with tempfile.TemporaryDirectory() as folder:
                path = os.path.join(folder, "own.pem")
                with open(path, "w", encoding="ascii") as file:
                    file.write(f"{config.cert}\n{config.key}\n")
                context.load_cert_chain(path)
    except ssl.SSLError as error:
        raise TunnelError("This server's certificate cannot be read.") from error
    return context


def _text(value: str) -> bytes:
    data = value.encode() + b"\0"
    return struct.pack("!H", len(data)) + data


class Wrapping:
    """tls-auth and tls-crypt: a shared key that protects the control channel itself."""

    def __init__(self, config: ServerConfig, client: bool = True):
        raw = bytes.fromhex(config.static_key)
        halves = [(raw[at:at + 64], raw[at + 64:at + 128]) for at in (0, 128)]  # Cipher, HMAC.
        self.crypt = config.static_kind == "tls-crypt"
        self.digest = "sha256" if self.crypt else config.auth.lower()
        self.size = hashlib.new(self.digest).digest_size
        if self.crypt or config.key_direction:
            second = client if self.crypt else config.key_direction == "1"
            self._out, self._in = halves[second], halves[not second]
        else:
            self._out = self._in = halves[0]
        self._number = 0

    def _mac(self, key: bytes, data: bytes) -> bytes:
        return hmac.digest(key[:self.size], data, self.digest)

    @staticmethod
    def _cipher(key: bytes, tag: bytes, data: bytes) -> bytes:
        return Cipher(algorithms.AES(key[:32]), modes.CTR(tag[:16])).encryptor().update(data)

    def wrap(self, packet: bytes) -> bytes:
        self._number += 1
        stamp = struct.pack("!II", self._number, int(time.time()))
        head, body = packet[:9], packet[9:]
        if self.crypt:
            tag = self._mac(self._out[1], head + stamp + body)
            return head + stamp + tag + self._cipher(self._out[0], tag, body)
        return head + self._mac(self._out[1], stamp + head + body) + stamp + body

    def unwrap(self, packet: bytes) -> bytes:
        """The plain packet, or nothing if it is not genuine."""
        head, size = packet[:9], self.size
        if len(packet) < 18 + size:
            return b""
        if self.crypt:
            stamp, tag = packet[9:17], packet[17:17 + size]
            body = self._cipher(self._in[0], tag, packet[17 + size:])
            good = self._mac(self._in[1], head + stamp + body)
        else:
            tag, stamp, body = packet[9:9 + size], packet[9 + size:17 + size], packet[17 + size:]
            good = self._mac(self._in[1], stamp + head + body)
        return head + body if hmac.compare_digest(tag, good) else b""


@lru_cache(maxsize=1)
def _web_tls() -> ssl.SSLContext:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_verify_locations(certifi.where())
    return context


def warm_up() -> None:
    """Load the list of trusted certificates, which takes a moment."""
    _web_tls()


def _checksum(data: bytes) -> int:
    if len(data) % 2:
        data += b"\0"
    total = sum(struct.unpack(f"!{len(data) // 2}H", data))
    total = (total >> 16) + (total & 0xFFFF)
    total += total >> 16
    return ~total & 0xFFFF


# -- transports -------------------------------------------------------------

class _Udp(asyncio.DatagramProtocol):
    def __init__(self, tunnel: Tunnel):
        self.tunnel = tunnel

    def datagram_received(self, data, addr):
        self.tunnel._packets([data])

    def error_received(self, exc):
        self.tunnel._fail("The server is not reachable.")


class _Tcp(asyncio.Protocol):
    def __init__(self):
        self.tunnel: Tunnel | None = None
        self.buffer = bytearray()

    def attach(self, tunnel: Tunnel) -> None:
        self.tunnel = tunnel

    def data_received(self, data):
        buffer = self.buffer
        buffer += data
        if not self.tunnel:
            return
        packets, at = [], 0
        while len(buffer) - at >= 2:
            end = at + 2 + (buffer[at] << 8 | buffer[at + 1])
            if len(buffer) < end:
                break
            packets.append(bytes(buffer[at + 2:end]))
            at = end
        del buffer[:at]
        if packets:
            self.tunnel._packets(packets)

    def connection_lost(self, exc):
        if self.tunnel:
            self.tunnel._fail("The server closed the connection.")


def _hang_up(task: asyncio.Task) -> None:
    """Close a connection that was made after we stopped needing it."""
    if not task.cancelled() and not task.exception():
        task.result()[0].close()


# -- the tunnel -------------------------------------------------------------

class Tunnel:
    """``async with Tunnel(config) as tunnel`` gives a logged-in session.

    ``latency`` is the time, in milliseconds, for one round trip to the server.
    """

    def __init__(self, config: ServerConfig, *, on_answer: Callable[[float], None] | None = None):
        if config.cipher not in _KEY_SIZES:
            raise TunnelError("This server's encryption cannot be tested.")
        self.config = config
        self.latency: float | None = None
        self.address = ""
        self._on_answer = on_answer
        self._transport = None
        self._error: TunnelError | None = None
        self._wake = asyncio.Event()
        self._session = os.urandom(8)
        self._remote = b""
        self._next_id = 0
        self._unacked: dict[int, tuple[float, bytes]] = {}
        self._expected = 0
        self._early: dict[int, bytes] = {}
        self._incoming, self._outgoing = ssl.MemoryBIO(), ssl.MemoryBIO()
        context = _own_tls(config) if config.negotiate else _vpn_tls(config.ca)
        self._tls = context.wrap_bio(self._incoming, self._outgoing)
        self._wrapping = Wrapping(config) if config.static_key else None
        self._peer = _NO_PEER
        self._sealed = False  # Whether a newer cipher is used, which needs no HMAC.
        self._plain = b""
        self._data_id = 0
        self._keys = None
        self._flows: dict[tuple[int, int], _Flow] = {}
        self._dns: dict[str, str] = {}
        self._resolvers = ["8.8.8.8", "1.1.1.1"]
        self._timer: asyncio.Task | None = None
        self._sent_at = 0.0

    async def __aenter__(self) -> Tunnel:
        try:
            await self._open()
        except BaseException:
            self.close()
            raise
        return self

    async def __aexit__(self, *_) -> None:
        self.close()

    def close(self) -> None:
        if self._timer:
            self._timer.cancel()
        self._error = self._error or TunnelError("Closed.")
        if self._transport:
            if self._keys:
                self._send_data(_GOODBYE)  # So the server frees our place at once.
            self._transport.close()

    # .. opening ............................................................

    async def _open(self) -> None:
        try:
            async with asyncio.timeout(_CONNECT_SECONDS):
                await self._connect()
            if self.latency is not None and self._on_answer:
                # Some networks let the connection through, but then silence the VPN.
                self._on_answer(self.latency)
            self._timer = asyncio.create_task(self._tick())
            self._sent_at = time.perf_counter()
            self._send_control(_CLIENT_RESET, b"")
            async with asyncio.timeout(_ANSWER_SECONDS):
                await self._until(lambda: self._remote)
        except (OSError, TimeoutError) as error:
            raise TunnelError("The server did not answer.") from error
        if self._on_answer:
            self._on_answer(self.latency)

        while True:
            try:
                self._tls.do_handshake()
                break
            except ssl.SSLWantReadError:
                self._flush_tls()
                await self._more()
            except ssl.SSLError as error:
                raise TunnelError("The server's security certificate is not valid.") from error
        if self.config.name and self.config.name not in _names(self._tls.getpeercert()):
            raise TunnelError("The server's security certificate is not valid.")
        await self._exchange_keys()
        await self._log_in()

    async def _connect(self) -> None:
        loop = asyncio.get_running_loop()
        host, port = self.config.host, self.config.port
        if self.config.proto == "udp":
            self._transport, _ = await loop.create_datagram_endpoint(
                lambda: _Udp(self), remote_addr=(host, port))
            return

        async def dial(delay: float):
            await asyncio.sleep(delay)
            started = time.perf_counter()
            protocol = _Tcp()
            transport, _ = await loop.create_connection(lambda: protocol, host, port)
            return transport, protocol, (time.perf_counter() - started) * 1000

        # Windows waits three seconds before repeating a lost request. Asking a
        # second time after one finds working servers that would be missed.
        dials = {asyncio.create_task(dial(delay)) for delay in (0, 1)}
        winner, error = None, None
        try:
            while dials and not winner:
                done, dials = await asyncio.wait(dials, return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    if task.exception():
                        error = task.exception()
                    elif winner:
                        task.result()[0].close()
                    else:
                        winner = task.result()
        finally:
            for task in dials:
                task.cancel()
                task.add_done_callback(_hang_up)
        if not winner:
            raise error
        self._transport, protocol, self.latency = winner
        protocol.attach(self)

    async def _exchange_keys(self) -> None:
        config, cipher = self.config, self.config.cipher
        auth = config.auth if cipher.endswith("CBC") else "[null-digest]"
        secret, random1, random2 = os.urandom(48), os.urandom(32), os.urandom(32)
        bits = _KEY_SIZES[cipher] * 8
        proto = "TCPv4_CLIENT" if self.config.proto == "tcp" else "UDPv4"
        options = (f"V4,dev-type tun,link-mtu 1559,tun-mtu 1500,proto {proto},cipher {cipher},"
                   f"auth {auth},keysize {bits},key-method 2,tls-client").encode() + b"\0"
        self._tls.write(
            b"\0\0\0\0\2" + secret + random1 + random2
            + struct.pack("!H", len(options)) + options
            + (_text(config.username) + _text(config.password) + _text(_ABOUT_US)
               if config.negotiate else b"\0\0" * 3))  # VPN Gate wants none of these.
        self._flush_tls()
        await self._until(lambda: self._read_tls() and len(self._plain) >= 71 and
                          len(self._plain) >= 71 + int.from_bytes(self._plain[69:71], "big"))
        server1, server2 = self._plain[5:37], self._plain[37:69]
        self._plain = b""
        master = prf(secret, b"OpenVPN master secret", random1 + server1, 48)
        self._secrets = prf(master, b"OpenVPN key expansion",
                            random2 + server2 + self._session + self._remote, 256)
        if not config.negotiate:
            self._use_cipher(cipher)

    def _use_cipher(self, cipher: str) -> None:
        keys, size = self._secrets, _KEY_SIZES[cipher]
        self._sealed = not cipher.endswith("CBC")
        if self._sealed:
            kind = AESGCM if cipher.startswith("AES") else ChaCha20Poly1305
            self._keys = (kind(keys[:size]), keys[64:72], kind(keys[128:128 + size]), keys[192:200])
            return
        self._digest = self.config.auth.lower()
        self._tag = hashlib.new(self._digest).digest_size
        self._keys = (
            algorithms.AES(keys[:size]), keys[64:64 + self._tag],
            algorithms.AES(keys[128:128 + size]), keys[192:192 + self._tag],
        )

    async def _log_in(self) -> None:
        reply = ""
        while not reply:
            # Servers ignore this if it arrives before they have finished with
            # the keys, so it is not sent earlier, and it is soon repeated.
            self._tls.write(b"PUSH_REQUEST\0")
            self._flush_tls()
            try:
                async with asyncio.timeout(max(0.4, 3 * self.latency / 1000)):
                    await self._until(lambda: self._read_tls() and b"\0" in self._plain)
            except TimeoutError:
                continue  # The caller's time limit ends this.
            text, _, self._plain = self._plain.partition(b"\0")
            if text.startswith(b"AUTH_FAILED"):
                raise Refused("The server refused the connection.")
            if text.startswith(b"PUSH_REPLY"):
                reply = text.decode("ascii", "replace")
        cipher = self.config.cipher
        for option in reply.split(",")[1:]:
            words = option.split()
            if len(words) == 2 and words[0] == "cipher" and words[1].upper() in _KEY_SIZES:
                cipher = words[1].upper()
            elif len(words) == 2 and words[0] == "peer-id" and words[1].isdecimal():
                self._peer = int(words[1]) & _NO_PEER
            elif len(words) > 1 and words[0] == "ifconfig":
                self.address = _ipv4(words[1])
            elif len(words) > 2 and words[:2] == ["dhcp-option", "DNS"] and _ipv4(words[2]):
                self._resolvers.append(words[2])
        if not self.address:
            raise TunnelError("The server did not give us an address.")
        if self.config.negotiate:
            self._use_cipher(cipher)
        self._source = ipaddress.IPv4Address(self.address).packed

    # .. control channel ....................................................

    def _fail(self, message: str) -> None:
        self._error = self._error or TunnelError(message)
        self._wake.set()
        for flow in list(self._flows.values()):
            flow.event.set()

    async def _more(self) -> None:
        if self._error:
            raise self._error
        self._wake.clear()
        await self._wake.wait()
        if self._error:
            raise self._error

    async def _until(self, ready: Callable[[], object]) -> None:
        while not ready():
            await self._more()

    def _read_tls(self) -> bool:
        try:
            while data := self._tls.read(65536):
                self._plain += data
        except ssl.SSLWantReadError:
            pass
        except ssl.SSLError as error:
            raise TunnelError("The server ended the session.") from error
        return True

    def _flush_tls(self) -> None:
        data = self._outgoing.read()
        for at in range(0, len(data), 1200):
            self._send_control(_CONTROL, data[at:at + 1200])

    def _send(self, packet: bytes) -> None:
        if self._transport.is_closing():
            return
        if self.config.proto == "udp":
            self._transport.sendto(packet)
        else:
            self._transport.write(struct.pack("!H", len(packet)) + packet)

    def _send_control(self, opcode: int, payload: bytes) -> None:
        number = self._next_id
        self._next_id += 1
        packet = (bytes([opcode << 3]) + self._session + b"\0"
                  + struct.pack("!I", number) + payload)
        self._unacked[number] = (time.monotonic(), packet)
        self._send_wrapped(packet)

    def _send_wrapped(self, packet: bytes) -> None:
        self._send(self._wrapping.wrap(packet) if self._wrapping else packet)

    async def _tick(self) -> None:
        """Repeat lost packets, and keep the session open."""
        last_ping = time.monotonic()
        while True:
            await asyncio.sleep(0.25)
            now = time.monotonic()
            if self.config.proto == "udp":
                for number, (sent, packet) in list(self._unacked.items()):
                    if now - sent > 0.7:
                        self._unacked[number] = (now, packet)
                        if number == 0:
                            self._sent_at = time.perf_counter()
                        self._send_wrapped(packet)
            for flow in list(self._flows.values()):
                flow.tick(now)
            if self._keys and now - last_ping > 3:
                last_ping = now
                self._send_data(_PING)

    def _packets(self, packets: list[bytes]) -> None:
        acks: list[bytes] = []
        control = False
        for packet in packets:
            if len(packet) < 10:
                continue
            opcode = packet[0] >> 3
            if opcode == _DATA_V1:
                self._receive_data(packet, 1)
            elif opcode == _DATA_V2:
                self._receive_data(packet, 4)
            elif opcode in (_CONTROL, _ACK, _SERVER_RESET):
                if self._wrapping and not (packet := self._wrapping.unwrap(packet)):
                    continue
                self._receive_control(opcode, packet, acks)
                control = True
        for at in range(0, len(acks), 8):
            part = acks[at:at + 8]
            self._send_wrapped(bytes([_ACK << 3]) + self._session + bytes([len(part)])
                               + b"".join(part) + self._remote)
        for flow in list(self._flows.values()):
            flow.flush()
        if control:
            self._wake.set()

    def _receive_control(self, opcode: int, packet: bytes, acks: list[bytes]) -> None:
        session, count = packet[1:9], packet[9]
        at = 10
        for _ in range(count):
            self._unacked.pop(int.from_bytes(packet[at:at + 4], "big"), None)
            at += 4
        if count:
            at += 8
        if opcode == _SERVER_RESET and not self._remote:
            self._remote = session
            answer = (time.perf_counter() - self._sent_at) * 1000
            self.latency = min(answer, self.latency or answer)
        if opcode == _ACK or session != self._remote or len(packet) < at + 4:
            return
        acks.append(packet[at:at + 4])
        number = int.from_bytes(packet[at:at + 4], "big")
        if self._expected <= number < self._expected + 64:
            self._early[number] = packet[at + 4:]
        while self._expected in self._early:
            self._incoming.write(self._early.pop(self._expected))
            self._expected += 1

    # .. data channel .......................................................

    def _send_data(self, payload: bytes) -> None:
        key, secret, _, _ = self._keys
        self._data_id += 1
        if self._sealed:
            number = struct.pack("!I", self._data_id)
            head = (b"" if self._peer == _NO_PEER else
                    bytes([_DATA_V2 << 3]) + self._peer.to_bytes(3, "big"))
            sealed = key.encrypt(number + secret, payload, head + number)
            self._send((head or bytes([_DATA_V1 << 3])) + number + sealed[-16:] + sealed[:-16])
            return
        plain = struct.pack("!I", self._data_id) + payload
        padding = 16 - len(plain) % 16
        iv = os.urandom(16)
        encryptor = Cipher(key, modes.CBC(iv)).encryptor()
        body = iv + encryptor.update(plain + bytes([padding]) * padding)
        self._send(bytes([_DATA_V1 << 3]) + hmac.digest(secret, body, self._digest) + body)

    def _receive_data(self, packet: bytes, start: int) -> None:
        if not self._keys:
            return
        _, _, key, secret = self._keys
        if self._sealed:
            number, body = packet[start:start + 4], packet[start + 4:]
            try:
                self._arrived(key.decrypt(number + secret, body[16:] + body[:16],
                                          (packet[:4] if start == 4 else b"") + number))
            except (InvalidTag, ValueError):
                pass
            return
        tag, body = packet[start:start + self._tag], packet[start + self._tag:]
        if len(body) < 32 or len(body) % 16:
            return
        if not hmac.compare_digest(hmac.digest(secret, body, self._digest), tag):
            return
        plain = Cipher(key, modes.CBC(body[:16])).decryptor().update(body[16:])
        self._arrived(plain[4:-plain[-1]])

    def _arrived(self, ip: bytes) -> None:
        if len(ip) < 28 or ip[0] >> 4 != 4:
            return
        # Checksums are not checked: the HMAC covers the tunnel, and TLS covers
        # everything that matters beyond it.
        segment = ip[(ip[0] & 15) * 4:int.from_bytes(ip[2:4], "big")]
        if len(segment) >= 8:
            flow = self._flows.get((ip[9], int.from_bytes(segment[2:4], "big")))
            if flow:
                flow.receive(ip[12:16], segment)

    def _send_ip(self, kind: int, target: bytes, segment: bytes, checksum_at: int) -> None:
        pseudo = self._source + target + struct.pack("!BBH", 0, kind, len(segment))
        check = struct.pack("!H", _checksum(pseudo + segment))
        segment = segment[:checksum_at] + check + segment[checksum_at + 2:]
        header = struct.pack("!BBHHHBBH", 0x45, 0, 20 + len(segment),
                             random.getrandbits(16), 0x4000, 64, kind, 0) + self._source + target
        header = header[:10] + struct.pack("!H", _checksum(header)) + header[12:]
        self._send_data(header + segment)

    # .. what callers use ...................................................

    async def resolve(self, name: str) -> str:
        """Look a name up from the server's side, to reach the nearest site."""
        if name not in self._dns:
            lookup = _Lookup(self, name)
            try:
                self._dns[name] = await lookup.run()
            finally:
                lookup.close()
        return self._dns[name]

    async def open(self, host: str, port: int = 443) -> WebConnection:
        """Start an HTTPS connection to a website, through the server."""
        address = ipaddress.IPv4Address(await self.resolve(host)).packed
        stream = _Stream(self, address, port)
        try:
            await stream.connect()
            connection = WebConnection(stream, host)
            await connection.handshake()
        except BaseException:
            stream.close()
            raise
        return connection


def _names(certificate: dict | None) -> set[str]:
    subject = (certificate or {}).get("subject", ())
    return {value for part in subject for name, value in part if name == "commonName"}


def _ipv4(text: str) -> str:
    try:
        return str(ipaddress.IPv4Address(text))
    except ValueError:
        return ""


# -- just enough TCP/IP -----------------------------------------------------

class _Flow:
    def __init__(self, tunnel: Tunnel, kind: int):
        self.tunnel, self.kind = tunnel, kind
        self.port = random.randint(20000, 60000)
        while (kind, self.port) in tunnel._flows:
            self.port += 1
        self.event = asyncio.Event()
        tunnel._flows[kind, self.port] = self

    def flush(self) -> None:
        """Called after a batch of packets has been handled."""

    def tick(self, now: float) -> None:
        """Called a few times per second."""

    def receive(self, source: bytes, segment: bytes) -> None:
        raise NotImplementedError

    def close(self) -> None:
        self.tunnel._flows.pop((self.kind, self.port), None)

    async def changed(self) -> None:
        self.event.clear()
        if not self.tunnel._error:
            await self.event.wait()
        if self.tunnel._error:
            raise self.tunnel._error


class _Lookup(_Flow):
    """One DNS question, sent to several resolvers at once."""

    def __init__(self, tunnel: Tunnel, name: str):
        super().__init__(tunnel, 17)
        self.answer = ""
        self.asked = 0.0
        labels = b"".join(bytes([len(part)]) + part.encode() for part in name.split("."))
        self.question = os.urandom(2) + b"\1\0\0\1\0\0\0\0\0\0" + labels + b"\0\0\1\0\1"

    async def run(self) -> str:
        self.tick(time.monotonic())
        while not self.answer:
            await self.changed()
        return self.answer

    def tick(self, now: float) -> None:
        if not self.answer and now - self.asked > 1:
            self.asked = now
            header = struct.pack("!HHHH", self.port, 53, 8 + len(self.question), 0)
            for resolver in self.tunnel._resolvers[:3]:
                self.tunnel._send_ip(17, ipaddress.IPv4Address(resolver).packed,
                                     header + self.question, 6)

    def receive(self, source: bytes, segment: bytes) -> None:
        message = segment[8:]
        if message[:2] != self.question[:2] or len(message) < 12:
            return
        at = len(self.question)
        for _ in range(int.from_bytes(message[6:8], "big")):
            while at < len(message) and 0 < message[at] < 192:
                at += message[at] + 1
            at += 2 if at < len(message) and message[at] >= 192 else 1
            if len(message) < at + 10:
                return
            kind = int.from_bytes(message[at:at + 2], "big")
            size = int.from_bytes(message[at + 8:at + 10], "big")
            at += 10
            if kind == 1 and size == 4 and len(message) >= at + 4:
                address = ipaddress.IPv4Address(message[at:at + 4])
                if address.is_global:
                    self.answer = str(address)
                    self.event.set()
                    return
            at += size


class _Stream(_Flow):
    """One TCP connection: small uploads, and downloads of any size."""

    def __init__(self, tunnel: Tunnel, target: bytes, port: int):
        super().__init__(tunnel, 6)
        self.target, self.remote_port = target, port
        self.sequence = random.getrandbits(32)
        self.expected = 0
        self.open = self.ended = self.reset = self.ack_due = False
        self.chunks: deque[bytes] = deque()
        self.early: dict[int, tuple[bytes, int]] = {}
        self.gaps: list[tuple[int, int]] = []  # Ranges in "early", newest first.
        self.selective = False  # Whether the website understands such reports.
        self.pending: deque[list] = deque()  # [end, flags, sequence, data, sent, tries]

    async def connect(self) -> None:
        self._queue(2, b"")
        while not self.open:
            if self.reset:
                raise TunnelError("The website refused the connection.")
            await self.changed()

    def _queue(self, flags: int, data: bytes) -> None:
        start = self.sequence
        self.sequence = start + len(data) + (flags & 2 != 0) & 0xFFFFFFFF
        self.pending.append([self.sequence, flags, start, data, time.monotonic(), 0])
        self._segment(flags, start, data)

    def _segment(self, flags: int, sequence: int, data: bytes = b"") -> None:
        options, window = b"", _WINDOW >> _WINDOW_SHIFT
        if flags & 2:
            # Segment size, window scale, selective acknowledgement, and padding.
            options = struct.pack("!BBHBBBBBBBB", 2, 4, _MSS, 3, 3, _WINDOW_SHIFT, 1, 1, 1, 4, 2)
            window = 65535
        elif self.gaps and self.selective:
            # Say what did arrive after a gap, so only the missing part is repeated.
            blocks = self.gaps[:3]
            options = struct.pack("!BBBB", 1, 1, 5, 2 + 8 * len(blocks)) + b"".join(
                struct.pack("!II", *block) for block in blocks)
        self.tunnel._send_ip(6, self.target, struct.pack(
            "!HHIIBBHHH", self.port, self.remote_port, sequence, self.expected,
            (20 + len(options)) // 4 << 4, flags, window, 0, 0) + options + data, 16)

    def send(self, data: bytes) -> None:
        for at in range(0, len(data), _MSS):
            self._queue(0x18, data[at:at + _MSS])

    async def read(self) -> bytes:
        """The next data, or nothing at the end."""
        while not self.chunks:
            if self.ended or self.reset:
                return b""
            await self.changed()
        data = b"".join(self.chunks)
        self.chunks.clear()
        return data

    def tick(self, now: float) -> None:
        if self.pending:
            item = self.pending[0]
            if now - item[4] > min(4, 1 << item[5]):
                item[4], item[5] = now, item[5] + 1
                self._segment(item[1], item[2], item[3])

    def flush(self) -> None:
        if self.ack_due:
            self.ack_due = False
            self._segment(0x10, self.sequence)

    def receive(self, source: bytes, segment: bytes) -> None:
        if source != self.target or len(segment) < 20:
            return
        remote_port, _, sequence, ack, offset, flags = struct.unpack("!HHIIBB", segment[:14])
        if remote_port != self.remote_port:
            return
        if flags & 4:
            self.reset = True
            self.event.set()
            return
        if flags & 2:
            if flags & 16 and ack == self.sequence and not self.open:
                self.expected = sequence + 1 & 0xFFFFFFFF
                self.selective = _allows_selective(segment[20:(offset >> 4) * 4])
                self.open = True
                self.pending.clear()
                self.event.set()
            self.ack_due = self.open
            return
        if not self.open:
            return
        if flags & 16:
            while self.pending and (ack - self.pending[0][0] & 0xFFFFFFFF) < 1 << 31:
                self.pending.popleft()
        data = segment[(offset >> 4) * 4:]
        if not data and not flags & 1:
            return
        skip = self.expected - sequence & 0xFFFFFFFF
        if skip >= 1 << 31:  # Something before this is missing.
            if len(self.early) < 4096:
                self.early[sequence] = data, flags
                self._note_gap(sequence, sequence + len(data) & 0xFFFFFFFF)
            # Repeated acknowledgements tell the sender so.
            self._segment(0x10, self.sequence)
            return
        self.ack_due = True
        if not self._accept(data, flags, skip):
            return
        while self.early:
            found = self.expected if self.expected in self.early else next(
                (s for s in self.early if (self.expected - s & 0xFFFFFFFF) < 1 << 31), None)
            if found is None:
                break
            self._accept(*self.early.pop(found), self.expected - found & 0xFFFFFFFF)
        self.gaps = [gap for gap in self.gaps if 0 < gap[1] - self.expected & 0xFFFFFFFF < 1 << 31]
        self.event.set()

    def _note_gap(self, start: int, end: int) -> None:
        others = []
        for low, high in self.gaps:
            # Distances from "expected" compare correctly even when numbers wrap.
            if ((low - self.expected & 0xFFFFFFFF) <= (end - self.expected & 0xFFFFFFFF)
                    and (start - self.expected & 0xFFFFFFFF) <= (high - self.expected & 0xFFFFFFFF)):
                if low - self.expected & 0xFFFFFFFF < start - self.expected & 0xFFFFFFFF:
                    start = low
                if high - self.expected & 0xFFFFFFFF > end - self.expected & 0xFFFFFFFF:
                    end = high
            else:
                others.append((low, high))
        self.gaps = [(start, end), *others]

    def _accept(self, data: bytes, flags: int, skip: int) -> bool:
        if skip > len(data) or self.ended:
            return False
        if skip < len(data):
            self.chunks.append(data[skip:])
            self.expected = self.expected + len(data) - skip & 0xFFFFFFFF
        if flags & 1:
            self.ended = True
            self.expected = self.expected + 1 & 0xFFFFFFFF
        return True

    def close(self) -> None:
        if self.open and not self.reset and not self.tunnel._error:
            self._segment(0x14, self.sequence)
        super().close()


def _allows_selective(options: bytes) -> bool:
    at = 0
    while at < len(options) and options[at]:
        if options[at] == 4:
            return True
        at += 1 if options[at] == 1 else max(2, options[at + 1] if at + 1 < len(options) else 2)
    return False


# -- web pages --------------------------------------------------------------

class Response:
    def __init__(self, status: int, headers: dict[str, str], body: bytes):
        self.status, self.headers, self.body = status, headers, body

    @property
    def text(self) -> str:
        return self.body.decode("utf-8", "replace")


class WebConnection:
    """HTTPS over a tunnel. The website's certificate is fully checked."""

    def __init__(self, stream: _Stream, host: str):
        self._stream, self.host = stream, host
        self._in, self._out = ssl.MemoryBIO(), ssl.MemoryBIO()
        self._tls = _web_tls().wrap_bio(self._in, self._out, server_hostname=host)
        self.reusable = True

    def close(self) -> None:
        self._stream.close()

    async def _feed(self) -> bool:
        data = await self._stream.read()
        self._in.write(data)
        return bool(data)

    async def handshake(self) -> None:
        while True:
            try:
                self._tls.do_handshake()
                self._stream.send(self._out.read())
                return
            except ssl.SSLWantReadError:
                self._stream.send(self._out.read())
                if not await self._feed():
                    raise TunnelError("The website closed the connection.") from None
            except ssl.SSLError as error:
                # Someone on the way may be pretending to be the website.
                raise TunnelError("The website's identity could not be confirmed.") from error

    async def _read(self) -> bytes:
        """More of the answer, or nothing at the end."""
        while True:
            parts = []
            try:
                while data := self._tls.read(65536):
                    parts.append(data)
                if not parts:
                    return b""
            except ssl.SSLWantReadError:
                pass
            except ssl.SSLError as error:
                raise TunnelError("The website ended the connection.") from error
            if parts:
                return b"".join(parts)
            if not await self._feed():
                return b""

    async def get(
        self, path: str, headers: dict[str, str] | None = None,
        enough: Callable[[bytearray], object] | None = None, data: bytes | None = None,
    ) -> Response:
        """Fetch a page, or send ``data`` if there is any.

        Reading stops early once ``enough(body)`` is true.
        """
        lines = {"Host": self.host, "Accept": "*/*", "Accept-Encoding": "gzip", **(headers or {})}
        if data is not None:
            lines["Content-Length"] = str(len(data))
        self._tls.write((f"{'GET' if data is None else 'POST'} {path} HTTP/1.1\r\n" + "".join(
            f"{name}: {value}\r\n" for name, value in lines.items()) + "\r\n").encode() + (data or b""))
        self._stream.send(self._out.read())
        self.reusable = False  # Until the whole answer has been read.
        raw = bytearray()
        while (end := raw.find(b"\r\n\r\n")) < 0:
            more = await self._read()
            if not more or len(raw) > 200_000:
                raise TunnelError("The website sent no answer.")
            raw += more
        first, *others = raw[:end].decode("latin-1").split("\r\n")
        del raw[:end + 4]
        try:
            status = int(first.split()[1])
        except (IndexError, ValueError):
            raise TunnelError("The website's answer made no sense.") from None
        fields = {name.strip().lower(): value.strip()
                  for name, _, value in (line.partition(":") for line in others)}
        chunked = "chunked" in fields.get("transfer-encoding", "").lower()
        length = fields.get("content-length", "")
        left = int(length) if length.isdigit() and not chunked else None
        if status in (204, 304):
            left = 0
        unzip = zlib.decompressobj(31) if fields.get("content-encoding") == "gzip" else None
        body = bytearray()
        while True:
            done = False
            if chunked:
                piece, done = _take_chunks(raw)
            else:
                piece = bytes(raw if left is None else raw[:left])
                raw.clear()
                if left is not None:
                    left -= len(piece)
                    done = left <= 0
            if piece:
                try:
                    body += unzip.decompress(piece) if unzip else piece
                except zlib.error:
                    raise TunnelError("The website's answer was damaged.") from None
            if done:
                self.reusable = fields.get("connection", "").lower() != "close"
                break
            if (piece and enough and enough(body)) or len(body) > 20_000_000:
                break
            more = await self._read()
            if not more:
                if chunked or left:
                    raise TunnelError("The website's answer was cut short.")
                break
            raw += more
        return Response(status, fields, bytes(body))


def _take_chunks(raw: bytearray) -> tuple[bytes, bool]:
    """Remove the complete HTTP chunks from ``raw``; True after the last one."""
    pieces = []
    while (end := raw.find(b"\r\n")) >= 0:
        try:
            size = int(raw[:end].split(b";")[0], 16)
        except ValueError:
            raise TunnelError("The website's answer was damaged.") from None
        if len(raw) < end + size + 4:
            break
        pieces.append(bytes(raw[end + 2:end + 2 + size]))
        del raw[:end + size + 4]
        if size == 0:
            return b"".join(pieces), True
    return b"".join(pieces), False
