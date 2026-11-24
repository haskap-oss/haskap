# tests/entries/test_remote_entry.py
# Purpose: A whole catalog entry run on a machine (harness.entries.remote) for real:
#   a tiny entry, shipped as trees checked by digest there, run in the same bubblewrap jail
#   built by the same code, reaching the model proxy and the risk service here only through
#   the tunnels, its outputs brought back and checked here, its grant revoked; stop through
#   the session; refusals with the reason (no bwrap, another platform, a display, a plan's
#   own sign-in); no credential in anything sent to the machine; trees re-shipped when the
#   copy there changed; archives brought back are checked (no escaping links); the mirror;
#   the support matrix's "machine" cells. The "machine" is this computer through
#   LocalTransport (the tunnels made by relays); the whole Incus path (harness.machines
#   .placement: the step's instance made, its ways home as proxy devices and reverse tunnels,
#   its outputs pulled and checked by their fingerprints, the instance deleted) runs through a
#   stand-in Incus client (tests/machines/incus_standin.py), and its reverse tunnels through
#   real ssh -R when an sshd can be started here without root (HASKAP_TEST_SSHD names an sshd
#   binary, or /usr/sbin/sshd exists).
#   Also the kernel-level exec check (harness.runtime.execve_guard) wired into the broker:
#   an execve-audit entry has a refused program fail with EPERM and both execs recorded; a
#   hooks entry is recorded only.
# Used by: pytest (scripts/run_tests.py collects it). Skipped where bubblewrap cannot
#   start a sandbox here.

from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import socket
import subprocess
import tarfile
import tempfile
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest
import yaml

from harness.entries import (
    broker,
    install,
    registry,
    remote,
    remote_agent,
    support,
    upstream,
)
from harness.entries import run as entry_run
from harness.machines import placement as machine_placement
from harness.runtime import proxy
from tests.entries.test_manifest_and_registry import COMMIT, _m
from tests.entries.test_run_entry import ECHO, RUNNER, _bwrap_works, _Checker, _Model

pytestmark = pytest.mark.skipif(not _bwrap_works(),
                                reason="bubblewrap cannot start a sandbox here")

SECRET = "sk-test-SECRET-never-leaves-home-0123456789"


# A transport that records every command, input and session line it is given.
class _Recording(remote.LocalTransport):

    def __init__(self) -> None:
        super().__init__()
        self.sent: list[bytes] = []

    def run(self, command, *, stdin=None, stdout=None, timeout=remote.COMMAND_TIMEOUT):
        self.sent.append(command.encode())
        if isinstance(stdin, bytes):
            self.sent.append(stdin)
        elif stdin is not None:
            pos = stdin.tell()
            self.sent.append(stdin.read())
            stdin.seek(pos)
        return super().run(command, stdin=stdin, stdout=stdout, timeout=timeout)

    def session(self, command, forwards):
        self.sent.append(command.encode())
        proc = super().session(command, forwards)
        proc.stdin = _Tee(proc.stdin, self.sent)
        return proc


class _Tee:

    def __init__(self, inner, log: list[bytes]) -> None:
        self.inner, self.log = inner, log

    def write(self, data: bytes):
        self.log.append(bytes(data))
        return self.inner.write(data)

    def __getattr__(self, name):
        return getattr(self.inner, name)


# Makes a checkout with one entry (``script`` as its source), its runner, and a broker
# for a run, whose machine "m1" is this computer through ``transport``.
def _world(tmp_path, monkeypatch, *, script: str = ECHO, transport=None, hook: bool = True,
           **changes):
    from harness.paths import harness_root

    co = tmp_path / "co"
    ad = co / "adapters" / "echo_agent_adapter"
    ad.mkdir(parents=True)
    shutil.copytree(harness_root() / "adapters" / "_shared", co / "adapters" / "_shared",
                    ignore=shutil.ignore_patterns("__pycache__"))
    (co / "adapters" / "index.yaml").write_text(yaml.safe_dump({"entries": ["echo-agent"]}))
    changes = {"compute": {"local": True, "machine": True}, **changes}
    (ad / "manifest.yaml").write_text(yaml.safe_dump(_m(**changes)))
    (ad / "runner.py").write_text(RUNNER)
    src = co / "catalog_upstream" / "echo-agent"
    src.mkdir(parents=True)
    (src / "echo_agent.py").write_text(script)
    upstream.write_record(src, repo="https://github.com/e/e", commit=COMMIT, tag="v1",
                          licence="MIT", imported="2026-11-13")
    inst = tmp_path / "inst"
    inst.mkdir()
    (inst / "marker.txt").write_text("installed\n")
    monkeypatch.setattr(install, "installed", lambda entry: inst)
    run_dir = tmp_path / "run"
    (run_dir / "ws").mkdir(parents=True)
    (run_dir / "ws" / "old.txt").write_text("to be removed by the entry\n")
    task = run_dir / "inputs" / "task.md"
    task.parent.mkdir()
    task.write_text("Say hello.")
    ptmp = Path(tempfile.mkdtemp(prefix="hxt-", dir="/tmp"))
    # The machine's folder: short, for its sockets' paths.
    rroot = Path(tempfile.mkdtemp(prefix="hxr-", dir="/tmp"))
    t = transport or _Recording()
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[run_dir],
                      base=co, machines=(lambda mid: t) if hook else None,
                      remote_root=str(rroot)).start()
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Model)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    _Model.seen = []
    state = proxy.ProxyState({}, generations={})
    w = {"co": co, "run": run_dir, "task": task, "ptmp": ptmp, "broker": b, "inst": inst,
         "port": srv.server_address[1], "state": state, "root": rroot, "transport": t}

    def close() -> None:
        b.stop()
        srv.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)
        shutil.rmtree(rroot, ignore_errors=True)

    return w, close


