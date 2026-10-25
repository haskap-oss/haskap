# tests/security/test_socket_paths.py
# Purpose: Checks that a sandboxed run's tool socket is reachable however deep
#   its temporary directory is, and is no more reachable than its own user.
# Used by: pytest (scripts/run_tests.py collects it).
#
# A socket's address holds at most 107 bytes (AF_UNIX), and the run's private
# /tmp is made in the temporary directory (a test root's, a person's TMPDIR).
# The supervisor reaches it through a short alias of its own
# (sandbox.socket_alias), so the role's tool socket, bound inside the sandbox
# as /tmp/haskap-tools-*.sock, is reached from a provider runtime's own sandbox
# at the address the broker gives it (broker.Broker._tools_socket). The alias is
# in a directory of this user's alone, the socket keeps mode 0600, and both are
# gone with the run. Real bubblewrap, both sandboxes.

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.runtime import sandbox
from harness.subscription import broker, codex_runtime

ROOT = Path(__file__).resolve().parents[2]
# The longest name the broker accepts for a tool socket.
NAME = "haskap-tools-" + "x" * 64 + ".sock"
ALIAS_LEN = len(str(sandbox.ALIAS_BASE / (sandbox.ALIAS_PREFIX + "abcdefgh") / "t"))

# The role's tool server, as plan_role starts one inside the run's sandbox.
SERVER = f"""
import os, socket
s = socket.socket(socket.AF_UNIX)
s.bind("/tmp/{NAME}")
os.chmod("/tmp/{NAME}", 0o600)
s.listen(1)
s.settimeout(60)
c, _ = s.accept()
c.sendall(b"tools:" + c.recv(64))
"""
# The MCP bridge's side, inside a provider runtime's sandbox.
BRIDGE = """
import socket, sys
c = socket.socket(socket.AF_UNIX)
c.connect(sys.argv[1])
c.sendall(b"hello")
print(c.recv(64).decode())
"""


# Boundary: the tool socket's address and permissions. With the temporary
# directory at depth 0 and 120 characters, a bridge in a provider runtime's
# sandbox reaches the run sandbox's tool socket through the alias: the address
# has one fixed length within 107 bytes, the socket is 0600, the alias directory
# and private /tmp are 0700 and this user's, and both are gone afterwards.
@pytest.mark.skipif(shutil.which("bwrap") is None, reason="no bubblewrap here")
@pytest.mark.parametrize("depth", [0, 120])
def test_the_tool_socket_is_reached_at_one_short_private_address_at_any_depth(
        tmp_path, monkeypatch, depth):
    deep = Path(tempfile.mkdtemp(prefix="hsp-", dir="/tmp"))
    try:
        base = deep / ("d" * depth if depth else "")
        base.mkdir(parents=True, exist_ok=True)
        monkeypatch.setattr(tempfile, "tempdir", str(base))
        _served_and_reached(base, tmp_path, deep=bool(depth))
    finally:
        shutil.rmtree(deep, ignore_errors=True)


# Runs the SERVER program supervised in a run sandbox whose services callback
# starts reach() on the alias, then asserts the address length, permissions and
# clean-up. `deep` says the private /tmp's own path exceeds the AF_UNIX limit.
def _served_and_reached(base: Path, tmp_path: Path, *, deep: bool) -> None:
    seen: dict = {}

    # Waits for the tool socket at the broker's host address, records its stat and
    # the alias's, and runs the BRIDGE program in a Codex runtime jail with only
    # that socket allowed.
    def reach(alias: Path) -> None:
        host = broker.Broker._tools_socket(SimpleNamespace(private_tmp=alias), "/tmp/" + NAME)
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and not host.exists():
            time.sleep(0.05)
        seen.update(host=host, socket=os.stat(host), alias_dir=os.stat(alias.parent),
                    real=os.path.realpath(alias), private=os.stat(os.path.realpath(alias)))
        home = tmp_path / "runtime-home"
        home.mkdir(exist_ok=True)
        (home / "bridge.py").write_text(BRIDGE)
        argv = codex_runtime.jail_argv(["/usr/bin/python3", "-I", str(home / "bridge.py"),
                                        str(host)], home=home, workdir=home,
                                       binary_dir=home, sockets=[host])
        seen["bridge"] = subprocess.run(argv, capture_output=True, text=True, timeout=60,
                                        check=False, env={"PATH": "/usr/bin:/bin"})

    # Sandbox services callback: records the alias, starts reach() in a thread and
    # returns no environment and a join function as the clean-up.
    def services(alias: Path):
        seen["alias"] = alias
        t = threading.Thread(target=reach, args=(alias,), daemon=True)
        t.start()
        return {}, lambda: t.join(timeout=60)

    code = sandbox.run_supervised(["/usr/bin/python3", "-I", "-c", SERVER], sandbox.Binds(),
                                  cwd=ROOT, services=services)

    bridge, host, alias = seen.get("bridge"), seen.get("host"), seen["alias"]
    assert bridge is not None and bridge.stdout.strip() == "tools:hello", (
        code, bridge and bridge.stderr[-1500:])
    assert code == 0
    # The address: one length, however deep the private /tmp is.
    assert broker.TOOLS_SOCKET.match(host.name)
    assert len(str(alias)) == ALIAS_LEN and len(os.fsencode(host)) <= 107
    if deep:
        assert len(os.fsencode(Path(seen["real"]) / NAME)) > 107, "the private /tmp itself is too deep"
    # Its permissions: the socket the server's alone, the alias's directory
    # and the private /tmp this user's alone.
    assert stat.S_ISSOCK(seen["socket"].st_mode) and stat.S_IMODE(seen["socket"].st_mode) == 0o600
    for d in (seen["alias_dir"], seen["private"]):
        assert stat.S_IMODE(d.st_mode) == 0o700 and d.st_uid == os.getuid()
    assert seen["real"].startswith(str(base) + os.sep)
    # And both gone with the run.
    assert not os.path.lexists(alias) and not alias.parent.exists()
