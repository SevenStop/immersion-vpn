import asyncio
import gzip
import random
import socket
import ssl
import sys
import threading
import time

import pytest
from fake_vpn import Authority, FakeVpn

from immersionvpn import engine, netcheck, netflix, services, tester, tunnel
from immersionvpn.config import ServerConfig, build_config
from immersionvpn.storage import BROKEN, FULL_UP, OFFLINE, OK
from immersionvpn.tunnel import Refused, Tunnel, TunnelError

BIG = random.Random(1).randbytes(400_000)
CHUNKED = b"5\r\nhello\r\n6;x=1\r\n world\r\n0\r\n\r\n"
PAGES = {
    "/big": (200, {}, BIG),
    "/zip": (200, {"Content-Encoding": "gzip"}, gzip.compress(b"squeezed" * 9)),
    "/chunks": (200, {"Transfer-Encoding": "chunked"}, CHUNKED),
}


@pytest.fixture(scope="session")
def authority(tmp_path_factory):
    return Authority(tmp_path_factory.mktemp("certificates"))


@pytest.fixture
def trust(authority, monkeypatch):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_verify_locations(cadata=authority.pem)
    monkeypatch.setattr(tunnel, "_web_tls", lambda: context)


def config(authority, port, proto="tcp", ca=None):
    return ServerConfig("127.0.0.1", port, proto, "AES-128-CBC", "SHA1",
                        ca or authority.pem, "", "")


def run(work, seconds=20):
    async def limited():
        async with asyncio.timeout(seconds):
            return await work

    factory = asyncio.SelectorEventLoop if sys.platform == "win32" else None
    with asyncio.Runner(loop_factory=factory) as runner:
        return runner.run(limited())


def test_pages_of_every_kind_over_one_connection(authority, trust):
    async def work():
        server = FakeVpn(authority, PAGES)
        async with Tunnel(config(authority, await server.start_tcp())) as link:
            assert link.address == "10.0.0.2" and link.latency < 1000
            connection = await link.open("site.test")
            for path, expected in (("/zip", b"squeezed" * 9), ("/chunks", b"hello world"),
                                   ("/big", BIG)):
                page = await connection.get(path)
                assert page.status == 200 and page.body == expected and connection.reusable
            assert (await connection.get("/nothing")).status == 404
        assert server.forged == 0

    run(work())


@pytest.mark.parametrize("shuffle", [False, True])
def test_lost_and_shuffled_packets_are_recovered(authority, trust, shuffle):
    async def work():
        server = FakeVpn(authority, PAGES)
        server.shuffle = shuffle
        server.lose = lambda number: number > 12 and number % 23 == 0
        async with Tunnel(config(authority, await server.start_tcp())) as link:
            connection = await link.open("site.test")
            assert (await connection.get("/big")).body == BIG

    run(work())


def test_udp_repeats_a_lost_greeting(authority, trust):
    async def work():
        server = FakeVpn(authority, PAGES)
        port = await server.start_udp(lose_first=1)
        async with Tunnel(config(authority, port, "udp")) as link:
            assert link.latency < 500  # Measured from the second greeting.
            connection = await link.open("site.test")
            assert (await connection.get("/chunks")).body == b"hello world"
        server.listener.close()

    run(work())


def test_reading_stops_early(authority, trust):
    async def work():
        server = FakeVpn(authority, PAGES)
        async with Tunnel(config(authority, await server.start_tcp())) as link:
            connection = await link.open("site.test")
            page = await connection.get("/big", enough=lambda body: len(body) > 1000)
            assert 1000 < len(page.body) <= len(BIG) and BIG.startswith(page.body)

    run(work())


def test_full_server_is_refused(authority):
    async def work():
        server = FakeVpn(authority, PAGES)
        server.full_for = 1
        port = await server.start_tcp()
        with pytest.raises(Refused):
            async with Tunnel(config(authority, port)):
                pass
        async with Tunnel(config(authority, port)):
            pass  # A place became free.

    run(work())


