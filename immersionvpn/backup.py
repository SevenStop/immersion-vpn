"""Take the user's settings to another computer, in one file.

The user can save and load that file, or let the app keep it in a folder that a program such
as OneDrive, Google Drive or Dropbox already copies between their computers. Nothing is sent
anywhere by this app itself, and there is no account.

What belongs to one computer, such as the chosen programs, stays there. Imported VPN profiles
hold keys and passwords, so they are only included when the user sets a password for the file.
"""
from __future__ import annotations

import base64
import json
import logging
import os
import time
from dataclasses import asdict, fields
from pathlib import Path

from . import system
from .i18n import N_
from .servers import FeedError, parse_feed
from .storage import Profile, Settings, Storage, _load, _read, _write

log = logging.getLogger(__name__)

NAME = "ImmersionVPN-settings.json"
LIMIT = 5_000_000
_KIND = "immersion-vpn settings"

UNREADABLE = N_("This is not a settings file of Immersion VPN.")
LOCKED = N_("The password for your profiles in this file is different.")

# These describe this computer, or what happened on it.
_STAYS = {
    "notice_accepted", "tray_explained", "last_server", "split_mode", "split_apps",
    "start_with_system", "skipped_program", "sync_folder", "changed", "use_tor", "advanced",
    "country", "filters"}
SHARED = tuple(each.name for each in fields(Settings) if each.name not in _STAYS)


class BackupError(system.Told):
    pass


def shared(settings: Settings) -> dict:
    values = asdict(settings)
    return {name: values[name] for name in SHARED}


# -- the file ---------------------------------------------------------------

def _lock(password: str, salt: bytes):
    from cryptography.fernet import Fernet
    from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

    key = Scrypt(salt=salt, length=32, n=2 ** 15, r=8, p=1).derive(password.encode())
    return Fernet(base64.urlsafe_b64encode(key))


def pack(storage: Storage, password: str = "") -> str:
    header, rows = storage.kept_rows()
    data = {"kind": _KIND, "changed": storage.settings.changed or time.time(),
            "settings": shared(storage.settings), "header": header, "servers": rows}
    if password and storage.profiles:
        salt = os.urandom(16)
        secret = json.dumps({name: asdict(item) for name, item in storage.profiles.items()})
        data["profiles"] = {"salt": base64.b64encode(salt).decode(),
                            "data": _lock(password, salt).encrypt(secret.encode()).decode()}
    return json.dumps(data, indent=1, ensure_ascii=False)


def _parse(text: str) -> dict:
    try:
        data = json.loads(text)
    except ValueError:
        data = None
    if not isinstance(data, dict) or data.get("kind") != _KIND \
            or not isinstance(data.get("settings"), dict):
        raise BackupError(UNREADABLE)
    return data


def has_profiles(text: str) -> bool:
    return "profiles" in _parse(text)


def unpack(storage: Storage, text: str, password: str = "") -> None:
    """Use a saved file here. Raises BackupError, having changed nothing."""
    data = _parse(text)
    profiles = {}
    if password and isinstance(data.get("profiles"), dict):
        profiles = _open_profiles(data["profiles"], password)
    given = {name: value for name, value in data["settings"].items() if name in SHARED}
    # Read like the app's own file: anything of the wrong type is left as it is here.
    before = asdict(storage.settings)
    merged: Settings = _load(Settings, {**before, **given})
    for name in SHARED:
        if name in given and type(given[name]) is not type(before[name]):
            setattr(merged, name, before[name])
    merged.tidy()
    when = data.get("changed")
    merged.changed = when if isinstance(when, (int, float)) and 0 < when <= time.time() + 60 \
        else time.time()
    storage.settings.__dict__.update(merged.__dict__)
    storage.save_settings()
    if profiles:
        storage.profiles.update(profiles)
        storage.save_profiles()
    _add_servers(storage, data)


def _open_profiles(saved: dict, password: str) -> dict[str, Profile]:
    from cryptography.fernet import InvalidToken

    try:
        lock = _lock(password, base64.b64decode(saved["salt"]))
        found = json.loads(lock.decrypt(saved["data"].encode()))
        return {str(name): _load(Profile, item) for name, item in found.items()}
    except (InvalidToken, KeyError, ValueError, AttributeError, TypeError) as error:
        raise BackupError(LOCKED) from error


