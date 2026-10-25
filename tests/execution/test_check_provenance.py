# tests/execution/test_check_provenance.py
# Purpose: Checks the provenance record of each check Haskap executes: written at its own
#   runner on the audit event that records the check, bound to the candidate, redacted, and
#   never made up for a record that has none.
# Used by: pytest (scripts/run_tests.py collects it).
# The suite runs are real: a candidate built through the real make_stages on a disposable git
# repository (the builder's loop stood in, as tests/execution/test_resume_stages.py does), its
# confined pytest run, and the audit, log and working-state files Haskap writes. Each test reads
# the recorded evidence (audit.jsonl, check_logs.jsonl), not what a page says. No model and no
# network.

from __future__ import annotations

import asyncio
import json
import shlex
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from harness.decide import completeness
from harness.record import check_provenance as cp
from harness.record import events
from harness.record.audit import AuditLog
from harness.record.checks import checking
from harness.record.jsonl import read_jsonl
from harness.runtime.testing import run_tests
from tests.execution.test_resume_stages import (
    APPROACH,
    TICKET,
    _built,
    _edit,
    _loop,
    _recorded,
    _stages,
)

PYTEST = f"{shlex.quote(sys.executable)} -m pytest -q -p no:cacheprovider"
SECRET = "sk-live-abcdefghijklmnop1234567890"


# Runs git in cwd. Returns: stripped stdout.
def _git(cwd, *args) -> str:
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True,
                          text=True).stdout.strip()


# A git repository tmp_path/proj: src/app.py and tests/test_app.py with three passing tests,
# committed as "base".
@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "proj"
    (r / "src").mkdir(parents=True)
    (r / "tests").mkdir()
    (r / "src" / "app.py").write_text("VALUE = 'base'\n")
    (r / "tests" / "test_app.py").write_text(
        "".join(f"def test_{i}():\n    assert True\n\n\n" for i in range(3)))
    _git(r.parent, "init", "-q", str(r))
    _git(r, "config", "user.email", "t@t.t")
    _git(r, "config", "user.name", "t")
    _git(r, "add", "-A")
    _git(r, "commit", "-qm", "base")
    return r


# The pipeline config on repo, its test command naming a token in an environment assignment
# (which must never reach the record).
@pytest.fixture
def cfg(config, repo, tmp_path):
    return config.model_copy(update={
        "repo_path": repo, "worktree_root": tmp_path / "wt",
        "snapshot_root": tmp_path / "snapshots", "runs_root": tmp_path / "runs",
        "test_command": f"API_TOKEN={SECRET} {PYTEST} tests"})


# Returns: the run's audit rows of event `name` (and check `check`, when given).
def _rows(tmp_path, run_id: str, name: str, check: str = "") -> list[dict]:
    return [r for r in read_jsonl(tmp_path / "runs" / run_id / "audit.jsonl")
            if r.get("event") == name and (not check or r.get("check") == check)]


# A stand-in audit log: keeps the events, has a run directory.
class _Log:
    def __init__(self, d: Path):
        self.dir, self.run_id, self.records = d, d.name, []

    # Appends the event.
    def record(self, e):
        self.records.append(e)


# Returns: the provenance of the last check_ended a _Log holds.
def _last(log: _Log) -> dict:
    return [e for e in log.records if isinstance(e, events.CheckEnded)][-1].provenance


# Writes test_suite.py under root: `passing` passing tests and one failing test per name.
def _suite(root: Path, failing=(), passing: int = 1, body: str = "") -> Path:
    root.mkdir(parents=True, exist_ok=True)
    text = [f"def test_ok_{i}():\n    assert True\n" for i in range(passing)]
    text += [f"def {n}():\n    assert False\n" for n in failing]
    (root / "test_suite.py").write_text("\n".join(text) + body)
    return root


