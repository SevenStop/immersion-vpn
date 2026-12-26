"""Servers from elsewhere, profiles of the user's own, and logging in to them."""
import asyncio
import base64
import dataclasses
import json
import time

import pytest
from conftest import HEADER, PEM, feed, profile, row
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305

from immersionvpn import config, sources, storage, system, tunnel, web, wireguard
from immersionvpn.config import ConfigError, build_config, parse_config, parse_wireguard
from immersionvpn.engine import CONNECTED, CONNECTING, DISCONNECTED, FAILED, LOST
from immersionvpn.servers import FeedError
from immersionvpn.storage import Profile, Storage

STATIC = "-----BEGIN OpenVPN Static key V1-----\n" + "\n".join(
    f"{n:02x}" * 16 for n in range(16)) + "\n-----END OpenVPN Static key V1-----"
CA = f"<ca>\n{PEM.format('CERTIFICATE')}\n</ca>\n"


def key(number):
    return base64.b64encode(bytes([number]) * 32).decode()


WG = (f"[Interface]\nPrivateKey = {key(1)}\nAddress = 10.2.0.2/32, fd00::2/128\n"
      "DNS = 10.2.0.1, lan\nPostUp = format c:\n[Peer]\n# Japan\n"
      f"PublicKey = {key(2)}\nAllowedIPs = 0.0.0.0/0, ::/0\nEndpoint = 198.51.100.7:51820\n")


# -- reading profiles -------------------------------------------------------

def test_personal_profile_keeps_what_it_needs_and_nothing_else():
    text = ("client\nremote jp.example.net 1194 udp4\nremote jp.example.net 443 tcp-client\n"
            "auth-user-pass\ndata-ciphers AES-256-GCM:AES-128-CBC\ncipher AES-256-CBC\nauth SHA512\n"
            "verify-x509-name node-1.example.net name\nup evil.bat\nscript-security 3\n"
            f"plugin x.dll\nkey-direction 1\n{CA}<tls-auth>\n{STATIC}\n</tls-auth>\n")
    found = parse_config(text, personal=True)
    assert (found.host, found.port, found.proto) == ("jp.example.net", 1194, "udp")
    assert (found.cipher, found.auth, found.name) == ("AES-256-GCM", "SHA512", "node-1.example.net")
    assert found.needs_login and not found.username and not found.cert
    made = build_config(config.with_login(found, "me", "s3cret & <more>"))
    assert "<auth-user-pass>\nme\ns3cret & <more>\n</auth-user-pass>" in made
    assert "verify-x509-name node-1.example.net name" in made
    assert "key-direction 1\n<tls-auth>" in made and "0f0f0f0f" in made
    assert not any(word in made for word in ("evil", "plugin", "script-security 3", "<cert>"))
    assert parse_config(made, personal=True) == dataclasses.replace(
        found, username="me", password="s3cret & <more>")


@pytest.mark.parametrize("extra", [
    "", "auth-user-pass\ncert own.crt\nkey own.key", "auth-user-pass\ntls-crypt ta.key",
    "auth-user-pass\ncomp-lzo adaptive", "auth-user-pass\ncompress lz4", "auth-user-pass\nsecret x",
    "auth-user-pass\nverify-x509-name C=US,CN=x",
    "auth-user-pass\n<tls-crypt-v2>\nx\n</tls-crypt-v2>\ntls-crypt-v2 x",
    "<auth-user-pass>\n</auth-user-pass>\nplugin x.dll\n</auth-user-pass>",
])
def test_profiles_we_cannot_use_are_refused(extra):
    with pytest.raises(ConfigError):
        parse_config(f"remote a.example 443\n{CA}{extra}\n", personal=True)


@pytest.mark.parametrize("name, password", [
    ("me\nplugin x.dll", "x"), ("</auth-user-pass>", "plugin x.dll"), ("me", " </auth-user-pass>"),
    ("me", "a\rb"), ("", "x"), ("me", ""), ("m" * 300, "x"),
])
def test_a_login_cannot_add_options(name, password):
    found = parse_config(f"remote a.example 443\nauth-user-pass\n{CA}", personal=True)
    with pytest.raises(ConfigError):
        config.with_login(found, name, password)


