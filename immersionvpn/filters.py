"""Which servers the advanced view shows."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field, fields

from . import countries, services, sources
from .servers import Server
from .storage import BROKEN, FULL_UP, OFFLINE, OK, REFUSED, TestResult
from .tester import works_with

UNTESTED = "untested"
UNUSABLE = (OFFLINE, BROKEN, REFUSED)
STATUSES = (OK, FULL_UP, REFUSED, BROKEN, OFFLINE, UNTESTED)


@dataclass
class Filters:
    """Every condition must be met. Empty and 0 mean "any"."""
    countries: list[str] = field(default_factory=list)
    services: list[str] = field(default_factory=list)
    any_service: bool = False  # One of the services is enough.
    statuses: list[str] = field(default_factory=list)
    hide_unusable: bool = True  # Unless particular statuses are chosen.
    sources: list[str] = field(default_factory=list)
    protocol: str = ""
    min_speed: int = 0  # Megabits per second, as measured.
    max_ping: int = 0
    max_users: int = 0
    min_uptime: int = 0  # Hours.
    min_record: int = 0  # Percent of our tests passed.
    same_country: bool = False  # Websites see the country that is listed.
    favourites: bool = False

    # What "More filters" holds, for counting and clearing.
    MORE = ("statuses", "sources", "protocol", "min_speed", "max_ping", "max_users", "min_uptime",
            "min_record", "same_country")
    LIMITS = {"min_speed": 1000, "max_ping": 5000, "max_users": 10000, "min_uptime": 10000,
              "min_record": 100}

    @classmethod
    def load(cls, saved: dict) -> Filters:
        """From the settings file, ignoring anything that makes no sense."""
        found = cls()
        for each in fields(cls):
            value = saved.get(each.name)
            if type(value) is type(getattr(found, each.name)):
                setattr(found, each.name, value)
        for name, highest in cls.LIMITS.items():
            setattr(found, name, min(highest, max(0, getattr(found, name))))
        found.services = [key for key in found.services
                          if isinstance(key, str) and key in services.ALL]
        found.statuses = [name for name in found.statuses if name in STATUSES]
        found.countries = [code for code in found.countries if isinstance(code, str)
                           and len(code) in (0, 2)]
        found.sources = [name for name in found.sources
                         if isinstance(name, str) and name in sources.NAMES]
        if found.protocol not in ("", "tcp", "udp", "wireguard"):
            found.protocol = ""
        return found

    def save(self) -> dict:
        return asdict(self)

    def count_more(self) -> int:
        return sum(bool(getattr(self, name)) for name in self.MORE)

    def wanted(self) -> list[services.Service]:
        return [services.ALL[key] for key in self.services]

    def fits(self, server: Server, result: TestResult | None, *, search: str = "",
             favourite: bool = False) -> bool:
        """Conditions that a new test would not change."""
        return not (
            (self.countries and server.country_code not in self.countries)
            or (self.sources and server.source not in self.sources)
            or (self.protocol and server.config.proto != self.protocol)
            or (self.max_users and server.sessions > self.max_users)
            or (self.min_uptime and server.uptime_ms < self.min_uptime * 3_600_000)
            or (self.favourites and not favourite)
            or not _found(search, server, result))

    def passes(self, server: Server, result: TestResult | None) -> bool:
        """Conditions about the latest test."""
        status = result.status if result else UNTESTED
        if self.statuses:
            if status not in self.statuses:
                return False
        elif self.hide_unusable and status in UNUSABLE:
            return False
        if self.services:
            working = (works_with(server, result, service) for service in self.wanted())
            if not (any(working) if self.any_service else all(working)):
                return False
        if self.min_speed and (not result or result.speed < self.min_speed):
            return False
        if self.max_ping and (not result or result.ping is None or result.ping > self.max_ping):
            return False
        if self.min_record and (not result or not result.tried or
                                100 * result.good < self.min_record * result.tried):
            return False
        return not self.same_country or bool(
            result and result.country and result.country == server.country_code)

    def unanswered(self, server: Server, result: TestResult | None) -> bool:
        """Whether a test could still show that this server passes."""
        return not result or (result.status == OK and any(
            service.key not in result.services for service in self.wanted()
            if services.offered_in(service, server.country_code))) or (
            result.status == OK and bool(self.min_speed) and not result.speed)


def _found(search: str, server: Server, result: TestResult | None) -> bool:
    """Every word must appear somewhere; a word after a minus sign must not."""
    words = search.lower().split()
    if not words:
        return True
    text = " ".join((
        server.hostname, server.ip, server.operator, server.message, server.country,
        server.country_code, countries.name(server.country_code), server.config.proto,
        str(server.config.port), result.address if result else "")).lower()
    return all((word[1:] not in text) if word[0] == "-" and len(word) > 1 else word in text
               for word in words)
