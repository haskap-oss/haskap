# tests/entries/test_strix_by_project.py
# Purpose: Strix's runs are each project's own (adapters/strix_adapter/kept_by_project.py): a run that made none has no
#   findings of another's, two at once each have their own, and a name in the task leads to no other folder. Those made
#   while every project's were together are a project's when no other had a run, or once the person says so. Strix's own process says which
#   run is this one's (shim/haskap_strix.py).
# Used by: pytest. Strix itself is asked where it is installed.

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from adapters.strix_adapter import kept_by_project, runner
from harness.entries import (
    homes,
    install,
    pack_kept,
    project_homes,
    project_names,
    registry,
)
from harness.entries.contract import RunContext

FOUND = {"version": "2.1.0", "runs": [{"tool": {"driver": {"name": "Strix"}}, "results": [
    {"ruleId": "theirs", "level": "error", "message": {"text": "the other run's finding"}}]}]}


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(homes, "home", lambda _i: tmp_path / "home")
    return tmp_path / "home"


# Returns: A run of Strix's named ``name`` in ``folder``, with that finding.
def _a_run(folder: Path, name: str) -> Path:
    at = folder / kept_by_project.KEPT / name
    (at / ".state").mkdir(parents=True)
    (at / ".state" / "agents.json").write_text("{}", encoding="utf-8")
    (at / "run.json").write_text(json.dumps({"run_name": name}), encoding="utf-8")
    (at / "findings.sarif").write_text(json.dumps(FOUND), encoding="utf-8")
    return at


def _ctx(tmp_path, text: str, project: str = "one-1", point: str = "test") -> RunContext:
    e = registry.get("strix")
    at = tmp_path / f"run-of-{project}"
    for d in ("ws", "out", "scratch"):
        (at / d).mkdir(parents=True, exist_ok=True)
    (at / "target.md").write_text(text, encoding="utf-8")
    return RunContext(entry=e, entry_point=next(p for p in e.manifest.entry_points if p.id == point),
                      install_dir=tmp_path / "inst", workspace=at / "ws", outputs_dir=at / "out", scratch=at / "scratch",
                      inputs={"target": at / "target.md"}, connection="api_key", model="openai/gpt-5.5", proxy_port=1,
                      proxy_token="hx-x", project=project)


@pytest.mark.parametrize("said", [None, "", "../strix_runs/theirs", "never-made"])
def test_a_run_that_made_none_has_no_other_ones_findings(tmp_path, home, said):
    ctx = _ctx(tmp_path, "https://app.example\n")
    plan = runner.RUNNER.prepare(ctx)
    _a_run(plan.chdir.parent, "theirs")
    if said is not None:
        Path(plan.env["HASKAP_STRIX_RUN"]).write_text(said, encoding="utf-8")
    got = runner.RUNNER.interpret(ctx, 1, (), ())
    assert got.status == "failed" and not list(ctx.outputs_dir.rglob("*.sarif*"))


def test_two_at_once_have_their_own_findings(tmp_path, home):
    ctx = _ctx(tmp_path, "https://app.example\n")
    plan = runner.RUNNER.prepare(ctx)
    mine = _a_run(plan.chdir.parent, "mine")
    (mine / "findings.sarif").write_text(json.dumps({**FOUND, "runs": [{**FOUND["runs"][0], "results": []}]}))
    _a_run(plan.chdir.parent, "theirs")
    Path(plan.env["HASKAP_STRIX_RUN"]).write_text("mine", encoding="utf-8")
    runner.RUNNER.interpret(ctx, 0, (), ())
    assert json.loads((ctx.outputs_dir / "findings.sarif.json").read_text())["runs"][0]["results"] == []


@pytest.mark.parametrize(("text", "point"), [("Go on.\nstrix: --resume ../../two-2/runs/strix_runs/theirs\n", "test"),
                                             ("strix: --resume=..\n", "test"), ("run: ../theirs\n", "view")])
def test_a_name_in_the_task_leads_to_no_other_folder(tmp_path, home, text, point):
    _a_run(pack_kept.folder(registry.get("strix"), "two-2"), "theirs")
    with pytest.raises(ValueError, match="is not the name of a run"):
        runner.RUNNER.prepare(_ctx(tmp_path, text, point=point))


def test_one_made_before_is_the_only_projects_or_waits_for_the_persons_yes(tmp_path, home, monkeypatch):
    _a_run(home, "old")
    entry, on = registry.get("strix"), {"one-1"}
    monkeypatch.setattr(project_names, "worked_on", lambda _entry, began=False: on)
    (said,) = pack_kept.before(entry, "one-1", None)
    assert "was copied to this one" in said and pack_kept.before(entry, "one-1", None) == []
    plan = runner.RUNNER.prepare(_ctx(tmp_path, "run: old\n", point="view"))
    assert "old" in plan.argv and (plan.chdir if plan.chdir.name == "runs" else pack_kept.folder(
        entry, "one-1") / "runs").joinpath("strix_runs/old/.state/agents.json").is_file()
    # Another project begins with none, as one of any project may be among them.
    on.add("two-2")
    (said,) = pack_kept.before(entry, "two-2", None)
    assert "begins with nothing" in said
    with pytest.raises(ValueError, match="no run of Strix's on this project"):
        runner.RUNNER.prepare(_ctx(tmp_path, "", "two-2", "view"))
    project_homes.use(entry, "two-2")
    assert "old" in runner.RUNNER.prepare(_ctx(tmp_path, "run: old\n", "two-2", "view")).argv


@pytest.mark.skipif(install.installed(registry.get("strix")) is None, reason="Strix is not installed here")
def test_strix_itself_names_the_run_it_makes_and_the_one_it_goes_on_with(tmp_path):
    e = registry.get("strix")
    asked = """
import argparse, os, sys
sys.path.insert(0, sys.argv[1])
import haskap_strix, strix.interface.main
haskap_strix.noted_run()
import strix.interface.tui.runtime as tui
main = sys.modules['strix.interface.main']
args = argparse.Namespace(resume=None, targets_info=[], scope_mode='auto', diff_base=None, non_interactive=True, instruction='x')
for ask in (main, tui):
    args.resume = None
    try:
        ask.prepare_run(args)
    except Exception as exc:
        print(type(exc).__name__, exc, file=sys.stderr)
    assert open(os.environ['HASKAP_STRIX_RUN']).read() == args.run_name, args
    args.resume = 'kept-one'
    ask.prepare_run(args)
    assert open(os.environ['HASKAP_STRIX_RUN']).read() == 'kept-one'
"""
    got = subprocess.run(
        [str(install.venv_python(install.installed(e) / "venv")), "-c", asked, str(runner.SHIM)], cwd=tmp_path,
        env={"HOME": str(tmp_path), "PYTHONPATH": str(e.source_dir), "PYTHONDONTWRITEBYTECODE": "1", "PATH": "/usr/bin",
             "HASKAP_STRIX_RUN": str(tmp_path / "named"), "STRIX_TELEMETRY": "off"},
        capture_output=True, text=True, timeout=120, check=False)
    assert got.returncode == 0, got.stderr
