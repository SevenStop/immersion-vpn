"""A VPN server, and an internet behind it, in one small class.

It speaks real TLS and real encrypted packets, so it checks the client's whole
path. ``lose`` decides which packets to the client disappear.
"""
import asyncio
import datetime
import hmac
import os
import re
import ssl
import struct

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers import Cipher, modes
from cryptography.hazmat.primitives.ciphers.algorithms import AES
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from immersionvpn.tunnel import _checksum, prf

SITE = bytes([93, 184, 216, 34])


class Authority:
    """Signs certificates, and writes them where the ssl module can load them."""

    def __init__(self, folder):
        self.folder = folder
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Test authority")])
        self.certificate = self._sign(self.name, self.key.public_key(), authority=True)
        self.pem = self.certificate.public_bytes(serialization.Encoding.PEM).decode()

    def _sign(self, name, public_key, authority=False, host=None):
        now = datetime.datetime.now(datetime.timezone.utc)
        builder = (
            x509.CertificateBuilder().subject_name(name).issuer_name(self.name)
            .public_key(public_key).serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=1))
            .add_extension(x509.BasicConstraints(ca=authority, path_length=None), critical=True))
        if host:
            builder = builder.add_extension(
                x509.SubjectAlternativeName([x509.DNSName(host)]), critical=False
            ).add_extension(
                x509.KeyUsage(True, False, False, False, False, False, False, False, False),
                critical=True
            ).add_extension(
                x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        return builder.sign(self.key, hashes.SHA256())

    def server_context(self, host):
        key = ec.generate_private_key(ec.SECP256R1())
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, host)])
        certificate = self._sign(name, key.public_key(), host=host)
        path = self.folder / f"{host}.pem"
        path.write_bytes(
            certificate.public_bytes(serialization.Encoding.PEM)
            + key.private_bytes(serialization.Encoding.PEM,
                                serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption()))
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(path)
        return context


