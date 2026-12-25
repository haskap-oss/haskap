# tests/infra/test_other_systems_weekly.py
# Purpose: The weekly Mac and Windows check (.github/workflows/other-systems-weekly.yml): that it
#   calls the workflows a pull request runs rather than copies of them, reads only, publishes
#   nothing and cancels nothing of theirs, and that its summary (scripts/other_systems_weekly.py)
#   names the system and the step of each failure and fails with it.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
import yaml

from scripts import other_systems_weekly as weekly

FLOWS = Path(__file__).resolve().parents[2] / ".github" / "workflows"


# Returns: Workflow file ``name``, its triggers under "on" (YAML 1.1 reads that key as True).
def _flow(name: str) -> dict:
    d = yaml.safe_load((FLOWS / name).read_text(encoding="utf-8"))
    return {**d, "on": d[True]}


WEEKLY = _flow("other-systems-weekly.yml")
CALLED = {k: _flow(Path(j["uses"]).name) for k, j in WEEKLY["jobs"].items() if "uses" in j}


def test_it_calls_the_workflows_that_check_a_pull_request():
    assert set(WEEKLY["on"]) == {"schedule", "workflow_dispatch"}
    assert re.fullmatch(r"\d+ \d+ \* \* \d", WEEKLY["on"]["schedule"][0]["cron"])
    assert {Path(j["uses"]).name for j in WEEKLY["jobs"].values() if "uses" in j} == {
        "desktop-build.yml", "macos-native.yml", "linux-vm-desktops.yml"}
    for name, flow in CALLED.items():
        assert {"workflow_call", "workflow_dispatch", "pull_request"} <= set(flow["on"]), name
        given = (flow["on"]["workflow_call"] or {}).get("inputs") or {}
        assert set(WEEKLY["jobs"][name].get("with") or {}) <= set(given), name


# It may read the code, and its last job this run's own jobs; no called workflow asks for more
# (GitHub refuses one that does), and none keeps a package for it or is given a secret.
def test_it_reads_only_and_publishes_nothing():
    assert WEEKLY["permissions"] == {"contents": "read"}
    assert WEEKLY["jobs"]["summary"]["permissions"] == {"contents": "read", "actions": "read"}
    assert "secrets" not in json.dumps(WEEKLY["jobs"])
    for name, flow in CALLED.items():
        assert flow["permissions"] == {"contents": "read"}, name
        for job in flow["jobs"].values():
            assert "permissions" not in job
            for step in job["steps"]:
                if "upload-artifact" in step.get("uses", ""):
                    assert step["if"] == "${{ !inputs.check_only }}", name
    assert WEEKLY["jobs"]["packages"]["with"] == {"check_only": True}


# A called workflow's concurrency group is worked out with the caller's name and branch, so with
# its own name in it a weekly run and a push's never cancel each other.
def test_it_and_a_push_never_cancel_each_other():
    groups = [f["concurrency"]["group"] for f in CALLED.values()]
    assert all("${{ github.workflow }}" in g for g in groups)
    assert len({*groups, WEEKLY["concurrency"]["group"]}) == len(groups) + 1


def test_its_last_job_waits_for_every_other_and_always_runs():
    last = WEEKLY["jobs"]["summary"]
    assert set(last["needs"]) == set(WEEKLY["jobs"]) - {"summary"} and last["if"] == "always()"
    for step in last["steps"]:
        assert "uses" not in step or re.search(r"@[0-9a-f]{40}$", step["uses"])
    assert "scripts/other_systems_weekly.py" in last["steps"][-1]["run"]


# Every runner the called workflows use is a system the summary names in words.
def test_the_summary_knows_every_runner():
    for flow in CALLED.values():
        for job in flow["jobs"].values():
            rows = (job.get("strategy") or {}).get("matrix", {}).get("include") or [{}]
            for label in {r.get("runner", job["runs-on"]) for r in rows}:
                assert weekly.system({"labels": [label]}) != label


# Returns: One job as GitHub gives it.
def _job(name: str, runner: str, how: str = "success", step: str = "") -> dict:
    return {"name": name, "labels": [runner], "conclusion": how, "html_url": "https://x/" + runner,
            "steps": [{"name": "Set up job", "conclusion": "success"},
                      *([{"name": step, "conclusion": how}] if step else []),
                      {"name": "Later", "conclusion": "skipped"}]}


GOOD = [_job("Desktop apps / desktop (windows-latest)", "windows-latest"),
        _job("Linux VM / programs (macos-latest)", "macos-latest"),
        {"name": "What passed and what did not", "labels": ["ubuntu-latest"], "conclusion": None}]


# Runs the script on ``jobs``. Returns: (exit code, its page, what it printed).
def _run(tmp_path, monkeypatch, capsys, jobs, needs):
    (tmp_path / "jobs.json").write_text(json.dumps([{"jobs": jobs[:1]}, {"jobs": jobs[1:]}]))
    monkeypatch.setenv("NEEDS", json.dumps({k: {"result": v} for k, v in needs.items()}))
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "page.md"))
    code = weekly.main([str(tmp_path / "jobs.json")])
    return code, (tmp_path / "page.md").read_text(encoding="utf-8"), capsys.readouterr().out


def test_a_week_that_passed_says_so(tmp_path, monkeypatch, capsys):
    code, text, out = _run(tmp_path, monkeypatch, capsys, GOOD, {"packages": "success"})
    assert code == 0 and "Everything passed" in text and out == ""
    assert "Windows (x64)" in text and "Mac (Apple silicon)" in text and "Linux |" not in text


def test_a_failure_names_its_system_and_step_first(tmp_path, monkeypatch, capsys):
    bad = _job("Native Mac runtime / macOS x86-64", "macos-15-intel", "failure", "Runtime tests")
    late = _job("Linux VM / windows-vm", "windows-11-arm", "cancelled", "Programs share it")
    code, text, out = _run(tmp_path, monkeypatch, capsys, [*GOOD, bad, late], {"mac": "failure"})
    assert code == 1 and "does not work: Windows on Arm, Mac (Intel)." in text
    rows = [x for x in text.splitlines() if x.startswith("| ")][2:]
    assert "failed at “Runtime tests”" in rows[1] and "https://x/macos-15-intel" in rows[1]
    assert "was stopped at “Programs share it”" in rows[0] and "passed" in rows[2]
    assert "::error title=Mac (Intel)::Native Mac runtime / macOS x86-64 failed at" in out


# A called workflow GitHub could not start, or an answer it did not give, is never a pass.
@pytest.mark.parametrize(("jobs", "needs", "said"), [
    ([], {"vm": "failure"}, "vm ended as failure"), ([], {}, "gave no list"),
    (GOOD[:1], {"packages": "success", "vm": "failure"}, "vm ended as failure")])
def test_nothing_named_is_not_a_pass(tmp_path, monkeypatch, capsys, jobs, needs, said):
    code, text, out = _run(tmp_path, monkeypatch, capsys, jobs, needs)
    assert code == 1 and said in out and "does not work" in text and said.split()[0] in text
