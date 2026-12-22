import platform
import subprocess
import os
import shutil
from pathlib import Path
from typing import Tuple, List


def run_command(command: List[str], timeout: int = 10) -> Tuple[bool, str]:
    """Run a system command safely with timeout."""
    try:
        result = subprocess.run(
            command, 
            capture_output=True, 
            text=True, 
            timeout=timeout
        )
        return result.returncode == 0, result.stdout
    except (subprocess.TimeoutExpired, Exception):
        return False, ""


def check_windows_tap() -> bool:
    """Check for TAP driver on Windows."""
    # Check PnP devices
    success, output = run_command([
        'powershell', '-Command', 
        'Get-PnpDevice | Where-Object {$_.FriendlyName -like "*TAP*" -or $_.FriendlyName -like "*OpenVPN*"}'
    ])
    if success and ("TAP" in output or "OpenVPN" in output):
        return True
    
    # Check network adapters
    success, output = run_command([
        'powershell', '-Command', 
        'Get-NetAdapter | Where-Object {$_.InterfaceDescription -like "*TAP*" -or $_.Name -like "*TAP*"}'
    ])
    if success and output.strip():
        return True
    
    # Check registry
    success, output = run_command([
        'reg', 'query', 
        'HKEY_LOCAL_MACHINE\\SYSTEM\\CurrentControlSet\\Control\\Class\\{4d36e972-e325-11ce-bfc1-08002be10318}',
        '/s', '/f', 'tap'
    ])
    if success and "tap" in output.lower():
        return True
    
    # Check installation paths
    tap_paths = [
        Path(r"C:\Program Files\TAP-Windows"),
        Path(r"C:\Program Files (x86)\TAP-Windows"),
        Path(r"C:\Program Files\OpenVPN\bin"),
        Path(r"C:\Program Files (x86)\OpenVPN\bin"),
    ]
    
    return any(path.exists() for path in tap_paths)


def check_windows_openvpn() -> bool:
    """Check for OpenVPN on Windows."""
    if shutil.which("openvpn"):
        return True
    
    openvpn_paths = [
        Path(r"C:\Program Files\OpenVPN\bin\openvpn.exe"),
        Path(r"C:\Program Files (x86)\OpenVPN\bin\openvpn.exe"),
    ]
    
    return any(path.exists() for path in openvpn_paths)


def check_linux_tap() -> bool:
    """Check for TAP/TUN driver on Linux."""
    # Check /dev/net/tun
    if os.path.exists('/dev/net/tun'):
        return True
    
    # Check loaded modules
    success, output = run_command(['lsmod'])
    if success and 'tun' in output:
        return True
    
    # Check available modules
    success, _ = run_command(['modinfo', 'tun'])
    if success:
        return True
    
    # Check /proc/modules
    try:
        if os.path.exists('/proc/modules'):
            with open('/proc/modules', 'r') as f:
                if 'tun' in f.read():
                    return True
    except Exception:
        pass
    
    return False


def check_linux_openvpn() -> bool:
    """Check for OpenVPN on Linux."""
    if shutil.which("openvpn"):
        return True
    
    openvpn_paths = [
        "/usr/sbin/openvpn",
        "/usr/bin/openvpn",
        "/sbin/openvpn",
    ]
    
    return any(os.path.exists(path) for path in openvpn_paths)


def check_macos_tap() -> bool:
    """Check for TAP/TUN driver on macOS."""
    # Check kernel extensions
    success, output = run_command(['kextstat'])
    if success:
        output_lower = output.lower()
        if 'tun' in output_lower or 'tap' in output_lower:
            return True
    
    # Check device files
    for i in range(16):
        for dev_type in ['tun', 'tap']:
            if os.path.exists(f'/dev/{dev_type}{i}'):
                return True
    
    # Check network interfaces
    success, output = run_command(['ifconfig'])
    if success:
        output_lower = output.lower()
        if 'tun' in output_lower or 'tap' in output_lower:
            return True
    
    # Check installation paths
    tap_paths = [
        "/Library/Extensions/tap.kext",
        "/Library/Extensions/tun.kext",
        "/System/Library/Extensions/tap.kext",
        "/System/Library/Extensions/tun.kext",
    ]
    
    return any(os.path.exists(path) for path in tap_paths)


def check_macos_openvpn() -> bool:
    """Check for OpenVPN on macOS."""
    if shutil.which("openvpn"):
        return True
    
    openvpn_paths = [
        "/usr/local/bin/openvpn",
        "/opt/homebrew/bin/openvpn",
        "/usr/bin/openvpn",
        "/Applications/OpenVPN Connect.app",
        "/Applications/Tunnelblick.app",
    ]
    
    return any(os.path.exists(path) for path in openvpn_paths)


def is_vpn_ready() -> bool:
    """
    Check if both TAP driver and OpenVPN are installed.
    Returns True only if both components are found, False otherwise.
    """
    os_name = platform.system()
    
    if os_name == "Windows":
        tap_installed = check_windows_tap()
        openvpn_installed = check_windows_openvpn()
    elif os_name == "Linux":
        tap_installed = check_linux_tap()
        openvpn_installed = check_linux_openvpn()
    elif os_name == "Darwin":
        tap_installed = check_macos_tap()
        openvpn_installed = check_macos_openvpn()
    else:
        return False
    
    return tap_installed and openvpn_installed