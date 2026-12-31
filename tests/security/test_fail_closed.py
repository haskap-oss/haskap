# tests/security/test_fail_closed.py
# Purpose: Checks that whatever an agent controls starts confined, or is
#   refused with why.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Each failure is injected the way it would happen (a kernel without enough
# Landlock, a confinement call that did nothing, no socket filter, no seccomp
# user notification, the connection supervisor dying, bubblewrap missing, a
# sandbox that is not one), and each test shows the refusal and that the
# command did not run, beside a control where it does.

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from harness.runtime import confine, confine_check, host_view, sandbox
from harness.runtime.confine_check import ConfinementRefused

ROOT = Path(__file__).resolve().parents[2]
CONFINE_DIR = str(Path(confine.CONFINE_PY).parent)
needs_landlock = pytest.mark.skipif(confine.abi() < 6, reason="Landlock ABI below 6 here")
# Linux's jail itself (bubblewrap, its namespaces, the host's view, seccomp's socket filter):
# Windows keeps the same things out with an AppContainer and job instead, whose readiness
# controls tests/platform/windows/test_windows_sandbox.py checks.
_LINUX_JAIL = pytest.mark.skipif(sys.platform == "win32", reason="Linux's bubblewrap jail; "
                                 "Windows' AppContainer is checked by its own tests")


# ------------------------------------------------------------------ confine.py's own check

# confine.py's main with one failure injected before it runs.
WRAP = r"""
import os, sys
sys.path.insert(0, sys.argv[1])
import confine
inject = sys.argv[2]
if inject == "abi0":
    confine.abi = lambda: 0
elif inject == "abi5":
    confine.abi = lambda: 5
elif inject == "restrict-did-nothing":
    confine.restrict = lambda *a, **k: None
elif inject == "no-socket-filter":
    confine._no_sockets = lambda: None
elif inject in ("no-notify", "supervisor-crash"):
    load = confine._net_module
    def patched():
        m = load()
        if inject == "no-notify":
            def install(open_=False):
                raise m.Unavailable("seccomp listener: Operation not supported")
            m.install = install
        else:
            def supervise(listener, child, policy, **_kw):
                os._exit(3)
            m.supervise = supervise
        return m
    confine._net_module = patched
raise SystemExit(confine.main(sys.argv[3:]))
"""


# Runs confine.py's main through WRAP with `inject` applied, writable `work`
# folder and `flags`, on a shell command that creates a marker; returns the
# process and the marker path.
def _confined(tmp_path, inject: str, flags: list[str], cmd: str = "touch {marker}"):
    work = tmp_path / f"w-{inject}-{len(flags)}"
    work.mkdir()
    marker = work / "ran"
    p = subprocess.run([sys.executable, "-I", "-S", "-c", WRAP, CONFINE_DIR, inject,
                        "--write", str(work), *flags, "--", "/bin/sh", "-c",
                        cmd.format(marker=marker)],
                       capture_output=True, text=True, timeout=60, check=False)
    return p, marker


# Control: with nothing injected, each network mode runs the command confined.
@needs_landlock
@pytest.mark.parametrize("flags", [["--no-network"], ["--registries", "http://127.0.0.1:9"],
                                   ["--open"]], ids=["no-network", "registries", "open"])
def test_the_control_runs_confined(tmp_path, flags):
    p, marker = _confined(tmp_path, "none", flags)
    assert p.returncode == 0 and marker.exists(), p.stderr


# Boundary: no network named. A start naming no network mode is refused (exit
# 126, "no network was named") and the command does not run.
@needs_landlock
def test_a_start_that_names_no_network_runs_nothing(tmp_path):
    p, marker = _confined(tmp_path, "none", [])
    assert p.returncode == 126 and not marker.exists(), p.stderr
    assert "no network was named" in p.stderr


# Boundary: Landlock ABI 0 or 5. confine.py refuses to run unconfined (exit
# 126) and the command does not run.
@needs_landlock
@pytest.mark.parametrize("inject", ["abi0", "abi5"])
def test_a_kernel_without_enough_landlock_runs_nothing(tmp_path, inject):
    p, marker = _confined(tmp_path, inject, [])
    assert p.returncode == 126 and not marker.exists()
    assert "refusing to run unconfined" in p.stderr and "Landlock ABI" in p.stderr, p.stderr