# Runs a suite through checking() as the build stage does (check_provenance.suite_run).
# Returns: the provenance recorded.
def _checked(tmp_path, root: Path, command: str, **kw) -> dict:
    log = _Log(tmp_path / "run")
    log.dir.mkdir(exist_ok=True)
    with checking(log, "tests", revision={"commit": "c" * 40, "tree": "t" * 40},
                  ticket_id="T-1", round=1, candidate_id="cand") as box:
        r = run_tests(command=command, cwd=root, **kw)
        box.outcome = "passed" if r.passed else "collected_nothing" if r.collected_nothing \
            else "failed"
        box.run = cp.suite_run(r, command=command)
    return _last(log)


# 1 (success) and 15 (redaction): the build stage's suite run is recorded on its check_ended:
# Haskap ran it, the exact command (its token redacted) as /bin/sh -c in the candidate's root,
# the candidate's commit and tree, start and end, exit 0, passed, the three tests pytest's
# summary reported, and a durable log row whose output holds that summary and no token.
def test_a_passing_suite_is_recorded_with_its_command_counts_and_candidate(cfg, tmp_path,
                                                                           monkeypatch):
    _loop(monkeypatch, [], answer=_built(), edit=_edit)
    build = asyncio.run(_stages(cfg, tmp_path, "run-a").build(TICKET, APPROACH, 1, ""))
    [ended] = _rows(tmp_path, "run-a", "check_ended", "tests")
    p = ended["provenance"]
    assert p["source"] == cp.EXECUTED and p["check"] == "tests"
    # The command a person reads names the interpreter plainly (plain_paths); argv keeps it exact.
    assert p["command"].startswith("API_TOKEN=[redacted ") and p["command"].endswith(
        f"] {cp.plain_paths(PYTEST)} tests"), p["command"]
    assert p["argv"][:2] == ["/bin/sh", "-c"] and SECRET not in json.dumps(p)
    assert p["cwd"] == "." and p["state"] == "passed" and p["exit_code"] == 0
    assert p["counts"] == {"passed": 3, "failed": 0} and p["counts_source"] == cp.PARSED
    assert p["counts_from"] == "pytest_summary" and "attempts" not in p
    assert p["candidate"] == {"id": build.candidate_id, "commit": build.commit_sha,
                              "tree": _git(cfg.repo_path, "rev-parse",
                                           f"{build.commit_sha}^{{tree}}")}
    assert p["started_at"] <= p["ended_at"]
    file, log_id = p["evidence_path"].split("#")
    assert file == cp.LOG_FILE
    raw = (tmp_path / "runs" / "run-a" / file).read_text()
    [row] = [json.loads(x) for x in raw.splitlines() if json.loads(x)["log_id"] == log_id]
    assert "3 passed" in row["output"] and row["exit_code"] == 0 and SECRET not in raw
    # 5 (a check that is not one command): the revert-and-rerun names its operation and the
    # command it ran on the reverted tree, on the same candidate.
    [eff] = _rows(tmp_path, "run-a", "check_ended", "efficacy")
    e = eff["provenance"]
    assert e["operation"] == "revert_and_rerun" and e["command"] == p["command"]
    assert e["candidate"]["commit"] == build.commit_sha and SECRET not in json.dumps(e)


# 2 (failure): a red suite run twice (the flaky-test policy) is recorded failed, with the
# second run's exit status and counts and the number of runs.
def test_a_failing_suite_is_recorded_failed_with_its_counts(tmp_path):
    p = _checked(tmp_path, _suite(tmp_path / "s", ["test_bad"], passing=2), PYTEST)
    assert p["state"] == "failed" and p["exit_code"] == 1 and p["attempts"] == 2
    assert p["counts"] == {"passed": 2, "failed": 1}


# 3 (skipped): a suite that collects nothing is recorded skipped with pytest's exit 5, and
# no counts are made up for it.
def test_a_suite_that_collects_nothing_is_recorded_skipped(tmp_path):
    root = tmp_path / "empty"
    root.mkdir()
    p = _checked(tmp_path, root, PYTEST)
    assert p["state"] == "skipped" and p["exit_code"] == 5 and "counts" not in p


