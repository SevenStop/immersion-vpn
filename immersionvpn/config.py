"""Turn an untrusted OpenVPN or WireGuard profile into a minimal, known-safe one.

OpenVPN runs as administrator, and a profile can make it start other programs
(``up``, ``plugin``, ``script-security`` ...). So a downloaded profile is never
passed on: the few values we need are read, validated, and written into a
profile of our own.
"""
from __future__ import annotations

import base64
import binascii
import ipaddress
import re
from dataclasses import asdict, dataclass, fields, replace

CIPHERS = {
    "AES-128-CBC", "AES-192-CBC", "AES-256-CBC",
    "AES-128-GCM", "AES-192-GCM", "AES-256-GCM", "CHACHA20-POLY1305",
}
DIGESTS = {"SHA1", "SHA256", "SHA384", "SHA512"}
DEFAULT_DNS = ("8.8.8.8", "1.1.1.1")
MODERN_CIPHERS = ("AES-256-GCM", "AES-128-GCM")

_HOSTNAME = re.compile(r"(?=.{1,253}\Z)[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?\Z")
_PEM = re.compile(
    r"-----BEGIN ([A-Z ]+)-----\n(?:[A-Za-z0-9+/=]+\n)+-----END \1-----\Z"
)
_PEM_IN_TEXT = re.compile(r"-----BEGIN ([A-Z ]+)-----.*?-----END \1-----", re.S)


class ConfigError(ValueError):
    """The profile is missing something we need, or contains something odd."""


@dataclass(frozen=True)
class ServerConfig:
    host: str
    port: int
    proto: str  # "tcp" or "udp"
    cipher: str
    auth: str
    ca: str
    cert: str = ""
    key: str = ""
    # Only for servers that are not VPN Gate's:
    negotiate: bool = False  # Log in with a certificate or password, and agree on a cipher.
    needs_login: bool = False
    username: str = ""
    password: str = ""
    name: str = ""  # What the server's certificate must be called.
    static_kind: str = ""  # "tls-auth" or "tls-crypt".
    static_key: str = ""  # Hexadecimal.
    key_direction: str = ""  # "0", "1" or none.
    # For WireGuard, ``key`` is our private key and ``ca`` the server's public one.
    addresses: tuple[str, ...] = ()
    dns: tuple[str, ...] = ()
    psk: str = ""


def _pem(text: str, tag: str) -> str:
    block = re.search(rf"^<{tag}>\s*$(.*?)^</{tag}>\s*$", text, re.S | re.M)
    if not block:
        raise ConfigError(f"missing <{tag}>")
    items = []
    for match in _PEM_IN_TEXT.finditer(block[1]):
        item = "\n".join(line.strip() for line in match[0].splitlines() if line.strip())
        if not _PEM.match(item):
            raise ConfigError(f"malformed <{tag}>")
        items.append(item)
    if not items:
        raise ConfigError(f"empty <{tag}>")
    return "\n".join(items)


def _static_key(text: str, tag: str) -> str:
    block = re.search(rf"^<{tag}>\s*$(.*?)^</{tag}>\s*$", text, re.S | re.M)
    if not block:
        return ""
    body = re.search(r"-----BEGIN OpenVPN Static key V1-----(.*?)-----END", block[1], re.S)
    digits = "".join(body[1].split()).lower() if body else ""
    if not re.fullmatch(r"[0-9a-f]{512}", digits):
        raise ConfigError(f"malformed <{tag}>")
    return digits


def parse_config(text: str, personal: bool = False) -> ServerConfig:
    """``personal`` profiles come from the user or another service, and may need a login."""
    text = text.replace("\r\n", "\n")
    options: dict[str, list[str]] = {}
    for line in re.sub(r"^<(\w+)>.*?^</\1>", "", text, flags=re.S | re.M).splitlines():
        words = line.split()
        if words and words[0][0] not in "#;":
            options.setdefault(words[0], words[1:])

    remote = options.get("remote", [])
    if len(remote) < 2:
        raise ConfigError("missing remote")
    host, port_text = remote[0], remote[1]
    try:
        host = str(ipaddress.IPv4Address(host))
    except ValueError:
        if not _HOSTNAME.match(host):
            raise ConfigError("invalid host") from None
    if not (port_text.isascii() and port_text.isdigit() and 1 <= int(port_text) <= 65535):
        raise ConfigError("invalid port")

    if personal:
        _tidy_options(options)

    def choice(name: str, default: str, allowed: set[str]) -> str:
        value = (options.get(name) or [default])[0]
        if value.upper() not in allowed:
            raise ConfigError(f"unsupported {name}")
        return value.upper()

    return ServerConfig(
        host=host,
        port=int(port_text),
        proto=choice("proto", "udp", {"TCP", "UDP"}).lower(),
        cipher=choice("cipher", "AES-128-CBC", CIPHERS),
        auth=choice("auth", "SHA1", DIGESTS),
        ca=_pem(text, "ca"),
        **(_login(text, options) if personal else
           {"cert": _pem(text, "cert"), "key": _pem(text, "key")}),
    )


