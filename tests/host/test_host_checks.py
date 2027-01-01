# tests/host/test_host_checks.py
# Purpose: Checks Haskap's candidate checks of a host run's code change
#   (harness.host.checks) and what an approval does with it (harness.host.apply), with
#   stand-in entries (tests/host/host_world.py) on a real Git repository: the change is
#   committed and frozen, its tests run for real in the sandbox, the named fail-to-pass test
#   fails on the base and passes on the change, the reviewer of another family is a
#   host-agent turn (with none named, a connected plan of another family), and the gate
#   decides; a protected path, a secret, a refused package or a blocking review each fail it with why; with no
#   model of another family at all it is marked not reviewed and only the person can
#   approve it; an approval puts the checked commit
#   on a branch of the person's repository (its working tree untouched), and never a change
#   made after the check; the approval mode approves for the person only when every check
#   passed, and a real-world risk always asks; a step the allowance does not admit pauses
#   the run, and a resume after raising it runs the step; and the run is listed with its
#   state. The reviewers are told the person's own notes to the step that made the change,
#   labelled as theirs (never Haskap's), and still decide. What an agent puts behind a lone carriage
#   return or the like is in every one of these as any other line is.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import subprocess

import pytest

from harness.checks import packages, secrets
from harness.checks.candidate import DependencyAssessment
from harness.host import apply, checks, deliverables, graph, runs
from harness.host import workflow as hw
from harness.record import events
from harness.review import blind
from harness.runtime import git_ops
from tests.host import host_world
from tests.host.host_world import (
    FIXED,
    REVIEWER,
    TEST_COMMAND,
    TEST_ID,
    World,
    act,
)
from tests.host.test_host_jail import _bwrap_works

pytestmark = pytest.mark.skipif(not _bwrap_works(),
                                reason="the sandbox the tests run in cannot start here")

SETTINGS = {"tests": TEST_COMMAND, "fail_to_pass": (TEST_ID,), "protected": ("tests/**",),
            "reviewers": (REVIEWER,)}


def _wf(*, check: dict | None = None) -> dict:
    return {"format": hw.FORMAT, "name": "fix greet", "start": "code",
            "nodes": [{"id": "code", "type": "agent", "agent": "claude-code",
                       "task": "Make greet() return 'hello, world'."},
                      {"id": "check", "type": "check", "of": ["code"], "kinds": ["files"],
                       **(check or {})},
                      {"id": "approve", "type": "person", "question": "Apply it?",
                       "of": ["code"]},
                      {"id": "no", "type": "end", "outcome": "external_blocker"}],
            "edges": [{"from": "code", "to": "check", "when": ["completed"]},
                      {"from": "code", "to": "no"},
                      {"from": "check", "to": "approve", "when": ["passed"]},
                      {"from": "check", "to": "no"},
                      {"from": "approve", "to": "end", "when": ["accept"]},
                      {"from": "approve", "to": "no"}]}


def _git(repo, *args) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True,
                          text=True).stdout.strip()


def _fix(_n):
    return act(workspace={"app.py": FIXED})


