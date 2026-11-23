# tests/security/test_fail_closed.py
# Purpose: Checks that whatever an agent controls starts confined, or is
#   refused with why.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Each failure is injected the way it would happen (a kernel without enough
# Landlock, a confinement call that did nothing, no socket filter, no seccomp
# user notification, the connection supervisor dying, the SDK starting another
# kind of terminal such as tmux after a reset or a session that ignores the
# shell it was given, bubblewrap missing, a sandbox that is not one), and each
# test shows the refusal and that the command did not run, beside a control
# where it does.

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import types
from pathlib import Path

import pytest

from harness.agents import confined_terminal as ct
from harness.agents.confined_tools import CONFINED_SHELL
from harness.runtime import confine, confine_check, host_view, sandbox, terminal_net
from harness.runtime.confine_check import ConfinementRefused
from tests.security.test_confined_tools import (  # noqa: F401 - the fixtures
    _run,
    _terminal,
    model,
    world,
)

ROOT = Path(__file__).resolve().parents[2]
CONFINE_DIR = str(Path(confine.CONFINE_PY).parent)
needs_landlock = pytest.mark.skipif(confine.abi() < 6, reason="Landlock ABI below 6 here")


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


# Boundary: every start site without Landlock. Every untrusted.run kind,
# confined git, the file editor's worker, the archive reader and the agent's
# terminal refuse, and no command or terminal session starts.
def test_each_start_site_refuses_without_landlock(monkeypatch, tmp_path):
    from harness.agents import archive_tool
    from harness.agents.confined_tools import ConfinedEditorExecutor
    from harness.runtime import host_git, untrusted

    _no_landlock(monkeypatch)
    marker = tmp_path / "ran"
    for kind in untrusted.NETWORK:
        with pytest.raises(ConfinementRefused, match="Landlock ABI 0"):
            untrusted.run(["/bin/sh", "-c", f"touch {marker}"], kind=kind, cwd=tmp_path)
    assert not marker.exists()
    with pytest.raises(ConfinementRefused, match="git in a repository"):
        host_git.run_confined(tmp_path, "status")
    with pytest.raises(ConfinementRefused, match="file editor"):
        ConfinedEditorExecutor(str(tmp_path), [str(tmp_path)], str(tmp_path))._start()
    got = archive_tool.inspect(tmp_path / "x.zip", command="list")
    assert "archive reader unconfined" in got.get("refused", ""), got
    started = []
    monkeypatch.setattr(ct, "create_session", lambda **kw: started.append(kw))
    with pytest.raises(ConfinementRefused, match="terminal unconfined"):
        ct.ConfinedTerminalExecutor(str(tmp_path), shell_path=str(CONFINED_SHELL),
                                    env=_terminal_env(tmp_path, "none"))
    assert started == []


# Boundary: a terminal without seccomp user notification is refused.
def test_a_terminal_refuses_without_seccomp_notification(monkeypatch, tmp_path):
    monkeypatch.setattr(confine_check, "notify_available", lambda: False)
    with pytest.raises(ConfinementRefused, match="user notification"):
        ct.ConfinedTerminalExecutor(str(tmp_path), shell_path=str(CONFINED_SHELL),
                                    env=_terminal_env(tmp_path, "none"))


# Boundary: a check with no network where the architecture has no seccomp
# network filter is refused.
def test_a_check_without_network_refuses_where_there_is_no_socket_filter(monkeypatch, tmp_path):
    from harness.runtime import untrusted

    monkeypatch.setattr(confine, "_SECCOMP_ARCH", {})
    with pytest.raises(ConfinementRefused, match="no seccomp network filter"):
        untrusted.run(["/bin/true"], kind=untrusted.DOC_EXAMPLES, cwd=tmp_path)


# Boundary: terminals not started through the confined shell. An automatic,
# tmux, PowerShell or unknown terminal type, a plain bash, a missing network
# mode or another confine.py are refused as unconfined, and no session starts.
@pytest.mark.parametrize("change", [{"terminal_type": None}, {"terminal_type": "tmux"},
                                    {"terminal_type": "powershell"}, {"terminal_type": "screen"},
                                    {"shell_path": "/bin/bash"}, {"net": ""},
                                    {"confine_py": "/tmp/confine.py"}],
                         ids=["auto", "tmux", "powershell", "unknown", "bash", "no-network-mode",
                              "other-confine"])
