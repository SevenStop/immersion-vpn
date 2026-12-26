"""Connecting, watching the connection, and the kill switch. A part of the main window.

Nothing here has administrator rights. What needs them is asked for through rights.py.
"""
from __future__ import annotations

import ipaddress
import logging
import socket
import time

from PyQt6.QtWidgets import QFrame, QHBoxLayout, QMessageBox, QProgressDialog, QPushButton, QWidget
from PyQt6.QtCore import QSize, Qt, QTimer, QUrl
from PyQt6.QtGui import QDesktopServices, QIcon

from . import (
    APP_NAME, countries, engine, killswitch, netcheck, netflix, programs, services, sources,
    splittunnel, system, theme, web, wireguard,
)
from .background import Background, ignore
from .config import build_config, build_wireguard
from .dialogs import parse_dns
from .i18n import N_, tr
from .servers import Server
from .widgets import color, label

log = logging.getLogger(__name__)

QUICK_SECONDS = 20  # For a server that does not answer, while other good ones are waiting.
SILENT_SECONDS = 10  # Until a server through which nothing came is asked again.
HOME_LIFETIME = 5 * 60  # For so long the computer's normal address is taken to be the same.


def told(error: Exception, otherwise: str) -> str:
    """What to say about an error, translated."""
    return tr(str(error)) if isinstance(error, system.Told) else tr(otherwise)