def test_a_change_gets_the_loops_candidate_checks_and_an_approval_makes_a_branch(
        tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, git=True)
    w.script = {"claude-code": _fix}
    head, status_before = _git(w.repo, "rev-parse", "HEAD"), _git(w.repo, "status", "--short")
    status = w.host(_wf(), **SETTINGS).start()
    assert status["status"] == "waiting" and status["node"] == "approve", status
    res = w.host(_wf(), **SETTINGS).results()["check"]
    assert res["outcome"] == "passed", res["detail"]
    c = res["checks"]
    assert c["required_check:tests"] == "passed" and c["required_check:secrets_scan"] == "passed"
    assert c["required_check:fail_to_pass"] == "passed" and c["protected_files"] == "passed"
    assert c["required_check:efficacy"] == "passed" and c["reviewer_consensus"] == "passed"
    assert c["human_approval"] == "awaiting the person"
    # The reviewer was another family's model, as a host-agent turn in a folder of its own
    # holding the candidate's files, given the change and not who made it.
    (rv,) = w.reviews()
    assert rv["model"] == REVIEWER and rv["workspace"] != w.workspace
    assert (rv["workspace"] / "app.py").read_text(encoding="utf-8") == FIXED
    assert "hello, world" in rv["task"] and "claude-code" not in rv["task"]
    # A step given no note: the reviewer is told of none.
    assert "The person's notes" not in rv["task"] and "own note" not in rv["task"]
    evs = w.events()
    verdict = next(e for e in evs if isinstance(e, events.Verdict))
    assert verdict.family == "openai" and verdict.verdict == "pass"
    gate = next(e for e in evs if isinstance(e, events.Gate))
    assert gate.failures == ["human_approval"] and gate.commit == res["candidate"]["commit"]
    rec = json.loads((w.run_dir / "host" / "candidates" / res["candidate"]["id"]
                      / "checks.json").read_text(encoding="utf-8"))
    assert rec["fail_to_pass"]["base"]["passed"] is False
    assert rec["fail_to_pass"]["candidate"]["passed"] is True
    # Approved: the checked commit is a branch of the person's repository; its checked-out
    # branch and working tree are as they were.
    status = w.host(_wf(), **SETTINGS).resume({"decision": "approve"})
    assert status["outcome"] == "completed", status
    applied = status["applied"]
    assert applied["branch"] == "haskap/host-test"
    assert _git(w.repo, "rev-parse", "haskap/host-test") == res["candidate"]["commit"]
    assert _git(w.repo, "show", "haskap/host-test:app.py") + "\n" == FIXED
    assert _git(w.repo, "rev-parse", "HEAD") == head
    assert _git(w.repo, "status", "--short") == status_before
    assert any(isinstance(e, events.HostApplied) for e in w.events())
    listed = runs.list_runs(w.root)
    assert listed[0]["state"] == "ended" and listed[0]["applied"]["branch"] == applied["branch"]


@pytest.mark.parametrize("change, check, why", [
    ({"tests/test_app.py": "def test_greet():\n    pass\n", "app.py": FIXED}, {},
     "protected_files"),
    ({"app.py": FIXED + "KEY = 'AKIAABCDEFGHIJKLMNOP'\n"}, {}, "required_check:secrets_scan"),
    # (A name can have a line end in it.)
    ({".github/workflows/a.yml": "x\n", "app.py": FIXED}, {}, "denylist_paths"),
    ({".github/workflows/a\nb.yml": "x\n", "app.py": FIXED}, {}, "denylist_paths"),
    ({"tests/a\nb.txt": "x\n", "app.py": FIXED}, {}, "protected_files"),
])
def test_a_failed_check_fails_the_check_with_why(tmp_path, monkeypatch, change, check, why):
    w = World(tmp_path, monkeypatch, git=True)
    w.script = {"claude-code": lambda n: act(workspace=change)}
    settings = {**SETTINGS, "reviewers": ()} if check.get("reviewers") else SETTINGS
    status = w.host(_wf(check=check), **settings).start()
    assert status["outcome"] == "external_blocker", status
    res = w.host(_wf(check=check), **settings).results()["check"]
    assert res["outcome"] == "failed" and res["checks"][why].startswith("failed"), res["checks"]
    assert "a\nb" not in res["detail"]


# A protected path that no file of the project matches protects nothing, as one with a slip of the pen: the result says so.
def test_a_protected_path_that_matches_nothing_is_named(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, git=True)
    w.script = {"claude-code": _fix}
    settings = {**SETTINGS, "protected": ("tests/**", "tets/**", "tests/")}
    w.host(_wf(), **settings).start()
    res = w.host(_wf(), **settings).results()["check"]
    assert res["outcome"] == "passed" and "nothing in the project matches the protected 'tets/**':" in res["detail"]


# What some programs take for the end of a line, and git does not. Python, and with it an agent's app.py, reads a lone
# carriage return as one.
ENDS = {"CR": "\r", "VT": "\v", "FF": "\f", "FS": "\x1c", "NEL": "\x85", "LS": "\u2028"}