def test_a_terminal_not_started_through_the_confined_shell_is_refused(monkeypatch, tmp_path,
                                                                       change):
    started = []
    monkeypatch.setattr(ct, "create_session", lambda **kw: started.append(kw))
    env = _terminal_env(tmp_path, change.get("net", "none"))
    if "confine_py" in change:
        env["HASKAP_CONFINE_PY"] = change["confine_py"]
    with pytest.raises(ConfinementRefused, match="unconfined"):
        ct.ConfinedTerminalExecutor(
            str(tmp_path), terminal_type=change.get("terminal_type", "subprocess"),
            shell_path=change.get("shell_path", str(CONFINED_SHELL)), env=env)
    assert started == []


# Returns the environment a confined terminal is started with for `work` and
# network mode `net`.
def _terminal_env(work: Path, net: str) -> dict[str, str]:
    return {"PATH": os.environ["PATH"], "TERM": "xterm", "HOME": str(work),
            confine.ENV_NET: net, confine.ENV_WRITE: str(work),
            "HASKAP_CONFINE_PYTHON": sys.executable, "HASKAP_CONFINE_PY": str(confine.CONFINE_PY),
            "HASKAP_CONFINE_SHELL": "/bin/bash"}


# A shell whose confinement is refused (an unknown network mode) leaves no
# terminal ("did not start"); the control terminal with a mode runs with
# NoNewPrivs and seccomp filtering.
@needs_landlock
def test_a_shell_whose_confinement_is_refused_leaves_no_terminal(tmp_path):
    from openhands.tools.terminal.definition import TerminalAction

    with pytest.raises(ConfinementRefused, match="did not start"):
        ct.ConfinedTerminalExecutor(str(tmp_path), shell_path=str(CONFINED_SHELL),
                                    env=_terminal_env(tmp_path, "bogus"))
    ex = ct.ConfinedTerminalExecutor(str(tmp_path), shell_path=str(CONFINED_SHELL),
                                     env=_terminal_env(tmp_path, "none"))
    try:
        # In a call's scope, as every terminal command is made.
        with terminal_net.recording(tmp_path / "call-run", "builder"):
            out = ex(TerminalAction(command="grep -E 'NoNewPrivs|^Seccomp:' /proc/self/status"))
        assert "NoNewPrivs:\t1" in out.text and "Seccomp:\t2" in out.text, out.text
    finally:
        ex.close()


# In a fresh process, the module every role's tools come from registers the
# confined terminal under the SDK's terminal name, without a duplicate-name
# error.
def test_the_terminal_name_resolves_to_the_confined_terminal_wherever_tools_are_made():
    code = ("import harness.agents.confined_tools; from openhands.sdk.tool import registry; "
            "print(registry.get_tool_module_qualnames()['terminal'])")
    p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120,
                       check=False, cwd=ROOT, env={**os.environ, "OPENHANDS_SUPPRESS_BANNER": "1"})
    assert p.stdout.strip().splitlines()[-1] == "harness.agents.confined_terminal", p.stderr[-2000:]
    assert "Duplicate tool name" not in p.stdout + p.stderr


# ------------------------------------------------------------------ the SDK's terminal, driven

# Makes `tmux -V` answer, and makes a session the SDK starts with no type (as it
# picks tmux) run plain /bin/bash with nothing of Haskap's (tmux itself is not
# installed here).
def _tmux_installed(monkeypatch, tmp_path) -> None:
    fake = tmp_path / "bin"
    fake.mkdir(exist_ok=True)
    (fake / "tmux").write_text('#!/bin/sh\n[ "$1" = "-V" ] && echo "tmux 3.4" && exit 0\nexit 1\n')
    (fake / "tmux").chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake}{os.pathsep}{os.environ['PATH']}")
    from openhands.tools.terminal import impl
    from openhands.tools.terminal.terminal import factory

    real = factory.create_terminal_session

    # Stand-in session factory: no type or tmux becomes a plain bash subprocess.
    def create(*, terminal_type=None, shell_path=None, **kw):
        if terminal_type in (None, "tmux"):
            return real(terminal_type="subprocess", shell_path="/bin/bash", **kw)
        return real(terminal_type=terminal_type, shell_path=shell_path, **kw)

    monkeypatch.setattr(factory, "create_terminal_session", create)
    monkeypatch.setattr(impl, "create_terminal_session", create)


