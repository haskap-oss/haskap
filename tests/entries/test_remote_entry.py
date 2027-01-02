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
#   The stand-in is a Linux computer's: where Haskap refuses this computer as a machine (it has
#   no bubblewrap: Windows, whose Haskap runs an entry on a saved machine through its own session,
#   tests/machines/test_machine_guest.py), each test that runs on the stand-in says so with that
#   refusal.
#   Also the kernel-level exec check (harness.runtime.execve_guard) wired into the broker:
#   an execve-audit entry has a refused program fail with EPERM and both execs recorded; a
#   hooks entry is recorded only.
# Used by: pytest (scripts/run_tests.py collects it). Skipped where bubblewrap cannot
#   start a sandbox here.

from __future__ import annotations

import contextlib
import functools
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from adapters._shared.injail import unix_client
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


# Returns: Why Haskap refuses this computer as a machine (remote.Machine.sandbox_problem of
#   the stand-in, LocalTransport): "" where it has a working bubblewrap (Linux).
@functools.cache
def _stand_in_refusal() -> str:
    return remote.Machine(remote.LocalTransport()).sandbox_problem()


# Skips a test that runs on the stand-in machine where Haskap refuses this computer as one,
# with Haskap's own reason.
def _needs_the_stand_in() -> None:
    why = _stand_in_refusal()
    if why:
        pytest.skip(f"Haskap refuses this computer as a machine: {why}")


