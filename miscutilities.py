import platform
import subprocess
import os
import sys
import shutil
from pathlib import Path

def is_tap_driver_installed():
    """Check if TAP driver is installed on the current system."""
    os_name = platform.system()
    print(f"Detected OS: {os_name}")

    if os_name == "Windows":
        return check_windows_tap_driver()
    elif os_name == "Linux":
        return check_linux_tap_driver()
    elif os_name == "Darwin":
        return check_macos_tap_driver()
    else:
        print(f"Unsupported OS: {os_name}")
        return False

def is_openvpn_installed():
    """Check if OpenVPN is installed on the current system."""
    os_name = platform.system()
    
    if os_name == "Windows":
        return check_windows_openvpn()
    elif os_name == "Linux":
        return check_linux_openvpn()
    elif os_name == "Darwin":
        return check_macos_openvpn()
    else:
        return False

# --- Windows Checks ---
def check_windows_tap_driver():
    """Check for TAP driver on Windows."""
    try:
        print("Checking Windows TAP driver...")
        
        # Method 1: Check device manager via PowerShell
        try:
            result = subprocess.run([
                'powershell', '-Command', 
                'Get-PnpDevice | Where-Object {$_.FriendlyName -like "*TAP*" -or $_.FriendlyName -like "*OpenVPN*"}'
            ], capture_output=True, text=True, timeout=10)
            
            if result.returncode == 0 and ("TAP" in result.stdout or "OpenVPN" in result.stdout):
                print("✓ Found TAP device in device manager")
                return True
        except subprocess.TimeoutExpired:
            print("PowerShell command timed out")
        except Exception as e:
            print(f"PowerShell check failed: {e}")

        # Method 2: Check network adapters
        try:
            result = subprocess.run([
                'powershell', '-Command', 
                'Get-NetAdapter | Where-Object {$_.InterfaceDescription -like "*TAP*" -or $_.Name -like "*TAP*" -or $_.Name -like "*OpenVPN*"}'
            ], capture_output=True, text=True, timeout=10)
            
            if result.returncode == 0 and result.stdout.strip():
                print("✓ Found TAP network adapter")
                return True
        except Exception as e:
            print(f"Network adapter check failed: {e}")

        # Method 3: Check registry for TAP devices
        try:
            result = subprocess.run([
                'reg', 'query', 
                'HKEY_LOCAL_MACHINE\\SYSTEM\\CurrentControlSet\\Control\\Class\\{4d36e972-e325-11ce-bfc1-08002be10318}',
                '/s', '/f', 'tap'
            ], capture_output=True, text=True, timeout=10)
            
            if result.returncode == 0 and "tap" in result.stdout.lower():
                print("✓ Found TAP driver in registry")
                return True
        except Exception as e:
            print(f"Registry check failed: {e}")

        # Method 4: Check common installation paths
        tap_paths = [
            Path(r"C:\Program Files\TAP-Windows"),
            Path(r"C:\Program Files (x86)\TAP-Windows"),
            Path(r"C:\Program Files\OpenVPN\bin"),
            Path(r"C:\Program Files (x86)\OpenVPN\bin"),
        ]
        
        for path in tap_paths:
            if path.exists():
                print(f"✓ Found TAP installation at: {path}")
                return True

        print("✗ No TAP driver found")
        return False

    except Exception as e:
        print(f"Error checking TAP driver on Windows: {e}")
        return False

def check_windows_openvpn():
    """Check for OpenVPN on Windows."""
    try:
        # Check if openvpn.exe is in PATH
        if shutil.which("openvpn"):
            print("✓ OpenVPN found in PATH")
            return True
        
        # Check common installation paths
        openvpn_paths = [
            Path(r"C:\Program Files\OpenVPN\bin\openvpn.exe"),
            Path(r"C:\Program Files (x86)\OpenVPN\bin\openvpn.exe"),
        ]
        
        for path in openvpn_paths:
            if path.exists():
                print(f"✓ OpenVPN found at: {path}")
                return True
        
        print("✗ OpenVPN not found")
        return False
    
    except Exception as e:
        print(f"Error checking OpenVPN on Windows: {e}")
        return False

# --- Linux Checks ---
def check_linux_tap_driver():
    """Check for TAP/TUN driver on Linux."""
    try:
        print("Checking Linux TAP/TUN driver...")
        
        # Method 1: Check if /dev/net/tun exists
        if os.path.exists('/dev/net/tun'):
            print("✓ Found /dev/net/tun")
            return True

        # Method 2: Check if tun module is loaded
        try:
            result = subprocess.run(['lsmod'], capture_output=True, text=True, timeout=5)
            if result.returncode == 0 and 'tun' in result.stdout:
                print("✓ TUN module is loaded")
                return True
        except Exception as e:
            print(f"lsmod check failed: {e}")

        # Method 3: Try to load tun module (requires root)
        try:
            result = subprocess.run(['modinfo', 'tun'], capture_output=True, text=True, timeout=5)
            if result.returncode == 0:
                print("✓ TUN module is available")
                return True
        except Exception as e:
            print(f"modinfo check failed: {e}")

        # Method 4: Check /proc/modules
        try:
            if os.path.exists('/proc/modules'):
                with open('/proc/modules', 'r') as f:
                    if 'tun' in f.read():
                        print("✓ TUN found in /proc/modules")
                        return True
        except Exception as e:
            print(f"Failed to read /proc/modules: {e}")

        print("✗ No TAP/TUN driver found")
        return False

    except Exception as e:
        print(f"Error checking TAP driver on Linux: {e}")
        return False

