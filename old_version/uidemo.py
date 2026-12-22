import sys
from PyQt6.QtWidgets import (
    QApplication, QWidget, QHeaderView, QVBoxLayout, QLabel, QStatusBar, QToolBar, QProgressBar, QPushButton, QHBoxLayout, QMainWindow, QTableWidget, QTableWidgetItem
)
from PyQt6.QtCore import Qt, QThread, pyqtSignal
from PyQt6.QtGui import QIcon, QAction
from miscutilities import is_vpn_ready
from getcsv import *
from openvpnconect import _find_openvpn_binary
from parser import *
from openvpnconect import *
import ctypes

# Current hostname
hostname = ""

def is_admin():
    try:
        return ctypes.windll.shell32.IsUserAnAdmin()
    except:
        return False

# Helper functions and classes
def fetch_server_data(vpngate_url="http://www.vpngate.net/api/iphone/"):
    """
    Fetches VPN server CSV and parses it into a list of dictionaries.
    Returns: list of server dicts
    """
    vpngate_csv = fetch_vpngate_csv(vpngate_url)
    if not vpngate_csv:
        return []

    serverlist = parse_vpn_servers(vpngate_csv)
    return serverlist


def format_uptime(seconds):
    seconds = int(seconds)
    days, seconds = divmod(seconds, 86400)
    hours, seconds = divmod(seconds, 3600)
    minutes, seconds = divmod(seconds, 60)
    parts = []
    if days > 0:
        parts.append(f"{days}d")
    if hours > 0:
        parts.append(f"{hours}h")
    if minutes > 0:
        parts.append(f"{minutes}m")
    parts.append(f"{seconds}s")
    return " ".join(parts)


def populate_server_table(table_widget, serverlist):
    valid_rows = []
    for server in serverlist:
        try:
            # Validate & convert numerics first
            uptime_seconds = int(server.get('Uptime', 0))
            sessions = int(server.get('NumVpnSessions', 0))
            speed = float(server.get('Speed', 0))
            ping = int(server.get('Ping', 0))
            total_users = int(server.get('TotalUsers', 0))

            # If any field is negative or nonsensical, skip
            if uptime_seconds < 0 or sessions < 0 or speed < 0 or ping < 0 or total_users < 0:
                continue

            # If we got here, row is valid
            valid_rows.append((server, uptime_seconds, sessions, speed, ping, total_users))

        except (ValueError, TypeError):
            continue

    # Now set row count to only valid ones
    table_widget.setRowCount(len(valid_rows))

    for row_idx, (server, uptime_seconds, sessions, speed, ping, total_users) in enumerate(valid_rows):
        # Visible columns (0-7)
        table_widget.setItem(row_idx, 0, QTableWidgetItem(server.get('HostName', '')))
        table_widget.setItem(row_idx, 1, QTableWidgetItem(server.get('IP', '')))
        table_widget.setItem(row_idx, 2, QTableWidgetItem(server.get('CountryShort', '')))

        # Uptime column
        uptime_item = QTableWidgetItem(format_uptime(uptime_seconds))
        uptime_item.setData(Qt.ItemDataRole.UserRole, uptime_seconds)
        table_widget.setItem(row_idx, 3, uptime_item)

        # Numeric columns
        sessions_item = QTableWidgetItem()
        sessions_item.setData(Qt.ItemDataRole.DisplayRole, sessions)
        sessions_item.setData(Qt.ItemDataRole.UserRole, sessions)
        table_widget.setItem(row_idx, 4, sessions_item)


        speed_mbps = speed / 1_000_000
        speed_item = QTableWidgetItem()
        speed_item.setData(Qt.ItemDataRole.DisplayRole, speed_mbps)
        speed_item.setData(Qt.ItemDataRole.UserRole, speed_mbps)
        table_widget.setItem(row_idx, 5, speed_item)


        ping_item = QTableWidgetItem()
        ping_item.setData(Qt.ItemDataRole.DisplayRole, ping)
        ping_item.setData(Qt.ItemDataRole.UserRole, ping)
        table_widget.setItem(row_idx, 6, ping_item)

        total_users_item = QTableWidgetItem()
        total_users_item.setData(Qt.ItemDataRole.DisplayRole, total_users)
        total_users_item.setData(Qt.ItemDataRole.UserRole, total_users)
        table_widget.setItem(row_idx, 7, total_users_item)

        # Hidden columns (8-14)
        table_widget.setItem(row_idx, 8, QTableWidgetItem(server.get('CountryLong', '')))
        table_widget.setItem(row_idx, 9, QTableWidgetItem(server.get('Score', '')))
        table_widget.setItem(row_idx, 10, QTableWidgetItem(server.get('TotalTraffic', '')))
        table_widget.setItem(row_idx, 11, QTableWidgetItem(server.get('LogType', '')))
        table_widget.setItem(row_idx, 12, QTableWidgetItem(server.get('Operator', '')))
        table_widget.setItem(row_idx, 13, QTableWidgetItem(server.get('Message', '')))
        table_widget.setItem(row_idx, 14, QTableWidgetItem(server.get('OpenVPN_ConfigData_Base64', '')))