class Connecting:
    """Used only as a part of window.MainWindow, which holds the state."""

    # -- what connecting needs ----------------------------------------------

    def _ready_to_connect(self, server: Server | None = None) -> bool:
        program = programs.WIREGUARD if server and server.config.proto == "wireguard" \
            else programs.OPENVPN
        if not programs.find(program):
            self.show_missing(program, then=server)
            return False
        return True

    def show_missing(self, program: programs.Program, then: Server | None = None) -> None:
        if system.MAC and program is programs.WIREGUARD:  # Installing it would not help.
            self.say(APP_NAME, tr("Connecting with a WireGuard profile is not possible on a Mac yet. "
                                  "You can test it here, and connect with WireGuard's own app."))
            return
        box = QMessageBox(self)
        box.setWindowTitle(tr("{name} is needed", name=program.name))
        box.setIconPixmap(QIcon(system.asset("openvpnwarning.png")).pixmap(QSize(72, 72)))
        box.setText(tr("{name} is not installed.", name=program.name))
        box.setInformativeText(tr("This free program makes the actual connection. You can test "
                                  "servers without it, but not connect."))
        install = (box.addButton(tr("Install it now"), QMessageBox.ButtonRole.AcceptRole)
                   if programs.installable() else None)
        website = box.addButton(tr("Open its website"), QMessageBox.ButtonRole.ActionRole)
        box.addButton(tr("Not now"), QMessageBox.ButtonRole.RejectRole)
        box.exec()
        if box.clickedButton() is website:
            QDesktopServices.openUrl(QUrl(program.website))
        elif install and box.clickedButton() is install:
            self.install_program(program, then)

    def install_program(self, program: programs.Program, then: Server | None = None) -> None:
        def done(_) -> None:
            self._show_old_program("")
            if then and not self._process:
                self.connect_to(then)  # What the user wanted in the first place.
            else:
                self.say(APP_NAME, tr("{name} is ready. You can connect now.", name=program.name))

        self.install(program.key, tr("Downloading and installing {name}…", name=program.name), done)

    def install(self, name: str, text: str, done, failed=ignore) -> None:
        """Let the helper install something, while a small window says so."""
        wait = QProgressDialog(text, "", 0, 0, self)
        wait.setCancelButton(None)
        wait.setWindowTitle(APP_NAME)
        wait.setWindowModality(Qt.WindowModality.WindowModal)
        wait.setMinimumDuration(0)

        def finished(_) -> None:
            wait.close()
            done(None)

        def problem(error) -> None:
            wait.close()
            QMessageBox.warning(self, APP_NAME, told(error, programs.NOT_INSTALLED))
            failed(error)

        Background(lambda _: self.rights.install(name), finished, problem)

    def _config_for(self, server: Server) -> str:
        """The profile in full, to save it for another program."""
        settings = self.storage.settings
        if server.config.proto == "wireguard":
            return build_wireguard(
                server.config, leak_protection=settings.leak_protection, dns=self._dns())
        return build_config(server.config, leak_protection=settings.leak_protection,
                            windows=system.WINDOWS, dns=self._dns())

    def _dns(self) -> tuple[str, ...]:
        try:
            return parse_dns(self.storage.settings.dns)
        except ValueError:
            return ()

    def _log_line(self, line: str) -> None:
        log.info("vpn: %s", line)
        self._send(self._vpn_log, line)

    @staticmethod
    def _send(signal, *values) -> None:
        """From another thread to the window, if that is still there."""
        try:
            signal.emit(*values)
        except RuntimeError:
            pass

    # -- connecting ---------------------------------------------------------

    def connect_to(self, server: Server) -> None:
        """Connect to exactly this server, as the user asked."""
        if not self._process and self._ready_to_connect(server):
            self._start_connection([server])

    def connect_again(self) -> None:
        """To the last server if it is still listed, and otherwise to the best one."""
        last = self._find(self.storage.settings.last_server)
        if self._process:
            return
        if last and self._connectable([last]) and self._ready_to_connect(last):
            others = [s for s in self._in_country(last.country_code) if s.key != last.key]
            self._start_connection([last, *self._rank(
                self._connectable(others), self.storage.results)][:self._attempts()])
        elif not last:
            self.choose_for_me()

    def _attempts(self) -> int:
        return self.storage.settings.fallback_attempts

    def _start_connection(self, servers: list[Server], dropped: bool = False) -> None:
        self._dropped, self._at_start = dropped, False
        self._abandon_test()
        self._fallbacks = servers[1:]
        self._connect(servers[0])

    def _connect(self, server: Server) -> None:
        self._attempt += 1
        attempt = self._attempt
        settings = self.storage.settings
        self.connected_server = server
        self.address, self.services = None, {}
        self.verified = self.checked = self.checking_services = False
        self.problem = self.step = self.apps_problem = ""
        self.since, self.traffic = 0.0, (0, 0)
        self.state = engine.CONNECTING
        self._log_line(f"--- {server.hostname} ({server.country}) ---")

        # Learn the normal address first, to prove later that it changed.
        def found(address) -> None:
            if attempt != self._attempt or self.state != engine.CONNECTING:
                return
            self._learn_home(address)
            if self._kill_switch_wanted():
                Background(lambda _: self._prepare_block(server), ready, lambda error: start())
            else:
                start()

        def ready(addresses) -> None:
            self._home_ip, self._server_ip = addresses
            start()

        def start() -> None:
            if attempt == self._attempt and self.state == engine.CONNECTING:
                self._process.start()

        # With other good servers waiting, do not queue for long at a full one.
        # Asking again does not help if the login is wrong.
        refusals = 1 if server.config.needs_login else 3 if self._fallbacks else 0
        apps = self._chosen_apps()
        self._process = self.rights.vpn(
            server.config,
            lambda state, message: self._send(self._vpn_state, attempt, state, message),
            self._log_line,
            lambda down, up: self._send(self._vpn_traffic, attempt, down, up),
            leak_protection=settings.leak_protection, dns=list(self._dns()),
            seconds=min(settings.connect_seconds, QUICK_SECONDS) if self._fallbacks
            else settings.connect_seconds, refusals=refusals,
            mode=settings.split_mode if apps else "", apps=apps)
        self.refresh()
        # It rarely changes, and while the kill switch blocks nobody could be asked.
        if self._walled or self.home_address and (
                time.monotonic() - self._home_learned < HOME_LIFETIME):
            found(None)
        else:
            Background(lambda _: netcheck.current_address(4, 1), found, lambda error: found(None))

    def _learn_home(self, address: netcheck.PublicAddress | None) -> None:
        if address:
            self.home_address, self._home_learned = address, time.monotonic()

    def _chosen_apps(self) -> list[str]:
        """The programs that are treated differently; see splittunnel.py."""
        settings = self.storage.settings
        if not settings.split_mode or not settings.split_apps or not splittunnel.supported():
            return []
        if settings.split_mode == splittunnel.SKIP:
            return list(settings.split_apps)
        # Never this app: the helper is the same program, and what it starts counts as chosen
        # too. OpenVPN's own connection would be sent through the VPN, and end at once.
        own = system.own_program().lower()
        return [app for app in settings.split_apps if app.lower() != own]

    def disconnect_vpn(self) -> None:
        process = self._process
        if not process:
            return
        self._fallbacks = []
        if process.started:
            process.stop()
        else:
            self._on_vpn_state(self._attempt, engine.DISCONNECTED, "")

    def _on_vpn_state(self, attempt: int, state: str, message: str) -> None:
        if attempt != self._attempt or self._closing:
            return
        self.state = state
        # Our own checks of the address and the services must go through the VPN as well.
        web.source = self._process.address if state == engine.CONNECTED and self._process \
            and not message and self.storage.settings.split_mode == splittunnel.ONLY and self._chosen_apps() else ""
        self.step = message if state == engine.CONNECTING else ""
        self.verified = self.checked = False
        if state in engine.ACTIVE:
            if state == engine.CONNECTED:
                self.apps_problem = message
                self.since = self.since or time.monotonic()
                self._verify(attempt)
                if self._kill_switch_wanted():
                    self._engage_kill_switch(attempt)
            self.refresh()
            return
        self._process = None
        if self._fallbacks:  # None are left once the user ends it, or it works.
            self._connect(self._fallbacks.pop(0))
            return
        if state == engine.DISCONNECTED and self.blocking:  # The user chose to end it.
            self.unblock()
        if state == engine.FAILED:
            refused = message == engine.REFUSED and self.connected_server.config.needs_login
            self.problem = "The server did not accept the user name or password." if refused \
                else message
            if refused and self.connected_server.source != sources.OWN:
                self.load_servers()  # Published passwords change now and then.
            if message == engine.LOST:
                self._connection_lost()
                return
            # With the window hidden, nobody would see that there is no VPN.
            self.say(tr("VPN disconnected"), self._lost_text() if self._dropped
                     else tr(self.problem), only_hidden=True)
        self.refresh()

    def _on_traffic(self, attempt: int, down: int, up: int) -> None:
        if attempt == self._attempt:
            self.traffic = down, up

    def _connection_lost(self) -> None:
        lost = self.connected_server
        self._home_learned = 0.0  # Perhaps the computer is on another network now.
        self.refresh()
        if self.storage.settings.reconnect:
            others = [s for s in self._in_country(lost.country_code) if s.key != lost.key]
            best = self._rank(self._connectable(others), self.storage.results)
            # The lost one comes last: it is often gone, but perhaps only we were offline.
            self.say(tr("VPN disconnected"), tr("The VPN connection was lost. Reconnecting…"),
                     only_hidden=True)
            self._start_connection([*best[:self._attempts() - 1], lost], dropped=True)
            return
        self.say(tr("VPN disconnected"), self._lost_text(), warning=True)

    def _lost_text(self) -> str:
        return tr("The VPN connection was lost. The kill switch blocks the internet until you "
                  "connect again or unblock it.") if self._walled else tr(
            "The VPN connection was lost. Your traffic is no longer going through the VPN.")

    # -- once connected -----------------------------------------------------

    def _verify(self, attempt: int) -> None:
        """Confirm that websites really see the VPN's address."""
        def found(address) -> None:
            if attempt != self._attempt or self.state != engine.CONNECTED:
                return
            if not address and self._fallbacks:  # It let us in, but nothing comes through.
                self._log_line("--- No internet through this server; trying the next one ---")
                self._process.stop()
                return
            if not address:  # Some only need a while, so that is not the last word.
                QTimer.singleShot(int(SILENT_SECONDS * 1000), lambda: self._verify(attempt))
            self._fallbacks = []
            self.address, self.checked = address, True
            if address and self.home_address:
                self.verified = address.ip != self.home_address.ip
            elif address:  # Our own address is unknown, but the server's may be.
                server = self.connected_server
                tested = self.storage.results.get(server.key)
                self.verified = address.ip in (server.ip, tested and tested.address)
            if self.verified:
                self._remember_server()
                self.say(tr("Connected"), tr("You are in {country}", country=countries.name(
                    self._seen_country(), self.connected_server.country)), only_hidden=True)
                if self.storage.settings.check_after_connect:
                    self.check_services()
            self.refresh()

        if attempt == self._attempt and self.state == engine.CONNECTED and not self._closing:
            Background(lambda _: netcheck.current_address(5 if self._fallbacks else 8), found,
                       lambda error: found(None))

    def _remember_server(self) -> None:
        settings = self.storage.settings
        if settings.last_server != self.connected_server.key:
            settings.last_server = self.connected_server.key
            self.storage.save_settings()

    def check_services(self) -> None:
        """Ask over the real connection, as a browser would."""
        settings, server = self.storage.settings, self.connected_server
        wanted = [s for s in self._wanted() if services.offered_in(s, server.country_code)]
        if settings.advanced:
            extra = services.local_to(server.country_code) if settings.test_local else []
            wanted = list({s.key: s for s in (*wanted, *(
                s for s in (*services.shown(settings), *extra)
                if services.offered_in(s, server.country_code)))}.values())
        if not self.verified or self.checking_services or not wanted:
            return
        attempt = self._attempt
        self.checking_services = True
        self.refresh()

        def finished(found) -> None:
            if attempt != self._attempt:
                return
            self.checking_services = False
            if self.verified:
                self.services = {key: list(answer) for key, answer in found.items()}
                result = self.storage.results.get(server.key)
                if result:
                    result.services.update({key: answer for key, answer in self.services.items()
                                            if answer[0] != netflix.ERROR})
                    self.storage.save_results()
            self.refresh()

        Background(lambda _: services.ask_all(wanted), finished, lambda error: finished({}))

    def _connection_detail(self) -> tuple[str, bool]:
        """What to say about the connection, and whether it is a problem."""
        if self.state != engine.CONNECTED:
            return tr(self.step) if self.step else "", False
        if self.apps_problem:
            return tr(self.apps_problem), True
        if not self.checked:
            return tr("Checking what websites see…"), False
        if not self.address:
            return tr("No internet through this server. Try another."), True
        if not self.verified and not self.home_address:
            return tr("Could not check whether your address changed."), True
        if not self.verified:
            return tr("Websites still see your normal address."), True
        if self.checking_services:
            return tr("Checking streaming services…"), False
        return tr("Websites see {address} ({country})", address=self.address.ip,
                  country=countries.name(self.address.country_code, "?")), False

    def _is_busy(self) -> bool:
        """Whether something about the connection is still being worked on."""
        return self._process is not None and (
            self.state != engine.CONNECTED or not self.checked or self.checking_services)

    def _seen_country(self) -> str:
        """Where we are, as websites see it if that is known."""
        seen = self.address.country_code if self.verified and self.address else ""
        return seen or self.connected_server.country_code

    def _usage(self) -> str:
        """How long and how much, such as "0:12:31 · 150 MB down, 12 MB up"."""
        if not self.since or self.state != engine.CONNECTED:
            return ""
        seconds = int(time.monotonic() - self.since)
        text = f"{seconds // 3600}:{seconds // 60 % 60:02}:{seconds % 60:02}"
        down, up = self.traffic
        if down or up:
            text += "  ·  " + tr("{down} down, {up} up", down=size(down), up=size(up))
        return text

    # -- the kill switch ----------------------------------------------------

    def _clear_old_block(self) -> bool:
        """After a crash the rule may still block the internet. True if it is still there."""
        if not killswitch.exists():
            return False
        if self.rights.quiet():  # Otherwise Windows would ask the user something unexpected.
            self.rights.unblock()
        return killswitch.exists()

    def _found_old_block(self, still) -> None:
        self.blocked_before = bool(still) and not self.blocking
        self._show_block()

    def _build_block_bar(self) -> QWidget:
        """Says that the kill switch is blocking the internet, and lets the user end that."""
        self.block_bar = QFrame(objectName="card")
        line = QHBoxLayout(self.block_bar)
        line.setContentsMargins(16, 8, 12, 8)
        self.block_text = label(wrap=True)
        color(self.block_text, theme.current.warn)
        unblock = QPushButton(tr("Unblock the internet"))
        unblock.clicked.connect(self.unblock)
        line.addWidget(self.block_text, 1)
        line.addWidget(unblock)
        self._show_block()
        return self.block_bar

    def _show_block(self) -> None:
        dropped = self.blocking and self.state not in engine.ACTIVE
        self.block_text.setText(
            tr("The internet is blocked by the kill switch of an earlier session.")
            if self.blocked_before and not dropped else
            tr("The internet is blocked so that nothing leaks outside the VPN. Connect again, "
               "or unblock it."))
        self.block_bar.setVisible(dropped or self.blocked_before)

    def _kill_switch_wanted(self) -> bool:
        return self.storage.settings.kill_switch

    @property
    def _walled(self) -> bool:
        """Whether the rule may be there, even if it is not yet known to work."""
        return self.blocking or self._engaging

    def unblock(self) -> None:
        before, self.blocking, self.blocked_before = self.blocked_before, False, False
        self._show_block()

        def failed(error) -> None:  # The user said no to Windows, for example.
            self.blocked_before = True
            self._show_block()
            if before:
                QMessageBox.warning(self, APP_NAME, told(error, killswitch.STILL_BLOCKED))

        Background(lambda _: self.rights.unblock(), ignore, failed)

    def _prepare_block(self, server: Server) -> tuple[str, str]:
        """In the background, before connecting: what the kill switch must tell apart."""
        home = self._home_ip if self._walled else killswitch.local_address()
        try:
            address = socket.gethostbyname(server.config.host)
        except OSError:  # Names cannot be looked up while blocked; use the one known before.
            address = str(ipaddress.IPv4Address(server.ip))
        if self._walled:  # Still blocked after a drop: let only the next server through.
            self.rights.block([address], programs=self._blocked_apps(), around=self._around())
        return home, address

    def _blocked_apps(self) -> list[str]:
        """If only some apps use the VPN, only those must not leave outside it."""
        settings = self.storage.settings
        only = settings.split_mode == splittunnel.ONLY and self._chosen_apps()
        return list(only or [])

    def _around(self) -> bool:
        """Whether chosen apps may leave outside the VPN."""
        return self.storage.settings.split_mode == splittunnel.SKIP and bool(self._chosen_apps())

    def _engage_kill_switch(self, attempt: int) -> None:
        """Once connected: block everything but the VPN, and prove that it is blocked."""
        home, server, apps = self._home_ip, self._server_ip, self._blocked_apps()
        inside, around = self._process.address, self._around()
        self._engaging = True

        def work(_):
            tunnel = inside or killswitch.local_address()
            if not home or not server or tunnel == home:
                raise killswitch.KillSwitchError(N_(
                    "The kill switch could not tell the VPN from your normal connection, so it "
                    "is off."))
            self.rights.block([server], tunnel, apps, around)
            if self._closing:  # Nobody will be here to remove it.
                self.rights.unblock()
                return
            # If only chosen apps are blocked, this one is not among them and cannot try.
            if not apps and killswitch.leaks(home):
                self.rights.unblock()
                raise killswitch.KillSwitchError(N_(
                    "The kill switch did not block your normal connection, so it is off. Your "
                    "firewall may be turned off or managed by another program."))

        def done(_) -> None:
            self._engaging = False
            if self.state != engine.DISCONNECTED:  # Also if the connection was lost meanwhile.
                self.blocking = True
            elif not self.blocking:  # The user has ended it meanwhile.
                Background(lambda _: self.rights.unblock(), ignore, ignore)
            self.refresh()

        def failed(error) -> None:
            self.blocking = self._engaging = False
            if attempt == self._attempt:
                self.say(APP_NAME, told(error, killswitch.NOT_ON), warning=True)
            self.refresh()

        Background(work, done, failed)

    @staticmethod
    def _connectable(servers: list[Server]) -> list[Server]:
        if wireguard.find_wireguard():
            return servers
        return [server for server in servers if server.config.proto != "wireguard"]


def size(amount: int) -> str:
    """Such as "150 MB". Counted in thousands, as internet providers do."""
    for unit in ("KB", "MB", "GB"):
        amount /= 1000
        if amount < 1000 or unit == "GB":
            return f"{amount:.0f} {unit}" if amount >= 10 or unit == "KB" else f"{amount:.1f} {unit}"
    return ""
