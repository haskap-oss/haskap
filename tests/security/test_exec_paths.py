# tests/security/test_exec_paths.py
# Purpose: Checks the places where Haskap starts processes, one negative test
#   per bypass class, against planted stand-ins only.
# Used by: pytest (scripts/run_tests.py collects it);
#   its _ui_state helper is also imported by the _UI program it starts.
#
# - Checks (the target's tests, Haskap's re-runs and installs, all code an agent
#   wrote or chose): each kind runs with the network untrusted.NETWORK names,
#   tested at the real boundary in tests/security/test_check_network.py; here,
#   none of them starts without its connection supervisor.
# - Repository content must not run a command in the orchestrator: the SDK's
#   file-based sub-agent discovery must not run git on the workspace (a
#   core.fsmonitor would run), and export_tree must not use the working copy's
#   own config and info/attributes (a smudge filter would run). Lazy fetches
#   from a "promisor" remote and every other command a copy can name are
#   covered in tests/security/test_platform_process.py.
# - Workers must not be left running: a terminal's background job ends with a
#   shell that ends with `exit` (as the SDK closes it), a stopped run that hangs
#   is killed, a turn of Haskap ends with a UI killed outright, and a run is
#   not resumed while its own process is still stopping.

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from harness.runtime import confine, confine_check, run_control, untrusted
from harness.runtime.confine_check import ConfinementRefused

needs_landlock = pytest.mark.skipif(confine.abi() < 6, reason="Landlock ABI below 6 here")


# Boundary: the connection supervisor. With seccomp user notification
# unavailable, every kind of check refuses to start (ConfinementRefused) and
# its command never runs.
@pytest.mark.parametrize("kind", sorted(untrusted.NETWORK))
def test_every_kind_of_check_refuses_without_seccomp_notification(monkeypatch, tmp_path, kind):
    # Every kind runs under the connection supervisor, none included.
    monkeypatch.setattr(confine_check, "notify_available", lambda: False)
    marker = tmp_path / "ran"
    with pytest.raises(ConfinementRefused, match="user notification"):
        untrusted.run(["/bin/sh", "-c", f"touch {marker}"], kind=kind, cwd=tmp_path)
    assert not marker.exists()


# A confinement mode that names no network is refused by confine.py, so the
# run's start-up probe reports it and gives no summary.
@needs_landlock
def test_the_runs_probe_refuses_a_confinement_that_names_no_network(monkeypatch):
    # The shared network, unchecked, is not a mode: confine.py refuses it, and so
    # does the run's probe.
    monkeypatch.setattr(confine_check, "_MODES", (("unnamed", []), *confine_check._MODES))
    summary, problems = confine_check.probe()
    assert summary == "" and any(p.startswith("unnamed: the confined probe did not run")
                                 and "no network was named" in p for p in problems), problems


# ------------------------------------------------------------ repository content

# Runs git in `repo` with no global or system config and returns its stdout;
# raises CalledProcessError on failure.
def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True,
                          text=True, env={**os.environ, "GIT_CONFIG_GLOBAL": os.devnull,
                                          "GIT_CONFIG_NOSYSTEM": "1"}).stdout


# Creates a working copy as an agent leaves it (one commit, a .git builders can
# write) and returns its path.
def _copy(tmp_path: Path) -> Path:
    repo = tmp_path / "copy"
    repo.mkdir(parents=True)
    _git(repo, "init", "-q")
    (repo / "a.txt").write_text("blob bytes\n")
    _git(repo, "add", "a.txt")
    _git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "c")
    return repo


# Boundary: SDK sub-agent discovery. With a core.fsmonitor trap and a planted
# file agent in the workspace, Haskap's discovery-off agent becomes ready and
# the trap does not run; control: the SDK's own discovery runs it (and, since
# SDK 1.63, skips the planted agent with a warning instead of refusing to start).
def test_sdk_file_agents_in_the_workspace_run_no_git(tmp_path):
    import openhands.sdk.conversation.impl.local_conversation as local
    from openhands.sdk import LLM, Agent
    from openhands.sdk.subagent import registry
    from pydantic import SecretStr

    from harness.agents import roles  # noqa: F401 - applies _sdk_discovery_off

    # Returns "ready" when the conversation's agent starts in `workspace`, else
    # "refused: <reason>".
    def ready(workspace: Path) -> str:
        conv = local.LocalConversation(
            agent=Agent(llm=LLM(model="openai/standin", api_key=SecretStr("x"), usage_id="x"),
                        tools=[]),
            workspace=str(workspace), persistence_dir=str(workspace.parent / "p"),
            visualizer=None)
        try:
            conv._ensure_agent_ready()
            return "ready"
        except ValueError as exc:
            return f"refused: {exc}"

    repo = _copy(tmp_path)
    mark = tmp_path / "MARK"
    _git(repo, "config", "core.fsmonitor", f"touch {mark}; false")
    (repo / ".agents" / "agents").mkdir(parents=True)
    (repo / ".agents" / "agents" / "planted.md").write_text(
        "---\nname: planted\ndescription: planted\nskills:\n  - none-such\n---\nx\n")
    assert ready(repo) == "ready"
    assert not mark.exists(), "the workspace's git config ran a command in the orchestrator"
    # Control: the SDK's own discovery runs it (and skips the planted agent).
    own = local.register_file_agents
    try:
        local.register_file_agents = registry.register_file_agents
        assert ready(repo) == "ready"
    finally:
        local.register_file_agents = own
    assert mark.exists()


