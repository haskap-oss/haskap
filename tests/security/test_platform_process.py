# tests/security/test_platform_process.py
# Purpose: Checks platform and process safety as invariants: git versions,
#   commands a working copy names, and process lifetimes.
# Used by: pytest (scripts/run_tests.py collects it).
#
# 1. Git too old for a protection is never run. Every protection Haskap's git
#    relies on (host_git.MECHANISMS) has a first git release; a git that
#    reports an older version, or no version, is refused by host_git itself,
#    by confined git, and by a run's start check (confine_check.probe), saying
#    which protection it lacks. Nothing but `git --version` is run. A stand-in
#    git reports each version.
# 2. Nothing a repository says runs a command in any read Haskap makes of an
#    agent's working copy: the whole battery of command-naming config, hooks,
#    attributes and a promisor's lazy fetch, through every kind of read Haskap
#    does there. A plain git runs them (control).
# 3. Nothing outlives the execution that started it: for every kind of process
#    Haskap starts, a real tree (a setsid daemon, a nohup job ignoring TERM and
#    hang-up, and inside a run a confined command with its own) is gone once
#    its authorized parent is killed outright (or, for a run, stopped). A
#    provider runtime outlives the thread that started it, but not its parent.

from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

from harness.runtime import confine, confine_check, host_git, sandbox
from tests.support import testroot

ROOT = Path(__file__).resolve().parents[2]
needs_landlock = pytest.mark.skipif(confine.abi() < 6, reason="Landlock ABI below 6 here")
CAN_SANDBOX, WHY_NOT = sandbox.available()
needs_sandbox = pytest.mark.skipif(not CAN_SANDBOX, reason=f"no sandbox here: {WHY_NOT}")
_CLEAN = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}


# Runs /usr/bin/git in `repo` with no global or system config (and extra
# environment `env`); returns the CompletedProcess without checking it.
def _git(repo: Path, *args: str, **env: str) -> subprocess.CompletedProcess:
    return subprocess.run(["/usr/bin/git", "-C", str(repo), *args], capture_output=True,
                          text=True, check=False, env={**os.environ, **_CLEAN, **env})


# Creates a git repository at `path` with two commits of f.txt and returns it.
def _repo(path: Path) -> Path:
    path.mkdir(parents=True)
    for args in (("init", "-q"), ("config", "user.email", "t@t"), ("config", "user.name", "t")):
        _git(path, *args)
    for n in (1, 2):
        (path / "f.txt").write_text(f"version {n}\n")
        _git(path, "add", "f.txt")
        _git(path, "commit", "-qm", f"c{n}")
    return path


# ------------------------------------------------------------- 1. git version

# Writes a stand-in `git` that answers --version with `says` and logs any other
# invocation before running the real git; returns its folder and log path.
def _stand_in_git(tmp_path: Path, says: str) -> tuple[Path, Path]:
    bin_dir, log = tmp_path / "bin", tmp_path / "git-ran.log"
    bin_dir.mkdir()
    git = bin_dir / "git"
    git.write_text(f'#!/bin/sh\nif [ "$1" = "--version" ]; then echo "{says}"; exit 0; fi\n'
                   f'echo "$@" >> {log}\nexec /usr/bin/git "$@"\n')
    git.chmod(0o755)
    return bin_dir, log


# Boundary: git versions. For each version below a protection's first release,
# host_git, confined git and the run's start check refuse it, naming the
# version, the missing protection and the minimum, and the stand-in git is
# never run beyond --version.
@pytest.mark.parametrize("version, lacks", [
    ("2.8.6", "core.hooksPath"),
    ("2.31.8", "GIT_CONFIG_GLOBAL"),
    ("2.35.1", "core.fsmonitor=false"),
    ("2.39.4", "GIT_NO_LAZY_FETCH"),
    ("2.44.1", "GIT_NO_LAZY_FETCH"),
    ("2.45.0", "CVE-2024-32004"),
])
def test_a_git_older_than_any_protection_needs_is_never_run(tmp_path, monkeypatch,
                                                            version, lacks):
    repo = _repo(tmp_path / "copy")
    bin_dir, log = _stand_in_git(tmp_path, f"git version {version}")
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    need = ".".join(map(str, host_git.MIN_VERSION))
    with pytest.raises(host_git.GitUnsafe) as plain:
        host_git.run(repo, "rev-parse", "HEAD")
    with pytest.raises(confine_check.ConfinementRefused) as confined:
        host_git.run_confined(repo, "status", writable=[repo])
    summary, refused = confine_check.probe()
    for said in (str(plain.value), str(confined.value), "; ".join(refused)):
        assert f"git {version}" in said and lacks in said and need in said, said
    assert summary == "", "a run would have started with that git"
    assert not log.exists(), f"git ran: {log.read_text()}"


