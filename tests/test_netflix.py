import pytest

from immersionvpn import netcheck, netflix, web

HEAD = '<!doctype html><html lang="{}"><head><meta property="og:title" content="x"/>'
SHOWN = HEAD + '<meta property="og:video" content="https://v.test/a?b=1&amp;c=2"/>' \
               '</head><h1>x</h1><div data-uia="hero">'
HIDDEN = HEAD + '</head><div data-uia="locally-unavailable">Oh no!</div><div data-uia="hero">'


@pytest.mark.parametrize("status, path, page, available, region", [
    (200, "/jp-en/title/1", SHOWN.format("en-JP"), True, "JP"),
    (200, "/jp/title/1", HIDDEN.format("ja-JP"), False, "JP"),
    (200, "/title/1", SHOWN.format("en-US"), True, "US"),
    (200, "/title/1", SHOWN.format("en"), True, ""),
    (404, "/kr-en/title/1", "", False, "KR"),
    (403, "/title/1", "", False, ""),
    (429, "/title/1", "", None, ""),
    (503, "/jp/title/1", "", None, "JP"),
    (200, "/jp/title/1", "<html>Please confirm you are human", None, "JP"),
])
def test_read_page(status, path, page, available, region):
    found = netflix.read_page(status, path, page.encode())
    assert (found.available, found.region) == (available, region)
    assert found.clip == ("https://v.test/a?b=1&c=2" if available else "")


@pytest.mark.parametrize("licensed, original, status", [
    (SHOWN, SHOWN, netflix.FULL), (HIDDEN, SHOWN, netflix.ORIGINALS),
    (HIDDEN, HIDDEN, netflix.BLOCKED), ("", SHOWN, netflix.ERROR), (HIDDEN, "", netflix.ERROR),
])
def test_check_this_connection(monkeypatch, licensed, original, status):
    def get(url, headers=None, enough=None, **_):
        page = original if str(netflix.ORIGINAL_TITLE) in url else licensed
        return web.Page(200, url.replace("/title", "/jp-en/title"), page.format("en-JP").encode())

    monkeypatch.setattr(web, "get", get)
    assert netflix.check() == netflix.NetflixResult(status, "JP")


def test_check_without_internet(monkeypatch):
    def get(*_, **__):
        raise web.WebError("offline")

    monkeypatch.setattr(web, "get", get)
    assert netflix.check().status == netflix.ERROR
    assert netcheck.current_address() is None


def test_parse_trace():
    assert netcheck.parse_trace("fl=1\nip=192.0.2.1\nloc=JP\n") == \
        netcheck.PublicAddress("192.0.2.1", "JP")
    assert netcheck.parse_trace("nonsense") is None