def test_impostors_are_rejected(authority, trust, tmp_path):
    """A server with the wrong certificate, and one that fakes a website."""
    async def work():
        stranger = Authority(tmp_path)
        server = FakeVpn(authority, PAGES)
        port = await server.start_tcp()
        with pytest.raises(TunnelError, match="certificate"):
            async with Tunnel(config(authority, port, ca=stranger.pem)):
                pass
        async with Tunnel(config(authority, port)) as link:
            with pytest.raises(TunnelError, match="identity"):
                await link.open("other.test")
            server.web = stranger.server_context("site.test")
            with pytest.raises(TunnelError, match="identity"):
                await link.open("site.test")

    run(work())


def test_altered_packets_are_ignored(authority, trust, monkeypatch):
    async def work():
        server = FakeVpn(authority, PAGES)
        real, changed = tunnel._Tcp.data_received, []

        def meddle(self, data):
            if len(data) > 900 and len(changed) < 1 and self.tunnel and self.tunnel._keys:
                changed.append(1)
                data = data[:300] + bytes([data[300] ^ 1]) + data[301:]
            real(self, data)

        monkeypatch.setattr(tunnel._Tcp, "data_received", meddle)
        async with Tunnel(config(authority, await server.start_tcp())) as link:
            connection = await link.open("site.test")
            assert (await connection.get("/big")).body == BIG
        assert changed

    run(work())


def test_client_is_fast_enough_not_to_limit_the_measurement(authority, trust):
    """Server and client share one thread here, so the client alone is faster.

    Only the work itself is timed, and the best of three counts, because what else the
    computer is doing says nothing about the client.
    """
    async def work():
        server = FakeVpn(authority, {"/big": (200, {}, BIG * 10)})
        found = []
        async with Tunnel(config(authority, await server.start_tcp())) as link:
            for _ in range(3):
                connection = await link.open("site.test")
                started = time.process_time()
                await connection.get("/big")
                found.append(len(BIG) * 80 / (time.process_time() - started) / 1e6)
        return max(found)

    megabits = run(work())
    print(f"{megabits:.0f} Mbps")
    assert megabits > 25  # Faster than that is all called "Very fast".


# -- the tester, against whole fake servers -----------------------------------

FULL_PAGE = b'<html lang="en-JP"><meta property="og:video" content="https://site.test/big"/>' \
            b'<div data-uia="hero"></div>'
ORIGINALS_PAGE = b'<html lang="en-JP"><div data-uia="locally-unavailable"><div data-uia="hero">'
TO_JAPAN = (301, {"Location": "https://site.test/jp-en/title/70143836"}, b"")
ALWAYS = {"/trace": (200, {}, b"ip=198.51.100.9\nloc=JP\n"), "/big": (200, {}, BIG * 5)}
NETFLIX_JAPAN = {
    **ALWAYS, "/title/70143836": TO_JAPAN, "/jp/title/70143836": TO_JAPAN,
    "/jp-en/title/70143836": (200, {}, FULL_PAGE),
}
NETFLIX_ORIGINALS = {
    **ALWAYS, "/title/70143836": TO_JAPAN, "/jp/title/70143836": (200, {}, ORIGINALS_PAGE),
    "/jp/title/81280792": (200, {}, ORIGINALS_PAGE), "/jp/title/80018499": (200, {}, FULL_PAGE),
}
NETFLIX_US = {**ALWAYS, "/title/70143836": (200, {}, FULL_PAGE.replace(b"en-JP", b"en-US"))}


@pytest.fixture
def site(trust, monkeypatch):
    monkeypatch.setattr(netflix, "HOST", "site.test")
    monkeypatch.setattr(netcheck, "HOST", "site.test")
    monkeypatch.setattr(netcheck, "PATH", "/trace")
    monkeypatch.setattr(tester, "SPEED_URL", "https://site.test/big")


class Farm:
    """Runs fake servers in their own thread, as tester.run blocks."""

    def __init__(self, servers):
        self.loop = (asyncio.SelectorEventLoop if sys.platform == "win32"
                     else asyncio.new_event_loop)()
        threading.Thread(target=self.loop.run_forever, daemon=True).start()
        self.ports = [asyncio.run_coroutine_threadsafe(s.start_tcp(), self.loop).result(5)
                      for s in servers]


