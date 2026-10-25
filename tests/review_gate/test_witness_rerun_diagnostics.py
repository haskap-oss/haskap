# tests/review_gate/test_witness_rerun_diagnostics.py
# Purpose: Checks that an evidence re-run runs a `python -m pytest` witness under the
#   run's own interpreter and records how the runner ended (tests failed, collection
#   error, interrupted, usage error, signal, no tests, timeout, startup failure,
#   refused), with redacted output and the fuller log kept in the run's re-run log.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The tests drive real processes: the run's environment made with the pinned uv and a
# package index stand-in, the confined runner, and the real make_stages closure that
# writes the record. A witness that imports a package only the run's environment has
# must collect there, not fail to collect under Haskap's own interpreter.

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from harness.agents.sdk_stages import make_stages
from harness.decide import evidence as evidence_mod
from harness.decide import runner_end
from harness.decide.evidence import Evidence, rerun
from harness.models import Approach, EvidenceRecord, ReviewVerdict, Role, Verdict
from harness.record import events, rerun_logs
from harness.record.audit import AuditLog
from harness.runtime import confine, run_python, toolchains

PYTEST = f"{sys.executable} -m pytest -q"


# Runs `git -C cwd args...`. Errors: CalledProcessError when git fails.
def _git(cwd, *args):
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True)


# Initializes `r` as a git repository and commits its contents.
# Returns: the commit sha.
def _commit(r: Path) -> str:
    _git(r.parent, "init", "-q", str(r))
    _git(r, "config", "user.email", "t@t.t")
    _git(r, "config", "user.name", "t")
    _git(r, "add", "-A")
    _git(r, "commit", "-qm", "candidate")
    return subprocess.run(["git", "-C", str(r), "rev-parse", "HEAD"],
                          capture_output=True, text=True, check=True).stdout.strip()


# Builds the real stages for `repo` with candidate-a recorded at `sha`, writing to
# `audit` (a new AuditLog when not given). Returns: (stages, audit).
def _stages(config, repo, sha, tmp_path, audit=None):
    cfg = config.model_copy(update={"repo_path": repo, "snapshot_root": tmp_path / "snapshots"})
    audit = audit or AuditLog(tmp_path / "runs", "r")
    stages = make_stages(
        config=cfg, config_path=tmp_path / "c.yaml", run_id="r", audit=audit,
        approaches=[Approach(id="A0", summary="s", tradeoffs="t")], ticket_id="T-1",
        candidate_sha={"candidate-a": sha},
    )
    return stages, audit


# Returns a block verdict by `role` on candidate-a whose evidence is `command` and
# `source` at `test_path`.
def _block(*, command, source, test_path="workspace/test_w.py",
           role=Role.ARCHITECTURE_REVIEWER):
    return ReviewVerdict(
        role=role, verdict=Verdict.BLOCK, reasoning="r", model="m", family="f",
        diff_sha256="abc", candidate_id="candidate-a",
        evidence=EvidenceRecord(claim="c", test_path=test_path, command=command,
                                observed="o", test_source=source),
    )


# Returns the single evidence_rerun event in `audit`.
# Errors: AssertionError when there is not exactly one.
def _rerun_event(audit) -> events.EvidenceRerun:
    typed = [events.parse(e) for e in audit.entries()]
    reruns = [e for e in typed if isinstance(e, events.EvidenceRerun)]
    assert len(reruns) == 1, reruns
    return reruns[0]


# ------------------------------------------------ the run's own interpreter

needs_env = pytest.mark.skipif(confine.abi() < 1 or toolchains.uv() is None,
                               reason="no Landlock or uv here")


# Checks that a `python -m pytest` witness of a candidate importing a package
# installed only in the run's environment reproduces (exit 1, tests_failed) and the
# event names the run's interpreter. Skipped without Landlock or uv.
@needs_env
def test_python_m_pytest_witness_runs_on_the_runs_environment(config, tmp_path, monkeypatch):
    from tests.support.pypi_standin import Index

    place = tmp_path / "run-envs" / "r"
    for sub in ("venv", "cache", "scratch", "browsers"):
        (place / sub).mkdir(parents=True)
    monkeypatch.setenv(run_python.ENV, str(place))
    with Index(tmp_path / "index", ["tinypkg"]) as idx:
        monkeypatch.setenv("HASKAP_PYTHON_INDEX", idx.url)
        audit = AuditLog(tmp_path / "runs", "r")
        rp = run_python.ensure(audit)
        assert rp is not None
        r = tmp_path / "proj"
        (r / "src").mkdir(parents=True)
        (r / "src" / "__init__.py").write_text("")
        (r / "src" / "geometry.py").write_text("import tinypkg\nSHARED = None\n")
        (r / "requirements.txt").write_text("tinypkg\n")
        # As the run's agents and Haskap's declared-dependency step put it there.
        assert run_python.install_declared(r, audit, tree_kind="candidate")["outcome"] == "installed"
    # Haskap's own interpreter does not have it: the re-run must not use it.
    assert subprocess.run([sys.executable, "-I", "-c", "import tinypkg"],
                          capture_output=True, check=False).returncode != 0
    sha = _commit(r)
    stages, audit = _stages(config, r, sha, tmp_path, audit)
    source = ("from src import geometry\n\n"
              "def test_cache_is_run_local():\n    assert geometry.SHARED == 'mine'\n")
    outcome, detail = stages.verify_evidence(
        _block(command="python -m pytest -q workspace/test_w.py", source=source), 1)
    ev = _rerun_event(audit)
    assert outcome == "reproduced", (detail, ev.output)
    assert ev.exit_code == 1 and ev.runner_end == "tests_failed"
    assert ev.interpreter == str(rp.python)


