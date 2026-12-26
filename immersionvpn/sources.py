"""Where servers come from, besides VPN Gate's own list.

VPNBook and Riseup are off until the user turns them on. What they send is read
like any other profile: only checked values are used (see config.py).
"""
from __future__ import annotations

import html
import json
import logging
import random
import re
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, replace

from . import tor, web
from .config import ConfigError, parse_config, parse_wireguard, with_login
from .i18n import N_
from .servers import FeedError, Server, download_feed, parse_feed, split_feed
from .storage import Profile, Storage

log = logging.getLogger(__name__)

GATE, BOOK, RISEUP, OWN = "vpngate", "vpnbook", "riseup", "own"


@dataclass(frozen=True)
class Source:
    key: str
    name: str
    about: str
    website: str


OPTIONAL = (
    Source(BOOK, "VPNBook", N_(
        "Free servers in the United States, Canada, the United Kingdom, Germany and France, paid "
        "for by advertisements and donations. Streaming services often recognise them."),
        "https://www.vpnbook.com/"),
    Source(RISEUP, "Riseup", N_(
        "A non-profit group that says it does not log your address. Servers in France, the "
        "Netherlands, Canada and the United States. It lives from donations, so please give "
        "something if you use it."),
        "https://riseup.net/vpn"),
)
TOR = Source("tor", "Tor", N_(
    "Opens a separate browser window that goes through Tor. Slow, and most streaming services "
    "refuse it. For strong anonymity, use Tor Browser from its website."), tor.WEBSITE)
# These give everyone with a free account a WireGuard profile, which can be imported.
WITH_ACCOUNT = (
    Source("proton", "Proton VPN", N_(
        "A company that runs its own servers and says it keeps no logs. Choose “WireGuard” and "
        "“Windows” on its page. Free accounts have few countries to choose from."),
        "https://account.protonvpn.com/downloads"),
    Source("urnetwork", "URnetwork", N_(
        "Uses other people's home connections. A free account can have one profile. If you also "
        "install its own app, others may use your connection too."),
        "https://ur.io/app/proxies"),
)
# This cannot be built in without an agreement with its makers.
ELSEWHERE = (
    Source("psiphon", "Psiphon", N_("Made to get around censorship. Lets you choose a country."),
           "https://psiphon.ca/en/download.html"),
)
NAMES = {GATE: "VPN Gate", **{s.key: s.name for s in OPTIONAL}, OWN: N_("My profiles")}

MIRRORS_URL = "https://www.vpngate.net/en/sites.aspx"
MIRRORS_ASKED = 4
MIRROR_PAUSE = 30 * 60
MIRROR_REFUSED_PAUSE = 24 * 60 * 60
_EVERY = "*"

_COUNTRIES = {"us": "US", "ca": "CA", "uk": "GB", "de": "DE", "fr": "FR", "pl": "PL"}
_RISEUP = "https://api.black.riseup.net/3/"


def _page(url: str, timeout: float = 15) -> str:
    page = web.get(url, timeout=timeout)
    if page.status != 200:
        raise web.WebError(f"{url} answered {page.status}")
    return page.text


# -- VPN Gate ---------------------------------------------------------------

def gate(storage: Storage) -> list[Server]:
    return parse_feed(storage.merge_listed(*split_feed(download_feed())))


def mirrors(storage: Storage) -> list[Server]:
    """Servers from some of VPN Gate's mirror sites, which each list about 80 others.

    Volunteers run the mirrors, and refuse those who ask too much. So each is asked
    once, never two of the same network, and no more than now and then.
    """
    sites, rests = storage.load_mirrors()
    if _EVERY in rests:
        return []
    try:
        sites = sorted(set(re.findall(r"http://[\w.-]+:\d{1,5}/", _page(MIRRORS_URL)))) or sites
    except web.WebError as error:
        log.warning("Mirrors: using the sites known from before: %s", error)
    networks: dict[str, list[str]] = {}
    for site in sites:
        if (name := _network(site)) not in rests:
            networks.setdefault(name, []).append(site)
    chosen = random.sample(sorted(networks), min(MIRRORS_ASKED, len(networks)))
    now = time.time()
    rests.update(dict.fromkeys([_EVERY, *chosen], now + MIRROR_PAUSE))
    storage.save_mirrors(sites, rests)  # First, so that a crash cannot lead to asking again.
    remembered = storage.load_listed()
    if not chosen or not remembered:
        return []
    header, _ = split_feed(remembered)
    # These came over plain HTTP from a stranger. VPN Gate signs all of its servers
    # with one authority, so any other server does not belong in this list.
    known = {server.config.ca for server in parse_feed(remembered)}
    rows: dict[str, str] = {}
    with ThreadPoolExecutor(len(chosen)) as pool:
        jobs = {pool.submit(_ask_mirror, random.choice(networks[name])): name for name in chosen}
        for job in as_completed(jobs):
            try:
                text = job.result()
                if split_feed(text)[0] != header:
                    raise FeedError("another kind of list")
                genuine = {server.key for server in parse_feed(text) if server.config.ca in known}
                rows.update({key: row for key, row in split_feed(text)[1].items() if key in genuine})
            except _Declined as error:
                rests[jobs[job]] = now + MIRROR_REFUSED_PAUSE
                log.warning("Mirror: %s", error)
            except (web.WebError, FeedError) as error:
                log.warning("Mirror: %s", error)
    storage.save_mirrors(sites, rests)
    log.info("%d mirrors listed %d servers", len(chosen), len(rows))
    return parse_feed(storage.merge_listed(header, rows, replace=False)) if rows else []


