"""Windows' own firewall platform, used directly while some apps go around the VPN.

A rule of Windows Firewall blocks an app whatever the driver of splittunnel.py says about it.
So while chosen apps may leave outside the VPN, the kill switch is a ``Wall`` instead, in the
same place as the driver: there, what the driver allows is allowed, and the wall decides
about everything else.

Nothing here is written to disk. It outlives this program, but not a restart of the computer.
Windows only, with administrator rights.
"""
from __future__ import annotations

import ctypes
import ipaddress
import logging
import uuid
from collections.abc import Iterable, Iterator

log = logging.getLogger(__name__)

# Fixed names: what a crash leaves is used again next time.
APPS, NAMES = (uuid.UUID("5c0d9e5a-7f6b-4c1e-9b0e-3a4f1d2c6b71"),
               uuid.UUID("5c0d9e5a-7f6b-4c1e-9b0e-3a4f1d2c6b72"))
KEYS = APPS.bytes_le + NAMES.bytes_le  # As the driver wants them.
_WALL = [uuid.uuid5(APPS, f"wall {number}") for number in range(6)]

_CONNECT_V4 = uuid.UUID("c38d57d1-05a7-4c33-904f-7fbceee60e82")
LOCAL, REMOTE, PORT = (uuid.UUID("d9ee00de-c1ef-4617-bfe3-ffd8f5a08957"),
                       uuid.UUID("b235ae9a-1d64-49b8-a44c-5ff3d9095045"),
                       uuid.UUID("c35a604d-d22b-4e1a-91b4-68f674ee674b"))
_BLOCK, _PERMIT = 0x1001, 0x1002
_EXISTS, _NO_FILTER, _NO_LAYER, _IN_USE = 0x80320009, 0x80320003, 0x80320007, 0x8032000A


class _Guid(ctypes.Structure):
    _fields_ = [("raw", ctypes.c_ubyte * 16)]


class _Text(ctypes.Structure):
    _fields_ = [("name", ctypes.c_wchar_p), ("description", ctypes.c_wchar_p)]


class _Session(ctypes.Structure):
    _fields_ = [("key", _Guid), ("text", _Text), ("flags", ctypes.c_uint32),
                ("wait", ctypes.c_uint32), ("process", ctypes.c_uint32),
                ("sid", ctypes.c_void_p), ("user", ctypes.c_wchar_p), ("kernel", ctypes.c_int)]


class _Blob(ctypes.Structure):
    _fields_ = [("size", ctypes.c_uint32), ("data", ctypes.c_void_p)]


class _Sublayer(ctypes.Structure):
    _fields_ = [("key", _Guid), ("text", _Text), ("flags", ctypes.c_uint32),
                ("provider", ctypes.c_void_p), ("data", _Blob), ("weight", ctypes.c_uint16)]


class _Network(ctypes.Structure):
    _fields_ = [("address", ctypes.c_uint32), ("mask", ctypes.c_uint32)]


class _Value(ctypes.Structure):
    """``value`` is a small number, or where a larger thing is."""
    _fields_ = [("kind", ctypes.c_uint32), ("value", ctypes.c_uint64)]


class _Condition(ctypes.Structure):
    _fields_ = [("field", _Guid), ("match", ctypes.c_uint32), ("value", _Value)]


class _Filter(ctypes.Structure):
    _fields_ = [("key", _Guid), ("text", _Text), ("flags", ctypes.c_uint32),
                ("provider", ctypes.c_void_p), ("data", _Blob), ("layer", _Guid),
                ("sublayer", _Guid), ("weight", _Value), ("count", ctypes.c_uint32),
                ("conditions", ctypes.POINTER(_Condition)), ("action", ctypes.c_uint32),
                ("callout", _Guid), ("context", ctypes.c_uint64 * 2),
                ("reserved", ctypes.c_void_p), ("number", ctypes.c_uint64),
                ("effective", _Value)]


