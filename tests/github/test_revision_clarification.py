# tests/github/test_revision_clarification.py
# Purpose: Checks Request changes as a conversation: feedback that names nothing to change opens a
#   clarification conversation without any model call, clear feedback goes straight to the Task
#   Planner, unclear-but-not-empty feedback goes to the Task Planner's one revision turn, which may
#   ask one question; the person's answer goes back to the original run's revision (the same
#   request and revision number) and the revision starts from the reviewed candidate; at most two
#   questions are asked; the person can return to the review without changes; approving while a
#   question waits closes it; the clarification conversation's title, links and project.
# Used by: pytest (scripts/run_tests.py collects it).
# The world is tests/support/github_world.py's (a finished run whose candidate awaits approval, the
# real UIState and routes, GitHub stood in). The Task Planner is a scripted stand-in (_Planner): a
# turn the UI starts is recorded, never run, and the test answers it with a RevisionPlanOut through
# the real harness.agents.spec.revision_answer and the UI's end-of-turn step. The revision run's
# process is not started (its starter records what it was given).

from __future__ import annotations

import hashlib
import json

import pytest

from harness.decide import conversations, spec_session
from harness.github import auth
from harness.github.record import approval_state, read_publication
from harness.record import events
from harness.record import revision as rev
from tests.github.test_revision_requests import _record, _with_task
from tests.support import audit_fixture as af
from tests.support.github_world import TOKEN, _Exited, approve_body, post

ACTIONABLE = ["Keep the current implementation, but add edge-case tests.",
              "Use clearer variable names and simplify the parsing logic.",
              "The implementation is correct, but the UI spacing is too large.",
              "Don't change the public API. Improve performance.",
              "Change the PR description, not the underlying code."]
VAGUE = ["I hate everything.", "This is bad.", "Redo it.", "Make it better.", "I don't like this."]
# Several requirements in one request: one revision turn plans them all.
MULTI = ("Rename total to sum_all, add a test for an empty list, and say so in the pull request "
         "description.")
PLANNER = {"model": "anthropic/claude-sonnet-5", "route": "anthropic"}
BUDGET = {"request_limit": 60, "approve_larger_budget": True}
PLAN = {"reply": "I will add the test.", "must_change": ["tests/test_app.py: test total([]) == 0"],
        "must_stay_unchanged": ["src/app.py"], "criteria_to_reassess": []}


# Stands in for the Task Planner: each turn the UI starts is recorded (a call), and answer() ends
# the latest one with a scripted RevisionPlanOut as the real turn would.
class _Planner:
    # Replaces the state's turn starter and Task Planner choice.
    def __init__(self, state, monkeypatch):
        self.state, self.calls = state, []
        monkeypatch.setattr(state, "_start_turn", self.calls.append)
        monkeypatch.setattr(state, "_planner_for", lambda _c: (PLANNER, ""))

    # Answers the latest turn with out (RevisionPlanOut fields): spec.revision_answer saves it on
    # the conversation, the turn is completed, and the UI's end-of-turn step takes it up.
    def answer(self, out: dict) -> None:
        from harness.agents import spec
        from harness.agents.schemas import RevisionPlanOut

        sid, root = self.calls[-1], self.state.tickets_root
        session = spec_session.load(root, sid)
        spec.revision_answer(session, RevisionPlanOut.model_validate({"reply": "r", **out}),
                             self.state.config, root, check=None, write=None)
        session = spec_session.load(root, sid)
        spec_session.end_operation(session, "completed")
        spec_session.save(session, root)
        self.state._revision_turn_ended(sid)


# Returns: the revision run starts recorded instead of spawned (each (key, argv, kind)).
def _spawns(state, monkeypatch) -> list:
    got = []
    monkeypatch.setattr(state, "_spawn_controlled",
                        lambda *a, **kw: got.append(a) or (_Exited(), None))
    return got