def test_wireguard_profile():
    found = parse_wireguard(WG)
    assert (found.host, found.port, found.proto) == ("198.51.100.7", 51820, "wireguard")
    assert found.addresses == ("10.2.0.2/32", "fd00::2/128") and found.dns == ("10.2.0.1",)
    made = config.build_wireguard(found)
    assert "PostUp" not in made and "AllowedIPs = 0.0.0.0/0, ::/0" in made
    assert parse_wireguard(made) == found
    assert "0.0.0.0/1" in config.build_wireguard(found, leak_protection=False)
    assert "DNS = 9.9.9.9" in config.build_wireguard(found, dns=("9.9.9.9",))


@pytest.mark.parametrize("old, new", [
    (key(2), "short"), ("0.0.0.0/0, ::/0", "10.0.0.0/8"), (":51820", ""), ("10.2.0.2/32, ", ""),
    ("198.51.100.7", "bad host"), ("[Peer]", "[Peer]\n[Peer]"), ("10.2.0.2/32", "nonsense"),
])
def test_bad_wireguard_profiles(old, new):
    with pytest.raises(ConfigError):
        parse_wireguard(WG.replace(old, new))


# -- protecting the control channel ------------------------------------------

@pytest.mark.parametrize("kind, direction", [
    ("tls-crypt", ""), ("tls-auth", ""), ("tls-auth", "1"), ("tls-auth", "0")])
def test_wrapped_packets(kind, direction):
    base = parse_config(f"remote a.example 443\nauth SHA512\nauth-user-pass\n{CA}"
                        f"<{kind}>\n{STATIC}\n</{kind}>\n", personal=True)
    ours = tunnel.Wrapping(dataclasses.replace(base, key_direction=direction))
    other = {"": "", "0": "1", "1": "0"}[direction]
    theirs = tunnel.Wrapping(dataclasses.replace(base, key_direction=other), client=False)
    packet = bytes([0x38]) + b"session!" + b"\0\0\0\0\0" + b"hello" * 9
    for sender, reader in ((ours, theirs), (theirs, ours)):
        sent = sender.wrap(packet)
        assert reader.unwrap(sent) == packet
        assert (b"hello" in sent) == (kind == "tls-auth")
        for place in (0, 5, 12, 40, len(sent) - 1):
            forged = bytearray(sent)
            forged[place] ^= 1
            assert reader.unwrap(bytes(forged)) == b""
        assert reader.unwrap(sent[:30]) == b""


# -- WireGuard's handshake --------------------------------------------------

class FakeWireGuard(asyncio.DatagramProtocol):
    """The server's side, which also echoes whatever arrives."""

    def __init__(self, private, shared=bytes(32), lose=0):
        self.private, self.shared, self.lose = private, shared, lose
        self.public = private.public_key().public_bytes_raw()
        self.got, self.greetings = [], 0

    def connection_made(self, transport):
        self.transport = transport

    def datagram_received(self, data, address):
        if data[0] == 1:
            self.greetings += 1
            if self.greetings > self.lose:
                self.transport.sendto(self.welcome(data), address)
        elif data[0] == 4:
            self.got.append(self.receive.decrypt(bytes(4) + data[8:16], data[16:], None))

    def welcome(self, data):
        assert len(data) == 148 and data[116:132] == wireguard._mac(
            wireguard._hash(b"mac1----" + self.public), data[:116])
        theirs = X25519PublicKey.from_public_bytes(data[8:40])
        noise = wireguard.Handshake(self.public)
        noise.mix(data[8:40])
        noise.mix_hash(data[8:40])
        who = X25519PublicKey.from_public_bytes(
            noise.unseal(noise.mix_key(self.private.exchange(theirs)), data[40:88]))
        noise.unseal(noise.mix_key(self.private.exchange(who)), data[88:116])
        once = X25519PrivateKey.generate()
        public = once.public_key().public_bytes_raw()
        noise.mix(public)
        noise.mix_hash(public)
        noise.mix(once.exchange(theirs))
        noise.mix(once.exchange(who))
        sealed = noise.seal(noise.mix_shared(self.shared), b"")
        receive, _ = wireguard._derive(noise.chain, b"", 2)
        self.receive = ChaCha20Poly1305(receive)
        return b"\2\0\0\0" + b"\7\7\7\7" + data[4:8] + public + sealed + bytes(32)


