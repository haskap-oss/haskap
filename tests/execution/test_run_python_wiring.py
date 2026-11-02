# tests/execution/test_run_python_wiring.py
# Purpose: Checks how a run's stages use the run's own Python environment
#   (harness.runtime.run_python) through the real make_stages closure and run_traced_role.
# Used by: pytest (scripts/run_tests.py collects it).
# With a package index stand-in: a candidate's declared dependency is installed before its
# suite runs, so a suite that imports it passes at the gate, and what a call installed is
# recorded under the call's label. The sandbox, the agents' terminals and the isolation
# between runs are covered in tests/security/test_run_python_env.py.

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from pathlib import Path

import pytest

from harness.agents import sdk_stages
from harness.agents.schemas import BuilderOut
from harness.agents.sdk_stages import make_stages
from harness.models import Approach, Role, Ticket
from harness.record.audit import AuditLog
from harness.runtime import confine, run_python, terminal_net, toolchains
from tests.support.pypi_standin import Index

pytestmark = pytest.mark.skipif(confine.abi() < 1 or toolchains.uv() is None,
                                reason="no Landlock or uv here")
TICKET = Ticket(id="T-1", problem="p", expected_files=("src/app.py",), definition_of_done="d")
APPROACH = Approach(id="A0", summary="s", tradeoffs="t")


# Minimal stand-in for the conversation a role call returns; no agent attached.
class _Conversation:
    agent = None


# Runs git in `cwd`, raising CalledProcessError on failure.
def _git(cwd, *args):
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True)


# Provides a run's Python environment under tmp_path, made with run_python.ensure against
# a package index stand-in serving tinypkg and tinypkg3 (HASKAP_PYTHON_INDEX).
# Returns: dict with the environment folder (`place`), the run's AuditLog and the Index.
@pytest.fixture
def env(tmp_path, monkeypatch):
    place = tmp_path / "run-envs" / "r"
    for sub in ("venv", "cache", "scratch", "browsers"):
        (place / sub).mkdir(parents=True)
    monkeypatch.setenv(run_python.ENV, str(place))
    with Index(tmp_path / "index", ["tinypkg", "tinypkg3"]) as idx:
        monkeypatch.setenv("HASKAP_PYTHON_INDEX", idx.url)
        audit = AuditLog(tmp_path / "runs", "r")
        assert run_python.ensure(audit) is not None
        yield {"place": place, "audit": audit, "index": idx}


# Returns: the decoded audit-log records whose `event` is `name`, in file order.
def _events(audit, name):
    return [json.loads(line) for line in Path(audit.path).read_text().splitlines()
            if line.strip() and json.loads(line)["event"] == name]


# A dependency the builder declares in requirements.txt is installed into the run's environment
# before the gate runs the candidate's suite, even when the configured command names Haskap's
# absolute base interpreter; the install and the change are recorded.
def test_a_candidates_declared_dependency_is_installed_before_its_suite(config, tmp_path,
                                                                       env, monkeypatch):
    repo = tmp_path / "proj"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "app.py").write_text("VALUE = 'base'\n")
    _git(tmp_path, "init", "-q", str(repo))
    _git(repo, "config", "user.email", "t@t.t")
    _git(repo, "config", "user.name", "t")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")

    # Stand-in builder: makes src/app.py import tinypkg3, declares it and adds a test that needs it.
    async def builder(*, span_ids=None, **kwargs):
        ws = kwargs["workspace"]
        (ws / "src" / "app.py").write_text("import tinypkg3\nVALUE = tinypkg3.VALUE\n")
        (ws / "requirements.txt").write_text("tinypkg3\n")
        (ws / "test_app.py").write_text(
            "from src.app import VALUE\n\ndef test_value():\n    assert VALUE == 'tinypkg3-ok'\n")
        return BuilderOut(implemented=True, what_changed="uses tinypkg3"), _Conversation()

    monkeypatch.setattr(sdk_stages, "run_traced_role", builder)
    cfg = config.model_copy(update={"repo_path": repo, "worktree_root": tmp_path / "wt",
                                    "snapshot_root": tmp_path / "snapshots",
                                    "test_command": f"{sys.executable} -m pytest -q"})
    stages = make_stages(config=cfg, config_path=tmp_path / "c.yaml", run_id="r",
                         audit=env["audit"], approaches=[APPROACH], ticket_id="T-1")
    build = asyncio.run(stages.build(TICKET, APPROACH, 1, "do it"))

    assert build.test_results.passed, build.test_results.summary
    inst = _events(env["audit"], "run_python_install")
    assert [(e["tree"], e["requested"], e["outcome"]) for e in inst] == [
        ("candidate", ["tinypkg3"], "installed")]
    assert inst[0]["candidate_id"]
    added = [e["added"] for e in _events(env["audit"], "run_python_changed")]
    assert added == [["tinypkg3==1.0"]]


