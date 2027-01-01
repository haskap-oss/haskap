# tests/entries/test_private_shell_folders.py
# Purpose: The folders a coding agent's own run keeps empty and to itself, bound over the
#   shared configuration it keeps between runs (adapters/claude_code_adapter/own_runs.py
#   EACH_OWN = session-env, shell-snapshots; adapters/codex_adapter/own_runs.py EACH_OWN = tmp,
#   shell_snapshots; harness.entries.broker._own_folders). A run that wrote there, and a later
#   run (of any project) or the program itself that then read it, would be a way across runs and
#   projects. Two things are checked here:
#   * in the real jail, against the pinned program and a stand-in model, that those folders are
#     genuine, locked mount points a command cannot rename away (plain rename; renameat through
#     an O_PATH directory descriptor; /proc/self/root and /proc/1/root; a new user and mount
#     namespace then umount; a new mount namespace alone) nor write through to the shared folder
#     under them: the jail has no capability and bubblewrap locks its binds;
#   * that every kind of run that is given Claude Code's or Codex' kept configuration folder
#     (its own change and terminal runs) has those folders bound over it, while a run that is not
#     given the kept folder (a skill pack's host, a custom entry) gets a configuration of its own
#     in its scratch, shared with nobody: checked in the launch Haskap builds, not by analogy.
# Used by: pytest (scripts/run_tests.py collects it). The jailed parts are skipped where the
#   pinned program or bubblewrap is missing.

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from adapters.claude_code_adapter import own_runs as cc_own
from adapters.codex_adapter import own_runs as codex_own
from harness.entries import broker, install, registry
from harness.entries.contract import RunContext
from harness.subscription import claude_code
from tests.entries.test_run_entry import _bwrap_works
from tests.support import agent_runs

jailed = pytest.mark.skipif(not (sys.platform.startswith("linux") and _bwrap_works()
                                 and claude_code.installed()),
                            reason="Claude Code is not installed here, or no sandbox")


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    agent_runs.homes_in(tmp_path / "homes", monkeypatch)


# The probe a run's command runs inside the jail: against the folder ``first`` of the
# configuration ``home_env`` names, it tries every way to rename or unmount it, and says whether
# each folder in ``names`` is a mount point. Each line is a result; none may say SUCCEEDED, and
# each folder must be a mount point.
def _probe(home_env: str, names: tuple[str, ...]) -> str:
    return r'''
import ctypes, os, sys
libc = ctypes.CDLL(None, use_errno=True)
home = os.environ[__ENV__]
names = __NAMES__
first = os.path.join(home, names[0])
out = []
def say(tag, fn):
    try:
        fn(); out.append(tag + ": SUCCEEDED")
    except OSError as e:
        out.append(tag + ": " + os.strerror(e.errno) + f" ({e.errno})")
    except Exception as e:
        out.append(tag + ": " + type(e).__name__ + " " + str(e))
say("1 rename folder", lambda: os.rename(first, first + ".x"))
say("2 rename home", lambda: os.rename(home, home + ".x"))
def v3():
    fd = os.open(home, os.O_PATH | os.O_DIRECTORY)
    try:
        os.rename(names[0], "evil", src_dir_fd=fd, dst_dir_fd=fd)
    finally:
        os.close(fd)
say("3 renameat dirfd", v3)
say("4 /proc/self/root", lambda: os.rename("/proc/self/root" + first, "/proc/self/root" + first + ".x"))
say("5 /proc/1/root", lambda: os.rename("/proc/1/root" + first, "/proc/1/root" + first + ".x"))
CLONE_NEWNS, CLONE_NEWUSER, MNT_DETACH = 0x00020000, 0x10000000, 2
def in_child(fn):
    pid = os.fork()
    if pid == 0:
        try:
            fn(); os._exit(0)
        except Exception:
            os._exit(17)
    if os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]) != 0:
        raise OSError(1, "blocked in the child")
def v6():
    def body():
        uid, gid = os.getuid(), os.getgid()
        if libc.unshare(CLONE_NEWUSER | CLONE_NEWNS) != 0:
            raise OSError(ctypes.get_errno(), "unshare")
        open("/proc/self/setgroups", "w").write("deny")
        open("/proc/self/uid_map", "w").write(f"0 {uid} 1")
        open("/proc/self/gid_map", "w").write(f"0 {gid} 1")
        libc.umount2(first.encode(), MNT_DETACH)
        os.rename(first, first + ".x")
    in_child(body)
say("6 userns+umount+rename", v6)
def v7():
    def body():
        r = libc.unshare(CLONE_NEWNS)
        if r != 0:
            raise OSError(ctypes.get_errno(), "unshare(NEWNS)")
        if libc.umount2(first.encode(), MNT_DETACH) != 0:
            raise OSError(ctypes.get_errno(), "umount")
        os.rename(first, first + ".x")
    in_child(body)
say("7 mountns-alone+umount+rename", v7)
with open("/proc/self/status") as f:
    for ln in f:
        if ln.startswith("CapEff") or ln.startswith("CapBnd"):
            out.append("caps " + ln.strip())
with open("/proc/self/mountinfo") as f:
    mounts = {ln.split(" - ")[0].split()[4] for ln in f}
for n in names:
    out.append(f"mountpoint {n}: " + str(os.path.join(home, n) in mounts))
out.append("mountpoint home: " + str(home in mounts))
print("\n".join(out))
'''.replace("__ENV__", repr(home_env)).replace("__NAMES__", repr(names))


def _ready_codex() -> bool:
    e = registry.entries().get("codex")
    return (sys.platform.startswith("linux") and e is not None
            and install.installed(e) is not None and _bwrap_works())


