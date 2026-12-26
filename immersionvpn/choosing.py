"""Which servers there are, testing them, and choosing among them. A part of the main window."""
from __future__ import annotations

import logging
import threading
import time

from . import countries, netcheck, services, sources, tester, tunnel
from .background import Background
from .i18n import tr
from .servers import FeedError, Server, parse_feed
from .simple import CHOICES
from .storage import FULL_UP, OK, TestResult

log = logging.getLogger(__name__)

KNOWN = 4  # Servers offered for connecting with one click.


class Choosing:
    """Used only as a part of window.MainWindow, which holds the state."""

    # -- what is known ------------------------------------------------------

    def _find(self, key: str) -> Server | None:
        return next((server for server in self.servers if server.key == key), None)

    def _in_country(self, code: str = "") -> list[Server]:
        """Servers in this country, or in the chosen one."""
        code, hidden = code or self.storage.settings.country, self.storage.settings.hidden
        return [s for s in self.servers if s.country_code == code and s.key not in hidden]

    def _fresh_results(self) -> dict[str, TestResult]:
        """By server: recent results that say everything the user wants to know."""
        wanted, results = self._wanted(), self.storage.results
        return {s.key: r for s in self.servers if (r := results.get(s.key)) and r.fresh
                and tester.answers_all(s, r, wanted)}

    def _wanted(self) -> list[services.Service]:
        return services.wanted(self.storage.settings)

    def _rank(self, servers: list[Server], results: dict[str, TestResult]) -> list[Server]:
        return tester.rank(servers, results, self._wanted())

    def _choices(self) -> list[Server]:
        return self._rank(self._in_country(), self._fresh_results())[:CHOICES]

    def _count_good(self) -> int:
        """Servers in the chosen country that work with every service the user wants."""
        fresh, wanted = self._fresh_results(), self._wanted()
        return sum(s.key in fresh and fresh[s.key].status == OK
                   and not tester.missing(s, fresh[s.key], wanted)
                   for s in self._in_country())

    def _known(self) -> list[tuple[Server, bool]]:
        """For connecting with one click: the last server and the user's favourites."""
        settings, by_key = self.storage.settings, {server.key: server for server in self.servers}
        keys = dict.fromkeys([settings.last_server, *settings.favourites])
        return [(by_key[key], key in settings.favourites) for key in keys
                if key in by_key and key not in settings.hidden][:KNOWN]

    # -- the server list ----------------------------------------------------

    def start(self) -> None:
        """Begin with the remembered list, and fetch a new one meanwhile."""
        def remembered(_):
            tunnel.warm_up()
            text = self.storage.load_listed()
            try:
                return parse_feed(text) if text else []
            except FeedError:
                return []

        def loaded(servers) -> None:
            self._lists[sources.OWN] = sources.own(self.storage)
            if (servers or self._lists[sources.OWN]) and not self.servers:
                self._listed((sources.GATE, servers))
            self._loading = False
            self._connect_at_start()
            self.load_servers()

        self._at_start = self.storage.settings.connect_at_start
        self._loading = self.started = True
        self.refresh()
        Background(remembered, loaded, lambda error: loaded([]))

        def home(address) -> None:  # So that "Choose for me" can avoid this country.
            if not self._process and not self.home_address:
                self._learn_home(address)

        Background(lambda _: netcheck.current_address(8, 1), home, lambda error: None)
        self._check_at_start()

    def _connect_at_start(self) -> None:
        """As soon as servers are known: the first time, none are remembered yet."""
        if self._at_start and self.servers:
            self._at_start = False
            self.connect_again()

    def load_servers(self) -> None:
        if self._loading or self._process:
            return
        self._loading = True
        self.refresh()

        def ended(_) -> None:
            self._loading = False
            self.refresh()

        Background(lambda report: sources.collect(self.storage, report), ended, ended, self._listed)

    def _listed(self, item: tuple[str, list[Server]]) -> None:
        """One source has sent its servers."""
        self._lists[item[0]] = item[1]
        self._use_lists()
        self._connect_at_start()

    def _use_lists(self) -> None:
        chosen = {sources.GATE, sources.OWN, *self.storage.settings.sources}
        self._late = self._cancel is not None
        self._set_servers([server for key in sources.NAMES if key in chosen
                           for server in self._lists.get(key, ())])

    def _set_servers(self, servers: list[Server]) -> None:
        self.servers = servers
        country = self.storage.settings.country
        if len(country) > 2:  # Saved by an older version, which stored the name.
            self.storage.settings.country = next(
                (s.country_code for s in servers if s.country == country), "")
            self.advanced.set_country(self.storage.settings.country)
        self._fill()
        self._auto_test()

    def _fill(self) -> None:
        counts: dict[str, tuple[str, int]] = {}
        for server in self.servers:
            if not server.country_code:
                continue  # A profile that has not been tested yet.
            counts[server.country_code] = (
                server.country, counts.get(server.country_code, ("", 0))[1] + 1)
        self.simple.set_countries(counts, self.storage.settings.country)
        self.advanced.set_servers(self.servers)
        self.refresh()

    def _country_chosen(self, code: str) -> None:
        self.storage.settings.country = code
        self.storage.save_settings()
        self.problem = ""
        self._choosing = False
        self.advanced.set_country(code)
        self._test_anew()

    def watch(self, key: str) -> None:
        """Start from what the user wants to see: find a country that has it, and servers."""
        service, settings = services.ALL[key], self.storage.settings
        offered = service in services.shown(settings)
        if not offered:
            if key in settings.removed_services:
                settings.removed_services.remove(key)
            else:
                settings.extra_services.append(key)
        settings.services = [key]
        self.problem, self._choosing = "", False
        self._attempted.clear()
        if not settings.country or not services.offered_in(service, settings.country) \
                or not self._in_country():
            counts: dict[str, int] = {}
            for server in self.servers:
                if service.countries and server.country_code in service.countries \
                        and server.key not in settings.hidden:
                    counts[server.country_code] = counts.get(server.country_code, 0) + 1
            if counts:
                settings.country = max(counts, key=lambda code: (counts[code], code))
            elif service.countries:
                places = ", ".join(sorted(map(countries.name, service.countries)))
                settings.country = min(service.countries)
                self.problem = tr("{service} needs a server in {country}, and none is listed right "
                                  "now. Try again later.", service=service.name, country=places)
        self.storage.save_settings()
        if not offered:
            self._build()  # Its tick and its column do not exist yet.
        self._fill()
        self.advanced.set_country(settings.country)
        self._test_anew()

    def _service_ticked(self, key: str, on: bool) -> None:
        """The main screen's choice of services decides what is tested and what is best."""
        chosen = self.storage.settings.services
        if on and key not in chosen:
            chosen.append(key)
        elif not on and key in chosen:
            chosen.remove(key)
        self.storage.save_settings()
        self.problem = ""
        if on:  # Servers already tested may not have been asked about this one.
            self._attempted.clear()
            self._choosing = False
            self._service_timer.start()  # The user may tick several.
        self.refresh()

    def _test_anew(self) -> None:
        """Start over because something else is now wanted."""
        if self._cancel:
            self._restart = True
            self._cancel.set()
        else:
            self._auto_test()
        self.refresh()

    # -- testing ------------------------------------------------------------

    def _auto_test(self) -> None:
        """Test the chosen country, unless good answers are already known."""
        if not self.storage.settings.test_on_start or self._cancel or self._process:
            return
        fresh = self._fresh_results()
        servers = self._in_country()
        new = [s for s in servers if s.key not in fresh and s.key not in self._attempted]
        if self._count_good() < CHOICES and new:
            self.test(self._likeliest(new), quick=True)

    def _test_again(self) -> None:
        if self._cancel:
            self.cancel_test()
        else:
            self.test(self._likeliest(self._in_country()), quick=True)

    def _likeliest(self, servers: list[Server]) -> list[Server]:
        """Those that worked before first, because not all can be tested at the same moment."""
        results = self.storage.results

        def place(server: Server) -> int:
            result = results.get(server.key)
            return 1 if not result else {OK: 0, FULL_UP: 1}.get(result.status, 2)

        return sorted(servers, key=place)

    def test(self, servers: list[Server], quick: bool = False, time_all: bool = False) -> None:
        """``time_all`` measures the speed of every server, not just of the likeliest."""
        if self._cancel or self._process or not servers:
            return
        self.problem = ""
        self._service_timer.stop()  # This test already asks for what was just ticked.
        self._cancel = cancel = threading.Event()
        self._test_number += 1
        number = self._test_number
        self._testing, self._tested = list(servers), set()
        self._attempted.update(server.key for server in servers)
        options = tester.Options.from_settings(
            self.storage.settings, quick, () if quick else self.advanced.filters.wanted())
        if time_all:
            most = self.storage.settings.RANGES["speed_test_count"][1]
            options.speed_count = max(options.speed_count, min(most, len(servers)))

        def result(item) -> None:
            server, outcome = item
            if number != self._test_number:
                return  # From a test that was abandoned, perhaps to connect.
            self.storage.add_result(server.key, outcome)
            profile = self.storage.profiles.get(server.hostname)
            if server.source == sources.OWN and profile and outcome.country \
                    and profile.country != outcome.country:
                profile.country, self._moved = outcome.country, True
            self._tested.add(server.key)
            self._refresh_soon()

        def finished(_) -> None:
            if number == self._test_number:
                self._test_ended()

        started = time.monotonic()
        log.info("Testing %d servers", len(servers))
        Background(
            lambda report: tester.run(
                servers, options, lambda server, outcome: report((server, outcome)), cancel),
            lambda _: (log.info("Test took %.1f s", time.monotonic() - started), finished(_)),
            finished, result)
        self.refresh()

    def _test_ended(self) -> None:
        cancelled = self._cancel is not None and self._cancel.is_set()
        self._cancel = None
        self.storage.save_results()
        if self._moved:
            self._moved = False
            self.storage.save_profiles()
            self._lists[sources.OWN] = sources.own(self.storage)
            self._use_lists()
        late, self._late = self._late, False
        waiting, self._next = self._next, []
        if waiting:
            self._restart = self._choosing = False
            self.test(waiting)
        elif self._restart:
            self._restart = False
            if self._choosing:
                self._choosing = False
                self.choose_for_me()
            else:
                self._auto_test()
        elif self._choosing:
            self._choosing = False
            if not cancelled:
                self._connect_best(self._choose_from())
        elif late and not cancelled:
            self._auto_test()
        self.refresh()

    def cancel_test(self) -> None:
        self._choosing = False
        if self._cancel:
            self._cancel.set()
        self.refresh()

    def _abandon_test(self) -> None:
        """Stop listening to a test at once, because the network is about to change."""
        self._choosing = self._restart = False
        self._next = []
        if self._cancel:
            self._cancel.set()
            self._cancel = None
            self._test_number += 1
            self.storage.save_results()

    # -- choosing for the user ----------------------------------------------

    def _choose_from(self) -> list[Server]:
        if self.storage.settings.country:
            return self._in_country()
        # With no country chosen, anywhere but home is worth showing.
        home = self.home_address.country_code if self.home_address else ""
        servers = [s for s in self.servers
                   if s.country_code != home and s.key not in self.storage.settings.hidden]
        if not servers:
            return []

        def offers(server: Server) -> int:
            return sum(services.offered_in(s, server.country_code) for s in self._wanted())

        # Wanted services that exist only in some countries narrow that down.
        most = max(map(offers, servers))
        return [server for server in servers if offers(server) == most]

    def choose_for_me(self) -> None:
        """Choose and connect without asking anything else."""
        if self._process or self._choosing or not self._ready_to_connect():
            return
        servers, fresh = self._choose_from(), self._fresh_results()
        self.problem = ""
        if self._cancel:
            self._choosing = True  # The running test will end with a connection.
        elif self._rank(servers, fresh):
            self._connect_best(servers)
        else:
            self._choosing = True
            self.test(servers, quick=True)
        self.refresh()

    def _connect_best(self, servers: list[Server]) -> None:
        best = self._rank(self._connectable(servers), self._fresh_results())
        if best:
            self._start_connection(best[:self.storage.settings.fallback_attempts])
        else:
            self.problem = "No working server was found. Try again soon, or choose another country."
            self.refresh()

    def _connect_best_shown(self) -> None:
        if self._process or not self._ready_to_connect():
            return
        shown = list(self.advanced.model.rows)
        if self._rank(shown, self._fresh_results()):
            self._connect_best(shown)
        else:
            self.problem = "Test the servers first, so that the best one is known."
            self.refresh()