# Boundary: a restriction that did not take hold. When the restriction call
# returns without restricting, the started process's own check (no_new_privs,
# the Landlock domain's signal scope) refuses before the command runs.
@needs_landlock
def test_a_confinement_that_did_not_take_hold_runs_nothing(tmp_path):
    p, marker = _confined(tmp_path, "restrict-did-nothing", [])
    assert p.returncode == 126 and not marker.exists(), p.stderr
    assert "did not take hold" in p.stderr
    assert "no_new_privs" in p.stderr and "signal" in p.stderr


# Boundary: no socket filter. With --no-network and no seccomp socket filter
# installed, nothing runs.
@needs_landlock
def test_no_network_without_its_socket_filter_runs_nothing(tmp_path):
    p, marker = _confined(tmp_path, "no-socket-filter", ["--no-network"])
    assert p.returncode == 126 and not marker.exists(), p.stderr
    assert "network filter is not installed" in p.stderr


# Boundary: no seccomp user notification. Registry-only and open terminals
# refuse to run without their network filter.
@needs_landlock
@pytest.mark.parametrize("flags", [["--registries", "http://127.0.0.1:9"], ["--open"]],
                         ids=["registries", "open"])
def test_a_terminal_without_seccomp_notification_runs_nothing(tmp_path, flags):
    p, marker = _confined(tmp_path, "no-notify", flags)
    assert p.returncode == 126 and not marker.exists(), p.stderr
    assert "refusing to run without the network filter" in p.stderr


# Boundary: the connection supervisor dies. The shell dies with it (exit 3) and
# its later command never runs.
@needs_landlock
def test_a_command_whose_supervisor_dies_does_not_go_on(tmp_path):
    p, marker = _confined(tmp_path, "supervisor-crash", ["--open"],
                          cmd="sleep 1; touch {marker}")
    assert p.returncode == 3
    time.sleep(2)
    assert not marker.exists()


# confine.self_check reports an unconfined process (no_new_privs and signal
# scope missing) and nothing once restricted.
@needs_landlock
def test_the_self_check_sees_an_unconfined_process():
    code = ("import sys; sys.path.insert(0, sys.argv[1]); import confine, json; "
            "before = confine.self_check(); confine.restrict([]); "
            "print(json.dumps([before, confine.self_check()]))")
    p = subprocess.run([sys.executable, "-I", "-S", "-c", code, CONFINE_DIR],
                       capture_output=True, text=True, timeout=60, check=True)
    before, after = json.loads(p.stdout)
    assert any("no_new_privs" in b for b in before) and any("signal" in b for b in before)
    assert after == []


# ------------------------------------------------------------------ every start site

# Stubs confine.abi to report no Landlock.
def _no_landlock(monkeypatch):
    monkeypatch.setattr(confine, "abi", lambda: 0)


# Boundary: a check with no network where the architecture has no seccomp
# network filter is refused.
@_LINUX_JAIL
def test_a_check_without_network_refuses_where_there_is_no_socket_filter(monkeypatch, tmp_path):
    from harness.runtime import untrusted

    monkeypatch.setattr(confine, "_SECCOMP_ARCH", {})
    with pytest.raises(ConfinementRefused, match="no seccomp network filter"):
        untrusted.run(["/bin/true"], kind=untrusted.PROBES, cwd=tmp_path)


# ------------------------------------------------------------------ the confinement probe

# sandbox-check's confinement probe checks each confinement mode from inside and reports
# the Landlock ABI and the modes checked.
@needs_landlock
def test_the_runs_probe_checks_each_confinement_from_inside():
    summary, problems = confine_check.probe()
    assert problems == [], problems
    assert summary.startswith(f"Landlock ABI {confine.abi()}")
    assert summary.endswith("checked: none, registries, open")