def test_run_tells_servers_apart(authority, site, servers):
    import dataclasses

    fakes = [FakeVpn(authority, NETFLIX_JAPAN), FakeVpn(authority, NETFLIX_ORIGINALS),
             FakeVpn(authority, NETFLIX_US), FakeVpn(authority, NETFLIX_JAPAN),
             FakeVpn(authority, NETFLIX_JAPAN)]
    fakes[3].full_for = 99
    fakes[4].traffic = False
    ports = Farm(fakes).ports
    with socket.create_server(("127.0.0.1", 0)) as unused:
        ports.append(unused.getsockname()[1])
    tested = [dataclasses.replace(
        servers[0], hostname=name, config=config(authority, port))
        for name, port in zip(("good", "originals", "abroad", "full", "silent", "gone"), ports)]
    results, calls = {}, []

    def report(server, result):
        calls.append(server.hostname)
        results[server.hostname] = result

    started = time.perf_counter()
    tester.run(tested, tester.Options((services.NETFLIX,), seconds=4, retries=2), report, threading.Event())
    assert time.perf_counter() - started < 12
    assert {name: r.status for name, r in results.items()} == {
        "good": OK, "originals": OK, "abroad": OK, "full": FULL_UP, "silent": BROKEN,
        "gone": OFFLINE}
    verdicts = {s.hostname: tester.verdict(s, results[s.hostname], services.NETFLIX)
                for s in tested}
    assert verdicts["good"] == netflix.FULL and verdicts["originals"] == netflix.ORIGINALS
    assert verdicts["abroad"] == services.WRONG_COUNTRY and verdicts["gone"] == ""
    assert results["good"].speed > 1 and results["good"].address == "198.51.100.9"
    assert "/big" in fakes[0].requests  # Timed with Netflix's own video.
    assert fakes[3].logins == 3  # Tried again, as places free up.
    best = tester.rank(tested, {s.key: results[s.hostname] for s in tested})
    assert best[0].hostname == "good" and len(best) == 3


def test_run_asks_every_service(authority, site, servers, monkeypatch):
    import dataclasses

    def read(answer):
        return (netflix.FULL if answer.text == "yes" else netflix.ERROR), ""

    question = b"q" * 3000  # Longer than one packet.
    asked = services.Service("disney", "Disney+", "https://site.test/ask", read, data=question)
    local = services.Service("unext", "U-NEXT", "https://site.test/local?a=1", read,
                             frozenset({"JP"}))
    elsewhere = services.Service("peacock", "Peacock", "https://site.test/ask", read,
                                 frozenset({"US"}))
    monkeypatch.setattr(services, "LOCAL", (local, elsewhere))
    fake = FakeVpn(authority, {**ALWAYS, "/ask": (200, {}, b"yes"), "/local?a=1": (500, {}, b"")})
    server = dataclasses.replace(servers[0], config=config(authority, Farm([fake]).ports[0]))
    results = []
    for wanted in (True, False):
        tester.run([server], tester.Options((asked,), local=wanted, speed=False),
                   lambda _, result: results.append(result.services), threading.Event())
    assert results == [{"disney": ["full", ""], "unext": ["error", ""]}, {"disney": ["full", ""]}]
    assert fake.sent_to["/ask"] == question
    assert fake.requests.count("/local?a=1") == 2  # Asked again when it was unclear.


def test_quick_test_waits_for_a_slow_server_if_it_is_all_there_is(
        authority, site, servers, monkeypatch):
    import dataclasses

    monkeypatch.setattr(tester, "SETTLED_SECONDS", 0.01)
    good = FakeVpn(authority, ALWAYS)
    server = dataclasses.replace(servers[0], config=config(authority, Farm([good]).ports[0]))
    results = []
    tester.run([server], tester.Options((), speed=False, quick=True),
               lambda _, result: results.append(result.status), threading.Event())
    assert results == [OK]


def test_a_server_that_accepts_but_stays_silent_is_not_called_offline(
        authority, servers):
    import dataclasses

    # As in Russia, where the connection succeeds but the VPN's first packet gets no answer.
    with socket.create_server(("127.0.0.1", 0)) as listener:
        quiet = config(authority, listener.getsockname()[1])
        results = []
        tester.run([dataclasses.replace(servers[0], config=quiet)],
                   tester.Options((), speed=False, seconds=4),
                   lambda _, result: results.append(result), threading.Event())
    assert results[0].status == BROKEN and results[0].ping