# Boundary: terminal resets. The SDK remakes a reset session with no type
# (tmux where it is installed); the agent's command after `reset: true` still
# runs in the confined shell (NoNewPrivs 1 before and after).
@needs_landlock
def test_a_reset_where_tmux_is_installed_is_the_confined_shell_again(model, world, config,  # noqa: F811
                                                                     tmp_path, monkeypatch):
    _tmux_installed(monkeypatch, tmp_path)
    model["script"] = [
        _terminal("grep NoNewPrivs /proc/self/status > before.txt"),
        ("tool", ("terminal", {"command": "grep NoNewPrivs /proc/self/status > after.txt",
                               "reset": True})),
        ("finish", "done")]
    result, _ = _run(world, config)
    assert result is not None
    assert (world["wt"] / "before.txt").read_text().split() == ["NoNewPrivs:", "1"]
    assert (world["wt"] / "after.txt").read_text().split() == ["NoNewPrivs:", "1"]


# Boundary: sessions that ignore their shell. A session started on plain bash
# (its maker, ct.create_session, ignoring the shell it is given) is checked once
# up, refused as unconfined, and the agent's command never reaches it.
@needs_landlock
def test_a_session_the_sdk_starts_unconfined_is_refused_before_any_command(model, world, config,  # noqa: F811
                                                                           tmp_path, monkeypatch):
    real = ct.create_session

    # Stand-in for the session maker that ignores the shell it is given.
    def ignores_the_shell(*, shell_path=None, **kw):
        return real(shell_path="/bin/bash", **kw)

    monkeypatch.setattr(ct, "create_session", ignores_the_shell)
    model["script"] = [_terminal("grep NoNewPrivs /proc/self/status > leaked.txt"),
                       ("finish", "done")]
    try:
        _run(world, config)
    except Exception as exc:  # noqa: BLE001 - the refusal, however the loop reports it
        refused = str(exc)
    else:
        refused = ""
    assert not (world["wt"] / "leaked.txt").exists()
    assert "will not start an agent's terminal unconfined" in refused, refused


# ------------------------------------------------------------------ the run's probe

# The run's start-up probe checks each confinement mode from inside and reports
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


# Boundary: a sandboxed command's start. When the probe fails, _enter_sandbox refuses with
# exit 7 before any agent and says why, and the command never runs.
def test_a_run_whose_probe_fails_is_refused_before_any_agent(monkeypatch, capsys):
    from harness import cli

    monkeypatch.setattr(sandbox, "verify", list)
    monkeypatch.setattr(confine_check, "probe",
                        lambda: ("", ["open: no seccomp filter"]))
    ran = []

    # A stand-in for a sandboxed command that calls a model (the loop's run went with the loop
    # CLI, M13 S5, and the Designer's draft with the Designer): refused before it runs, saying
    # why.
    def agent_command(a):
        ran.append(a)
        return 0

    args = cli.argparse.Namespace(func=agent_command, tickets_root="tickets",
                                  config="config/pipeline.yaml")
    assert cli._enter_sandbox(args, ["agent-command"]) == 7
    assert ran == []
    err = capsys.readouterr().err
    assert "refusing to run agents" in err and "open: no seccomp filter" in err


# `harness sandbox-check` reports the confinement, the verified platform, the
# unverified ones and the known restrictions.
@pytest.mark.skipif(not sandbox.available()[0], reason="no sandbox here")
def test_the_sandbox_check_reports_the_confinement_and_the_platform():
    from tests.security.test_boundaries import _cli

    out = _cli(["sandbox-check"])
    assert out.returncode == 0, out.stdout + out.stderr
    assert f"agent confinement: Landlock ABI {confine.abi()}" in out.stdout, out.stdout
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


