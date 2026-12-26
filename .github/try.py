import logging, plistlib, subprocess, sys, time
from pathlib import Path
sys.path.insert(0, ".")
from immersionvpn import system, tor, tray
logging.basicConfig(level=logging.INFO)
states = []; print("browser", tor.find_browser())
w = tor.TorWindow(Path.home() / "tor-test", "", lambda *s: (states.append(s), print(s, flush=True))); w.start()
end = time.time() + 70
while time.time() < end and (not states or states[-1][0] not in ("connected", "failed")): time.sleep(.3)
time.sleep(8); subprocess.run(["screencapture", "-x", "screen-tor.png"]); w.stop(); time.sleep(2); print(states[-1:], subprocess.run(["pgrep", "-lf", "tor-test"], capture_output=True, text=True).stdout[:300])
system.command = lambda *a: ("/Applications/Immersion VPN.app/Contents/MacOS/ImmersionVPN", list(a), None)
path, data = tray._starter(); path.parent.mkdir(exist_ok=True); path.write_bytes(data)
sh = lambda c: print("$", c, subprocess.run(c, shell=True, capture_output=True, text=True), flush=True)
sh(f"plutil -lint '{path}'; launchctl bootstrap gui/$(id -u) '{path}'; sleep 8; pgrep -lf 'Immersion VPN.app'"); subprocess.run(["screencapture", "-x", "screen-start.png"])
sh("pkill -TERM -f 'Immersion VPN.app'; sleep 5; pgrep -lf 'Immersion VPN.app'")