def greet(server, **changes):
    async def go():
        transport, _ = await asyncio.get_running_loop().create_datagram_endpoint(
            lambda: server, local_addr=("127.0.0.1", 0))
        port = transport.get_extra_info("sockname")[1]
        found = dataclasses.replace(
            parse_wireguard(WG), host="127.0.0.1", port=port,
            ca=base64.b64encode(server.public).decode(), **changes)
        try:
            async with wireguard.WireGuardTunnel(found) as open_tunnel:
                await asyncio.sleep(0.05)
                return open_tunnel.latency
        finally:
            transport.close()
    with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner:
        return runner.run(go())


def test_wireguard_greets_and_repeats_a_lost_greeting():
    server = FakeWireGuard(X25519PrivateKey.generate(), bytes([9]) * 32, lose=1)
    assert greet(server, psk=key(9)) < 1000
    assert server.greetings == 2 and server.got[0] == b""


def test_wireguard_notices_an_impostor():
    server = FakeWireGuard(X25519PrivateKey.generate(), bytes([8]) * 32)
    with pytest.raises(tunnel.TunnelError):
        greet(server, psk=key(9))


# -- running WireGuard -------------------------------------------------------

def test_wireguard_process(tmp_path, monkeypatch):
    """With the program replaced by one that only notes what it was asked."""
    asked, seen, answers, texts = [], [], [0, 1, 1], []
    monkeypatch.setattr(wireguard.system, "WINDOWS", True)
    monkeypatch.setattr(wireguard.system, "windows_program", lambda name: name)

    def run(*command):
        asked.append(command[1] if "sc" not in command[0] else "service")
        if command[1] == "/installtunnelservice":
            texts.append(open(command[2], encoding="utf-8").read())
        last = ""
        if command[1] == "show" and answers:
            last = f"key\t{int(time.time()) if answers.pop(0) else 0}\n"
        return wireguard.subprocess.CompletedProcess(command, 0, last, "")

    private = tmp_path / "private"

    def admin_only():
        private.mkdir()
        return private

    monkeypatch.setattr(wireguard, "_run", run)
    monkeypatch.setattr(wireguard.system, "admin_only_folder", admin_only)
    monkeypatch.setattr(wireguard.WireGuardProcess, "POLL", 0.01)
    process = wireguard.WireGuardProcess("wireguard.exe", "secret",
                                         lambda state, text: seen.append((state, text)))
    process.start()
    process._thread.join(5)
    assert seen == [(CONNECTING, ""), (CONNECTED, ""), (FAILED, LOST)]
    assert texts == ["secret"] and asked[0] == asked[-1] == "/uninstalltunnelservice"
    assert list(tmp_path.iterdir()) == []  # No key is left.

    answers[:], seen[:] = [1] * 1000, []
    process = wireguard.WireGuardProcess("wireguard.exe", "x",
                                         lambda state, text: seen.append(state))
    process.start()
    while CONNECTED not in seen:
        time.sleep(0.01)
    assert process.stop(wait=5) and seen[-1] == DISCONNECTED

    monkeypatch.setattr(wireguard, "find_wireguard", lambda: "wireguard.exe")
    asked.clear()
    wireguard.clean_up()  # The service is there, as after a crash.
    assert asked == ["service", "/uninstalltunnelservice"]
    monkeypatch.setattr(wireguard, "_run", lambda *command: asked.append(command) or
                        wireguard.subprocess.CompletedProcess(command, 1060, "", ""))
    asked.clear()
    wireguard.clean_up()
    assert len(asked) == 1  # Only looked.


# -- saved profiles ---------------------------------------------------------