def _tidy_options(options: dict[str, list[str]]) -> None:
    """Bring the many ways to write a profile down to the one parse_config knows."""
    if {"tls-crypt-v2", "static-challenge", "pkcs12", "secret"} & set(options):
        raise ConfigError("unsupported way to log in")
    if (options.get("comp-lzo") or ["no"])[0] != "no" or options.get("compress"):
        raise ConfigError("unsupported compression")
    remote = options["remote"]
    proto = remote[2] if len(remote) > 2 else (options.get("proto") or ["udp"])[0]
    options["proto"] = [re.sub(r"[46]?(-client)?\Z", "", proto.lower())]
    listed = (options.get("data-ciphers") or options.get("ncp-ciphers") or [""])[0].split(":")
    options["cipher"] = [next(name for name in (
        *listed, *options.get("cipher", []), "AES-256-GCM") if name.upper() in CIPHERS)]


def _login(text: str, options: dict[str, list[str]]) -> dict:
    found: dict = {"negotiate": True, "needs_login": "auth-user-pass" in options}
    if re.search(r"^<(cert|key)>", text, re.M):
        found.update(cert=_pem(text, "cert"), key=_pem(text, "key"))
        if "ENCRYPTED" in found["key"]:
            raise ConfigError("the key has a password")
    elif "cert" in options or "key" in options:
        raise ConfigError("missing <cert>")  # They are in files of their own.
    login = re.search(r"^<auth-user-pass>\s*\n(.*?)^</auth-user-pass>", text, re.S | re.M)
    if login and len(lines := login[1].strip().splitlines()) == 2:
        found.update(needs_login=True, username=lines[0].strip(), password=lines[1].strip())
        _check_login(found["username"], found["password"])
    if not (found["needs_login"] or found.get("cert")):
        raise ConfigError("no way to log in")
    for kind in ("tls-auth", "tls-crypt"):
        if key := _static_key(text, kind):
            found.update(static_kind=kind, static_key=key)
        elif kind in options:
            raise ConfigError(f"missing <{kind}>")
    direction = (options.get("key-direction") or [""])[0]
    if direction in ("0", "1") and found.get("static_kind") == "tls-auth":
        found["key_direction"] = direction
    if wanted := options.get("verify-x509-name"):
        name = wanted[0].strip("'\"")
        # Ignoring a form we do not understand would be unsafe.
        if wanted[1:] != ["name"] or not _HOSTNAME.match(name):
            raise ConfigError("unsupported verify-x509-name")
        found["name"] = name
    return found


def _check_login(*texts: str) -> None:
    # A line break, or the end of the block it is written in, could add options to the profile.
    if any(not 0 < len(text) <= 256 or not text.isprintable() or text.strip().startswith("<")
           for text in texts):
        raise ConfigError("invalid user name or password")


def with_login(config: ServerConfig, username: str, password: str) -> ServerConfig:
    _check_login(username, password)
    return replace(config, username=username, password=password)


def _wg_key(text: str) -> str:
    try:
        if len(base64.b64decode(text, validate=True)) == 32:
            return text
    except (binascii.Error, ValueError):
        pass
    raise ConfigError("invalid WireGuard key")


