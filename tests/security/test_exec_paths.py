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
import subprocess
import sys
from pathlib import Path

import pytest

from harness.runtime import confine, confine_check, untrusted
from harness.runtime.confine_check import ConfinementRefused

needs_landlock = pytest.mark.skipif(confine.abi() < 6, reason="Landlock ABI below 6 here")


# Boundary: the connection supervisor. With seccomp user notification
# unavailable, every kind of check refuses to start (ConfinementRefused) and
# its command never runs.
@pytest.mark.skipif(sys.platform == "win32",
                    reason="the connection supervisor is seccomp user notification (Linux); "
                           "Windows' jail reaches no network but its own way out "
                           "(tests/native_runtime/test_windows_jail.py, "
                           "test_no_network_means_no_way_out_and_no_capability)")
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
    (repo / "a.txt").write_bytes(b"blob bytes\n")   # bytes: Windows' text mode writes CRLF
    _git(repo, "add", "a.txt")
    _git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "c")
    return repo


# Boundary: export_tree. Exporting a commit runs none of the copy's filters
# (configured through core.attributesFile and info/attributes); control: a
# checkout through the copy's own git directory runs the filter.
def test_exporting_a_commit_from_the_working_copy_runs_none_of_its_filters(tmp_path):
    from harness.runtime import git_ops, host_git

    repo = _copy(tmp_path)
    mark = tmp_path / "MARK"
    # (git runs a filter with sh, Git for Windows' too, which reads a backslash as an escape.)
    _git(repo, "config", "filter.x.smudge", f"touch {mark.as_posix()}; cat")
    _git(repo, "config", "core.attributesFile", str(tmp_path / "attrs"))
    (tmp_path / "attrs").write_text("* filter=x\n", encoding="utf-8")
    (repo / ".git" / "info").mkdir(exist_ok=True)
    (repo / ".git" / "info" / "attributes").write_text("* filter=x\n", encoding="utf-8")
    sha = _git(repo, "rev-parse", "HEAD").strip()
    out = git_ops.export_tree(repo / ".git", sha, tmp_path / "out")
    assert (out / "a.txt").read_bytes() == b"blob bytes\n"
    assert not mark.exists(), "the copy's filter ran in the orchestrator"
    # Control: a checkout through the copy's own git directory runs it.
    host_git.run(repo, "checkout-index", "--all", "--force", "--prefix",
                 f"{tmp_path / 'direct'}/")
    assert mark.exists()


# ------------------------------------------------------------ workers left running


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