class WorkerThread(QThread):
    """
    Generic worker thread that runs any function in the background
    and emits the result via a signal.
    """
    result = pyqtSignal(object)

    def __init__(self, func, *args, **kwargs):
        super().__init__()
        self.func = func
        self.args = args
        self.kwargs = kwargs

    def run(self):
        res = self.func(*self.args, **self.kwargs)
        self.result.emit(res)

class OpenVPNThread(QThread):
    log = pyqtSignal(str)
    status = pyqtSignal(str)

    def __init__(self, config_text):
        super().__init__()
        self.config_text = config_text
        self.connected = False
        self.failed = False
        self.process = None  # ADD THIS

    def run(self):
        import tempfile, subprocess, os
        self.status.emit("Connecting...")
        FATAL_ERRORS = (
            "ERROR:",
            "Exiting due to fatal error",
            "Cannot open TUN/TAP",
            "All TAP-Windows adapters on this system are currently in use",
            "Access is denied",
            "AUTH_FAILED",
            "TLS Error",
            "SIGTERM",
            "SIGUSR1"
        )

        tmp_path = None
        try:
            with tempfile.NamedTemporaryFile(delete=False, suffix=".ovpn", mode="w") as f:
                f.write(self.config_text)
                tmp_path = f.name

            openvpn_bin = _find_openvpn_binary()
            cmd = [openvpn_bin, "--config", tmp_path]

            self.process = subprocess.Popen(  # Store process reference
                cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT
            )

            for line in iter(self.process.stdout.readline, b""):
                text = line.decode(errors="ignore")
                self.log.emit(text)

                if any(err.lower() in text.lower() for err in FATAL_ERRORS):
                    self.failed = True
                    self.status.emit(f"Error: {text.strip()}")
                    self.process.terminate()
                    break

                if "Initialization Sequence Completed" in text:
                    self.connected = True
                    self.status.emit("Connected")

            self.process.wait()

            if self.failed:
                self.status.emit("Disconnected")
            elif self.connected and self.process.returncode == 0:
                self.status.emit("Disconnected")
            else:
                self.status.emit("Error: OpenVPN exited unexpectedly")

        except Exception as e:
            self.status.emit(f"Error: {e}")

        finally:
            # Ensure process is terminated
            if self.process and self.process.poll() is None:
                self.process.terminate()
                try:
                    self.process.wait(timeout=3)
                except:
                    self.process.kill()
            
            if tmp_path and os.path.exists(tmp_path):
                os.remove(tmp_path)