# Without bubblewrap the sandbox is unavailable, and the Codex runtime and the
# browser worker refuse to start.
def test_without_bubblewrap_nothing_sandboxed_starts(monkeypatch, tmp_path):
    import shutil

    from harness.specialists import browser
    from harness.subscription import codex_runtime

    real = shutil.which
    monkeypatch.setattr(shutil, "which", lambda n, *a, **k: None if n == "bwrap"
                        else real(n, *a, **k))
    ok, why = sandbox.available()
    assert not ok and "bwrap" in why
    with pytest.raises(codex_runtime.RuntimeUnavailable, match="bubblewrap"):
        codex_runtime.jail_argv(["codex"], home=tmp_path, workdir=tmp_path, binary_dir=tmp_path)
    with pytest.raises(browser.BrowserError, match="bubblewrap"):
        browser.worker_argv(["true"], sandbox.Binds(), tmp_path)


# A bubblewrap that fails to create a namespace is no sandbox, with the reason.
def test_a_failing_bubblewrap_is_no_sandbox(monkeypatch, tmp_path):
    fake = tmp_path / "bin"
    fake.mkdir()
    (fake / "bwrap").write_text("#!/bin/sh\necho 'bwrap: setting up uid map: Permission denied' >&2"
                                "\nexit 1\n")
    (fake / "bwrap").chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake}{os.pathsep}{os.environ['PATH']}")
    ok, why = sandbox.available()
    assert not ok and "could not create a namespace" in why and "uid map" in why


# The browser sandbox is refused where the host's view cannot be narrowed,
# with the declared reason.
def test_the_browser_sandbox_is_refused_where_the_host_cannot_be_narrowed(monkeypatch, tmp_path):
    from harness.specialists import browser

    monkeypatch.setattr(host_view, "refusal", lambda environ=None: "git is outside: declare it")
    with pytest.raises(browser.BrowserError, match="declare it"):
        browser.worker_argv(["true"], sandbox.Binds(), tmp_path)


# The browser worker's own check: outside its sandbox (no PID 1 bubblewrap, a
# network) it answers why (exit 3) and starts no application.
def test_the_browser_worker_starts_nothing_outside_its_sandbox(tmp_path):
    from harness.specialists import browser

    marker = tmp_path / "started"
    cfg = {"app_dir": str(tmp_path), "artifacts": str(tmp_path),
           "services": [{"name": "app", "start": f"touch {marker}", "port": 9017}]}
    p = subprocess.run([sys.executable, "-I", str(browser.WORKER), json.dumps(cfg)],
                       capture_output=True, text=True, timeout=60, check=False,
                       env={**os.environ, sandbox.MARKER: "1"}, stdin=subprocess.DEVNULL)
    assert p.returncode == 3, p.stderr
    said = json.loads(p.stdout.strip().splitlines()[0])
    assert said["ready"] is False and "not confined" in said["error"], said
    assert "PID 1" in said["error"] and "network" in said["error"]
    assert not marker.exists()


# ------------------------------------------------------------------ the host's view

# Boundary: the host's view. A basic tool outside the system places (a git
# first on PATH elsewhere, as on a Nix host) makes the sandbox unavailable with
# how to declare it, and supervised runs are refused; once declared, the whole
# root is shown and said.
def test_a_host_needing_the_whole_root_is_refused_unless_it_was_declared(monkeypatch, tmp_path):
    fake = tmp_path / "nix" / "bin"
    fake.mkdir(parents=True)
    (fake / "git").write_text("#!/bin/sh\nexit 0\n")
    (fake / "git").chmod(0o755)
    monkeypatch.setattr(os, "defpath", "")
    monkeypatch.setenv("PATH", f"{fake}{os.pathsep}/usr/bin:/bin")
    monkeypatch.delenv(host_view.WHOLE_ROOT_ENV, raising=False)
    why = host_view.refusal()
    assert str(fake / "git") in why and host_view.WHOLE_ROOT_ENV in why, why
    assert host_view.view().fallback == ""
    ok, said = sandbox.available()
    assert not ok and said == why
    with pytest.raises(ConfinementRefused, match="cannot be narrowed"):
        sandbox.run_supervised(["true"], sandbox.Binds(), cwd=tmp_path)
    monkeypatch.setenv(host_view.WHOLE_ROOT_ENV, "a Nix host")
    assert host_view.refusal() == ""
    assert host_view.view().fallback.startswith(f"{host_view.WHOLE_ROOT_ENV} is set (a Nix host")


