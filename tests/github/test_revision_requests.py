# tests/github/test_revision_requests.py
# Purpose: Checks the revision records and rules without a model: the revision plan's checks,
#   the revision journal, the lineage's revision limit, the budget a revision needs (refused
#   with too few requests left, then started through the existing budget-expansion flow), a
#   stale candidate, and the request limit `harness resume --revision` takes.
# Used by: pytest (scripts/run_tests.py collects it).
# The UI tests run the real UIState over the published-run world (tests/support/github_world.py:
#   a finished run whose candidate awaits approval); the Task Planner's turn and the revision
#   run's process are not started (their starters are replaced and what they were given is
#   checked).

from __future__ import annotations

import argparse
from pathlib import Path

from harness.record import revision as rev
from harness.record.revision import plan_problems

FACTS = {"feedback": "Refuse a per_page below 1. You may drop the rule: no new files.",
         "task": {"id": "T-1", "acceptance_criteria": [{"id": "AC1", "text": "a"},
                                                       {"id": "AC2", "text": "b"}],
                  "constraints": ["no new files"], "protected_files": ["data/in.csv"]}}
PLAN = {"reply": "r", "must_change": ["src/paginate.py: refuse per_page below 1"],
        "must_stay_unchanged": ["the name total_pages"], "criteria_to_reassess": ["AC1"],
        "requirements_changed": False, "revised_ticket": None, "dropped_constraints": [],
        "refusal": ""}


# Returns: a revised ticket (TicketOut, dumped) for FACTS' task with criteria and constraints.
def _ticket(constraints=("no new files",), protected=("data/in.csv",), id_="T-1"):
    return {"id": id_, "problem": "p", "definition_of_done": "d",
            "acceptance_criteria": ["a", "b", "c"], "constraints": list(constraints),
            "protected_files": list(protected)}


# The plan's checks: something must change, every criterion named exists, nothing is both to
#   change and to keep, a revised task is given exactly when requirements changed, keeps the id,
#   and drops a constraint only by quoting the feedback that drops it; a refusal is not checked.
def test_the_revision_plan_is_checked_by_rule():
    assert plan_problems(PLAN, FACTS) == []
    assert "must_change is empty" in plan_problems({**PLAN, "must_change": []}, FACTS)[0]
    assert "AC9" in plan_problems({**PLAN, "criteria_to_reassess": ["AC9"]}, FACTS)[0]
    both = {**PLAN, "must_stay_unchanged": ["SRC/paginate.py:  refuse per_page below 1"]}
    assert "both in must_change and must_stay_unchanged" in plan_problems(both, FACTS)[0]
    assert "exactly when" in plan_problems({**PLAN, "requirements_changed": True}, FACTS)[0]
    revised = {**PLAN, "requirements_changed": True, "revised_ticket": _ticket(),
               "criteria_to_reassess": ["AC3"]}
    assert plan_problems(revised, FACTS) == []
    assert "keep the task id" in plan_problems(
        {**revised, "revised_ticket": _ticket(id_="T-2")}, FACTS)[0]
    dropped = {**revised, "revised_ticket": _ticket(constraints=())}
    assert "drops 'no new files'" in plan_problems(dropped, FACTS)[0]
    quoted = {**dropped, "dropped_constraints": [
        {"constraint": "no new files", "feedback_quote": "You may drop the rule: no new files."}]}
    assert plan_problems(quoted, FACTS) == []
    invented = {**dropped, "dropped_constraints": [
        {"constraint": "no new files", "feedback_quote": "drop every rule"}]}
    assert plan_problems(invented, FACTS)
    assert "data/in.csv" in " ".join(plan_problems(
        {**revised, "revised_ticket": _ticket(protected=())}, FACTS))
    assert plan_problems({**PLAN, "must_change": [], "refusal": "no"}, FACTS) == []