# Makes a checkout with one entry (``script`` as its source), its runner, and a broker
# for a run, whose machine "m1" is this computer through ``transport`` (``stand_in``: the
# test runs on it, so it is skipped where Haskap refuses this computer as a machine).
def _world(tmp_path, monkeypatch, *, script: str = ECHO, transport=None, hook: bool = True,
           stand_in: bool = True, **changes):
    from harness.paths import harness_root

    if stand_in:
        _needs_the_stand_in()
    co = tmp_path / "co"
    ad = co / "adapters" / "echo_agent_adapter"
    ad.mkdir(parents=True)
    shutil.copytree(harness_root() / "adapters" / "_shared", co / "adapters" / "_shared",
                    ignore=shutil.ignore_patterns("__pycache__"))
    (co / "adapters" / "index.yaml").write_text(yaml.safe_dump({"entries": ["echo-agent"]}), encoding="utf-8")
    changes = {"compute": {"local": True, "machine": True}, **changes}
    (ad / "manifest.yaml").write_text(yaml.safe_dump(_m(**changes)), encoding="utf-8")
    (ad / "runner.py").write_text(RUNNER, encoding="utf-8")
    src = co / "catalog_upstream" / "echo-agent"
    src.mkdir(parents=True)
    (src / "echo_agent.py").write_text(script, encoding="utf-8")
    upstream.write_record(src, repo="https://github.com/e/e", commit=COMMIT, tag="v1",
                          licence="MIT", imported="2026-11-13")
    inst = tmp_path / "inst"
    inst.mkdir()
    (inst / "marker.txt").write_text("installed\n", encoding="utf-8")
    monkeypatch.setattr(install, "installed", lambda entry: inst)
    run_dir = tmp_path / "run"
    (run_dir / "ws").mkdir(parents=True)
    (run_dir / "ws" / "old.txt").write_text("to be removed by the entry\n", encoding="utf-8")
    task = run_dir / "inputs" / "task.md"
    task.parent.mkdir()
    task.write_text("Say hello.", encoding="utf-8")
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
    report = (w["run"] / "out" / "report.md").read_text(encoding="utf-8")
    assert "answer: hello from model" in report
    # The risk check is the service here, through the tunnel.
    assert "rm: False" in report and "ls: True" in report
    # No network of its own there either.
    assert "direct: blocked" in report
    # The workspace is synced: a removal, a new file, a link.
    ws = w["run"] / "ws"
    assert not (ws / "old.txt").exists()
    assert (ws / "pkg" / "new.py").read_text(encoding="utf-8") == "x = 1\n"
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
from types import SimpleNamespace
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
    (w["co"] / "adapters" / "echo_agent_adapter" / "runner.py").write_text(GUARDED_RUNNER, encoding="utf-8")
    try:
        events = []
        outcome = _run(w, on_event=events.append)
    finally:
        close()
    assert outcome.status == "completed", outcome
    report = (w["run"] / "out" / "report.md").read_text(encoding="utf-8")
    # Its login shell there is Haskap's confined shell, named for the machine's own user.
    shell = w["run"] / "scratch" / "confined-shell" / "bash"
    assert f"shell: {shell}\n" in report, report
    assert shell.read_text(encoding="utf-8") == host_agents.confined_shell_text(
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
    (copy / "echo_agent.py").write_text("raise SystemExit('changed on the machine')\n", encoding="utf-8")
    assert _run(world).status == "completed"
    assert (copy / "echo_agent.py").read_text(encoding="utf-8") == (src / "echo_agent.py").read_text(encoding="utf-8")


# ---------------------------------------------------------------------------------------
# Refusals, each with its reason, before anything runs there


def _facts(**over):
    base = {"platform": install.platform_key(), "python": [3, 12], "system_python": True,
            "tar_filter": True, "bwrap": "/usr/bin/bwrap", "bwrap_works": True,
            "bwrap_problem": "", "notify": True, "home": "/home/x", "root": "/tmp/x",
            "scope": True, "xvfb": False, "binfmt": True}
    return {**base, **over}


EMULATE_CHECK = ECHO + r'''
import subprocess
prog = os.path.join(os.getcwd(), "arm-program")
# An aarch64 ELF program's header (what Debian's qemu-user registration matches).
open(prog, "wb").write(b"\x7fELF\x02\x01\x01" + b"\0" * 9 + b"\x02\x00\xb7\x00" + b"\0" * 44)
os.chmod(prog, 0o755)
r = subprocess.run([prog, "one", "two"], capture_output=True, text=True)
open(os.path.join(os.environ["OUT"], "emulated.txt"), "w").write(
    f"{r.returncode}\n{r.stdout}{r.stderr[-300:]}")
'''


# Returns: A static program of this computer's machine that prints its arguments: an
#   "emulator" for aarch64 programs here (as the pinned qemu-x86_64 is for x86-64 programs on
#   an arm64 machine), or None without a static C compiler.
def _fake_emulator(into: Path) -> Path | None:
    cc = shutil.which("cc") or shutil.which("gcc")
    if cc is None:
        return None
    src = into / "fe.c"
    src.write_text('#include <stdio.h>\nint main(int c, char **v) { printf("emulated"); '
                   'for (int i = 0; i < c; i++) printf(" [%s]", v[i]); printf("\\n"); '
                   'return 0; }\n', encoding="utf-8")
    out = into / "qemu-aarch64"
    p = subprocess.run([cc, "-static", "-O2", "-o", str(out), str(src)], capture_output=True,
                       check=False)
    return out if p.returncode == 0 else None


# Another machine's programs on a machine (install.emulators: Google's x86-64 Android SDK on an
# arm64 machine, through the installation's pinned qemu-x86_64): the jail's emulator shipped
# as a pinned tree of its own and registered there, by the kit's binfmt_jail, in a binfmt_misc
# of the jail's own user namespace before bubblewrap starts, so the program the jail runs is
# handed to it by the kernel there. (Here, an x86-64 computer, the mirror image: a program of
# this machine registered for aarch64 programs; registering one for x86-64 programs would take
# every program here.)
def test_another_machines_programs_run_through_its_shipped_emulator_there(tmp_path,
                                                                         monkeypatch):
    _needs_the_stand_in()
    if os.uname().machine != "x86_64":
        pytest.skip("the mirror check registers an emulator for aarch64 programs")
    if not remote_agent._binfmt()[0]:
        pytest.skip("this kernel cannot give a sandbox its own binfmt_misc (Linux 6.7+)")
    fake = _fake_emulator(tmp_path)
    if fake is None:
        pytest.skip("no static C compiler here")
    monkeypatch.setattr(broker, "_emulators", lambda entry, pack, base: (("aarch64",
                                                                          str(fake)),))
    w, close = _world(tmp_path, monkeypatch, script=EMULATE_CHECK)
    try:
        outcome = _run(w)
        sent = b"".join(w["transport"].sent)
    finally:
        close()
    said = (w["run"] / "out" / "emulated.txt").read_text(encoding="utf-8")
    assert outcome.status == "completed", (outcome, said)
    code, line = said.split("\n", 1)
    assert code == "0" and line.startswith("emulated ["), said
    args = line.split(" ", 1)[1].strip()
    # The kernel there started the shipped copy (the machine's tree, not this computer's
    # path), the program's path and its own argv[0] and arguments after it (flags P and O).
    there = args.split("] [")[0].lstrip("[")
    assert there.startswith(f"{w['root']}/trees/") and there != str(fake), said
    assert args.endswith("/arm-program] [one] [two]"), said
    # The registration was made by the kit's binfmt_jail, before the jail's bubblewrap.
    assert b"binfmt_jail.py" in sent and b'"emulate": [["aarch64", ' in sent


def test_a_machine_that_cannot_register_an_emulator_is_refused_for_one(world, monkeypatch):
    monkeypatch.setattr(broker, "_emulators", lambda entry, pack, base: (("x86_64",
                                                                          "/opt/q/qemu"),))
    monkeypatch.setattr(remote.Machine, "probe", lambda self: _facts(
        binfmt=False, binfmt_problem="Operation not permitted"))
    outcome = _run(world)
    assert outcome.status == "failed" and "binfmt_misc" in outcome.detail, outcome
    assert "Linux 6.7" in outcome.detail and "Operation not permitted" in outcome.detail
    assert _Model.seen == []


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
    assert (w["run"] / "out" / "x11.txt").read_text(encoding="utf-8") == "display :99 answered True\n"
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


# (Asked once: a second scope of the same name, before systemd has forgotten the first, is refused, and the
# tests that need one would be skipped.)
@functools.cache
def _scope_here() -> bool:
    return remote_agent._scope_works()[0]


DAEMON_CHECK = ECHO + r'''
import shutil, subprocess
ctx = os.path.join(os.environ["HOME"], "img")
os.makedirs(ctx, exist_ok=True)
shutil.copy2("/usr/bin/busybox", os.path.join(ctx, "busybox"))
open(os.path.join(ctx, "Dockerfile"), "w").write(
    "FROM scratch\nCOPY busybox /bin/busybox\n"
    'RUN ["/bin/busybox","sh","-c","/bin/busybox touch /x && /bin/busybox chown 4242 /x"]\n'
    'ENTRYPOINT ["/bin/busybox"]\n')
b = subprocess.run(["docker", "build", "-t", "haskap/rbb:1", ctx], capture_output=True, text=True)
out = os.environ["OUT"]
r = subprocess.run(["docker", "run", "--rm", "--user", f"{os.getuid()}:{os.getgid()}",
                    "-v", f"{out}:{out}", "haskap/rbb:1", "sh", "-c",
                    f"echo from-a-container > {out}/c.txt"], capture_output=True, text=True)
# A folder it makes in its own /tmp, given to a container: read back here.
os.makedirs("/tmp/haskap-given", exist_ok=True)
subprocess.run(["docker", "run", "--rm", "-v", "/tmp/haskap-given:/given", "haskap/rbb:1", "sh",
                "-c", "echo from-its-tmp > /given/t.txt"], capture_output=True, text=True)
if os.path.exists("/tmp/haskap-given/t.txt"):
    shutil.copy2("/tmp/haskap-given/t.txt", os.path.join(out, "t.txt"))
open(os.path.join(out, "docker.txt"), "w").write(
    f"build {b.returncode} {b.stderr[-400:]} {b.stdout[-800:]}\nrun {r.returncode} "
    f"{r.stderr[-400:]}\n")
'''


def _daemon_here() -> bool:
    from harness.runtime import podman_engine, toolchains

    return (not podman_engine.problem() and toolchains.pinned_tool("docker_cli") is not None
            and os.path.isfile("/usr/bin/busybox"))


# The container daemon on a machine: its pinned Podman shipped, started there in its own
# sandbox before the jail, its socket the jail's Docker socket; an image built and a container
# run as this account there, its writes in the run's place coming home with the rest.
@pytest.mark.skipif(not _daemon_here(), reason="the pinned Podman or Docker CLI, or a static "
                                               "busybox, is not here")
def test_an_entry_that_needs_the_container_daemon_gets_one_of_its_own_there(tmp_path,
                                                                           monkeypatch):
    w, close = _world(tmp_path, monkeypatch, script=DAEMON_CHECK,
                      sandbox={"needs": ["container-daemon"]})
    try:
        outcome = _run(w)
        stores = sorted(p.name for p in (w["root"] / "container-storage").iterdir())
    finally:
        close()
    said = (w["run"] / "out" / "docker.txt").read_text(encoding="utf-8")
    assert outcome.status == "completed", (outcome, said)
    assert said.startswith("build 0") and "\nrun 0" in said, said
    assert (w["run"] / "out" / "c.txt").read_text(encoding="utf-8") == "from-a-container\n"
    # A folder of the jail's own /tmp given to a container is the same folder to both.
    assert (w["run"] / "out" / "t.txt").read_text(encoding="utf-8") == "from-its-tmp\n"
    # Its image store is the machine's own for this entry, kept there between its runs.
    assert stores == ["echo-agent"]


DAEMON_COVERS_CHECK = DAEMON_CHECK + r'''
ws = os.getcwd()
r = subprocess.run(["docker", "run", "--rm", "--privileged", "-v", f"{ws}:/w", "haskap/rbb:1", "sh", "-c",
                    "ls /w; umount /w/secret; umount /w/hooks; cat /w/secret/key; echo changed > /w/hooks/check; "
                    "cat /w/hooks/check"], capture_output=True, text=True)
open(os.path.join(out, "covers.txt"), "w").write(r.stdout + r.stderr)
'''


# A container of the daemon on a machine is behind the covers of the run's jail there: the folder that sees empty,
# and the one it may only read.
@pytest.mark.skipif(not _daemon_here(), reason="the pinned Podman or Docker CLI, or a static "
                                               "busybox, is not here")
def test_a_machines_daemons_containers_are_behind_the_jails_covers(tmp_path, monkeypatch):
    w, close = _world(tmp_path, monkeypatch, script=DAEMON_COVERS_CHECK, sandbox={"needs": ["container-daemon"]})
    runner = w["co"] / "adapters" / "echo_agent_adapter" / "runner.py"
    assert "rw=(ctx.workspace" in RUNNER
    runner.write_text(RUNNER.replace("rw=(ctx.workspace", 'hidden=(ctx.workspace / "secret",), sealed=('
                                     'ctx.workspace / "hooks",),\n                          rw=(ctx.workspace'),
                      encoding="utf-8")
    for name, text in (("secret/key", "not for it"), ("hooks/check", "asks Haskap")):
        (w["run"] / "ws" / name).parent.mkdir()
        (w["run"] / "ws" / name).write_text(text + "\n", encoding="utf-8")
    try:
        outcome = _run(w)
    finally:
        close()
    said = (w["run"] / "out" / "covers.txt").read_text(encoding="utf-8")
    assert outcome.status == "completed", (outcome, said)
    assert "hooks\n" in said and "asks Haskap\n" in said and "not for it" not in said, said
    assert (w["run"] / "ws" / "hooks" / "check").read_text(encoding="utf-8") == "asks Haskap\n"


PORTS_CHECK = ECHO + r'''
import shutil, socket, subprocess, time
ctx = os.path.join(os.environ["HOME"], "img")
os.makedirs(ctx, exist_ok=True)
shutil.copy2("/usr/bin/busybox", os.path.join(ctx, "busybox"))
open(os.path.join(ctx, "Dockerfile"), "w").write(
    "FROM scratch\nCOPY busybox /bin/busybox\nENTRYPOINT [\"/bin/busybox\"]\n")
out = os.environ["OUT"]
b = subprocess.run(["docker", "build", "-t", "haskap/rbp:1", ctx], capture_output=True, text=True)
r = subprocess.run(["docker", "run", "-d", "--name", "rbp", "-p", "127.0.0.1:18765:8080",
                    "haskap/rbp:1", "httpd", "-f", "-p", "8080", "-h", "/bin"],
                   capture_output=True, text=True)
where, got, why = os.environ.get("HASKAP_DAEMON_PORTS", ""), b"", ""
for _ in range(20):
    try:
        s = socket.socket(socket.AF_UNIX)
        s.settimeout(5)
        s.connect(where)
        s.sendall(b"18765\nGET /busybox HTTP/1.0\r\n\r\n")
        got = s.recv(64)
        s.close()
        if got.startswith(b"HTTP/"):
            break
    except OSError as e:
        why = repr(e)
    time.sleep(0.5)
subprocess.run(["docker", "rm", "-f", "rbp"], capture_output=True)
open(os.path.join(out, "ports.txt"), "w").write(
    f"build {b.returncode} {b.stderr[-300:]}\nrun {r.returncode} {r.stderr[-300:]}\n"
    f"socket {where}\nanswer {got[:15]!r}\nwhy {why}\n")
'''


# The container daemon on a machine serves its containers' published ports to the jail there
# as it does here (kubectl reaching kind's API server: adapters/_shared/injail/daemon_ports.py):
# the socket its sandbox serves them on, bound into the jail as HASKAP_DAEMON_PORTS; a
# container's port published on 127.0.0.1 is reached through it. (The machine's agent runs the
# sandbox with its own Python, whose standard library the sandbox's root may not hold: the
# ports server connects without getaddrinfo's lazily imported "idna" codec.)
@pytest.mark.skipif(not _daemon_here(), reason="the pinned Podman or Docker CLI, or a static "
                                               "busybox, is not here")
def test_a_machines_daemon_serves_its_published_ports_to_the_jail(tmp_path, monkeypatch):
    from harness.entries.broker import DAEMON_PORTS_INSIDE

    w, close = _world(tmp_path, monkeypatch, script=PORTS_CHECK,
                      sandbox={"needs": ["container-daemon"]})
    try:
        outcome = _run(w)
    finally:
        close()
    said = (w["run"] / "out" / "ports.txt").read_text(encoding="utf-8")
    assert outcome.status == "completed", (outcome, said)
    assert said.startswith("build 0") and "\nrun 0" in said, said
    assert f"socket {DAEMON_PORTS_INSIDE}\n" in said and "answer b'HTTP/1.1 200" in said, said


DAEMON_TRUST_CHECK = ECHO + r'''
import shutil, subprocess
ctx = os.path.join(os.environ["HOME"], "img")
os.makedirs(ctx, exist_ok=True)
shutil.copy2("/usr/bin/busybox", os.path.join(ctx, "busybox"))
open(os.path.join(ctx, "Dockerfile"), "w").write(
    "FROM scratch\nCOPY busybox /bin/busybox\nENTRYPOINT [\"/bin/busybox\"]\n")
b = subprocess.run(["docker", "build", "-t", "haskap/rbt:1", ctx], capture_output=True, text=True)
r = subprocess.run(["docker", "run", "--rm", "haskap/rbt:1", "sh", "-c",
                    "echo $SSL_CERT_FILE $NODE_EXTRA_CA_CERTS; "
                    "grep -c \"BEGIN CERTIFICATE\" $SSL_CERT_FILE; cat $NODE_EXTRA_CA_CERTS"],
                   capture_output=True, text=True)
open(os.path.join(os.environ["OUT"], "trust.txt"), "w").write(
    f"build {b.returncode} {b.stderr[-300:]}\nrun {r.returncode} {r.stderr[-300:]}\n{r.stdout}")
'''


# The container daemon's containers on a machine, in a run whose jail holds an account's
# placeholder: they reach the same way out (the run's KeyGate here), so each is given the run's
# authority (its folder read-only at the same path, the variables pointing TLS clients at it),
# as the container engine's are.
@pytest.mark.skipif(not _daemon_here(), reason="the pinned Podman or Docker CLI, or a static "
                                               "busybox, is not here")
def test_a_machines_daemons_containers_trust_the_runs_authority(tmp_path, monkeypatch):
    from harness.entries import intercept

    svc = _key_service(tmp_path, monkeypatch)
    w, close = _world(tmp_path, monkeypatch, script=DAEMON_TRUST_CHECK, accounts=["rowan"],
                      network={"models": "proxy-only", "search": "none", "hosts": [SVC]},
                      sandbox={"needs": ["container-daemon"]})
    try:
        outcome = _run(w)
    finally:
        close()
        svc.close()
    said = (w["run"] / "out" / "trust.txt").read_text(encoding="utf-8")
    assert outcome.status == "completed", (outcome, said)
    assert said.startswith("build 0") and "\nrun 0" in said, said
    lines = said.splitlines()
    at = lines.index(next(ln for ln in lines if ln.startswith("run 0")))
    bundle, ca = lines[at + 1].split()
    assert bundle == f"{intercept.KEYS_CA_INSIDE}/{intercept.BUNDLE}"
    assert ca == f"{intercept.KEYS_CA_INSIDE}/{intercept.CA_FILE}"
    assert int(lines[at + 2]) >= 1 and "BEGIN CERTIFICATE" in "\n".join(lines[at + 3:])
    assert "PRIVATE KEY" not in said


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
    assert "haskap-entry-remote-" in (w["run"] / "out" / "cgroup.txt").read_text(encoding="utf-8")
    used = [e for e in events if e.get("control") == "memory_used"]
    assert used and used[0]["limit_mb"] == 512 and not used[0]["exceeded"], events


OVER_LIMIT = r'''
data = b"\x01" * (600 << 20)
'''


# A jail that goes over its memory on the machine: the kernel ends it, and the run says so even
# though the scope was gone before the next sample (systemd stops a scope on an OOM kill): its
# result "oom-kill" and memory peak are read from systemd, and the failed scope is cleared, so
# none is left there (found on a real machine without Incus, 2026-12-10: "exceeded" was False,
# the peak 0, and a failed unit stayed behind).
@pytest.mark.skipif(not _scope_here(), reason="no systemd user scope can be made here")
def test_a_jail_over_its_memory_on_the_machine_is_said_to_be(tmp_path, monkeypatch):
    w, close = _world(tmp_path, monkeypatch, script=OVER_LIMIT,
                      compute={"local": True, "machine": True, "max_tasks": 64,
                               "memory_mb": 256})
    events = []
    try:
        outcome = _run(w, on_event=events.append)
    finally:
        close()
    used = [e for e in events if e.get("control") == "memory_used"]
    assert used and used[0]["exceeded"] and used[0]["limit_mb"] == 256, events
    assert used[0]["peak_mb"] >= 200, used
    assert outcome.status == "failed"
    assert "more than its memory limit of 256 MB" in outcome.detail, outcome
    left = subprocess.run(["systemctl", "--user", "list-units", "--failed", "--plain",
                           "--no-legend", "haskap-entry-remote-*"], capture_output=True,
                          text=True, timeout=30, check=False).stdout
    assert left.strip() == "", left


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


ENGINE_CHECK = ECHO + r"""
import http.client, socket, struct
class _Docker(http.client.HTTPConnection):
    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.connect(os.environ["DOCKER_HOST"][len("unix://"):])
def call(method, route, obj=None):
    c = _Docker("docker", timeout=120)
    c.request(method, "/v1.44" + route, body=None if obj is None else json.dumps(obj),
              headers={"Content-Type": "application/json"})
    r = c.getresponse()
    data = r.read()
    c.close()
    if (r.getheader("Content-Type") or "").startswith("application/json") and data:
        return r.status, json.loads(data)
    return r.status, data
def run(cid, cmd):
    _st, ex = call("POST", f"/containers/{cid}/exec",
                   {"Cmd": cmd, "AttachStdout": True, "AttachStderr": True})
    _st, raw = call("POST", f"/exec/{ex['Id']}/start", {"Detach": False, "Tty": False})
    out, err, i = b"", b"", 0
    while i + 8 <= len(raw):
        kind, n = struct.unpack(">BxxxL", raw[i:i + 8])
        chunk, i = raw[i + 8:i + 8 + n], i + 8 + n
        out, err = (out + chunk, err) if kind == 1 else (out, err + chunk)
    _st, info = call("GET", f"/exec/{ex['Id']}/json")
    return [info["ExitCode"], out.decode(), err.decode()]
said = {"version": call("GET", "/version")[1]["ApiVersion"]}
said["unpinned"] = call("POST", "/images/create?fromImage=docker.io/library/other&tag=1")[0]
said["image"] = call("GET", "/images/docker.io%2Flibrary%2Fhaskap-test/json")[0]
st, made = call("POST", "/containers/create", {"Image": "docker.io/library/haskap-test",
                                              "Cmd": ["tail", "-f", "/dev/null"]})
cid = made["Id"]
said["start"] = call("POST", f"/containers/{cid}/start")[0]
said["echo"] = run(cid, ["/usr/bin/bash", "-c", "echo in-a-container $EUID"])
said["image_file"] = run(cid, ["/usr/bin/bash", "-c", "echo $(< /etc/haskap-image) ok"])
said["refused"] = run(cid, ["/usr/bin/bash", "-c", "rm -rf /tmp/x"])
said["cgroup"] = run(cid, ["/usr/bin/bash", "-c", "echo $(< /proc/self/cgroup)"])
said["removed"] = call("DELETE", f"/containers/{cid}")[0]
open(os.path.join(os.environ["OUT"], "engine.txt"), "w").write(json.dumps(said))
"""


def _engine_here() -> bool:
    from harness.runtime import container

    return not container.problem() and _scope_here() and shutil.which("ldd") is not None


# The container engine on a machine: the same Haskap engine, started there by the machine's
# agent before the jail; its pinned image pulled there by digest through the run's pull gate
# home (the registry here a stand-in) into the entry's own image store there, kept for its next
# run; its socket the jail's Docker socket; each exec a sandbox on the image, checked by the
# run's risk service home first and held to its memory limit in a scope there.
@pytest.mark.skipif(not _engine_here(), reason="containers or a memory limit are not available "
                                               "here")
def test_an_entry_that_needs_the_container_engine_runs_its_pinned_image_there(tmp_path,
                                                                             monkeypatch):
    from harness.runtime import container
    from tests.entries.test_needs_jailed import _bash_layer
    from tests.entries.test_sandbox_needs import _digest, _FakeRegistry

    layer = _bash_layer(tmp_path / "layer.tar.gz")
    reg = _FakeRegistry(layer.read_bytes(),
                        arch=container._ARCH.get(os.uname().machine, os.uname().machine))
    digest = _digest(reg.index)
    # The registry, as the pull gate here reaches it (nothing of this computer's image store
    # is used: the machine pulls its own).
    monkeypatch.setattr(container, "_urlopen", reg)
    monkeypatch.setattr(container, "images_root", lambda: tmp_path / "no-images-here")
    w, close = _world(tmp_path, monkeypatch, script=ENGINE_CHECK,
                      sandbox={"needs": ["container-engine"], "engine_images": [
                          {"ref": "docker.io/library/haskap-test", "digest": digest,
                           "tag": "1"}]},
                      compute={"local": True, "machine": True, "memory_mb": 512})
    try:
        outcome = _run(w)
        said = json.loads((w["run"] / "out" / "engine.txt").read_text(encoding="utf-8"))
        pulled = len(reg.calls)
        again = _run(w)
        store = w["root"] / "container-images" / "echo-agent"
        kept = sorted(p.name for p in store.iterdir())
    finally:
        close()
    assert outcome.status == "completed", outcome
    assert said["version"] == "1.44" and said["image"] == 200 and said["start"] == 204
    # Only its pinned image: another is refused.
    assert said["unpinned"] == 404
    code, out, _ = said["echo"]
    assert code == 0 and out.split() == ["in-a-container", "0"], said
    assert said["image_file"][0] == 0 and said["image_file"][1].strip() == "ok", said
    # Checked by the run's risk service home before it ran, and never run.
    code, _, err = said["refused"]
    assert code == 126 and "Haskap refused" in err, said
    # Held to its memory limit in a scope of its own there.
    assert "haskap-entry-exec-" in said["cgroup"][1], said
    assert said["removed"] == 204
    # Pulled there by digest through the pull gate, into the entry's own store there, and
    # kept for its next run (which asked the registry nothing).
    urls = [u for u, _h in reg.calls]
    assert urls[0] == ("https://registry-1.docker.io/v2/library/haskap-test/manifests/"
                       + digest)
    assert all("/manifests/sha256:" in u or "/blobs/sha256:" in u or u.startswith(reg.realm)
               for u in urls)
    assert kept == [digest.removeprefix("sha256:")]
    assert again.status == "completed", again
    assert len(reg.calls) == pulled
    assert not (tmp_path / "no-images-here").exists()


# An image Haskap assembles from a lock where its project publishes none for the platform
# (harness.runtime.deb_image: MLT's arm64 image), on a machine of that platform: its lock
# shipped, its Debian packages fetched here and shipped, its base pulled there through the pull
# gate, and the image assembled there under the project's own pin; the entry's containers run
# on it. (Here, an x86-64 computer, a lock for linux-x64 stands in for MLT's linux-arm64 one.)
@pytest.mark.skipif(not _engine_here(), reason="containers or a memory limit are not available "
                                               "here")
def test_an_assembled_image_is_assembled_on_the_machine(tmp_path, monkeypatch):
    import hashlib

    from harness.runtime import container, deb_image
    from tests.entries.test_mlt_pack import SNAPSHOT, _deb
    from tests.entries.test_needs_jailed import _bash_layer
    from tests.entries.test_sandbox_needs import _digest, _FakeRegistry

    layer = _bash_layer(tmp_path / "layer.tar.gz")
    reg = _FakeRegistry(layer.read_bytes(),
                        arch=container._ARCH.get(os.uname().machine, os.uname().machine))
    base_digest = _digest(reg.index)
    monkeypatch.setattr(container, "_urlopen", reg)
    monkeypatch.setattr(container, "images_root", lambda: tmp_path / "no-images-here")
    data = _deb({"etc/haskap-assembled": b"from-its-lock\n"})
    sha = hashlib.sha256(data).hexdigest()
    cache = tmp_path / "deb-cache"
    cache.mkdir()
    (cache / f"{sha}.deb").write_bytes(data)
    monkeypatch.setattr(remote, "_deb_cache", lambda: cache)
    lock = tmp_path / "adapters" / "melt-lock.json"
    lock.parent.mkdir()
    lock.write_text(json.dumps({
        "platform": install.platform_key(), "snapshot": "20261122T203011Z",
        "base": {"ref": "docker.io/library/haskap-test", "digest": base_digest},
        "debs": [{"package": "melt", "version": "1", "url": f"{SNAPSHOT}pool/main/melt.deb",
                  "sha256": sha, "size": len(data)}], "links": {}}), encoding="utf-8")
    real_lock_for = deb_image.lock_for
    monkeypatch.setattr(deb_image, "lock_for", lambda img, platform=None: (
        lock if img.ref.endswith("haskap-melt") else real_lock_for(img, platform)))
    melt = "sha256:" + "c" * 64
    script = ENGINE_CHECK.replace("haskap-test", "haskap-melt").replace(
        'said["removed"] =',
        'said["assembled"] = run(cid, ["/usr/bin/bash", "-c", "echo $(< /etc/haskap-assembled)"])'
        '\nsaid["removed"] =')
    w, close = _world(tmp_path, monkeypatch, script=script,
                      sandbox={"needs": ["container-engine"], "engine_images": [
                          {"ref": "docker.io/library/haskap-melt", "digest": melt, "tag": "1",
                           "assembled": {install.platform_key(): "adapters/melt-lock.json"}}]},
                      compute={"local": True, "machine": True, "memory_mb": 512})
    try:
        outcome = _run(w)
        said = json.loads((w["run"] / "out" / "engine.txt").read_text(encoding="utf-8"))
        kept = sorted(p.name for p in (w["root"] / "container-images" / "echo-agent").iterdir())
    finally:
        close()
    assert outcome.status == "completed", outcome
    assert said["image"] == 200 and said["start"] == 204, said
    code, out, _ = said["assembled"]
    assert code == 0 and out.strip() == "from-its-lock", said
    # Its base pulled there by digest through the pull gate; the project's own image never.
    urls = [u for u, _h in reg.calls]
    assert urls and all("haskap-test" in u or u.startswith(reg.realm) for u in urls), urls
    # Kept there under the project's pin (and its base's).
    assert melt.removeprefix("sha256:") in kept and base_digest.removeprefix("sha256:") in kept
    assert not (tmp_path / "no-images-here").exists()


def test_the_pull_gate_fetches_only_a_pinned_repositorys_blobs_by_digest(monkeypatch):
    from harness.runtime import container
    from tests.entries.test_sandbox_needs import _FakeRegistry

    reg = _FakeRegistry(b"layer")
    monkeypatch.setattr(container, "_urlopen", reg)
    pin = "sha256:" + "a" * 64
    gate = remote.PullGate({"docker.io/library/haskap-test": pin})

    def ask(url: str) -> int:
        s = unix_client.connect(str(gate.path))
        s.sendall(json.dumps({"url": url, "headers": {"Cookie": "x"}}).encode() + b"\n")
        f = s.makefile("rb")
        head = json.loads(f.readline())
        f.read()
        s.close()
        return head["status"]

    base = "https://registry-1.docker.io/v2/library/haskap-test"
    try:
        # A tag, another repository, another host, a query, plain http: refused here.
        assert ask(f"{base}/manifests/latest") == 403
        assert ask(f"https://registry-1.docker.io/v2/library/other/blobs/{pin}") == 403
        assert ask(f"https://evil.example/v2/library/haskap-test/blobs/{pin}") == 403
        assert ask(f"{base}/blobs/{pin}?x=1") == 403
        assert ask(f"http://registry-1.docker.io/v2/library/haskap-test/blobs/{pin}") == 403
        # The realm is admitted only once the pinned registry named it.
        assert ask(reg.realm + "?scope=x") == 403
        assert ask(f"{base}/blobs/{pin}") == 401
        assert ask(reg.realm + "?scope=x") == 200
        # Nothing but Accept and Authorization was sent on.
        assert all(set(h) <= {"Accept", "Authorization"} for _u, h in reg.calls)
    finally:
        gate.close()
    assert not gate.path.exists()


STACK_CHECK = r"""
import json, os, socket
def post(msg):
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.connect("/run/haskap-stack.sock")
    body = json.dumps(msg).encode()
    s.sendall(b"POST / HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n"
              + f"Content-Length: {len(body)}\r\n\r\n".encode() + body)
    data = b""
    while True:
        chunk = s.recv(65536)
        if not chunk:
            break
        data += chunk
    return data.decode("utf-8", "replace")
said = {"stray": post({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                       "params": {"name": "rm", "arguments": {}}}),
        "code": post({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                      "params": {"name": "run", "arguments": {"code": "1"}}})}
open(os.environ["OUT"] + "/gate.json", "w").write(json.dumps(said))
"""


def _stack_here() -> bool:
    from tests.entries.test_service_stack import _ready

    return _ready() and _scope_here()


# A skill pack's service stack on a machine: the same stack, started there by the machine's
# agent before the jail, its pinned image pulled there through the pull gate home into the
# pack's own image store there; its MCP gate there, bound into the jail (a tool its host may
# not call refused there, a code call with no safety check refused); its end job's export into
# the run's outputs folder there, which comes home with the rest; its events sent home.
@pytest.mark.skipif(not _stack_here(), reason="containers, a memory limit or busybox are "
                                              "missing")
def test_a_skill_packs_service_stack_runs_there(tmp_path, monkeypatch):
    from harness.runtime import container, jail
    from tests.entries.test_sandbox_needs import _digest, _FakeRegistry
    from tests.entries.test_service_stack import _busybox_layer

    layer = _busybox_layer(tmp_path / "layer.tar.gz")
    if layer is None:
        pytest.skip("no static busybox to build a test image from")
    reg = _FakeRegistry(layer.read_bytes(),
                        arch=container._ARCH.get(os.uname().machine, os.uname().machine))
    monkeypatch.setattr(container, "_urlopen", reg)
    ref, digest = "docker.io/library/haskap-stack-test", _digest(reg.index)
    run_dir = tmp_path / "run"
    ws, out, src = run_dir / "ws", run_dir / "out", tmp_path / "src"
    for d in (ws, out, src):
        d.mkdir(parents=True)
    (src / "check.py").write_text(STACK_CHECK, encoding="utf-8")
    rroot = Path(tempfile.mkdtemp(prefix="hxr-", dir="/tmp"))
    stand = str(tmp_path / "stack-gate.sock")
    bb = "/usr/bin/busybox"

    def step(name, script, **kw) -> dict:
        return {"name": name, "image": ref, "argv": [bb, "sh", "-c", script], "user": 0,
                "workdir": "/", "env": {}, "port": 0, "ready_file": "", "job": False,
                "timeout_s": 60, "binds": [], **kw}

    st = {"store": "stack-pack", "name": "stack-pack", "memory_mb": 256,
          "images": {ref: digest},
          "steps": [step("setup", "echo made > /www/index.html; echo tok-1 > /state/token",
                         job=True, binds=[{"kind": "volume", "name": "www", "inside": "/www"},
                                          {"kind": "state", "inside": "/state"}]),
                    {**step("web", ""), "argv": [bb, "httpd", "-f", "-p", "127.0.0.1:18080",
                                                 "-h", "/www"], "port": 18080,
                     "binds": [{"kind": "volume", "name": "www", "inside": "/www"}]}],
          "end": [step("export", "cp /www/index.html /out/exported.txt", job=True,
                       binds=[{"kind": "volume", "name": "www", "inside": "/www"},
                              {"kind": "outputs", "src": str(out), "inside": "/out"}])],
          "mcp": {"port": 18080, "path": "/", "tools": ["ok", "run"],
                  "code_tools": {"run": "code"}, "language": "javascript",
                  "token_file": "token", "token_param": "t"},
          "gate": stand, "egress": "", "records": []}
    launch = remote.Launch(
        entry_name="Stack test", argv=["/usr/bin/python3", "-I", str(src / "check.py")],
        env={"PATH": "/usr/bin:/bin", "OUT": str(out)}, writable=[run_dir], stack=st,
        spec=jail.JailSpec(chdir=ws, mounts=(
            ("--ro-bind", str(src), str(src)), ("--bind", str(ws), str(ws)),
            ("--bind", str(out), str(out)), ("--bind", stand, "/run/haskap-stack.sock"),
            ("--unshare-net",))))
    events, done = [], threading.Event()

    def send(e: dict) -> None:
        events.append(e)
        if e.get("event") == "exited":
            done.set()

    def ops():
        done.wait(120)
        yield from ()

    m = remote.Machine(remote.LocalTransport(), root=str(rroot))
    try:
        remote.run(m, launch, send, ops())
        kept = sorted(p.name for p in (rroot / "container-images" / "stack-pack").iterdir())
        left = list((rroot / "runs").iterdir())
    finally:
        shutil.rmtree(rroot, ignore_errors=True)
    started = next(e for e in events if e["event"] == "started")
    exited = next(e for e in events if e["event"] == "exited")
    assert exited["returncode"] == 0, exited
    said = json.loads((out / "gate.json").read_text(encoding="utf-8"))
    assert "Haskap does not offer the tool 'rm'" in said["stray"], said
    assert "no safety check is connected" in said["code"], said
    # Its end job's export came home with the run's outputs.
    assert (out / "exported.txt").read_text(encoding="utf-8") == "made\n"
    controls = [e.get("control") for e in started["stack_events"]]
    assert "stack_started" in controls, started
    ended = [e.get("control") for e in exited.get("stack_events") or []]
    assert "stack_tool_refused" in ended and "stack_stopped" in ended, exited
    # Pulled there through the pull gate into the pack's own store, kept; the run's folder gone.
    assert kept == [digest.removeprefix("sha256:")]
    assert left == []
    assert any(u.endswith(f"/manifests/{digest}") for u, _h in reg.calls)


def test_the_support_matrix_names_the_missing_machine(tmp_path, monkeypatch):
    from harness.machines import incus
    from harness.machines import registry as machines

    world, close = _world(tmp_path, monkeypatch, stand_in=False)
    close()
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


# This computer stands in for a machine only where Haskap would take it as one: on Linux, with
# its working bubblewrap; on any other computer the stand-in's own probe has Haskap refuse it,
# saying it has no bubblewrap (the remote agent there answers its probe alone).
def test_this_computer_stands_in_for_a_machine_only_where_haskap_takes_it_as_one():
    import sys

    if sys.platform.startswith("linux"):
        assert _stand_in_refusal() == ""
        return
    if sys.platform == "win32":
        from harness.runtime import toolchains

        if toolchains.busybox() is None:
            pytest.skip("the pinned BusyBox is not installed here")
    assert _stand_in_refusal().startswith("the machine has no bubblewrap (bwrap)")
    facts = remote.Machine(remote.LocalTransport()).probe()
    assert facts["platform"] == install.platform_key() and facts["bwrap_works"] is False
    # Nothing but its probe runs there.
    p = remote.LocalTransport().run(remote.agent_command("clean", "nothing-here"))
    assert p.returncode == 2 and b"runs only on a Linux machine" in p.stderr


# What the machine is sent of Haskap has all that it imports as it starts: a module left out stops every entry that needs
# the container engine there.
def test_what_a_machine_is_sent_imports_nothing_it_has_not():
    import ast

    sent = {dest for _src, dest in remote._KIT} | {f"{pkg}/__init__.py" for pkg in remote._KIT_PACKAGES}
    missing = set()

    # (An import that may fail, or that only Windows or a Mac makes, is the module's own to answer for.)
    def look(file: str, body) -> None:
        for node in body:
            if isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] in ("harness", "adapters"):
                at = node.module.replace(".", "/")
                if f"{at}.py" not in sent:
                    missing.update((file, f"{at}/{a.name}.py") for a in node.names if f"{at}/{a.name}.py" not in sent)
            elif isinstance(node, ast.ClassDef):
                look(file, node.body)

    root = Path(remote.__file__).resolve().parents[2]
    for src, _dest in remote._KIT:
        look(src, ast.parse((root / src).read_text(encoding="utf-8")).body)
    assert missing == set()