# GUI Components
# Server List Window
class ServerListWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Immersion VPN")
        self.resize(900, 600)

        # Table - Set to 15 columns to match your data (8 visible + 7 hidden)
        self.server_table = QTableWidget()
        self.server_table.setRowCount(0)
        self.server_table.setColumnCount(15)  # Fixed: was 8, should be 15
        self.server_table.setHorizontalHeaderLabels(
            [
                # Visible columns (0-7)
                "Hostname", "IP", "Country", "Uptime", "Sessions", "Speed (Mbps)", "Ping", "Total Users",
                # Hidden columns (8-14)
                "CountryLong", "Score", "TotalTraffic", "LogType", "Operator", "Message", "OpenVPN_ConfigData_Base64" 
             ]
        )

        # Table properties
        self.server_table.setSortingEnabled(True)
        self.server_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.server_table.verticalHeader().setVisible(False)
        self.server_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.server_table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.server_table.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        # Set resize mode for visible columns only
        header = self.server_table.horizontalHeader()
        for i in range(8):
            header.setSectionResizeMode(i, QHeaderView.ResizeMode.Stretch)
        
        # Hide the extra columns (8-14)
        for i in range(8, 15):
            self.server_table.hideColumn(i)

        # Apply stylesheet for green row selection
        self.server_table.setStyleSheet("""
            QTableWidget::item:selected {
                background-color: lightgreen;
                color: black;
            }
            QTableWidget::item:selected:focus {
                background-color: lightgreen;
                color: black;
            }
        """)

        # Connect double-click signal
        self.server_table.itemDoubleClicked.connect(self.on_row_double_clicked)
        self.server_table.itemSelectionChanged.connect(self.update_info_bar)


        central = QWidget()
        main_layout = QHBoxLayout()
        main_layout.setContentsMargins(20, 10, 20, 5)

        # -------------------- TABLE (LEFT) --------------------
        main_layout.addWidget(self.server_table, stretch=3)

        # -------------------- INFO BAR (RIGHT) --------------------
        self.info_bar = QWidget()
        info_layout = QVBoxLayout()
        info_layout.setAlignment(Qt.AlignmentFlag.AlignTop)

        self.info_title = QLabel("<b>Server Details</b>")
        self.info_title.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.info_hostname = QLabel("Hostname: -")
        self.info_ip = QLabel("IP: -")
        self.info_country = QLabel("Country: -")
        self.info_uptime = QLabel("Uptime: -")
        self.info_speed = QLabel("Speed: -")
        self.info_ping = QLabel("Ping: -")
        self.info_sessions = QLabel("Sessions: -")

        self.connection_status = QLabel("<b>Status: Idle</b>")
        self.connection_status.setStyleSheet("color: gray; font-size: 14px;")

        self.connect_btn = QPushButton("Connect")
        self.disconnect_btn = QPushButton("Disconnect")
        self.disconnect_btn.setEnabled(False)  # Disabled by default

        # Style the buttons
        self.connect_btn.setStyleSheet("background-color: lightgreen; font-weight: bold;")
        self.disconnect_btn.setStyleSheet("background-color: lightcoral; font-weight: bold;")

        # Connect button signals
        self.connect_btn.clicked.connect(self.on_connect_clicked)
        self.disconnect_btn.clicked.connect(self.on_disconnect_clicked)

        # Add all labels
        for w in [
            self.info_title, self.info_hostname, self.info_ip, self.info_country,
            self.info_uptime, self.info_speed, self.info_ping, self.info_sessions,
            QLabel(""),  # spacer
            self.connection_status,
            QLabel(""),  # spacer
            self.connect_btn,  # ADD THIS
            self.disconnect_btn  # ADD THIS
        ]:
            info_layout.addWidget(w)

        self.info_bar.setLayout(info_layout)
        self.info_bar.setFixedWidth(220)

        main_layout.addWidget(self.info_bar, stretch=1)

        central.setLayout(main_layout)
        self.setCentralWidget(central)

        # Status bar
        self.setStatusBar(QStatusBar(self))

        # Toolbar
        toolbar = QToolBar("Main Toolbar")
        self.addToolBar(toolbar)

        # Actions
        settings_action = QAction("Settings", self)
        refresh_action = QAction("Refresh", self)
        set_country = QAction("Country", self)
        connectable_action = QAction("Connectable Servers", self)
        netflix_action = QAction("Netflix Accessible Servers", self)

        toolbar.addAction(settings_action)
        toolbar.addAction(refresh_action)
        toolbar.addAction(set_country)
        toolbar.addAction(connectable_action)
        toolbar.addAction(netflix_action)


        refresh_action.triggered.connect(self.load_servers_with_loading)
        connectable_action.triggered.connect(self.filter_connectable)
        netflix_action.triggered.connect(self.filter_netflix)

        # Show loading window and fetch servers
        self.load_servers_with_loading()

    def on_connect_clicked(self):
        # Kill any existing OpenVPN processes first
        if platform.system() == "Windows":
            subprocess.run(["taskkill", "/F", "/IM", "openvpn.exe"], 
                        capture_output=True)
        
        # Small delay to let TAP adapter release
        import time
        time.sleep(0.5)
       
        """Handle manual connect button click"""
        if not is_admin():
            self.statusBar().showMessage("OpenVPN requires administrator privileges")
            self.connection_status.setText("<b>Status: Error (Run as Administrator)</b>")
            self.connection_status.setStyleSheet("color: red;")
            return

        row = self.server_table.currentRow()
        if row < 0:
            self.statusBar().showMessage("Please select a server first")
            return
        
        # Get the item from the selected row
        config_item = self.server_table.item(row, 14)
        
        if not config_item:
            return self.statusBar().showMessage("No config")

        raw_config = config_item.text().strip()
        if not raw_config:
            return self.statusBar().showMessage("Empty config")

        global hostname
        hostname = self.server_table.item(row, 0).text()
        ip = self.server_table.item(row, 1).text()

        self.statusBar().showMessage(f"Selected server {hostname}...")
        self.connection_status.setText("<b>Status: Connecting...</b>")
        self.connection_status.setStyleSheet("color: orange;")
        
        # Disable connect button, enable disconnect button
        self.connect_btn.setEnabled(False)
        self.disconnect_btn.setEnabled(True)

        config_text = "remote-cert-tls server\ndata-ciphers AES-128-CBC\n" + decode_openvpn_config(raw_config)

        # --- start OpenVPN thread ---
        self.vpn_thread = OpenVPNThread(config_text)
        self.vpn_thread.log.connect(self.handle_vpn_log)
        self.vpn_thread.status.connect(self.handle_vpn_status)
        self.vpn_thread.start()

    def on_disconnect_clicked(self):
        # Terminate the thread's process first
        if hasattr(self, 'vpn_thread') and self.vpn_thread and self.vpn_thread.process:
            if self.vpn_thread.process.poll() is None:
                self.vpn_thread.process.terminate()
                try:
                    self.vpn_thread.process.wait(timeout=3)
                except:
                    self.vpn_thread.process.kill()
        
        disconnect_vpn()
        self.connection_status.setText("<b>Status: Disconnected</b>")
        self.connection_status.setStyleSheet("color: gray;")
        self.connect_btn.setEnabled(True)
        self.disconnect_btn.setEnabled(False)

    # Reload servers or load newly
    def load_servers_with_loading(self):
        self.loading_window = LoadingWindow("Loading Servers...", "Fetching server list, please wait...")
        self.loading_window.show()

        self.thread = WorkerThread(fetch_server_data)
        self.thread.result.connect(self.on_servers_fetched)
        self.thread.start()

    # Test with ping
    def filter_connectable(self):
        """Filters servers that can be connected to (example: ping < 200)."""
        serverlist = self.original_server_list

        filtered = [s for s in serverlist if int(s.get("Ping", 99999)) < 200]

        populate_server_table(self.server_table, filtered)
        self.statusBar().showMessage(f"Showing {len(filtered)} connectable servers")

    # Test location
    def filter_netflix(self):
        """Filters servers that can reach Netflix (example: based on Message)."""
        serverlist = self.original_server_list

        # Example logic: "Message" contains "Netflix"
        filtered = [s for s in serverlist if "netflix" in s.get("Message", "").lower()]

        populate_server_table(self.server_table, filtered)
        self.statusBar().showMessage(f"Showing {len(filtered)} Netflix servers")

    def on_servers_fetched(self, serverlist):
        self.loading_window.close()
        if serverlist:
            self.original_server_list = serverlist
            populate_server_table(self.server_table, serverlist)
        else:
            self.statusBar().showMessage("Failed to fetch server list")

    def on_row_double_clicked(self, item):
        row = item.row()
        config_item = self.server_table.item(row, 14)

        if not config_item:
            return self.statusBar().showMessage("No config")

        raw_config = config_item.text().strip()
        if not raw_config:
            return self.statusBar().showMessage("Empty config")

        global hostname
        hostname = self.server_table.item(row, 0).text()
        ip = self.server_table.item(row, 1).text()

        self.statusBar().showMessage(f"Selected server {hostname}...")
        self.connection_status.setText("<b>Status: Connecting...</b>")
        self.connection_status.setStyleSheet("color: orange;")

        config_text = "remote-cert-tls server\ndata-ciphers AES-128-CBC\n" + decode_openvpn_config(raw_config)

        # --- start OpenVPN thread ---
        self.vpn_thread = OpenVPNThread(config_text)
        self.vpn_thread.log.connect(self.handle_vpn_log)
        self.vpn_thread.status.connect(self.handle_vpn_status)
        self.vpn_thread.start()

    def handle_vpn_log(self, text):
        print(text, end="")  # optional: print to console

    def handle_vpn_status(self, status):
        self.connection_status.setText(f"<b>Status: {status}</b>")

        if "Connected" in status:
            self.connection_status.setStyleSheet("color: green;")
            self.statusBar().showMessage(f"Connected to {hostname}")
            self.connect_btn.setEnabled(False)
            self.disconnect_btn.setEnabled(True)
        elif "Error" in status:
            self.connection_status.setStyleSheet("color: red;")
            self.statusBar().showMessage(f"Error connecting to {hostname}")
            self.connect_btn.setEnabled(True)
            self.disconnect_btn.setEnabled(False)
        elif "Connecting" in status:
            self.connection_status.setStyleSheet("color: orange;")
            self.statusBar().showMessage(f"Connecting to {hostname}...")
            self.connect_btn.setEnabled(False)
            self.disconnect_btn.setEnabled(True)
        elif "Disconnected" in status:
            self.connection_status.setStyleSheet("color: gray;")
            self.connect_btn.setEnabled(True)
            self.disconnect_btn.setEnabled(False)
        else:
            self.connection_status.setStyleSheet("color: gray;")

    def update_info_bar(self):
        row = self.server_table.currentRow()
        if row < 0:
            return

        get = lambda col: self.server_table.item(row, col).text() if self.server_table.item(row, col) else "-"

        self.info_hostname.setText(f"Hostname: {get(0)}")
        self.info_ip.setText(f"IP: {get(1)}")
        self.info_country.setText(f"Country: {get(2)}")
        self.info_uptime.setText(f"Uptime: {get(3)}")
        self.info_speed.setText(f"Speed: {get(5)} Mbps")
        self.info_ping.setText(f"Ping: {get(6)} ms")
        self.info_sessions.setText(f"Sessions: {get(4)}")