def test_profiles_are_saved_encrypted(tmp_path):
    kept = Storage(tmp_path)
    kept.profiles["Tokyo"] = Profile(text=WG, country="JP")
    kept.profiles["Paris"] = Profile(
        text=f"remote a.example 443\nauth-user-pass\n{CA}", username="me", password="hush-hush")
    kept.save_profiles()
    raw = (tmp_path / "profiles.json").read_bytes()
    inside = base64.b64decode(json.loads(raw)["data"])
    if system.WINDOWS:
        assert b"hush" not in inside and key(1).encode() not in inside
    again = Storage(tmp_path)
    assert again.profiles == kept.profiles
    tokyo, paris = sources.own(again)
    assert (tokyo.hostname, tokyo.country_code, tokyo.source) == ("Tokyo", "JP", "own")
    assert paris.config.password == "hush-hush" and paris.country_code == ""


def test_profiles_of_another_computer_are_kept(tmp_path):
    (tmp_path / "profiles.json").write_text('{"data": "bm90IG91cnM="}')
    kept = Storage(tmp_path)
    assert kept.profiles == {}
    kept.profiles["Tokyo"] = Profile(text=WG)
    kept.save_profiles()
    assert "bm90IG91cnM=" in (tmp_path / "profiles-old.json").read_text()
    assert list(Storage(tmp_path).profiles) == ["Tokyo"]


def test_a_changed_profile_is_checked_again(tmp_path):
    kept = Storage(tmp_path)
    kept.profiles = {"a": Profile(text="remote x\nup evil.bat"), "b": Profile(text=WG)}
    assert [server.hostname for server in sources.own(kept)] == ["b"]


# -- other sources ----------------------------------------------------------

@pytest.fixture
def site(monkeypatch):
    """Pages by address; a missing one answers 404. Notes what was asked."""
    pages, asked = {}, []

    def get(url, *_, **__):
        asked.append(url)
        status, text = pages.get(url, (404, ""))
        return web.Page(status, url, text.encode())

    monkeypatch.setattr(web, "get", get)
    get.pages, get.asked = pages, asked
    return get


LOGIN = profile("us16.vpnbook.com 443", extra="auth-user-pass")


def test_vpnbook(site):
    site.pages["https://www.vpnbook.com/freevpn"] = 200, (
        "<script>zz1.vpnbook.com OpenVPN</script><b>us16.vpnbook.com</b> <i>Online</i> OpenVPN "
        "uk68.vpnbook.com Online OpenVPN pl134.vpnbook.com Online PPTP "
        "<p>Username: vpnbook. Password: 94ewr2x. The same login")
    site.pages["https://www.vpnbook.com/api/openvpn?hostname=uk68.vpnbook.com&protocol=udp25000"] = \
        200, LOGIN
    found = sources.vpnbook()
    assert [(s.hostname, s.country_code, s.config.host) for s in found] == [
        ("uk68", "GB", "uk68.vpnbook.com"), ("us16", "US", "us16.vpnbook.com")]
    assert {(s.config.username, s.config.password) for s in found} == {("vpnbook", "94ewr2x")}
    site.pages["https://www.vpnbook.com/freevpn"] = 200, "All new!"
    with pytest.raises(web.WebError):
        sources.vpnbook()


def test_riseup(site):
    way = {"transport": [{"type": "obfs4"}, {"type": "openvpn", "ports": ["53", "1194"]}]}
    site.pages[sources._RISEUP + "config/eip-service.json"] = 200, json.dumps({
        "openvpn_configuration": {"cipher": "AES-256-GCM", "auth": "SHA512"},
        "locations": {"Paris": {"country_code": "FR"}},
        "gateways": [
            {"host": "vpn02-par.riseup.net", "ip_address": "198.51.100.8", "location": "Paris",
             "capabilities": way},
            {"host": "odd", "ip_address": "198.51.100.9\nup x", "location": "Paris",
             "capabilities": way},
            {"host": "gone"}]})
    site.pages[sources._RISEUP + "cert"] = 200, (
        PEM.format("RSA PRIVATE KEY") + PEM.format("CERTIFICATE"))
    site.pages["https://black.riseup.net/ca.crt"] = 200, PEM.format("CERTIFICATE")
    (found, *more) = sources.riseup()
    assert (found.hostname, found.country_code, found.config.port) == ("vpn02-par", "FR", 1194)
    assert found.config.cert and found.config.key and not found.config.needs_login
    assert all("up" not in server.config.host for server in more)