# The journal folds into one state per request, and the lineage's revision count is every
#   revision run any of its runs' journals started (failed ones too).
def test_the_journal_and_the_lineage_count(tmp_path):
    from tests.support import audit_fixture as af

    a, b = tmp_path / "runs" / "run-a", tmp_path / "runs" / "run-b"
    af.finished(a)
    af.write(b, af.run_start(resumed_from="run-a"), af.outcome("awaiting_approval"), af.run_end())
    for rec in ({"event": "revision_requested", "request_id": "r1", "revision": 2,
                 "feedback": "f", "candidate": {}, "session_id": "s"},
                {"event": "revision_planning", "request_id": "r1"},
                {"event": "revision_planned", "request_id": "r1", "plan": PLAN,
                 "plan_sha256": rev.plan_sha256(PLAN)},
                {"event": "revision_started", "request_id": "r1", "revision": 2, "run_id": "run-x"},
                {"event": "revision_requested", "request_id": "r2", "revision": 2,
                 "feedback": "g", "candidate": {}, "session_id": "s"},
                {"event": "revision_budget", "request_id": "r2", "request_limit": 50,
                 "approve_larger_budget": True, "by": "you"},
                {"event": "revision_started", "request_id": "r2", "revision": 2, "run_id": "run-b"}):
        rev.append_journal(a, rec)
    reqs = rev.requests(rev.read(a))
    assert [(r["request_id"], r["phase"], r["run_id"]) for r in reqs] == [
        ("r1", "started", "run-x"), ("r2", "started", "run-b")]
    assert reqs[0]["plan"] == PLAN and reqs[1]["budget_approval"]["request_limit"] == 50
    assert rev.made_in_lineage(b) == 2 and rev.made_in_lineage(a) == 2
    assert rev.latest(a)["request_id"] == "r2"


# Names a task file in the world's run_start, as a run started from a task has it (a run
#   started without one is not revised).
def _with_task(ui) -> None:
    run_dir = ui["world"]["run_dir"]
    task = run_dir.parent.parent / "tickets" / "0001-T-1.md"
    task.parent.mkdir(parents=True, exist_ok=True)
    task.write_text("# T-1: total() adds one\n")
    lines = (run_dir / "audit.jsonl").read_text().splitlines()
    lines[0] = lines[0].replace('"ticket_path": ""', f'"ticket_path": "{task}"', 1)
    (run_dir / "audit.jsonl").write_text("\n".join(lines) + "\n")
    # Validated again, bound to the record as it now is.
    from tests.support import audit_fixture as af

    af.validated(run_dir)


# Returns: start_revision's record for the world's candidate (request rid).
def _record(ui, rid="rq-1", **kw):
    from tests.support.github_world import git

    w = ui["world"]
    tree = git(w["copy"], "rev-parse", f"{w['tip']}^{{tree}}")
    return {"request_id": rid, "feedback": "Name the function sum_all.",
            "candidate_id": "candidate-a", "candidate_commit": w["tip"],
            "candidate_tree": tree, **kw}