# ------------------------------------------------------------------ git in agent-written trees

# Runs git in `repo` with no global config and returns its stripped stdout;
# raises CalledProcessError on failure.
def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True,
                          text=True, env={**os.environ, "GIT_CONFIG_GLOBAL": os.devnull}
                          ).stdout.strip()


# Creates a repository with two commits whose agent-writable config names
# commands (an external diff, a text conversion, a clean filter and an
# fsmonitor), each leaving a mark; returns it, both commits and the mark path.
def _trapped_repo(tmp_path: Path) -> tuple[Path, str, str, Path]:
    repo = tmp_path / "copy"
    repo.mkdir()
    mark = tmp_path / "trap-ran"
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "t")
    (repo / "app.py").write_text("VALUE = 1\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    base = _git(repo, "rev-parse", "HEAD")
    (repo / "app.py").write_text("VALUE = 2\n")
    _git(repo, "commit", "-qam", "change")
    commit = _git(repo, "rev-parse", "HEAD")
    trap = f"sh -c 'touch {mark}; cat' #"
    for key, value in (("diff.external", f"sh -c 'touch {mark}' #"),
                       ("diff.trap.textconv", trap), ("filter.trap.clean", trap),
                       ("core.fsmonitor", f"sh -c 'touch {mark}' #")):
        _git(repo, "config", key, value)
    (repo / ".git" / "info" / "attributes").write_text("* diff=trap filter=trap\n")
    return repo, base, commit, mark


# Boundary: the UI's reads of an agent-written repository. execution_evidence
# (run on the host, outside every sandbox) reads the candidate's change, file
# content and object without running any command the config names.
def test_the_ui_reads_an_agent_written_repository_without_running_its_commands(tmp_path):
    from harness.decide import execution_evidence as xe

    repo, base, commit, mark = _trapped_repo(tmp_path)
    build = types.SimpleNamespace(worktree_path=str(repo), commit_sha=commit, base_ref=base)
    files, patch = xe.candidate_change([], build)
    assert files == ["app.py"] and "+VALUE = 2" in patch, (files, patch)
    assert xe._content(str(repo), commit, "app.py") not in (None, "absent")
    assert xe._object(str(repo), commit, "app.py") not in (None, "absent")
    assert not mark.exists()


# Boundary: the test engineer's worktree. engine reads its changes and head
# with git confined, so a clean filter the repository names cannot run in the
# orchestrator.
@needs_landlock
def test_the_test_engineers_worktree_is_read_with_git_confined(tmp_path):
    from harness.specialists import engine

    repo, base, _commit, mark = _trapped_repo(tmp_path)
    (repo / "app.py").write_text("VALUE = 3\n")
    (repo / "new_test.py").write_text("def test(): pass\n")
    assert engine._changed_since(repo, base) == ["app.py", "new_test.py"]
    added, changed = engine._changes(repo, base)
    assert added == ["new_test.py"] and changed == ["app.py"]
    assert not mark.exists()
    assert engine._head(repo) == _git(repo, "rev-parse", "HEAD")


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
    assert proc.stdout.strip() == "confined" and (work / "ok").read_text() == "1"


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
    (hidden / "secret").write_text("SECRET")
    place = tmp_path / "place"
    place.mkdir()
    (tmp_path / "zlink").symlink_to(place)
    proc = subprocess.run([sys.executable, "-c", SWAPPED, str(hidden), str(place),
                           str(tmp_path / "zlink")],
                          capture_output=True, text=True, timeout=60, cwd=ROOT, check=False,
                          env={**os.environ, "PYTHONPATH": str(ROOT)})
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "[1] ['PermissionError', 'PermissionError', 'PermissionError']"