def _guid(key: uuid.UUID) -> _Guid:
    return _Guid.from_buffer_copy(key.bytes_le)


def wall(servers: Iterable[str], tunnel: str, nearby: Iterable[str]
         ) -> Iterator[tuple[int, list[tuple[uuid.UUID, str | int]]]]:
    """What the wall is made of: an action, and what it applies to. The last that fits decides.

    The same as the rules in killswitch.py. Several values for one thing mean any of them.
    """
    yield _BLOCK, []
    yield _PERMIT, [(REMOTE, network) for network in nearby]
    # Not even at the home router, which would pass names on to the internet provider.
    yield _BLOCK, [(PORT, 53), (PORT, 853)]
    yield _PERMIT, [(LOCAL, "127.0.0.0/8"), *([(LOCAL, f"{tunnel}/32")] if tunnel else [])]
    if servers := list(servers):
        yield _PERMIT, [(REMOTE, f"{server}/32") for server in servers]


class Layers:
    """Two places for filters: the driver's own, and one it needs for looking up names."""

    def __init__(self):
        self._api = ctypes.WinDLL("fwpuclnt")
        self._engine = ctypes.c_void_p()
        by_windows = 10
        session = _Session(text=_Text("Immersion VPN", None))
        self._check(self._api.FwpmEngineOpen0(
            None, by_windows, None, ctypes.byref(session), ctypes.byref(self._engine)))

    @staticmethod
    def _check(code: int, *fine: int) -> None:
        if code & 0xFFFFFFFF not in (0, *fine):
            raise OSError(f"firewall platform error {code & 0xFFFFFFFF:#x}")

    def __enter__(self) -> Layers:
        return self

    def __exit__(self, *_) -> None:
        self._api.FwpmEngineClose0(self._engine)

    def add(self) -> None:
        for key, name in (APPS, "Immersion VPN apps"), (NAMES, "Immersion VPN apps, names"):
            layer = _Sublayer(key=_guid(key), text=_Text(name, None), weight=0xFFFF)
            self._check(self._api.FwpmSubLayerAdd0(self._engine, ctypes.byref(layer), None),
                        _EXISTS)

    def remove(self) -> None:
        """Except what the driver or a wall still needs."""
        for key in APPS, NAMES:
            self._check(self._api.FwpmSubLayerDeleteByKey0(
                self._engine, ctypes.byref(_guid(key))), _NO_LAYER, _IN_USE)

    def build(self, parts: Iterable[tuple[int, list[tuple[uuid.UUID, str | int]]]] = ()) -> None:
        """Put this wall in the place of any other, or nothing, without a moment in between."""
        self._check(self._api.FwpmTransactionBegin0(self._engine, 0))
        try:
            for key in _WALL:
                self._check(self._api.FwpmFilterDeleteByKey0(
                    self._engine, ctypes.byref(_guid(key))), _NO_FILTER)
            for number, (action, what) in enumerate(parts):
                self._add(number, action, what)
            self._check(self._api.FwpmTransactionCommit0(self._engine))
        except OSError:
            self._api.FwpmTransactionAbort0(self._engine)
            raise

    def _add(self, number: int, action: int, what: list[tuple[uuid.UUID, str | int]]) -> None:
        kept, conditions = [], (_Condition * len(what))()
        for condition, (field, value) in zip(conditions, what):
            condition.field = _guid(field)
            if isinstance(value, int):
                condition.value = _Value(2, value)
            else:
                network = ipaddress.IPv4Network(value)
                kept.append(_Network(int(network.network_address), int(network.netmask)))
                condition.value = _Value(0x100, ctypes.addressof(kept[-1]))
        part = _Filter(key=_guid(_WALL[number]), text=_Text("Immersion VPN kill switch", None),
                       layer=_guid(_CONNECT_V4), sublayer=_guid(APPS), weight=_Value(1, number),
                       count=len(what), conditions=conditions, action=action)
        self._check(self._api.FwpmFilterAdd0(self._engine, ctypes.byref(part), None, None))