# The machine stand-in runs a command line with this computer's sh: /bin/sh, or on Windows,
# which has none, Haskap's pinned BusyBox's sh (a missing /bin/sh was WinError 2 there).
def test_the_machine_stand_in_runs_its_commands_with_this_computers_sh():
    import sys

    from harness.runtime import toolchains

    if sys.platform == "win32" and toolchains.busybox() is None:
        pytest.skip("the pinned BusyBox is not installed here")
    p = remote.LocalTransport().run('echo "$((1 + 2))"')
    assert (p.returncode, p.stdout.strip()) == (0, b"3"), p.stderr
    assert Path(remote.local_shell()[-1]).name == "sh"


# From Windows, whose command lines hold at most 32767 characters (the agent's source alone is
# longer: WinError 206 for the ssh started with it), the agent is sent compressed in a line that
# unpacks it there: the same source, run as the same -c program with the same arguments.
def test_from_windows_the_agent_is_sent_in_a_line_windows_can_start(monkeypatch):
    import base64
    import re
    import shlex
    import zlib

    assert len(remote.AGENT.read_text(encoding="utf-8")) > 32767
    monkeypatch.setattr(remote.sys, "platform", "linux")
    plain = remote.agent_command("probe", "/r")
    monkeypatch.setattr(remote.sys, "platform", "win32")
    line = remote.agent_command("probe", "/r")
    assert len(line) < 32767 < len(plain)
    argv = shlex.split(line)
    assert argv[:3] == [remote.REMOTE_PYTHON, "-I", "-c"] and argv[4:] == ["probe", "/r"]
    packed = re.search(r"b64decode\('([A-Za-z0-9+/=]+)'\)", argv[3]).group(1)
    assert zlib.decompress(base64.b64decode(packed)).decode("utf-8") == \
        remote.AGENT.read_text(encoding="utf-8")
    compile(argv[3], "<line>", "exec")


