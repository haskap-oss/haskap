# tests/entries/test_native_forward_env.py
# Purpose: haskap-helper's native way out and environment starter
#   (harness/platform/shared/sandbox-helpers/src/claude_forward.rs, env_exec.rs, sharing env_fd.rs) against the Python
#   scripts they stand in for (harness/subscription/claude_forward.py,
#   harness/runtime/env_exec.py: the reference), each run both ways in a network and pid
#   namespace of its own: what each client of the forwarder's port gets and what the gate is
#   sent for generated connections and gate answers; and for both, the command's whole start
#   (argv, environment, signals, descriptors) with each environment given through a descriptor
#   (broken ones included) and each command found on PATH or not, all of which must be the
#   same. Also: the jail starts them, and the lookup chooses them on Linux alone.
# Used by: pytest (needs a built haskap-helper: cargo build --release in harness/platform/shared/sandbox-helpers, and a
#   sandbox with ip and nft; skipped without them).

from __future__ import annotations

import json
import os
import random
import shutil
import sys
import tempfile
from pathlib import Path

import pytest

from adapters._shared.injail import helper_bin
from harness.runtime import env_exec, jail, jail_tie
from harness.subscription import claude_forward
from tests.platform.linux.test_native_netjail_forward import (
    ENVS,
    ON_PLAIN,
    START,
    Gate,
    _ready,
    comparable,
    exceptions,
    jailed,
    probe,
)

PYTHON = "/usr/bin/python3"
FORWARD, ENV_EXEC = Path(claude_forward.__file__), Path(env_exec.__file__)
BINARY = helper_bin.built() if sys.platform == "linux" else None
SEED = 20261222
PORT = 18080

pytestmark = [
    pytest.mark.skipif(BINARY is None, reason="no current haskap-helper is built "
                                              "(cargo build --release in harness/platform/shared/sandbox-helpers)"),
    pytest.mark.skipif(not _ready(), reason="no sandbox, or ip, nft or unshare are missing"),
]


def forms(script: Path) -> dict:
    return {"python": [PYTHON, "-I", str(script)], "native": [str(BINARY), str(script)]}


# ------------------------------------------------------------------------- the way out

def test_the_way_out_carries_the_same_on_generated_connections():
    r = random.Random(SEED)
    cases, tunnels = [], {}
    for i in range(300):
        ip = f"203.0.{113 + i // 250}.{1 + i % 250}"
        first = b"PLAIN " + ip.encode() + b" HTTP/1.1\r\n\r\n" + r.randbytes(r.randrange(3000))
        tunnels[ip.encode()] = (r.choice(ON_PLAIN), len(first) - len(first.partition(
            b"\r\n\r\n")[0]) - 4, r.choice([b"", b"reply " + ip.encode(), r.randbytes(9000)]))
        cases.append({"kind": "tcp", "host": "127.0.0.1", "port": PORT, "data": first.hex()})
    out = {}
    for name, start in forms(FORWARD).items():
        folder = tempfile.mkdtemp(prefix="nfe")
        try:
            gate = Gate(os.path.join(folder, "gate.sock"), tunnels=tunnels)
            Path(folder, "cases.json").write_text(json.dumps(cases))
            code, _stdout, stderr = jailed(start, [str(PORT), os.path.join(folder, "gate.sock")],
                                          [PYTHON, "-I", probe(), os.path.join(folder, "cases.json"),
                                           os.path.join(folder, "out.json")])
            assert code == 0, (code, stderr)
            out[name] = (json.loads(Path(folder, "out.json").read_text()), sorted(gate.got),
                         exceptions(stderr))
            gate.close()
        finally:
            shutil.rmtree(folder, ignore_errors=True)
    for i, (a, b) in enumerate(zip(out["python"][0], out["native"][0], strict=True)):
        assert a == b, f"case {i}\npython: {a!r}\nnative: {b!r}"
    assert out["python"][1:] == out["native"][1:]


# ------------------------------------------------------------------------- the command's start

