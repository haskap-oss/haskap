# tests/voice/test_voice_call_run.py
# Purpose: Checks a voice call while a run lives in its conversation (harness.voice.call,
#   call_actions, call_tools, call_route) offline: Haskap puts the run's live graph, one of its
#   deliverables and its pull request card on the stage (what the server sends, each with its own
#   ink layer); the call's Haskap turn is given the same ledger (the run, the plan) as a typed
#   turn; "approve it", "go on", "raise the limit to 7 dollars", "fix it", "merge it", "move tests
#   to PC 2", "stop the run" and "pause the run" are each said back in one sentence and done
#   only on a yes, through the same server path as the card's button (the same argv started,
#   the same proposal applied); no leaves it, an unclear answer is asked again, a command that
#   cannot be done now says why; Haskap's ask_to_do only asks (R3 and pushing still wait for the
#   person); Yes and No on the stage answer it too; raised hands come from the floor's claims.
# Used by: pytest (scripts/run_tests.py collects it). Stand-ins only: tests/voice/test_voice_call's
#   speech engine, tests.haskap_agents' fake host sessions, host-written run folders
#   (tests/ui/test_entry_start._waiting, tests/ui/test_run_changes._two_steps) and a host_spawn
#   that records each argv instead of starting it; no model is called and nothing runs.

from __future__ import annotations

import io
import json
import time

import pytest

from harness.haskap_agents import floor, planner
from harness.ui import host_runs, run_finish
from harness.voice import call, call_actions, call_route, stage
from tests.ui.test_catalog_and_results import call as http
from tests.ui.test_catalog_and_results import ui  # noqa: F401 - the fixture
from tests.ui.test_entry_start import _waiting, ready  # noqa: F401 - the fixture
from tests.ui.test_run_changes import _machines, _two_steps
from tests.voice.test_voice_call import (  # noqa: F401
    FakeEngine,
    _conversation,
    _messages,
    quick,
)


@pytest.fixture(autouse=True)
def no_watch(monkeypatch):
    # The pull request watcher is driven by hand in tests (it never starts a thread here).
    monkeypatch.setattr(run_finish, "AUTO", False)


# Returns: the call of conversation cid on the server's state, with the run folder recorded.
def _call(tmp_path, cid, op, state, folder=None):
    if folder is not None:
        planner.record_run(cid, {"run_id": folder.name, "at": time.time(), "task_version": 1,
                                 "folder": str(folder)}, root=tmp_path)
    return call.start(cid, state=state, engine=FakeEngine(),
                      agents=call.Agents(root=tmp_path, opener=op))


# Returns: What Haskap said aloud on the call, as the chat keeps it (each reply whole).
def _said(c):
    return [m["text"] for m in c.agents.conv(c.cid).doc["messages"]
            if m["who"] == "planner" and m.get("spoken")]


def _strip(argv, rid):
    return [a.replace(rid, "<run>") for a in argv]


# The project is on GitHub: approving a finished run opens its pull request (a push).
def _on_github(monkeypatch):
    from harness.host import publish

    monkeypatch.setattr(publish, "has_github_origin", lambda repo, git_base=None: True)


# ---------------------------------------------------------------- the stage

