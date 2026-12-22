import tempfile
import subprocess
import os
import platform
from shutil import which
import signal

_openvpn_process = None
_openvpn_tmp_config = None


def _find_openvpn_binary():
    """
    Locate the OpenVPN binary across platforms.
    """
    env_path = os.getenv("OPENVPN_BIN")
    if env_path and os.path.isfile(env_path):
        return env_path

    found = which("openvpn")
    if found:
        return found

    # Windows default install location
    if platform.system() == "Windows":
        default_path = r"C:\Program Files\OpenVPN\bin\openvpn.exe"
        if os.path.isfile(default_path):
            return default_path

    raise FileNotFoundError("OpenVPN binary not found. Set OPENVPN_BIN env variable or add openvpn to PATH.")

def connect_vpn_from_config_string(config_text):
    """
    Accepts a decoded OpenVPN config string, writes it to a temporary file,
    and launches OpenVPN in subprocess.
    """
    global _openvpn_process, _openvpn_tmp_config

    try:
        # Write config to a temporary file
        with tempfile.NamedTemporaryFile(
            delete=False, suffix=".ovpn", mode="w", encoding="utf-8"
        ) as tmp_file:
            tmp_file.write(config_text)
            _openvpn_tmp_config = tmp_file.name

        openvpn_bin = _find_openvpn_binary()
        openvpn_cmd = [openvpn_bin, "--config", _openvpn_tmp_config]

        print("Connecting to VPN... Press Ctrl+C to stop.")
        _openvpn_process = subprocess.Popen(
            openvpn_cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT
        )

        for line in iter(_openvpn_process.stdout.readline, b""):
            print(line.decode("utf-8", errors="ignore"), end="")

        _openvpn_process.wait()

    except Exception as e:
        print("Error:", e)
        disconnect_vpn()

def disconnect_vpn():
    """
    Terminates the running OpenVPN process and cleans up temp files.
    """
    global _openvpn_process, _openvpn_tmp_config
    
    # Kill ALL OpenVPN processes (not just the tracked one)
    if platform.system() == "Windows":
        try:
            subprocess.run(["taskkill", "/F", "/IM", "openvpn.exe"], 
                         capture_output=True, timeout=5)
        except:
            pass
    
    if _openvpn_process and _openvpn_process.poll() is None:
        print("Disconnecting VPN...")
        _openvpn_process.send_signal(signal.SIGINT)
        try:
            _openvpn_process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            print("Force killing OpenVPN...")
            _openvpn_process.kill()
            _openvpn_process.wait()
    
    _openvpn_process = None
    
    if _openvpn_tmp_config and os.path.exists(_openvpn_tmp_config):
        os.remove(_openvpn_tmp_config)
        _openvpn_tmp_config = None
    
    print("VPN disconnected.")