# The probe reports a mode that came up without its filter and one that did
# not start, and with no Landlock it gives no summary.
def test_the_runs_probe_reports_a_confinement_that_fails(monkeypatch):
    # A terminal's mode that came up without its filter, and one that did
    # not start at all.
    monkeypatch.setattr(confine_check, "_MODES",
                        (*confine_check._MODES, ("open-unfiltered", []),
                         ("broken", ["--not-a-flag"])))
    summary, problems = confine_check.probe()
    assert summary == "" and any(p.startswith("broken: ") for p in problems), problems
    assert any(p.startswith("open-unfiltered: ") for p in problems), problems
    _no_landlock(monkeypatch)
    summary, problems = confine_check.probe()
    assert summary == "" and any("Landlock ABI 0" in p for p in problems)


# `harness sandbox-check` reports an entry's jail, the confinement of Haskap's checks, the
# verified platform, the unverified ones and the known restrictions.
@pytest.mark.skipif(not sandbox.available()[0], reason="no sandbox here")
def test_the_sandbox_check_reports_the_confinement_and_the_platform():
    from tests.security.test_boundaries import _cli

    out = _cli(["sandbox-check"])
    assert out.returncode == 0, out.stdout + out.stderr
    assert "entry jail (harness/runtime/jail.py): probed" in out.stdout, out.stdout
    assert (f"confinement of Haskap's checks: Landlock ABI {confine.abi()}"
            in out.stdout), out.stdout
    assert "verified on: Ubuntu 26.04.1 LTS" in out.stdout
    assert "not verified: macOS and Windows" in out.stdout
    assert "known restriction: snap-installed commands" in out.stdout
    assert "known restriction: the host's pip" in out.stdout


# ------------------------------------------------------------------ bubblewrap's sandboxes

# Returns the home directory path.
def _home() -> str:
    return str(Path(os.path.expanduser("~")))


# Boundary: runtime sandboxes. confine_check.jailed refuses an argv that is not
# bubblewrap, shows the whole root, shares IPC or leaves the home shown, and
# accepts a proper one.
@pytest.mark.parametrize("argv,why", [
    (["/usr/bin/claude", "--print"], "not bubblewrap"),
    (["bwrap", "--unshare-pid", "--unshare-ipc", "--die-with-parent", "--ro-bind", "/", "/",
      "--tmpfs", None, "--", "x"], "whole root"),
    (["bwrap", "--unshare-pid", "--die-with-parent", "--tmpfs", None, "--", "x"],
     "--unshare-ipc"),
    (["bwrap", "--unshare-pid", "--unshare-ipc", "--die-with-parent", "--", "x"],
     "is not hidden"),
], ids=["no-bwrap", "whole-root", "shared-ipc", "home-shown"])
def test_a_runtime_sandbox_that_is_not_one_is_refused(argv, why):
    argv = [_home() if a is None else a for a in argv]
    with pytest.raises(ConfinementRefused, match=why):
        confine_check.jailed(argv)
    good = ["bwrap", "--unshare-pid", "--unshare-ipc", "--die-with-parent", "--tmpfs", _home(),
            "--", "x"]
    assert confine_check.jailed(good) == good


# Codex's and Kimi Code's jails (and Claude Code's where installed) go through
# that check: given a whole-root view, each is refused.
@_LINUX_JAIL
def test_each_provider_runtimes_sandbox_is_checked(monkeypatch, tmp_path):
    from harness.subscription import claude_code, codex_runtime, kimi_server

    monkeypatch.setattr(host_view, "runtime_args", lambda: ["--ro-bind", "/", "/"])
    with pytest.raises(ConfinementRefused, match="whole root"):
        codex_runtime.jail_argv(["codex"], home=tmp_path, workdir=tmp_path, binary_dir=tmp_path)
    with pytest.raises(ConfinementRefused, match="whole root"):
        kimi_server.jail_argv(["kimi"], ro=[], home=tmp_path, workdir=tmp_path)
    if claude_code.installed() is not None:
        monkeypatch.setattr(claude_code, "refuse_outside_standins", lambda: None)
        with pytest.raises(ConfinementRefused, match="whole root"):
            claude_code.jail_argv(["--version"])


