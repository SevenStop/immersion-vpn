"""Stands in for openvpn.exe. The profile's remote host picks the behaviour."""
import re
import socket
import sys
import time

text = sys.stdin.read()
port = int(re.search(r"^management 127\.0\.0\.1 (\d+)", text, re.M)[1])
mode = re.search(r"^remote (\S+)", text, re.M)[1]
management = socket.create_connection(("127.0.0.1", port))


def say(line):
    print("2026-01-01 00:00:00", line, flush=True)


if mode == "refused":
    say("AUTH: Received control message: AUTH_FAILED")
    sys.exit(1)
if mode == "errors":
    say("Initialization Sequence Completed With Errors ( see ... )")
elif mode != "silent":
    say("Initialization Sequence Completed")
if mode == "drops":
    time.sleep(0.2)
    say("SIGUSR1[soft,ping-restart] received, process restarting")
    sys.exit(1)
if mode == "stubborn":
    time.sleep(60)
management.sendall(b">BYTECOUNT:2000,300\r\n>STATE:1,CONNECTED,SUCCESS,10.8.0.6,192.0.2.1\r\n")
said = b""
while b"SIGTERM" not in said:
    more = management.recv(100)
    if not more:
        break
    said += more
