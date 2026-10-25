# tests/review_gate/test_selector_takeup.py
# Purpose: Checks that a resumed run takes up the browser acceptance session its origin
#   recorded on the same revision and gives that session's unfound selectors their
#   author's correction turn, without a new browser call and never to the builder.
# Used by: pytest (scripts/run_tests.py collects it); its helpers _origin, _hooks,
#   _build and REV are imported by tests/review_gate/test_approval_adversarial.py,
#   test_correction_turn_takeup.py, test_replay_agreement.py and test_turn_backed.py.
#
# The resumed loop judges its candidate under its loop id (candidate-a-b7) while the
# origin recorded the session under the build's id (candidate-a): the revision links
# them.

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

from harness.record import events
from harness.record.audit import AuditLog
from harness.specialists import runners, selector_fix
from harness.specialists.engine import Hooks

REV = "193f20b9d1f5ad516221e7f9048ac5f41480daab"
LAUNCH = {"event": "app_launch", "ticket_id": "T-1", "round": 7, "candidate_id": "candidate-a",
          "revision": REV, "status": "resolved", "resolved_from": "builder",
          "services": [{"name": "web", "runtime": "python", "argv": ["python", "-m", "app"]}],
          "open": {"service": "web", "path": "/"},
          "environment": {"python": {"env": "run-o/candidate-a", "scope": "candidate-a"}}}