# The run's graph, a deliverable and the pull request card are stage items the page draws from
# the run's own routes; each has an ink layer of its own; block anchors land on a deliverable.
def test_the_runs_graph_a_deliverable_and_its_pull_request_go_on_the_stage(tmp_path, ready):  # noqa: F811
    state, _started = ready
    run = _waiting(state.host_runs_root, "host-20261121-120000-aaaaaa")
    cid, op, made = _conversation(tmp_path, [[
        ("call", "share_on_stage", {"what": "graph"}),
        ("call", "share_on_stage", {"what": "deliverable", "deliverable": "nothing like it"}),
        ("call", "share_on_stage", {"what": "deliverable", "deliverable": "report"}),
        ("call", "share_on_stage", {"what": "pr"}),
        ("call", "draw_on_stage", {"shape": "circle", "at": "block:2"}),
        ("text", "Here is the run.")]])
    c = _call(tmp_path, cid, op, state, run)
    c.route("Show me the run.", spoken=True)
    shown = [e["stage"] for e in c.events if e["type"] == "stage"]
    keys = [e["key"] for e in c.events if e["type"] == "stage"]
    assert [s["kind"] for s in shown] == ["graph", "deliverable", "pr"]
    graph, dv, pr = shown
    assert graph["run_id"] == run.name and graph["title"] == "the run's workflow"
    assert dv["run_id"] == run.name and dv["name"] == "report" and dv["entry"] == "gitleaks"
    assert dv["dv"] and dv["ref"].startswith(run.name + ".") and len(dv["ref"]) == len(run.name) + 13
    # The run is done and waits for the person: its finish card is the Done card.
    assert pr["run_id"] == run.name and pr["title"] == "the run's result"
    assert keys == [f"graph:{run.name}", f"deliverable:{dv['ref']}", f"pr:{run.name}"]
    results = made[-1].results
    assert results[1]["isError"] and "no finished deliverable" in results[1]["content"][0]["text"]
    assert not results[4]["isError"]
    ink = [e for e in c.events if e["type"] == "ink_op"]
    assert ink[-1]["key"] == f"pr:{run.name}" and ink[-1]["op"]["at"] == "block:2"
    # Each layer is one the page may save; the chat records each share.
    for k in keys:
        c.set_ink(k, [{"id": "a", "type": "line"}])
    assert set(c.inks) == set(keys)
    shared = [m["shared"]["kind"] for m in _messages(tmp_path, cid) if m.get("shared")]
    assert shared == ["graph", "deliverable", "pr"]
    assert stage.cue("circle block:3") == {"do": "ink", "shape": "circle", "at": "block:3",
                                           "label": ""}
    with pytest.raises(stage.StageError):
        stage.anchor("block:x")


# A run with no finish card yet has no pull request to show; with no run, nothing of a run.
def test_a_pull_request_is_shown_only_once_the_run_has_one(tmp_path, ready, monkeypatch):  # noqa: F811
    state, _started = ready
    run = _two_steps(state.host_runs_root, "host-20261121-120000-bbbbbb", status="paused")
    cid, op, made = _conversation(tmp_path, [[
        ("call", "share_on_stage", {"what": "pr"}), ("text", "Not yet.")]])
    c = _call(tmp_path, cid, op, state, run)
    c.route("Show me the pull request.", spoken=True)
    bad = made[-1].results[0]
    assert bad["isError"] and "no finish card or pull request yet" in bad["content"][0]["text"]
    assert c.stage is None


# ---------------------------------------------------------------- the call's Haskap knows the run

# The call's Haskap turn starts as a typed turn does: the ledger (the plan, the run and its
# state), then the call's note, then the person's words.
def test_the_calls_haskap_turn_sees_the_run_and_the_ledger(tmp_path, ready):  # noqa: F811
    state, _started = ready
    run = _waiting(state.host_runs_root, "host-20261121-120000-cccccc")
    cid, op, made = _conversation(tmp_path, [[("names",), ("text", "It's done and waits for you.")]])
    c = _call(tmp_path, cid, op, state, run)
    c.route("How is it going?", spoken=True)
    prompt = made[-1].texts[-1]
    assert "[Ledger:" in prompt and "Runs:" in prompt and f"{run.name}: waiting" in prompt, prompt
    assert "[Voice call]" in prompt and "ask_to_do" in prompt
    assert prompt.index("[Ledger:") < prompt.index("[Voice call]")
    assert prompt.rstrip().endswith("How is it going?")
    assert "share_on_stage" in made[-1].listed and "ask_to_do" in made[-1].listed
    assert _said(c) == ["It's done and waits for you."]


# ---------------------------------------------------------------- approvals by voice

