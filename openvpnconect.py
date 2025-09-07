import tempfile
import subprocess
import os
import platform
from shutil import which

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
    tmp_config_path = None
    process = None
    try:
        # Write config to a temporary file
        with tempfile.NamedTemporaryFile(delete=False, suffix=".ovpn", mode="w", encoding="utf-8") as tmp_file:
            tmp_file.write(config_text)
            tmp_config_path = tmp_file.name

        openvpn_bin = _find_openvpn_binary()
        openvpn_cmd = [openvpn_bin, "--config", tmp_config_path]

        print("Connecting to VPN... Press Ctrl+C to stop.")
        process = subprocess.Popen(openvpn_cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)

        for line in iter(process.stdout.readline, b""):
            print(line.decode("utf-8"), end="")

        process.wait()

    except KeyboardInterrupt:
        print("\nDisconnecting...")
        if process:
            process.terminate()
            process.wait()
    except Exception as e:
        print("Error:", e)
        if process and process.poll() is None:
            process.terminate()
            process.wait()
    finally:
        if tmp_config_path and os.path.exists(tmp_config_path):
            os.remove(tmp_config_path)