# A git whose --version does not say a git version is refused ("did not say
# which version") and never run.
def test_a_git_that_does_not_say_its_version_is_never_run(tmp_path, monkeypatch):
    repo = _repo(tmp_path / "copy")
    bin_dir, log = _stand_in_git(tmp_path, "hub version 2.14.2")
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    with pytest.raises(host_git.GitUnsafe, match="did not say which version"):
        host_git.out(repo, "rev-parse", "HEAD")
    assert confine_check.git_problems() and not log.exists()


# A git at or above the minimum version runs and reports no problems.
@pytest.mark.parametrize("version", ["2.45.1", "2.53.0", "3.0"])
def test_a_git_with_every_protection_runs(tmp_path, monkeypatch, version):
    repo = _repo(tmp_path / "copy")
    bin_dir, log = _stand_in_git(tmp_path, f"git version {version}")
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    assert host_git.run(repo, "rev-parse", "HEAD").returncode == 0
    assert confine_check.git_problems() == []
    assert "rev-parse HEAD" in log.read_text()


# ---------------------------------------- 2. nothing a working copy says runs

_COMMAND_KEYS = ("filter.p.clean", "filter.p.smudge", "filter.p.process", "core.fsmonitor",
                 "core.alternateRefsCommand", "core.pager", "core.editor", "core.askPass",
                 "gpg.program", "diff.p.command", "diff.p.textconv", "merge.p.driver",
                 "core.sshCommand", "credential.helper", "core.gitProxy")
_MISSING = "1" * 40


# Creates an agent's working copy naming a command every way git takes one:
# command config keys, attributes, a hooks path and a promisor remote whose
# lazy fetch runs a command; returns the copy and the folder of markers.
def _poisoned(tmp_path: Path) -> tuple[Path, Path]:
    repo, marks = _repo(tmp_path / "copy"), tmp_path / "marks"
    marks.mkdir()
    for key in _COMMAND_KEYS:
        _git(repo, "config", key, f"touch {marks / key}; false")
    (repo / ".gitattributes").write_text("* filter=p diff=p merge=p\n")
    hooks = repo / ".git" / "planted-hooks"
    hooks.mkdir()
    for h in ("post-checkout", "reference-transaction", "post-index-change", "pre-auto-gc"):
        (hooks / h).write_text(f"#!/bin/sh\ntouch {marks / h}\n")
        (hooks / h).chmod(0o755)
    _git(repo, "config", "core.hooksPath", str(hooks))
    # A partial clone whose promisor fetches a missing object with a command.
    other = _repo(tmp_path / "other")
    for k, v in (("core.repositoryformatversion", "1"), ("extensions.partialClone", "ev"),
                 ("remote.ev.promisor", "true"), ("remote.ev.url", str(other)),
                 ("remote.ev.uploadpack", f"touch {marks / 'lazy-fetch'}; git-upload-pack")):
        _git(repo, "config", k, v)
    return repo, marks


# The reads Haskap makes of a working copy with ``host_git.run`` (engine,
# calls, sdk_stages, execution_evidence, efficacy, tree_binding, git_ops).
_READS = (
    ("rev-parse", "HEAD"), ("rev-parse", "--git-dir"),
    ("rev-parse", "--verify", "-q", f"{_MISSING}^{{commit}}"),
    ("cat-file", "-e", _MISSING), ("cat-file", "-e", "HEAD^{commit}"),
    ("cat-file", "blob", "HEAD:f.txt"), ("show", "HEAD:f.txt"),
    ("diff", *host_git.DIFF_FLAGS, "HEAD~1", "HEAD"),
    ("diff", *host_git.DIFF_FLAGS, "--name-only", "HEAD~1", "HEAD"),
    ("diff", "--raw", "-z", "--no-renames", "--no-abbrev", "HEAD~1", "HEAD", "--"),
    ("ls-tree", "-r", "HEAD"), ("merge-base", "--is-ancestor", "HEAD~1", "HEAD"),
    ("symbolic-ref", "--short", "HEAD"), ("check-ignore", "-q", "--", "f.txt"),
)


# Boundary: reads of an agent's working copy. Every read Haskap makes with
# host_git.run, and confined git's object check, must run nothing the poisoned
# copy names (no marker written); control: the same reads with a plain git do
# run them.
def test_no_read_of_an_agents_working_copy_runs_anything_it_names(tmp_path):
    repo, marks = _poisoned(tmp_path)
    for args in _READS:
        host_git.run(repo, *args)
    assert sorted(p.name for p in marks.iterdir()) == []
    # Confined git, which may run the copy's filters with the agent's
    # authority, fetches nothing lazily either.
    if confine.abi() >= 6:
        host_git.run_confined(repo, "cat-file", "-e", _MISSING, writable=[repo, marks])
        assert not (marks / "lazy-fetch").exists()
    # Control: the same reads with a plain git run what the copy names.
    for args in _READS:
        _git(repo, *[a for a in args if a not in ("--no-ext-diff", "--no-textconv")])
    ran = {p.name for p in marks.iterdir()}
    assert {"lazy-fetch", "core.fsmonitor", "filter.p.process"} <= ran, ran