# Returns: Each form of ``script``'s (exit status, the command's report, stderr as compared),
#   started with ``before`` (a function of the folder and the descriptor's argument list) and
#   ``command`` (a function of the folder), the environment ``env_bytes`` given through a
#   descriptor when not None, this process's environment ``env``.
def started(script, before, command, env_bytes=None, env=None):
    out = {}
    for name, start in forms(script).items():
        folder = tempfile.mkdtemp(prefix="nfs")
        fds, extra = (), []
        try:
            Path(folder, "start.sh").write_text(START)
            os.chmod(os.path.join(folder, "start.sh"), 0o755)
            if env_bytes is not None:
                Path(folder, "env.json").write_bytes(env_bytes.replace(b"<F>", folder.encode()))
                fd = os.open(os.path.join(folder, "env.json"), os.O_RDONLY)
                fds, extra = (fd,), [str(fd)]
            code, stdout, stderr = jailed(start, before(folder, extra), command(folder),
                                          pass_fds=fds, env=env)
            lines = [ln.replace(folder.encode(), b"<F>").replace(folder.encode().hex().encode(),
                                                                 b"<FH>")
                     for ln in stdout.splitlines() if not ln.startswith(b"relay:")]
            out[name] = (code, lines, [ln.replace(folder.encode(), b"<F>")
                                       for ln in comparable(stderr)])
        finally:
            for fd in fds:
                os.close(fd)
            shutil.rmtree(folder, ignore_errors=True)
    return out["python"], out["native"]


def _forward_args(folder, fd):
    return [*(["--env-fd", *fd] if fd else []), str(PORT), os.path.join(folder, "gate.sock")]


def _env_exec_args(folder, fd):
    return [fd[0] if fd else "0"]


ENV_FOR_PATH = [b'{"PATH": "<F>:/usr/bin", "A": "1"}', b'{"PATH": "/nonexistent:<F>"}',
                b'{"PATH": ""}', b'{"A": "1"}', b'{"PATH": "<F>/"}']
COMMANDS = [lambda f: [os.path.join(f, "start.sh"), "x"], lambda f: ["start.sh", "a b"],
            lambda f: ["missing-program"], lambda f: ["/nonexistent/program"]]


@pytest.mark.parametrize("env_bytes", ENVS, ids=range(len(ENVS)))
@pytest.mark.parametrize("script", [FORWARD, ENV_EXEC], ids=["forward", "env_exec"])
def test_the_command_starts_the_same_with_each_environment(script, env_bytes):
    if env_bytes is None and script == ENV_EXEC:
        pytest.skip("env_exec always reads one")
    before = _forward_args if script == FORWARD else _env_exec_args
    py, native = started(script, before, lambda f: [os.path.join(f, "start.sh")], env_bytes)
    assert py == native


@pytest.mark.parametrize("c", range(len(COMMANDS)))
@pytest.mark.parametrize("e", range(len(ENV_FOR_PATH)))
@pytest.mark.parametrize("script", [FORWARD, ENV_EXEC], ids=["forward", "env_exec"])
def test_the_command_is_found_on_the_path_the_same(script, c, e):
    before = _forward_args if script == FORWARD else _env_exec_args
    py, native = started(script, before, COMMANDS[c], ENV_FOR_PATH[e])
    assert py == native


