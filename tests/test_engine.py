import subprocess
import sys
import threading
from pathlib import Path

import pytest

from immersionvpn import engine

FAKE = str(Path(__file__).with_name("fake_openvpn.py"))


@pytest.fixture
def start(monkeypatch):
    real = subprocess.Popen
    monkeypatch.setattr(engine.subprocess, "Popen",
                        lambda command, **kw: real([sys.executable, FAKE], **kw))

    def start(mode, timeout=10.0, wait_for=(engine.CONNECTED, engine.FAILED)):
        states, reached = [], threading.Event()

        def on_state(state, message):
            states.append((state, message))
            if state in wait_for:
                reached.set()

        process = engine.VpnProcess("openvpn", f"remote {mode} 1\n", on_state, timeout=timeout)
        process.start()
        assert reached.wait(15)
        return process, states

    return start


def test_connect_then_clean_stop(start):
    process, states = start("good")
    assert process.stop(wait=5)
    assert [state for state, _ in states] == ["connecting", "connected", "disconnected"]
    assert process.stop(wait=1)  # Stopping twice is harmless.


@pytest.mark.parametrize("mode, text", [
    ("refused", "refused"), ("errors", "could not send your traffic"),
])
def test_failures_are_explained(start, mode, text):
    _, states = start(mode)
    assert states[-1][0] == "failed" and text in states[-1][1]


def test_timeout(start):
    _, states = start("silent", timeout=0.5)
    assert states[-1] == ("failed", "The server took too long to respond.")


def test_lost_connection(start):
    _, states = start("drops", wait_for=(engine.FAILED,))
    assert [state for state, _ in states] == ["connecting", "connected", "reconnecting", "failed"]
    assert states[-1][1] == engine.LOST


def test_process_that_will_not_close_is_ended(start):
    process, states = start("stubborn")
    assert process.stop(wait=12)
    assert states[-1][0] == "disconnected"


def test_cancel_before_launch_and_missing_program():
    states = []
    process = engine.VpnProcess("does-not-exist", "", lambda *state: states.append(state))
    process.start()
    process._thread.join(5)
    assert states[-1][0] == "failed"