def _add_servers(storage: Storage, data: dict) -> None:
    """So that favourites exist here even if no list names them at the moment."""
    header, rows = data.get("header"), data.get("servers")
    if not isinstance(header, str) or not isinstance(rows, dict) or not rows:
        return
    known = storage.load_listed()
    if known and known.split("\n", 1)[0] != header:
        return  # VPN Gate has changed its list since.
    rows = {key: row for key, row in rows.items()
            if isinstance(row, str) and "\n" not in row and key in storage.settings.favourites}
    try:
        good = {server.key: server.config.ca
                for server in parse_feed("\n".join([header, *rows.values()]))}
        # Only VPN Gate's own servers belong in its list; it signs all of them the same way.
        signed = {server.config.ca for server in parse_feed(known)} if known else set()
    except FeedError:
        return
    rows = {key: row for key, row in rows.items() if good.get(key) in signed}
    if rows:
        storage.merge_listed(header, rows, replace=False)


# -- the shared folder ------------------------------------------------------

def cloud_folders() -> list[tuple[str, str]]:
    """Folders on this computer that some program copies to the user's others."""
    home, found = Path.home(), []
    for name, places in (
        ("OneDrive", [os.environ.get("OneDrive", ""), home / "OneDrive",
                      home / "Library/CloudStorage/OneDrive-Personal"]),
        ("Google Drive", [*_google_drives(), home / "Google Drive"]),
        ("Dropbox", [_dropbox(), home / "Dropbox", home / "Library/CloudStorage/Dropbox"]),
        ("iCloud Drive", [home / "iCloudDrive",
                          home / "Library/Mobile Documents/com~apple~CloudDocs"]),
    ):
        for place in places:
            if place and Path(place).is_dir():
                found.append((name, str(Path(place) / "Immersion VPN")))
                break
    return found


def _google_drives() -> list[Path]:
    """Google Drive makes a drive of its own, whose folder is named in the user's language."""
    if system.MAC:
        try:
            return sorted((Path.home() / "Library/CloudStorage").glob("GoogleDrive-*/My Drive"))[:1]
        except OSError:
            return []
    if not system.WINDOWS:
        return []
    import ctypes

    found, kernel = [], ctypes.windll.kernel32
    drives = kernel.GetLogicalDrives()
    for number in range(3, 26):
        root = f"{chr(65 + number)}:\\"
        name = ctypes.create_unicode_buffer(64)
        if not drives >> number & 1 or kernel.GetDriveTypeW(root) == 4:  # 4: on a network.
            continue
        if kernel.GetVolumeInformationW(root, name, 64, None, None, None, None, 0) \
                and "google drive" in name.value.lower():
            try:
                found += sorted(folder for folder in Path(root).iterdir()
                                if folder.is_dir() and not folder.name.startswith((".", "$")))[:1]
            except OSError:
                continue
    return found


def _dropbox() -> str:
    for base in ("LOCALAPPDATA", "APPDATA"):
        data = _read(Path(os.environ.get(base) or ".") / "Dropbox" / "info.json")
        for kind in ("personal", "business"):
            if isinstance(data.get(kind), dict) and isinstance(data[kind].get("path"), str):
                return data[kind]["path"]
    return ""


def load_password(storage: Storage) -> str:
    saved = _read(storage.folder / "sync.json").get("password")
    try:
        return system.unprotect(base64.b64decode(saved)).decode() if saved else ""
    except (OSError, ValueError, TypeError):
        return ""


def save_password(storage: Storage, password: str) -> None:
    data = base64.b64encode(system.protect(password.encode())).decode() if password else ""
    _write(storage.folder / "sync.json", {"password": data})


def note_changes(storage: Storage, before: dict) -> bool:
    """Remember when something worth sharing was changed. ``before`` is from ``shared``."""
    if shared(storage.settings) == before:
        return False
    storage.settings.changed = time.time()
    storage.save_settings()
    return True


def fetch(storage: Storage) -> bool:
    """Use the shared file if it is newer than what this computer has. True if it was."""
    path = Path(storage.settings.sync_folder) / NAME
    try:
        if path.stat().st_size > LIMIT:
            return False
        text = path.read_text(encoding="utf-8")
        when = _parse(text).get("changed")
        if not isinstance(when, (int, float)) or when <= storage.settings.changed:
            return False
        try:
            unpack(storage, text, load_password(storage))
        except BackupError as error:
            if str(error) != LOCKED:
                raise
            log.warning("Sync: the profiles have another password")
            unpack(storage, text)
        return True
    except (OSError, UnicodeDecodeError, BackupError) as error:
        if not isinstance(error, FileNotFoundError):
            log.warning("Sync: %s", error)
        return False


def send(storage: Storage) -> None:
    """Write the shared file. Raises OSError."""
    folder = Path(storage.settings.sync_folder)
    folder.mkdir(exist_ok=True)  # Not its parents: a drive that is missing stays missing.
    temporary = folder / (NAME + ".tmp")
    temporary.write_text(pack(storage, load_password(storage)), encoding="utf-8")
    os.replace(temporary, folder / NAME)