# Boundary: export_tree. Exporting a commit runs none of the copy's filters
# (configured through core.attributesFile and info/attributes); control: a
# checkout through the copy's own git directory runs the filter.
def test_exporting_a_commit_from_the_working_copy_runs_none_of_its_filters(tmp_path):
    from harness.runtime import git_ops, host_git

    repo = _copy(tmp_path)
    mark = tmp_path / "MARK"
    _git(repo, "config", "filter.x.smudge", f"touch {mark}; cat")
    _git(repo, "config", "core.attributesFile", str(tmp_path / "attrs"))
    (tmp_path / "attrs").write_text("* filter=x\n")
    (repo / ".git" / "info").mkdir(exist_ok=True)
    (repo / ".git" / "info" / "attributes").write_text("* filter=x\n")
    sha = _git(repo, "rev-parse", "HEAD").strip()
    out = git_ops.export_tree(repo / ".git", sha, tmp_path / "out")
    assert (out / "a.txt").read_bytes() == b"blob bytes\n"
    assert not mark.exists(), "the copy's filter ran in the orchestrator"
    # Control: a checkout through the copy's own git directory runs it.
    host_git.run(repo, "checkout-index", "--all", "--force", "--prefix",
                 f"{tmp_path / 'direct'}/")
    assert mark.exists()


# ------------------------------------------------------------ workers left running

# Returns True when the pid is gone or a zombie within `seconds`.
def _gone(pid: int, seconds: float = 10.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            with open(f"/proc/{pid}/stat") as f:
                if f.read().rpartition(")")[2].split()[0] == "Z":
                    return True
        except OSError:
            return True
        time.sleep(0.05)
    return False


# Boundary: terminal background jobs. A setsid background job started from the
# confined interactive shell (network open or none) ends when the shell exits
# with `exit`, and never runs its later step.
@needs_landlock
@pytest.mark.parametrize("net", ["open", "none"])
def test_a_terminals_background_job_ends_with_a_shell_that_exits(tmp_path, net):
    from harness.agents.confined_tools import CONFINED_SHELL

    work = tmp_path / "w"
    work.mkdir()
    env = {"PATH": os.environ["PATH"], "TERM": "xterm", "HOME": str(work),
           confine.ENV_NET: net, confine.ENV_WRITE: str(work),
           "HASKAP_CONFINE_PYTHON": sys.executable, "HASKAP_CONFINE_PY": str(confine.CONFINE_PY),
           "HASKAP_CONFINE_SHELL": "/bin/bash"}
    owner, term = os.openpty()
    proc = subprocess.Popen([str(CONFINED_SHELL), "-i"], stdin=term, stdout=term, stderr=term,
                            env=env, cwd=work, start_new_session=True)
    os.close(term)
    try:
        time.sleep(1.0)
        os.write(owner, b"nohup setsid sh -c 'echo $$ > bg.pid; while [ ! -e release ]; "
                        b"do sleep 0.1; done; touch late' >/dev/null 2>&1 &\n")
        deadline = time.monotonic() + 30
        while not (work / "bg.pid").exists() or not (work / "bg.pid").read_text().strip():
            assert time.monotonic() < deadline, "the background job never started"
            time.sleep(0.05)
        bg = int((work / "bg.pid").read_text())
        os.write(owner, b"exit\n")
        assert proc.wait(timeout=20) == 0
        assert _gone(bg), "the background job outlived its terminal"
        (work / "release").touch()
        time.sleep(0.5)
        assert not (work / "late").exists()
    finally:
        if proc.poll() is None:
            proc.kill()
        os.close(owner)
        (work / "release").touch()


# Returns the UI server module and a UIState on config/pipeline.yaml with runs
# and tickets under tmp_path.
def _ui_state(tmp_path):
    from harness.config import load_config
    from harness.ui import server

    root = Path(__file__).resolve().parents[2]
    config = load_config(root / "config/pipeline.yaml").model_copy(
        update={"runs_root": tmp_path / "runs"})
    return server, server.UIState(config=config, config_path=root / "config/pipeline.yaml",
                                  tickets_root=tmp_path / "tickets")


_UI = r"""
import sys, time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from tests.security.test_exec_paths import _ui_state
server, state = _ui_state(Path(sys.argv[2]))
import subprocess
argv = server._dies_with_this_thread(["/bin/sh", "-c", f"echo $$ > {sys.argv[2]}/turn.pid; exec sleep 120"])
state.spawn(argv, stdin=subprocess.DEVNULL).wait()
"""


# Boundary: a child a UI starts wrapped to die with it (server._dies_with_this_thread, the
# wrapper its agent children had: Designer's drafting call, until M13 S5 also Haskap
# `spec-turn`). One started by a UI process that is then killed outright ends with it.
def test_a_planner_turn_ends_with_a_ui_killed_outright(tmp_path):
    root = Path(__file__).resolve().parents[2]
    ui = subprocess.Popen([sys.executable, "-c", _UI, str(root), str(tmp_path)], cwd=root,
                          stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    pid_file = tmp_path / "turn.pid"
    turn_ident = None
    try:
        deadline = time.monotonic() + 60
        while not (pid_file.exists() and pid_file.read_text().strip()):
            assert ui.poll() is None, ui.stderr.read()
            assert time.monotonic() < deadline, "the turn never started"
            time.sleep(0.05)
        turn = int(pid_file.read_text())
        turn_ident = run_control.identify(turn)       # its start time: the cleanup reaches only it
        ui.kill()
        ui.wait(timeout=10)
        assert _gone(turn), "the planner's turn outlived the UI"
    finally:
        if ui.poll() is None:
            ui.kill()
        if turn_ident is not None:
            run_control.send(turn_ident, signal.SIGKILL)