# 20 (budget exhausted) and 15: a revision with fewer model requests left than it needs does not
#   start silently: it is refused for budget, recorded, and shown as needing a budget; the
#   person's larger budget (Approve the larger budget) then starts the planning, and the
#   revision run is given exactly that limit with its approval (--request-limit N
#   --approve-larger-budget), against the run it revises.
def test_too_few_requests_left_waits_for_the_budget_expansion_flow(ui, monkeypatch):
    from harness.decide import spec_session

    state, run_dir = ui["state"], ui["world"]["run_dir"]
    _with_task(ui)
    turns, spawned = [], []
    monkeypatch.setattr(state, "_start_turn", turns.append)
    monkeypatch.setattr(state, "_planner_for", lambda _c: ({"model": "anthropic/claude-sonnet-5",
                                                            "route": "anthropic"}, ""))

    class _Proc:
        pid = 4242

        # Running (None): the revision run's process as it starts.
        def poll(self):
            return None

    monkeypatch.setattr(state, "_spawn_controlled",
                        lambda key, argv, kind: spawned.append((key, argv, kind)) or (_Proc(), None))
    out = state.start_revision("run-1", _record(ui))
    assert out["started"] is False and out["kind"] == "budget", out
    assert "Nothing was started" in out["error"] and turns == [] and spawned == []
    v = state.revision_view("run-1")
    assert v["phase"] == "needs_budget" and v["budget"]["needed"] >= 1
    assert [r["event"] for r in rev.read(run_dir)] == ["revision_requested", "revision_not_started"]
    code, got = state.revision_action("run-1", {"action": "approve_budget", "request_limit": 60,
                                                "approve_larger_budget": True,
                                                "request_id": "b-1"})
    assert code == 200 and got["started"] and got["phase"] == "planning", got
    sid = got["session_id"]
    assert turns == [sid]
    s = spec_session.load(state.tickets_root, sid)
    assert s.revision["state"] == "planning" and s.turns[-1].text == "Name the function sum_all."
    assert s.turns[-1].id == "rq-1" and s.turns[-2].text.startswith(spec_session.CHANGES_REQUESTED)
    # The Task Planner's turn answers with a plan (as spec.revision_answer saves it).
    plan = {**PLAN, "criteria_to_reassess": []}
    spec_session.end_revision(s, "planned", plan=plan, plan_sha256=rev.plan_sha256(plan),
                              ticket_path="", ticket_sha256="")
    spec_session.end_operation(s, "completed")
    spec_session.save(s, state.tickets_root)
    state._revision_turn_ended(sid)
    [(new_id, argv, kind)] = spawned
    assert kind == "resume" and argv[argv.index("--revision") + 1] == "rq-1"
    assert argv[argv.index("--request-limit") + 1] == "60" and "--approve-larger-budget" in argv
    assert argv[argv.index("--new-run-id") + 1] == new_id and argv[-2:] == ["--", "run-1"]
    started = [r for r in rev.read(run_dir) if r["event"] == "revision_started"]
    assert [r["run_id"] for r in started] == [new_id]
    # Started once: the same turn's end read again starts nothing more.
    state._revision_turn_ended(sid)
    assert len(spawned) == 1


# The lineage's revision limit (Settings, Execution): at the limit nothing starts, and it says
#   so; a stale candidate (another commit than the record judged) starts nothing either, nor
#   does a run started without a task file.
def test_the_revision_limit_and_a_stale_candidate_start_nothing(ui):
    from harness.runtime import request_settings

    state, run_dir = ui["state"], ui["world"]["run_dir"]
    no_task = state.start_revision("run-1", _record(ui, rid="rq-t"))
    assert no_task["kind"] == "unsupported" and "without a task file" in no_task["error"]
    run_dir.joinpath("revision.jsonl").unlink()
    stale = state.start_revision("run-1", _record(ui, rid="rq-0", candidate_commit="0" * 40))
    assert stale["kind"] == "candidate_changed"
    run_dir.joinpath("revision.jsonl").unlink()
    assert request_settings.save({"revisions": 1})["ok"]
    rev.append_journal(run_dir, {"event": "revision_requested", "request_id": "old", "revision": 2,
                         "feedback": "f", "candidate": {}, "session_id": ""})
    rev.append_journal(run_dir, {"event": "revision_started", "request_id": "old", "revision": 2,
                         "run_id": "run-gone"})
    out = state.start_revision("run-1", _record(ui))
    assert out["started"] is False and out["kind"] == "cap", out
    assert "the most one task may have (1" in out["error"]
    assert rev.latest(run_dir)["phase"] == "not_started"