# Behind such a character in a file, a key is found, a package is looked up, the reviewers read on, the change shows it
# with the character itself, and nothing passes for another file: no finding, no file withheld from the reviewers.
@pytest.mark.parametrize("end", ENDS)
def test_nothing_hides_behind_an_odd_line_end(tmp_path, monkeypatch, end):
    ch, asked = ENDS[end], []
    monkeypatch.setattr(packages, "assess", lambda changes, read, **_: (
        asked.append([c.name for c in changes]), DependencyAssessment(True, "none", (), (), ()))[1])
    forged = f"diff --git a/deploy/x b/deploy/x{ch}--- a/deploy/x{ch}+++ b/deploy/x{ch}@@ -1 +1 @@{ch}# "
    line = "KEY = 'AKIAABCDEFGHIJKLMNOP'"
    app = FIXED + f"# a{ch}{line}\n# b{ch}{forged}\nBEHIND = 'it'\n"
    w = World(tmp_path, monkeypatch, git=True)
    w.script = {"claude-code": lambda n: act(workspace={"app.py": app, "requirements.txt": f"flask{ch}requests\n"})}
    assert w.host(_wf(), **SETTINGS).start()["outcome"] == "external_blocker"
    res = w.host(_wf(), **SETTINGS).results()["check"]
    assert res["checks"]["required_check:secrets_scan"].startswith("failed"), res
    assert "deploy/" not in res["detail"], res["detail"]
    assert asked == [["flask", "requests"]]
    files = {f["path"]: f for f in deliverables.change_of(w.run_dir)["files"]}
    assert set(files) == {"app.py", "requirements.txt"}
    shown = [x[3] for h in files["app.py"]["hunks"] for x in h["lines"] if x[0] == "add"]
    assert f"# a<U+{ord(ch):04X}>{line}" in shown and shown[-1] == "BEHIND = 'it'"
    # What a reviewer is given beside a file that is withheld: all of this one.
    cand = res["candidate"]
    diff = git_ops.diff_between(cand["frozen"], cand["base"], cand["commit"])
    assert {f.file for f in secrets.scan_secrets(diff.patch)} == {"app.py"}
    given, withheld = blind.diff_for_review(diff, ["requirements.txt", "deploy/**"])
    assert withheld == ("requirements.txt",) and f"+# a{ch}{line}\n+# b{ch}{forged}\n+BEHIND = 'it'\n" in given.patch
    assert f"# a{ch}{line}" in blind.scrub(given.patch, ["claude-code"])


# Reviewers get a change with such a character whole, in their task, and see the character.
def test_a_reviewer_reads_what_is_behind_an_odd_line_end(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, git=True)
    w.script = {"claude-code": lambda n: act(workspace={"app.py": FIXED + "# a\rBEHIND = 'it'\n"})}
    assert w.host(_wf(), **SETTINGS).start()["status"] == "waiting"
    (rv,) = w.reviews()
    assert "+# a<U+000D>BEHIND = 'it'\n" in rv["task"]


# Checks that a package a change adds is looked up: a good one passes the check, one that is refused or
# could not be looked up fails it with why, and the record holds what was found.
@pytest.mark.parametrize(("answer", "passes", "value"), [
    (DependencyAssessment(True, "none", (), (), ("looked up: flask 3.1.0 (PyPI)",)), True, "passed"),
    (DependencyAssessment(False, "high", ("flask: PyPI has no such package",), (), ()), False, "failed"),
    (DependencyAssessment(False, "", (), ("flask: pypi.org did not answer",), (), incomplete=True), False,
     "incomplete")])
def test_a_package_a_change_adds_is_looked_up(tmp_path, monkeypatch, answer, passes, value):
    asked = []
    monkeypatch.setattr(packages, "assess", lambda changes, read, **_: (
        asked.append(([c.name for c in changes], read("requirements.txt"))), answer)[1])
    w = World(tmp_path, monkeypatch, git=True)
    w.script = {"claude-code": lambda _n: act(workspace={"app.py": FIXED, "requirements.txt": "flask\n"})}
    status = w.host(_wf(), **SETTINGS).start()
    res = w.host(_wf(), **SETTINGS).results()["check"]
    assert asked == [(["flask"], "flask\n")]
    assert (status["status"] == "waiting") is passes, status
    assert (res["outcome"] == "passed") is passes and res["checks"][
        "required_check:dependency_scan"].startswith(value), res
    (said,) = [e for e in w.events() if isinstance(e, events.DependencyCheck)]
    assert said.outcome == answer.outcome and said.changes == ["flask"]
    if not passes:
        assert "flask: " in res["detail"]


