import ast
import dataclasses
import hashlib
import json
import re
import string
import time
from pathlib import Path

import pytest
from conftest import HEADER, row
from PyQt6 import QtCore

from immersionvpn import countries, engine, i18n, programs, services, storage, web
from immersionvpn.dialogs import parse_dns
from immersionvpn.servers import FeedError, download_feed, parse_feed, split_feed
from immersionvpn.storage import OFFLINE, OK, Storage, TestResult

ROOT = Path(__file__).parent.parent


def test_round_trip_and_expiry(tmp_path):
    kept = Storage(tmp_path)
    kept.settings.country = "JP"
    kept.settings.favourites.append("a")
    kept.add_result("a", TestResult(time.time(), OK, 12, speed=30.5))
    kept.add_result("old", TestResult(1.0, OK, 12))
    kept.save_settings()
    kept.save_results()
    again = Storage(tmp_path)
    assert again.settings.country == "JP" and again.settings.favourites == ["a"]
    assert again.results["a"].ping == 12 and again.results["a"].speed == 30.5
    assert "old" not in again.results


def test_damaged_files_are_survived(tmp_path):
    (tmp_path / "settings.json").write_text(json.dumps({
        "parallel_tests": 9999, "services": ["disney", 7], "leak_protection": "no", "unknown": 1, "theme": "pink",
        "favourites": ["a", 3], "language": "xx"}))
    (tmp_path / "results.json").write_text("{broken")
    (tmp_path / "servers.json").write_text('{"header": 5, "rows": []}')
    damaged = Storage(tmp_path)
    assert damaged.settings.parallel_tests == 128 and damaged.settings.leak_protection is True
    assert damaged.settings.theme == damaged.settings.language == ""
    assert damaged.settings.services == ["disney"]
    assert damaged.settings.favourites == ["a"] and damaged.results == {}
    assert damaged.load_listed() == ""


def test_older_files_are_understood(tmp_path):
    (tmp_path / "results.json").write_text(json.dumps(
        {"vpn1|1.2.3.4": {"ping": 5, "ping_time": time.time(), "netflix": "full"}}))
    (tmp_path / "settings.json").write_text('{"country": "Japan", "netflix_test_count": 5}')
    old = Storage(tmp_path)
    assert old.results == {} and old.settings.country == "Japan"
    # Version 0.3 knew only Netflix.
    (tmp_path / "results.json").write_text(json.dumps(
        {"vpn1|1.2.3.4": {"time": time.time(), "status": OK, "netflix": "full", "region": "JP"}}))
    (tmp_path / "settings.json").write_text('{"test_netflix": true, "language": "ja"}')
    old = Storage(tmp_path)
    assert old.results["vpn1|1.2.3.4"].services == {} and old.settings.language == "ja"
    assert old.settings.services == ["netflix", "disney", "prime"]


def test_service_answers_are_kept_and_checked(tmp_path):
    kept = Storage(tmp_path)
    kept.add_result("a", TestResult(time.time(), OK, services={"disney": ["full", "JP"]}))
    kept.save_results()
    saved = json.loads((tmp_path / "results.json").read_text())
    saved["a"]["services"].update(netflix="full", prime=["country", 5])
    (tmp_path / "results.json").write_text(json.dumps(saved))
    assert Storage(tmp_path).results["a"].services == {"disney": ["full", "JP"]}


def test_track_record_counts_each_test_once(tmp_path):
    kept = Storage(tmp_path)
    kept.add_result("a", TestResult(time=1, status=OK))
    kept.add_result("a", TestResult(time=1, status=OK, speed=9))  # The speed came later.
    kept.add_result("a", TestResult(time=2, status=OFFLINE))
    assert (kept.results["a"].good, kept.results["a"].tried) == (1, 2)


def test_recent_servers_are_remembered(tmp_path, monkeypatch):
    kept = Storage(tmp_path)
    header, rows = split_feed("\n".join([HEADER, row("vpn1", "198.51.100.1")]))
    kept.merge_listed(header, rows)
    header, rows = split_feed("\n".join([HEADER, row("vpn2", "198.51.100.2")]))
    merged = kept.merge_listed(header, rows)
    assert {s.hostname for s in parse_feed(merged)} == {"vpn1", "vpn2"}
    assert {s.hostname for s in parse_feed(kept.load_listed())} == {"vpn1", "vpn2"}
    later = time.time() + storage.LISTED_LIFETIME + 5
    monkeypatch.setattr(storage.time, "time", lambda: later)
    assert {s.hostname for s in parse_feed(kept.merge_listed(header, rows))} == {"vpn2"}


def test_a_login_page_does_not_replace_the_list(monkeypatch):
    monkeypatch.setattr(web, "get", lambda *a, **k: web.Page(200, "", b"<html>Welcome!"))
    with pytest.raises(FeedError):
        download_feed()