# ------------------------------------------------ how the runner ended

# Provides an empty clean snapshot directory with a workspace/ folder.
@pytest.fixture
def snapshot(tmp_path):
    snap = tmp_path / "clean"
    (snap / "workspace").mkdir(parents=True)
    return snap


# Returns Evidence with `command`, `source` and `test_path`.
def _ev(command, source, test_path="workspace/test_w.py"):
    return Evidence(claim="c", test_path=test_path, command=command, observed="o",
                    test_source=source)


# Checks, with one real pytest process per case, the exit code, runner_end and cause
# of each way pytest can end; only an ordinary failing test reproduces, every other
# is inconclusive with the cause in its reason.
@pytest.mark.parametrize(("source", "extra", "kind", "code", "cause"), [
    ("import no_such_module_xyz\n\ndef test_w():\n    assert False\n", "",
     "collection_error", 2, "ModuleNotFoundError: No module named 'no_such_module_xyz'"),
    ("def test_w():\n    raise KeyboardInterrupt\n", "", "interrupted", 2, "KeyboardInterrupt"),
    ("def test_w():\n    assert False\n", " --no-such-flag", "usage_error", 4, "--no-such-flag"),
    ("import os, signal\n\ndef test_w():\n    os.kill(os.getpid(), signal.SIGKILL)\n", "",
     "signal", -9, "SIGKILL"),
    ("X = 1\n", "", "no_tests", 5, ""),
    ("def test_w():\n    assert False\n", "", "tests_failed", 1, ""),
])
def test_each_way_a_runner_ends_is_named(snapshot, source, extra, kind, code, cause):
    result = rerun(evidence=_ev(f"{PYTEST}{extra} workspace/test_w.py", source),
                   clean_snapshot=snapshot, timeout=120)
    assert result.exit_code == code, (result.reason, result.output)
    assert result.runner_end == kind, (result.reason, result.output)
    assert cause in result.cause
    if kind == "tests_failed":
        assert result.outcome == "reproduced"
    else:
        assert result.outcome == "inconclusive"
        assert not result.witness_ran
        if cause:
            assert cause in result.reason
    # The fuller streams are kept for the run's log (a SIGKILL prints nothing).
    assert result.stdout or result.stderr or kind == "signal"


# Checks that a conftest.py that fails to import makes the re-run a collection error
# naming the missing module.
def test_a_conftest_that_cannot_load_is_a_collection_error(snapshot):
    (snapshot / "conftest.py").write_text("import missing_dependency_q\n")
    result = rerun(evidence=_ev(f"{PYTEST} workspace/test_w.py",
                                "def test_w():\n    assert False\n"),
                   clean_snapshot=snapshot, timeout=120)
    assert result.outcome == "inconclusive"
    assert result.runner_end == "collection_error"
    assert "missing_dependency_q" in result.cause


# Checks that a re-run stopped by its timeout is inconclusive with no exit code,
# runner_end timeout, and keeps what the test printed.
def test_a_timeout_keeps_what_the_runner_printed(snapshot):
    source = ("import time\n\ndef test_w():\n"
              "    print('waiting-for-the-lock', flush=True)\n    time.sleep(60)\n")
    result = rerun(evidence=_ev(f"{PYTEST} -s workspace/test_w.py", source),
                   clean_snapshot=snapshot, timeout=3)
    assert result.outcome == "inconclusive" and result.exit_code is None
    assert result.runner_end == "timeout"
    assert "waiting-for-the-lock" in result.output + result.stdout


# Checks that `python -m pytest` under an interpreter without pytest is a
# startup_failure naming the missing module, not a failing test.
def test_an_interpreter_without_pytest_is_a_startup_failure(snapshot, tmp_path, monkeypatch):
    venv = tmp_path / "bare"
    subprocess.run(["/usr/bin/env", "python3", "-m", "venv", "--without-pip", str(venv)],
                   check=True, capture_output=True)
    monkeypatch.setattr(evidence_mod, "checks_interpreter", lambda: str(venv / "bin" / "python"))
    result = rerun(evidence=_ev("python -m pytest -q workspace/test_w.py",
                                "def test_w():\n    assert False\n"),
                   clean_snapshot=snapshot, timeout=120)
    assert result.exit_code == 1
    assert result.outcome == "inconclusive"
    assert result.runner_end == "startup_failure"
    assert "No module named pytest" in result.cause


