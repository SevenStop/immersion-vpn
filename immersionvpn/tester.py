"""Test many servers at once, and decide which are best.

Each server is really used: the app logs in through its own small client (see
tunnel.py), opens web pages from the server's country and, for promising
servers, measures how fast data arrives. The computer's own connection is not
touched, so the user stays online and nothing needs administrator rights.
"""
from __future__ import annotations

import asyncio
import dataclasses
import logging
import sys
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from urllib.parse import urlsplit

from . import netcheck, netflix, services
from .servers import Server
from .storage import BROKEN, FULL_UP, OFFLINE, OK, REFUSED, Settings, TestResult
from .tunnel import Refused, Tunnel, TunnelError, warm_up
from .wireguard import WireGuardTunnel

log = logging.getLogger(__name__)

# Used if Netflix offered no clip. It refuses larger sizes and frequent use.
SPEED_URL = "https://speed.cloudflare.com/__down?bytes=10000000"
SPEED_SECONDS = 2.0
SPEED_IGNORED = 0.8  # Downloads start slowly and accelerate.
SPEED_STREAMS = 3
SPEED_AT_ONCE = 3  # More would compete for the user's own bandwidth.
SETTLED_SECONDS = 4.5  # By then, every server worth choosing has been checked.
QUICK_TIMED = 9  # Servers whose speed is measured.
QUICK_ROUNDS = 1.4  # Of SETTLED_SECONDS, however many servers there are.
PROMISING = 10  # With this many good ones there is no need to wait for more.
WANTED, FAST = 3, 10  # Look for three servers with at least 10 megabits per second.
LOCAL_SECONDS = 8  # For the services of a single country, after the others.
# Above this many users, servers often have no place left.
CROWDED = 85
# Seconds. A very fast server with two services beats a very slow one with three.
MISSING_COST = 4

Report = Callable[[Server, TestResult], None]  # Twice if the speed follows later.


@dataclass
class Options:
    services: tuple[services.Service, ...] = services.MAJOR  # What to test and rank by.
    also: tuple[services.Service, ...] = ()  # Tested, but without a say in the order.
    local: bool = False  # The same for all services of the server's own country.
    speed: bool = True
    speed_count: int = 12
    parallel: int = 64
    seconds: float = 8
    retries: int = 4  # When a server is full, a place often frees up at once.
    quick: bool = False  # Stop as soon as there are a few good servers to offer.

    @classmethod
    def from_settings(cls, settings: Settings, quick: bool = False,
                      extra: Iterable[services.Service] = ()) -> Options:
        wanted = tuple(services.wanted(settings))
        # The advanced view has a column for each service offered, whatever is ticked.
        also = () if quick else tuple({
            s.key: s for s in (*services.shown(settings), *extra) if s not in wanted}.values())
        return cls(wanted, also, settings.test_local and not quick, settings.test_speed,
                   settings.speed_test_count, settings.parallel_tests, settings.test_seconds,
                   settings.full_retries, quick)


def verdict(server: Server, result: TestResult | None, service: services.Service) -> str:
    """Empty if this service has not been tested on this server."""
    return services.verdict(
        service, result and result.services.get(service.key), server.country_code)


def works_with(server: Server, result: TestResult | None, service: services.Service) -> bool:
    return bool(result and result.status == OK and services.works(
        service, result.services.get(service.key), server.country_code))


def missing(server: Server, result: TestResult,
            wanted: Iterable[services.Service] = services.MAJOR) -> int:
    """How many of the wanted services were tested and do not work."""
    return sum(service.key in result.services and not works_with(server, result, service)
               for service in wanted)


def answers_all(server: Server, result: TestResult,
                wanted: Iterable[services.Service]) -> bool:
    """Whether nothing more has to be tested to judge a server by these services."""
    return result.status != OK or all(
        service.key in result.services for service in wanted
        if services.offered_in(service, server.country_code))


def waiting_time(server: Server, result: TestResult) -> float:
    """Roughly how many seconds a page with video takes to start. Lower is better.

    That needs several round trips and about 2 MB, so it weighs up both a quick
    answer and real bandwidth. VPN Gate's own speed figure is not used: measured
    speeds do not follow it at all.
    """
    speed = result.speed or 5  # Megabits per second; a cautious guess.
    crowded = 1.0 if server.sessions > CROWDED else 0.0
    return 8 * (result.ping or 1000) / 1000 + 16 / speed + crowded


def cost(server: Server, result: TestResult,
         wanted: Iterable[services.Service] = services.MAJOR) -> float:
    """What decides the order: each missing service weighs as much as a slow line."""
    return waiting_time(server, result) + MISSING_COST * missing(server, result, wanted)


def rank(servers: Iterable[Server], results: dict[str, TestResult],
         wanted: Iterable[services.Service] = services.MAJOR) -> list[Server]:
    """Working servers, best first."""
    working = [s for s in servers if (r := results.get(s.key)) and r.status == OK]
    return sorted(working, key=lambda s: cost(s, results[s.key], wanted))