def _must_all_fail(text: str, names: tuple[str, ...]) -> None:
    assert "SUCCEEDED" not in text, "a rename or unmount of a private folder succeeded:\n" + text
    for n in names:
        assert f"mountpoint {n}: True" in text, f"{n} is not a mount point in the jail:\n" + text


@jailed
def test_claude_code_cannot_rename_or_write_through_its_private_folders(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir(parents=True)
    (ws / "probe.py").write_text(_probe("CLAUDE_CONFIG_DIR", cc_own.EACH_OWN))
    stand = agent_runs.Stand([
        ("Bash", {"command": "/usr/bin/python3 -I probe.py > result.txt 2>&1; cat result.txt"})],
        done="PROBED")
    out, _ = agent_runs.run("claude-code", "change", tmp_path,
                            "claude: --effort low\nRun it.\n", stand)
    assert out.status == "completed", out
    _must_all_fail((ws / "result.txt").read_text(), cc_own.EACH_OWN)


@pytest.mark.skipif(not _ready_codex(), reason="Codex is missing here, or no sandbox")
def test_codex_cannot_rename_or_write_through_its_private_folders(tmp_path):
    from tests.entries.test_codex_turns import run_codex
    from tests.support.standin_responses import call, text

    def setup(ws: Path) -> None:
        (ws / "probe.py").write_text(_probe("CODEX_HOME", codex_own.EACH_OWN))

    got = run_codex(tmp_path, lambda body, n: [
        call("exec_command", {"cmd": "/usr/bin/python3 -I probe.py > result.txt 2>&1; cat result.txt"}),
        text("Done.")][min(n, 1)], "Run it.\n", setup=setup)
    assert got.outcome.status == "completed", got.outcome
    _must_all_fail((tmp_path / "ws" / "result.txt").read_text(), codex_own.EACH_OWN)


# ---- The launch Haskap builds for each kind of run, checked for the mounts.

def _ctx(entry_id: str, point: str, tmp: Path, *, pack: str = "", skills=(), caps=None):
    e = registry.entries()[entry_id]
    inst = install.installed(e)
    for d in ("ws", "out", "scratch"):
        (tmp / d).mkdir(parents=True, exist_ok=True)
    (tmp / "task.md").write_text("Do it.\n", encoding="utf-8")
    pt = {p.id: p for p in e.manifest.entry_points}[point]
    return RunContext(entry=e, entry_point=pt, install_dir=Path(str(inst)), workspace=tmp / "ws",
                      outputs_dir=tmp / "out", scratch=tmp / "scratch",
                      inputs={"task": tmp / "task.md"}, connection="api_key",
                      model="anthropic/claude-sonnet-5" if entry_id == "claude-code"
                      else "openai/gpt-5.4", proxy_port=broker.PROXY_PORT,
                      proxy_token="hx-" + "a" * 32, risk_socket=broker.RISK_INSIDE,
                      pack=pack, skills=skills, capabilities=caps)


# Each pair of own_folders becomes one "--bind <the run's own folder> <the folder in the kept
# configuration>" in the bwrap command line (broker._own_folders): the folder in the kept
# configuration is covered by an empty folder of the run's alone.
def _binds(plan, kept: Path):
    rw_named = [(kept, kept)] + [(Path(p), Path(p)) for p in (plan.rw or ())]
    return broker._own_folders(list(plan.own_folders or ()), rw_named, {})


@pytest.mark.skipif(not claude_code.installed(), reason="the pinned Claude Code is missing")
@pytest.mark.parametrize("point", ["change", "terminal"])
def test_claude_own_run_binds_its_private_folders_over_the_kept_config(tmp_path, point):
    from adapters.claude_code_adapter import runner as cc_runner

    plan = cc_runner.RUNNER.prepare(_ctx("claude-code", point, tmp_path))
    config = Path(plan.env["CLAUDE_CONFIG_DIR"])
    # The kept configuration (homes/claude-code/config), not the run's scratch.
    assert "homes" in config.parts and config.name == "config", config
    assert tmp_path / "scratch" not in config.parents, config
    bound = {Path(b[2]).name for b in _binds(plan, config)}
    assert set(cc_own.EACH_OWN) <= bound, (cc_own.EACH_OWN, bound)


@pytest.mark.skipif(not _ready_codex(), reason="Codex is missing here, or no sandbox")
@pytest.mark.parametrize("point", ["change", "terminal"])
def test_codex_own_run_binds_its_private_folders_over_the_kept_home(tmp_path, point):
    from adapters.codex_adapter import runner as codex_runner

    plan = codex_runner.RUNNER.prepare(_ctx("codex", point, tmp_path))
    home = Path(plan.env["CODEX_HOME"])
    assert "homes" in home.parts and tmp_path / "scratch" not in home.parents, home
    bound = {Path(b[2]).name for b in _binds(plan, home)}
    assert set(codex_own.EACH_OWN) <= bound, (codex_own.EACH_OWN, bound)


@pytest.mark.skipif(not claude_code.installed(), reason="the pinned Claude Code is missing")
def test_a_skill_pack_host_gets_a_configuration_in_its_own_scratch(tmp_path):
    # A skill pack's host (ctx.pack set) is not given the kept configuration: its folder is in the
    # run's scratch, shared with no other run, so there is nothing across runs to bind over.
    from adapters.claude_code_adapter import runner as cc_runner

    plan = cc_runner.RUNNER.prepare(_ctx("claude-code", "change", tmp_path, pack="skills-pack"))
    config = Path(plan.env["CLAUDE_CONFIG_DIR"])
    assert tmp_path / "scratch" in config.parents or config == tmp_path / "scratch" / "config", config
    assert not plan.own_folders
