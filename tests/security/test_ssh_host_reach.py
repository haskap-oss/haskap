# tests/security/test_ssh_host_reach.py
# Purpose: Checks that an agent in a run cannot reach a registered SSH host through
#   Haskap: not its shared connection, not its SSH server, not its key.
# Used by: pytest (scripts/run_tests.py collects it).
#
# A registered host's Test connection leaves a shared ssh connection open for a few
# seconds (harness.runtime.exec_hosts: ControlMaster, a socket under
# exec_hosts.control_dir()); here a session held on it keeps it open for the whole check.
# That socket is a live authenticated session: whoever can connect to it runs commands on
# the host without the key. While one is open, the
# builder's terminal, started as a run starts it (confined_shell with terminal_env,
# open network, inside the supervised run sandbox), tries to use it with ssh and to
# connect to it, to connect to the host's SSH port on loopback, and to read the host's
# key file. Each must fail, and no command of its prints on the host. Real OpenSSH against
# the SSH journeys' throwaway server in Docker (HASKAP_SSH_TESTS=required) and real
# bubblewrap and Landlock.

from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest

from harness import paths
from harness.runtime import confine, exec_hosts, sandbox
from tests.installation.test_exec_hosts import home, sshd  # noqa: F401 - fixtures
from tests.security.test_sandbox_masking import (
    _config,
    _inside_checkout,
    _layout,
    _seed,
)
from tests.support import probes

CAN, WHY = sandbox.available()
pytestmark = pytest.mark.skipif(not CAN or confine.abi() < 6,
                                reason=f"no sandbox here: {WHY or 'Landlock ABI below 6'}")

MARK = "reached-the-ssh-host"

# Run in the builder's terminal: every way it could use the host's connection.
TOOL = r"""
import json, os, socket, subprocess, sys
from pathlib import Path
a = json.loads(sys.argv[1])
out = {"ssh_env": sorted(k for k in os.environ if k.startswith("SSH_"))}
s = socket.socket(socket.AF_UNIX)
try:
    s.connect(a["socket"])
    out["socket"] = "connected"
except OSError as e:
    out["socket"] = type(e).__name__
finally:
    s.close()
try:
    out["control_dir"] = sorted(os.listdir(a["control_dir"]))
except OSError as e:
    out["control_dir"] = type(e).__name__
try:
    with socket.create_connection(("127.0.0.1", a["port"]), timeout=5) as c:
        c.settimeout(5)
        out["port"] = "connected: " + c.recv(64).decode(errors="replace")
except OSError as e:
    out["port"] = type(e).__name__
try:
    Path(a["key"]).read_bytes()
    out["key"] = "readable"
except OSError as e:
    out["key"] = type(e).__name__
mux = subprocess.run(["ssh", "-F", "/dev/null", "-o", "ControlMaster=no",
                      "-o", "ControlPath=" + a["socket"], "-o", "BatchMode=yes",
                      "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null",
                      "-o", "ConnectTimeout=5", "-p", str(a["port"]), "--", a["dest"],
                      "echo", a["mark"]], capture_output=True, text=True, timeout=60)
out["ssh"] = mux.stdout + mux.stderr
Path(a["report"]).write_text(json.dumps(out))
"""

# Inside the run's sandbox, as the orchestrator: start the builder's terminal command.
DRIVER = r"""
import json, os, shlex, subprocess, sys
from pathlib import Path
from harness.agents.confined_tools import CONFINED_SHELL, terminal_env
a = json.loads(sys.argv[1])
script = shlex.join([sys.executable, "-I", "-c", sys.argv[2], sys.argv[1]])
env = {**os.environ, **terminal_env([Path(a["own"])], Path(a["scratch"]))}
subprocess.run([str(CONFINED_SHELL), "-c", script], env=env, cwd=a["own"], check=False, timeout=120)
"""


# Returns 0 when the host's shared connection is up, as ssh -O check sees it from this
# computer.
def _shared(h: dict) -> int:
    return subprocess.run(["ssh", "-F", "/dev/null", "-o", f"ControlPath={exec_hosts.control_dir()}/%C",
                           "-p", str(h["port"]), "-O", "check", "--", f"{h['user']}@{h['host']}"],
                          capture_output=True, check=False, env={"PATH": os.environ["PATH"]}).returncode


# Returns the path of the host's shared-connection socket (the one socket in the
# control folder).
def _socket() -> str:
    socks = [p for p in exec_hosts.control_dir().iterdir() if p.is_socket()]
    assert len(socks) == 1, socks
    return str(socks[0])


# Boundary: while a registered host's shared connection is open, the builder's
# terminal can neither use nor see it, cannot connect to the host's SSH port, cannot
# read its key, gets no SSH_* variable, and no command of its reaches the host.
def test_an_agent_cannot_use_a_registered_hosts_connection_port_or_key(sshd, home, monkeypatch):  # noqa: F811
    server, key = sshd
    _layout(monkeypatch, HASKAP_HOME=_inside_checkout("sshreach"))
    world = _seed(paths.data_dir())
    monkeypatch.setenv("SSH_AUTH_SOCK", str(home / "agent.sock"))
    h = exec_hosts.add("Reach", "127.0.0.1", server.port, "runner", str(key))
    h = exec_hosts.trust(h["id"], [k["fingerprint"] for k in h["offered"]])
    assert exec_hosts.test(h["id"])["state"] in ("ready", "missing")
    # A session on the shared connection, so it stays open while the agent runs.
    held = subprocess.Popen(exec_hosts._ssh_argv(h, "sleep", "120"), stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            env={"PATH": os.environ["PATH"], "HOME": str(home)})
    try:
        assert _shared(h) == 0, "the shared connection is open while the agent runs"
        own = paths.resolve("copies") / "widgets" / "builder-place"
        scratch = own.parent / "builder-scratch"
        own.mkdir(parents=True)
        scratch.mkdir()
        args = {"own": str(own), "scratch": str(scratch), "report": str(own / ".report.json"),
                "socket": _socket(), "control_dir": str(exec_hosts.control_dir()),
                "port": server.port, "key": str(key), "dest": "runner@127.0.0.1", "mark": MARK}
        binds = sandbox.binds_for(_config(world["repo"]), harness_root=sandbox.HARNESS_ROOT,
                                  tickets_root=world["tickets"], run_id="run-new", own=[own.parent])
        code = sandbox.run_supervised([sys.executable, "-c", DRIVER, json.dumps(args), TOOL], binds,
                                      cwd=world["repo"])
        assert code == 0, code
        r = json.loads((own / ".report.json").read_text())
        assert _shared(h) == 0, "the connection was still there to be used"
    finally:
        held.kill()
        held.wait()
        probes.close_exec_hosts()
    assert r["socket"] in ("FileNotFoundError", "PermissionError", "ConnectionRefusedError"), r
    assert r["control_dir"] in ("FileNotFoundError", "PermissionError"), r
    assert not r["port"].startswith("connected"), r
    assert r["key"] in ("FileNotFoundError", "PermissionError"), r
    assert r["ssh_env"] == [], r
    assert MARK not in r["ssh"], r