# Makes the world's run a task's run with its own Task Planner conversation in a project, as a
# conversation's run is: a task file, the conversation (spec_session_linked) and its project.
# Returns: (the conversation id, the project id).
def _conversation_run(ui) -> tuple[str, str]:
    state, run_dir = ui["state"], ui["world"]["run_dir"]
    _with_task(ui)
    s = spec_session.Session(session_id=spec_session.new_session_id(),
                             objective="Make total() add the numbers only", repo_path="",
                             status="ready", planner=PLANNER)
    spec_session.append(s, "human", "Make total() add the numbers only")
    spec_session.save(s, state.tickets_root)
    af.write(run_dir, events.SpecSessionLinked(ticket_path="", session_id=s.session_id, file=""))
    af.validated(run_dir)
    project = conversations.create_project(state.tickets_root, "widgets")
    pid = project["id"]
    conversations.set_project(state.tickets_root, s.session_id, pid)
    return s.session_id, pid


# Sends Request changes with feedback for the world's candidate through the Approve tab's route
# (stages.request_changes, then start_revision), with the person's budget for the revision.
# Returns: the route's answer.
def _request(ui, feedback: str, rid: str = "rc-000001") -> dict:
    r = _record(ui, rid=rid, feedback=feedback)
    code, out = post(ui, "/api/run/run-1/git/request-changes",
                     {**{k: r[k] for k in ("request_id", "feedback", "candidate_id",
                                           "candidate_commit", "candidate_tree")}, **BUDGET})
    assert code == 200, out
    return out


# Returns: the clarification conversations on disk.
def _clarifications(state) -> list:
    out = []
    for row in spec_session.listing(state.tickets_root):
        s = spec_session.load(state.tickets_root, row["session_id"])
        if s.clarification:
            out.append(s)
    return out


# Answers clarification conversation sid with text through the conversation's route.
# Returns: (status, answer).
def _answer(ui, sid: str, text: str, rid: str):
    return post(ui, f"/api/session/{sid}/turn", {"text": text, "request_id": rid})


# The P3.1 examples by rule alone: each actionable one is actionable and each insufficient one
#   (and close variants) vague; feedback that asks for a change and for none is borderline, as is
#   a bare area; empty is empty; the candidate's own file names count as concrete targets.
def test_the_examples_are_classified_by_rule():
    for text in ACTIONABLE + [("Rename total to sum_all, add a test for an empty list, and update "
                               "the README."), "Make it faster than 200ms.",
                              "Rename things in textstats."]:
        assert rev.classify_feedback(text, {"changed_files": [{"path": "src/textstats.py"}]}
                                     )["kind"] == "actionable", text
    for text in VAGUE + ["Redo it please!", "This is really bad", "I don't like it at all.",
                         "make it better", "This sucks.", "Try again.", "Not good."]:
        assert rev.classify_feedback(text)["kind"] == "vague", text
    assert rev.classify_feedback("Rename total to sum_all but don't change anything."
                                 )["kind"] == "borderline"
    assert rev.classify_feedback("The design.")["kind"] == "borderline"
    assert rev.classify_feedback("  \n")["kind"] == "empty"


# Each P3.1 example through the run page: an actionable one (and one with several requirements)
#   starts the Task Planner's revision turn at once (one call, no clarification conversation); an
#   insufficient one opens a clarification conversation with no model call, waiting for
#   clarification while the change request stays open and the candidate may still be approved.
@pytest.mark.parametrize("feedback", [*ACTIONABLE, MULTI, *VAGUE])
def test_each_example_plans_or_asks(ui, monkeypatch, feedback):
    state = ui["state"]
    _with_task(ui)
    planner = _Planner(state, monkeypatch)
    out = _request(ui, feedback)
    start = out["revision_start"]
    if feedback not in VAGUE:
        assert start["started"] and start["phase"] == "planning", start
        assert len(planner.calls) == 1 and _clarifications(state) == []
        turn = spec_session.load(state.tickets_root, planner.calls[0]).turns[-1]
        assert turn.text == feedback
        return
    assert start["started"] and start["phase"] == "clarifying", start
    assert planner.calls == []
    [clar] = _clarifications(state)
    assert clar.turns[-1].who == "spec" and clar.turns[-1].text == rev.FIRST_QUESTION
    v = state.revision_view("run-1")
    assert v["phase"] == "clarifying" and v["words"] == "Changes requested. Waiting for clarification."
    assert v["clarification"]["session_id"] == clar.session_id
    ap = approval_state(read_publication("run-1"), lineage=v)
    assert ap["state"] == "changes_requested" and ap["can"]["approve"] is True
    assert "Waiting for clarification" in ap["words"]