def check_linux_openvpn():
    """Check for OpenVPN on Linux."""
    try:
        # Check if openvpn is in PATH
        if shutil.which("openvpn"):
            print("✓ OpenVPN found in PATH")
            return True
        
        # Check common paths
        openvpn_paths = [
            "/usr/sbin/openvpn",
            "/usr/bin/openvpn",
            "/sbin/openvpn",
        ]
        
        for path in openvpn_paths:
            if os.path.exists(path):
                print(f"✓ OpenVPN found at: {path}")
                return True
        
        print("✗ OpenVPN not found")
        return False
    
    except Exception as e:
        print(f"Error checking OpenVPN on Linux: {e}")
        return False

# --- macOS Checks ---
def check_macos_tap_driver():
    """Check for TAP/TUN driver on macOS."""
    try:
        print("Checking macOS TAP/TUN driver...")
        
        # Method 1: Check for TUN/TAP kext
        try:
            result = subprocess.run(['kextstat'], capture_output=True, text=True, timeout=10)
            if result.returncode == 0:
                output_lower = result.stdout.lower()
                if 'tun' in output_lower or 'tap' in output_lower:
                    print("✓ Found TUN/TAP kernel extension")
                    return True
        except Exception as e:
            print(f"kextstat check failed: {e}")

        # Method 2: Check device files
        tun_tap_devices = ['/dev/tun0', '/dev/tap0']
        for i in range(16):  # Check tun0-tun15, tap0-tap15
            tun_tap_devices.extend([f'/dev/tun{i}', f'/dev/tap{i}'])
        
        for device in tun_tap_devices:
            if os.path.exists(device):
                print(f"✓ Found device: {device}")
                return True

        # Method 3: Check network interfaces
        try:
            result = subprocess.run(['ifconfig'], capture_output=True, text=True, timeout=10)
            if result.returncode == 0:
                output_lower = result.stdout.lower()
                if 'tun' in output_lower or 'tap' in output_lower:
                    print("✓ Found TUN/TAP network interface")
                    return True
        except Exception as e:
            print(f"ifconfig check failed: {e}")

        # Method 4: Check for common TUN/TAP installations
        tap_paths = [
            "/Library/Extensions/tap.kext",
            "/Library/Extensions/tun.kext",
            "/System/Library/Extensions/tap.kext",
            "/System/Library/Extensions/tun.kext",
        ]
        
        for path in tap_paths:
            if os.path.exists(path):
                print(f"✓ Found TUN/TAP kext at: {path}")
                return True

        print("✗ No TAP/TUN driver found")
        return False

    except Exception as e:
        print(f"Error checking TAP driver on macOS: {e}")
        return False

def check_macos_openvpn():
    """Check for OpenVPN on macOS."""
    try:
        # Check if openvpn is in PATH
        if shutil.which("openvpn"):
            print("✓ OpenVPN found in PATH")
            return True
        
        # Check common paths
        openvpn_paths = [
            "/usr/local/bin/openvpn",
            "/opt/homebrew/bin/openvpn",
            "/usr/bin/openvpn",
            "/Applications/OpenVPN Connect.app",
            "/Applications/Tunnelblick.app",
        ]
        
        for path in openvpn_paths:
            if os.path.exists(path):
                print(f"✓ OpenVPN found at: {path}")
                return True
        
        print("✗ OpenVPN not found")
        return False
    
    except Exception as e:
        print(f"Error checking OpenVPN on macOS: {e}")
        return False

def main():
    """Main function to check both TAP driver and OpenVPN."""
    print("=" * 50)
    print("TAP Driver and OpenVPN Detection")
    print("=" * 50)
    
    tap_installed = is_tap_driver_installed()
    openvpn_installed = is_openvpn_installed()
    
    print("\n" + "=" * 50)
    print("RESULTS:")
    print(f"TAP Driver: {'✓ INSTALLED' if tap_installed else '✗ NOT FOUND'}")
    print(f"OpenVPN:    {'✓ INSTALLED' if openvpn_installed else '✗ NOT FOUND'}")
    print("=" * 50)
    
    if not tap_installed and not openvpn_installed:
        print("\nNeither TAP driver nor OpenVPN was found.")
        sys.exit(1)
    elif not tap_installed:
        print("\nWarning: TAP driver not found. OpenVPN may not work properly.")
        sys.exit(1)
    elif not openvpn_installed:
        print("\nTAP driver found but OpenVPN is not installed.")
        sys.exit(1)
    else:
        print("\nBoth TAP driver and OpenVPN are available!")
        sys.exit(0)

if __name__ == "__main__":
    main()