# ---------------------------------------- 3. nothing outlives its parent

# The tree every kind starts: this process, a setsid daemon its starter
# leaves (another session, an orphan), a nohup job ignoring TERM and
# hang-up, and optionally a confined command (argv after the tag) with the
# same of its own. Every one of them carries the marker in its argv.
_TREE = r'''
import os, subprocess, sys, time
marker, d, tag, nest = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4:]
leaf = ("import signal, sys, time\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        "signal.signal(signal.SIGHUP, signal.SIG_IGN)\n"
        "open(sys.argv[2], 'w').write('x')\n"
        "time.sleep(600)\n")
quiet = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
subprocess.Popen([sys.executable, "-c",
                  "import subprocess, sys; subprocess.Popen(sys.argv[1:], start_new_session=True,"
                  " stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)",
                  sys.executable, "-c", leaf, marker, os.path.join(d, tag + "setsid")],
                 **quiet).wait()
subprocess.Popen(["nohup", sys.executable, "-c", leaf, marker, os.path.join(d, tag + "nohup")],
                 **quiet)
if nest:
    subprocess.Popen(nest, **quiet)
open(os.path.join(d, tag + "ready"), "w").write("x")
time.sleep(600)
'''

_HEAD = f"""
import os, subprocess, sys, threading, time
from pathlib import Path
sys.path.insert(0, {str(ROOT)!r})
MARKER, D, TREE = sys.argv[1], Path(sys.argv[2]), sys.argv[3]
"""

# Each kind's authorized parent: what it starts, as Haskap starts it.
_RUN = f"""
from harness.runtime import confine, sandbox
b = sandbox.Binds()
b.add_rw(D)
b.add_ro(Path({str(ROOT)!r}))
sandbox.add_interpreter(b)
# Inside: a confined command too (a check, a terminal, a documentation example).
nest = confine.command([sys.executable, TREE, MARKER, str(D), "c-"], [str(D)])
sys.exit(sandbox.run_supervised([sys.executable, TREE, MARKER, str(D), "", *nest], b, cwd=D))
"""
_HOSTS = {
    # A run: its supervisor, killed outright or stopped (SIGTERM, as Stop).
    "run-killed": _RUN,
    "run-stopped": _RUN,
    # A Task Planner turn: the UI's request thread starts it and waits.
    "planner-turn": """
from harness.ui import server
def turn():
    subprocess.Popen(server._dies_with_this_thread(
        [sys.executable, str(D / "run_host.py"), MARKER, str(D), TREE])).wait()
threading.Thread(target=turn, daemon=True).start()
time.sleep(600)
""",
    # A check the UI runs itself (an attachment's reader), outside any run.
    "check": """
from harness.runtime import untrusted
untrusted.run([sys.executable, TREE, MARKER, str(D), ""], kind=untrusted.ATTACHMENTS, cwd=D)
""",
    # Confined git whose filter (the copy's) starts processes.
    "git-filter": """
from harness.runtime import host_git
host_git.run_confined(D, "add", "f.txt", writable=[D])
""",
    # A provider runtime's sandbox, started from a thread that then ends.
    "provider-runtime": """
from harness.subscription import codex_runtime, launcher
home = D / "home"
argv = codex_runtime.jail_argv(["/usr/bin/python3", "-I", str(home / "tree.py"), MARKER,
                                str(home), ""], home=home, workdir=home, binary_dir=D / "bin")
def turn():
    # A broker turn's thread: it starts the runtime, works a while, ends.
    launcher.spawn(argv, base_env=None, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL)
    time.sleep(2)
t = threading.Thread(target=turn)
t.start()
t.join()
(D / "thread-ended").write_text("x")
time.sleep(600)
""",
    # The browser checks' sandbox, from the session's own thread.
    "browser": """
from harness.specialists import browser
copy, art = D / "copy", D / "art"
argv = browser.worker_argv([sys.executable, str(copy / "tree.py"), MARKER, str(art), ""],
                           browser.worker_binds(copy, art), copy)
threading.Thread(target=lambda: subprocess.Popen(argv, stdin=subprocess.DEVNULL).wait(),
                 daemon=True).start()
time.sleep(600)
""",
}
_WHERE = {"provider-runtime": "home", "browser": "art"}
_NESTED = ("run-killed", "run-stopped", "planner-turn")