# 4 (multiple commands): a test command of several commands is recorded as given (each
# part), with the counts of the run that reported last.
def test_a_command_of_several_commands_is_recorded_whole(tmp_path):
    root = _suite(tmp_path / "s", passing=2)
    command = f"{PYTEST} test_suite.py -k ok_0 && {PYTEST} test_suite.py"
    p = _checked(tmp_path, root, command)
    assert p["command"] == cp.plain_paths(command) and p["argv"] == ["/bin/sh", "-c", command]
    assert p["state"] == "passed" and p["counts"] == {"passed": 2, "failed": 0}


# 5 (a check run as an argv, not a shell command): Haskap's own run of the tests that name
# criteria records its argv (temporary folders named), cwd, exit status, the JUnit counts and
# the kept report, on the completeness record's test_run.
def test_the_completeness_run_records_its_argv_and_junit_counts(tmp_path):
    tree = _suite(tmp_path / "tree", ["test_bad"], passing=2)
    ran: dict = {}
    report, note = completeness.run_marked_tests(tree, overlay={}, files=["test_suite.py"],
                                                 keep=tmp_path / "run" / "keep",
                                                 python=sys.executable, ran=ran)
    assert report is not None, note
    p = completeness.marked_provenance(ran, report, check="completeness",
                                       candidate={"id": "cand", "commit": "c" * 40},
                                       kept_at="keep/junit.xml")
    assert p["argv"][:4] == [sys.executable, "-m", "pytest", "-q"]
    assert "--rootdir" in p["argv"] and "<copy>" in p["argv"] and p["cwd"] == "<copy>"
    assert p["exit_code"] == 1 and p["state"] == "failed" and p["counts_from"] == "junit"
    assert p["counts"] == {"passed": 2, "failed": 1, "skipped": 0, "errors": 0}
    assert p["evidence_path"] == "keep/junit.xml"
    assert (tmp_path / "run" / "keep" / "junit.xml").is_file()


# 6 (interrupted): a check stopped while it ran (a cancel) and a suite stopped at its time
# limit are both recorded interrupted, never failed or passed, with no exit status made up.
def test_an_interrupted_check_is_recorded_interrupted(tmp_path):
    log = _Log(tmp_path / "run")
    with pytest.raises(KeyboardInterrupt), checking(log, "tests", ticket_id="T-1", round=1,
                                                     candidate_id="cand") as box:
        box.run = {"command": PYTEST, "cwd": "."}
        raise KeyboardInterrupt
    p = _last(log)
    assert p["state"] == "interrupted" and p["exit_code"] is None and p["command"] == cp.plain_paths(PYTEST)
    root = _suite(tmp_path / "slow", body="\n\ndef test_slow():\n    import time\n"
                                          "    time.sleep(30)\n")
    p = _checked(tmp_path, root, PYTEST, timeout=3)
    assert p["state"] == "interrupted" and p["exit_code"] is None


# 7 (concurrent): two candidates' suites run at once on one run's audit log keep their own
# records: each its own candidate, command and log row.
def test_concurrent_checks_keep_their_own_records(tmp_path):
    audit = AuditLog(tmp_path / "runs", "run-c")
    roots = {"a": _suite(tmp_path / "a", passing=1), "b": _suite(tmp_path / "b", passing=4)}

    # Runs candidate cid's suite under checking().
    def one(cid: str) -> None:
        with checking(audit, "tests", revision={"commit": cid * 40}, ticket_id="T-1", round=1,
                      candidate_id=cid) as box:
            r = run_tests(command=PYTEST, cwd=roots[cid])
            box.outcome = "passed" if r.passed else "failed"
            box.run = cp.suite_run(r, command=PYTEST)

    threads = [threading.Thread(target=one, args=(c,)) for c in roots]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    got = {r["candidate_id"]: r["provenance"] for r in _rows(tmp_path, "run-c", "check_ended")}
    assert got["a"]["candidate"]["commit"] == "a" * 40 and got["a"]["counts"]["passed"] == 1
    assert got["b"]["candidate"]["commit"] == "b" * 40 and got["b"]["counts"]["passed"] == 4
    assert got["a"]["evidence_path"] != got["b"]["evidence_path"]
    assert cp.of_candidate(tmp_path / "runs" / "run-c", "a" * 40) == [got["a"]]