# Writes an origin run (run-o1) whose audit records candidate-a's launch, readiness and
# a failed browser acceptance check in round 7 with `assertions` and `corrections`,
# plus the session's steps.json. Returns: the origin run directory.
def _origin(tmp: Path, assertions, corrections=()):
    origin = tmp / "runs" / "run-o1"
    (origin / "specialists" / "acceptance" / "candidate-a-r7").mkdir(parents=True)
    (origin / "specialists" / "acceptance" / "candidate-a-r7" / "steps.json").write_text(
        json.dumps([{"n": 1, "op": "goto", "path": "/"}]))
    rows = [LAUNCH,
            {"event": "app_readiness", "ticket_id": "T-1", "round": 7, "candidate_id": "candidate-a",
             "revision": REV, "ready": True},
            {"event": "specialist_checked", "ticket_id": "T-1", "round": 7, "stage": "acceptance",
             "role": "browser_acceptance", "profile": "browser-acceptance@1", "revision": REV,
             "outcome": "failed", "authority": "blocking", "blocking": True, "reproduced": True,
             "summary": "2 of 3 assertions failed", "candidate_id": "candidate-a",
             "assertions": assertions, "artifacts": "specialists/acceptance/candidate-a-r7",
             "label": "Browser acceptance", "corrections": list(corrections)}]
    (origin / "audit.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    return origin


# Builds specialist engine Hooks for run run-o2 resuming from `origin`, with one
# blocking browser acceptance specialist and no traced runner.
# Returns: (hooks, the run's AuditLog).
def _hooks(tmp: Path, origin: Path):
    ba = SimpleNamespace(role="browser_acceptance", stage="acceptance", model=None,
                         timeout_seconds=60,
                         profile=SimpleNamespace(ref="browser-acceptance@1",
                                                 authority=SimpleNamespace(kind="blocking")))
    team = SimpleNamespace(specialists=[ba], app=None, viewports=None,
                           get=lambda role: ba if role == "browser_acceptance" else None)
    audit = AuditLog(tmp / "runs", "run-o2")
    cfg = SimpleNamespace(runs_root=tmp / "runs", gate=SimpleNamespace(denylist_paths=()))
    h = Hooks(team=team, traced=None, config=cfg, config_path=tmp / "c.yaml", run_id="run-o2",
              audit=audit, repo=tmp, worktree_root=tmp / "wt", create_worktree=None,
              commit_all=None, origin_dir=origin)
    return h, audit


# Returns the resumed loop's build: candidate id candidate-a-b7 at revision REV, with
# an empty diff and a tree directory under tmp.
def _build(tmp: Path):
    from harness.models import BuildResult, Diff, SuiteResults

    tree = tmp / "tree"
    tree.mkdir(exist_ok=True)
    return BuildResult(builder_id="builder-a", approach_id="candidate-a-b7", branch="b7",
                       model="m", family="f", diff=Diff(patch="", files=(), lines_changed=0),
                       test_results=SuiteResults(passed=True, command="", summary=""),
                       worktree_path=str(tree), candidate_id="candidate-a-b7", commit_sha=REV)


NOT_FOUND = [{"id": "A1", "kind": "assert_visible", "passed": True, "selector": "h1", "matches": 1},
             {"id": "A6", "kind": "assert_visible", "passed": False, "matches": 0,
              "selector": "button[aria-label='Filter by work']", "expected": "visible"},
             {"id": "A26", "kind": "assert_visible", "passed": False, "matches": 0,
              "selector": "label:has-text('Tags') input", "expected": "visible"}]


# Checks that the recorded session's unfound selectors (A6, A26) get one correction
# turn with the origin's launch, no browser call is made, the corrected result passes,
# and the launch and the check are recorded as taken up.
def test_the_recorded_session_is_taken_up_and_given_the_correction_turn(tmp_path, monkeypatch):
    origin = _origin(tmp_path, NOT_FOUND)
    h, audit = _hooks(tmp_path, origin)
    seen: dict = {}

    # Stand-in correct_recorded: records what it was given, marks every failed
    # assertion as offered and corrected, and settles the result as passed.
    async def corrected(r, **kw):
        seen.update(app=kw["app"], round=kw["round_no"], ids=[a["id"] for a in r.assertions
                                                              if selector_fix.not_found(a)])
        for a in r.assertions:
            if not a["passed"]:
                # The turn on the record, as selector_fix.correct marks it.
                a["offered"] = {"round": 7, "answered": "asked"}
                a["corrected"] = {"from": a["selector"], "reason": "stand-in"}
            a["passed"] = True
        r.corrections = [{"assertion": "A6", "result": "passed"}]
        runners.settle(r)
        return True
    monkeypatch.setattr(runners, "correct_recorded", corrected)

    # Stand-in traced runner: any browser call fails the test.
    async def no_call(**_kw):
        raise AssertionError("no browser call is made: the session is taken up")
    h.traced = no_call
    out = asyncio.run(h.check_candidate(SimpleNamespace(id="T-1"), _build(tmp_path), 7))
    [r] = out
    assert seen["ids"] == ["A6", "A26"] and seen["round"] == 7
    # The launch the session ran with: the origin's record, its candidate's environment.
    assert seen["app"]["environment"]["python"]["scope"] == "candidate-a"
    assert seen["app"]["services"] == LAUNCH["services"]
    assert r.outcome == "passed" and h.required_results("candidate-a-b7")["browser_acceptance"][0]
    rows = [json.loads(x) for x in audit.path.read_text().splitlines()]
    [sc] = [x for x in rows if x["event"] == "specialist_checked"]
    assert sc["outcome"] == "passed" and sc["corrections"] == [{"assertion": "A6", "result": "passed"}]
    [took] = [x for x in rows if x["event"] == "resume_take_up" and x.get("check") == "browser_acceptance"]
    assert "were given to their author in this run (one call)" in took["detail"]
    # Its launch is taken up as recorded (not resolved or started again).
    assert [x["check"] for x in rows if x["event"] == "resume_take_up"] == ["app_launch",
                                                                            "browser_acceptance"]


# Checks that a session failing on behaviour (the element exists) or already corrected
# is taken up as recorded (failed, blocking) without a correction turn.
def test_a_session_already_corrected_or_failing_on_behaviour_is_taken_up_as_it_was(tmp_path,
                                                                                   monkeypatch):
    called: list = []

    # Stand-in correct_recorded: records each call.
    async def corrected(r, **kw):
        called.append(r)
        return True
    monkeypatch.setattr(runners, "correct_recorded", corrected)
    behaviour = [dict(NOT_FOUND[1], matches=1)]
    for i, (assertions, corrections) in enumerate([(behaviour, ()),
                                                   (NOT_FOUND, [{"assertion": "A6"}])]):
        tmp = tmp_path / str(i)
        origin = _origin(tmp, assertions, corrections)
        h, _audit = _hooks(tmp, origin)
        [r] = asyncio.run(h.check_candidate(SimpleNamespace(id="T-1"), _build(tmp), 7))
        assert r.outcome == "failed" and r.blocking
    assert called == []


# Checks that a SpecialistChecked event with corrections keeps them through the audit log
# (written and parsed back), and that an older record written without corrections reads
# back with [].
def test_the_record_keeps_corrections_and_an_older_record_reads_without_them(tmp_path):
    fields = {"ticket_id": "T-1", "round": 7, "stage": "acceptance", "role": "browser_acceptance",
              "profile": "p", "revision": REV, "outcome": "failed", "authority": "blocking",
              "blocking": True, "summary": ""}
    fixed = [{"assertion": "A6", "result": "passed"}]
    audit = AuditLog(tmp_path / "runs", "run-c")
    audit.record(events.SpecialistChecked(**fields, corrections=fixed))
    [row] = [json.loads(ln) for ln in (tmp_path / "runs" / "run-c" / "audit.jsonl")
             .read_text().splitlines() if json.loads(ln).get("event") == "specialist_checked"]
    assert row["corrections"] == fixed
    assert events.parse(row).corrections == fixed
    older = {k: v for k, v in row.items() if k != "corrections"}
    assert events.parse(older).corrections == []
    assert events.SpecialistChecked(**fields).corrections == []