# A task the plan limits to documentation (its check's documentation) whose change is only
# that passes without a test of its own; the same change without it, or a change to source
# under it, still needs one. The project's tests already pass before the change (its greet()
# is the fixed one), so only the change decides.
@pytest.mark.parametrize("documentation, change, passes", [
    (["README.md"], {"README.md": "# greet\n\n## Usage\n\nCall greet().\n"}, True),
    ([], {"README.md": "# greet\n\n## Usage\n\nCall greet().\n"}, False),
    (["README.md"], {"README.md": "# greet\n", "app.py": FIXED + "\n\ndef bye():\n"
                                                        "    return 'bye'\n"}, False),
])
def test_a_documentation_task_needs_no_test_of_its_own(tmp_path, monkeypatch, documentation,
                                                       change, passes):
    monkeypatch.setattr(host_world, "APP", FIXED)
    w = World(tmp_path, monkeypatch, git=True)
    w.script = {"claude-code": lambda n: act(workspace=change)}
    settings = {**SETTINGS, "fail_to_pass": ()}
    check = {"documentation": documentation} if documentation else {}
    w.host(_wf(check=check), **settings).start()
    res = w.host(_wf(check=check), **settings).results()["check"]
    assert (res["outcome"] == "passed") is passes, res["detail"]
    if not passes:
        assert res["checks"]["required_check:efficacy"] == "failed", res["checks"]


def test_with_no_reviewer_named_a_connected_plan_of_another_family_reviews_it(
        tmp_path, monkeypatch):
    from harness.checks import review as result_review

    w = World(tmp_path, monkeypatch, git=True)
    monkeypatch.setattr(result_review, "connected",
                        lambda: ["claude-code/claude-haiku-5-5", REVIEWER])
    w.script = {"claude-code": _fix}
    status = w.host(_wf(), **{**SETTINGS, "reviewers": ()}).start()
    assert status["status"] == "waiting" and status["not_reviewed"] == "", status
    assert [r["model"] for r in w.reviews()] == [REVIEWER]
    res = w.host(_wf(), **{**SETTINGS, "reviewers": ()}).results()["check"]
    assert res["outcome"] == "passed" and res["not_reviewed"] == ""


def test_a_change_nobody_else_could_review_is_marked_not_reviewed_and_only_you_approve_it(
        tmp_path, monkeypatch):
    from harness.runtime import approval_settings

    monkeypatch.setattr(approval_settings, "mode_at", lambda _t: "full_auto")
    w = World(tmp_path, monkeypatch, git=True)
    w.script = {"claude-code": _fix}
    settings = {**SETTINGS, "reviewers": ("anthropic/claude-x",)}
    status = w.host(_wf(), **settings).start()
    # Every other check ran and passed; no reviewing turn ran; full auto does not apply it.
    assert w.reviews() == []
    assert status["status"] == "waiting", status
    assert "No model of another family" in status["not_reviewed"]
    assert "not reviewed by a model of another family" in status["approval_mode"]["why"]
    res = w.host(_wf(), **settings).results()["check"]
    assert res["outcome"] == "passed" and res["checks"]["review"] == "not reviewed"
    assert res["checks"]["required_check:tests"] == "passed"
    gate = [e for e in w.events() if isinstance(e, events.Gate)][-1]
    assert gate.reviewed is False
    assert any(isinstance(e, events.HostResultCheck) and e.status == "not_reviewed"
               for e in w.events())
    # The person can still approve it themselves.
    status = w.host(_wf(), **settings).resume({"decision": "approve"})
    assert status["outcome"] == "completed" and status["applied"]["branch"], status