@pytest.fixture
def world(tmp_path, monkeypatch):
    w, close = _world(tmp_path, monkeypatch)
    yield w
    close()


def _run(w, **kw):
    args = {"proxy_state": w["state"], "proxy_port": w["port"], "provider": "openai",
            "workspace": w["run"] / "ws", "outputs_dir": w["run"] / "out",
            "scratch": w["run"] / "scratch", "inputs": {"task": w["task"]},
            "connection": "api_key", "model": "gpt-x", "checker": _Checker(),
            "broker_path": str(w["ptmp"] / broker.SOCKET_NAME), "tmp": w["ptmp"],
            "base": w["co"], "machine": "m1"}
    args.update(kw)
    return entry_run.run_entry("echo-agent", "run", **args)


@pytest.fixture(autouse=True)
def _a_machine_passed(monkeypatch):
    # The support matrix's "machine" cell: one machine passed its test.
    monkeypatch.setattr("harness.machines.placement.any_ready", lambda: "")


# ---------------------------------------------------------------------------------------
# A whole run on the machine


WRITER = ECHO + r'''
ws = os.getcwd()
os.remove(os.path.join(ws, "old.txt"))
os.makedirs(os.path.join(ws, "pkg"), exist_ok=True)
open(os.path.join(ws, "pkg", "new.py"), "w").write("x = 1\n")
os.symlink("pkg/new.py", os.path.join(ws, "link.py"))
'''