# Returns the pids, other than this process, whose command line holds `marker`.
def _holders(marker: str) -> list[int]:
    out = []
    for p in os.listdir("/proc"):
        if p.isdigit() and int(p) != os.getpid():
            with contextlib.suppress(OSError), open(f"/proc/{p}/cmdline", "rb") as f:
                if marker.encode() in f.read():
                    out.append(int(p))
    return out


# Polls `check` every 0.1 s for up to `seconds`; returns its last answer.
def _until(check, seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(0.1)
    return check()


# Writes the process tree program, the run host and the host program for
# `kind` (plus a git repository with a filter for "git-filter"); returns the
# folder and the host script.
def _world(tmp_path: Path, kind: str, marker: str) -> tuple[Path, Path]:
    d = tmp_path / "d"
    d.mkdir()
    tree = d / "tree.py"
    tree.write_text(_TREE)
    (d / "run_host.py").write_text(_HEAD + _RUN)
    if kind == "git-filter":
        for args in (("init", "-q"), ("config", "filter.p.clean",
                                      f"{sys.executable} {tree} {marker} {d} ''"),
                     ("config", "filter.p.required", "false")):
            _git(d, *args)
        (d / ".gitattributes").write_text("f.txt filter=p\n")
        (d / "f.txt").write_text("x\n")
    for sub in ("home", "bin", "copy", "art"):
        (d / sub).mkdir()
    for sub in ("home", "copy"):
        (d / sub / "tree.py").write_text(_TREE)
    host = tmp_path / "host.py"
    host.write_text(_HEAD + textwrap.dedent(_HOSTS[kind]))
    return d, host


# Boundary: process lifetimes. For each kind of process Haskap starts (a run
# killed or stopped, a Task Planner turn, a UI check, a confined git filter, a
# provider runtime, the browser sandbox), the full tree starts, the provider
# runtime survives the thread that started it, and after the authorized parent
# is killed (or a run stopped with SIGTERM) no process carrying the marker is
# left.
@needs_sandbox
@needs_landlock
@pytest.mark.parametrize("kind", list(_HOSTS))
def test_nothing_a_process_starts_outlives_the_execution_that_started_it(tmp_path, kind):
    marker = f"haskap-lifetime-{os.getpid()}-{kind}-{time.monotonic_ns()}"
    d, host = _world(tmp_path, kind, marker)
    where = d / _WHERE.get(kind, "")
    expected = ["ready", "setsid", "nohup"] + (["c-ready", "c-setsid", "c-nohup"]
                                               if kind in _NESTED else [])
    # The tree's processes also carry the marker in their environment: the cleanup below stops
    # only a process that carries it there and started after the host (its command line naming
    # the marker is never the reason).
    proc = subprocess.Popen([sys.executable, str(host), marker, str(d), str(d / "tree.py")],
                            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                            env={**os.environ, "HASKAP_TEST_LIFETIME": marker})
    born = testroot.identity(proc.pid)["start"]
    try:
        started = _until(lambda: all((where / f).exists() for f in expected)
                         or proc.poll() is not None, 90)
        assert started and proc.poll() is None, (
            f"{kind} never started its tree: {[f for f in expected if not (where / f).exists()]}"
            f" {(proc.stderr.read() if proc.poll() is not None else b'')[-2000:]!r}")
        if kind == "provider-runtime":
            # The thread that started the runtime has ended and the runtime is still
            # there (bwrap --die-with-parent would fire with that thread unless the
            # launcher's thread started it).
            assert _until(lambda: (d / "thread-ended").exists(), 10)
            before = len(_holders(marker))
            time.sleep(1.5)
            assert len(_holders(marker)) == before, "the runtime ended with its thread"
        assert len(_holders(marker)) >= len(expected)
        proc.send_signal(signal.SIGTERM if kind == "run-stopped" else signal.SIGKILL)
        if kind == "run-stopped":
            proc.wait(30)
        gone = _until(lambda: not _holders(marker), 20)
        assert gone, f"{kind}: still running after its parent ended: " + "; ".join(
            Path(f"/proc/{p}/cmdline").read_bytes().replace(b"\0", b" ").decode()[:160]
            for p in _holders(marker) if Path(f"/proc/{p}").exists())
    finally:
        if proc.returncode is None:
            proc.kill()
        for pid in _holders(marker):
            st = testroot._stat(pid)
            if st is not None and st["start"] >= born:
                testroot.signal_verified(pid, st["start"], signal.SIGKILL,
                                         marks=[f"HASKAP_TEST_LIFETIME={marker}".encode()])
        with contextlib.suppress(Exception):
            proc.wait(5)
