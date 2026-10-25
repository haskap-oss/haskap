# tests/execution/test_resume_take_up_rules.py
# Purpose: Checks the edge rules by which a resumed run takes up finished work (checks, browser
#   results, calls, loop calls) and records when it does not.
# Used by: pytest (scripts/run_tests.py collects it).
# harness.record.taken_up keeps a finished check's recorded result only when it is shown whole
# and on the same tree; harness.agents.resume_notes puts on the resumed run's record each
# finished call it takes up under an earlier text, and each it asks again.
# tests/execution/test_resume_after_rewording_journey.py runs them end to end.

from __future__ import annotations

import json
from pathlib import Path

import pytest

from harness.agents import resume_lineage, resume_notes
from harness.decide import efficacy
from harness.models import Role
from harness.record import taken_up
from harness.record.audit import AuditLog
from harness.record.checks import DETAIL_CHARS

TREE = "e943bd032851b800e362c149effbd535ae4a0f47"
EVIDENCE = {"claim": "the suite fails", "command": "python -m pytest -q test_env.py",
            "observed": "1 failed", "test_path": "", "test_source": ""}
# The efficacy rule and inputs the origin's build decided with: no documentation task.
RULE = efficacy.rule_of(documentation="", test_command="pytest -q")


# Writes tmp_path/runs/run-origin: a working-state index for candidate-a on TREE and an audit
# with the first round's security review call (conversation abc), suite and efficacy results, two
# verdicts and an evidence rerun.
# Inputs: detail, failing and outcome shape the recorded suite result.
# Returns: the run directory.
def _origin(tmp_path: Path, *, detail: str = "F..\n1 failed in 0.1s", failing=("t.py::a",),
            outcome: str = "failed", rule: str | None = RULE) -> Path:
    run = tmp_path / "runs" / "run-origin"
    (run / "working-state").mkdir(parents=True)
    (run / "working-state" / "index.jsonl").write_text(json.dumps(
        {"kind": "candidate", "round": 1, "candidate_id": "candidate-a", "tree": TREE,
         "commit": "c1"}) + "\n")
    rows = [
        {"event": "run_start"},
        {"event": "role_ended", "stage": "review", "role": "security_reviewer", "round": 1,
         "candidate_id": "candidate-a", "outcome": "ok"},
        {"event": "plan_call", "stage": "review", "role": "security_reviewer", "round": 1,
         "candidate_id": "candidate-a", "outcome": "ok", "conversation_id": "abc"},
        {"event": "check_ended", "check": "tests", "round": 1, "candidate_id": "candidate-a",
         "outcome": outcome, "detail": detail},
        {"event": "build", "round": 1, "candidate_id": "candidate-a",
         "failing_tests": list(failing), "flaky_suspected": False, "efficacy_outcome": "new_code",
         "efficacy_detail": "all new", "efficacy_already_failing": [], "base_has_no_suite": False,
         **({"efficacy_rule": rule} if rule is not None else {})},
        {"event": "check_ended", "check": "efficacy", "round": 1, "candidate_id": "candidate-a",
         "outcome": "new_code", "detail": "all new"},
        {"event": "verdict", "round": 1, "candidate_id": "candidate-a", "role": "architecture_reviewer",
         "evidence": None},
        {"event": "verdict", "round": 1, "candidate_id": "candidate-a", "role": "security_reviewer",
         "evidence": EVIDENCE},
        {"event": "evidence_rerun", "round": 1, "candidate_id": "candidate-a",
         "role": "security_reviewer", "outcome": "inconclusive", "detail": "as it was worded"},
    ]
    (run / "audit.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    return run


# A finished suite result is kept only for the same round, candidate and tree, and is run again
# when its summary may have been cut or its failure names no test; efficacy is kept too.
def test_a_finished_suite_is_kept_only_whole_and_on_the_same_tree(tmp_path):
    o = taken_up.Origin(_origin(tmp_path))
    got = o.suite(1, "candidate-a", TREE, "pytest -q")
    assert got is not None and not got.passed and got.failing_tests == ("t.py::a",)
    assert got.summary == "F..\n1 failed in 0.1s"
    assert o.suite(1, "candidate-a", "another-tree", "pytest -q") is None
    assert o.suite(2, "candidate-a", TREE, "pytest -q") is None
    # A summary the record may have cut, and a failure naming no test (it may
    # not have run at all), are run again.
    cut = taken_up.Origin(_origin(tmp_path / "cut", detail="x" * DETAIL_CHARS))
    assert cut.suite(1, "candidate-a", TREE, "pytest -q") is None
    nothing = taken_up.Origin(_origin(tmp_path / "none", failing=()))
    assert nothing.suite(1, "candidate-a", TREE, "pytest -q") is None
    assert o.efficacy(1, "candidate-a", TREE, rule=RULE).outcome == "new_code"


# A recorded efficacy result is taken up only when it was decided by the same rule with the same
# inputs: one recorded with no rule, by an earlier rule, or for a task that is now a
# documentation task is decided again, and the preview says it runs again.
def test_an_efficacy_result_decided_under_another_rule_is_decided_again(tmp_path):
    from harness.record import resume_identity

    doc = efficacy.rule_of(documentation="the task names only documentation to change "
                                         "(README.md)", test_command="pytest -q")
    assert doc != RULE
    o = taken_up.Origin(_origin(tmp_path))
    assert o.efficacy(1, "candidate-a", TREE, rule=doc) is None
    assert o.efficacy(1, "candidate-a", TREE, rule="") is None
    for name, rule in (("none", None), ("older", "v1:" + RULE.split(":", 1)[1])):
        run = _origin(tmp_path / name, rule=rule)
        assert taken_up.Origin(run).efficacy(1, "candidate-a", TREE, rule=RULE) is None, name
        rows = [json.loads(x) for x in (run / "audit.jsonl").read_text().splitlines()]
        kept = {e["check"]: e["kept"] for e in resume_identity.evidence(run, rows)}
        assert kept["efficacy"] is False and kept["tests"] is True, (name, kept)
    run = _origin(tmp_path / "same")
    rows = [json.loads(x) for x in (run / "audit.jsonl").read_text().splitlines()]
    assert {e["check"]: e["kept"] for e in resume_identity.evidence(run, rows)}["efficacy"]


# An evidence rerun's witness is kept only for the same evidence (a newly added empty field
# still matches), and the order the coordinator was told the verdicts in is kept.
def test_a_witness_is_kept_only_for_the_same_evidence(tmp_path):
    o = taken_up.Origin(_origin(tmp_path))
    assert o.witness(1, "candidate-a", "security_reviewer", TREE, dict(EVIDENCE))["detail"] \
        == "as it was worded"
    # A field added to the evidence since, left empty: the same witness.
    assert o.witness(1, "candidate-a", "security_reviewer", TREE, {**EVIDENCE, "new": ""})
    assert o.witness(1, "candidate-a", "security_reviewer", TREE,
                     {**EVIDENCE, "command": "pytest -q other.py"}) is None
    assert o.witness(1, "candidate-a", "security_reviewer", TREE, {**EVIDENCE, "new": "x"}) is None
    # The order its coordinator was told the verdicts in.
    assert o.verdict_order(1, "candidate-a") == ["architecture_reviewer", "security_reviewer"]


# Builds a resume_notes.Watch for the security reviewer's round 1 call on candidate-a in a fresh
# resumed run, replaying from the origin's store unless replay is False.
# Returns: (watch, its audit log).
def _watch(tmp_path, origin: Path, *, replay: bool = True):
    audit = AuditLog(tmp_path / "runs", "run-resumed")
    kwargs = {"replay_from": (origin / "conversations") if replay else None}
    # Each its own run: the n-th call at a place is matched to the n-th the origin finished there.
    w = resume_notes.Watch(audit=audit, origin_store=origin / "conversations", run_id=str(tmp_path),
                           stage="review", role=Role.SECURITY_REVIEWER, ticket_id="T-1", rnd=1,
                           candidate_id="candidate-a", builder_id=None, kwargs=kwargs)
    return w, audit


# Returns: the run's resume_take_up records, or [] when it has no audit file yet.
def _said(audit) -> list[dict]:
    path = audit.dir / "audit.jsonl"
    return [r for r in (json.loads(x) for x in path.read_text().splitlines())
            if r["event"] == "resume_take_up"] if path.exists() else []


# A finished call that is asked again is recorded once, before it is asked, with why; when the
# stage does not take up its work here, the record says that instead.
def test_a_finished_call_asked_again_is_said_before_it_is_asked(tmp_path):
    origin = _origin(tmp_path)
    w, audit = _watch(tmp_path / "a", origin)
    w.before(found=False)
    [said] = _said(audit)
    assert said["kind"] == "asked_again" and said["conversation_id"] == "abc"
    assert "no conversation it recorded is this call as it is now" in said["detail"]
    w.after(replayed=False)
    assert len(_said(audit)) == 1, "said once"
    # Not taken up by the stage's own rule (another candidate, base, inputs).
    w, audit = _watch(tmp_path / "b", origin, replay=False)
    w.before(found=False)
    assert "does not take up its work here" in _said(audit)[0]["detail"]


# A call taken up under an earlier text records which text; one found under its current text
# records nothing.
def test_a_call_taken_up_under_an_earlier_text_says_which(tmp_path):
    origin = _origin(tmp_path)
    resume_lineage.note(origin / "conversations", "f" * 32, "the run-environment directive as earlier text 2")
    w, audit = _watch(tmp_path / "a", origin)
    w.before(found=True)
    assert _said(audit) == []
    w.after(replayed=True, found_hex="f" * 32)
    [said] = _said(audit)
    assert said["kind"] == "answer" and said["earlier"] == [
        "the run-environment directive as earlier text 2"]
    # A call found under the text it has now says nothing.
    w, audit = _watch(tmp_path / "b", origin)
    w.before(found=True)
    w.after(replayed=True, found_hex="0" * 32)
    assert _said(audit) == []


# A call at a place the origin never finished (the second round) records nothing.
def test_a_call_the_origin_never_finished_is_not_accounted_for(tmp_path):
    origin = _origin(tmp_path)
    audit = AuditLog(tmp_path / "runs", "run-resumed")
    w = resume_notes.Watch(audit=audit, origin_store=origin / "conversations", run_id="run-x",
                           stage="review", role=Role.SECURITY_REVIEWER, ticket_id="T-1", rnd=2,
                           candidate_id="candidate-a", builder_id=None,
                           kwargs={"replay_from": origin / "conversations"})
    w.before(found=False)
    w.after(replayed=False)
    assert _said(audit) == []


# ------------------------------------------------------------------ browser roles and briefs

REV = "3f462220653e7d0326106d93593bd52c54cb673c"
ASSERTIONS = [{"id": "A1", "kind": "assert_text", "selector": "body", "expected": "Attempt 1",
               "actual": "Generator", "passed": False},
              {"id": "A2", "kind": "assert_count", "selector": "input[type=file]", "expected": 0,
               "actual": 0, "passed": True}]


# Writes an origin run whose round 1 candidate was checked in a browser: the launch and
# readiness, the browser agent's measured result, and the failed acceptance tests as recorded,
# with their screenshot and log artifacts.
# Returns: the run directory.
def _browser_origin(tmp_path: Path) -> Path:
    run = tmp_path / "runs" / "run-origin"
    (run / "specialists" / "acceptance" / "candidate-a-r1").mkdir(parents=True)
    (run / "specialists" / "acceptance" / "candidate-a-r1" / "shot-1.png").write_bytes(b"png")
    (run / "specialists" / "tests" / "candidate-a-r1").mkdir(parents=True)
    (run / "specialists" / "tests" / "candidate-a-r1" / "output.log").write_text("F\n")
    at = {"ticket_id": "T-1", "round": 1, "candidate_id": "candidate-a", "revision": REV}
    rows = [
        {"event": "run_start"},
        {"event": "acceptance_tests", "ticket_id": "T-1", "commit": "c", "rejected": "",
         "base_results": {}},
        {"event": "acceptance_tests_run", **at, "results": {"t.py::a": "failed"},
         "failures": {"t.py::a": {"kind": "assertion", "cause": "expected 2", "excerpt": "E 1 != 2"}},
         "log": "specialists/tests/candidate-a-r1/output.log"},
        {"event": "app_launch", **at, "status": "resolved", "resolved_from": "builder",
         "services": [], "open": {}, "environment": {}, "evidence": [], "problems": [],
         "hints": [], "from_run": ""},
        {"event": "app_readiness", **at, "ready": True, "phase": "ready", "service": "web",
         "detail": "ready", "services": [], "log": "", "artifacts": "", "stopped": {}},
        {"event": "specialist_checked", **at, "stage": "acceptance", "role": "browser_acceptance",
         "profile": "browser-acceptance@1", "outcome": "failed", "authority": "blocking",
         "blocking": True, "summary": "1 of 2 assertions failed; replaying the recorded steps "
         "without the model failed the same way.", "reproduced": True, "assertions": ASSERTIONS,
         "findings": [], "dropped": [], "screenshots": [{"id": "s1", "path":
         "specialists/acceptance/candidate-a-r1/shot-1.png"}], "console_errors": [],
         "page_errors": ["error: 422"], "blocked": [],
         "artifacts": "specialists/acceptance/candidate-a-r1", "label": "Browser acceptance",
         "answer": {"checks": []}, "inspected": {}, "classification": "application",
         "evidence": ["replaying the recorded steps without the model failed the same way"],
         "uncertainty": ""},
    ]
    (run / "audit.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    return run


# Builds engine.Hooks, without its constructor, for a resumed run taking up from `origin`: a
# blocking browser acceptance specialist, a traced call that must not happen, and the origin's
# acceptance tests.
def _engine(tmp_path: Path, origin: Path, asked: list):
    import asyncio  # noqa: F401 - not used here; each caller imports its own
    from types import SimpleNamespace

    from harness.specialists import engine, runners

    # Records the role asked, then fails: no browser agent may be asked.
    async def traced(**kw):
        asked.append(kw.get("role"))
        raise AssertionError("a browser agent was asked")

    h = engine.Hooks.__new__(engine.Hooks)
    ba = SimpleNamespace(profile=SimpleNamespace(ref="browser-acceptance@1",
                                                 authority=SimpleNamespace(kind="blocking")))
    h.team = SimpleNamespace(get=lambda r: ba if r == "browser_acceptance" else None, app=None,
                             specialists=[SimpleNamespace(role="browser_acceptance", profile=ba.profile)],
                             shares=lambda a, b: False)
    h.traced, h.config, h.config_path = traced, SimpleNamespace(
        gate=SimpleNamespace(denylist_paths=())), None
    h.audit = AuditLog(tmp_path / "runs", "run-resumed")
    h.run_dir = h.audit.dir
    h.origin_dir = origin
    h.results, h.by_diff, h.test_runs = {}, {}, {}
    h.tests = runners.AcceptanceTests(files={"t.py": "def test_a(): assert 1 == 2\n"}, tests=[],
                                      untestable=[], base_results={}, commit="c", rejected="")
    h.tests_from_origin = True
    return h


# Returns: a stand-in build of candidate-a at `revision` with an empty diff.
def _build(tmp_path, revision=REV):
    from types import SimpleNamespace

    from harness.models import Diff

    return SimpleNamespace(candidate_id="candidate-a", builder_id="builder-a", commit_sha=revision,
                           worktree_path=str(tmp_path / "wt"),
                           diff=Diff(patch="", files=(), lines_changed=0))


# A browser result measured in the origin is taken up whole with its launch and artifacts: no
# agent is asked, nothing is launched, and the coordinator is told the origin's result word
# for word.
def test_a_browser_result_measured_in_the_origin_is_taken_up_whole(tmp_path):
    import asyncio
    from types import SimpleNamespace

    origin = _browser_origin(tmp_path)
    asked: list = []
    h = _engine(tmp_path, origin, asked)
    h.launch_for = lambda *a, **k: (_ for _ in ()).throw(AssertionError("launched again"))
    [r] = asyncio.run(h._check_candidate(SimpleNamespace(id="T-1"), _build(tmp_path), 1))
    assert asked == []
    assert (r.outcome, r.blocking, r.reproduced) == ("failed", True, True)
    assert r.assertions == ASSERTIONS
    # What the coordinator is told is the origin's, word for word: the failed
    # assertion, the page's error, the acceptance tests and why they failed.
    brief = h.coordinator_brief("candidate-a")
    assert "Browser acceptance on revision 3f462220653e: FAILED. 1 of 2 assertions failed" in brief
    assert "assertion A1 failed" in brief and "page reported: error: 422" in brief
    assert "Acceptance tests on this candidate: 0 of 1 pass" in brief and "expected 2" in brief
    # Its evidence came along: the screenshot and the tests' output are this run's too.
    assert (h.run_dir / "specialists" / "acceptance" / "candidate-a-r1" / "shot-1.png").exists()
    assert (h.run_dir / "specialists" / "tests" / "candidate-a-r1" / "output.log").exists()
    rows = [json.loads(x) for x in (h.audit.dir / "audit.jsonl").read_text().splitlines()]
    names = [r["event"] for r in rows]
    assert {"app_launch", "app_readiness", "specialist_checked", "acceptance_tests_run"} <= set(names)
    ended = {r["check"]: r for r in rows if r["event"] == "check_ended"}
    assert ended["app_launch"]["taken_up_from"] == "run-origin"
    assert ended["acceptance_tests"]["taken_up_from"] == "run-origin"
    [run] = [r for r in rows if r["event"] == "acceptance_tests_run"]
    assert run["failures"]["t.py::a"]["cause"] == "expected 2"
    assert [r["check"] for r in rows if r["event"] == "resume_take_up"] == [
        "acceptance_tests", "app_launch", "browser_acceptance"]


# A different revision is checked again: the launch is attempted.
def test_another_revision_is_checked_again(tmp_path):
    import asyncio
    from types import SimpleNamespace

    import pytest

    origin = _browser_origin(tmp_path)
    h = _engine(tmp_path, origin, [])
    h.tests = None

    # Stand-in launch that raises, showing the check ran again.
    def launch(*a, **k):
        raise RuntimeError("checked again")

    h.launch_for = launch
    with pytest.raises(RuntimeError, match="checked again"):
        asyncio.run(h._check_candidate(SimpleNamespace(id="T-1"), _build(tmp_path, "0" * 40), 1))


# The preview keeps a finished browser check by the rule the resume uses; one that started and
# left no result runs again, putting the round's coordinator and the next round's builder at
# risk of being asked again.
def test_the_preview_names_what_a_resume_computes_again_and_the_calls_given_it(tmp_path):
    from harness.record import resume_identity

    run = _browser_origin(tmp_path)
    rows = [json.loads(x) for x in (run / "audit.jsonl").read_text().splitlines()]
    rows.insert(1, {"event": "build", "round": 1, "candidate_id": "candidate-a"})
    rows.insert(2, {"event": "role_started", "round": 1, "candidate_id": "candidate-a",
                    "role": "browser_acceptance", "stage": "acceptance"})
    (run / "audit.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    calls = [{"role": "synthesizer", "round": 1, "state": "same call"},
             {"role": "builder", "round": 1, "state": "same call"},
             {"role": "builder", "round": 2, "state": "same call"}]
    ev = resume_identity.evidence(run, rows)
    assert {e["check"]: e["kept"] for e in ev} == {"acceptance_tests": True,
                                                    "browser_acceptance": True}
    assert resume_identity.at_risk(ev, calls) == []
    left = [r for r in rows if r["event"] != "specialist_checked"]
    (run / "audit.jsonl").write_text("".join(json.dumps(r) + "\n" for r in left))
    ev = resume_identity.evidence(run, left)
    assert {e["check"]: e["kept"] for e in ev}["browser_acceptance"] is False
    assert [(c["role"], c["round"]) for c in resume_identity.at_risk(ev, calls)] == [
        ("synthesizer", 1), ("builder", 2)]


# A result the origin itself took up from an earlier run is kept again by the next resume
# rather than the suite being run.
def test_a_result_the_origin_itself_took_up_is_kept_by_the_next_resume(tmp_path):
    run = _origin(tmp_path)
    rows = [json.loads(x) for x in (run / "audit.jsonl").read_text().splitlines()]
    for r in rows:
        if r["event"] == "check_ended":
            r["taken_up_from"] = "run-earlier"
    (run / "audit.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    o = taken_up.Origin(run)
    assert o.suite(1, "candidate-a", TREE, "pytest -q") is not None
    assert o.efficacy(1, "candidate-a", TREE, rule=RULE) is not None


# ------------------------------------------------------------------ the follow-up design

THREAD = "01a1300f-5c54-7823-92f7-60a92f0519a6"
DEFINITION = {"stack": {"plan": {"delegation_required": {
    "rnd_compare": {"min": 1, "name": "Delegated research and preparation"}}}}}


# Writes tmp_path/runs/run-research: the lead's research call finished on the ChatGPT plan
# (conversation a..., thread THREAD) and a separate correction call that paused at the plan's
# limit (b...); with `helped`, a finished delegation and its delegation-tree record.
# Returns: the run directory.
def _research_run(tmp_path: Path, *, helped: bool = False) -> Path:
    run = tmp_path / "runs" / "run-research"
    for key, status, answer in (("a" * 32, "completed", {"approaches": []}),
                                ("b" * 32, "paused", None)):
        (run / "conversations" / key).mkdir(parents=True)
        (run / "conversations" / key / "plan.json").write_text(json.dumps(
            {"key": key, "role": "rnd_compare", "status": status, "answer": answer,
             "thread_id": THREAD if answer else "other-thread", "provider": "openai"}))
    call = {"event": "plan_call", "stage": "compare", "role": "rnd_compare",
            "provider": "openai", "route": "chatgpt", "model": "openai/gpt-6.1-sol"}
    rows = [{"event": "run_start"},
            {**call, "conversation_id": "a" * 32, "thread_id": THREAD, "outcome": "ok"},
            {**call, "conversation_id": "b" * 32, "thread_id": "other-thread", "outcome": "paused"}]
    if helped:
        rows += [{"event": "delegation_requested", "node_id": "d1", "parent_role": "rnd_compare",
                  "depth": 1},
                 {"event": "delegation_finished", "node_id": "d1", "outcome": "finished"}]
        # The helper's record in the run's delegation tree, which the resume
        # takes over (and the preview reads, blueprint_run.recorded_tree).
        (run / "delegations").mkdir(parents=True)
        (run / "delegations" / "d1.json").write_text(json.dumps(
            {"id": "d1", "status": "done", "parent": "rnd_compare", "parent_role": "rnd_compare",
             "stage": "compare", "depth": 1, "round": None, "ticket_id": "T-1",
             "result": {"report": "finding"}}))
    (run / "audit.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    return run


# Returns the preview rows for that run: the finished call taken up, the paused one asked again.
def _rows():
    return [{"conversation_id": "a" * 32, "role": "rnd_compare", "action": "take_up",
             "detail": "finished"},
            {"conversation_id": "b" * 32, "role": "rnd_compare", "action": "ask_again",
             "detail": "rollout not found"}]


# When the required helper contribution is missing, the preview says the finished research is
# taken up and continued once in its own thread, and the other call at its place keeps its own
# action (asked again: nothing marks it as not made); without the runtime's record of that thread
# it continues in a new thread with a handoff.
def test_the_preview_says_the_correction_goes_on_in_the_taken_up_call_s_thread(tmp_path):
    from harness.record import resume_identity
    from harness.ui import resume_words

    run = _research_run(tmp_path)
    audit = [json.loads(x) for x in (run / "audit.jsonl").read_text().splitlines()]
    state = tmp_path / "state"
    rollout = state / "codex" / "openai" / "sessions" / "2026" / "10" / "12"
    rollout.mkdir(parents=True)
    (rollout / f"rollout-2026-10-12T05-00-00-{THREAD}.jsonl").write_text("{}\n")
    got = {r["conversation_id"][:1]: r for r in resume_identity.followups(
        run, audit, _rows(), DEFINITION, state_dir=state)}
    assert got["a"]["action"] == "take_up_then_continue" and got["a"]["thread_id"] == THREAD
    assert "requires 1 helper contribution(s) and the run recorded 0" in got["a"]["detail"]
    assert "requests on chatgpt (openai/gpt-6.1-sol)." in got["a"]["detail"]
    assert got["b"]["action"] == "ask_again"
    said = resume_words.words({"calls": list(got.values())})
    assert said["continued"] == 1 and said["asked_again"] == 1 and "not_made" not in said
    assert any("continued in its own thread" in line for line in said["lines"])
    # Without the runtime's record of that thread: a new thread, with a handoff.
    got = {r["conversation_id"][:1]: r for r in resume_identity.followups(
        run, audit, _rows(), DEFINITION, state_dir=tmp_path / "elsewhere")}
    assert "handoff" in got["a"]["detail"]


# A lead whose helpers contributed is taken up as it is; a workflow that requires no helpers
# leaves the rows unchanged.
def test_a_lead_whose_helpers_contributed_is_taken_up_as_it_is(tmp_path):
    from harness.record import resume_identity

    run = _research_run(tmp_path, helped=True)
    audit = [json.loads(x) for x in (run / "audit.jsonl").read_text().splitlines()]
    got = {r["conversation_id"][:1]: r for r in resume_identity.followups(
        run, audit, _rows(), DEFINITION)}
    assert got["a"]["action"] == "take_up" and got["b"]["action"] == "ask_again"
    # A workflow that requires no helpers: nothing changes.
    assert resume_identity.followups(run, audit, _rows(), {}) == _rows()


# ------------------------------------------------------------------ lineage and place

# A resume of a resume normalises branch names from every run of its lineage, not only the
# immediate origin's, so an answer naming an older run's branch is the same call by text.
def test_a_resume_of_a_resume_normalizes_every_run_of_its_lineage(tmp_path):
    from harness.agents.sdk_stages import call_identity, resume_lineage
    from harness.config import load_config
    from harness.runtime.git_ops import opaque_branch_name

    runs = tmp_path / "runs"
    for rid, came in (("run-c", "run-b"), ("run-b", "run-a"), ("run-a", "")):
        (runs / rid).mkdir(parents=True)
        (runs / rid / "audit.jsonl").write_text(json.dumps(
            {"event": "run_start", "run_id": rid, "resumed_from": came}) + "\n")
    (tmp_path / "repo").mkdir()
    config = load_config(Path(__file__).resolve().parents[2] / "config" / "pipeline.yaml",
                         repo_path=tmp_path / "repo").model_copy(update={"runs_root": runs})
    assert resume_lineage(config, "run-c") == [runs / "run-c", runs / "run-b", runs / "run-a"]
    branch = opaque_branch_name("run-a-r1", config.builders[0].id)
    told = f"Start from {branch} and fix it."
    assert branch in call_identity(config, "T-1", ("run-d", "run-c"))(told), "the immediate origin only"
    normal = call_identity(config, "T-1", ("run-d", "run-c", "run-b", "run-a"))(told)
    assert branch not in normal and normal.startswith("Start from <branch of candidate-")


# The preview's place rule takes up each call finished at its place and asks again those after
# a check of their round that must run again; a call that is the same by text stays taken up.
def test_the_preview_simulates_the_place_rule_for_every_finished_call():
    from harness.record import resume_identity

    # Each the call the run's record says it finished at its place
    # (`at_place`, resume_notes): what the place rule takes.
    ids = [{"role": "builder", "round": 1, "conversation_id": "b1", "state": "different call",
            "at_place": 0},
           {"role": "security_reviewer", "round": 1, "conversation_id": "s1",
            "state": "different call", "at_place": 0},
           {"role": "synthesizer", "round": 1, "conversation_id": "c1", "state": "same call"},
           {"role": "builder", "round": 2, "conversation_id": "b2", "state": "different call",
            "at_place": 0}]
    got = resume_identity.verdicts(ids, [])
    assert [(v["conversation_id"], v["verdict"]) for v in got] == [
        ("b1", "take_up"), ("s1", "take_up"), ("c1", "take_up"), ("b2", "take_up")]
    assert got[0]["by"].startswith("its place") and got[2]["by"] == "its text"
    redone = [{"round": 1, "candidate_id": "candidate-a", "check": "tests", "kept": False}]
    got = {v["conversation_id"]: v for v in resume_identity.verdicts(ids, redone)}
    assert got["b1"]["verdict"] == "take_up", "the build came before the suite"
    assert got["s1"]["verdict"] == "ask_again" and "tests check of round 1" in got["s1"]["by"]
    assert got["c1"]["verdict"] == "take_up" and got["c1"]["by"] == "its text"
    assert got["b2"]["verdict"] == "ask_again"


# ------------------------------------------------------------------ readable as the resume reads it

RECOVERED = {"approaches": [{"id": "A1", "overview": "o", "tradeoffs": "t"}],
             "note": None, "ticket_invalid": False, "invalid_reason": None}


# Writes a completed rnd_compare plan.json holding `answer` under a fresh origin store.
# Returns: (store, key).
def _recorded(tmp_path: Path, answer) -> tuple[Path, str]:
    store = tmp_path / "run-origin" / "conversations"
    key = "c" * 32
    (store / key).mkdir(parents=True)
    (store / key / "plan.json").write_text(json.dumps(
        {"key": key, "role": "rnd_compare", "status": "completed", "answer": answer}))
    return store, key


# A recovered answer with null fields, which strict validation refuses, is read the way an
# arriving answer is: replayed, readable, and taken up by the runtime preview and the verdicts.
def test_a_recovered_answer_with_nulls_is_taken_up_and_the_preview_says_so(tmp_path):
    import uuid

    import pytest
    from pydantic import ValidationError

    from harness.agents import resume_lineage
    from harness.agents.schemas import CompareOut
    from harness.record import resume_identity
    from harness.subscription import plan_role, runtime_records

    with pytest.raises(ValidationError):
        CompareOut.model_validate(RECOVERED)
    store, key = _recorded(tmp_path, RECOVERED)
    got = plan_role.replayed_answer(CompareOut, store, tmp_path / "own", uuid.UUID(key))
    assert got is not None and got.approaches[0].id == "A1"
    assert resume_lineage.unreadable(store, key, CompareOut) == ""
    [row] = runtime_records.preview(store.parent)["calls"]
    assert row["action"] == "take_up"
    [v] = resume_identity.verdicts([{"role": "rnd_compare", "round": None, "conversation_id": key,
                                     "state": "same call"}], [])
    assert v["verdict"] == "take_up"


# An answer this version cannot read (wrong type, a required field missing, a key missing) is
# asked again by both the replay and the preview, and the calls after it are asked again too.
@pytest.mark.parametrize("bad", [
    {**RECOVERED, "approaches": "not a list"},
    # A required field missing (an approach without its overview): never taken
    # up with it unset.
    {**RECOVERED, "approaches": [{"id": "A1", "tradeoffs": "t"}]},
    {k: v for k, v in RECOVERED.items() if k != "approaches"}])
def test_an_answer_this_version_cannot_read_is_asked_again_in_both(tmp_path, bad):
    import uuid

    from harness.agents import resume_lineage
    from harness.agents.schemas import CompareOut
    from harness.record import resume_identity
    from harness.subscription import plan_role, runtime_records

    store, key = _recorded(tmp_path, bad)
    assert plan_role.replayed_answer(CompareOut, store, tmp_path / "own", uuid.UUID(key)) is None
    why = resume_lineage.unreadable(store, key, CompareOut)
    assert why
    [row] = runtime_records.preview(store.parent)["calls"]
    assert row["action"] == "ask_again" and why in row["detail"]
    ids = [{"role": "rnd_compare", "round": None, "conversation_id": key, "state": "same call",
            "unreadable": why},
           {"role": "builder", "round": 1, "conversation_id": "b1", "state": "different call"}]
    got = resume_identity.verdicts(ids, [])
    assert [v["verdict"] for v in got] == ["ask_again", "ask_again"], got
    assert "rnd_compare" in got[1]["by"], "what comes after it is no longer the origin's"


# A finished loop call is matched (resume_identity._LoopCalls) only to the span whose
# conversation its journal entry names; an entry naming none matches nothing, so the call is
# made again at its place.
def test_a_loop_call_is_taken_up_only_by_the_conversation_its_journal_names(tmp_path):
    from harness.loop import journal
    from harness.record import resume_identity

    # Writes a new run directory whose loop journal holds one started and finished call with
    # `result`.
    # Returns: the run directory.
    def run(result: dict) -> Path:
        d = tmp_path / f"run-{len(list(tmp_path.iterdir()))}"
        (d / journal.FILE).parent.mkdir(parents=True)
        at = "2026-10-15T10:00:00+00:00"
        (d / journal.FILE).write_text("".join(json.dumps(x) + "\n" for x in (
            {"event": "started", "op_id": "op1", "kind": "call", "state": "score",
             "agent": "evaluator", "at": at},
            {"event": "finished", "op_id": "op1", "at": at, "result": result})))
        return d

    span = {"conversation_id": "conv-1", "ts": "2026-10-15T10:00:00+00:00", "duration_ms": 10}
    named = resume_identity._LoopCalls(run({"output": {"x": 1}, "model": "m",
                                            "conversation_id": "conv-1"})).row(span, "m")
    assert named["state"] == "same call" and named["op_id"] == "op1"
    unnamed = resume_identity._LoopCalls(run({"output": {"x": 1}, "model": "m"})).row(span, "m")
    assert unnamed["state"] == "not checked", unnamed