# `harness resume --revision` on a lineage with fewer requests left than a revision needs is
#   refused before anything is configured, unless the person gives the limit.
def test_the_revision_run_refuses_too_few_requests_left(tmp_path):
    from harness import cli
    from harness.record import events
    from tests.support import audit_fixture as af

    runs = tmp_path / "runs"
    parent = runs / "run-p"
    af.write(parent, af.run_start(), events.RequestLimitSet(limit=12),
             af.outcome("awaiting_approval"), af.run_end())
    config = argparse.Namespace(runs_root=runs)
    args = argparse.Namespace(request_limit=0, approve_larger_budget=False, approve_larger=False,
                              revision_info={"revision": 2, "parent_run_id": "run-p"},
                              config=str(Path(__file__)))
    why = cli._request_limit_setup(args, config, None, None, "run-p")
    assert "model requests left" in why and "approve a larger budget" in why, why


# 8: the same request sent again starts nothing more (its first answer, marked duplicate), and
#   another request while the revision is planned starts nothing (busy); one turn was started.
def test_duplicate_and_concurrent_requests_start_one_revision(ui, monkeypatch):
    state, run_dir = ui["state"], ui["world"]["run_dir"]
    _with_task(ui)
    turns = []
    monkeypatch.setattr(state, "_start_turn", turns.append)
    monkeypatch.setattr(state, "_planner_for", lambda _c: ({"model": "anthropic/claude-sonnet-5",
                                                            "route": "anthropic"}, ""))
    budget = {"request_limit": 60, "approve_larger_budget": True}
    first = state.start_revision("run-1", _record(ui), budget)
    assert first["started"] and first["phase"] == "planning", first
    again = state.start_revision("run-1", _record(ui), budget)
    assert again["duplicate"] and again["phase"] == "planning"
    other = state.start_revision("run-1", _record(ui, rid="rq-2", feedback="Other."), budget)
    assert other["started"] is False and other["kind"] == "busy", other
    assert len(turns) == 1
    assert [r["request_id"] for r in rev.requests(rev.read(run_dir))] == ["rq-1"]


# A refusal before anything else is recorded (no Task Planner set up, a stale candidate) is
#   journaled, so the run page says why after a reload; Try again then plans it once a Task
#   Planner is set up. A refusal while another revision is under way is not journaled: the
#   page keeps showing that one.
def test_early_refusals_are_journaled_and_can_be_tried_again(ui, monkeypatch):
    state, run_dir = ui["state"], ui["world"]["run_dir"]
    _with_task(ui)
    turns = []
    monkeypatch.setattr(state, "_start_turn", turns.append)
    monkeypatch.setattr(state, "_planner_for", lambda _c: (None, "No Task Planner is set up."))
    budget = {"request_limit": 60, "approve_larger_budget": True}
    out = state.start_revision("run-1", _record(ui), budget)
    assert out["started"] is False and out["kind"] == "no_planner", out
    v = state.revision_view("run-1")
    assert v["phase"] == "failed" and v["can_retry"] is True
    assert "No Task Planner is set up" in v["words"] and "Agent profiles" in v["recovery"]
    assert "you can approve it, or request changes again" in v["recovery"] and turns == []
    stale = state.start_revision("run-1", _record(ui, rid="rq-s", candidate_commit="0" * 40))
    assert stale["kind"] == "candidate_changed"
    v = state.revision_view("run-1")
    assert (v["request_id"], v["phase"], v["can_retry"]) == ("rq-s", "failed", False)
    assert "Reload the page" in v["recovery"]
    # Try again on the first request, once a Task Planner is set up.
    rev.append_journal(run_dir, {"event": "revision_requested", "request_id": "rq-z",
                                 "revision": 2, "feedback": "x", "candidate": {},
                                 "session_id": ""})
    rev.append_journal(run_dir, {"event": "revision_not_started", "request_id": "rq-z",
                                 "kind": "no_planner", "error": "No Task Planner is set up."})
    monkeypatch.setattr(state, "_planner_for", lambda _c: ({"model": "anthropic/claude-sonnet-5",
                                                            "route": "anthropic"}, ""))
    rev.append_journal(run_dir, {"event": "revision_budget", "request_id": "rq-z",
                                 "request_limit": 60, "approve_larger_budget": True, "by": "you"})
    code, got = state.revision_action("run-1", {"action": "retry", "request_id": "t-1"})
    assert code == 200 and got["started"] and got["phase"] == "planning", got
    assert len(turns) == 1 and rev.latest(run_dir)["phase"] == "planning"
    facts = [r for r in rev.read(run_dir) if r["event"] == "revision_facts"]
    assert facts and facts[-1]["facts"]["candidate"]["commit"] == ui["world"]["tip"]
    busy = state.start_revision("run-1", _record(ui, rid="rq-b"), budget)
    assert busy["kind"] == "busy" and rev.latest(run_dir)["request_id"] == "rq-z"