# "Approve it": Haskap says what it will do and waits; an unclear answer is asked again; only
# "yes" approves, starting exactly what the Done card's Approve starts.
def test_approve_it_is_said_back_and_done_only_on_a_yes_like_the_button(tmp_path, ui, ready,  # noqa: F811
                                                                        monkeypatch):
    state, started = ready
    _on_github(monkeypatch)
    by_button = _waiting(state.host_runs_root, "host-20261121-120000-dddddd")
    by_voice = _waiting(state.host_runs_root, "host-20261121-120000-eeeeee")
    cid, op, made = _conversation(tmp_path)
    c = _call(tmp_path, cid, op, state, by_voice)
    c.route("Approve it.", spoken=True)
    ask = "I'll approve “Fix the login bug” and open the pull request. Shall I?"
    assert _said(c) == [ask] and started == []
    assert c.view()["call"]["confirm"]["text"] == ask
    c.route("Maybe.", spoken=True)
    assert _said(c)[-1] == "Sorry, I didn't catch a yes or a no. " + ask and started == []
    c.route("Yes.", spoken=True)
    assert len(started) == 1 and c.pending is None and c.view()["call"]["confirm"] is None
    assert _said(c)[-1] == ("Done. I approved “Fix the login bug”. I'll open the pull request "
                            "once the change is on its branch.")
    # The card's Approve on the other run starts the same thing.
    status, out = http(ui, "POST", f"/api/entry-runs/{by_button.name}/finish", {"action": "approve"})
    assert status == 202 and out["open_pr"] is True
    assert _strip(started[0], by_voice.name) == _strip(started[1], by_button.name)
    assert "--decision" in started[0] and "approve" in started[0]
    # Both are the person's approval, kept the same way (Approve opens the pull request).
    for r in (by_voice, by_button):
        assert run_finish._intent(state, r.name)["open_pr"] is True
    # The chat has it all, spoken: what the person said, what Haskap said back.
    msgs = [(m["who"], m["text"]) for m in _messages(tmp_path, cid)
            if m["who"] in ("person", "planner") and m.get("spoken")]
    assert msgs[-6:] == [("person", "Approve it."), ("planner", ask), ("person", "Maybe."),
                         ("planner", "Sorry, I didn't catch a yes or a no. " + ask),
                         ("person", "Yes."), ("planner", _said(c)[-1])]
    assert len(made) == 1                    # no model turn was needed for any of it


# No leaves it; a command that cannot be done now says why and waits for nothing; a long
# answer that is not a yes moves on (nothing is done, the page is told).
def test_no_leaves_it_and_what_cannot_be_done_now_says_why(tmp_path, ready):  # noqa: F811
    state, started = ready
    run = _waiting(state.host_runs_root, "host-20261121-120000-ffffff")
    cid, op, _made = _conversation(tmp_path, [[("text", "The report says nothing leaked.")]])
    c = _call(tmp_path, cid, op, state, run)
    c.route("Approve it.", spoken=True)
    c.route("No.", spoken=True)
    assert _said(c)[-1] == "Okay, I won't." and started == [] and c.pending is None
    c.route("Merge it.", spoken=True)
    assert _said(c)[-1] == "“Fix the login bug” isn't approved yet. Say “approve it” first."
    assert c.pending is None
    c.route("Stop the run.", spoken=True)
    assert _said(c)[-1] == "The run isn't running now, so there's nothing to stop."
    c.route("Approve it.", spoken=True)
    c.route("Actually tell me first what the report found in the project", spoken=True)
    assert c.pending is None and started == []
    assert any(e["type"] == "notice" and e["text"].startswith("Nothing was done.")
               for e in c.events)
    assert _said(c)[-1] == "The report says nothing leaked."