OTHER_CA = profile("198.51.100.9 443", ca=PEM.format("CERTIFICATE").replace("QUJD", "WFla"))


def mirrored(*rows):
    return 200, feed(*rows)


def test_mirrors_are_asked_politely_and_not_trusted(site, tmp_path, monkeypatch):
    kept = Storage(tmp_path)
    near, far, odd, gone = ("http://203.0.113.5:4000/", "http://198.51.100.7:80/",
                            "http://192.0.2.1:81/", "http://233.252.0.1:82/")
    site.pages[sources.MIRRORS_URL] = 200, "".join(
        f'<a href="{url}en/">' for url in (near, near.replace("5:", "6:"), far, odd, gone))
    for url in (near, near.replace("5:", "6:")):
        site.pages[url + "api/iphone/"] = mirrored(
            row("vpn1", "198.51.100.1", speed="1"), row("vpn2", "198.51.100.2"),
            row("evil", "198.51.100.9", config=OTHER_CA))
    site.pages[far + "api/iphone/"] = 403, "Attack Detected"
    site.pages[odd + "api/iphone/"] = 200, "#HostName,IP\nx,1"  # Must not replace the list.
    site.pages[gone + "api/iphone/"] = 200, "<html>"
    kept.merge_listed(HEADER, {"vpn1|198.51.100.1": row("vpn1", "198.51.100.1")})
    found = {server.hostname: server for server in sources.mirrors(kept)}
    assert set(found) == {"vpn1", "vpn2"}  # Not the one that VPN Gate did not sign.
    assert found["vpn1"].speed_bps == 50_000_000  # VPN Gate's own word counts.
    assert len(site.asked) == 5  # The list of mirrors, and only one of the two neighbours.
    site.asked.clear()
    assert sources.mirrors(kept) == [] and not site.asked  # Too soon.

    later = time.time() + sources.MIRROR_PAUSE + 5
    monkeypatch.setattr(sources.time, "time", lambda: later)
    site.pages[sources.MIRRORS_URL] = 500, ""  # The sites are known from before.
    sources.mirrors(kept)
    assert not any(far in url for url in site.asked) and len(site.asked) == 4


def test_mirrors_are_asked_for_a_plain_list(monkeypatch):
    def get(url, headers, timeout, enough):
        assert headers == {"Accept-Encoding": "identity"}  # Compressed ones never finish.
        return web.Page(200, url, b"ok")

    monkeypatch.setattr(web, "get", get)
    assert sources._ask_mirror("http://203.0.113.5:4000/") == "ok"


def test_collect_survives_a_source_that_fails(monkeypatch, tmp_path):
    kept, seen = Storage(tmp_path), []
    monkeypatch.setattr(sources, "gate", lambda storage: ["gate"])
    monkeypatch.setattr(sources, "vpnbook", lambda: 1 / 0)
    monkeypatch.setattr(sources, "riseup", lambda: ["riseup"])
    monkeypatch.setattr(sources, "mirrors", lambda storage: ["gate", "more"])
    sources.collect(kept, seen.append)
    assert seen == [("vpngate", ["gate"]), ("vpngate", ["gate", "more"])]  # Others are off.
    kept.settings.sources, kept.settings.use_mirrors = ["vpnbook", "riseup", "gone"], False
    seen.clear()
    sources.collect(kept, seen.append)
    assert sorted(seen) == [("riseup", ["riseup"]), ("vpngate", ["gate"])]

    def down(storage):
        raise FeedError("down")

    monkeypatch.setattr(sources, "gate", down)
    seen.clear()
    with pytest.raises(FeedError):
        sources.collect(kept, seen.append)
    assert seen == [("riseup", ["riseup"])]


def test_settings_start_with_only_vpn_gate():
    fresh = storage.Settings()
    assert fresh.use_mirrors and fresh.sources == [] and not fresh.use_tor
