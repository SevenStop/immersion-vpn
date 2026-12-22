"""Which servers the filters of the advanced view let through."""
import time

import pytest
from conftest import feed, row

from immersionvpn.advanced import cell_text
from immersionvpn.filters import UNTESTED, Filters
from immersionvpn.servers import parse_feed
from immersionvpn.storage import BROKEN, FULL_UP, OFFLINE, OK, TestResult

@pytest.fixture
def server():
    return parse_feed(feed(row("vpn1", "198.51.100.1")))[0]


def result(status=OK, **more):
    return TestResult(time.time(), status, 50, **more)


WORKS = {"netflix": ["full", "JP"], "disney": ["full", "JP"], "unext": ["blocked", ""]}


@pytest.mark.parametrize("filters, passes", [
    (Filters(), True),
    (Filters(services=["netflix", "disney"]), True),
    (Filters(services=["netflix", "unext"]), False),
    (Filters(services=["netflix", "unext"], any_service=True), True),
    (Filters(services=["unext"], any_service=True), False),
    (Filters(services=["kbs"]), False),  # Never tested there.
    (Filters(min_speed=20), True),
    (Filters(min_speed=21), False),
    (Filters(max_ping=50), True),
    (Filters(max_ping=49), False),
    (Filters(min_record=75), True),
    (Filters(min_record=76), False),
    (Filters(same_country=True), True),
    (Filters(statuses=[OFFLINE, OK]), True),
    (Filters(statuses=[OFFLINE]), False),
    (Filters(statuses=[UNTESTED]), False),
])
def test_conditions_about_the_test(server, filters, passes):
    found = result(services=WORKS, speed=20.0, country="JP", good=3, tried=4)
    assert filters.passes(server, found) is passes


def test_servers_without_a_result(server):
    assert Filters().passes(server, None) and Filters(statuses=[UNTESTED]).passes(server, None)
    for strict in (Filters(min_speed=1), Filters(max_ping=1), Filters(min_record=1),
                   Filters(same_country=True), Filters(services=["netflix"]),
                   Filters(services=["netflix"], any_service=True)):
        assert not strict.passes(server, None) and strict.unanswered(server, None)
    assert not Filters().passes(server, result(OFFLINE))
    assert not Filters().passes(server, result(BROKEN))
    assert Filters().passes(server, result(FULL_UP))
    assert Filters(hide_unusable=False).passes(server, result(OFFLINE))
    assert Filters(statuses=[OFFLINE]).passes(server, result(OFFLINE))


def test_only_open_questions_are_worth_a_test(server):
    found = result(services=WORKS)
    assert not Filters(services=["unext"]).unanswered(server, found)
    assert Filters(services=["fod"]).unanswered(server, found)
    assert not Filters(services=["kbs"]).unanswered(server, found)  # Not a Korean server.
    assert Filters(min_speed=5).unanswered(server, found)


@pytest.mark.parametrize("search, fits", [
    ("", True), ("VPN1", True), ("vpn1 198.51", True), ("vpn1 nowhere", False),
    ("-nowhere", True), ("vpn1 -198.51", False), ("-", False), ("203.0.113.9", True),
])
def test_search(server, search, fits):
    assert Filters().fits(server, result(address="203.0.113.9"), search=search) is fits


def test_conditions_about_the_server(server):
    assert Filters(countries=["KR", server.country_code]).fits(server, None)
    assert not Filters(countries=["KR"]).fits(server, None)
    assert Filters(protocol=server.config.proto).fits(server, None)
    assert not Filters(protocol="udp" if server.config.proto == "tcp" else "tcp").fits(server, None)
    assert not Filters(favourites=True).fits(server, None)
    assert Filters(favourites=True).fits(server, None, favourite=True)


def test_saved_filters_survive_and_damaged_ones_do_no_harm():
    filters = Filters(countries=["JP"], services=["netflix"], any_service=True, min_speed=10,
                      statuses=[OK], protocol="udp", favourites=True)
    assert Filters.load(filters.save()) == filters
    assert filters.count_more() == 3
    assert Filters.load({}) == Filters()
    assert Filters.load({
        "countries": [3, "JP"], "services": ["gone", {}, "netflix"], "statuses": "ok",
        "min_speed": -4, "max_ping": 10 ** 9, "max_users": True, "min_record": "50",
        "protocol": "icmp", "any_service": 1, "unknown": 1,
    }) == Filters(countries=["JP"], services=["netflix"], max_ping=5000)


def test_failed_checks_are_not_shown_as_unusable_services(server):
    failed = result(services={"fod": ["error", ""], "unext": ["error", ""]})
    assert cell_text("local", server, failed, False) == "Test failed"
    failed.services["fod"] = ["full", ""]
    assert cell_text("local", server, failed, False) == "1/2"