# The acceptance tests a revision's test engineer updates: those the plan names (by id, function
#   name or file) and, when the task changed, those that check a criterion assessed again; none
#   otherwise.
def test_the_tests_a_revision_updates():
    files = {"tests/test_acceptance.py": "def test_a():\n    pass\n\n\ndef test_b():\n    pass\n",
             "tests/test_more.py": "def test_c():\n    pass\n"}
    parent = {"tests": [{"test_id": "tests/test_acceptance.py::test_a", "covers": "AC1: a"},
                        {"test_id": "tests/test_acceptance.py::test_b", "covers": "AC2: b"},
                        {"test_id": "tests/test_more.py::test_c", "covers": "AC3"}]}
    assert rev.tests_to_update({**PLAN, "tests_to_update": []}, parent, files) == []
    assert rev.tests_to_update({"tests_to_update": ["test_b"]}, parent, files) == [
        "tests/test_acceptance.py::test_b"]
    assert rev.tests_to_update({"tests_to_update": ["tests/test_more.py"]}, parent, files) == [
        "tests/test_more.py::test_c"]
    changed = {"requirements_changed": True, "criteria_to_reassess": ["AC2", "AC3"],
               "tests_to_update": []}
    assert rev.tests_to_update(changed, parent, files) == [
        "tests/test_acceptance.py::test_b", "tests/test_more.py::test_c"]
    assert rev.tests_to_update({**changed, "requirements_changed": False}, parent, files) == []


# Returns: the Approve tab's Request changes for the world's candidate, through the route's
#   method (stages.request_changes, then start_revision), with no Task Planner turn started.
def _request_changes(ui, monkeypatch, turns, rid="rq-1"):
    state = ui["state"]
    monkeypatch.setattr(state, "_start_turn", turns.append)
    monkeypatch.setattr(state, "_planner_for", lambda _c: ({"model": "anthropic/claude-sonnet-5",
                                                            "route": "anthropic"}, ""))
    r = _record(ui, rid=rid)
    _, out = state.git_request_changes("run-1", {k: r[k] for k in (
        "request_id", "feedback", "candidate_id", "candidate_commit", "candidate_tree")})
    assert out["ok"] and out["revision_start"]["kind"] == "budget", out
    assert state.revision_view("run-1")["phase"] == "needs_budget"
    return out