# Each spoken action takes the path its card's button takes, with the button's own body.
@pytest.mark.parametrize(("view", "said", "route", "body", "words"), [
    ({"state": "waiting", "can": {"decide": True}, "decision": {"kind": "step", "next": "tests"}},
     "Go on.", "decide", {"decision": "approve", "note": ""},
     "Go on to “tests”?"),
    # "Approve it" before one step names the step, as its card does ...
    ({"state": "waiting", "can": {"decide": True}, "decision": {"kind": "step", "next": "tests"},
      "plan": {"title": "Fix login"}},
     "Approve it.", "decide", {"decision": "approve", "note": ""}, "Go on to “tests”?"),
    # ... and at the end of the run names the run by its plan's title (not its entry).
    ({"state": "waiting", "can": {"decide": True}, "decision": {"kind": "finish"},
      "plan": {"title": "Fix login"}, "entry": {"name": "gitleaks"}},
     "Approve it.", "decide", {"decision": "approve", "note": ""},
     "I'll approve “Fix login”. Shall I?"),
    ({"state": "paused", "reason": "budget", "max_usd": 5, "can": {"resume": True},
      "budget": {"limit": 5, "raise_to": 7}},
     "Raise the limit to 7 dollars.", "resume", {"max_usd": "7"},
     "I'll raise its limit to $7 and let it go on. Shall I?"),
    ({"state": "paused", "reason": "budget", "max_usd": 5, "can": {"resume": True},
      "budget": {"limit": 5, "raise_to": 7}},
     "go on", "resume", {"max_usd": "7"}, "I'll raise its limit to $7 and let it go on. Shall I?"),
    ({"state": "ended", "can": {}, "finish": {"stage": "failed", "pr": {"number": 12}}},
     "Fix it.", "finish", {"action": "fix"},
     "I'll fix #12 in a small new round that pushes to the same pull request. Shall I?"),
    ({"state": "ended", "can": {}, "failure": {"node": "s1", "title": "Tests failed",
                                               "reason": "2 tests failed."}},
     "fix it and try again", "finish",
     {"action": "rerun", "node": "s1",
      "note": "The last round stopped: 2 tests failed. Fix that and finish the task."},
     "I'll fix it and try again in a new round. Shall I?"),
    ({"state": "ended", "can": {}, "finish": {"stage": "ready", "pr": {"number": 12}}},
     "Merge it please.", "finish", {"action": "merge"}, "I'll merge pull request #12. Shall I?"),
    ({"state": "running", "can": {"stop": True, "pause": True}, "plan": {"title": "Fix login"}},
     "Stop the run.", "stop", None,
     "I'll stop “Fix login” now, keeping what it made so far. Shall I?"),
    ({"state": "running", "can": {"stop": True, "pause": True}, "plan": {"title": "Fix login"}},
     "Pause the run.", "pause", None,
     "I'll pause “Fix login” when the step running now ends. Shall I?"),
    ({"state": "running", "can": {"stop": True}, "entry": {"name": "Browser Use"},
      "browser_approval": {"id": "b1", "action": "login", "url": "https://github.com/login"}},
     "Approve it.", "approve_action", {"id": "b1", "decision": "approve"},
     "I'll let Browser Use sign in to github.com. Shall I?"),
])
def test_each_spoken_action_takes_its_buttons_path(tmp_path, monkeypatch, view, said, route,
                                                   body, words):
    from types import SimpleNamespace

    got = []
    rid = "host-20261121-120000-111111"
    monkeypatch.setattr(host_runs, "view", lambda st, r: (200, {"run_id": r, **view}))
    for name in ("decide", "resume", "approve_action"):
        monkeypatch.setattr(host_runs, name, lambda st, r, b, _n=name: (
            got.append((_n, r, b)), (202, {"ok": True}))[1])
    for name in ("stop", "pause"):
        monkeypatch.setattr(host_runs, name, lambda st, r, _n=name: (
            got.append((_n, r, None)), (202, {"ok": True}))[1])
    monkeypatch.setattr(run_finish, "act", lambda st, r, b: (
        got.append(("finish", r, b)), (202, {"ok": True}))[1])
    cid, op, _made = _conversation(tmp_path)
    planner.record_run(cid, {"run_id": rid, "at": 1.0, "task_version": 1}, root=tmp_path)
    c = _call(tmp_path, cid, op, SimpleNamespace(host_runs_root=tmp_path / "runs"))
    c.route(said, spoken=True)
    assert _said(c) == [words] and got == []
    c.route("Yes, go ahead.", spoken=True)
    assert got == [(route, rid, body)]
    assert _said(c)[-1].startswith("Done.")


# What cannot be done in a run's state now is said, never asked.
@pytest.mark.parametrize(("view", "said", "words"), [
    ({"state": "ended", "can": {}, "finish": {"stage": "open", "pr": {"number": 12}}},
     "merge it", "#12 can't be merged yet: GitHub's checks are still running."),
    ({"state": "paused", "reason": "budget", "max_usd": 5, "can": {"resume": True},
      "budget": {"limit": 5, "raise_to": 7}},
     "raise the limit to 4 dollars", "That isn't more than its limit of $5. Say a bigger amount."),
    ({"state": "running", "can": {"stop": True}}, "raise the limit to 9 dollars",
     ("Its limit can change only while it's paused. It pauses by itself at its limit, and then "
      "I can raise it.")),
    ({"state": "running", "can": {"stop": True}}, "approve it",
     "There's nothing waiting for your approval right now."),
])
def test_what_cannot_be_done_now_is_said(tmp_path, monkeypatch, view, said, words):
    from types import SimpleNamespace

    monkeypatch.setattr(host_runs, "view", lambda st, r: (200, {"run_id": r, **view}))
    cid, op, _made = _conversation(tmp_path)
    planner.record_run(cid, {"run_id": "host-x1", "at": 1.0, "task_version": 1}, root=tmp_path)
    c = _call(tmp_path, cid, op, SimpleNamespace(host_runs_root=tmp_path / "runs"))
    c.route(said, spoken=True)
    assert _said(c) == [words] and c.pending is None