# 8 (pause/resume) and 11 (restart): a resumed run that takes up the suite result of the same
# tree records the origin's provenance as earlier_candidate, naming the origin run and the
# take-up rule; the origin's own records are not rewritten; a resume of a record without
# provenance records none (never a guessed command).
def test_a_resumed_run_names_the_result_it_took_up(cfg, tmp_path, monkeypatch):
    _loop(monkeypatch, [], answer=_built(), edit=_edit)
    origin = _recorded(tmp_path, "run-a", asyncio.run(
        _stages(cfg, tmp_path, "run-a").build(TICKET, APPROACH, 1, "")))
    before = (tmp_path / "runs" / "run-a" / "audit.jsonl").read_bytes()
    _loop(monkeypatch, [], answer=_built(), replay=True)
    resumed = asyncio.run(_stages(cfg, tmp_path, "run-b", "run-a").build(TICKET, APPROACH, 1, ""))
    assert resumed.commit_sha == origin.commit_sha
    [was] = _rows(tmp_path, "run-a", "check_ended", "tests")
    [now] = _rows(tmp_path, "run-b", "check_ended", "tests")
    assert now["taken_up_from"] == "run-a"
    p = now["provenance"]
    assert p["source"] == cp.EARLIER
    assert p["reused_from"] == {"run_id": "run-a", "rule": cp.SAME_TREE}
    assert {k: p[k] for k in ("command", "counts", "exit_code", "candidate", "started_at")} == \
        {k: was["provenance"][k] for k in ("command", "counts", "exit_code", "candidate",
                                          "started_at")}
    assert (tmp_path / "runs" / "run-a" / "audit.jsonl").read_bytes().startswith(before)
    # A record without provenance (an older run) is taken up without one.
    assert cp.taken_up({"event": "check_ended", "check": "tests"}, run_id="run-a") == {}


# 9 (revision), 10 (superseded) and 2.3 (binding): the records of a candidate are read by its
# commit only: a revision's new commit has its own, the run's earlier commit keeps its own,
# and a check run again on the same commit supersedes the earlier one for reading while the
# audit keeps both.
def test_records_are_bound_to_their_commit_and_the_latest_supersedes(tmp_path):
    audit = AuditLog(tmp_path / "runs", "run-r")
    for commit, n in (("a" * 40, 1), ("b" * 40, 2), ("a" * 40, 3)):
        with checking(audit, "tests", revision={"commit": commit, "tree": commit[:1] * 40},
                      ticket_id="T-1", round=n, candidate_id=f"c{n}") as box:
            box.outcome = "passed"
            box.run = {"command": f"pytest -k run{n}", "cwd": ".", "exit_code": 0}
    run_dir = tmp_path / "runs" / "run-r"
    assert [p["command"] for p in cp.of_candidate(run_dir, "a" * 40)] == ["pytest -k run3"]
    assert [p["command"] for p in cp.of_candidate(run_dir, "b" * 40)] == ["pytest -k run2"]
    assert cp.of_candidate(run_dir, "a" * 40, tree="z" * 40) == []
    assert cp.of_candidate(run_dir, "d" * 40) == []
    assert len(_rows(tmp_path, "run-r", "check_ended")) == 3