# Empty feedback is refused before anything is recorded or asked; feedback at the lineage's
#   revision limit opens no clarification conversation either.
def test_empty_feedback_and_the_revision_limit(ui, monkeypatch):
    from harness.runtime import request_settings

    state, run_dir = ui["state"], ui["world"]["run_dir"]
    _with_task(ui)
    planner = _Planner(state, monkeypatch)
    out = _request(ui, "   ")
    assert out["ok"] is False and out["kind"] == "input", out
    assert not (run_dir / rev.JOURNAL).exists() and planner.calls == []
    assert request_settings.save({"revisions": 1})["ok"]
    rev.append_journal(run_dir, {"event": "revision_requested", "request_id": "old", "revision": 2,
                                 "feedback": "f", "candidate": {}, "session_id": ""})
    rev.append_journal(run_dir, {"event": "revision_started", "request_id": "old", "revision": 2,
                                 "run_id": "run-gone"})
    got = state.start_revision("run-1", _record(ui, rid="rq-vague", feedback="Redo it."), BUDGET)
    assert got["started"] is False and got["kind"] == "cap", got
    assert _clarifications(state) == [] and planner.calls == []


# Vague feedback, then a clear answer in the clarification conversation: the conversation is titled
#   from the task, in the original conversation's project, with links back; the answer and the
#   feedback go to the original conversation's revision turn (one model call) under the same
#   request and revision number; the plan starts the revision run from the reviewed candidate with
#   the feedback and the answer; the run's record, the candidate and the person's budget are kept.
def test_a_clear_answer_revises_from_the_original_candidate(ui, monkeypatch):
    state, run_dir = ui["state"], ui["world"]["run_dir"]
    orig, pid = _conversation_run(ui)
    audit = hashlib.sha256((run_dir / "audit.jsonl").read_bytes()).hexdigest()
    planner, spawned = _Planner(state, monkeypatch), _spawns(state, monkeypatch)
    _request(ui, "This is bad.")
    assert planner.calls == []
    [clar] = _clarifications(state)
    assert clar.objective == "Changes to total() adds one"
    assert clar.clarification["conversation_id"] == orig
    assert clar.clarification["candidate"]["commit"] == ui["world"]["tip"]
    rec = conversations.get(state.tickets_root, clar.session_id)
    assert rec["project_id"] == pid and rec["title"] == "Changes to total() adds one"
    assert {"kind": "run", "id": "run-1"} in [r["of"] for r in rec["relations"]]
    view = state.session_view(clar)["clarification"]
    assert view["links"] == {"conversation": f"#session/{orig}", "review": "#run/run-1/review",
                             "files": "#run/run-1/files", "approve": "#run/run-1/approve"}
    assert view["original"]["title"] == "Make total() add the numbers only"
    assert 2 <= len(view["suggestions"]) <= 4 and "Change how src/app.py works" in view["suggestions"]
    assert view["can_answer"] and view["history"][0]["phase"] == "clarifying"

    code, got = _answer(ui, clar.session_id, "Add a test that total([]) is 0.", "ans-0000001")
    assert code == 202 and got["clarification"]["state"] == "answered", got
    assert len(planner.calls) == 1 and planner.calls[0] == orig
    s = spec_session.load(state.tickets_root, orig)
    said = s.turns[-1].text
    assert "This is bad." in said and rev.FIRST_QUESTION in said
    assert "Add a test that total([]) is 0." in said
    assert s.revision["request_id"] == "rc-000001" and s.revision["revision"] == 2
    planner.answer(PLAN)
    [(new_id, argv, _kind)] = spawned
    assert argv[argv.index("--revision") + 1] == "rc-000001"
    [req] = rev.requests(rev.read(run_dir))
    assert req["phase"] == "started" and req["revision"] == 2 and req["run_id"] == new_id
    assert req["candidate"]["commit"] == ui["world"]["tip"]
    assert "Add a test that total([]) is 0." in req["feedback"] and "This is bad." in req["feedback"]
    assert req["budget_approval"]["request_limit"] == 60
    clar = spec_session.load(state.tickets_root, clar.session_id)
    assert clar.clarification["state"] == "closed" and clar.clarification["closed_why"] == "planned"
    assert "planned Revision 1" in clar.turns[-1].text
    assert hashlib.sha256((run_dir / "audit.jsonl").read_bytes()).hexdigest() == audit
    assert not [r for r in read_publication("run-1") if r.get("event") == "authorized"]
    # A resent answer changes nothing.
    code, again = _answer(ui, clar.session_id, "Add a test that total([]) is 0.", "ans-0000001")
    assert code == 200 and again["duplicate"] and len(planner.calls) == 1