def parse_wireguard(text: str) -> ServerConfig:
    """Read a WireGuard profile. Its commands, such as PostUp, are dropped."""
    values: dict[str, str] = {}
    section, peers = "", 0
    for line in text.replace("\r\n", "\n").splitlines():
        line = line.split("#", 1)[0].strip()
        if line.startswith("["):
            section = line.strip("[]").lower()
            peers += section == "peer"
        elif "=" in line:
            name, value = line.split("=", 1)
            name = f"{section}.{name.strip().lower()}"
            values[name] = ",".join(filter(None, (values.get(name), value.strip())))

    def many(name: str) -> list[str]:
        return [part for part in values.get(name, "").replace(" ", "").split(",") if part]

    if peers != 1:
        raise ConfigError("needs exactly one server")
    host, _, port = values.get("peer.endpoint", "").rpartition(":")
    if not (_HOSTNAME.match(host) and port.isascii() and port.isdigit()
            and 1 <= int(port) <= 65535):
        raise ConfigError("invalid endpoint")
    if "0.0.0.0/0" not in many("peer.allowedips"):
        raise ConfigError("not made for all traffic")
    try:
        addresses = tuple(str(ipaddress.ip_interface(part)) for part in many("interface.address"))
    except ValueError:
        raise ConfigError("invalid address") from None
    if not any("." in address for address in addresses):
        raise ConfigError("missing address")
    resolvers = []
    for part in many("interface.dns"):
        try:
            resolvers.append(str(ipaddress.ip_address(part)))
        except ValueError:
            pass  # A search domain.
    psk = values.get("peer.presharedkey", "")
    return ServerConfig(
        host=host, port=int(port), proto="wireguard", cipher="CHACHA20-POLY1305", auth="",
        ca=_wg_key(values.get("peer.publickey", "")),
        key=_wg_key(values.get("interface.privatekey", "")),
        addresses=addresses, dns=tuple(resolvers), psk=_wg_key(psk) if psk else "")


def to_plain(config: ServerConfig) -> dict:
    """The settings as plain values, to send to the helper."""
    return asdict(config)


def from_plain(data: dict) -> ServerConfig:
    """The opposite, checking every value again.

    The helper runs with administrator rights (see helper.py), so it trusts nothing it is
    sent. Each value must look exactly like what the readers above would have produced.
    """
    known = {field.name: field for field in fields(ServerConfig)}
    if not isinstance(data, dict) or set(data) - set(known):
        raise ConfigError("unknown setting")
    values = {name: tuple(value) if isinstance(value, list) else value
              for name, value in data.items()}
    try:
        config = ServerConfig(**values)
    except TypeError:
        raise ConfigError("missing setting") from None
    texts = [getattr(config, name) for name, field in known.items() if field.type == "str"]
    lists = [*config.addresses, *config.dns] if (
        type(config.addresses) is tuple and type(config.dns) is tuple) else [None]
    if any(type(text) is not str for text in (*texts, *lists)) or type(config.port) is not int \
            or type(config.negotiate) is not bool or type(config.needs_login) is not bool:
        raise ConfigError("wrong kind of value")

    def need(right: object, what: str) -> None:
        if not right:
            raise ConfigError(f"invalid {what}")

    need(_HOSTNAME.match(config.host), "host")
    need(1 <= config.port <= 65535, "port")
    need(config.cipher in CIPHERS, "cipher")
    if config.proto == "wireguard":
        for key in (config.ca, config.key, *([config.psk] if config.psk else [])):
            _wg_key(key)
        try:
            need(config.addresses and all(
                str(ipaddress.ip_interface(part)) == part for part in config.addresses), "address")
            need(all(str(ipaddress.ip_address(part)) == part for part in config.dns), "dns")
        except ValueError:
            raise ConfigError("invalid address") from None
        return config
    need(config.proto in ("tcp", "udp"), "proto")
    need(config.auth in DIGESTS, "auth")
    for block in (config.ca, config.cert, config.key):
        need(not block or all(
            _PEM.match(item) for item in re.split(r"(?<=-----)\n(?=-----BEGIN)", block)), "key")
    need(config.ca, "ca")
    if config.username or config.password:
        _check_login(config.username, config.password)
    need(not config.name or _HOSTNAME.match(config.name), "name")
    need(config.static_kind in ("", "tls-auth", "tls-crypt"), "static key")
    need(bool(config.static_kind) == bool(config.static_key), "static key")
    need(not config.static_key or re.fullmatch(r"[0-9a-f]{512}", config.static_key), "static key")
    need(config.key_direction in ("", "0", "1"), "key direction")
    return config


# Higher than any usual route, so that only what asks for the VPN's own address uses it.
APPS_METRIC = 9000