class OpenVPNThread(QThread):
    log = pyqtSignal(str)
    status = pyqtSignal(str)

    def __init__(self, config_text):
        super().__init__()
        self.config_text = config_text
        self.connected = False
        self.failed = False

    def run(self):
        import tempfile, subprocess, os
        self.status.emit("Connecting...")
        FATAL_ERRORS = (
            "ERROR:",
            "Exiting due to fatal error",
            "Cannot open TUN/TAP",
            "All TAP-Windows adapters on this system are currently in use",
            "Access is denied",
            "AUTH_FAILED",
            "TLS Error",
            "SIGTERM",
            "SIGUSR1"
        )

        tmp_path = None
        try:
            with tempfile.NamedTemporaryFile(delete=False, suffix=".ovpn", mode="w") as f:
                f.write(self.config_text)
                tmp_path = f.name

            openvpn_bin = _find_openvpn_binary()
            cmd = [openvpn_bin, "--config", tmp_path]

            process = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT
            )

            for line in iter(process.stdout.readline, b""):
                text = line.decode(errors="ignore")
                self.log.emit(text)

                # Fatal error detection (always wins)
                if any(err.lower() in text.lower() for err in FATAL_ERRORS):
                    self.failed = True
                    self.status.emit(f"Error: {text.strip()}")
                    process.terminate()
                    break

                # Only mark connected if no failure has occurred
                if "Initialization Sequence Completed" in text:
                    self.connected = True
                    self.status.emit("Connected")

            process.wait()

            if self.failed:
                self.status.emit("Disconnected")
            elif self.connected and process.returncode == 0:
                self.status.emit("Disconnected")
            else:
                self.status.emit("Error: OpenVPN exited unexpectedly")

        except Exception as e:
            self.status.emit(f"Error: {e}")

        finally:
            if tmp_path and os.path.exists(tmp_path):
                os.remove(tmp_path)