# Borderline feedback goes to the Task Planner's revision turn (one call), which asks instead of
#   planning: the clarification conversation starts with its question and suggestions; a clear
#   answer goes back to it (a second call) and its plan starts the revision.
def test_the_planner_may_ask_one_question(ui, monkeypatch):
    state = ui["state"]
    orig, _pid = _conversation_run(ui)
    planner, spawned = _Planner(state, monkeypatch), _spawns(state, monkeypatch)
    out = _request(ui, "Rename total but don't change anything.")
    assert out["revision_start"]["phase"] == "planning" and len(planner.calls) == 1
    planner.answer({"clarify": {"question": "Rename total to what, and may its callers change?",
                                "suggestions": ["sum_all", "add_up", "a", "b", "c"]}})
    v = state.revision_view("run-1")
    assert v["phase"] == "clarifying" and v["clarification"]["source"] == "planner"
    [clar] = _clarifications(state)
    assert clar.turns[-1].text == "Rename total to what, and may its callers change?"
    assert state.session_view(clar)["clarification"]["suggestions"] == ["sum_all", "add_up", "a", "b"]
    assert spec_session.load(state.tickets_root, orig).turns[-1].text.startswith("Rename total to what")
    code, _ = _answer(ui, clar.session_id, "Rename it to sum_all; callers may change.", "ans-0000002")
    assert code == 202 and len(planner.calls) == 2
    planner.answer(PLAN)
    # Started; its stand-in process ends at once and writes nothing (failed, saying why).
    assert len(spawned) == 1 and state.revision_view("run-1")["phase"] in ("revising", "failed")


# A still-vague answer gets one follow-up question with no model call; a second still-vague answer
#   closes the change request without changes, says what is needed, and the candidate is offered
#   again; a further answer is refused. The Task Planner was never called.
def test_two_unclear_answers_close_the_request(ui, monkeypatch):
    state = ui["state"]
    _with_task(ui)
    planner = _Planner(state, monkeypatch)
    _request(ui, "Redo it.")
    [clar] = _clarifications(state)
    code, got = _answer(ui, clar.session_id, "I don't know.", "ans-0000003")
    assert code == 202 and got["clarification"]["asked"] == 2
    assert got["turns"][-1]["text"] == rev.follow_up_question({})
    assert state.revision_view("run-1")["phase"] == "clarifying"
    code, got = _answer(ui, clar.session_id, "Just make it better.", "ans-0000004")
    assert code == 202 and got["clarification"]["state"] == "closed"
    assert got["turns"][-1]["text"] == rev.unclear_words()
    v = state.revision_view("run-1")
    assert v["phase"] == "withdrawn" and "did not say what to change" in v["recovery"]
    ap = approval_state(read_publication("run-1"), lineage=v)
    assert ap["state"] == "awaiting_approval" and ap["can"]["approve"] and ap["can"]["request_changes"]
    code, got = _answer(ui, clar.session_id, "Add a test.", "ans-0000005")
    assert code == 409 and got["kind"] == "not_waiting"
    assert planner.calls == []


# The Task Planner asks twice: its second question is the last; when it would ask a third time the
#   request closes without changes.
def test_the_planner_asks_at_most_twice(ui, monkeypatch):
    state = ui["state"]
    _with_task(ui)
    planner = _Planner(state, monkeypatch)
    _request(ui, "The design.")
    planner.answer({"clarify": {"question": "Which part of the design?"}})
    [clar] = _clarifications(state)
    _answer(ui, clar.session_id, "The function layout.", "ans-0000006")
    planner.answer({"clarify": {"question": "Split it, or merge it?"}})
    assert state.revision_view("run-1")["clarification"]["asked"] == 2
    _answer(ui, clar.session_id, "The way it is laid out.", "ans-0000007")
    planner.answer({"clarify": {"question": "Which layout?"}})
    assert state.revision_view("run-1")["phase"] == "withdrawn" and len(planner.calls) == 3
    clar = spec_session.load(state.tickets_root, clar.session_id)
    assert clar.clarification["closed_why"] == "unclear"
    assert [t.text for t in clar.turns if t.who == "spec"][-1] == rev.unclear_words()