def test_run_can_be_cancelled(authority, site, servers):
    import dataclasses

    silent = FakeVpn(authority, {})
    silent.traffic = False
    server = dataclasses.replace(servers[0], config=config(authority, Farm([silent]).ports[0]))
    cancel = threading.Event()
    threading.Timer(0.5, cancel.set).start()
    started = time.perf_counter()
    tester.run([server], tester.Options(seconds=10), lambda *_: None, cancel)
    assert time.perf_counter() - started < 2


def test_waiting_time_prefers_real_speed_over_a_small_ping_gain(servers):
    from immersionvpn.storage import TestResult

    near_slow = TestResult(status=OK, ping=120, speed=2)
    far_fast = TestResult(status=OK, ping=170, speed=40)
    assert tester.waiting_time(servers[0], far_fast) < tester.waiting_time(servers[0], near_slow)


def test_order_weighs_services_against_speed(servers):
    from immersionvpn.storage import TestResult

    def result(speed, *blocked):
        return TestResult(status=OK, ping=150, speed=speed, services={
            service.key: [netflix.BLOCKED if service.key in blocked else
                          services.COUNTRY if service.key == "prime" else netflix.FULL, "JP"]
            for service in services.MAJOR})

    def best(**results):
        chosen = dict(zip([s.key for s in (servers[0], servers[2])], results.values()))
        return list(results)[[servers[0], servers[2]].index(tester.rank(servers, chosen)[0])]

    assert best(all=result(8), fast_without_disney=result(90, "disney")) == "all"
    assert best(all_but_crawling=result(1), fast_without_disney=result(60, "disney")) == \
        "fast_without_disney"
    assert best(two=result(20, "disney"), one=result(60, "disney", "netflix")) == "two"


# -- the real OpenVPN, which also proves that the fake server is true to life --

@pytest.mark.skipif(not engine.find_openvpn(), reason="OpenVPN is not installed")
@pytest.mark.parametrize("refused, allowed, outcome, seconds", [
    (2, 0, engine.CONNECTED, 14), (99, 2, engine.FAILED, 7),
])
def test_real_openvpn_gets_past_a_full_server(authority, refused, allowed, outcome, seconds):
    authority.server_context("client")
    certificate, _, key = (authority.folder / "client.pem").read_text().partition("-----BEGIN P")
    server = FakeVpn(authority, PAGES)
    server.full_for = refused
    profile = build_config(ServerConfig(
        "127.0.0.1", Farm([server]).ports[0], "tcp", "AES-128-CBC", "SHA1", authority.pem,
        certificate.strip(), "-----BEGIN P" + key.strip()), handshake_only=True)
    states, reached = [], threading.Event()

    def on_state(state, message):
        states.append((state, message))
        if state in (engine.CONNECTED, engine.FAILED):
            reached.set()

    process = engine.VpnProcess(engine.find_openvpn(), profile, on_state, refusals=allowed)
    started = time.perf_counter()  # OpenVPN 2.7 alone would pause for 10 seconds each time.
    process.start()
    assert reached.wait(20)
    assert time.perf_counter() - started < seconds
    assert states[-1][0] == outcome and server.logins == (allowed or refused + 1)
    if outcome == engine.FAILED:
        assert "full" in states[-1][1]
    else:
        assert process.stop(wait=8) and states[-1][0] == engine.DISCONNECTED


@pytest.mark.parametrize("allowed", [1, 5])
def test_openvpn_is_told_to_end_until_it_does(allowed):
    """OpenVPN loses a signal that arrives while it restarts by itself."""
    class Deaf:
        asked = 0

        def terminate(self):
            self.asked += 1

    process = engine.VpnProcess("", "", lambda state, message: None, refusals=allowed)
    process._process = Deaf()
    for line in ("AUTH: Received control message: AUTH_FAILED",
                 "SIGUSR1[soft,auth-failure] received, process restarting",
                 "Restart pause, 10 second(s)"):
        process._read_line(line, None)
    before = process._process.asked
    assert before
    process._read_line("SIGUSR1[soft,auth-failure] received, process restarting", None)
    assert process._process.asked == before + 1 and process._refused == 1
    assert process._reason == engine.REFUSED
