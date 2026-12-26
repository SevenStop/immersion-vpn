import socket, subprocess, sys, time
sys.path.insert(0, ".")
from immersionvpn import engine, helper, killswitch, unix
from immersionvpn.config import to_plain
from immersionvpn.servers import download_feed, parse_feed
def sh(c): print("$", c, "\n", subprocess.run(c, shell=True, capture_output=True, text=True).stdout[-3500:], flush=True)
ours = killswitch.local_address(); name = unix.interface_of(ours)
def tries(tag):
    print("==", tag, name)
    for label, address, scope in (("address", 1, 0), ("scope", 0, 1), ("both", 1, 1)):
        with socket.socket() as s:
            s.settimeout(4)
            try:
                if address: s.bind((ours, 0))
                if scope: s.setsockopt(socket.IPPROTO_IP, 25, socket.if_nametoindex(name))
                s.connect(("1.1.1.1", 443)); print(label, "reached")
            except OSError as e: print(label, repr(e))
    sys.stdout.flush()
tries("before"); sh("netstat -rn -f inet | head -30"); sh(f"route -n get -ifscope {name} 1.1.1.1")
events = []; tasks = helper.Tasks(events.append)
try:
    for server in sorted(parse_feed(download_feed(timeout=60)), key=lambda s: (s.config.port != 443, -s.score))[:12]:
        events.clear(); tasks.connect(1, to_plain(server.config), seconds=20); end = time.time() + 24; state = ""
        while time.time() < end and state not in (engine.CONNECTED, engine.FAILED):
            state = ([e["state"] for e in events if e["event"] == "state"] or [""])[-1]; time.sleep(.2)
        if state == engine.CONNECTED: break
    print(state); tries("with VPN"); sh("netstat -rn -f inet | head -40"); sh(f"route -n get -ifscope {name} 1.1.1.1"); sh("route -n get 1.1.1.1")
finally:
    tasks.close(); time.sleep(1); tries("after"); unix.unset_dns()
