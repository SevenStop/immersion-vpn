import sys
from PyQt6.QtWidgets import (
    QApplication, QWidget, QHeaderView, QVBoxLayout, QLabel, QStatusBar, QToolBar, QProgressBar, QPushButton, QHBoxLayout, QMainWindow, QTableWidget, QTableWidgetItem
)
from PyQt6.QtCore import Qt, QThread, pyqtSignal
from PyQt6.QtGui import QIcon, QAction
from miscutilities import is_tap_driver_installed
from getcsv import *
from parser import *
from openvpnconect import *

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
        table_widget.setItem(row_idx, 4, sessions_item)

        speed_item = QTableWidgetItem()
        speed_item.setData(Qt.ItemDataRole.DisplayRole, speed)
        table_widget.setItem(row_idx, 5, speed_item)

        ping_item = QTableWidgetItem()
        ping_item.setData(Qt.ItemDataRole.DisplayRole, ping)
        table_widget.setItem(row_idx, 6, ping_item)

        total_users_item = QTableWidgetItem()
        total_users_item.setData(Qt.ItemDataRole.DisplayRole, total_users)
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

        central = QWidget()
        layout = QVBoxLayout()
        layout.setContentsMargins(20, 10, 20, 5)
        layout.addWidget(self.server_table)
        central.setLayout(layout)
        self.setCentralWidget(central)

        # Status bar
        self.setStatusBar(QStatusBar(self))

        # Toolbar
        toolbar = QToolBar("Main Toolbar")
        self.addToolBar(toolbar)

        # Actions
        toolbar.addAction(QAction("Settings", self))
        toolbar.addAction(QAction("Refresh", self))
        toolbar.addAction(QAction("Country", self))
        toolbar.addAction(QAction("Connectable Servers", self))
        toolbar.addAction(QAction("Netflix Accessible Servers", self))

        # Show loading window and fetch servers
        self.load_servers_with_loading()

    def load_servers_with_loading(self):
        self.loading_window = LoadingWindow("Loading Servers...", "Fetching server list, please wait...")
        self.loading_window.show()

        self.thread = WorkerThread(fetch_server_data)
        self.thread.result.connect(self.on_servers_fetched)
        self.thread.start()

    def on_servers_fetched(self, serverlist):
        self.loading_window.close()
        if serverlist:
            populate_server_table(self.server_table, serverlist)
        else:
            self.statusBar().showMessage("Failed to fetch server list")

    def on_row_double_clicked(self, item):
        """Handle VPN connection on double click."""
        row = item.row()
        
        # Get the OpenVPN config from hidden column 14 with proper None check
        config_item = self.server_table.item(row, 14)
        if config_item is None:
            print("No OpenVPN config available for this server")
            self.statusBar().showMessage("No OpenVPN config available for this server")
            return
            
        openvpn_config = config_item.text()
        
        # Check if config is empty
        if not openvpn_config or openvpn_config.strip() == '':
            print("Empty OpenVPN config for this server")
            self.statusBar().showMessage("Empty OpenVPN config for this server")
            return
        
        # Get additional server info for logging
        hostname_item = self.server_table.item(row, 0)
        hostname = hostname_item.text() if hostname_item else "Unknown"
        
        ip_item = self.server_table.item(row, 1)
        ip = ip_item.text() if ip_item else "Unknown"
        
        print(f"Connecting to {hostname} ({ip})")
        
        try:
            # Decode and prepare config
            config_text = "remote-cert-tls server\ndata-ciphers AES-128-CBC\n" + decode_openvpn_config(openvpn_config)
            print(f"Config length: {len(config_text)} characters")
            
            # Connect to VPN
            connect_vpn_from_config_string(config_text)
            self.statusBar().showMessage(f"Connecting to {hostname}...")
            
        except Exception as e:
            print(f"Error connecting to VPN: {str(e)}")
            self.statusBar().showMessage(f"Error connecting to VPN: {str(e)}")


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
    thread = WorkerThread(is_tap_driver_installed)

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