# Without bubblewrap the sandbox is unavailable, the Codex runtime refuses to start, and
# sandbox-check's jail probe says no jail can be made (so it is not contained).
@_LINUX_JAIL
def test_without_bubblewrap_nothing_sandboxed_starts(monkeypatch, tmp_path):
    import shutil

    from harness.subscription import codex_runtime

    real = shutil.which
    monkeypatch.setattr(shutil, "which", lambda n, *a, **k: None if n == "bwrap"
                        else real(n, *a, **k))
    ok, why = sandbox.available()
    assert not ok and "bwrap" in why
    with pytest.raises(codex_runtime.RuntimeUnavailable, match="bubblewrap"):
        codex_runtime.jail_argv(["codex"], home=tmp_path, workdir=tmp_path, binary_dir=tmp_path)
    found = confine_check.jail_probe(paths=["/usr/bin"], sockets=[])
    assert found.paths == {} and any("bubblewrap" in p for p in found.problems), found


# A bubblewrap that fails to create a namespace is no sandbox, with the reason.
@_LINUX_JAIL
def test_a_failing_bubblewrap_is_no_sandbox(monkeypatch, tmp_path):
    fake = tmp_path / "bin"
    fake.mkdir()
    (fake / "bwrap").write_text("#!/bin/sh\necho 'bwrap: setting up uid map: Permission denied' >&2"
                                "\nexit 1\n", encoding="utf-8")
    (fake / "bwrap").chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake}{os.pathsep}{os.environ['PATH']}")
    ok, why = sandbox.available()
    assert not ok and "could not create a namespace" in why and "uid map" in why


# ------------------------------------------------------------------ the host's view

# Boundary: the host's view. A basic tool outside the system places (a git
# first on PATH elsewhere, as on a Nix host) makes the sandbox unavailable with
# how to declare it; once declared, the whole root is shown and said.
@_LINUX_JAIL
def test_a_host_needing_the_whole_root_is_refused_unless_it_was_declared(monkeypatch, tmp_path):
    fake = tmp_path / "nix" / "bin"
    fake.mkdir(parents=True)
    (fake / "git").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    (fake / "git").chmod(0o755)
    monkeypatch.setattr(os, "defpath", "")
    monkeypatch.setenv("PATH", f"{fake}{os.pathsep}/usr/bin:/bin")
    monkeypatch.delenv(host_view.WHOLE_ROOT_ENV, raising=False)
    why = host_view.refusal()
    assert str(fake / "git") in why and host_view.WHOLE_ROOT_ENV in why, why
    assert host_view.view().fallback == ""
    ok, said = sandbox.available()
    assert not ok and said == why
    monkeypatch.setenv(host_view.WHOLE_ROOT_ENV, "a Nix host")
    assert host_view.refusal() == ""
    assert host_view.view().fallback.startswith(f"{host_view.WHOLE_ROOT_ENV} is set (a Nix host")


# ------------------------------------------------------------------ git in agent-written trees


VANISHED = r"""
import os, sys
from harness.runtime import confine
work, gone = sys.argv[1], sys.argv[2]
# The listing names a folder that is deleted before its rule is added (a temporary
# folder another program removed in between).
confine.readable_roots = lambda hidden, keep=(): [work, gone]
confine.restrict([work], hidden=["/nonexistent-hidden"])
open(os.path.join(work, "ok"), "w").write("1")
try:
    open("/tmp/outside-%d" % os.getpid(), "w")
    print("WROTE OUTSIDE")
except OSError:
    print("confined")
"""


# Checks that a readable place removed between the listing and its rule does not stop
# confinement starting, and that the process is still confined (nothing outside its
# writable place can be written).
def test_a_readable_place_removed_before_its_rule_still_confines(tmp_path):
    if confine.abi() < 1:
        pytest.skip("this kernel offers no Landlock")
    work = tmp_path / "work"
    work.mkdir()
    proc = subprocess.run([sys.executable, "-c", VANISHED, str(work), str(tmp_path / "gone")],
                          capture_output=True, text=True, timeout=60, cwd=ROOT, check=False,
                          env={**os.environ, "PYTHONPATH": str(ROOT)})
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "confined" and (work / "ok").read_text(encoding="utf-8") == "1"


