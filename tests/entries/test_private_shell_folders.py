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
#   * in the command line the broker builds, which kinds of run are given anything of what Claude
#     Code or Codex keeps, and that those have the folders bound over it: their own change and
#     terminal runs alone. Their other entry points, a skill pack on either, each entry point of
#     every orchestrator that runs them, Haskap's own Claude Code and Codex, and its reader of an
#     entry's database are given nothing of it, and the broker refuses it to any other entry. Two
#     attempts at a step, and routes side by side, start each agent as a step of its own does
#     (harness.host.graph._run_entry): that is not looked at here.
# Used by: pytest (scripts/run_tests.py collects it). The jailed parts are skipped where the
#   pinned program or bubblewrap is missing.

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from adapters.claude_code_adapter import own_runs as cc_own
from adapters.codex_adapter import own_runs as codex_own
from harness.entries import broker, install, registry
from harness.entries import run as entry_run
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


# ---- The command line Haskap builds for each kind of run, checked for the mounts.

AGENTS = {"claude-code": ("anthropic/claude-sonnet-5", cc_own.EACH_OWN),
          "codex": ("openai/gpt-5.4", codex_own.EACH_OWN)}
# The orchestrators that run either agent in their own jail, and a task for an entry point whose
# own is not plain words ("": none).
LEADS = sorted(e.id for e in registry.entries().values()
               if not getattr(e, "custom", False) and set(AGENTS) & set(getattr(e.manifest, "agents", ()) or ()))
TASKS = {("ralph-orchestrator", "terminal"): "", ("ralph-orchestrator", "dashboard"): "",
         ("bernstein", "terminal"): "", ("spec-kit", "workflow"): "input: spec=A tidy one.\n"}


def _ready_entry(entry_id: str) -> bool:
    e = registry.entries().get(entry_id)
    return (sys.platform.startswith("linux") and _bwrap_works() and e is not None
            and install.installed(e) is not None)


def _ctx(entry_id: str, point: str, tmp: Path, agent: str, *, pack: str = ""):
    e = registry.entries()[entry_id]
    for d in ("ws", "out", "scratch"):
        (tmp / d).mkdir(parents=True, exist_ok=True)
    inputs, text = {}, TASKS.get((entry_id, point), "Do it.\n")
    if text:
        (tmp / "out" / "task.md").write_text(text, encoding="utf-8")
        inputs["task"] = tmp / "out" / "task.md"
    for name in (i.name for i in next(p for p in e.manifest.entry_points if p.id == point).inputs):
        if name == "paper":
            (tmp / "out" / "paper.pdf").write_bytes(b"%PDF-1.4\n")
            inputs["paper"] = tmp / "out" / "paper.pdf"
        elif name == "results":
            (tmp / "out" / "earlier").mkdir(exist_ok=True)
            (tmp / "out" / "earlier" / "run.json").write_text("{}", encoding="utf-8")
            inputs["results"] = tmp / "out" / "earlier"
    return RunContext(entry=e, entry_point={p.id: p for p in e.manifest.entry_points}[point],
                      install_dir=Path(str(install.installed(e))), workspace=tmp / "ws",
                      outputs_dir=tmp / "out", scratch=tmp / "scratch", inputs=inputs,
                      connection="api_key", model=AGENTS[agent][0], proxy_port=broker.PROXY_PORT,
                      proxy_token="hx-" + "a" * 32, risk_socket=broker.RISK_INSIDE, pack=pack)