# ---------------------------------------------------------------------------------------
# The machine's side: shipping and bringing back


def test_unpack_checks_the_archive_and_the_tree(tmp_path):
    src = tmp_path / "src"
    (src / "d").mkdir(parents=True)
    (src / "d" / "f").write_text("hello", encoding="utf-8")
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


# An archive that Haskap did not pack so is refused whole, before anything of it is unpacked, and kept as it is: the machine's
# copy goes when the run ends.
@pytest.mark.parametrize("member", ["hardlink", "hardlink-to-link", "twice", "absolute", "escape", "back"])
def test_an_unsafe_archive_from_the_machine_is_refused(tmp_path, member):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        info = tarfile.TarInfo("0/x")
        if member == "hardlink":
            info.type, info.linkname = tarfile.LNKTYPE, "/etc/passwd"
        elif member == "hardlink-to-link":
            first = tarfile.TarInfo("0/l")
            first.type, first.linkname = tarfile.SYMTYPE, "/etc/passwd"
            tar.addfile(first)
            info.type, info.linkname = tarfile.LNKTYPE, "0/l"
        elif member == "twice":
            tar.addfile(info, io.BytesIO(b""))
        elif member == "absolute":
            info.name = "/0/x"
        elif member == "back":
            info.name = "0/../1/x"
        else:
            info.name = "../../escape"
        tar.addfile(info, io.BytesIO(b""))
    m = remote.Machine(_Packs(buf.getvalue()), root="/nowhere")
    into = tmp_path / "into"
    into.mkdir()
    with pytest.raises(remote.RemoteRefused, match="refused when brought back") as said:
        m.fetch(["/nowhere/a"], into)
    assert not (tmp_path / "escape").exists() and list(into.iterdir()) == []
    kept = Path(str(said.value).partition("came back is in ")[2].partition(",")[0])
    assert kept.read_bytes() == buf.getvalue()
    shutil.rmtree(kept.parent)


def test_mirror_makes_the_place_what_the_copy_is(tmp_path):
    src, dst = tmp_path / "src", tmp_path / "dst"
    (src / "a").mkdir(parents=True)
    (src / "a" / "f").write_text("new", encoding="utf-8")
    os.symlink("a/f", src / "l")
    (dst / "a").mkdir(parents=True)
    (dst / "a" / "f").write_text("old", encoding="utf-8")
    (dst / "gone").write_text("x", encoding="utf-8")
    (dst / "__pycache__").mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    os.symlink(outside, dst / "gone-link")
    os.symlink("gone", dst / "l")
    remote.mirror(src, dst)
    assert (dst / "a" / "f").read_text(encoding="utf-8") == "new"
    assert not (dst / "gone").exists()
    assert (dst / "__pycache__").is_dir()
    assert os.readlink(dst / "l") == "a/f" and os.readlink(dst / "gone-link") == str(outside)
    assert outside.is_dir() and list(outside.iterdir()) == []


# A place brought back is put back only when its links stay inside it, followed as they
# will be once it is the place (the "data" filter checks them only against the folder all
# places come back in): never a link out of it, through a link to "." and up, nor the place
# itself made a link (the next run here would bind its target, the person's home). The rest comes back, and the
# link is named.
@pytest.mark.parametrize("links", [
    {"notes": "../.ssh/id_ed25519"},
    {"r": ".", "e": "r/../.ssh/id_ed25519"},
    {"a": "/etc/passwd"},
    {"sub/l": "../../x"},
])
def test_a_link_out_of_the_place_is_not_put_back(tmp_path, links):
    home = tmp_path / "home"
    (home / ".ssh").mkdir(parents=True)
    (home / ".ssh" / "id_ed25519").write_text("PRIVATE KEY\n", encoding="utf-8")
    here = home / "project"
    here.mkdir()
    (here / "work.txt").write_text("mine", encoding="utf-8")
    got = tmp_path / "into" / "0"
    (got / "sub").mkdir(parents=True)
    (got / "work.txt").write_text("changed", encoding="utf-8")
    for name, target in links.items():
        os.symlink(target, got / name)
    said, = remote.mirror(got, here)
    bad = list(links)[-1]
    assert bad in said and "lead out of project" in said
    assert not os.path.lexists(here / bad) and (here / "r").is_symlink() == ("r" in links)
    assert (here / "work.txt").read_text(encoding="utf-8") == "changed"


def test_a_place_that_is_a_link_itself_is_not_put_back(tmp_path):
    here, got = tmp_path / "project", tmp_path / "got"
    here.mkdir()
    (here / "work.txt").write_text("mine", encoding="utf-8")
    os.symlink(".", got)
    with pytest.raises(remote.RemoteRefused, match="the place itself came back as a link"):
        remote.mirror(got, here)
    assert here.is_dir() and not here.is_symlink()
    assert sorted(os.listdir(here)) == ["work.txt"] and (here / "work.txt").read_text(encoding="utf-8") == "mine"


def test_a_link_out_of_its_own_place_is_left_out_when_brought_back(tmp_path):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for name in ("0", "0/sub", "1"):
            d = tarfile.TarInfo(name)
            d.type, d.mode = tarfile.DIRTYPE, 0o755
            tar.addfile(d)
        info = tarfile.TarInfo("0/sub/ok")
        info.type, info.linkname = tarfile.SYMTYPE, "../f"
        tar.addfile(info)
        info = tarfile.TarInfo("0/x")
        info.type, info.linkname = tarfile.SYMTYPE, "../1/y"
        tar.addfile(info)
    m = remote.Machine(_Packs(buf.getvalue()), root="/nowhere")
    into = tmp_path / "into"
    into.mkdir()
    assert m.fetch(["/nowhere/a", "/nowhere/b"], into) == {0: [("x", "../1/y")]}
    assert os.readlink(into / "0" / "sub" / "ok") == "../f" and not os.path.lexists(into / "0" / "x")