class _Declined(web.WebError):
    """A mirror does not want to be asked."""


def _network(site: str) -> str:
    """Neighbouring addresses probably belong to the same volunteer."""
    host = site.split("//")[1].split(":")[0]
    return ".".join(host.split(".")[:2]) if re.fullmatch(r"[\d.]+", host) else host


def _ask_mirror(site: str) -> str:
    # Asked for a compressed list, mirrors start to answer but never finish.
    # What a slow one has sent after 20 seconds is of use too.
    late = time.monotonic() + 20
    page = web.get(site + "api/iphone/", {"Accept-Encoding": "identity"}, timeout=12,
                   enough=lambda _: time.monotonic() > late)
    if page.status != 200:
        raise _Declined(f"{site} answered {page.status}")
    return page.text


# -- the others -------------------------------------------------------------

def _server(source: str, name: str, ip: str, code: str, config, country: str = "") -> Server:
    return Server(
        hostname=name, ip=ip, country=country or code, country_code=code, score=0, speed_bps=0,
        sessions=0, uptime_ms=0, total_users=0, log_policy="", operator=NAMES[source], message="",
        config=config, source=source)


def vpnbook() -> list[Server]:
    text = re.sub(r"(?s)<(script|style).*?</\1>", " ", _page("https://www.vpnbook.com/freevpn"))
    text = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", text)))
    names = sorted(set(re.findall(r"\b([a-z]{2}\d{1,4})\.vpnbook\.com (?:Online )?OpenVPN", text)))
    login = re.search(r"Username: (\S+?)\. Password: (\S+?)\. ", text)
    names = [name for name in names if name[:2] in _COUNTRIES]
    if not names or not login:
        raise web.WebError("VPNBook's page has changed")
    # Their profiles differ only in the server's name. Over TCP, some carry no traffic.
    profile = parse_config(_page("https://www.vpnbook.com/api/openvpn"
                                 f"?hostname={names[0]}.vpnbook.com&protocol=udp25000"), personal=True)
    profile = with_login(profile, login[1], login[2])
    return [_server(BOOK, name, f"{name}.vpnbook.com", _COUNTRIES[name[:2]],
                    replace(profile, host=f"{name}.vpnbook.com")) for name in names]


def riseup() -> list[Server]:
    listed = json.loads(_page(_RISEUP + "config/eip-service.json"))
    authority = _page("https://black.riseup.net/ca.crt").strip()
    own = _page(_RISEUP + "cert")  # Anonymous, and valid for about a month.

    def part(kind: str) -> str:
        found = re.search(
            rf"-----BEGIN ([A-Z ]*{kind})-----.*?-----END \1-----", own, re.S)
        if not found:
            raise ConfigError(f"missing {kind}")
        return found[0]

    options, places = listed["openvpn_configuration"], listed["locations"]
    servers = []
    for item in listed["gateways"]:
        try:
            way = next(t for t in item["capabilities"]["transport"] if t["type"] == "openvpn")
            port = "1194" if "1194" in way["ports"] else way["ports"][0]
            config = parse_config(
                f"remote {item['ip_address']} {port}\nproto udp\ncipher {options['cipher']}\n"
                f"auth {options['auth']}\n<ca>\n{authority}\n</ca>\n"
                f"<cert>\n{part('CERTIFICATE')}\n</cert>\n<key>\n{part('PRIVATE KEY')}\n</key>\n",
                personal=True)
            servers.append(_server(RISEUP, item["host"].split(".")[0], item["ip_address"],
                                   places[item["location"]]["country_code"], config))
        except (KeyError, IndexError, StopIteration, ConfigError) as error:
            log.warning("Riseup: ignoring a server: %r", error)
    if not servers:
        raise web.WebError("Riseup listed no usable servers")
    return servers


def own(storage: Storage) -> list[Server]:
    servers = []
    for name, profile in storage.profiles.items():
        try:
            config = read_profile(profile)
        except ConfigError as error:
            log.warning("Profile %s: %s", name, error)
            continue
        servers.append(replace(
            _server(OWN, name, config.host, profile.country, config), operator=""))
    return servers


def read_profile(profile: Profile):
    """Read anew each time, so that a changed file can never reach OpenVPN unchecked."""
    if re.search(r"^\s*\[Interface\]", profile.text, re.M | re.I):
        return parse_wireguard(profile.text)
    config = parse_config(profile.text, personal=True)
    if config.needs_login and profile.username:
        config = with_login(config, profile.username, profile.password)
    return config


# -- all together -----------------------------------------------------------

def collect(storage: Storage, report: Callable[[tuple[str, list[Server]]], None]) -> None:
    """Ask every source that is turned on, and report each list as it arrives.

    Raises FeedError if VPN Gate gave nothing. The others only leave a note.
    """
    chosen = storage.settings.sources
    asked = {"vpngate": lambda: gate(storage), BOOK: vpnbook, RISEUP: riseup}
    trouble = None
    with ThreadPoolExecutor(len(asked)) as pool:
        jobs = {pool.submit(work): key for key, work in asked.items()
                if key == GATE or key in chosen}
        for job in as_completed(jobs):
            key = jobs[job]
            try:
                report((key, job.result()))
            except FeedError as error:
                trouble = error
            except Exception as error:  # Another site's surprise must not hide VPN Gate.
                log.warning("%s: %r", key, error)
    if storage.settings.use_mirrors:
        try:
            if servers := mirrors(storage):
                report((GATE, servers))
                trouble = None
        except Exception as error:
            log.warning("Mirrors: %r", error)
    if trouble:
        raise trouble