# 12 (historical without fields): a check_ended written before provenance existed still
# parses, reads as not recorded ({}), and the page's tests say so ({}), never a command.
def test_a_record_without_provenance_reads_as_not_recorded(tmp_path):
    from harness.ui import story

    row = {"event": "check_ended", "ts": "2026-10-01T10:00:00+00:00", "run_id": "old",
           "check": "tests", "outcome": "passed", "duration_ms": 5, "detail": "3 passed",
           "ticket_id": "T-1", "round": 1, "candidate_id": "c1"}
    e = events.parse(row)
    assert e.provenance == {} and cp.of(row) == {}
    checks = story._checks([e])
    assert checks[("tests", 1, "c1", "")]["provenance"] == {}
    run_dir = tmp_path / "old"
    run_dir.mkdir()
    (run_dir / "audit.jsonl").write_text(json.dumps({**row, "provenance": {}}) + "\n")
    assert cp.of_candidate(run_dir, "a" * 40) == []


# 15 (redaction): a command, argv and log carrying a token, a key assignment and a URL with a
# user and password are recorded without any of them.
def test_commands_and_logs_are_recorded_redacted(tmp_path):
    url = "https://deploy:hunter2-very-secret@pypi.example.com/simple"
    command = f"OPENAI_API_KEY={SECRET} pip install --index-url {url} x && pytest -q"
    p = cp.build(check="tests", state="passed", started_at="a", ended_at="b", command=command)
    text = json.dumps(p)
    assert SECRET not in text and "hunter2" not in text and "deploy:" not in text
    assert "https://pypi.example.com/simple" in p["command"]
    path = cp.write_log(tmp_path, run_id="r", check="tests", candidate_id="c", round_no=1,
                        argv=cp.argv_of(command), exit_code=0,
                        output=f"token {SECRET} at {url}\n3 passed in 0.1s")
    raw = (tmp_path / cp.LOG_FILE).read_text()
    assert path.startswith(cp.LOG_FILE + "#") and "3 passed" in raw
    assert SECRET not in raw and "hunter2" not in raw


# The counts are those the runner's own summary reported, from its last summary line (which
# names every outcome that occurred, so a pass and a failure it does not name are 0); a
# runner that reports none gives none.
@pytest.mark.parametrize("out, want", [
    ("....\n4 passed in 0.12s\n", {"passed": 4, "failed": 0}),
    ("== 1 failed, 9 passed, 2 skipped, 1 warning in 1.02s ==", {"failed": 1, "passed": 9,
                                                                  "skipped": 2}),
    ("2 passed, 1 error in 0.3s", {"passed": 2, "failed": 0, "errors": 1}),
    ("1 failed in 0.3s", {"passed": 0, "failed": 1}),
    ("ok\nRan 3 tests\nOK\n", {}),
    ("no tests ran in 0.01s", {}),
])
def test_counts_come_only_from_the_runner_summary(out, want):
    assert cp.counts_from_output(out) == want


# Checks that the command a person reads (and a pull request may quote) has no machine paths: an
# absolute path to an interpreter or tool is its name, a path in the home folder starts with "~",
# a record written with a full path reads the same way, and the record's argv keeps the exact
# paths as the evidence of what ran.
def test_the_command_a_person_reads_has_no_machine_paths():
    import os

    from harness.record import check_provenance as cp

    home = os.path.expanduser("~")
    venv = f"{home}/work/checkout/.venv/bin/python"
    assert cp.command_text(f"{venv} -m pytest -q") == "python -m pytest -q"
    assert cp.command_text(["/var/tmp/run-envs/r1/venv/bin/python3.12", "-m", "pytest", "t.py"]) \
        == "python3.12 -m pytest t.py"
    assert cp.command_text("python3 -m unittest discover -s tests -v") == \
        "python3 -m unittest discover -s tests -v"
    assert cp.command_text(f"cat {home}/notes.txt") == "cat ~/notes.txt"
    rec = cp.build(check="tests", state="passed", started_at="a", ended_at="b",
                   command=[venv, "-m", "pytest", "-q"])
    assert rec["command"] == "python -m pytest -q" and rec["argv"][0] == venv
    written_before = {"provenance": {**rec, "command": f"{venv} -m pytest -q"}}
    assert cp.of(written_before)["command"] == "python -m pytest -q"