def test_a_link_inside_the_place_is_put_back(tmp_path):
    got, here = tmp_path / "got", tmp_path / "here"
    (got / "a").mkdir(parents=True)
    (got / "a" / "f").write_text("x", encoding="utf-8")
    (got / "b" / "c").mkdir(parents=True)
    os.symlink("../../a/f", got / "b" / "c" / "l")
    os.symlink("b/c/../../a", got / "up")
    os.symlink("dangling", got / "d")
    here.mkdir()
    remote.mirror(got, here)
    assert (here / "b" / "c" / "l").read_text(encoding="utf-8") == "x"
    assert os.readlink(here / "up") == "b/c/../../a" and os.readlink(here / "d") == "dangling"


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
        "KbdInteractiveAuthentication no\nAllowStreamLocalForwarding yes\n" + extra, encoding="utf-8")
    proc = subprocess.Popen([sshd, "-D", "-e", "-f", str(where / "sshd_config")],
                            stderr=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            with socket.socket() as s:
                if s.connect_ex(("127.0.0.1", port)) == 0:
                    break
            time.sleep(0.1)
        line = (where / "hostkey.pub").read_text(encoding="utf-8").split()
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

    _needs_the_stand_in()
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
    return [json.loads(ln) for ln in (state / "log.jsonl").read_text(encoding="utf-8").splitlines()]


def test_an_entry_runs_in_an_incus_instance_on_a_machine(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", SECRET)
    with _incus_world(tmp_path, monkeypatch) as (w, state):
        outcome = _run(w)
    assert outcome.status == "completed", outcome
    report = (w["run"] / "out" / "report.md").read_text(encoding="utf-8")
    assert "answer: hello from model" in report and "rm: False" in report
    assert "direct: blocked" in report
    ws = w["run"] / "ws"
    assert not (ws / "old.txt").exists() and (ws / "pkg" / "new.py").read_text(encoding="utf-8") == "x = 1\n"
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
    assert SECRET not in (state / "log.jsonl").read_text(encoding="utf-8")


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
            (keys / "known_hosts").write_text(known, encoding="utf-8")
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
        report = (w["run"] / "out" / "report.md").read_text(encoding="utf-8")
        assert "benign: benign-ran" in report and "EPERM" in report
        assert "pip-ran" not in report
        return
    report = (w["run"] / "out" / "report.md").read_text(encoding="utf-8")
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
    report = (w["run"] / "out" / "report.md").read_text(encoding="utf-8")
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
    report = (w["run"] / "out" / "report.md").read_text(encoding="utf-8")
    # Nothing refused at exec (its hooks check commands): the shell ran.
    assert "EPERM" not in report and "rc=" in report
    from harness.runtime import execve_guard

    rows = execve_guard.read_record(w["run"] / execve_guard.RECORD_NAME)
    assert any(r["command"].startswith("pip install") for r in rows), rows
    assert not [r for r in rows if r["decision"] == "deny"]


MARKED = r'''
import os, subprocess, sys
out = os.environ["OUT"]
plain = subprocess.run(["/bin/sh", "-c", "pip install ./x; echo plain-rc=$?"],
                       capture_output=True, text=True)
# A process marked for the check (as Haskap's checked server marks a project's MCP server).
mark = ("import os, subprocess, sys; sys.path.insert(0, os.environ['SHARED'])\n"
        "import checked_server\n"
        "assert checked_server.mark()\n"
        "print(subprocess.run(['/bin/echo', 'marked-benign'], capture_output=True, "
        "text=True).stdout.strip())\n"
        "try:\n"
        "    subprocess.run(['/bin/sh', '-c', 'pip install ./y'])\n"
        "    print('marked-ran')\n"
        "except PermissionError as exc:\n"
        "    print('marked-EPERM', exc)\n")
marked = subprocess.run([sys.executable, "-I", "-c", mark], capture_output=True, text=True)
open(os.path.join(out, "report.md"), "w").write(
    f"# Marked\n\nplain: {plain.stdout.strip()}\nmarked: {marked.stdout.strip()} "
    f"{marked.stderr.strip()[-300:]}\n")
'''


# A launch whose plan marks its processes for the exec check (LaunchPlan.exec_check_marked:
# Roo Code CLI's project MCP servers), on a machine as here: the jail's own execs only
# recorded (its commands checked by its hooks), a marked process's refused at exec there by
# the machine's exec guard, asking the run's risk service here.
@pytest.mark.skipif(not _exec_check_here(), reason="no seccomp user notification here")
@pytest.mark.parametrize("where", ["here", "machine"])
def test_a_launchs_marked_processes_are_checked_at_exec(tmp_path, monkeypatch, where):
    w, close = _world(tmp_path, monkeypatch, script=MARKED, controls__risky_commands="hooks",
                      models=NO_MODEL)
    runner = w["co"] / "adapters" / "echo_agent_adapter" / "runner.py"
    runner.write_text(RUNNER.replace("rw=(ctx.workspace, ctx.outputs_dir, ctx.scratch))",
                                     "rw=(ctx.workspace, ctx.outputs_dir, ctx.scratch),\n"
                                     "                          exec_check_marked=True)"), encoding="utf-8")
    checker = _NoInstalls()
    checker.run_dir = w["run"]
    try:
        outcome = _run(w, checker=checker, machine="m1" if where == "machine" else "")
    finally:
        close()
    assert outcome.status == "completed", outcome
    report = (w["run"] / "out" / "report.md").read_text(encoding="utf-8")
    # Its own pip ran (only recorded); the marked process's was refused at exec.
    assert "plain-rc=" in report and "plain-rc=126" not in report, report
    assert "marked-benign" in report and "marked-EPERM" in report, report
    assert "marked-ran" not in report
    from harness.runtime import execve_guard

    rows = execve_guard.read_record(w["run"] / execve_guard.RECORD_NAME)
    assert any("pip install ./y" in r["command"] and r["decision"] == "deny"
               for r in rows), rows
    assert not any("pip install ./x" in r["command"] and r["decision"] == "deny"
                   for r in rows), rows


OWN_CHECK = ECHO + r'''
import os
eng = os.environ.get("HX_ENGINE") or open(os.path.join(os.getcwd(), "engine.txt")).read().strip()
said = [str(os.access(os.path.join(eng, "Engine/Binaries/Linux/UnrealEditor-Cmd"), os.X_OK))]
try:
    open(os.path.join(eng, "Engine/x"), "w").write("x")
    said.append("engine-writable")
except OSError:
    said.append("engine-read-only")
open(os.path.join(eng, "Engine/Saved/log"), "w").write("saved\n")
said.append("saved-writable")
open(os.path.join(os.environ["OUT"], "own.txt"), "w").write(" ".join(said))
'''


# A skill pack's own programs on a machine (pack.own_programs: an Unreal Engine): the machine's
# folder at the path the person saved, checked there by its agent and bound read-only at that
# path (its Saved folder read-write), never shipped; a machine without it refuses the run.
@pytest.mark.parametrize("there", [True, False])
def test_a_persons_own_program_is_the_machines_folder_at_its_path(tmp_path, monkeypatch,
                                                                  there):
    import dataclasses

    from tests.entries.test_unity_unreal import _engine

    eng = tmp_path / "machine-UE"
    if there:
        _engine(eng)
    prog = {"name": "Unreal Engine", "path": str(eng),
            "marks": ["Engine/Binaries/Linux/UnrealEditor-Cmd"], "bin": [],
            "writes": ["Engine/Saved"], "field": "UNREAL_ENGINE_FOLDER"}
    real = broker.Broker._launch

    def launch(self, req, **kw):
        got = real(self, req, **kw)
        return dataclasses.replace(got, machine_own=(prog,)) if kw.get("remote") else got

    monkeypatch.setattr(broker.Broker, "_launch", launch)
    w, close = _world(tmp_path, monkeypatch, script=OWN_CHECK)
    (w["run"] / "ws" / "engine.txt").write_text(str(eng), encoding="utf-8")
    try:
        outcome = _run(w)
        sent = b"".join(w["transport"].sent)
    finally:
        close()
    if not there:
        assert outcome.status == "failed" and "has no folder" in outcome.detail, outcome
        assert "Unreal Engine" in outcome.detail
        return
    assert outcome.status == "completed", outcome
    said = (w["run"] / "out" / "own.txt").read_text(encoding="utf-8")
    assert said == "True engine-read-only saved-writable", said
    assert (eng / "Engine" / "Saved" / "log").read_text(encoding="utf-8") == "saved\n"
    assert not (eng / "Engine" / "x").exists()
    # Never shipped: no tree of it was sent.
    assert b"stand-in UnrealEditor" not in sent


def test_the_broker_socket_is_owner_only_and_needs_no_umask(world):
    mode = os.stat(world["ptmp"] / broker.SOCKET_NAME).st_mode & 0o777
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert mode == 0o600
    assert json.dumps({"ok": True})


# ---------------------------------------------------------------------------------------
# Account keys on a machine: the jail there holds a placeholder, the key is put in each
# request to its service's declared host here (harness.entries.intercept.KeyGate)

KEY = "rk-live-REALKEY-0123456789abcdefABCDEF-stays-home"
OTHER_KEY = "sk-OTHER-never-given-0123456789abcdefghij"
SVC = "api.rowansci.com"

# What the jail's program does with its account: one request to its service with the key in its
# documented header, one with the placeholder in a header and a query parameter that are not
# where the service takes its key (left as they are); then it writes down everything it can see
# of its environment and of the files of its home and working copy.
KEY_CHECK = r'''
import json, os, urllib.request
key = os.environ.get("ROWAN_API_KEY", "")
def ask(path, headers):
    req = urllib.request.Request("https://api.rowansci.com" + path, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read())
    except Exception as exc:
        return {"failed": repr(exc)}
said = {"key": key,
        "first": ask("/user/me", {"X-API-Key": key}),
        "stray": ask("/echo?q=" + key, {"X-Note": key}),
        "env": dict(os.environ)}
seen = {}
for top in (os.environ["HOME"], os.getcwd()):
    for d, _dirs, names in os.walk(top):
        for n in names:
            p = os.path.join(d, n)
            try:
                seen[p] = open(p, "rb").read().decode("utf-8", "replace")
            except OSError:
                pass
said["files"] = seen
open(os.path.join(os.environ["OUT"], "keys.json"), "w").write(json.dumps(said))
open(os.path.join(os.environ["OUT"], "report.md"), "w").write("# Keys\n")
'''

# A runner that gives its program its own account's key under the account's variable and
# writes it into a .env file of its home (as Hermes Agent's does).
KEY_RUNNER = r'''
from pathlib import Path
from types import SimpleNamespace
from adapters._shared import model_env
from harness.entries import accounts
from harness.entries.contract import LaunchPlan, Outcome

class _Runner:
    def prepare(self, ctx):
        saved = accounts.env_for(ctx.entry.manifest)
        (Path(ctx.scratch) / ".svc").mkdir(parents=True, exist_ok=True)
        (Path(ctx.scratch) / ".svc" / ".env").write_text(
            "".join(f"{k}={v}\n" for k, v in sorted(saved.items())))
        env = {**model_env.for_manifest(ctx), "OUT": str(ctx.outputs_dir),
               "HOME": str(ctx.scratch), **saved}
        return LaunchPlan(argv=("/usr/bin/python3", str(ctx.entry.source_dir / "echo_agent.py")),
                          env=env, chdir=ctx.workspace, ro=(ctx.entry.source_dir,),
                          rw=(ctx.workspace, ctx.outputs_dir, ctx.scratch))

    def interpret(self, ctx, returncode, outputs, problems):
        if returncode == 0 and not problems:
            return Outcome(status="completed", outputs=outputs)
        return Outcome(status="failed", outputs=outputs, problems=problems,
                       detail=f"exit {returncode}")

RUNNER = _Runner()
'''


# The account's service: an HTTPS server on this computer's loopback answering as SVC with a
# certificate of an authority of the test's own (which the KeyGate's own TLS client is pointed
# at, as it is at this computer's authorities in a real run), recording what it is sent.
class _Service:

    def __init__(self, tmp_path: Path) -> None:
        import ssl
        from http.server import BaseHTTPRequestHandler

        from cryptography.hazmat.primitives import serialization

        from harness.entries import intercept

        ca_key, ca_name, ca = intercept._authority()
        self.ca = tmp_path / "svc-ca.pem"
        self.ca.write_bytes(ca.public_bytes(serialization.Encoding.PEM))
        pem = tmp_path / "svc.pem"
        pem.write_bytes(intercept._leaf(ca_key, ca_name, SVC))
        seen = self.seen = []

        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append({"path": self.path,
                             "headers": {k.lower(): v for k, v in self.headers.items()}})
                out = json.dumps({"key_ok": self.headers.get("X-API-Key") == KEY}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)

            def log_message(self, *a):
                pass

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(pem)
        self.srv.socket = ctx.wrap_socket(self.srv.socket, server_side=True)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.srv.shutdown()


# The service stood up, the KeyGate's TLS client trusting its authority, the run's way out
# reaching SVC at it, and the person's accounts as saved: the key of ``account`` (and another
# account's, which is not given on a machine: Haskap does not stand in for its service).
def _key_service(tmp_path, monkeypatch, account: str = "rowan") -> _Service:
    from harness.entries import accounts, intercept, way_out

    svc = _Service(tmp_path)
    monkeypatch.setattr(intercept.KeyGate, "UPSTREAM_CAFILE", str(svc.ca))

    class Gate(way_out.HostsGate):
        def __init__(self, *a, **kw):
            kw["resolve"] = lambda host, port: (("127.0.0.1", svc.port) if host == SVC
                                                else (host, port))
            super().__init__(*a, **kw)

    monkeypatch.setattr(way_out, "HostsGate", Gate)
    saved = {account: {"ROWAN_API_KEY": KEY}, "definite": {"DEFINITE_API_KEY": OTHER_KEY}}
    monkeypatch.setattr(accounts, "_read", lambda: json.loads(json.dumps(saved)))
    return svc


# Returns: Every byte under ``root`` (the machine's folder there), its files' contents.
def _machine_bytes(root: Path) -> bytes:
    out = b""
    for p in root.rglob("*"):
        if p.is_file() and not p.is_symlink():
            with contextlib.suppress(OSError):
                out += p.read_bytes()
    return out


def _assert_stood_in(w, svc, events, said, outcome) -> None:
    assert outcome.status == "completed", outcome
    # The service got the real key, in its documented header, from here.
    assert said["first"] == {"key_ok": True}, said
    first = svc.seen[0]
    assert first["path"] == "/user/me" and first["headers"]["x-api-key"] == KEY
    # Its jail there held a placeholder of the key's shape, never the key; and the placeholder
    # sent where the service does not take its key (another header, a query) stays as it is.
    ph = said["key"]
    assert ph and ph != KEY and len(ph) == len(KEY) and ph.startswith("rk-live-"), ph
    stray = svc.seen[1]
    assert stray["path"] == f"/echo?q={ph}" and stray["headers"]["x-note"] == ph
    # Nowhere in its jail there: not its environment, not its home's or working copy's files.
    blob = json.dumps(said)
    assert KEY not in blob and OTHER_KEY not in blob
    assert ph in said["env"].values()
    # Its jail trusted the run's authority, bound in from here (no key with it).
    from harness.entries import intercept

    assert said["env"]["SSL_CERT_FILE"] == f"{intercept.KEYS_CA_INSIDE}/{intercept.BUNDLE}"
    # Nothing sent to the machine, and nothing left there, holds either key.
    sent = b"".join(w["transport"].sent)
    assert KEY.encode() not in sent and OTHER_KEY.encode() not in sent
    assert b"PRIVATE KEY" not in sent
    left = _machine_bytes(w["root"])
    assert KEY.encode() not in left and OTHER_KEY.encode() not in left
    assert b"PRIVATE KEY" not in left
    # Recorded: what was given of each account, and each request a key was put in.
    given = [e for e in events if e.get("control") == "account_keys"]
    rowan = next(e for e in given if e["account"] == "rowan")
    assert rowan["given"] == ["ROWAN_API_KEY"] and rowan["hosts"] == [SVC]
    other = next(e for e in given if e["account"] == "definite")
    assert other["withheld"] == ["DEFINITE_API_KEY"] and "not given on a machine" in \
        other["reason"]
    used = [e for e in events if e.get("control") == "account_key"]
    assert [(e["host"], e["method"], e["path"], e["status"], e["accounts"], e["where"])
            for e in used] == [(SVC, "GET", "/user/me", 200, ["rowan"], ["header"])]


# An entry's own account on a machine: its adapter gives its program the key under the
# account's variable and writes it in a .env of its home; there both hold the placeholder.
def test_an_entrys_own_account_key_is_put_in_its_requests_here(tmp_path, monkeypatch):
    svc = _key_service(tmp_path, monkeypatch)
    w, close = _world(tmp_path, monkeypatch, script=KEY_CHECK, accounts=["rowan", "definite"],
                      network={"models": "proxy-only", "search": "none", "hosts": [SVC]})
    (w["co"] / "adapters" / "echo_agent_adapter" / "runner.py").write_text(KEY_RUNNER, encoding="utf-8")
    try:
        events = []
        outcome = _run(w, on_event=events.append)
        said = json.loads((w["run"] / "out" / "keys.json").read_text(encoding="utf-8"))
    finally:
        close()
        svc.close()
    _assert_stood_in(w, svc, events, said, outcome)
    # Its .env there held the placeholder in the key's place, and the other key not at all.
    (dotenv,) = [v for p, v in said["files"].items() if p.endswith("/.svc/.env")]
    assert f"ROWAN_API_KEY={said['key']}\n" in dotenv and "DEFINITE_API_KEY=\n" in dotenv
    # The machine did not change it, so its copy is not brought back over the one here, which
    # keeps the keys the adapter wrote (test_a_scrubbed_place_does_not_rewrite_the_persons_files
    # _on_return): the keys never went there, and the placeholder never came back over them.
    here = (w["run"] / "scratch" / ".svc" / ".env").read_text(encoding="utf-8")
    assert f"ROWAN_API_KEY={KEY}\n" in here and f"DEFINITE_API_KEY={OTHER_KEY}\n" in here
    assert said["key"] not in here and KEY not in dotenv and OTHER_KEY not in dotenv


# A program of a run on a machine whose account is the person's own server at an http:// address, which names another address
# as that server's (as a jail whose connections are redirected names what its client asked for): the key does not go there.
TO_ANOTHER_ADDRESS = r'''
import json, os, socket, urllib.parse
key, its = os.environ["GITEA_TOKEN"], urllib.parse.urlsplit(os.environ["GITEA_URL"])
# (The run's way out, where its model's address is too.)
way = next(urllib.parse.urlsplit(v) for k, v in os.environ.items() if k != "GITEA_URL" and v.startswith("http://127.0.0.1:"))
def ask(at):
    s = socket.create_connection((way.hostname, way.port), timeout=30)
    s.sendall(f"CONNECT {at}:{its.port} HTTP/1.1\r\nX-Haskap-Name: {its.hostname}\r\n\r\n".encode())
    got = s.recv(4096).decode()
    s.sendall(f"GET /x HTTP/1.1\r\nHost: {its.netloc}\r\nAuthorization: token {key}\r\nConnection: close\r\n\r\n".encode())
    return got + s.recv(4096).decode()
said = {"key": key, "its": ask(its.hostname), "other": ask("127.0.0.2")}
open(os.path.join(os.environ["OUT"], "said.json"), "w").write(json.dumps(said))
open(os.path.join(os.environ["OUT"], "report.md"), "w").write("# Asked\n")
'''


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="127.0.0.2 is an address of every Linux alone")
def test_a_key_goes_to_no_other_address_that_a_run_names_as_its_servers(tmp_path, monkeypatch):
    from http.server import BaseHTTPRequestHandler

    from harness.entries import accounts, way_out

    seen = {"127.0.0.1": [], "127.0.0.2": []}

    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            seen[self.server.server_address[0]].append(self.headers.get("Authorization"))
            self.send_response(204)
            self.end_headers()

        def log_message(self, *a):
            pass

    class Gate(way_out.HostsGate):        # (The public web is this computer alone here.)
        def __init__(self, *a, **kw):
            super().__init__(*a, **{**kw, "local": True})

    monkeypatch.setattr(way_out, "HostsGate", Gate)
    mine = ThreadingHTTPServer(("127.0.0.1", 0), H)
    other = ThreadingHTTPServer(("127.0.0.2", mine.server_address[1]), H)
    for srv in (mine, other):
        threading.Thread(target=srv.serve_forever, daemon=True).start()
    saved = {"gitea": {"GITEA_URL": f"http://127.0.0.1:{mine.server_address[1]}", "GITEA_TOKEN": KEY}}
    monkeypatch.setattr(accounts, "_read", lambda: json.loads(json.dumps(saved)))
    w, close = _world(tmp_path, monkeypatch, script=TO_ANOTHER_ADDRESS, accounts=["gitea"],
                      network={"models": "proxy-only", "search": "none", "web": "public"})
    (w["co"] / "adapters" / "echo_agent_adapter" / "runner.py").write_text(KEY_RUNNER, encoding="utf-8")
    try:
        outcome = _run(w)
        assert outcome.status == "completed", outcome
        said = json.loads((w["run"] / "out" / "said.json").read_text(encoding="utf-8"))
    finally:
        close()
        for srv in (mine, other):
            srv.shutdown()
            srv.server_close()
    print(said, seen)
    assert said["key"] != KEY
    assert seen["127.0.0.1"] == [f"token {KEY}"] and not any(KEY in (a or "") for a in seen["127.0.0.2"]), seen


# The host's runner for the pack: its program's environment as the broker gives it (the pack's
# accounts are the broker's to give), its home the run's scratch.
HOST_RUNNER = r'''
from adapters._shared import model_env
from harness.entries.contract import LaunchPlan, Outcome

class _Runner:
    def prepare(self, ctx):
        env = {**model_env.for_manifest(ctx), "OUT": str(ctx.outputs_dir),
               "HOME": str(ctx.scratch)}
        return LaunchPlan(argv=("/usr/bin/python3", str(ctx.entry.source_dir / "echo_agent.py")),
                          env=env, chdir=ctx.workspace, ro=(ctx.entry.source_dir,),
                          rw=(ctx.workspace, ctx.outputs_dir, ctx.scratch))

    def interpret(self, ctx, returncode, outputs, problems):
        if returncode == 0 and not problems:
            return Outcome(status="completed", outputs=outputs)
        return Outcome(status="failed", outputs=outputs, problems=problems,
                       detail=f"exit {returncode}")

RUNNER = _Runner()
'''


# Adds to ``w``'s checkout a host entry ("codex", running KEY_CHECK) and a skill pack on it with
# the Rowan account (its service SVC its declared host), whose tools' .env is written by Haskap
# (pack.accounts_env).
def _add_key_pack(w) -> None:
    from tests.entries.test_manifest_and_registry import COMMIT as C

    co = w["co"]
    host = co / "adapters" / "codex_adapter"
    host.mkdir(parents=True)
    (host / "manifest.yaml").write_text(yaml.safe_dump(_m(
        id="codex", name="Codex", kind="host-agent", source={"path": "catalog_upstream/codex"},
        compute={"local": True, "machine": True})), encoding="utf-8")
    (host / "runner.py").write_text(HOST_RUNNER, encoding="utf-8")
    src = co / "catalog_upstream" / "codex"
    src.mkdir(parents=True)
    (src / "echo_agent.py").write_text(KEY_CHECK, encoding="utf-8")
    upstream.write_record(src, repo="https://github.com/e/codex", commit=C, tag="v1",
                          licence="MIT", imported="2026-11-13")
    pack = co / "adapters" / "key_pack_adapter"
    pack.mkdir(parents=True)
    (pack / "manifest.yaml").write_text(yaml.safe_dump({
        "schema": 1, "id": "key-pack", "name": "Key pack",
        "summary": "Reaches a service with the person's key.", "outcome": "Use my service",
        "kind": "skill-pack", "shelf": "research", "group": "answer",
        "upstream": {"repo": "https://github.com/e/keypack", "commit": C, "tag": "v1",
                     "licence": "MIT"},
        "source": {"path": "catalog_upstream/key-pack"}, "install": {"method": "none"},
        "pack": {"hosts": ["codex"], "accounts_env": ".svc/.env",
                 "skills": [{"name": "svc", "path": "skills/svc", "risk": "R1"}]},
        "accounts": ["rowan", "definite"],
        "entry_points": [{"id": "use", "summary": "Uses the service.", "uses": "run",
                          "inputs": [{"name": "task", "kind": "task"}],
                          "outputs": [{"name": "report", "kind": "report",
                                       "glob": "report.md"}]}],
        "network": {"models": "proxy-only", "search": "none", "hosts": [SVC]},
        "compute": {"local": True, "machine": True},
        "controls": {"pause": "proxy-hold-and-stop", "resume": "restart", "search": "blocked",
                     "risky_commands": "environment-shim", "result_checks": "by-output-kind",
                     "approval": "settings-mode", "credit": "graph-node"},
        "risk": {"tier": "R1", "reasons": ["It reaches its service with the person's key."]}}), encoding="utf-8")
    psrc = co / "catalog_upstream" / "key-pack"
    (psrc / "skills" / "svc").mkdir(parents=True)
    (psrc / "skills" / "svc" / "SKILL.md").write_text(
        "---\nname: svc\ndescription: Uses the service.\n---\nCall the service.\n", encoding="utf-8")
    upstream.write_record(psrc, repo="https://github.com/e/keypack", commit=C, tag="v1",
                          licence="MIT", imported="2026-11-13")
    (co / "adapters" / "index.yaml").write_text(yaml.safe_dump(
        {"entries": ["echo-agent", "codex", "key-pack"]}), encoding="utf-8")


# A skill pack's account on a machine: its host's jail there is given a placeholder for the key
# (and its tools' .env, written by Haskap, holds the placeholder there), and the service at the
# pack's declared host receives the real key, put in here.
def test_a_skill_packs_account_key_is_put_in_its_requests_here(tmp_path, monkeypatch):
    svc = _key_service(tmp_path, monkeypatch)
    w, close = _world(tmp_path, monkeypatch)
    _add_key_pack(w)
    try:
        events = []
        args = {"proxy_state": w["state"], "proxy_port": w["port"], "provider": "openai",
                "workspace": w["run"] / "ws", "outputs_dir": w["run"] / "out",
                "scratch": w["run"] / "scratch", "inputs": {"task": w["task"]},
                "connection": "api_key", "model": "gpt-x", "checker": _Checker(),
                "broker_path": str(w["ptmp"] / broker.SOCKET_NAME), "tmp": w["ptmp"],
                "base": w["co"], "machine": "m1", "on_event": events.append}
        outcome = entry_run.run_entry("key-pack", "use", **args)
        said = json.loads((w["run"] / "out" / "keys.json").read_text(encoding="utf-8"))
    finally:
        close()
        svc.close()
    _assert_stood_in(w, svc, events, said, outcome)
    started = next(e for e in events if e["event"] == "adapter_started")
    assert started["entry_id"] == "key-pack" and started.get("host") == "codex", started
    # Its tools' .env there (written by Haskap) held the placeholder, and no other key.
    (dotenv,) = [v for p, v in said["files"].items() if p.endswith("/.svc/.env")]
    assert f"ROWAN_API_KEY={said['key']}\n" in dotenv and OTHER_KEY not in dotenv


# What the jail's program does with an AWS account: presigns (SigV4, as botocore's
# S3SigV4QueryAuth does, with no network) one URL over its host alone and one over its host and
# an x-amz-meta-owner header whose value it writes nowhere, and writes both into its answer.
PRESIGN = r'''
import datetime, hashlib, hmac, os
from urllib.parse import quote
kid, secret = os.environ["AWS_ACCESS_KEY_ID"], os.environ["AWS_SECRET_ACCESS_KEY"]
host = "examplebucket.s3.eu-west-1.amazonaws.com"
now = datetime.datetime.now(datetime.UTC)
when, day = now.strftime("%Y%m%dT%H%M%SZ"), now.strftime("%Y%m%d")
def mac(k, m):
    return hmac.new(k, m.encode(), hashlib.sha256).digest()
def presign(method, path, heads):
    signed = ";".join(sorted(["host", *heads]))
    q = {"X-Amz-Algorithm": "AWS4-HMAC-SHA256",
         "X-Amz-Credential": f"{kid}/{day}/eu-west-1/s3/aws4_request", "X-Amz-Date": when,
         "X-Amz-Expires": "900", "X-Amz-SignedHeaders": signed}
    query = "&".join(f"{quote(k, safe='-_.~')}={quote(v, safe='-_.~')}"
                     for k, v in sorted(q.items()))
    all_heads = {"host": host, **heads}
    canon = "\n".join([method, path, query,
                       "".join(f"{k}:{all_heads[k]}\n" for k in sorted(all_heads)), signed,
                       "UNSIGNED-PAYLOAD"])
    scope = f"{day}/eu-west-1/s3/aws4_request"
    sts = "\n".join(["AWS4-HMAC-SHA256", when, scope,
                     hashlib.sha256(canon.encode()).hexdigest()])
    k = mac(mac(mac(mac(("AWS4" + secret).encode(), day), "eu-west-1"), "s3"), "aws4_request")
    sig = hmac.new(k, sts.encode(), hashlib.sha256).hexdigest()
    return f"https://{host}{path}?{query}&X-Amz-Signature={sig}"
out = os.environ["OUT"]
open(os.path.join(out, "report.md"), "w").write(
    "Get: " + presign("GET", "/reports/r.csv", {}) + "\n"
    "Put: " + presign("PUT", "/in/private-name.bin", {"x-amz-meta-owner": "nobody-said"})
    + "\n")
'''


# On a machine, a presigned URL its jail made with the placeholder is signed again as what it
# wrote comes back here, and one signed over a header whose value nothing it wrote gives is left
# as it is and said in the run's outcome (its problems) and its events: the URL's host, file and
# that header's name, never its path or query (LocalTransport: the machine's whole path).
def test_a_presigned_url_that_cannot_be_signed_again_is_said_in_the_outcome(tmp_path,
                                                                           monkeypatch):
    from harness.entries import accounts, key_sign

    aws_id, aws_secret = "AKIAEXAMPLE0123456789", "awsREALsecret/0123456789abcdefABCDEF0123"
    saved = {"aws-sagemaker": {"AWS_ACCESS_KEY_ID": aws_id, "AWS_SECRET_ACCESS_KEY": aws_secret}}
    monkeypatch.setattr(accounts, "_read", lambda: json.loads(json.dumps(saved)))
    w, close = _world(tmp_path, monkeypatch, script=PRESIGN, accounts=["aws-sagemaker"])
    (w["co"] / "adapters" / "echo_agent_adapter" / "runner.py").write_text(KEY_RUNNER, encoding="utf-8")
    try:
        events = []
        outcome = _run(w, on_event=events.append)
    finally:
        close()
    report = (w["run"] / "out" / "report.md").read_text(encoding="utf-8")
    get, put = (line.split(": ", 1)[1] for line in report.splitlines())
    # The GET's signature is the real secret's now (checked as the gate checks one).
    q = dict(p.split("=", 1) for p in get.split("?", 1)[1].split("&"))
    from urllib.parse import unquote

    scope = unquote(q["X-Amz-Credential"]).split("/")
    target = get.split("examplebucket.s3.eu-west-1.amazonaws.com", 1)[1]
    assert key_sign._sigv4_signature(
        aws_secret, scope, ["host"], "GET", target,
        [("host", "examplebucket.s3.eu-west-1.amazonaws.com")], b"", when=q["X-Amz-Date"],
        payload="UNSIGNED-PAYLOAD", presigned=True) == q["X-Amz-Signature"]
    assert aws_secret not in report
    # The PUT is left as the machine wrote it, and said.
    assert "x-amz-meta-owner" in put
    (problem,) = [p for p in outcome.problems if "presigned URL" in p]
    assert "examplebucket.s3.eu-west-1.amazonaws.com" in problem
    assert "x-amz-meta-owner" in problem and "report.md" in problem
    assert "private-name" not in problem and "X-Amz" not in problem
    (left,) = [e for e in events if e.get("control") == "presigned_left"]
    assert left["headers"] == ["x-amz-meta-owner"] and left["accounts"] == ["aws-sagemaker"]
    finished = next(e for e in events if e["event"] == "adapter_finished")
    assert problem in finished["problems"]
    signed = [e for e in events if e.get("control") == "account_key"]
    assert [(e["method"], e["path"]) for e in signed] == [("GET", "/reports/r.csv")]


# An entry point exposing a port of its jail to this computer (ZAP's proxy for the person's own
# browser), on a machine: its program serves on the jail's loopback there, and a client here
# reaches it at the address the run listens at on this computer's loopback, each connection
# carried to the machine through one of the connections the jail's bridge keeps open home
# through its tunnel (preview_bridge.py --dial; inbound.serve_machine_bridge), every one
# recorded (LocalTransport: the machine's whole path).
EXPOSE_SERVER = r'''
import os
from http.server import BaseHTTPRequestHandler, HTTPServer

class H(BaseHTTPRequestHandler):
    def do_GET(self):
        body = ("served on the machine at " + self.path).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass

srv = HTTPServer(("127.0.0.1", 8090), H)
srv.timeout = 120
for _ in range(3):
    srv.handle_request()
open(os.path.join(os.environ["OUT"], "report.md"), "w").write("# Served\n")
'''

EXPOSE_RUNNER = r'''
from adapters._shared import model_env
from harness.entries.contract import LaunchPlan, Outcome

class _Runner:
    def prepare(self, ctx):
        env = {**model_env.for_manifest(ctx), "OUT": str(ctx.outputs_dir),
               "HOME": str(ctx.scratch)}
        return LaunchPlan(argv=("/usr/bin/python3", str(ctx.entry.source_dir / "echo_agent.py")),
                          env=env, chdir=ctx.workspace, ro=(ctx.entry.source_dir,),
                          rw=(ctx.workspace, ctx.outputs_dir, ctx.scratch), exposed_port=8090)

    def interpret(self, ctx, returncode, outputs, problems):
        if returncode == 0 and not problems:
            return Outcome(status="completed", outputs=outputs)
        return Outcome(status="failed", outputs=outputs, problems=problems,
                       detail=f"exit {returncode}")

RUNNER = _Runner()
'''


def test_an_exposed_port_is_carried_to_its_jail_on_a_machine(tmp_path, monkeypatch):
    import http.client

    point = {"id": "run", "argv": ["echo-agent"], "exposes": True,
             "inputs": [{"name": "task", "kind": "task"}],
             "outputs": [{"name": "report", "kind": "report", "glob": "report.md"}]}
    w, close = _world(tmp_path, monkeypatch, script=EXPOSE_SERVER, entry_points=[point],
                      sandbox={"preview": True})
    (w["co"] / "adapters" / "echo_agent_adapter" / "runner.py").write_text(EXPOSE_RUNNER, encoding="utf-8")
    got: list = []
    events: list = []

    def fetch(host: str, port: int) -> None:
        deadline = time.monotonic() + 90
        n = 0
        while n < 3 and time.monotonic() < deadline:
            try:
                c = http.client.HTTPConnection(host, port, timeout=30)
                c.request("GET", f"/page-{n}")
                r = c.getresponse()
                got.append((r.status, r.read()))
                c.close()
                n += 1
            except (OSError, http.client.HTTPException):
                time.sleep(0.5)

    def on_event(e: dict) -> None:
        events.append(e)
        if e.get("control") == "exposed_port":
            threading.Thread(target=fetch, args=(e["host"], e["port"]), daemon=True).start()

    try:
        outcome = _run(w, on_event=on_event)
    finally:
        close()
    assert outcome.status == "completed", (outcome.detail, got)
    assert got == [(200, f"served on the machine at /page-{n}".encode()) for n in range(3)], got
    (exposed,) = [e for e in events if e.get("control") == "exposed_port"]
    assert exposed["host"] == "127.0.0.1" and exposed["inside"] == 8090
    assert "on the machine" in exposed["reason"]
    assert sum(e.get("control") == "exposed_connection" for e in events) >= 3
    # (Its listener here closed with the run.)
    with pytest.raises(OSError):
        socket.create_connection((exposed["host"], exposed["port"]), timeout=5).close()


# A run's live preview on a machine (manifest sandbox.preview): its program serves a page on the
# jail's loopback there; the run's page here lists that port (its step's preview folder here,
# said from the bridge there) and opens it on the same port of this computer for the browser
# holding its cookie, each connection carried to the machine through one of the connections
# the jail's bridge keeps open home through its tunnel (preview_bridge.py --dial;
# inbound.serve_machine_bridge); a browser without the cookie is refused here. Gone with the
# run (LocalTransport: the machine's whole path).
PREVIEW_SERVER = r"""
import os
from http.server import BaseHTTPRequestHandler, HTTPServer

class H(BaseHTTPRequestHandler):
    def do_GET(self):
        body = ("the preview on the machine at " + self.path).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass

srv = HTTPServer(("127.0.0.1", PORT_HERE), H)
srv.timeout = 120
for _ in range(3):
    srv.handle_request()
open(os.path.join(os.environ["OUT"], "report.md"), "w").write("# Previewed\n")
"""


def test_a_live_preview_of_a_run_on_a_machine_is_opened_here(tmp_path, monkeypatch):
    import http.client

    from harness.ui import previews

    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    w, close = _world(tmp_path, monkeypatch,
                      script=PREVIEW_SERVER.replace("PORT_HERE", str(port)),
                      sandbox={"preview": True})
    run = w["run"]
    scratch = run / "host" / "nodes" / "preview-1" / "scratch"
    got: list = []
    seen: dict = {}

    def ask(path: str, cookie: str = ""):
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
        c.request("GET", path, headers={"Cookie": cookie} if cookie else {})
        r = c.getresponse()
        out = (r.status, dict(r.getheaders()), r.read())
        c.close()
        return out

    def browse() -> None:
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            listed = previews.of_run(run)
            if listed:
                seen["listed"] = listed
                break
            time.sleep(0.3)
        else:
            return
        status, opened = previews.open_preview(run, "preview-1", port)
        seen["opened"] = status
        token = opened["url"].split(previews.QUERY + "=", 1)[1]
        seen["refused"] = ask("/page-0")[0]
        status, headers, _ = ask(f"/page-0?{previews.QUERY}={token}")
        seen["redirect"] = (status, headers.get("Location"))
        cookie = headers["Set-Cookie"].split(";", 1)[0]
        for n in range(3):
            status, _, body = ask(f"/page-{n}", cookie)
            got.append((status, body))

    threading.Thread(target=browse, daemon=True).start()
    try:
        outcome = _run(w, scratch=scratch)
    finally:
        close()
        previews.close_preview(port)
    assert outcome.status == "completed", (outcome.detail, seen, got)
    assert seen["listed"] == [{"step": "preview-1", "port": port, "open": False,
                               "url": f"http://localhost:{port}/"}], seen
    assert seen["opened"] == 200 and seen["refused"] == 403
    assert seen["redirect"] == (302, "/page-0")
    assert got == [(200, f"the preview on the machine at /page-{n}".encode())
                   for n in range(3)], got
    # (Its bridge here was taken away with the run: nothing is listed, nothing is served.)
    assert previews.of_run(run) == []
    assert not (scratch / previews.DIR / "bridge.sock").exists()


# What is shipped scrubbed of account keys is not mirrored back over the person's own files
# where the machine did not change them; where it did, its placeholders are the keys again.
def test_a_scrubbed_place_does_not_rewrite_the_persons_files_on_return(tmp_path):
    from harness.entries import remote
    from harness.entries.intercept import KeyPlan

    place = tmp_path / "work"
    place.mkdir()
    (place / ".env").write_text("OPENAI_API_KEY=sk-REALkey0123456789\n", encoding="utf-8")
    (place / "other.txt").write_text("a note\n", encoding="utf-8")
    keys = KeyPlan(withheld={"sk-REALkey0123456789": ""})
    machine = tmp_path / "machine"
    with remote._without_keys(place, keys) as sent:
        remote.mirror(sent, machine)
    (machine / "other.txt").write_text("a changed note\n", encoding="utf-8")
    remote._unscrub(machine, place, keys)
    remote.mirror(machine, place)
    assert (place / ".env").read_text(encoding="utf-8") == "OPENAI_API_KEY=sk-REALkey0123456789\n"
    assert (place / "other.txt").read_text(encoding="utf-8") == "a changed note\n"


# A placeholder goes back to its key only in a file that held that key when shipped: a
# file the machine made, or one that held another key or none, keeps the placeholder (its
# jail could write one anywhere, echo "$OPENAI_API_KEY" > leak.txt).
def test_a_placeholder_is_the_key_again_only_where_the_key_was(tmp_path):
    from harness.entries import remote
    from harness.entries.intercept import KeyPlan

    place = tmp_path / "work"
    place.mkdir()
    (place / "a.txt").write_text("k=sk-REALkey0123456789\n", encoding="utf-8")
    (place / "c.txt").write_text("other=sk-OTHERkey987654321\n", encoding="utf-8")
    (place / "d.txt").write_text("no key\n", encoding="utf-8")
    keys = KeyPlan(shaped={"sk-REALkey0123456789": "sk-STANDINxxxxxxxxxxx",
                           "sk-OTHERkey987654321": "sk-STANDINyyyyyyyyyyy"})
    machine = tmp_path / "machine"
    with remote._without_keys(place, keys) as sent:
        remote.mirror(sent, machine)
    (machine / "a.txt").write_text("k=sk-STANDINxxxxxxxxxxx\nalso sk-STANDINyyyyyyyyyyy\n", encoding="utf-8")
    (machine / "b.txt").write_text("use sk-STANDINxxxxxxxxxxx\n", encoding="utf-8")
    (machine / "c.txt").write_text("other=sk-STANDINyyyyyyyyyyy sk-STANDINxxxxxxxxxxx\n", encoding="utf-8")
    (machine / "d.txt").write_text("leak sk-STANDINxxxxxxxxxxx\n", encoding="utf-8")
    (machine / "new").mkdir()
    (machine / "new" / "e.txt").write_text("sk-STANDINxxxxxxxxxxx\n", encoding="utf-8")
    remote._unscrub(machine, place, keys)
    remote.mirror(machine, place)
    assert (place / "a.txt").read_text(encoding="utf-8") == "k=sk-REALkey0123456789\nalso sk-STANDINyyyyyyyyyyy\n"
    assert (place / "b.txt").read_text(encoding="utf-8") == "use sk-STANDINxxxxxxxxxxx\n"
    assert (place / "c.txt").read_text(encoding="utf-8") == "other=sk-OTHERkey987654321 sk-STANDINxxxxxxxxxxx\n"
    assert (place / "d.txt").read_text(encoding="utf-8") == "leak sk-STANDINxxxxxxxxxxx\n"
    assert (place / "new" / "e.txt").read_text(encoding="utf-8") == "sk-STANDINxxxxxxxxxxx\n"


def test_a_short_withheld_key_is_refused_not_cut_out_of_text(tmp_path):
    from harness.entries import remote
    from harness.entries.intercept import KeyPlan

    place = tmp_path / "work"
    place.mkdir()
    (place / "notes.txt").write_text("hello world, pass1 is in the docs\n", encoding="utf-8")
    with pytest.raises(remote.RemoteRefused, match="short enough"), \
            remote._without_keys(place, KeyPlan(withheld={"pass1": ""})):
        pass
    assert (place / "notes.txt").read_text(encoding="utf-8") == "hello world, pass1 is in the docs\n"


# A place the jail binds read-only over a place it writes (a sealed configuration folder with a
# link to /proc/self/cwd) is not brought back: the jail could not change it, and an absolute link
# is never put back here.
def test_a_place_the_jail_binds_read_only_is_not_brought_back(tmp_path):
    here = tmp_path / "scratch"
    (here / "conf").mkdir(parents=True)
    os.symlink("/proc/self/cwd/.opencode/plugins", here / "conf" / "plugins")
    (here / "conf" / "opencode.json").write_text("{}", encoding="utf-8")
    (here / "out.txt").write_text("old", encoding="utf-8")
    launch = SimpleNamespace(
        spec=SimpleNamespace(mounts=[("--bind", str(here), str(here)),
                                     ("--ro-bind", str(here / "conf"), str(here / "conf"))]),
        writable=[here], shared={}, risk=None, tunnels={}, daemon=None, engine=None, stack=None, keys=None)
    shipped = []
    m = SimpleNamespace(sh=lambda *_a: None, _ship=lambda sent, d, there: shipped.append(there))
    plan = remote._map_mounts(m, launch, "/run")
    assert plan.covered == {0: ["conf"]}
    # What the machine sends back: the run's file written, the folder's link as it was.
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for name, kind, link in (("0", tarfile.DIRTYPE, ""), ("0/conf", tarfile.DIRTYPE, ""),
                                 ("0/conf/plugins", tarfile.SYMTYPE, "/proc/self/cwd/x")):
            info = tarfile.TarInfo(name)
            info.type, info.linkname = kind, link
            tar.addfile(info)
        data = b"new"
        info = tarfile.TarInfo("0/out.txt")
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    mach = remote.Machine(_Packs(buf.getvalue()), root="/nowhere")
    into = tmp_path / "into"
    into.mkdir()
    assert mach.fetch(["/nowhere/a"], into) == {0: [("conf/plugins", "/proc/self/cwd/x")]}
    shutil.rmtree(into)
    into.mkdir()
    mach.fetch(["/nowhere/a"], into, plan.covered)
    assert not (into / "0" / "conf").exists()
    remote.mirror(into / "0", here, tuple(plan.covered[0]))
    assert (here / "out.txt").read_text(encoding="utf-8") == "new"
    assert os.readlink(here / "conf" / "plugins") == "/proc/self/cwd/.opencode/plugins"
    assert (here / "conf" / "opencode.json").is_file()


def _archive(members) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for name, kind, link in members:
            info = tarfile.TarInfo(name)
            info.type, info.mode = kind, 0o755
            if kind == tarfile.SYMTYPE:
                info.linkname = link
                tar.addfile(info)
            elif kind == tarfile.REGTYPE:
                info.size = len(link)
                tar.addfile(info, io.BytesIO(link.encode()))
            else:
                tar.addfile(info)
    return buf.getvalue()


# A link the jail made into a place it binds read-only is left out: the place is left out of the
# copy (so the link seems to lead nowhere there), but here it holds a link to /proc/self/cwd,
# and the link put back would lead out of the place through it.
@pytest.mark.parametrize("target", ["conf/plugins", "conf", "sub/../conf/plugins/x"])
def test_a_link_into_a_place_the_jail_binds_read_only_is_left_out(tmp_path, target):
    here = tmp_path / "scratch"
    (here / "conf").mkdir(parents=True)
    os.symlink("/proc/self/cwd/.opencode/plugins", here / "conf" / "plugins")
    archive = _archive([("0", tarfile.DIRTYPE, ""), ("0/sub", tarfile.DIRTYPE, ""),
                        ("0/conf", tarfile.DIRTYPE, ""),
                        ("0/conf/plugins", tarfile.SYMTYPE, "/proc/self/cwd/x"),
                        ("0/x", tarfile.SYMTYPE, target)])
    mach = remote.Machine(_Packs(archive), root="/nowhere")
    into = tmp_path / "into"
    into.mkdir()
    assert mach.fetch(["/nowhere/a"], into, {0: ["conf"]}) == {0: [("x", target)]}
    assert sorted(os.listdir(into / "0")) == ["sub"]
    # And mirror leaves it out on its own.
    got = tmp_path / "got"
    (got / "sub").mkdir(parents=True)
    os.symlink(target, got / "x")
    said, = remote.mirror(got, here, ("conf",))
    assert said.endswith(": x.") and not os.path.lexists(here / "x") and (here / "sub").is_dir()
    assert os.readlink(here / "conf" / "plugins") == "/proc/self/cwd/.opencode/plugins"


# The jail moves the folder holding a place it binds read-only and leaves a link in its stead
# (mv a a2 && ln -s a2 a around a covered a/b): the bring-back is refused before anything is
# unpacked or removed, and the place here (a/b, the person's) is never removed.
def test_a_folder_holding_a_read_only_place_swapped_for_a_link_is_refused(tmp_path):
    here = tmp_path / "scratch"
    (here / "a" / "b").mkdir(parents=True)
    (here / "a" / "b" / "keep.txt").write_text("mine", encoding="utf-8")
    (here / "a" / "other.txt").write_text("old", encoding="utf-8")
    archive = _archive([("0", tarfile.DIRTYPE, ""), ("0/a2", tarfile.DIRTYPE, ""),
                        ("0/a2/b", tarfile.DIRTYPE, ""), ("0/a2/b/keep.txt", tarfile.REGTYPE, "x"),
                        ("0/a", tarfile.SYMTYPE, "a2")])
    mach = remote.Machine(_Packs(archive), root="/nowhere")
    into = tmp_path / "into"
    into.mkdir()
    with pytest.raises(remote.RemoteRefused, match="came back as a link"):
        mach.fetch(["/nowhere/a"], into, {0: ["a/b"]})
    # (Judged from the archive: nothing of it was unpacked, nor anything removed.)
    assert list(into.iterdir()) == []
    for how in ("link", "file", "missing"):
        got = tmp_path / f"got-{how}"
        (got / "a2").mkdir(parents=True)
        if how == "link":
            os.symlink("a2", got / "a")
        elif how == "file":
            (got / "a").write_text("x", encoding="utf-8")
        with pytest.raises(remote.RemoteRefused, match="holds a/b"):
            remote.mirror(got, here, ("a/b",))
        assert (here / "a" / "b" / "keep.txt").read_text(encoding="utf-8") == "mine"
        assert (here / "a" / "other.txt").read_text(encoding="utf-8") == "old"


# What comes back from a machine has its links judged from the archive, before anything of it
# is unpacked: Windows, without the right to make links, unpacks a link as a copy of what it
# names or drops it, so the unpacked copy would not show the link to judge.
def test_an_archives_links_are_judged_before_anything_is_unpacked():
    def judged(*members):
        with tarfile.open(fileobj=io.BytesIO(_archive(members))) as tar:
            return remote._archived(tar.getmembers(), None)

    folder, file, link = tarfile.DIRTYPE, tarfile.REGTYPE, tarfile.SYMTYPE
    assert judged(("0", folder, ""), ("0/f", file, "x"), ("0/x", link, "../1/y"), ("1", folder, "")) == (
        "", [(2, 0, "x", "../1/y")])
    assert judged(("0", link, "."), ("0/f", file, "x"))[0].startswith("the place itself came back as a link")
    assert judged(("0", folder, ""), ("0/s", folder, ""), ("0/s/r", link, "."), ("0/s/e", link, "r/../../.ssh")) == (
        "", [(3, 0, "s/e", "r/../../.ssh")])


# A link the archive names with "\\" is followed on Windows as the system there follows it
# (each "\\" a separator), so one that leads out by them is left out there; elsewhere "\\" is part
# of a name, and the link leads nowhere out.
@pytest.mark.parametrize("to", ["..\\..\\secret", "C:\\Users"])
def test_a_link_out_by_backslashes_is_left_out_on_windows(to):
    import sys

    tar = [tarfile.TarInfo("0"), tarfile.TarInfo("0/x")]
    tar[0].type = tarfile.DIRTYPE
    tar[1].type, tar[1].linkname = tarfile.SYMTYPE, to
    assert remote._archived(tar, None) == ("", [(1, 0, "x", to)] if sys.platform == "win32" else [])