# Loading Window UI
class LoadingWindow(QWidget):
    def __init__(self, title, label):
        super().__init__()
        self.setWindowTitle(title)
        self.setFixedSize(300, 100)
        self.setWindowFlags(Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.CustomizeWindowHint)

        layout = QVBoxLayout()
        self.label = QLabel(label)
        self.label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.setAlignment(Qt.AlignmentFlag.AlignCenter)

        layout.addWidget(self.label)
        layout.addWidget(self.progress)
        self.setLayout(layout)


# OpenVPN warning window
def openvpn_warning(open_server_list_callback):
    window = QWidget()
    window.setWindowTitle("OpenVPN Not Found")
    window.setWindowIcon(QIcon("openvpnwarning.png"))
    window.resize(400, 300)
    layout = QVBoxLayout()

    main_label = QLabel()
    main_label.setTextFormat(Qt.TextFormat.RichText)
    html_text = """
        <div style="text-align: center;">
        <h2><b>System check did not find an installation of OpenVPN.</b></h2>
        <p>Please <a href='https://openvpn.net/community-downloads/'>install OpenVPN</a> and restart the application.</p>
        <hr>
        <p>If you think this is a mistake, click ignore to continue using the program.</p>
        </div>
    """
    main_label.setText(html_text)
    main_label.setOpenExternalLinks(True)
    main_label.setWordWrap(True)
    layout.addWidget(main_label, alignment=Qt.AlignmentFlag.AlignCenter)

    # Buttons
    button_layout = QHBoxLayout()
    ignore_btn = QPushButton("Ignore")
    close_btn = QPushButton("Close")

    button_layout.addWidget(ignore_btn)
    button_layout.addWidget(close_btn)
    layout.addLayout(button_layout)

    window.setLayout(layout)

    # Connect buttons
    ignore_btn.clicked.connect(lambda: (
        window.close(),
        open_server_list_callback()
    ))
    close_btn.clicked.connect(window.close)

    return window


# Main application logic
def main():
    app = QApplication(sys.argv)
    app.setWindowIcon(QIcon('immersionvpn.png'))

    loading_window = LoadingWindow("Checking System...", "Checking for OpenVPN/TAP driver...")
    loading_window.show()

    # Store references to avoid garbage collection
    app.windows = {}

    def show_server_list():
        server_list = ServerListWindow()
        server_list.show()
        app.windows['server_list'] = server_list

    # Create a reusable worker thread
    thread = WorkerThread(is_vpn_ready)

    def on_check_finished(found):
        loading_window.close()
        if not found:
            warning_window = openvpn_warning(show_server_list)
            warning_window.show()
            app.windows['warning'] = warning_window
        else:
            show_server_list()

    thread.result.connect(on_check_finished)
    thread.start()

    sys.exit(app.exec())

if __name__ == '__main__':
    main()