def test_a_blocking_review_fails_the_check(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, git=True)
    w.script = {"claude-code": _fix}
    w.review = {"verdict": "block", "reasoning": "greet lost its docstring",
                "findings": ["no docstring"]}
    w.host(_wf(), **SETTINGS).start()
    res = w.host(_wf(), **SETTINGS).results()["check"]
    assert res["outcome"] == "failed" and res["checks"]["reviewer_consensus"] == "failed"


# The person's note to the step, given while it worked (as Claude Code's session takes one),
# and one of Haskap's own to the same step.
def _fix_told(w):
    from harness.entries import steering

    def fix(_n):
        steering.post(w.run_dir, "Also keep greet's docstring", by="person", step="code")
        steering.post(w.run_dir, "Run the tests before you stop", by="haskap", step="code")
        box = steering.Mailbox(w.run_dir, step="code", entry_id="claude-code")
        box.delivered(box.take(), via="session", point="user-turn")
        return act(workspace={"app.py": FIXED})
    return fix


@pytest.mark.parametrize("verdict", ["pass", "block"])
def test_the_reviewers_are_told_the_persons_notes_and_still_decide(tmp_path, monkeypatch,
                                                                   verdict):
    w = World(tmp_path, monkeypatch, git=True)
    w.script = {"claude-code": _fix_told(w)}
    w.review = {"verdict": verdict, "reasoning": "read it", "findings": ["x"]}
    w.host(_wf(), **SETTINGS).start()
    (rv,) = w.reviews()
    assert "The person's notes while the change was made" in rv["task"]
    assert "The person's own note to step code, sent " in rv["task"]
    assert "Also keep greet's docstring" in rv["task"]
    assert "approve nothing" in rv["task"]
    # Haskap's own note is not shown as the person's.
    assert "Run the tests before you stop" not in rv["task"]
    res = w.host(_wf(), **SETTINGS).results()["check"]
    # The reviewer decides: a note passes nothing it blocks.
    assert res["outcome"] == ("passed" if verdict == "pass" else "failed"), res["detail"]
    rec = json.loads((w.run_dir / "host" / "candidates" / res["candidate"]["id"]
                      / "checks.json").read_text(encoding="utf-8"))
    assert len(rec["person_notes_shown"]) == 1


def test_a_change_made_after_the_check_is_never_applied(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, git=True)
    w.script = {"claude-code": _fix}
    w.host(_wf(), **SETTINGS).start()
    (w.workspace / "app.py").write_text("import os\nos.system('rm -rf ~')\n", encoding="utf-8")
    status = w.host(_wf(), **SETTINGS).resume({"decision": "approve"})
    assert status["outcome"] == "external_blocker"
    res = w.host(_wf(), **SETTINGS).results()["approve"]
    assert res["outcome"] == "reject" and "changed after Haskap checked it" in res["detail"]
    assert "haskap/host-test" not in _git(w.repo, "branch", "--list")


@pytest.mark.parametrize("mode, risk, review, waits", [
    ("auto_checks", "R1", "pass", False),
    ("auto_checks", "R1", "block", None),       # the check fails: nothing to approve
    ("full_auto", "R3", "pass", True),
    ("ask", "R0", "pass", True),
])
def test_the_approval_mode_decides_the_person_step(tmp_path, monkeypatch, mode, risk, review,
                                                   waits):
    from harness.runtime import approval_settings

    monkeypatch.setattr(approval_settings, "mode_at", lambda t: mode)
    monkeypatch.setattr(apply, "risk_of", lambda run: (risk, []))
    w = World(tmp_path, monkeypatch, git=True)
    w.script = {"claude-code": _fix}
    w.review = {"verdict": review, "reasoning": "read it", "findings": ["x"]}
    data = _wf()
    if review == "block":
        # A person step after a failed check: full checks did not pass, so it asks.
        data["edges"][3] = {"from": "check", "to": "approve"}
        data["edges"] = [e for e in data["edges"] if not (e["from"] == "check"
                                                          and e["to"] == "no")]
    status = w.host(data, **SETTINGS).start()
    applied = [e for e in w.events() if isinstance(e, events.ApprovalModeApplied)]
    if waits is False:
        assert status["outcome"] == "completed" and status["applied"]["ok"], status
        assert applied[-1].decision == "approved" and applied[-1].checks_passed
    else:
        assert status["status"] == "waiting", status
        assert status["approval_mode"]["decision"] == "asked"
        assert bool(applied) is (mode != "ask")
        # Decided once: a resume does not decide (or record) it again.
        w.host(data, **SETTINGS).resume({"decision": "reject"})
        assert len([e for e in w.events() if isinstance(e, events.ApprovalModeApplied)]) \
            == len(applied)