# "Go on" is also how a person asks Haskap to keep talking: with nothing for the run to go on
# with, it is talk (Haskap's own turn answers it), never a refusal.
def test_go_on_with_nothing_to_go_on_is_talk(tmp_path, monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setattr(host_runs, "view", lambda st, r: (200, {"run_id": r, "state": "running",
                                                                "can": {"stop": True}}))
    cid, op, _made = _conversation(tmp_path, [[("text", "Then the checks run.")]])
    planner.record_run(cid, {"run_id": "host-x2", "at": 1.0, "task_version": 1}, root=tmp_path)
    c = _call(tmp_path, cid, op, SimpleNamespace(host_runs_root=tmp_path / "runs"))
    c.route("Go on.", spoken=True)
    assert _said(c) == ["Then the checks run."] and c.pending is None


# "Move tests to PC 2": while the run runs it can't; paused, a yes proposes and applies the change
# through the same routes as the proposal card's Apply (the run's workflow names the machine).
def test_move_a_step_by_voice_applies_the_proposal_like_apply(tmp_path, ready, monkeypatch):  # noqa: F811
    state, _started = ready
    _machines(monkeypatch)
    run = _two_steps(state.host_runs_root, "host-20261121-120000-222222", status="paused")
    cid, op, _made = _conversation(tmp_path)
    c = _call(tmp_path, cid, op, state, run)
    c.route("Move the tests step to PC 2.", spoken=True)
    assert _said(c) == ["I'll move “tests” to PC 2. Shall I?"]
    c.route("first scan, on PC 2", spoken=True)     # not a yes: asked again
    assert _said(c)[-1].startswith("Sorry, I didn't catch a yes or a no.")
    c.route("yes", spoken=True)
    assert _said(c)[-1] == "Done. “tests” runs on PC 2 now."
    from harness.ui import run_changes

    props = run_changes.proposals(run)
    assert [(p["kind"], p["step_name"], p["machine"], p["status"], p["by"]) for p in props] == [
        ("machine", "tests", "pc2", "approved", "person")]
    wf = json.loads((run / "host" / "workflow.json").read_text(encoding="utf-8"))
    assert [n.get("machine") for n in wf["nodes"] if n.get("label") == "tests"] == ["pc2"]
    # A step that ran can't move: said, not asked.
    c.route("move first scan to PC 2", spoken=True)
    assert _said(c)[-1] == ("“first scan” has run already, so it can't move now. It can run "
                            "again in a second round.")


# Haskap's ask_to_do only asks: the call says the sentence after its turn, and nothing is done
# until the person's yes (pushing a pull request and a request on the call both still wait).
def test_haskaps_ask_to_do_only_asks_and_pushing_still_waits(tmp_path, ready, monkeypatch):  # noqa: F811
    state, started = ready
    _on_github(monkeypatch)
    run = _waiting(state.host_runs_root, "host-20261121-120000-333333")
    cid, op, made = _conversation(tmp_path, [
        [("call", "ask_to_do", {"action": "approve"}), ("text", "Sure.")],
        [("call", "ask_to_do", {"action": "merge"}), ("text", "Not yet.")]])
    c = _call(tmp_path, cid, op, state, run)
    c.route("Ship it, it looks great.", spoken=True)
    ok = made[-1].results[0]
    assert not ok["isError"] and "only on their yes" in ok["content"][0]["text"]
    ask = "I'll approve “Fix the login bug” and open the pull request. Shall I?"
    assert _said(c) == ["Sure.", ask] and started == []
    c.route("No, wait.", spoken=True)
    assert started == [] and _said(c)[-1] == "Okay, I won't."
    c.route("And then merge it when you can, okay?", spoken=True)
    bad = made[-1].results[-1]
    assert bad["isError"] and "isn't approved yet" in bad["content"][0]["text"]
    assert c.pending is None and started == []


# A request on the call (start the plan's run) is approved by voice through the stage's Approve
# (Call.decide: the plan's Start), only on a yes.
def test_a_request_on_the_call_is_approved_by_voice_like_its_button(tmp_path, monkeypatch):
    from harness.ui import plan_runs

    got = []
    monkeypatch.setattr(plan_runs, "start", lambda st, cid, body: (
        got.append((cid, body)), (202, {"run_id": "host-new"}))[1])
    cid, op, _made = _conversation(tmp_path, [[
        ("call", "ask_person", {"action": "start_run", "why": "the plan is ready"}),
        ("text", "Shall I start it?")]])
    c = call.start(cid, state=object(), engine=FakeEngine(),
                   agents=call.Agents(root=tmp_path, opener=op))
    c.route("Let's run the plan.", spoken=True)
    c.route("approve it", spoken=True)
    assert _said(c)[-1] == "I'll start the plan's run. Shall I?" and got == []
    c.route("yes please", spoken=True)
    assert got and got[0][0] == cid and got[0][1]["request_id"].startswith("call-")
    assert _said(c)[-1] == "Done."


# Yes and No on the stage answer the sentence waiting (op confirm), once.
def test_yes_on_the_stage_answers_it(tmp_path, ready):  # noqa: F811
    state, started = ready
    run = _waiting(state.host_runs_root, "host-20261121-120000-444444")
    cid, op, _made = _conversation(tmp_path)
    c = _call(tmp_path, cid, op, state, run)
    c.route("approve it", spoken=True)
    pid = c.view()["call"]["confirm"]["id"]

    def post(body):
        raw = json.dumps({"c": cid, **body}).encode()
        return call_route.post("/api/voice/call", len(raw), io.BytesIO(raw), state)

    assert post({"op": "confirm", "id": "nope", "yes": True})[0] == 409
    assert post({"op": "confirm", "id": pid, "yes": True}) == (202, {"accepted": True})
    end = time.monotonic() + 10
    while not started and time.monotonic() < end:
        time.sleep(0.02)
    assert len(started) == 1
    assert post({"op": "confirm", "id": pid, "yes": True})[0] == 409
    assert [m["text"] for m in _messages(tmp_path, cid) if m["who"] == "person"][-1] == "Yes"


# What the person said is read strictly: whole short commands only; yes is a whole yes.
def test_commands_and_answers_are_read_strictly():
    p = call_actions.parse
    assert p("Okay Haskap, approve it please.") == {"action": "approve"}
    assert p("go on") == {"action": "go_on", "soft": True}
    assert p("raise the limit to seven dollars") == {"action": "raise_limit", "usd": 7.0}
    assert p("Raise it to $7.50") == {"action": "raise_limit", "usd": 7.5}
    assert p("move tests to PC 2") == {"action": "move_step", "step": "tests", "machine": "pc 2"}
    for words in ("How do I merge it?", "stop", "yes",
                  "I think we should approve it because the tests pass", "Run the plan.",
                  "move it to PC 2"):
        assert p(words) is None, words
    a = call_actions.answer
    assert [a(w) for w in ("Yes.", "Yes, go ahead.", "sure Haskap", "No thanks.", "stop",
                           "maybe", "yes but wait", "")] == ["yes", "yes", "yes", "no", "no",
                                                              "", "", ""]


# Raised hands on a call come from the floor's claims: a guest whose claimed topic the words are
# about raises a hand (the floor keeps it too) and is given the floor after Haskap.
def test_raised_hands_use_the_floors_claims(tmp_path, monkeypatch):
    cid, op, _made = _conversation(tmp_path)
    c = call.start(cid, engine=FakeEngine(), agents=call.Agents(root=tmp_path, opener=op))
    seen = []
    monkeypatch.setattr(c, "guest_turn", lambda gid, text, **kw: (
        seen.append(("guest", gid, kw.get("joined"))), False)[1])
    assert c.invite("critic")
    conv = c.agents.conv(cid)
    assert not floor.claim(conv, "critic", "Critic", "failure modes")[1]
    assert floor.claims(c.agents.conv(cid))[0]["topic"] == "failure modes"
    monkeypatch.setattr(c, "haskap_turn", lambda text, spoken: seen.append(
        ("haskap", list(c.hands), floor.of(cid).view()["hands"], c.member("critic").state)))
    c.route("What failure modes could streaming have?", spoken=True)
    assert seen == [("haskap", ["critic"], ["critic"], "hand"), ("guest", "critic", True)]
    assert c.hands == [] and floor.of(cid).view()["hands"] == []
