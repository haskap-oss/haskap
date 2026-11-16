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

from harness.decide import conversations, spec_session
from harness.record import events
from harness.record import revision as rev
from tests.github.test_revision_requests import _with_task
from tests.support import audit_fixture as af
from tests.support.github_world import _Exited, post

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


