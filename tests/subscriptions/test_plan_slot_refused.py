# tests/subscriptions/test_plan_slot_refused.py
# Purpose: Checks that a plan broker refusing a place request (a wrong key) ends the wait
#   for an account place instead of polling forever, while a place held by others is
#   still waited for.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import asyncio
import json
import shutil
import socket
import tempfile
import threading
from pathlib import Path

from harness.subscription import account_slots, broker


# Starts a Unix socket server that answers every request line with reply; returns
# (path, stop).
def _server(reply: dict):
    d = Path(tempfile.mkdtemp(prefix="wfr-s-", dir="/tmp"))
    path = d / "b.sock"
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(str(path))
    srv.listen(8)

    # Answers each connection's first line with reply.
    def serve():
        while True:
            try:
                conn, _ = srv.accept()
            except OSError:
                return
            with conn:
                f = conn.makefile("rw", encoding="utf-8")
                f.readline()
                f.write(json.dumps(reply) + "\n")
                f.flush()

    threading.Thread(target=serve, daemon=True).start()

    # Closes the server and removes its folder.
    def stop():
        srv.close()
        shutil.rmtree(d, ignore_errors=True)

    return str(path), stop


# The broker refuses the key: take returns at once (an unheld place), it does not poll.
def test_a_refused_request_ends_the_wait(monkeypatch):
    path, stop = _server({"held": False, "refused": True, "holders": []})
    try:
        monkeypatch.setenv(broker.SOCKET_ENV, path)
        monkeypatch.setenv(broker.KEY_ENV, "wrong")
        slot = asyncio.run(asyncio.wait_for(account_slots.take("claude-code", 1), 5))
        assert isinstance(slot, account_slots.Slot)
    finally:
        stop()


# Every place is held by another run: try_take reports the holders and holds nothing.
def test_places_held_by_others_are_still_waited_for(monkeypatch):
    path, stop = _server({"held": False, "holders": ["run-other"]})
    try:
        monkeypatch.setenv(broker.SOCKET_ENV, path)
        monkeypatch.setenv(broker.KEY_ENV, "k")
        assert account_slots.try_take("claude-code", 1) == (None, ["run-other"])
    finally:
        stop()
