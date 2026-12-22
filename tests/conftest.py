import base64
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

from immersionvpn.servers import parse_feed

PEM = "-----BEGIN {0}-----\r\nQUJDREVG\r\nR0hJSg==\r\n-----END {0}-----\r\n"
HEADER = (
    "#HostName,IP,Score,Ping,Speed,CountryLong,CountryShort,NumVpnSessions,Uptime,"
    "TotalUsers,TotalTraffic,LogType,Operator,Message,OpenVPN_ConfigData_Base64"
)


def profile(remote="198.51.100.1 443", proto="tcp", extra="", ca=PEM.format("CERTIFICATE")):
    return (
        f"# comment\r\ndev tun\r\nproto {proto}\r\nremote {remote}\r\n"
        f"cipher AES-128-CBC\r\nauth SHA1\r\n;http-proxy x\r\n{extra}\r\n"
        f"<ca>\r\n{ca}\r\n</ca>\r\n"
        f"<cert>\r\n{PEM.format('CERTIFICATE')}\r\n</cert>\r\n"
        f"<key>\r\n{PEM.format('RSA PRIVATE KEY')}\r\n</key>\r\n"
    )


def row(name="vpn1", ip="198.51.100.1", country="Japan", code="JP", ping="10",
        speed="50000000", config=None):
    encoded = base64.b64encode((config or profile(f"{ip} 443")).encode()).decode()
    return (f"{name},{ip},100,{ping},{speed},{country},{code},5,7200000,9,9,2weeks,"
            f"{name} owner,,{encoded}")


def feed(*rows):
    return "\r\n".join(["*vpn_servers", HEADER, *rows, "*", ""])


@pytest.fixture
def servers():
    return parse_feed(feed(
        row("vpn1", "198.51.100.1"),
        row("vpn2", "198.51.100.2", "Korea Republic of", "KR"),
        row("vpn3", "198.51.100.3", speed="90000000"),
        row("vpn4", "198.51.100.4", speed="1000000"),
    ))
