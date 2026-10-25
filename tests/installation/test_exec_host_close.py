# tests/installation/test_exec_host_close.py
# Purpose: Checks that when ending a host's shared ssh connection (ssh -O exit) takes too
#   long, trusting a key and removing the host each refuse with a HostError and change
#   nothing, and that stopping (close_all) still goes on.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The ssh on PATH is a stand-in script that hangs on "-O exit"; no connection is made.

from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path

import pytest

from harness.runtime import exec_hosts

OFFERED = {"type": "ED25519", "fingerprint": "SHA256:new",
           "line": "[127.0.0.1]:2222 ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAnew"}
PINNED = {"type": "ED25519", "fingerprint": "SHA256:old",
          "line": "[127.0.0.1]:2222 ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAold"}


# A registered host with a pinned and an offered key, a home of the test's own, a short
# XDG_RUNTIME_DIR, and an ssh on PATH that hangs on "-O exit" (CLOSE_SECONDS made short).
@pytest.fixture
def stuck(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / ".ssh").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    run = Path(tempfile.mkdtemp(prefix="hx", dir="/tmp"))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(run))
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    ssh = bin_dir / "ssh"
    ssh.write_text("#!/bin/sh\nfor a in \"$@\"; do [ \"$a\" = exit ] && exec sleep 30; done\nexit 255\n")
    ssh.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr(exec_hosts, "CLOSE_SECONDS", 0.5)
    exec_hosts._save([{"id": "host-0000cccc", "label": "lab", "host": "127.0.0.1", "port": 2222,
                       "user": "runner", "key_path": str(home / ".ssh" / "id_x"),
                       "pinned": [PINNED], "offered": [OFFERED], "added_at": 0, "last": None}])
    yield "host-0000cccc"
    shutil.rmtree(run, ignore_errors=True)


# Checks that a stuck ssh -O exit makes trust refuse with a HostError and keeps the old key
# pinned and the new one offered.
def test_trusting_refuses_and_pins_nothing_while_the_old_connection_does_not_end(stuck):
    with pytest.raises(exec_hosts.HostError, match="did not end within 0.5 seconds; nothing was changed"):
        exec_hosts.trust(stuck, ["SHA256:new"])
    h = exec_hosts.get(stuck)
    assert [k["fingerprint"] for k in h["pinned"]] == ["SHA256:old"]
    assert [k["fingerprint"] for k in h["offered"]] == ["SHA256:new"]


# Checks that a stuck ssh -O exit makes forget refuse with a HostError and keeps the host.
def test_removing_refuses_and_keeps_the_host_while_its_connection_does_not_end(stuck):
    with pytest.raises(exec_hosts.HostError, match="did not end"):
        exec_hosts.forget(stuck)
    assert [h["id"] for h in exec_hosts.load()] == [stuck]


# Checks that close_all, run when the UI server stops, goes on past a stuck host.
def test_stopping_goes_on_past_a_connection_that_does_not_end(stuck):
    exec_hosts.close_all()