# A revision waiting for a larger budget whose change request the person closes, by approving
#   the candidate they reviewed or by rejecting it, is said as closed and starts nothing: the
#   larger budget and Try again are refused (kind closed), and no Task Planner turn or
#   revision run starts.
def test_a_closed_change_request_starts_no_revision(ui, monkeypatch):
    from harness.github import auth as gh_auth
    from tests.support.github_world import TOKEN, _Exited, approve_body

    gh_auth.save_token(TOKEN)  # connected: the commit's author is the account
    state, run_dir = ui["state"], ui["world"]["run_dir"]
    _with_task(ui)
    turns, spawned = [], []
    monkeypatch.setattr(state, "_spawn_controlled",
                        lambda *a, **kw: spawned.append(a) or (_Exited(), None))
    _request_changes(ui, monkeypatch, turns)
    monkeypatch.setattr(state, "spawn", lambda argv, **kw: spawned.append(argv) or _Exited())
    _, a = state.git_authorize("run-1", approve_body(ui, "run-1", ui["world"]["tip"],
                                                     op="prepare_commit"))
    assert a.get("auth_id"), a
    spawned.clear()
    v = state.revision_view("run-1")
    assert v["phase"] == "closed" and v["closed"] == "approved", v
    assert "approved the candidate you reviewed instead" in v["words"]
    assert v["can_retry"] is False and v["budget"] is None
    for body in ({"action": "approve_budget", "request_limit": 60,
                  "approve_larger_budget": True, "request_id": "b-1"},
                 {"action": "retry", "request_id": "t-1"}):
        code, got = state.revision_action("run-1", body)
        assert (code, got["kind"], got["started"]) == (409, "closed", False), got
    assert turns == [] and spawned == []
    assert not [r for r in rev.read(run_dir) if r["event"] in ("revision_planning",
                                                               "revision_started")]


# The same after an older rejection in the run's record (the tab offers no way to record a
#   new one; the read still closes the revision).
def test_a_rejected_change_request_starts_no_revision(ui, monkeypatch):
    from harness.github import publish as pub

    state = ui["state"]
    _with_task(ui)
    turns = []
    _request_changes(ui, monkeypatch, turns)
    r = _record(ui, rid="rj-1")
    pub._append("run-1", {"event": "rejected", **{k: r[k] for k in (
        "request_id", "candidate_id", "candidate_commit", "candidate_tree")}})
    v = state.revision_view("run-1")
    assert (v["phase"], v["closed"]) == ("closed", "rejected"), v
    code, got = state.revision_action("run-1", {"action": "approve_budget", "request_limit": 60,
                                                "approve_larger_budget": True})
    assert (code, got["kind"]) == (409, "closed") and turns == []


# A revision run read while its process is being started (its revision_started recorded, its
#   process not yet known to the window) is revising, not stopped. One whose process then ends
#   before it writes any record is failed, with how it ended and the last line it printed on
#   stderr, and the candidate the person reviewed is said to be kept.
def test_a_starting_revision_run_is_revising_and_an_early_death_says_why(ui, monkeypatch, tmp_path):
    from harness.ui.server import StderrFile

    state, run_dir = ui["state"], ui["world"]["run_dir"]
    _with_task(ui)
    plan = {**PLAN, "criteria_to_reassess": []}
    rev.append_journal(run_dir, {"event": "revision_requested", "request_id": "rq-1",
                                 "revision": 2, "feedback": "Name the function sum_all.",
                                 "candidate": {"commit": ui["world"]["tip"]},
                                 "session_id": "conv-x"})
    rev.append_journal(run_dir, {"event": "revision_planned", "request_id": "rq-1",
                                 "revision": 2, "plan": plan, "plan_sha256": rev.plan_sha256(plan)})
    err = tmp_path / "child.stderr"
    err.write_text("starting\nrun 'run-1' is not revised: the copy lock is held.\n")
    seen = []

    class _Ended:
        pid = 4242

        # Ended by SIGTERM before its first record.
        def poll(self):
            return -15

    # The spawn as the window makes it: the view is read while the process starts.
    def spawn(key, argv, kind):
        seen.append(state.revision_view("run-1"))
        return _Ended(), StderrFile(err)

    monkeypatch.setattr(state, "_spawn_controlled", spawn)
    out = state._start_revision_run(run_dir, "rq-1")
    assert out["started"] is True, out
    [during] = seen
    assert during["phase"] == "revising" and during["child_run_id"] == out["run_id"], during
    v = state.revision_view("run-1")
    assert v["phase"] == "failed", v
    assert "ended before it wrote any record (ended by SIGTERM)" in v["error"], v
    assert "the copy lock is held" in v["words"] and "starting" not in v["error"], v
    assert "Open the revision's run" not in v["recovery"], v
    assert "you can approve it, or request changes again" in v["recovery"], v