def run(servers: Iterable[Server], options: Options, report: Report,
        cancel: threading.Event) -> None:
    """Test servers and return when finished. Call this from a background thread."""
    warm_up()  # Slow work first, so that it does not disturb the measurements.
    # The proactor loop, Windows' default, is slower with this many small packets
    # and cannot always cancel a pending connection cleanly.
    factory = asyncio.SelectorEventLoop if sys.platform == "win32" else None
    with asyncio.Runner(loop_factory=factory) as runner:
        runner.run(_Run(options, report, cancel).all(list(servers)))


class _Run:
    """One round of tests: first use every server, then time the promising ones.

    The speed tests wait until the first part has settled. Otherwise they would
    crowd out the other tests and make good servers look slow or broken.
    """

    def __init__(self, options: Options, report: Report, cancel: threading.Event):
        self.options, self.report, self.cancel = options, report, cancel
        self.places = asyncio.Semaphore(options.parallel)
        self.results: dict[str, TestResult] = {}
        self.open: dict[str, tuple[Server, Tunnel]] = {}  # Kept for a speed test.
        self.clips: dict[str, str] = {}
        self.settling = True

    async def all(self, servers: list[Server]) -> None:
        work = asyncio.create_task(self._everything(servers))
        while not work.done():
            await asyncio.wait([work], timeout=0.1)
            if self.cancel.is_set():
                work.cancel()
                await asyncio.wait([work])
        for _, tunnel in self.open.values():
            tunnel.close()
        if not work.cancelled():
            work.result()

    async def _everything(self, servers: list[Server]) -> None:
        tests = [asyncio.create_task(self._one(server)) for server in servers]
        try:
            # Servers that take much longer than the rest are never the best ones.
            rounds = max(1.0, len(servers) / self.options.parallel)
            if self.options.quick:  # Enough to offer three good ones; nobody waits for all.
                rounds = min(rounds, QUICK_ROUNDS)
            enough = time.monotonic() + SETTLED_SECONDS * rounds
            waiting = set(tests)
            while waiting:
                left = enough - time.monotonic()
                # Without a single good server, the slow ones are worth waiting for.
                found = any(result.status == OK for result in self.results.values())
                if left <= 0 and found:
                    break
                _, waiting = await asyncio.wait(
                    waiting, timeout=left if found else None,
                    return_when=asyncio.FIRST_COMPLETED)
                promising = sum(not missing(server, self.results[server.key], self.options.services)
                                for server, _ in self.open.values())
                if promising >= PROMISING:
                    break
            self.settling = False
            if self.options.quick:  # The rest would only slow down the measurements.
                for test in waiting:
                    test.cancel()
            if self.options.speed:
                await self._time_the_best()
            if not self.options.quick:
                await asyncio.gather(*tests)
        finally:
            for test in tests:
                test.cancel()
            await asyncio.gather(*tests, return_exceptions=True)

    async def _time_the_best(self) -> None:
        """Measure the likeliest servers until enough fast ones are found."""
        queue = rank([server for server, _ in self.open.values()], self.results,
                     self.options.services)
        most = self.options.speed_count
        queue = queue[:min(most, QUICK_TIMED) if self.options.quick else most]
        fast = 0

        async def worker() -> None:
            nonlocal fast
            while queue:
                server = queue.pop(0)
                tunnel = self.open[server.key][1]
                speed = await measure_speed(tunnel, self.clips.get(server.key, ""))
                tunnel.close()
                if speed:
                    result = dataclasses.replace(self.results[server.key], speed=speed)
                    self.results[server.key] = result
                    self.report(server, result)
                    fast += speed >= FAST
                    if fast >= WANTED and self.options.quick:
                        found.set()

        found = asyncio.Event()
        workers = [asyncio.create_task(worker()) for _ in range(SPEED_AT_ONCE)]
        everything = asyncio.gather(*workers)
        stop = asyncio.create_task(found.wait())
        try:
            await asyncio.wait([everything, stop], return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in (*workers, stop):
                task.cancel()
            await asyncio.gather(everything, stop, return_exceptions=True)
        for _, tunnel in self.open.values():
            tunnel.close()
        self.open.clear()

    async def _one(self, server: Server) -> None:
        async with self.places:
            result = TestResult(time=time.time())
            try:
                await self._use(server, result)
            except Exception:
                log.exception("%s: the test failed", server.hostname)
                result.status = result.status or BROKEN
        self.results[server.key] = result
        self.report(server, result)

    async def _use(self, server: Server, result: TestResult) -> None:
        result.status = OFFLINE

        def answered(ping: float) -> None:
            result.ping = max(1, round(min(ping, result.ping or ping)))

        deadline = time.monotonic() + self.options.seconds
        for attempt in range(self.options.retries + 1):
            try:
                async with asyncio.timeout(max(0.1, deadline - time.monotonic())):
                    kind = WireGuardTunnel if server.config.proto == "wireguard" else Tunnel
                    tunnel = await kind(server.config, on_answer=answered).__aenter__()
            except Refused:
                if server.config.needs_login:  # It is the login that is wrong.
                    result.status = REFUSED
                    return
                result.status = FULL_UP
                if deadline - time.monotonic() < 1:
                    return
                await asyncio.sleep(0.3 + 0.2 * attempt)
                continue
            except (TunnelError, TimeoutError):
                if result.ping is not None and result.status == OFFLINE:
                    result.status = BROKEN  # It answered, but never let us in.
                return
            try:
                await self._look_around(server, result, tunnel, deadline)
                if result.status == OK and self.settling and self.options.speed:
                    self.results[server.key] = result
                    self.open[server.key] = server, tunnel
            finally:
                if server.key not in self.open:
                    tunnel.close()
            return

    async def _look_around(self, server: Server, result: TestResult, tunnel: Tunnel,
                           deadline: float) -> None:
        async def where() -> None:
            for _ in range(2):
                try:
                    connection = await tunnel.open(netcheck.HOST)
                    page = await connection.get(netcheck.PATH)
                    connection.close()
                except TunnelError:
                    continue
                if page.status == 200 and (address := netcheck.parse_trace(page.text)):
                    result.address, result.country = address.ip, address.country_code
                    return

        async def watch(service: services.Service) -> None:
            if service is services.NETFLIX:
                outcome = await netflix.check_through(tunnel, server.country_code)
                self.clips[server.key] = outcome.clip
                found = outcome.status, outcome.region
            else:
                found = await services.ask_through(tunnel, service)
            result.services[service.key] = list(found)

        first = [service for service in (*self.options.services, *self.options.also)
                 if services.offered_in(service, server.country_code)]
        local = [service for service in services.local_to(server.country_code)
                 if service not in first] if self.options.local else []
        try:
            async with asyncio.timeout(max(3, deadline - time.monotonic())):
                await asyncio.gather(where(), *map(watch, first))
        except (TunnelError, TimeoutError):
            pass
        if local and (result.address or result.services):
            try:
                async with asyncio.timeout(LOCAL_SECONDS):
                    await asyncio.gather(*map(watch, local))
            except (TunnelError, TimeoutError):
                pass
        for service in (*first, *local):
            result.services.setdefault(service.key, [netflix.ERROR, ""])
        # Being let in is not enough: some servers then carry no traffic.
        online = result.address or any(
            status != netflix.ERROR for status, _ in result.services.values())
        result.status = OK if online else BROKEN


async def measure_speed(tunnel: Tunnel, clip: str = "") -> float:
    """Megabits per second that really arrive through a server. 0 if unknown.

    ``clip`` is a video on Netflix's own servers, the most telling thing to time.
    """
    for url in filter(None, (clip, SPEED_URL)):
        parts = urlsplit(url)
        try:
            speed = await _download_speed(
                tunnel, parts.hostname or "", parts._replace(scheme="", netloc="").geturl())
        except (TunnelError, TimeoutError):
            continue
        if speed:
            return speed
    return 0.0


async def _download_speed(tunnel: Tunnel, host: str, path: str) -> float:
    loop = asyncio.get_running_loop()
    marks: list[tuple[float, int]] = []
    total = 0
    refused = False

    async def download(connection) -> None:
        nonlocal refused
        seen = 0

        def enough(body: bytearray) -> bool:
            nonlocal seen, total
            total += len(body) - seen
            seen = len(body)
            marks.append((loop.time(), total))
            elapsed = marks[-1][0] - marks[0][0]
            # By the second mark even a distant server has sped up, if it can.
            return elapsed > SPEED_SECONDS or (elapsed > 1.3 and total < 250_000)

        response = await connection.get(path, enough=enough)
        refused = refused or response.status != 200

    async with asyncio.timeout(4):
        connections = await asyncio.gather(*(tunnel.open(host) for _ in range(SPEED_STREAMS)))
    try:
        downloads = [asyncio.create_task(download(c)) for c in connections]
        try:
            await asyncio.wait(downloads, timeout=SPEED_SECONDS + 1,
                               return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in downloads:
                task.cancel()
            await asyncio.gather(*downloads, return_exceptions=True)
    finally:
        for connection in connections:
            connection.close()
    if refused or len(marks) < 4:
        return 0.0
    end, size = marks[-1]
    start, before = next((mark for mark in marks if mark[0] >= marks[0][0] + SPEED_IGNORED), marks[0])
    if end - start < 0.2:
        start, before = marks[0]  # A very fast server finished early.
    return round(max(0.1, (size - before) * 8 / max(0.05, end - start) / 1e6), 1)