# Returns: The mounts of the command line the broker builds for ``plan`` of entry ``entry_id``, in
#   their order: (the kind, what it shows or None, where), a path held open by its number as its path.
def _mounts(plan, entry_id: str, tmp: Path) -> list[tuple[str, str | None, str]]:
    ptmp = tmp / "ptmp"
    ptmp.mkdir(exist_ok=True)
    for s in ("relay", "risk", "agents"):
        (ptmp / f"{s}.sock").touch()
    b = broker.Broker(ptmp / "b.sock", private_tmp=ptmp, writable=[tmp / "ws", tmp / "out", tmp / "scratch"])

    def said(paths):
        return [str(p) for p in paths]

    def pairs(two):
        return [[str(a), str(c)] for a, c in two]

    got = b._launch({
        "op": "launch", "entry": entry_id, "signin": False, "proxy_socket": "/tmp/relay.sock",
        "risk_socket": "/tmp/risk.sock", "pack": "",
        **({"agents_socket": "/tmp/agents.sock"} if plan.agent_jails else {}),
        "plan": {"argv": said(plan.argv), "env": dict(plan.env), "chdir": str(plan.chdir),
                 "ro": said(plan.ro), "rw": said(plan.rw), "hidden": said(plan.hidden),
                 "sealed": said(plan.sealed), "swapped": pairs(plan.swapped),
                 "own_folders": pairs(plan.own_folders), "hosted": list(plan.hosted),
                 **({"login_shell": str(plan.login_shell)} if plan.login_shell else {})}})
    try:
        cmd = [str(a) for a in got.cmd()]
        out = []
        for i, a in enumerate(cmd):
            if a == "--tmpfs":
                out.append(("tmpfs", None, cmd[i + 1]))
            elif a in ("--bind", "--ro-bind", "--bind-try", "--ro-bind-try"):
                out.append((a[2:], cmd[i + 1], cmd[i + 2]))
            elif a in ("--bind-fd", "--ro-bind-fd"):
                out.append((a[2:], os.readlink(f"/proc/self/fd/{cmd[i + 1]}"), cmd[i + 2]))
        return out
    finally:
        got.unmake()


# What of ``mounts`` shows anything of the home an agent keeps between runs.
def _kept(mounts, tmp: Path) -> list[tuple[str, str | None, str]]:
    homes = [tmp / "homes" / a for a in AGENTS]

    def of(p) -> bool:
        return p is not None and any(Path(p) == h or h in Path(p).parents or Path(p) in h.parents for h in homes)

    return [m for m in mounts if of(m[1])]


@pytest.mark.parametrize("agent,point", [(a, p.id) for a in AGENTS if a in registry.entries()
                                         for p in registry.entries()[a].manifest.entry_points])
def test_an_agents_own_run_has_its_private_folders_over_what_it_keeps(tmp_path, agent, point):
    if not _ready_entry(agent):
        pytest.skip(f"{agent} is not installed here, or no sandbox")
    plan = entry_run.load_runner(registry.entries()[agent]).prepare(_ctx(agent, point, tmp_path, agent))
    mounts = _mounts(plan, agent, tmp_path)
    config = Path(plan.env["CLAUDE_CONFIG_DIR" if agent == "claude-code" else "CODEX_HOME"])
    if point not in ("change", "terminal"):
        # (No run of its own: a configuration in its scratch, which no other run has.)
        assert tmp_path / "scratch" in config.parents and not _kept(mounts, tmp_path)
        return
    assert tmp_path / "homes" / agent in config.parents
    shown = next(i for i, m in enumerate(mounts) if m[2] == str(config))
    for name in AGENTS[agent][1]:
        last = [(i, m) for i, m in enumerate(mounts) if m[2] == str(config / name)][-1]
        assert last[0] > shown and last[1][0].startswith("bind"), (name, mounts)
        assert tmp_path / "scratch" in Path(last[1][1]).parents, (name, last)


@pytest.mark.parametrize("agent", sorted(AGENTS))
def test_a_skill_packs_host_gets_nothing_an_agent_keeps(tmp_path, agent):
    if not _ready_entry(agent):
        pytest.skip(f"{agent} is not installed here, or no sandbox")
    pack = next(e.id for e in registry.entries().values()
                if e.manifest.pack is not None and not getattr(e, "custom", False)
                and agent in e.manifest.pack.hosts and e.source_dir is not None and e.source_dir.is_dir())
    plan = entry_run.load_runner(registry.entries()[agent]).prepare(
        _ctx(agent, "change", tmp_path, agent, pack=pack))
    assert not _kept(_mounts(plan, agent, tmp_path), tmp_path)