# Checks that runner_end.diagnose reads exit 2 with a collection ImportError in the
# output as collection_error with the ModuleNotFoundError as its cause.
def test_the_recorded_shape_of_run_ded8ec9be7a7_is_a_collection_error():
    output = (
        "==================================== ERRORS ====================================\n"
        "______________ ERROR collecting workspace/test_cache_isolation.py ______________\n"
        "ImportError while importing test module '/s/workspace/test_cache_isolation.py'.\n"
        "Traceback:\n"
        "workspace/test_cache_isolation.py:4: in <module>\n"
        "    from caddefect import generation as Gen\n"
        "caddefect/geometry.py:15: in <module>\n"
        "    from OCP.Bnd import Bnd_Box\n"
        "E   ModuleNotFoundError: No module named 'OCP'\n"
        "=========================== short test summary info ============================\n"
        "ERROR workspace/test_cache_isolation.py\n"
        "!!!!!!!!!!!!!!!!!!!! Interrupted: 1 error during collection !!!!!!!!!!!!!!!!!!!!\n"
        "1 error in 0.23s\n")
    assert runner_end.diagnose(2, output) == (
        "collection_error", "ModuleNotFoundError: No module named 'OCP'")


# ------------------------------------------------ the record

# Provides a committed repository with an empty src package.
# Returns: (repo path, commit sha).
@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "proj"
    (r / "src").mkdir(parents=True)
    (r / "src" / "__init__.py").write_text("")
    return r, _commit(r)


# Checks that a credential-shaped value the candidate printed is in neither the audit
# log, the detail nor the re-run log row (which shows a redaction marker), and that
# the log row keeps output the event's tail dropped.
def test_the_output_is_redacted_and_the_fuller_log_is_kept(config, repo, tmp_path):
    r, sha = repo
    stages, audit = _stages(config, r, sha, tmp_path)
    secret = "ghp_" + "Z9y8" * 9
    source = ("def test_w():\n"
              "    for i in range(400):\n        print('filler line', i)\n"
              f"    print('token={secret}')\n    assert False\n")
    outcome, detail = stages.verify_evidence(
        _block(command=f"{PYTEST} workspace/test_w.py", source=source), 1)
    ev = _rerun_event(audit)
    assert outcome == "reproduced" and ev.runner_end == "tests_failed"
    raw = (audit.dir / "audit.jsonl").read_text()
    assert secret not in raw and secret not in detail
    row = rerun_logs.read(audit.dir, ev.log_id)
    assert row is not None and row["exit_code"] == 1 and row["role"] == "architecture_reviewer"
    assert secret not in json.dumps(row)
    assert "[redacted" in row["stdout"]
    # The event keeps the tail; the log keeps what the tail lost.
    assert "filler line 0" in row["stdout"] and "filler line 0" not in ev.output


# Checks that a refused witness command is recorded as not run with runner_end
# refused, no log id, and no re-run log file.
def test_a_refused_command_writes_no_log_and_says_refused(config, repo, tmp_path):
    r, sha = repo
    stages, audit = _stages(config, r, sha, tmp_path)
    stages.verify_evidence(_block(command="python workspace/witness.txt", source="x\n",
                                  test_path="workspace/witness.txt"), 1)
    ev = _rerun_event(audit)
    assert ev.ran is False and ev.runner_end == "refused" and ev.log_id == ""
    assert not (audit.dir / rerun_logs.FILE).exists()


# Checks that an evidence_rerun record without runner_end, cause, log_id and output
# parses with those fields empty.
def test_an_older_record_without_the_new_fields_still_reads():
    old = {"ts": "2026-10-12T02:51:15.816947Z", "run_id": "run-x", "event": "evidence_rerun",
           "ticket_id": "T-1", "round": 1, "candidate_id": "candidate-a",
           "role": "architecture_reviewer", "ran": True, "witness_ran": False,
           "outcome": "inconclusive", "exit_code": 2,
           "detail": "the runner did not complete: the suite was interrupted",
           "witness_cases": 0, "witness_passed": 0, "witness_failed": 0, "witness_errored": 0,
           "witness_skipped": 0, "other_failed": 0, "other_errored": 0,
           "attributed_without_file": 0, "repairs": []}
    ev = events.parse(old)
    assert (ev.runner_end, ev.cause, ev.log_id, ev.output) == ("", "", "", "")
    assert ev.outcome == "inconclusive"