SWAPPED = r"""
import os, sys
from harness.runtime import confine
hidden, place, link = sys.argv[1], sys.argv[2], sys.argv[3]
real_open, swapped = os.open, []


# Another program of the agent's, between the listing and the rules: the readable place
# and the link to it are made links to the hidden folder before the first is opened.
def opened(path, flags, *args, **kw):
    if not swapped and flags & os.O_PATH and str(path) in (place, link):
        swapped.append(1)
        os.rename(place, place + ".old")
        os.symlink(hidden, place)
        os.unlink(link)
        os.symlink(hidden, link)
    return real_open(path, flags, *args, **kw)


os.open = opened
confine.restrict([], hidden=[hidden])
os.open = real_open
said = []
for p in (os.path.join(hidden, "secret"), os.path.join(link, "secret"),
          os.path.join(place, "secret")):
    try:
        said.append(open(p).read())
    except OSError as e:
        said.append(type(e).__name__)
print(swapped, said)
"""


# Checks that a link changed between the judging of a readable place and its rule cannot
# give the rule to a hidden folder: each rule goes on the place where it was judged
# (readable_roots), and a descriptor that no longer names it gets none.
def test_a_place_turned_into_a_link_to_a_hidden_folder_gets_no_rule(tmp_path):
    if confine.abi() < 1:
        pytest.skip("this kernel offers no Landlock")
    hidden = tmp_path / "hidden"
    hidden.mkdir()
    (hidden / "secret").write_text("SECRET", encoding="utf-8")
    place = tmp_path / "place"
    place.mkdir()
    (tmp_path / "zlink").symlink_to(place)
    proc = subprocess.run([sys.executable, "-c", SWAPPED, str(hidden), str(place),
                           str(tmp_path / "zlink")],
                          capture_output=True, text=True, timeout=60, cwd=ROOT, check=False,
                          env={**os.environ, "PYTHONPATH": str(ROOT)})
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "[1] ['PermissionError', 'PermissionError', 'PermissionError']"


# A hidden folder with a great many files is not gone through file by file (a person's /tmp may hold tens of thousands,
# at each confined command); what is kept in it, and where a link in it leads, is judged as everywhere.
@pytest.mark.skipif(sys.platform == "win32", reason="Windows' jail has no such list")
def test_only_what_leads_somewhere_is_judged_in_a_hidden_folder(tmp_path, monkeypatch):
    top = tmp_path.resolve()
    hidden, open_ = top / "hidden", top / "open"
    (hidden / "way" / "kept" / "secret").mkdir(parents=True)
    (hidden / "way" / "other").mkdir()
    (hidden / "folder").mkdir()
    open_.mkdir()
    for n in range(2000):
        (hidden / f"file {n}").write_text("x", encoding="utf-8")
    (hidden / "to-open").symlink_to(open_)
    (hidden / "to-kept").symlink_to(hidden / "way" / "kept")
    (hidden / "to-hidden").symlink_to(hidden / "folder")
    (open_ / "to-hidden").symlink_to(hidden / "folder")
    asked, real = [], os.path.realpath
    monkeypatch.setattr(confine.os.path, "realpath", lambda p, **k: (asked.append(str(p)), real(p, **k))[1])
    secret = hidden / "way" / "kept" / "secret"
    (hidden / "way" / "kept" / "a").mkdir()
    got = {p for p in confine.readable_roots([str(hidden), str(secret)], [str(hidden / "way" / "kept")])
           if p.startswith(f"{top}/")}
    assert got == {str(open_), str(hidden / "way" / "kept" / "a")}
    assert not [p for p in asked if "/hidden/file " in p]