@pytest.mark.parametrize("c", range(len(COMMANDS)))
def test_the_way_out_without_a_descriptor_finds_the_command_the_same(c):
    py, native = started(FORWARD, _forward_args, COMMANDS[c],
                         env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"})
    assert py == native


# ------------------------------------------------------------------------- choosing the binary

def test_the_jail_starts_them_natively_and_the_lookup_chooses_them_on_linux_alone(monkeypatch):
    monkeypatch.delenv(helper_bin.ENV, raising=False)
    assert helper_bin.binary(FORWARD) == BINARY and helper_bin.binary(ENV_EXEC) == BINARY
    fwd = jail.Forward(socket=Path("/tmp/x.sock"), forwarder=FORWARD, port=PORT, python=PYTHON,
                       helper=str(BINARY))
    assert fwd.wrap(["prog"], 7) == [str(BINARY), f"{jail.RELAY_DIR}/claude_forward.py",
                                     "--env-fd", "7", str(PORT), fwd.inside, "--", "prog"]
    m = fwd.mounts()
    assert ("--ro-bind", str(FORWARD), f"{jail.RELAY_DIR}/claude_forward.py") in zip(m, m[1:], m[2:])
    spec = jail.JailSpec(chdir=Path("/tmp"), env_fd=7, env_helper=str(BINARY))
    assert jail.started(spec, ["prog"]) == jail_tie.started(
        [str(BINARY), f"{jail.RELAY_DIR}/env_exec.py", "7", "--", "prog"])
    monkeypatch.setattr(sys, "platform", "darwin")
    assert helper_bin.binary(FORWARD) is None and helper_bin.binary(ENV_EXEC) is None


# A real jail (bubblewrap), its way out and its environment both started natively: the program
# is given exactly the environment from its descriptor, reaches the gate through the forwarder,
# and the forwarder that stays in the jail is the binary.
JAILED = r"""
import json, os, socket, sys
s = socket.create_connection(("127.0.0.1", int(sys.argv[1])), timeout=10)
s.sendall(b"PLAIN 203.0.113.1 HTTP/1.1\r\n\r\nhello")
got = b""
while True:
    chunk = s.recv(65536)
    if not chunk:
        break
    got += chunk
relay = sorted(os.readlink(f"/proc/{p}/exe").rsplit("/", 1)[-1] for p in os.listdir("/proc")
               if p.isdigit() and p != str(os.getpid()) and os.path.exists(f"/proc/{p}/exe"))
print(json.dumps({"env": dict(os.environ), "got": got.decode(), "relay": relay}))
"""


@pytest.mark.parametrize("native", [False, True], ids=["python", "native"])
def test_a_real_jail_starts_its_program_and_way_out_the_same(tmp_path, native):
    import subprocess

    from tests.entries.test_run_entry import _bwrap_works

    if not _bwrap_works():
        pytest.skip("bubblewrap cannot start a sandbox here")
    gate = Gate(str(tmp_path / "gate.sock"), tunnels={
        b"203.0.113.1": (b"HTTP/1.1 200 Connection established\r\n\r\n", 5, b"world")})
    program = tmp_path / "jailed.py"
    program.write_text(JAILED)
    helper = str(BINARY) if native else None
    fwd = jail.Forward(socket=Path(gate.path), forwarder=FORWARD, port=PORT, python=PYTHON,
                       helper=helper)
    r, w = os.pipe()
    given = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "GIVEN": "\u00e9 yes"}
    os.write(w, json.dumps(given).encode())
    os.close(w)
    spec = jail.JailSpec(chdir=tmp_path, mounts=(jail.ro(program),), forward=fwd, env_fd=r,
                         env_helper=helper)
    argv = jail.argv(spec, ["/usr/bin/python3", "-I", str(program), str(PORT)],
                     missing=RuntimeError())
    try:
        done = subprocess.run(argv, capture_output=True, timeout=60, pass_fds=(r,), check=False,
                              env={"PATH": "/usr/bin:/bin"})
    finally:
        os.close(r)
        gate.close()
    said = json.loads(done.stdout or b"{}") if done.returncode == 0 else {}
    # (The forwarder carries the gate's answer as it is, its head included.)
    assert said.get("got") == "HTTP/1.1 200 Connection established\r\n\r\nworld", \
        done.stderr.decode()[-2000:]
    assert said["env"] == given
    assert ("haskap-helper" in said["relay"]) == native, said["relay"]


def test_the_browsers_forwarder_starts_natively_beside_the_entry():
    from harness.runtime import browser_relay

    if browser_relay.MAC:
        pytest.skip("a Mac jail reaches the relay at its loopback address")
    argv = browser_relay.BrowserService.wrap(["prog"], PYTHON, str(BINARY))
    assert argv == [str(BINARY), f"{jail.RELAY_DIR}/claude_forward.py",
                    str(browser_relay.CDP_PORT), browser_relay.CDP_INSIDE, "--", "prog"]
    assert browser_relay.BrowserService.wrap(["prog"], PYTHON)[:3] == [
        PYTHON, "-I", browser_relay.FORWARD_INSIDE]