def test_an_entry_runs_on_a_saved_machine_through_the_tunnels(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", SECRET)
    monkeypatch.setenv("ANTHROPIC_API_KEY", SECRET)
    w, close = _world(tmp_path, monkeypatch, script=WRITER)
    try:
        events = []
        outcome = _run(w, on_event=events.append)
        trees = {p.name for p in (w["root"] / "trees").iterdir()}
        runs = list((w["root"] / "runs").iterdir())
    finally:
        close()
    assert outcome.status == "completed", outcome
    # Its outputs were written there, brought back and checked here.
    report = (w["run"] / "out" / "report.md").read_text()
    assert "answer: hello from model" in report
    # The risk check is the service here, through the tunnel.
    assert "rm: False" in report and "ls: True" in report
    # No network of its own there either.
    assert "direct: blocked" in report
    # The workspace is synced: a removal, a new file, a link.
    ws = w["run"] / "ws"
    assert not (ws / "old.txt").exists()
    assert (ws / "pkg" / "new.py").read_text() == "x = 1\n"
    assert os.readlink(ws / "link.py") == "pkg/new.py"
    # The model request was admitted and charged here, on the run's grant, then revoked.
    seen = _Model.seen
    assert len(seen) == 1
    token = seen[0]["auth"].removeprefix("Bearer ")
    grant = w["state"].grant_for(token)
    assert grant is not None and grant.entry_id == "echo-agent"
    assert w["state"].refusal_of(grant) == "grant revoked"
    assert events[0]["event"] == "adapter_started" and events[0]["machine"] == "m1"
    # The machine got the grant token and nothing else: no key from this environment.
    sent = b"".join(w["transport"].sent)
    assert SECRET.encode() not in sent
    assert token.encode() in sent
    # The pinned trees are kept there under their digests; the run's folder is gone.
    assert remote_agent.tree_digest(w["co"] / "catalog_upstream" / "echo-agent") in trees
    assert remote_agent.tree_digest(w["co"] / "adapters" / "_shared" / "injail") in trees
    # Only what its jail binds is shipped (this runner does not bind its installation).
    assert remote_agent.tree_digest(w["inst"]) not in trees
    assert runs == []


# An entry whose launch names Haskap's confined shell as its login shell (as Codex's does) and
# keeps its grant from its commands (HASKAP_CLIENT_ONLY); its program runs the grant probe
# through its login shell (as Codex runs a command) and looks at its jail's pid 1 (bubblewrap)
# itself.
GUARDED_RUNNER = r'''
from pathlib import Path
from adapters._shared import grant_env, host_agents, model_env
from harness.entries.contract import LaunchPlan, Outcome

class _Runner:
    def prepare(self, ctx):
        shared = Path(ctx.entry.adapter_dir).parent / "_shared" / "injail"
        shell = host_agents.safe_write_program(ctx.scratch / "confined-shell" / "bash",
                                               host_agents.confined_shell_text(shared))
        env = {**model_env.for_manifest(ctx), "OUT": str(ctx.outputs_dir),
               "HOME": str(ctx.scratch)}
        env.update(grant_env.kept(*[k for k, v in env.items() if v == ctx.proxy_token]))
        return LaunchPlan(argv=("/usr/bin/python3", str(ctx.entry.source_dir / "echo_agent.py")),
                          env=env, chdir=ctx.workspace,
                          ro=(ctx.entry.source_dir, shared),
                          rw=(ctx.workspace, ctx.outputs_dir, ctx.scratch),
                          sealed=(shell.parent,), login_shell=shell)

    def interpret(self, ctx, returncode, outputs, problems):
        if returncode == 0 and not problems:
            return Outcome(status="completed", outputs=outputs)
        return Outcome(status="failed", outputs=outputs, problems=problems,
                       detail=f"exit {returncode}")

RUNNER = _Runner()
'''


def _guarded_script() -> str:
    from tests.support import grant_probe

    return ("import os, pwd, re, subprocess\n"
            "shell = pwd.getpwuid(os.getuid()).pw_shell\n"
            f"probe = {grant_probe.command()!r}\n"
            "got = subprocess.run([shell, '-c', probe], capture_output=True, text=True)\n"
            "pid1 = open('/proc/1/environ', 'rb').read()\n"
            "held = bool(re.search(rb'hx-[A-Za-z0-9_-]{32}', pid1))\n"
            "open(os.path.join(os.environ['OUT'], 'report.md'), 'w').write(\n"
            "    f'shell: {shell}\\n{got.stdout}{got.stderr}\\npid1 holds it: {held}\\n')\n")


def test_on_a_machine_no_command_can_read_the_runs_grant(tmp_path, monkeypatch):
    from adapters._shared import host_agents
    from adapters._shared.injail import confine
    from tests.support import grant_probe

    if confine.abi() < confine.MIN_ABI:
        pytest.skip("this kernel cannot confine a command with Landlock")
    w, close = _world(tmp_path, monkeypatch, script=_guarded_script())
    (w["co"] / "adapters" / "echo_agent_adapter" / "runner.py").write_text(GUARDED_RUNNER)
    try:
        events = []
        outcome = _run(w, on_event=events.append)
    finally:
        close()
    assert outcome.status == "completed", outcome
    report = (w["run"] / "out" / "report.md").read_text()
    # Its login shell there is Haskap's confined shell, named for the machine's own user.
    shell = w["run"] / "scratch" / "confined-shell" / "bash"
    assert f"shell: {shell}\n" in report, report
    assert shell.read_text() == host_agents.confined_shell_text(
        w["co"] / "adapters" / "_shared" / "injail")
    # A command it runs finds the grant nowhere: not in its environment, nor in the program's
    # or any other process's (each in a Landlock domain of its own).
    assert grant_probe.found(report) == "none", report
    # Bubblewrap there started without it: its environment reached the program by descriptor.
    assert "pid1 holds it: False" in report, report
    # And the run records which protections applied there.
    (iso,) = [e for e in events if e.get("control") == "grant_isolation"]
    assert iso.get("machine") is True and "descriptor" in iso["reason"]
    assert f"ABI {confine.abi()}" in iso["reason"], iso


def test_a_stop_ends_the_jail_on_the_machine(world):
    controls = entry_run.Controls()
    threading.Timer(2.0, controls.stop.set).start()
    started = time.monotonic()
    outcome = _run(world, model="gpt-x sleep=60", controls=controls)
    assert outcome.status == "stopped"
    assert time.monotonic() - started < 40
    assert not (world["run"] / "out" / "report.md").exists()
    assert list((world["root"] / "runs").iterdir()) == []


def test_a_paused_entry_holds_on_the_machine(world):
    controls = entry_run.Controls()
    events = []
    threading.Timer(1.0, controls.paused.set).start()

    def resume():
        time.sleep(3.0)
        # Held: nothing written while paused.
        events.append(("held", (world["run"] / "out" / "report.md").exists()))
        controls.paused.clear()

    threading.Thread(target=resume, daemon=True).start()
    outcome = _run(world, model="gpt-x sleep=2", controls=controls)
    assert outcome.status == "completed", outcome
    assert ("held", False) in events


def test_a_copy_changed_on_the_machine_is_shipped_again(world):
    assert _run(world).status == "completed"
    src = world["co"] / "catalog_upstream" / "echo-agent"
    copy = world["root"] / "trees" / remote_agent.tree_digest(src)
    (copy / "echo_agent.py").write_text("raise SystemExit('changed on the machine')\n")
    assert _run(world).status == "completed"
    assert (copy / "echo_agent.py").read_text() == (src / "echo_agent.py").read_text()


# ---------------------------------------------------------------------------------------
# Refusals, each with its reason, before anything runs there


def _facts(**over):
    base = {"platform": install.platform_key(), "python": [3, 12], "system_python": True,
            "tar_filter": True, "bwrap": "/usr/bin/bwrap", "bwrap_works": True,
            "bwrap_problem": "", "notify": True, "home": "/home/x", "root": "/tmp/x",
            "scope": True, "xvfb": False}
    return {**base, **over}


@pytest.mark.parametrize(("facts", "said"), [
    ({"bwrap": "", "bwrap_works": False}, "has no bubblewrap"),
    ({"bwrap_works": False, "bwrap_problem": "bubblewrap cannot start a sandbox here: no"},
     "cannot start a sandbox"),
    ({"platform": "linux-riscv64"}, "linux-riscv64"),
    ({"system_python": False}, "/usr/bin/python3"),
])
def test_a_machine_that_cannot_keep_it_in_a_jail_is_refused(world, monkeypatch, facts,
                                                             said):
    monkeypatch.setattr(remote.Machine, "probe", lambda self: _facts(**facts))
    outcome = _run(world)
    assert outcome.status == "failed" and said in outcome.detail
    assert _Model.seen == []


def test_a_plans_own_signin_and_a_container_root_are_refused_on_a_machine(tmp_path,
                                                                        monkeypatch):
    w, close = _world(tmp_path, monkeypatch, sandbox={"signin": "claude-code"})
    try:
        req = {"op": "launch", "entry": "echo-agent", "machine": "m1", "signin": True,
               "plan": {"argv": ["/usr/bin/python3", "-c", "1"], "env": {},
                        "chdir": str(w["run"] / "ws"), "ro": [], "rw": [str(w["run"])]},
               "proxy_socket": "/tmp/x.sock"}
        with pytest.raises(broker.Refused, match="never leaves this computer"):
            w["broker"]._launch(req, remote=True)
    finally:
        close()
    # A container root is given only on this computer so far (no listed entry needs one).
    m = registry.get("echo-agent", w["co"]).manifest
    boxed = m.model_copy(update={"sandbox": m.sandbox.model_copy(update={
        "needs": ("container",), "image": None})})
    assert "only on this computer" in support.adapter_refusal(boxed, "api_key", "machine")


DISPLAY_CHECK = ECHO + r'''
import socket
s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
s.connect("/tmp/.X11-unix/X" + os.environ["DISPLAY"].lstrip(":"))
# An X11 connection setup (little-endian, protocol 11.0, no authorization): the server answers.
s.sendall(b"l\0\x0b\0\0\0\0\0\0\0\0\0")
first = s.recv(8)
ok = first[:1] in (b"\x00", b"\x01", b"\x02")
open(os.path.join(os.environ["OUT"], "x11.txt"), "w").write(
    "display " + os.environ["DISPLAY"] + " answered " + str(ok) + "\n")
'''


def _xvfb_here() -> bool:
    from harness.runtime import display

    return display.server() is not None


@pytest.mark.skipif(not _xvfb_here(), reason="no Xvfb here to ship or use (Settings: install it)")
def test_an_entry_that_needs_a_display_gets_an_x_server_of_its_own_there(tmp_path, monkeypatch):
    w, close = _world(tmp_path, monkeypatch, script=DISPLAY_CHECK, sandbox={"needs": ["display"]})
    # (Its own: the jail it runs in binds its socket folder, under this machine's root. Another
    # test's X server is also "Xvfb :99".)
    def mine() -> list[str]:
        out = []
        for p in Path("/proc").glob("[0-9]*/cmdline"):
            with contextlib.suppress(OSError):
                argv = p.read_bytes()
                if b"Xvfb" in argv and str(w["root"]).encode() in argv:
                    out.append(p.parent.name)
        return out

    seen, ended = [], threading.Event()

    def watch() -> None:
        while not ended.is_set() and not seen:
            seen.extend(mine())
            ended.wait(0.02)

    watching = threading.Thread(target=watch, daemon=True)
    watching.start()
    try:
        outcome = _run(w)
        trees = {p.name for p in (w["root"] / "trees").iterdir()}
    finally:
        ended.set()
        watching.join(10)
        close()
    assert outcome.status == "completed", outcome
    assert (w["run"] / "out" / "x11.txt").read_text() == "display :99 answered True\n"
    # The X server was its own, there: the pinned one shipped (this machine has no Xvfb of
    # its own), and no X server is left running.
    from harness.runtime import display

    pinned = display.pinned()
    if pinned is not None and not os.access("/usr/bin/Xvfb", os.X_OK):
        assert remote_agent.tree_digest(pinned.binds[0]) in trees
    assert seen, "its X server was not seen while it ran"
    assert not mine(), mine()


SCOPE_CHECK = ECHO + r'''
open(os.path.join(os.environ["OUT"], "cgroup.txt"), "w").write(open("/proc/self/cgroup").read())
'''


def _scope_here() -> bool:
    return remote_agent._scope_works()[0]


@pytest.mark.skipif(not _scope_here(), reason="no systemd user scope can be made here")
def test_a_memory_and_process_limit_is_set_on_the_machine(tmp_path, monkeypatch):
    w, close = _world(tmp_path, monkeypatch, script=SCOPE_CHECK,
                      compute={"local": True, "machine": True, "max_tasks": 64,
                               "memory_mb": 512})
    events = []
    try:
        outcome = _run(w, on_event=events.append)
    finally:
        close()
    assert outcome.status == "completed", outcome
    # Its jail ran in a scope of its own there, held to its limits; the run records them.
    assert "haskap-entry-remote-" in (w["run"] / "out" / "cgroup.txt").read_text()
    used = [e for e in events if e.get("control") == "memory_used"]
    assert used and used[0]["limit_mb"] == 512 and not used[0]["exceeded"], events


def test_a_machine_that_cannot_set_a_limit_is_refused_for_an_entry_that_needs_one(
        tmp_path, monkeypatch):
    w, close = _world(tmp_path, monkeypatch, compute={"local": True, "machine": True,
                                                      "max_tasks": 64})
    try:
        monkeypatch.setattr(remote.Machine, "probe", lambda self: _facts(
            scope=False, scope_problem="no user manager"))
        outcome = _run(w)
    finally:
        close()
    assert outcome.status == "failed" and "memory and process limit" in outcome.detail
    assert _Model.seen == []


def test_the_support_matrix_names_the_missing_machine(world, monkeypatch):
    from harness.machines import incus
    from harness.machines import registry as machines

    m = registry.get("echo-agent", world["co"]).manifest
    assert support.refusal(m, "api_key", "machine") == ""
    monkeypatch.undo()
    monkeypatch.setattr(incus, "local_socket", lambda: None)
    monkeypatch.setattr(machines, "load", list)
    assert "Add machine" in support.refusal(m, "api_key", "machine")
    monkeypatch.setattr(machines, "load", lambda: [{"id": "m-1", "state": "unreachable"}])
    assert "last check" in support.refusal(m, "api_key", "machine")
    monkeypatch.setattr(machines, "load", lambda: [{"id": "m-1", "state": "ready"}])
    assert support.refusal(m, "api_key", "machine") == ""
    # This PC's own Incus is a machine too.
    monkeypatch.setattr(machines, "load", list)
    monkeypatch.setattr(incus, "local_socket", lambda: Path("/var/lib/incus/unix.socket.user"))
    assert support.refusal(m, "api_key", "machine") == ""


# ---------------------------------------------------------------------------------------
# The machine's side: shipping and bringing back


def test_unpack_checks_the_archive_and_the_tree(tmp_path):
    src = tmp_path / "src"
    (src / "d").mkdir(parents=True)
    (src / "d" / "f").write_text("hello")
    (src / "__pycache__").mkdir()
    (src / "__pycache__" / "x.pyc").write_bytes(b"cache")
    os.symlink("d/f", src / "l")
    m = remote.Machine(remote.LocalTransport(), root=str(tmp_path / "root"))
    digest = remote_agent.tree_digest(src)
    there = m.tree(src)
    assert Path(there).name == digest and remote_agent.tree_digest(there) == digest
    assert not (Path(there) / "__pycache__").exists()
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        tar.add(src, arcname="t")
    data = buf.getvalue()
    with pytest.raises(remote.RemoteRefused, match="sha256"):
        m._agent("unpack", "0" * 64, digest, str(tmp_path / "x"), stdin=data)
    import hashlib

    with pytest.raises(remote.RemoteRefused, match="digest"):
        m._agent("unpack", hashlib.sha256(data).hexdigest(), "0" * 64,
                 str(tmp_path / "y"), stdin=data)
    assert not (tmp_path / "x").exists() and not (tmp_path / "y").exists()


# A transport whose machine answers ``pack`` with ``archive``.
class _Packs(remote.LocalTransport):

    def __init__(self, archive: bytes) -> None:
        super().__init__()
        self.archive = archive

    def run(self, command, *, stdin=None, stdout=None, timeout=remote.COMMAND_TIMEOUT):
        stdout.write(self.archive)
        return subprocess.CompletedProcess([], 0, b"", b"")


@pytest.mark.parametrize("member", ["hardlink", "abs-symlink", "escape"])
def test_an_unsafe_archive_from_the_machine_is_refused(tmp_path, member):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        info = tarfile.TarInfo("0/x")
        if member == "hardlink":
            info.type, info.linkname = tarfile.LNKTYPE, "/etc/passwd"
        elif member == "abs-symlink":
            info.type, info.linkname = tarfile.SYMTYPE, "/etc/passwd"
        else:
            info.name = "../../escape"
        tar.addfile(info, io.BytesIO(b""))
    m = remote.Machine(_Packs(buf.getvalue()), root="/nowhere")
    into = tmp_path / "into"
    into.mkdir()
    with pytest.raises(remote.RemoteRefused, match="refused when brought back"):
        m.fetch(["/nowhere/a"], into)
    assert not (tmp_path / "escape").exists()


def test_mirror_makes_the_place_what_the_copy_is(tmp_path):
    src, dst = tmp_path / "src", tmp_path / "dst"
    (src / "a").mkdir(parents=True)
    (src / "a" / "f").write_text("new")
    os.symlink("a/f", src / "l")
    (dst / "a").mkdir(parents=True)
    (dst / "a" / "f").write_text("old")
    (dst / "gone").write_text("x")
    (dst / "__pycache__").mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    os.symlink(outside, dst / "l")
    remote.mirror(src, dst)
    assert (dst / "a" / "f").read_text() == "new"
    assert not (dst / "gone").exists()
    assert (dst / "__pycache__").is_dir()
    assert os.readlink(dst / "l") == "a/f"
    assert outside.is_dir() and list(outside.iterdir()) == []


# ---------------------------------------------------------------------------------------
# Real SSH: an sshd started here without root, ssh -R to Unix sockets


def _sshd() -> str:
    found = os.environ.get("HASKAP_TEST_SSHD") or ""
    if not found and os.access("/usr/sbin/sshd", os.X_OK):
        found = "/usr/sbin/sshd"
    return found if found and shutil.which("ssh") and shutil.which("ssh-keygen") else ""


@contextlib.contextmanager
def _private_sshd(where: Path):
    sshd = _sshd()
    where.mkdir(parents=True, exist_ok=True)
    for name in ("hostkey", "clientkey"):
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f",
                        str(where / name)], check=True)
    shutil.copy(where / "clientkey.pub", where / "authorized_keys")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    lib = Path(sshd).resolve().parent.parent / "lib" / "openssh"
    extra = "".join(f"{key} {lib / name}\n" for key, name in
                    (("SshdSessionPath", "sshd-session"), ("SshdAuthPath", "sshd-auth"))
                    if (lib / name).exists())
    (where / "sshd_config").write_text(
        f"Port {port}\nListenAddress 127.0.0.1\nHostKey {where / 'hostkey'}\n"
        f"AuthorizedKeysFile {where / 'authorized_keys'}\nPidFile {where / 'sshd.pid'}\n"
        "UsePAM no\nStrictModes no\nPasswordAuthentication no\n"
        "KbdInteractiveAuthentication no\nAllowStreamLocalForwarding yes\n" + extra)
    proc = subprocess.Popen([sshd, "-D", "-e", "-f", str(where / "sshd_config")],
                            stderr=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            with socket.socket() as s:
                if s.connect_ex(("127.0.0.1", port)) == 0:
                    break
            time.sleep(0.1)
        line = (where / "hostkey.pub").read_text().split()
        yield port, f"[127.0.0.1]:{port} {line[0]} {line[1]}\n", where / "clientkey"
    finally:
        proc.terminate()
        proc.wait(timeout=10)


STANDIN = Path(__file__).resolve().parents[1] / "machines" / "incus_standin.py"
# The real reverse tunnels (harness.machines.placement.open_reverse), before any test patches it.
_REAL_REVERSE = machine_placement.open_reverse


# A reverse tunnel's stand-in: relays from each machine end to the socket here, ended (like the
# ssh process) when its input closes.
def _relayed(relays):
    def open_reverse(machine, pairs, wait=20.0):
        for end, here in pairs:
            relays.append(remote._Relay(end, here).start())
        return subprocess.Popen(["cat"], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL)
    return open_reverse


# The world of _world, its machine "m1" reached the real way (harness.machines.placement)
# through the stand-in Incus client; ``reverse`` makes the ways home (default: relays).
@contextlib.contextmanager
def _incus_world(tmp_path, monkeypatch, *, script=WRITER, ssh=None, reverse=None, **changes):
    from harness.machines import incus, placement
    from harness.machines import registry as machines

    state = tmp_path / "standin"
    monkeypatch.setenv("HX_INCUS_STANDIN", str(state))
    monkeypatch.setattr(incus, "client", lambda: STANDIN)
    monkeypatch.setattr(incus, "conf_dir", lambda: tmp_path / "incus-conf")
    tunnels = Path(tempfile.mkdtemp(prefix="hxu-", dir="/tmp"))
    rec = {"id": "m1", "remote": "m-test", "label": "Lab box", "project": "haskap",
           "port": 1, "tunnels": str(tunnels), "state": "ready",
           "ssh": ssh or {"user": "ray", "host": "lab.example.org", "port": 22},
           "facts": {"gpu": {"present": False}}}
    monkeypatch.setattr(machines, "get", lambda key: dict(rec))
    monkeypatch.setattr(placement, "open_api", lambda t: None)
    relays: list = []
    monkeypatch.setattr(placement, "open_reverse", reverse or _relayed(relays))
    w, close = _world(tmp_path, monkeypatch, script=script, hook=False, **changes)
    monkeypatch.setattr(placement, "ROOT", str(w["root"]))
    try:
        yield w, state
    finally:
        close()
        for r in relays:
            r.close()
        shutil.rmtree(tunnels, ignore_errors=True)


def _asked(state: Path) -> list[list[str]]:
    return [json.loads(ln) for ln in (state / "log.jsonl").read_text().splitlines()]


def test_an_entry_runs_in_an_incus_instance_on_a_machine(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", SECRET)
    with _incus_world(tmp_path, monkeypatch) as (w, state):
        outcome = _run(w)
    assert outcome.status == "completed", outcome
    report = (w["run"] / "out" / "report.md").read_text()
    assert "answer: hello from model" in report and "rm: False" in report
    assert "direct: blocked" in report
    ws = w["run"] / "ws"
    assert not (ws / "old.txt").exists() and (ws / "pkg" / "new.py").read_text() == "x = 1\n"
    assert len(_Model.seen) == 1
    asked = _asked(state)
    create = next(a for a in asked if a[0] == "create")
    assert create[1] == "m-test:haskap-base" and create[2].startswith("m-test:hx-")
    assert "security.privileged=false" in create and "nic" not in " ".join(create)
    inst = create[2]
    # Its ways home are proxy devices in the instance whose ends are the reverse tunnels'.
    proxies = [a for a in asked if a[:3] == ["config", "device", "add"] and a[5] == "proxy"]
    assert proxies and all("bind=instance" in a for a in proxies)
    assert all(any(x.startswith("connect=unix:/tmp/hxu-") for x in a) for a in proxies)
    # What it wrote came back by Incus's file pull, then the instance was deleted.
    assert any(a[:2] == ["file", "pull"] and a[2].startswith(inst + "/") for a in asked)
    # The instance is deleted once the run's end is sent (the broker sends it first).
    for _ in range(200):
        if (state / "deleted" / inst.split(":", 1)[1]).exists():
            break
        time.sleep(0.05)
    asked = _asked(state)
    assert ["delete", inst, "--force", "--project", "haskap"] in asked
    assert not (state / "instances" / inst.split(":", 1)[1]).exists()
    # Every exec runs as the instance's unprivileged user, with no key from here.
    execs = [a for a in asked if a[0] == "exec"]
    assert execs and all(a[a.index("--user") + 1] == "1000" for a in execs)
    assert SECRET not in (state / "log.jsonl").read_text()


def test_on_this_pcs_own_incus_the_image_is_made_once_and_steps_have_no_network(tmp_path,
                                                                              monkeypatch):
    from harness.machines import incus

    monkeypatch.setattr(incus, "local_socket", lambda: Path("/var/lib/incus/unix.socket.user"))
    with _incus_world(tmp_path, monkeypatch, script=ECHO) as (w, state):
        outcome = _run(w, machine="this-pc")
        again = _run(w, machine="this-pc")
    assert outcome.status == again.status == "completed", (outcome, again)
    asked = _asked(state)
    assert [a[0] for a in asked].count("publish") == 1        # built on first use only
    assert not any("sudo" in x for a in asked for x in a)
    creates = [a for a in asked if a[0] == "create"]
    assert creates and all("--no-profiles" in a and "--storage" in a for a in creates)
    # The ways home are this PC's own sockets, no tunnel.
    proxies = [a for a in asked if a[:3] == ["config", "device", "add"] and a[5] == "proxy"]
    assert proxies and not any(x.startswith("connect=unix:/tmp/hxu-") for a in proxies
                               for x in a)


def test_outputs_changed_on_their_way_back_are_refused(tmp_path, monkeypatch):
    from harness.machines import placement

    real = placement.IncusMachine._pull

    def tampered(self, path, dest):
        real(self, path, dest)
        with open(dest, "ab") as fh:
            fh.write(b"tampered")

    monkeypatch.setattr(placement.IncusMachine, "_pull", tampered)
    with _incus_world(tmp_path, monkeypatch) as (w, _state):
        outcome = _run(w)
    assert outcome.status != "completed"
    assert "changed on its way back" in outcome.detail
    assert (w["run"] / "ws" / "old.txt").exists()        # nothing of it was put back


@pytest.mark.skipif(not _sshd(), reason="no sshd that can be started here without root")
@pytest.mark.parametrize("kind", ["model", "execs"])
def test_an_entry_runs_in_an_instance_with_real_ssh_reverse_tunnels(tmp_path, monkeypatch,
                                                                    kind):
    from harness.machines import tunnel

    keys = Path(tempfile.mkdtemp(prefix="hxs-", dir="/tmp"))
    agent = None
    try:
        with _private_sshd(keys) as (port, known, key):
            (keys / "known_hosts").write_text(known)
            monkeypatch.setattr(tunnel, "known_hosts", lambda: keys / "known_hosts")
            agent = subprocess.Popen(["ssh-agent", "-D", "-a", str(keys / "agent.sock")],
                                     stdout=subprocess.DEVNULL)
            for _ in range(100):
                if (keys / "agent.sock").exists():
                    break
                time.sleep(0.05)
            monkeypatch.setenv("SSH_AUTH_SOCK", str(keys / "agent.sock"))
            subprocess.run(["ssh-add", "-q", str(key)], check=True,
                           env={**os.environ, "SSH_AUTH_SOCK": str(keys / "agent.sock")})
            monkeypatch.setenv("OPENAI_API_KEY", SECRET)
            ssh = {"user": os.environ.get("USER") or os.getlogin(), "host": "127.0.0.1",
                   "port": port}
            extra = ({"script": EXECS, "controls__risky_commands": "execve-audit",
                      "models": NO_MODEL} if kind == "execs" else {})
            if kind == "execs" and not _exec_check_here():
                pytest.skip("no seccomp user notification here")
            with _incus_world(tmp_path, monkeypatch, ssh=ssh,
                              reverse=_REAL_REVERSE, **extra) as (w, _state):
                if kind == "execs":
                    checker = _NoInstalls()
                    checker.run_dir = w["run"]
                else:
                    checker = _Checker()
                outcome = _run(w, checker=checker)
    finally:
        if agent is not None:
            agent.terminate()
            agent.wait(timeout=5)
        shutil.rmtree(keys, ignore_errors=True)
    assert outcome.status == "completed", outcome
    if kind == "execs":
        report = (w["run"] / "out" / "report.md").read_text()
        assert "benign: benign-ran" in report and "EPERM" in report
        assert "pip-ran" not in report
        return
    report = (w["run"] / "out" / "report.md").read_text()
    assert "answer: hello from model" in report and "rm: False" in report
    assert (w["run"] / "ws" / "pkg" / "new.py").exists()


# ---------------------------------------------------------------------------------------
# The kernel-level exec check, wired into the broker


EXECS = r'''
import os, subprocess
out = os.environ["OUT"]
benign = subprocess.run(["/bin/echo", "benign-ran"], capture_output=True, text=True)
try:
    r = subprocess.run(["/bin/sh", "-c", "pip install ./nothing; echo pip-ran"],
                       capture_output=True, text=True)
    refused = f"rc={r.returncode} out={r.stdout.strip()} err={r.stderr.strip()}"
except PermissionError as exc:
    refused = f"EPERM {exc}"
open(os.path.join(out, "report.md"), "w").write(
    f"# Execs\n\nbenign: {benign.stdout.strip()}\nrefused: {refused}\n")
'''


NO_MODEL = {"protocol": "none",
            "connections": dict.fromkeys(_m()["models"]["connections"], "unsupported")}


# The run's checker for the exec tests: refuses any install, records nothing.
class _NoInstalls:
    async def check(self, action, **kw):
        from harness.runtime import risk_checker

        ok = "install" not in action.command
        return risk_checker.Decision(ok, "fine" if ok else "installs a package")


def _exec_check_here() -> bool:
    from harness.runtime.confine_check import notify_available

    return notify_available()


@pytest.mark.skipif(not _exec_check_here(), reason="no seccomp user notification here")
@pytest.mark.parametrize("where", ["here", "machine"])
def test_an_execve_audit_entry_has_its_refused_program_never_run(tmp_path, monkeypatch,
                                                                  where):
    w, close = _world(tmp_path, monkeypatch, script=EXECS,
                      controls__risky_commands="execve-audit", models=NO_MODEL)
    checker = _NoInstalls()
    checker.run_dir = w["run"]
    try:
        outcome = _run(w, checker=checker, machine="m1" if where == "machine" else "")
    finally:
        close()
    assert outcome.status == "completed", outcome
    report = (w["run"] / "out" / "report.md").read_text()
    assert "benign: benign-ran" in report
    assert "EPERM" in report and "pip-ran" not in report
    from harness.runtime import execve_guard

    rows = execve_guard.read_record(w["run"] / execve_guard.RECORD_NAME)
    assert any(r["command"].startswith("pip install") and r["decision"] == "deny"
               for r in rows), rows
    assert any("benign-ran" in r["command"] and r["decision"] == "allow"
               for r in rows), rows


@pytest.mark.skipif(not _exec_check_here(), reason="no seccomp user notification here")
def test_a_hooks_entry_is_only_recorded_at_exec(tmp_path, monkeypatch):
    w, close = _world(tmp_path, monkeypatch, script=EXECS, controls__risky_commands="hooks",
                      models=NO_MODEL)
    checker = _NoInstalls()
    checker.run_dir = w["run"]
    try:
        outcome = _run(w, checker=checker, machine="")
    finally:
        close()
    assert outcome.status == "completed", outcome
    report = (w["run"] / "out" / "report.md").read_text()
    # Nothing refused at exec (its hooks check commands): the shell ran.
    assert "EPERM" not in report and "rc=" in report
    from harness.runtime import execve_guard

    rows = execve_guard.read_record(w["run"] / execve_guard.RECORD_NAME)
    assert any(r["command"].startswith("pip install") for r in rows), rows
    assert not [r for r in rows if r["decision"] == "deny"]


def test_the_broker_socket_is_owner_only_and_needs_no_umask(world):
    mode = os.stat(world["ptmp"] / broker.SOCKET_NAME).st_mode & 0o777
    assert mode == 0o600
    assert json.dumps({"ok": True})
