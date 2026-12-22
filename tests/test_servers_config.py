import pytest
from conftest import PEM, feed, profile, row

from immersionvpn.config import ConfigError, build_config, parse_config
from immersionvpn.servers import FeedError, parse_feed


def test_missing_numbers_do_not_hide_a_server():
    (server,) = parse_feed(feed(row(ping="-", speed="-")))
    assert server.speed_bps == 0


def test_bad_rows_are_skipped():
    good = parse_feed(feed("broken,row", row("ok"), row("bad", config="no profile here")))
    assert [server.hostname for server in good] == ["ok"]


@pytest.mark.parametrize("text", ["", "<html>blocked</html>", feed(), feed("a,b")])
def test_unusable_feed_is_reported(text):
    with pytest.raises(FeedError):
        parse_feed(text)


def test_dangerous_options_never_reach_openvpn():
    extra = "\r\n".join([
        "script-security 3", "up C:/evil.exe", "plugin evil.dll", "route-up evil",
        "management 0.0.0.0 1", "log C:/Windows/x", "config other.ovpn", "setenv A B",
    ])
    built = build_config(parse_config(profile(extra=extra)))
    assert "evil" not in built and "other.ovpn" not in built and "setenv" not in built
    assert "0.0.0.0" not in built and "Windows/x" not in built
    assert built.count("script-security") == 1 and "script-security 1" in built


@pytest.mark.parametrize("changes", [
    {"remote": "198.51.100.1 0"}, {"remote": "198.51.100.1 99999"}, {"remote": "host"},
    {"remote": "-evil 443"}, {"remote": "a;b 443"}, {"proto": "carrier-pigeon"},
    {"ca": "up evil.exe"}, {"ca": ""},
    {"ca": "-----BEGIN CERTIFICATE-----\r\nQUJD\r\nup evil.exe\r\n-----END CERTIFICATE-----"},
])
def test_invalid_profiles_are_rejected(changes):
    with pytest.raises(ConfigError):
        parse_config(profile(**changes))


def test_certificate_chain_is_kept():
    config = parse_config(profile(ca=PEM.format("CERTIFICATE") * 2))
    assert config.ca.count("BEGIN CERTIFICATE") == 2


def test_leak_protection_options():
    config = parse_config(profile())
    on, off = build_config(config), build_config(config, leak_protection=False)
    assert "block-ipv6" in on and "block-outside-dns" in on
    assert "block-ipv6" not in off and "block-outside-dns" not in off
    assert "block-outside-dns" not in build_config(config, windows=False)
    assert "dev null" in build_config(config, handshake_only=True)