class _Site:
    """The far end of one TCP connection: an HTTPS server."""

    def __init__(self, session, port, sequence):
        self.session, self.port = session, port
        self.expected = sequence + 1 & 0xFFFFFFFF
        self.start = self.acked = self.next = 0xFFFFFF00  # Soon passes the 32-bit limit.
        self.sent = bytearray()
        self.finished = False
        self.repeats = 0
        self.in_, self.out = ssl.MemoryBIO(), ssl.MemoryBIO()
        self.tls = session.server.web.wrap_bio(self.in_, self.out, server_side=True)
        self.ready = False
        self.request = b""
        self.moved = 0
        asyncio.get_running_loop().call_later(0.3, self.check)

    def check(self):
        """Send the oldest part again if nothing has moved for a while."""
        if self.sent and self.moved == self.acked:
            self.resend()
        self.moved = self.acked
        if not self.session.closed:
            asyncio.get_running_loop().call_later(0.3, self.check)

    def segment(self, flags, sequence, data=b"", options=b""):
        header = struct.pack(
            "!HHIIBBHHH", 443, self.port, sequence & 0xFFFFFFFF, self.expected,
            (20 + len(options)) // 4 << 4, flags, 65535, 0, 0)
        self.session.send_ip(6, header + options + data)

    def receive(self, sequence, ack, flags, data):
        if flags & 2:
            self.segment(0x12, self.start, options=b"\2\4\5\x3c\1\1\4\2")
            self.next = self.start + 1
            self.acked = self.next & 0xFFFFFFFF
            return
        moved = ack - self.acked & 0xFFFFFFFF
        if 0 < moved < 1 << 31:
            self.acked, self.repeats = ack, 0
        elif not data and ack == self.acked:
            self.repeats += 1
            if self.repeats % 3 == 0:
                self.resend()
        if not data or sequence != self.expected:
            return
        self.expected = self.expected + len(data) & 0xFFFFFFFF
        self.in_.write(data)
        self.work()
        if not self.out.pending:
            self.segment(0x10, self.next)
        self.push()

    def work(self):
        if not self.ready:
            try:
                self.tls.do_handshake()
                self.ready = True
            except ssl.SSLWantReadError:
                return
        try:
            self.request += self.tls.read(65536)
        except ssl.SSLWantReadError:
            return
        while b"\r\n\r\n" in self.request:
            head, _, rest = self.request.partition(b"\r\n\r\n")
            size = re.search(rb"Content-Length: (\d+)", head)
            size = int(size[1]) if size else 0
            if len(rest) < size:
                return
            self.request = rest[size:]
            self.tls.write(self.session.server.answer(head.decode(), bytes(rest[:size])))

    def push(self):
        data = self.out.read()
        base = len(self.sent)
        self.sent += data
        for at in range(base, len(self.sent), 1300):
            self.segment(0x18, self.start + 1 + at, bytes(self.sent[at:at + 1300]))
        self.next = self.start + 1 + len(self.sent)

    def resend(self):
        at = (self.acked - self.start - 1) & 0xFFFFFFFF
        if at < len(self.sent):
            self.segment(0x18, self.start + 1 + at, bytes(self.sent[at:at + 1300]))


class _Session:
    def __init__(self, server, send):
        self.server, self._send = server, send
        self.id, self.client = os.urandom(8), b""
        self.number = self.expected = self.data_id = 0
        self.early = {}
        self.in_, self.out = ssl.MemoryBIO(), ssl.MemoryBIO()
        self.tls = server.vpn.wrap_bio(self.in_, self.out, server_side=True)
        self.ready, self.plain, self.keys = False, b"", None
        self.sites, self.closed = {}, False

    def control(self, opcode, payload, ack=None):
        acks = b"\0" if ack is None else b"\1" + struct.pack("!I", ack) + self.client
        self._send(bytes([opcode << 3]) + self.id + acks + struct.pack("!I", self.number) + payload)
        self.number += 1

    def packet(self, packet):
        opcode = packet[0] >> 3
        if opcode == 7:
            if not self.client:
                self.client, self.expected = packet[1:9], 1
                self.control(8, b"", ack=0)
        elif opcode == 4:
            # Real clients attach acknowledgements, and their own number follows.
            at = 10 + (packet[9] * 4 + 8 if packet[9] else 0)
            number = struct.unpack("!I", packet[at:at + 4])[0]
            self._send(bytes([5 << 3]) + self.id + b"\1" + packet[at:at + 4] + self.client)
            if number >= self.expected:
                self.early[number] = packet[at + 4:]
            while self.expected in self.early:
                self.in_.write(self.early.pop(self.expected))
                self.expected += 1
            self.work()
        elif opcode == 6:
            self.data(packet)

    def work(self):
        if not self.ready:
            try:
                self.tls.do_handshake()
                self.ready = True
            except ssl.SSLWantReadError:
                self.flush()
                return
        try:
            self.plain += self.tls.read(65536)
        except ssl.SSLWantReadError:
            pass
        if not self.keys and len(self.plain) >= 5 + 48 + 64 + 2:
            at = 5 + 112
            for _ in range(4):  # Options, user name, password, details.
                at += 2 + int.from_bytes(self.plain[at:at + 2], "big")
            secret, random1, random2 = (
                self.plain[5:53], self.plain[53:85], self.plain[85:117])
            self.plain = self.plain[at:]
            mine1, mine2 = os.urandom(32), os.urandom(32)
            master = prf(secret, b"OpenVPN master secret", random1 + mine1, 48)
            self.keys = prf(master, b"OpenVPN key expansion",
                            random2 + mine2 + self.client + self.id, 256)
            self.tls.write(b"\0\0\0\0\2" + mine1 + mine2 + b"\0\3V4\0")
        if b"PUSH_REQUEST\0" in self.plain:
            self.plain = b""
            self.server.logins += 1
            if self.server.full_for:
                self.server.full_for -= 1
                self.tls.write(b"AUTH_FAILED\0")
            else:
                self.tls.write(b"PUSH_REPLY,ping 3,ifconfig 10.0.0.2 10.0.0.1,"
                               b"dhcp-option DNS 10.0.0.1\0")
        self.flush()

    def flush(self):
        data = self.out.read()
        for at in range(0, len(data), 1000):
            self.control(4, data[at:at + 1000])

    def data(self, packet):
        tag, body = packet[1:21], packet[21:]
        if not hmac.compare_digest(hmac.digest(self.keys[64:84], body, "sha1"), tag):
            self.server.forged += 1
            return
        plain = Cipher(AES(self.keys[:16]), modes.CBC(body[:16])).decryptor().update(body[16:])
        ip = plain[4:-plain[-1]]
        if ip[0] != 0x45 or not self.server.traffic:
            return
        assert _checksum(ip[:20]) == 0
        segment = ip[20:]
        assert _checksum(ip[12:20] + struct.pack("!BBH", 0, ip[9], len(segment)) + segment) == 0
        port = int.from_bytes(segment[:2], "big")
        self.target = ip[16:20]
        if ip[9] == 17:
            question = segment[8:]
            answer = (question[:2] + b"\x81\x80\0\1\0\1\0\0\0\0" + question[12:]
                      + b"\xc0\x0c\0\1\0\1\0\0\0\x3c\0\4" + SITE)
            self.send_ip(17, struct.pack("!HHHH", 53, port, 8 + len(answer), 0) + answer)
        elif ip[9] == 6:
            sequence, ack = struct.unpack("!II", segment[4:12])
            if segment[13] & 2 and port not in self.sites:
                self.sites[port] = _Site(self, port, sequence)
            if port in self.sites:
                self.sites[port].receive(
                    sequence, ack, segment[13], segment[(segment[12] >> 4) * 4:])

    def send_ip(self, kind, segment):
        self.server.sent += 1
        if self.server.lose(self.server.sent):
            return
        header = struct.pack("!BBHHHBBH", 0x45, 0, 20 + len(segment), 0, 0, 64, kind, 0)
        ip = header + (self.target if kind == 17 else SITE) + bytes([10, 0, 0, 2]) + segment
        self.data_id += 1
        plain = struct.pack("!I", self.data_id) + ip
        pad = 16 - len(plain) % 16
        iv = os.urandom(16)
        body = iv + Cipher(AES(self.keys[128:144]), modes.CBC(iv)).encryptor().update(
            plain + bytes([pad]) * pad)
        packet = bytes([6 << 3]) + hmac.digest(self.keys[192:212], body, "sha1") + body
        if self.server.shuffle and self.server.sent % 5 == 0:
            asyncio.get_running_loop().call_later(0.01, self._send, packet)
        else:
            self._send(packet)


class FakeVpn:
    def __init__(self, authority, pages, host="site.test"):
        self.vpn = authority.server_context("vpn.test")
        self.web = authority.server_context(host)
        self.pages = pages  # path -> (status, headers, body)
        self.lose = lambda number: False
        self.shuffle = False
        self.traffic = True
        self.full_for = self.logins = self.sent = self.forged = 0
        self.requests, self.sent_to = [], {}

    def answer(self, head, body):
        method, path = head.split()[:2]
        if method == "POST":
            self.sent_to[path] = body
        self.requests.append(path)
        status, headers, body = self.pages.get(path, (404, {}, b"missing"))
        lines = {"Content-Length": str(len(body)), **headers}
        if "Transfer-Encoding" in lines:
            del lines["Content-Length"]
        return (f"HTTP/1.1 {status} X\r\n" + "".join(
            f"{k}: {v}\r\n" for k, v in lines.items()) + "\r\n").encode() + body

    async def start_tcp(self):
        async def serve(reader, writer):
            session = _Session(self, lambda p: writer.write(struct.pack("!H", len(p)) + p))
            try:
                while True:
                    size = int.from_bytes(await reader.readexactly(2), "big")
                    session.packet(await reader.readexactly(size))
            except (asyncio.IncompleteReadError, ConnectionError):
                session.closed = True
                writer.close()

        self.listener = await asyncio.start_server(serve, "127.0.0.1", 0)
        return self.listener.sockets[0].getsockname()[1]

    async def start_udp(self, lose_first=0):
        server, sessions = self, {}

        class Protocol(asyncio.DatagramProtocol):
            def connection_made(self, transport):
                self.transport, self.lost = transport, 0

            def datagram_received(self, data, address):
                if self.lost < lose_first:
                    self.lost += 1
                    return
                if address not in sessions:
                    sessions[address] = _Session(
                        server, lambda p: self.transport.sendto(p, address))
                sessions[address].packet(data)

        self.listener, _ = await asyncio.get_running_loop().create_datagram_endpoint(
            Protocol, local_addr=("127.0.0.1", 0))
        return self.listener.get_extra_info("sockname")[1]