# A package that appears during a role call is recorded as run_python_changed under the call's
# role and stage.
def test_what_a_call_installed_is_recorded_under_its_label(env, monkeypatch):
    site = next((env["place"] / "venv").glob("lib/python3*/site-packages"))

    # Stand-in role call that leaves tinypkg's dist-info in site-packages, as an install would.
    async def call(**kwargs):
        # What `uv pip install tinypkg` leaves: its dist-info folder.
        (site / "tinypkg-1.0.dist-info").mkdir()
        return BuilderOut(implemented=True, what_changed="x"), _Conversation()

    monkeypatch.setattr(sdk_stages, "_chained_call", call)
    asyncio.run(sdk_stages.run_traced_role(
        stage="test_design", tracer=None, ledger=None, audit=env["audit"],
        role=Role.TEST_ENGINEER, message="m"))
    rec = _events(env["audit"], "run_python_changed")
    assert [(e["by"], e["stage"], e["added"]) for e in rec] == [
        ("test_engineer", "test_design", ["tinypkg==1.0"])]


# A resume uses its tree's first run's environment folder and finds the environment and each
# call's scratch directory as they were; only run and resume get a folder.
def test_a_resume_continues_in_its_trees_environment_and_scratch(env, tmp_path, monkeypatch):
    from harness import cli

    monkeypatch.setenv("HASKAP_HOME", str(tmp_path / "home"))
    [place] = cli._python_place(cli.cmd_resume, "run-3", "run-1")
    assert place.name == "run-1" and place == run_python.place_for("run-1")
    assert cli._python_place(cli.cmd_run, "run-9", "run-9") == [run_python.place_for("run-9")]
    assert cli._python_place(cli.cmd_spec, "run-9", "run-9") == []

    key = "0f" * 16
    first = run_python.call_scratch(key)
    (Path(first.name) / "notes.txt").write_text("kept")
    first.cleanup()
    site = next((env["place"] / "venv").glob("lib/python3*/site-packages"))
    (site / "tinypkg-1.0.dist-info").mkdir()
    audit = AuditLog(tmp_path / "runs", "r2")
    assert run_python.ensure(audit) is not None
    [made] = _events(audit, "run_python")
    assert made["outcome"] == "continued"
    again = run_python.call_scratch(key)
    assert (Path(again.name) / "notes.txt").read_text() == "kept"
    assert run_python.packages(run_python.current())["tinypkg"] == "1.0"


# A browser an agent installs lands in the run's shared browsers folder, not the call's home,
# so the confined check that runs the candidate's tests finds it there, read-only.
def test_a_browser_an_agent_installs_is_the_one_its_checks_run_with(env, tmp_path):
    from harness.runtime import untrusted

    rp = run_python.current()
    (tmp_path / "call-home").mkdir()
    agent_env = run_python.terminal({"PATH": "/usr/bin:/bin", "HOME": str(tmp_path / "call-home")})
    where = agent_env["PLAYWRIGHT_BROWSERS_PATH"]
    assert where == str(env["place"] / "browsers")
    install = subprocess.run(
        confine.command(["/bin/sh", "-c", ('mkdir -p "$PLAYWRIGHT_BROWSERS_PATH/chromium-1" && '
                                           'echo installed > "$PLAYWRIGHT_BROWSERS_PATH/chromium-1/chrome"')],
                        [*rp.writable(), tmp_path / "call-home"]),
        env=agent_env, cwd=tmp_path, capture_output=True, text=True, check=False)
    assert install.returncode == 0, install.stderr
    work = tmp_path / "candidate"
    work.mkdir()
    check = untrusted.run('cat "$PLAYWRIGHT_BROWSERS_PATH/chromium-1/chrome" && '
                          '! touch "$PLAYWRIGHT_BROWSERS_PATH/x" 2>/dev/null', kind=untrusted.TESTS, cwd=work)
    assert check.returncode == 0 and check.stdout.strip() == "installed", (check.stdout, check.stderr)


# `python -m pip install` in the uv-made environment (which has no pip) installs through uv's
# pip into that environment.
def test_python_m_pip_in_the_runs_environment_is_uvs_pip(env, tmp_path):
    rp = run_python.current()
    home = tmp_path / "call-home"
    home.mkdir()
    agent_env = run_python.terminal({"PATH": "/usr/bin:/bin", "HOME": str(home)})
    done = subprocess.run(
        confine.command([str(rp.python), "-m", "pip", "install", "--disable-pip-version-check",
                         "tinypkg"], [*rp.writable(), home], net=confine.REGISTRIES,
                        proxy=terminal_net.proxy().url, indexes=terminal_net.loopback_indexes()),
        env=agent_env, cwd=tmp_path, capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr
    assert "tinypkg" in run_python.packages(rp)
    check = subprocess.run([str(rp.python), "-c", "import tinypkg, sys; print(tinypkg.VALUE)"],
                           capture_output=True, text=True, check=False)
    assert check.stdout.strip() == "tinypkg-ok", check.stderr