def build_wireguard(config: ServerConfig, *, leak_protection: bool = True,
                    dns: tuple[str, ...] = (), only_apps: bool = False,
                    ipv6: bool = True) -> str:
    """With all traffic allowed, WireGuard for Windows also blocks everything outside.

    ``only_apps`` leaves the computer's routes alone; see splittunnel.py. Without ``ipv6``
    this computer has none, and could not be given an address of that kind.
    """
    allowed = "0.0.0.0/0, ::/0" if leak_protection and not only_apps \
        else "0.0.0.0/1, 128.0.0.0/1"
    addresses = config.addresses
    if not ipv6:
        allowed = allowed.removesuffix(", ::/0")
        addresses = [address for address in addresses if ":" not in address]
    return "\n".join([
        "[Interface]", f"PrivateKey = {config.key}", f"Address = {', '.join(addresses)}",
        "Table = off" if only_apps else f"DNS = {', '.join(dns or config.dns or DEFAULT_DNS)}", "",
        "[Peer]", f"PublicKey = {config.ca}",
        *([f"PresharedKey = {config.psk}"] if config.psk else []),
        f"AllowedIPs = {allowed}", f"Endpoint = {config.host}:{config.port}",
        "PersistentKeepalive = 25", ""])


def build_config(
    config: ServerConfig, *, leak_protection: bool = True, windows: bool = True,
    handshake_only: bool = False, dns: tuple[str, ...] = (), only_apps: bool = False,
    ipv6: bool = True,
) -> str:
    """Write the profile OpenVPN will actually run.

    ``only_apps`` keeps the computer's own connection for everything that does not ask for
    the VPN's address; see splittunnel.py.

    ``handshake_only`` logs in to the server without creating a network adapter
    or touching routes, so it needs no administrator rights.

    Without ``ipv6`` this computer has none: nothing to protect, and an address of that kind
    could not be given to it.
    """
    leaves_ipv6 = leak_protection and ipv6
    ciphers = list(dict.fromkeys([*MODERN_CIPHERS, config.cipher]))
    lines = [
        "client",
        f"proto {config.proto}",
        f"remote {config.host} {config.port}",
        "nobind",
        "persist-key",
        "persist-tun",
        "remote-cert-tls server",
        *([f"verify-x509-name {config.name} name"] if config.name else []),
        f"auth {config.auth}",
        f"data-ciphers {':'.join(ciphers)}",
        f"data-ciphers-fallback {config.cipher}",
        "connect-timeout 10",
        "connect-retry 1 1",
        "connect-retry-max 8",
        # A full server refuses us, but a place often frees up moments later.
        "auth-retry nointeract",
        "script-security 1",
        "verb 3",
    ]
    if handshake_only:
        lines += [
            "dev null", "ifconfig-noexec", "route-noexec",
            # OpenVPN 2.7 would otherwise wait for the server's address and
            # routes to appear on an adapter that does not exist.
            'pull-filter ignore "ifconfig"',
            'pull-filter ignore "route"',
            'pull-filter ignore "redirect-gateway"',
            'pull-filter ignore "dhcp-option"',
            'pull-filter ignore "block-outside-dns"',
        ]
    else:
        lines += [
            "dev tun",
            # Servers usually ask for this too; ours replaces theirs.
            'pull-filter ignore "redirect-gateway"',
            *([f"route 0.0.0.0 0.0.0.0 vpn_gateway {APPS_METRIC}",
               'pull-filter ignore "dhcp-option"', 'pull-filter ignore "block-outside-dns"',
               *(["redirect-gateway ipv6 !ipv4"] if leaves_ipv6 else [])] if only_apps else [
                f"redirect-gateway def1{' ipv6' if leaves_ipv6 else ''}",
                # Used in addition to any resolver the server announces.
                *(f"dhcp-option DNS {ipaddress.IPv4Address(address)}"
                  for address in dns or DEFAULT_DNS)]),
        ]
        if leak_protection:
            # VPN Gate tunnels are IPv4 only. Without this, IPv6 traffic would
            # go around the VPN and show the user's real location.
            lines += [
                'pull-filter ignore "ifconfig-ipv6"',
                'pull-filter ignore "route-ipv6"',
            ]
            if ipv6:
                lines += ["ifconfig-ipv6 fd15:53b6:dead::2/64 fd15:53b6:dead::1", "block-ipv6"]
            if windows and not only_apps:
                lines.append("block-outside-dns")
    for tag in ("ca", "cert", "key"):
        if getattr(config, tag):
            lines += [f"<{tag}>", getattr(config, tag), f"</{tag}>"]
    if config.needs_login:
        lines += ["<auth-user-pass>", config.username, config.password, "</auth-user-pass>"]
    if config.static_key:
        digits = config.static_key
        if config.key_direction:
            lines.append(f"key-direction {config.key_direction}")
        lines += [f"<{config.static_kind}>", "-----BEGIN OpenVPN Static key V1-----",
                  *(digits[at:at + 32] for at in range(0, len(digits), 32)),
                  "-----END OpenVPN Static key V1-----", f"</{config.static_kind}>"]
    return "\n".join(lines) + "\n"