@pytest.mark.parametrize("agent", sorted(AGENTS))
@pytest.mark.parametrize("lead,point", [(i, p.id) for i in LEADS
                                        for p in registry.entries()[i].manifest.entry_points])
def test_an_orchestrators_agents_get_nothing_an_agent_keeps(tmp_path, lead, point, agent):
    if not (_ready_entry(lead) and _ready_entry(agent)):
        pytest.skip(f"{lead} or {agent} is not installed here, or no sandbox")
    plan = entry_run.load_runner(registry.entries()[lead]).prepare(_ctx(lead, point, tmp_path, agent))
    assert not plan.own_folders
    if "container-daemon" in registry.entries()[lead].manifest.sandbox.needs:
        # (Its launch starts a container daemon: what its run asks of the broker is looked at instead.)
        assert not _kept([("bind", str(p), str(p)) for p in (*plan.ro, *plan.rw)], tmp_path)
    else:
        assert not _kept(_mounts(plan, lead, tmp_path), tmp_path)
    for one in plan.agent_jails:
        assert not _kept([("bind", str(p), str(p)) for p in (*one.ro, *one.rw)], tmp_path), one.host


# The broker shows an entry only its own home, whatever its run asks: no orchestrator, pack or
# custom entry can be given what an agent keeps.
@pytest.mark.parametrize("way", ["ro", "rw"])
def test_the_broker_gives_another_entry_nothing_an_agent_keeps(tmp_path, way):
    from harness.entries.contract import LaunchPlan

    if not _ready_entry("codex"):
        pytest.skip("Codex is missing here, or no sandbox")
    theirs = tmp_path / "homes" / "claude-code" / "config"
    for p in (theirs, tmp_path / "ws", tmp_path / "out", tmp_path / "scratch"):
        p.mkdir(parents=True)
    places = {"ro": (), "rw": (tmp_path / "ws",)}
    places[way] = (*places[way], theirs)
    plan = LaunchPlan(argv=("/bin/true",), env={}, chdir=tmp_path / "ws", **places)
    with pytest.raises(broker.Refused):
        _mounts(plan, "codex", tmp_path)
    plan = LaunchPlan(argv=("/bin/true",), env={}, chdir=tmp_path / "ws", rw=(tmp_path / "ws",), ro=())
    assert not _kept(_mounts(plan, "codex", tmp_path), tmp_path)


# Haskap's own Claude Code and Codex (their sign-ins and roles) and its reader of an entry's
# database have none of it in their jails either.
def test_haskaps_own_sessions_and_reader_get_nothing_an_agent_keeps(tmp_path, monkeypatch):
    from harness import paths
    from harness.entries import homes
    from harness.runtime import jail, run_database
    from harness.subscription import codex_runtime

    if not (_ready_entry("claude-code") and _ready_entry("codex")):
        pytest.skip("Claude Code or Codex is missing here, or no sandbox")
    kept = homes.home("claude-code").parent
    seen = []
    monkeypatch.setattr(jail, "argv", lambda layout, inner, *, missing: seen.append(layout) or ["x"])
    monkeypatch.setattr(claude_code, "refuse_outside_standins", lambda *a: None)
    claude_code.jail_argv(["auth", "status"], net={"socket": str(tmp_path / "s"), "ca": None})
    codex_runtime.jail_argv(["codex"], home=paths.codex_home(), workdir=paths.codex_home(), binary_dir=tmp_path)
    run_database._jailed(Path(run_database.__file__), (tmp_path,), ())
    assert len(seen) == 3
    for layout in seen:
        for m in layout.mounts:
            assert not any(kept == Path(a) or kept in Path(a).parents for a in m[1:]), m
    for own in (claude_code.config_dir(), claude_code.signin_dir(), claude_code.terminal_dir(), paths.codex_home()):
        assert kept not in own.parents