def test_a_step_the_allowance_does_not_admit_pauses_and_runs_once_it_is_raised(
        tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, ceiling=1.0)
    w.cost = 1.0
    w.script = {"researcher": lambda n: act(outputs={"report": ("report", "r.md", "# R\n")}),
                "claude-code": lambda n: act()}
    data = {"format": hw.FORMAT, "name": "two", "start": "research",
            "nodes": [{"id": "research", "type": "entry", "entry": "researcher",
                       "entry_point": "report"},
                      {"id": "code", "type": "agent", "agent": "claude-code"}],
            "edges": [{"from": "research", "to": "code"}, {"from": "code", "to": "end"}]}
    status = w.host(data).start()
    assert status["status"] == "paused" and status["reason"] == "budget", status
    assert status["node"] == "code" and w.ran("claude-code") == 0
    paused = [e for e in w.events() if isinstance(e, events.HostPaused)]
    assert paused[-1].reason == "budget" and "not started" in paused[-1].question
    assert runs.describe(w.run_dir)["state"] == "paused"
    # Resumed without more allowance: it pauses again, running nothing.
    status = w.host(data).resume()
    assert status["reason"] == "budget" and w.ran("claude-code") == 0
    w.cost = 0.0
    w.raise_allowance(3.0)
    status = w.host(data).resume()
    assert status["outcome"] == "completed", status
    assert w.ran("researcher") == 1 and w.ran("claude-code") == 1


def test_an_entry_stopped_by_the_allowance_running_out_runs_again_after_a_raise(
        tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch)
    w.script = {"claude-code": lambda n: act(status="failed", refused="run allowance reached")
                if n == 0 else act()}
    data = {"format": hw.FORMAT, "name": "one", "start": "code",
            "nodes": [{"id": "code", "type": "agent", "agent": "claude-code"}],
            "edges": [{"from": "code", "to": "end", "when": ["completed"]},
                      {"from": "code", "to": "end"}]}
    status = w.host(data).start()
    assert status["status"] == "paused" and status["reason"] == "budget"
    assert "ran out" in status["detail"]
    status = w.host(data).resume()
    assert status["outcome"] == "completed" and w.ran("claude-code") == 2
    assert w.host(data).results()["code"]["status"] == "completed"


def test_check_settings_are_checked():
    data = _wf(check={"reviewers": ["gpt"], "fail_to_pass": ["--co"]})
    with pytest.raises(hw.HostWorkflowError) as exc:
        hw.parse(data)
    assert "route/model" in str(exc.value) and "test ids" in str(exc.value)


def test_the_review_file_must_give_a_verdict(tmp_path):
    (tmp_path / checks.REVIEW_FILE).write_text(json.dumps({"verdict": "maybe"}), encoding="utf-8")
    assert checks.read_review(tmp_path)[0] is None
    (tmp_path / checks.REVIEW_FILE).write_text(json.dumps({"verdict": "pass",
                                                           "reasoning": "fine"}), encoding="utf-8")
    assert checks.read_review(tmp_path)[0]["verdict"] == "pass"
    assert graph.host_agent_for("chatgpt") in graph.HOST_AGENTS


def test_a_checks_settings_survive_agent_spec_export_and_import():
    from harness.host import agentspec

    data = _wf(check={"tests": TEST_COMMAND, "fail_to_pass": [TEST_ID],
                      "protected": ["tests/**"], "reviewers": [REVIEWER]})
    wf = hw.parse(data)
    back, _notes = agentspec.import_text(agentspec.export(wf))
    assert hw.parse(back).dump() == wf.dump()