def test_portable_version_keeps_data_beside_itself(tmp_path, monkeypatch):
    monkeypatch.setattr(storage.sys, "frozen", True, raising=False)
    monkeypatch.setattr(storage.sys, "executable", str(tmp_path / "ImmersionVPN-Portable.exe"))
    assert storage.data_dir() == tmp_path / "ImmersionVPN-Data"
    monkeypatch.setattr(storage.sys, "executable", str(tmp_path / "ImmersionVPN.exe"))
    assert storage.data_dir() != tmp_path / "ImmersionVPN-Data"


def _texts():
    """Every text the code asks to translate."""
    for path in (ROOT / "immersionvpn").glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (isinstance(node, ast.Call)
                    and getattr(node.func, "attr", getattr(node.func, "id", "")) in ("tr", "N_")
                    and node.args and isinstance(node.args[0], ast.Constant)):
                yield node.args[0].value


OTHERS = [code for code in storage.LANGUAGES if code not in ("", "en")]


@pytest.mark.parametrize("language", OTHERS)
def test_everything_is_translated(language):
    names = {service.name for service in services.ALL.values()}
    spoken = {reason for _, reason in engine._REASONS} | {engine.LOST}
    for path in (ROOT / "immersionvpn").glob("*.py"):
        spoken |= set(re.findall(r'self\.problem = "([^"]+)"', path.read_text(encoding="utf-8")))
    texts = set(i18n.load(language)["texts"])
    assert not (set(_texts()) | spoken) - texts - {"★", "–", ""} - names
    unused = texts - set(_texts()) - spoken
    assert unused <= {"The server took too long to respond.", "OpenVPN stopped unexpectedly."}


@pytest.mark.parametrize("language", OTHERS)
def test_translations_keep_their_blanks(language):
    def blanks(text):
        return {name for _, name, _, _ in string.Formatter().parse(text) if name}

    for english, other in i18n.load(language)["texts"].items():
        assert other.strip() == other and other, english
        assert blanks(english) == blanks(other), english
        assert english.count("\n") == other.count("\n"), english
    assert set(i18n.load(language)["countries"]) == set(i18n.load("en")["countries"])
    assert all(i18n.load(language)["countries"].values())


def test_every_language_file_can_be_chosen():
    assert {path.stem for path in i18n.FOLDER.glob("*.json")} == set(storage.LANGUAGES) - {""}


@pytest.mark.parametrize("wanted, language", [
    (["ja-JP"], "ja"), (["de-AT", "en"], "de"), (["pt-BR"], "pt"), (["zh-Hant-HK"], "zh_TW"),
    (["zh_TW"], "zh_TW"), (["zh-Hans-CN"], "zh_CN"), (["fi-FI", "fr-FR"], "fr"), (["fi"], "en"),
])
def test_follows_the_computers_language(monkeypatch, wanted, language):
    class System:
        @staticmethod
        def uiLanguages():
            return wanted

    monkeypatch.setattr(QtCore.QLocale, "system", lambda: System)
    assert i18n.system_language() == language


def test_country_names():
    i18n.set_language("ja")
    assert countries.name("JP") == "日本"
    i18n.set_language("en")
    assert countries.name("kr") == "South Korea"
    assert countries.name("XX", "Somewhere") == "Somewhere"


def test_dns_setting():
    assert parse_dns("9.9.9.9, 1.1.1.1") == ("9.9.9.9", "1.1.1.1") and parse_dns(" ") == ()
    for bad in ("example.com", "1.1.1.1\nup evil", "1.1.1.1 2.2.2.2 3.3.3.3"):
        with pytest.raises(ValueError):
            parse_dns(bad)


def test_only_the_expected_openvpn_is_run(monkeypatch):
    started = []
    monkeypatch.setattr(programs.subprocess, "run", lambda *a, **k: started.append(a))
    monkeypatch.setattr(web, "get", lambda *a, **k: web.Page(200, "", b"not openvpn"))
    with pytest.raises(programs.SetupError):
        programs.install(programs.OPENVPN)
    assert not started

    class Ended:
        returncode = 0

    body = b"the real one"
    right = dataclasses.replace(programs.OPENVPN, sha256=hashlib.sha256(body).hexdigest())
    monkeypatch.setattr(web, "get", lambda *a, **k: web.Page(200, "", body))
    monkeypatch.setattr(programs.subprocess, "run",
                        lambda *a, **k: started.append(a) or Ended)
    programs.install(right)
    assert started


def test_app_and_installer_agree_about_openvpn():
    script = (ROOT / "packaging" / "installer.iss").read_text(encoding="utf-8")
    assert programs.OPENVPN.url in script and programs.OPENVPN.sha256 in script


def test_a_corrected_clock_does_not_hide_what_was_just_tested(tmp_path):
    now = time.time()
    storage = Storage(tmp_path)
    for name, moment in (("soon", now + 20), ("wrong", now + 4000), ("now", now), ("old", now - 700)):
        storage.add_result(name, TestResult(moment, OK))
    assert [name for name, result in storage.results.items() if result.fresh] == ["soon", "now"]
    storage.save_results()
    assert set(Storage(tmp_path).results) == {"soon", "now", "old"}