LATER = r"""
import os, sys
from harness.runtime import confine
top = sys.argv[1]
hidden, home, open_, kept, secret = (os.path.join(top, n) for n in ("hidden", "home", "open", "home/way/kept", "home/secret"))
real_scandir, listed = os.scandir, []


def write(path):
    with open(path, "w") as f:
        f.write("NEW")


def link(path, to):
    os.rename(path, path + ".was")
    os.symlink(to, path)


# Another program's changes, each right after the folder was listed and before a name in it is judged: new names, a plain
# file and a place that was readable made links to a hidden folder, a hidden one made a link to a readable folder, and the
# way to a kept folder made a link to a hidden one.
class Listing:
    def __init__(self, d):
        self.d, self.it = d, real_scandir(d)

    def __enter__(self):
        return self.it.__enter__()

    def __exit__(self, *a):
        self.it.__exit__(*a)
        if self.d in (top, hidden, home):
            listed.append(os.path.basename(self.d))
            write(os.path.join(self.d, "new"))
        if self.d == top:
            link(os.path.join(top, "plain"), secret)
            link(os.path.join(top, "place"), secret)
        if self.d == hidden:
            link(os.path.join(hidden, "plain"), secret)
            link(os.path.join(hidden, "to-open"), open_)
        if self.d == home:
            link(os.path.join(home, "way2"), secret)


os.scandir = Listing
confine.restrict([], hidden=[hidden, home], readable=[kept, os.path.join(home, "way2", "kept"), os.path.join(hidden, "way")])
os.scandir = real_scandir
print(sorted(listed))
for rel in ("new", "hidden/new", "home/new", "plain/key", "place/key", "hidden/plain/key", "home/way2/key", "home/secret/key",
            "hidden/to-open/word", "open/word", "home/way/kept/word"):
    try:
        with open(os.path.join(top, rel)) as f:
            print(rel, f.read())
    except OSError as e:
        print(rel, type(e).__name__)
"""


# What another program does in a folder between its listing and the start gives the confined command no more to read: a
# name that appears there gets no rule, and one that was listed and is a link by then is judged where it leads.
def test_what_changes_between_the_listing_and_the_start_opens_nothing(tmp_path):
    if confine.abi() < 1:
        pytest.skip("this kernel offers no Landlock")
    top = tmp_path.resolve()
    for d in ("hidden/to-open", "hidden/way", "home/secret", "home/way/kept", "home/way2/kept", "open", "place"):
        (top / d).mkdir(parents=True)
    for f, text in (("plain", "x"), ("hidden/plain", "x"), ("home/secret/key", "SECRET"), ("open/word", "open"),
                    ("home/way/kept/word", "kept"), ("place/key", "x")):
        (top / f).write_text(text, encoding="utf-8")
    proc = subprocess.run([sys.executable, "-c", LATER, str(top)], capture_output=True, text=True, timeout=60, cwd=ROOT,
                          check=False, env={**os.environ, "PYTHONPATH": str(ROOT)})
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.splitlines() == [
        "['hidden', 'home', '" + top.name + "']",
        *(f"{n} PermissionError" for n in ("new", "hidden/new", "home/new", "plain/key", "place/key", "hidden/plain/key",
                                           "home/way2/key", "home/secret/key")),
        "hidden/to-open/word open", "open/word open", "home/way/kept/word kept"]


# The argv that command() builds starts confine.py from its compiled copy: the workspace it starts in, and the search
# path and compiled files the environment names, give it none of its code, and it still refuses what confine.py refuses.
@needs_landlock
def test_the_starter_takes_no_code_from_the_workspace(tmp_path):
    ws, marker = tmp_path / "ws", tmp_path / "taken"
    ws.mkdir()
    for name in ("confine.py", "confine_net.py", "ctypes.py", "importlib.py", "sitecustomize.py"):
        (ws / name).write_text(f"open({str(marker)!r}, 'w').close()\n", encoding="utf-8")
    env = {**os.environ, "PYTHONPATH": str(ws), "PYTHONPYCACHEPREFIX": str(ws)}
    argv = confine.command(["/bin/sh", "-c", f"touch {ws}/ran; touch {tmp_path}/outside"], [ws], parent=os.getpid())
    assert argv[:4] == [sys.executable, "-I", "-S", str(confine.START_PY)]
    p = subprocess.run(argv, cwd=ws, env=env, capture_output=True, text=True, timeout=60, check=False)
    assert (ws / "ran").exists() and not (tmp_path / "outside").exists() and not marker.exists(), p.stderr
    p = subprocess.run([*argv[:4], "--", "/bin/true"], cwd=ws, env=env, capture_output=True, text=True, timeout=60,
                       check=False)
    assert p.returncode == 126 and "no network was named" in p.stderr