# Return to the review without changes: the request closes, the candidate is offered again with
#   its record unchanged, and a new clear request starts planning at once.
def test_return_to_the_review_without_changes(ui, monkeypatch):
    state, run_dir = ui["state"], ui["world"]["run_dir"]
    _with_task(ui)
    audit = hashlib.sha256((run_dir / "audit.jsonl").read_bytes()).hexdigest()
    planner = _Planner(state, monkeypatch)
    _request(ui, "I hate everything.")
    [clar] = _clarifications(state)
    code, got = post(ui, f"/api/session/{clar.session_id}/clarification", {"action": "return"})
    assert code == 200 and got["phase"] == "withdrawn" and got["why"] == "withdrawn", got
    assert got["session"]["clarification"]["state"] == "closed"
    assert got["session"]["clarification"]["can_answer"] is False
    v = state.revision_view("run-1")
    assert v["phase"] == "withdrawn" and v["words"] == "Closed without changes."
    ap = approval_state(read_publication("run-1"), lineage=v)
    assert ap["state"] == "awaiting_approval" and ap["can"]["approve"]
    assert "closed without changes" in ap["words"]
    code, again = post(ui, "/api/run/run-1/revision", {"action": "withdraw",
                                                       "request_id": "w-0000001"})
    assert code == 200 and again["duplicate"]
    assert hashlib.sha256((run_dir / "audit.jsonl").read_bytes()).hexdigest() == audit
    out = _request(ui, "Keep total() but add a test for an empty list.", rid="rc-000002")
    assert out["revision_start"]["phase"] == "planning" and len(planner.calls) == 1


# Approving the reviewed candidate while a question waits is allowed and closes the change request:
#   the clarification conversation says so and takes no further answer; nothing is planned.
def test_approving_while_waiting_closes_the_clarification(ui, monkeypatch):
    state = ui["state"]
    _with_task(ui)
    planner = _Planner(state, monkeypatch)
    monkeypatch.setattr(state, "spawn", lambda argv, **kw: _Exited())
    auth.save_token(TOKEN)
    _request(ui, "Make it better.")
    [clar] = _clarifications(state)
    _, a = state.git_authorize("run-1", approve_body(ui, "run-1", ui["world"]["tip"],
                                                     op="prepare_commit"))
    assert a.get("auth_id"), a
    v = state.revision_view("run-1")
    assert v["phase"] == "closed" and v["closed"] == "approved"
    clar = spec_session.load(state.tickets_root, clar.session_id)
    assert clar.clarification["state"] == "closed" and "approved" in clar.turns[-1].text
    code, _ = _answer(ui, clar.session_id, "Add a test.", "ans-0000008")
    assert code == 409 and planner.calls == []


# A title the person gave the clarification conversation is kept when the Task Planner asks again
#   in it; the planner's revision plan check still refuses an empty plan without a question.
def test_a_person_title_is_kept(ui, monkeypatch):
    state = ui["state"]
    _with_task(ui)
    planner = _Planner(state, monkeypatch)
    _request(ui, "The design.")
    planner.answer({"clarify": {"question": "Which part?"}})
    [clar] = _clarifications(state)
    conversations.set_title(state.tickets_root, clar.session_id, "My question about total")
    _answer(ui, clar.session_id, "The function layout.", "ans-0000009")
    planner.answer({"clarify": {"question": "Split it?"}})
    rec = conversations.get(state.tickets_root, clar.session_id)
    assert rec["title"] == "My question about total" and rec["title_source"] == "user"
    assert rev.plan_problems({"must_change": [], "clarify": {"question": ""}}, {})[0].startswith(
        "must_change is empty")
    assert rev.plan_problems({"must_change": [], "clarify": {"question": "Which?"}}, {}) == []
    assert json.dumps(rev.clarify_of({"must_change": ["x"], "clarify": {"question": "Q?"}})) == "null"
