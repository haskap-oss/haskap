# tests/haskap_agents/test_driving.py
# Purpose: Haskap driving a run live (harness.haskap_agents.driving), on a real host graph with
#   stand-in entries and fake host sessions: after each step it is shown the goal, what the step made
#   and what is left, and lets the run go on, leaves the next step a note, changes what is left of the
#   plan or stops it; the approval mode decides whether a change is made at once or asked about, with
#   the run paused; what cannot be done is said back to it; a step not done again without end; its own
#   limits raised by itself only in Full auto; a look that fails, a step gone quiet or going round in
#   circles (held only in Full auto), or taking far longer than expected; a member of a team that ended;
#   a step split into routes that run at the same time; a step of a route looked at, and its route's plan
#   changed or the run stopped there, while the routes beside it go on; what it says in a chat that is busy, or after
#   Haskap was restarted, said all the same; what it did told to Haskap in the chat; and a run started
#   with the Experiments off driven by nobody.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import threading
import time
from types import SimpleNamespace

import pytest

from harness.haskap_agents import driving, groupchat, planner
from harness.host import live_driving, runs
from harness.runtime import approval_settings
from harness.ui import host_runs, plan_runs, run_changes
from tests.haskap_agents.test_haskap_agents import CLAUDE, TASK, _error, opener
from tests.host.host_world import World, act

GOAL = {**TASK, "goal": "Users can log in again"}
FLOW = {"format": "haskap-host/1", "name": "Log in", "start": "s1", "max_steps": 30, "nodes": [
    {"id": "s1", "type": "entry", "entry": "claude-code", "entry_point": "change", "title": "Fix",
     "task": "Users can log in again\n\nThis step: Fix the bug", "label": "Fix the bug",
     "workspace": "shared"},
    {"id": "s2", "type": "entry", "entry": "researcher", "entry_point": "report", "title": "Report",
     "task": "Users can log in again\n\nThis step: Write it up", "label": "Write it up",
     "inputs": ["s1"], "workspace": "own"},
    {"id": "s3", "type": "entry", "entry": "claude-code", "entry_point": "change", "title": "Polish",
     "task": "Users can log in again\n\nThis step: Polish", "label": "Polish",
     "workspace": "shared"},
    {"id": "blocked", "type": "end", "outcome": "external_blocker"}],
    "edges": [{"from": "s1", "to": "s2", "when": ["completed"]}, {"from": "s1", "to": "blocked"},
              {"from": "s2", "to": "s3", "when": ["completed"]}, {"from": "s2", "to": "blocked"},
              {"from": "s3", "to": "end", "when": ["completed"]}, {"from": "s3", "to": "blocked"}]}


def _decide(verdict, why="It holds.", **more):
    return ("call", "decide", {"verdict": verdict, "why": why, **more})


# A run Haskap drives: a real host graph on stand-in entries, in a thread as its process, its
#   conversation, and a Driver whose sessions are ``looks`` (a script each, in order).
class Drive:
    def __init__(self, tmp_path, monkeypatch, *looks, mode="ask"):
        monkeypatch.setattr(live_driving, "POLL_SECONDS", 0.01)
        monkeypatch.setattr(planner, "install_problems", lambda doc, steps: [])
        monkeypatch.setattr(plan_runs, "accounts_missing", lambda ids, required=True: [])
        monkeypatch.setattr(approval_settings, "current", lambda: {"mode": mode})
        op, _made = opener([[("call", "propose_task", GOAL), ("text", "Proposed.")]])
        self.cid = planner.start("Fix my login bug", CLAUDE, opener=op)["id"]
        self.w = World(tmp_path, monkeypatch)
        self.w.script = {
            "claude-code": lambda n: act(workspace={"app.py": f"v{n}\n"}),
            "researcher": lambda n: act(outputs={"report": ("report", "report.md", f"# Report {n}\n")})}
        self.notes: list = []
        monkeypatch.setattr(groupchat, "_needs_you", lambda conv, name, said, key: self.notes.append(said))
        self.op, self.made = opener(*[[x] for x in looks])
        self.driver = driving.Driver(SimpleNamespace(), opener=self.op)
        self.status: dict = {}
        self.thread = None
        monkeypatch.setattr(host_runs, "driven", lambda state: [self.w.run_id])
        monkeypatch.setattr(host_runs, "run_dir", lambda state, rid: self.w.run_dir)
        monkeypatch.setattr(host_runs, "_ui_dir", lambda state, rid: tmp_path)
        monkeypatch.setattr(host_runs, "plan_of", lambda state, rid: {"conversation": self.cid})
        monkeypatch.setattr(host_runs, "resume", self._resume)
        # (Its thread stands in for the run's process.)
        monkeypatch.setattr(host_runs, "_drives", lambda pid, rid: self.thread is not None and self.thread.is_alive())

    # Takes any entry for a step put in (the stand-in catalog holds no more than a graph needs).
    def any_entry(self, monkeypatch, asks=False):
        monkeypatch.setattr(driving.catalog_view, "check_plan", lambda steps, kind=None: (
            [{**s, "n": 1, "entry_point": "change"} for s in steps], []))
        monkeypatch.setattr(planner, "licence_problems", lambda doc, steps: [])
        monkeypatch.setattr(driving, "asks_always", lambda eid: asks)

    # Runs the host on the run's workflow as it is now (``how`` start or resume), as its process.
    def _go(self, data, how):
        self.thread = threading.Thread(target=lambda: self.status.update(
            getattr(self.w.host(data, live=True), how)()))
        self.thread.start()

    def _resume(self, state, rid, body):
        self.resumed = body
        self._go(run_changes._workflow(self.w.run_dir), "resume")
        return 202, {"ok": True}

    # Starts the run and drives it until its host stands still. Returns: its status.
    def run(self, data=FLOW):
        self._go(data, "start")
        return self.until_still()

    def until_still(self):
        end = time.monotonic() + 30
        while time.monotonic() < end:
            self.driver.tick(wait=True)
            if not self.thread.is_alive() and (runs.describe(self.w.run_dir) or {}).get("state") != "running" \
                    and live_driving.waiting(self.w.run_dir) is None:
                self.thread.join()
                return self.status
            time.sleep(0.01)
        raise AssertionError("the run never stood still")

    def said(self):
        return [m for m in planner.get(self.cid)["messages"] if m.get("proposals")]

    def rows(self):
        return [(r["at"], r["kind"]) for r in live_driving.rows(self.w.run_dir)]


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HASKAP_HOME", str(tmp_path / "home"))
    return tmp_path


def test_it_looks_at_each_step_and_lets_a_plan_that_holds_run_on(home, monkeypatch):
    d = Drive(home, monkeypatch, [("names",), _decide("go_on", "The bug is gone.")],
              [_decide("go_on")])
    status = d.run()
    assert status["outcome"] == "completed" and status["trail"] == ["s1", "s2", "s3"]
    assert d.rows() == [("s1", "on"), ("s2", "on")] and d.said() == [] and d.notes == []
    first, second = d.made
    # A session of its own on the conversation's model: the goal, what the step made, what is left.
    assert first.kw["model"] == "claude-haiku-5-5" and first.closed
    assert "# Haskap, driving a run" in first.kw["instructions"]
    assert set(first.listed) == {"list_entries", "read_entry", "search_tools", "decide"}
    told = first.texts[0]
    assert "Fix the login bug" in told and "What just ended: s1: Fix the bug (claude-code)" in told
    assert "s2: Write it up (researcher); s3: Polish (claude-code)" in told
    assert "# Report 0" in second.texts[0]


# What it judges by is the project as it is now, its changed lines and new files: not the change as
# the checks last took it (steps have run since), and little of an agent's own log.
def test_it_is_shown_the_change_itself_as_it_is_now(tmp_path, monkeypatch):
    from harness.host import graph
    from tests.host.host_world import FIXED

    w = World(tmp_path, monkeypatch, git=True)
    w.script = {"coder": lambda n: act(workspace={"app.py": FIXED, "FINDINGS.md": "The cause is app.py\n",
                                                  "blob.bin": "a\0b", ".gitignore": "*.tmp\n", "x.tmp": "x"},
                                       outputs={"log": ("data", "log.json", "x" * 9000)})}
    w.host({"format": "haskap-host/1", "name": "t", "start": "code", "nodes": [
        {"id": "code", "type": "entry", "entry": "coder", "entry_point": "solve"}],
        "edges": [{"from": "code", "to": "end"}]}).start()
    host = w.run_dir / graph.HOST_DIR
    graph.write_json(host / "run.json", {"base": w.base})
    old = host / "candidates" / "abc123"
    old.mkdir(parents=True)
    (old / "change.patch").write_text(
        "diff --git a/old.txt b/old.txt\nnew file mode 100644\n--- /dev/null\n+++ b/old.txt\n"
        "@@ -0,0 +1 @@\n+as it was\n", encoding="utf-8")
    graph.write_json(host / "candidate.json", {"folder": str(old)})
    told = driving.digest(w.run_dir, {"at": "code", "next": "end", "trail": ["code"],
                                      "status": "completed", "outcome": "completed"})
    assert "FINDINGS.md +1 -0" in told and "+The cause is app.py" in told
    assert "-    return 'hello'" in told and "+    return 'hello, world'" in told
    assert "as it was" not in told
    # (What it is not shown of the change is said by name.)
    assert "  blob.bin\n" in told and "x.tmp (the project's .gitignore leaves it out)" in told
    assert "log.json" in told and "x" * driving.DATA_CHARS in told and "x" * 1000 not in told


def test_a_note_goes_to_the_next_step(home, monkeypatch):
    d = Drive(home, monkeypatch, [_decide("note"), _decide("note", "The cookie was renamed.",
                                                            note="The cookie is now sid.")],
              [_decide("go_on")])
    assert d.run()["outcome"] == "completed"
    assert _error(d.made[0].results[0]) == (True, "Say the note.")
    [row] = [r for r in live_driving.rows(d.w.run_dir) if r["kind"] == "note"]
    assert (row["at"], row["to"], row["note"]) == ("s1", "s2", "The cookie is now sid.")
    [note] = [p for p in (d.w.run_dir / "steering").rglob("note-*.json")]
    assert '"by": "haskap"' in note.read_text(encoding="utf-8")


DROP = _decide("change", "The report covers it, so I left the polish out.",
               changes=[{"kind": "drop", "step": "s3"}])


def test_in_ask_the_run_pauses_until_the_person_answers(home, monkeypatch):
    d = Drive(home, monkeypatch, [DROP])
    status = d.run()
    assert (status["status"], status["reason"]) == ("paused", "plan")
    [m] = d.said()
    assert m["who"] == "planner" and m["text"] == "The report covers it, so I left the polish out."
    [rec] = run_changes.proposals(d.w.run_dir)
    assert (rec["kind"], rec["status"], rec["changes"][0]["name"]) == ("plan", "open", "Polish")
    assert d.notes == [m["text"]] and d.w.ran("researcher") == 0
    # Applied: the run goes on at once, on the changed plan, the one before it kept.
    d.driver.opener = opener([[_decide("go_on")]])[0]
    code, out = host_runs.answer_proposal(None, d.w.run_id, {"id": rec["id"], "decision": "approve"})
    assert code == 200 and out["proposal"]["status"] == "approved"
    assert d.until_still()["trail"] == ["s1", "s2"]
    assert (d.w.run_dir / "host" / "workflow-v1.json").is_file()


# A run reads as paused a moment before its process has ended, and is resumed only then: in Full auto
# the change waits for that, or the run would stand still with its plan changed.
def test_the_run_goes_on_only_once_its_process_has_ended(home, monkeypatch):
    d = Drive(home, monkeypatch, [DROP], [_decide("go_on")], mode="full_auto")
    ended: list[float] = []

    class Proc:
        """The run's process: there for a while after the run has stopped."""

        def poll(self):
            if (runs.describe(d.w.run_dir) or {}).get("state") == "running":
                return None
            ended.append(time.monotonic())
            return 0 if ended[-1] - ended[0] > 0.4 else None

    resume, busy = host_runs.resume, []

    def checked(state, rid, body):
        busy.append(host_runs._busy(rid))
        host_runs._PROCS.pop(rid, None)
        return resume(state, rid, body)

    monkeypatch.setattr(host_runs, "resume", checked)
    monkeypatch.setitem(host_runs._PROCS, d.w.run_id, (Proc(), "start"))
    assert d.run()["trail"] == ["s1", "s2"] and busy == [False]


def test_not_now_goes_on_as_planned(home, monkeypatch):
    d = Drive(home, monkeypatch, [DROP], [_decide("go_on")])
    d.run()
    [rec] = run_changes.proposals(d.w.run_dir)
    host_runs.answer_proposal(None, d.w.run_id, {"id": rec["id"], "decision": "not_now"})
    status = d.until_still()
    assert status["outcome"] == "completed" and status["trail"] == ["s1", "s2", "s3"]


def test_resuming_another_way_keeps_the_plan(home, monkeypatch):
    d = Drive(home, monkeypatch, [DROP])
    d.run()
    run_changes.close_open(d.w.run_dir)
    [rec] = run_changes.proposals(d.w.run_dir)
    assert (rec["status"], rec["decided_by"]) == ("not_now", "person")
    with pytest.raises(run_changes.Refused):
        run_changes.answer(d.w.run_dir, rec["id"], "approve")


def test_in_full_auto_it_changes_the_plan_itself(home, monkeypatch):
    d = Drive(home, monkeypatch, [_decide("change", "The bug is still there.", changes=[
        {"kind": "redo", "step": "s1", "note": "Look at the session code."}])],
        [_decide("change", "Nothing guards it.", changes=[
            {"kind": "add", "entry": "claude-code", "entry_point": "change", "does": "Add a test",
             "title": "Add a test"}])],
        [_decide("go_on")], [_decide("go_on")], mode="full_auto")
    d.any_entry(monkeypatch)
    status = d.run()
    assert status["outcome"] == "completed", status
    assert status["trail"] == ["s1", "s1", "add-claude-code", "s2", "s3"]
    assert "Look at the session code." in d.w.calls[1]["task"] and "Add a test" in d.w.calls[2]["task"]
    assert [p["status"] for p in run_changes.proposals(d.w.run_dir)] == ["approved", "approved"]
    assert len(d.said()) == 2 and d.notes == [], "said, and nobody asked"


def test_a_step_that_can_act_in_the_world_is_asked_about_in_every_mode(home, monkeypatch):
    d = Drive(home, monkeypatch, [_decide("change", "It must be live.", changes=[
        {"kind": "add", "entry": "claude-code", "does": "Deploy it"}])], mode="full_auto")
    d.any_entry(monkeypatch, asks=True)
    assert d.run()["reason"] == "plan"
    assert run_changes.proposals(d.w.run_dir)[0]["status"] == "open" and len(d.notes) == 1


def test_which_entries_are_asked_about_in_every_mode():
    from harness.entries import registry

    listed = registry.entries()
    asked = {i for i in listed if driving.asks_always(i)}
    assert asked == {i for i, e in listed.items()
                     if e.manifest.risk.tier == "R3" or e.manifest.risk.confirm}
    assert asked and "gitleaks" not in asked and driving.asks_always("nosuch")


def test_what_cannot_be_done_is_said_back_in_the_same_look(home, monkeypatch):
    d = Drive(home, monkeypatch, [
        _decide("change", changes=[{"kind": "drop", "step": "s1"}]),
        _decide("change", changes=[{"kind": "add", "entry": "nosuch", "does": "x"}]),
        _decide("maybe"), _decide("go_on", " "), _decide("go_on")], [_decide("go_on")])
    assert d.run()["outcome"] == "completed"
    got = [_error(r) for r in d.made[0].results]
    assert [bad for bad, _ in got] == [True, True, True, True, False]
    assert "has run already" in got[0][1] and "nosuch" in got[1][1]
    assert run_changes.proposals(d.w.run_dir) == []


def test_a_step_is_not_done_again_without_end(home, monkeypatch):
    redo = _decide("change", "Still wrong.", changes=[{"kind": "redo", "step": "s1", "note": "Again."}])
    d = Drive(home, monkeypatch, [redo], [redo], [redo, _decide("go_on", "It will not get better.")],
              [_decide("go_on")], mode="full_auto")
    assert d.run()["trail"] == ["s1", "s1", "s1", "s2", "s3"]
    assert "has run 3 times" in _error(d.made[2].results[0])[1]


def test_past_its_changes_it_raises_its_limit_only_in_full_auto(home, monkeypatch):
    monkeypatch.setattr(driving, "CHANGES", 1)
    redo = _decide("change", "Wrong.", changes=[{"kind": "redo", "step": "s1", "note": "Again."}])
    d = Drive(home, monkeypatch, [redo], [redo], [_decide("go_on")], [_decide("go_on")],
              mode="full_auto")
    d.run()
    assert [(r["what"], r["to"]) for r in live_driving.rows(d.w.run_dir) if r["kind"] == "limit"] == [
        ("changes", 2)]
    assert d.notes == []


@pytest.mark.parametrize("mode", ["ask", "full_auto"])
def test_a_stop_asks_in_ask_and_leaves_the_run_in_full_auto(home, monkeypatch, mode):
    from harness.ui import run_finish

    left = []
    monkeypatch.setattr(run_finish, "act", lambda state, rid, body: left.append(body) or (200, {}))
    d = Drive(home, monkeypatch, [_decide("stop", "The server is gone, so nobody can log in.")],
              mode=mode)
    assert d.run()["reason"] == "plan" and d.w.ran("researcher") == 0
    assert left == ([{"action": "leave"}] if mode == "full_auto" else [])
    assert len(d.notes) == (0 if mode == "full_auto" else 1)


# After a step that failed (or checks that did not pass) the run is on its way to its end: it is told
# that going on gives the person nothing to decide on, and only a change goes on with it.
def test_it_is_told_when_going_on_would_end_the_run(home, monkeypatch):
    d = Drive(home, monkeypatch, [_decide("go_on")])
    d.w.script["claude-code"] = lambda n: act(status="failed")
    d.run()
    told = d.made[0].texts[0]
    assert "If it goes on now, the run ends here, not completed" in told
    assert "Steps this leaves out: s2: Write it up (researcher); s3: Polish (claude-code)." in told
    assert "Then Haskap's checks" not in told


def test_a_look_that_fails_never_holds_the_run(home, monkeypatch):
    d = Drive(home, monkeypatch, [("fail", "the plan is at its limit")], [("text", "Hm.")])
    assert d.run()["outcome"] == "completed"
    assert [r["why"] for r in live_driving.rows(d.w.run_dir)] == [
        "the plan is at its limit", "it decided nothing"]


# A run paused at its spending limit: in Full auto Haskap raises it when the rest is worth it, once
# for what was spent; in the other modes nothing is done, and its card asks.
@pytest.mark.parametrize("mode,verdict,raised", [("full_auto", "go_on", True),
                                                 ("full_auto", "stop", False), ("ask", "go_on", False)])
def test_the_spending_limit(home, monkeypatch, mode, verdict, raised):
    d = Drive(home, monkeypatch, [_decide(verdict, "One short step is left.")], mode=mode)
    (d.w.run_dir / "host" / "ledger.json").write_text('{"usd": 4.9}', encoding="utf-8")
    monkeypatch.setattr(runs, "describe", lambda folder: {"state": "paused", "status": {
        "reason": "budget", "node": "s3", "detail": "the limit is reached", "trail": ["s1", "s2"]}})
    monkeypatch.setattr(host_runs, "view", lambda state, rid: (200, {"budget": {"raise_to": 9}}))
    given = []
    monkeypatch.setattr(host_runs, "resume", lambda state, rid, body: given.append(body) or (202, {}))
    d.driver.tick(wait=True)
    d.driver.tick(wait=True)
    assert given == ([{"max_usd": 9}] if raised else [])
    assert len(d.made) == (1 if mode == "full_auto" else 0)


# Has the run's own signals say that each step of ``events()`` ({step: [(kind, when)]}) is working and did that.
def _seen(monkeypatch, events) -> None:
    from harness.entries import signals

    # Returns: signals.going's answer for them: each step's first event is its beginning.
    def going(_folder):
        how = {node: {"began": 1, "since": signals._epoch(did[0][1]), "last": signals._epoch(did[-1][1]),
                      "asked": len(did) - 1} for node, did in events().items()}
        return {node: {"state": "working"} for node in how}, how

    monkeypatch.setattr(signals, "going", going)


# A step that goes round in circles is never quiet: it is looked in on by how many requests it made,
# and held where it is in Full auto alone; the person is told in every mode.
#   (Claude Code on a Claude plan makes its requests itself: its commands are counted.)
@pytest.mark.parametrize("mode,kind", [("full_auto", "model"), ("ask", "model"), ("full_auto", "command")])
def test_a_step_that_goes_on_and_on_is_looked_in_on_and_held(home, monkeypatch, mode, kind):
    from datetime import UTC, datetime

    from harness.entries import steering

    d = Drive(home, monkeypatch, [_decide("go_on")],
              [_decide("stop", "It repeats the same checks, so I hold it here.")], mode=mode)
    now = datetime.now(UTC).isoformat()
    made = {"n": driving.BUSY_REQUESTS - 1}
    _seen(monkeypatch, lambda: {"s1": [("step", now), *((kind, now) for _ in range(made["n"]))]})
    (d.w.run_dir / "host" / "workflow.json").write_text(__import__("json").dumps(FLOW), encoding="utf-8")

    def tick():
        d.driver._quiet_at.clear()
        d.driver.tick(wait=True)
        return len(d.made)

    assert tick() == 0
    made["n"] += 1
    assert tick() == 1 and "after 60 model requests or commands" in d.made[0].texts[0]
    made["n"] = driving.BUSY_REQUESTS * 2 - 1
    assert tick() == 1, "again only once that has doubled"
    made["n"] += 1
    assert tick() == 2 and d.notes == ["It repeats the same checks, so I hold it here."]
    held = steering.held(d.w.run_dir, "s1")
    assert (held["by"] == "haskap" and "repeats" in held["why"]) if mode == "full_auto" else held is None
    # A held step is left alone.
    made["n"] = driving.BUSY_REQUESTS * 4
    if mode == "full_auto":
        assert tick() == 2


def test_a_step_gone_quiet_is_looked_in_on_once(home, monkeypatch):

    d = Drive(home, monkeypatch, [_decide("change"), _decide("note", "It waits for input.",
                                                              note="Run the tests without a pager.")])
    old = "2026-01-01T00:00:00+00:00"
    _seen(monkeypatch, lambda: {"s1": [("step", old)]})
    (d.w.run_dir / "host" / "workflow.json").write_text(__import__("json").dumps(FLOW), encoding="utf-8")
    d.driver.tick(wait=True)
    d.driver._quiet_at.clear()
    d.driver.tick(wait=True)
    assert "no sign of life" in d.made[0].texts[0] and len(d.made) == 1
    assert "one of: go_on, note, stop" in _error(d.made[0].results[0])[1]
    assert d.rows() == [("s1", "note")]


# A look at a step that is quiet, busy or long is told which steps ran before it, by their names, each as
# often as it ran; a check that ran is none of them.
@pytest.mark.parametrize("why", ["quiet", "busy", "long"])
def test_a_look_at_a_working_step_says_what_ran_before_it(home, monkeypatch, why):
    import json
    from datetime import UTC, datetime, timedelta

    d = Drive(home, monkeypatch, [_decide("go_on")])
    flow = json.loads(json.dumps(FLOW))
    flow["nodes"][1]["minutes"] = 15
    (d.w.run_dir / "host" / "workflow.json").write_text(json.dumps(flow), encoding="utf-8")
    (d.w.run_dir / "audit.jsonl").write_text("".join(json.dumps(
        {"event": "host_step", "node": n, "visit": v, "outcome": "completed"}) + "\n"
        for n, v in (("s1", 1), ("checks", 1), ("s1", 2))), encoding="utf-8")
    now = datetime.now(UTC)
    began = (now - timedelta(minutes=60 if why == "long" else 1)).isoformat()
    _seen(monkeypatch, lambda: {"s2": {"quiet": [("step", "2026-01-01T00:00:00+00:00")],
                                       "busy": [("step", began)] + [("command", now.isoformat())] * driving.BUSY_REQUESTS,
                                       "long": [("step", began), ("command", now.isoformat())]}[why]})
    d.driver.tick(wait=True)
    first = next(x for x in d.made[0].texts[0].splitlines() if x.startswith("The steps that ran"))
    assert first.startswith("The steps that ran: s1: ") and first.endswith(" x2") and ";" not in first, first


# A step far past the time it was expected to take is looked in on, once a visit.
def test_a_step_that_takes_far_longer_than_expected_is_looked_in_on_once(home, monkeypatch):
    import json
    from datetime import UTC, datetime, timedelta


    d = Drive(home, monkeypatch, [_decide("note", "It adds more than it was asked.", note="Finish the fix only.")])
    flow = json.loads(json.dumps(FLOW))
    flow["nodes"][0]["minutes"] = 15
    (d.w.run_dir / "host" / "workflow.json").write_text(json.dumps(flow), encoding="utf-8")

    # The step has worked since ``at``, its last command just now. Returns: how many looks there were.
    def tick(at):
        _seen(monkeypatch, lambda: {"s1": [("step", at.isoformat()), ("command", datetime.now(UTC).isoformat())]})
        d.driver._quiet_at.clear()
        d.driver.tick(wait=True)
        return len(d.made)

    now = datetime.now(UTC)
    assert tick(now - timedelta(minutes=29)) == 0, "less than twice as long"
    late = now - timedelta(minutes=31)
    assert tick(late) == 1
    assert "after about 31 min, and was expected to take about 15 min" in d.made[0].texts[0]
    assert tick(late) == 1 and d.rows() == [("s1", "note")]


# Each member of a team that ends is looked at while its leader goes on, once; a leader that waits for
# its team is not said to be quiet.
def test_a_member_of_a_team_that_ended_is_looked_at(home, monkeypatch):
    import json
    from datetime import UTC, datetime


    d = Drive(home, monkeypatch, [_decide("note", "The page forgot the error.", note="Have Page show the error.")])
    flow = json.loads(json.dumps(FLOW))
    flow["nodes"][0] = {"id": "s1", "type": "agent", "agent": "claude-code", "task": "Fix it", "label": "Fix the bug",
                        "team": [{"id": "m1", "title": "Page", "start": "p"}, {"id": "m2", "title": "API", "start": "a"}]}
    flow["nodes"] += [{**FLOW["nodes"][1], "id": i, "inputs": [], "workspace": "shared"} for i in ("p", "a")]
    flow["edges"] += [{"from": i, "to": "join"} for i in ("p", "a")]
    (d.w.run_dir / "host" / "workflow.json").write_text(json.dumps(flow), encoding="utf-8")

    def rows(*what):
        (d.w.run_dir / "audit.jsonl").write_text("".join(json.dumps(
            {"ts": datetime.now(UTC).isoformat(), "event": "host_route", "node": "s1", "visit": 1, "lead": "Claude Code",
             "route": r, "title": t, "status": s, "detail": x, "files": f}) + "\n" for r, t, s, x, f in what),
            encoding="utf-8")

    # Returns: how many looks there were once the steps ``working`` were seen, quiet for months.
    def tick(*working):
        old = "2026-01-01T00:00:00+00:00"
        _seen(monkeypatch, lambda: {i: [("step", old if i == "s1" else datetime.now(UTC).isoformat())]
                                    for i in working})
        d.driver._quiet_at.clear()
        d.driver.tick(wait=True)
        return len(d.made)

    begun = [("m1", "Page", "started", "Build the sign-in page", []), ("m2", "API", "started", "Build the API", [])]
    rows(*begun)
    assert tick("s1", "p", "a") == 0
    rows(*begun, ("m1", "Page", "completed", "", ["page.html"]))
    assert tick("s1", "a") == 1
    look = d.made[0].texts[0]
    assert "leads a team and is still working. Page, a member of its team, just finished" in look
    assert "It was asked to: Build the sign-in page" in look and "It changed: page.html" in look
    assert tick("s1", "a") == 1 and d.rows() == [("s1", "note")]


# A long step still to run is said to be long, and is split into routes, whose steps really run.
def test_a_long_step_is_split_into_routes(home, monkeypatch):
    import json

    flow = json.loads(json.dumps(FLOW))
    flow["nodes"][2]["minutes"] = 45
    ways = [{"title": t, "steps": [{"entry": "researcher", "does": t, "minutes": 20}]} for t in ("Buttons", "Colours")]
    d = Drive(home, monkeypatch, [_decide("change", "Two parts that share nothing.", changes=[
        {"kind": "split", "step": "s3", "routes": [{**ways[0], "title": " "}, ways[1]]}]),
        _decide("change", "Two parts that share nothing.", changes=[{"kind": "split", "step": "s3", "routes": ways}])],
        *[[_decide("go_on")]] * 6, mode="full_auto")
    monkeypatch.setattr(driving.catalog_view, "check_plan", lambda steps, kind=None: (
        [{**s, "n": 1, "entry_point": "report"} for s in steps], []))
    monkeypatch.setattr(planner, "licence_problems", lambda doc, steps: [])
    monkeypatch.setattr(driving, "asks_always", lambda eid: False)
    status = d.run(flow)
    assert "Polish (claude-code) [about 45 min, long]" in d.made[0].texts[0]
    assert "give each route a short name" in _error(d.made[0].results[0])[1]
    assert status["outcome"] == "completed", status
    did = [c["task"].split("This step: ")[-1].split("\n")[0] for c in d.w.calls]
    assert did[:2] == ["Fix the bug", "Write it up"] and sorted(did[2:]) == ["Buttons", "Colours"], did
    [p] = run_changes.proposals(d.w.run_dir)
    assert p["status"] == "approved"


# Two routes, then a last step.
FORK = {"format": "haskap-host/1", "name": "Log in", "start": "both", "max_steps": 30, "nodes": [
    {"id": "both", "type": "routes", "routes": [{"id": "a", "title": "Sign-in", "start": "a1"},
                                                {"id": "b", "title": "Docs", "start": "b1"}]},
    {"id": "a1", "type": "entry", "entry": "claude-code", "entry_point": "change", "title": "Fix",
     "task": "Users can log in again\n\nThis step: Fix the bug", "label": "Fix the bug",
     "workspace": "shared"},
    {"id": "b1", "type": "entry", "entry": "researcher", "entry_point": "report", "title": "Report",
     "task": "Users can log in again\n\nThis step: Write it up", "label": "Write it up",
     "workspace": "own"},
    {"id": "s3", "type": "entry", "entry": "researcher", "entry_point": "report", "title": "Sum up",
     "task": "Users can log in again\n\nThis step: Sum up", "label": "Sum up", "workspace": "own"},
    {"id": "blocked", "type": "end", "outcome": "external_blocker"}],
    "edges": [{"from": "a1", "to": "join", "when": ["completed"]}, {"from": "a1", "to": "blocked"},
              {"from": "b1", "to": "join", "when": ["completed"]}, {"from": "b1", "to": "blocked"},
              {"from": "both", "to": "s3", "when": ["completed"]}, {"from": "both", "to": "blocked"},
              {"from": "s3", "to": "end", "when": ["completed"]}, {"from": "s3", "to": "blocked"}]}
AGAIN = _decide("change", "The bug is still there.", changes=[
    {"kind": "redo", "step": "a1", "note": "Look at the session code."}])


# Has route b's step end only once route a's has run ``times`` and Haskap's change to a was decided on
# (``status``, any for a stop, which only waits).
def _b_waits(d, times, *status):
    report = d.w.script["researcher"]

    def waits(n):
        end = time.monotonic() + 20
        while d.w.ran("claude-code") < times or not any(
                not status or p["status"] in status for p in run_changes.proposals(d.w.run_dir)):
            assert time.monotonic() < end, "route a never went on while b was at work"
            time.sleep(0.01)
        return report(n)

    d.w.script["researcher"] = waits


def _pauses(d):
    return [e.reason for e in d.w.events() if type(e).__name__ == "HostPaused"]


# In Full auto a route's own plan is changed at once: here b is at work until a's step has run twice,
# which it could not if the run had to stop for the change.
def test_a_routes_plan_is_changed_while_the_other_goes_on(home, monkeypatch):
    d = Drive(home, monkeypatch, [AGAIN], *[[_decide("go_on")]] * 5, mode="full_auto")
    _b_waits(d, 2, "approved")
    status = d.run(FORK)
    assert status["outcome"] == "completed" and _pauses(d) == [], status
    assert status["trail"] == ["a1", "a1", "b1", "both", "s3"]
    first = d.made[0].texts[0]
    assert 'This is the route "Sign-in", which runs at the same time as: Docs.' in first
    assert "What this route changed so far:" in first and "+v0" in first
    assert "Then the routes are brought together." in first and "That was the last step" not in first
    assert "Look at the session code." in [c for c in d.w.calls if c["entry"] == "claude-code"][1]["task"]
    assert [p["status"] for p in run_changes.proposals(d.w.run_dir)] == ["approved"]
    assert (d.w.workspace / "app.py").read_text() == "v1\n"


# Otherwise the person is asked, with the route alone waiting; either answer lets it go on.
@pytest.mark.parametrize("decision", ["approve", "not_now"])
def test_the_person_is_asked_about_a_route_while_the_other_goes_on(home, monkeypatch, decision):
    d = Drive(home, monkeypatch, [_decide("change", "Nothing guards it.", changes=[
        {"kind": "add", "entry": "claude-code", "entry_point": "change", "does": "Add a test",
         "title": "Add a test"}])], *[[_decide("go_on")]] * 5)
    d.any_entry(monkeypatch)
    _b_waits(d, *((2, "approved") if decision == "approve" else (1, "not_now")))
    d._go(FORK, "start")
    end = time.monotonic() + 20
    while not d.notes:
        assert time.monotonic() < end
        d.driver.tick(wait=True)
        time.sleep(0.01)
    [rec] = run_changes.proposals(d.w.run_dir)
    assert rec["status"] == "open" and rec["look"]["route"] == "Sign-in"
    assert not live_driving.looking(d.w.run_dir)
    code, _out = host_runs.answer_proposal(None, d.w.run_id, {"id": rec["id"], "decision": decision})
    assert code == 200 and not hasattr(d, "resumed")
    status = d.until_still()
    assert status["outcome"] == "completed" and _pauses(d) == [], status
    added = ["add-claude-code"] if decision == "approve" else []
    assert [k for k in status["trail"] if k != "b1"] == ["a1", *added, "both", "s3"]


# Answered only once the run was paused: the run goes on, on the changed plan.
def test_a_route_asked_about_in_a_paused_run_goes_on_changed(home, monkeypatch):
    from harness.runtime import pause_request

    d = Drive(home, monkeypatch, [AGAIN], *[[_decide("go_on")]] * 5)
    _b_waits(d, 1)
    d._go(FORK, "start")
    end = time.monotonic() + 20
    while not (d.notes and d.w.ran("researcher")):
        assert time.monotonic() < end
        d.driver.tick(wait=True)
        time.sleep(0.01)
    pause_request.request_pause(d.w.run_dir)
    status = d.until_still()
    assert (status["status"], status["reason"]) == ("paused", "owner")
    [rec] = run_changes.proposals(d.w.run_dir)
    host_runs.answer_proposal(None, d.w.run_id, {"id": rec["id"], "decision": "approve"})
    status = d.until_still()
    assert status["outcome"] == "completed" and d.w.ran("claude-code") == 2, status
    assert "session code" in [c for c in d.w.calls if c["entry"] == "claude-code"][1]["task"]


# Stopping the run at a step of a route stops the ones beside it between their steps; not now goes on.
@pytest.mark.parametrize("mode", ["ask", "full_auto"])
def test_a_stop_in_a_route_stops_the_run(home, monkeypatch, mode):
    left = []
    monkeypatch.setattr("harness.ui.run_finish.act", lambda state, rid, body: left.append(body))
    d = Drive(home, monkeypatch, [_decide("stop", "It cannot be done.")], *[[_decide("go_on")]] * 5, mode=mode)
    _b_waits(d, 1)
    status = d.run(FORK)
    assert (status["status"], status["reason"], status["node"]) == ("paused", "plan", "both"), status
    [rec] = run_changes.proposals(d.w.run_dir)
    if mode == "full_auto":
        assert rec["status"] == "approved" and left == [{"action": "leave"}]
        return
    assert rec["status"] == "open" and d.w.ran("claude-code") == 1
    host_runs.answer_proposal(None, d.w.run_id, {"id": rec["id"], "decision": "not_now"})
    status = d.until_still()
    assert status["outcome"] == "completed" and d.w.ran("claude-code") == 1, status


# A step of another route, or after them, is no route's to change while they run.
@pytest.mark.parametrize("change", [{"kind": "drop", "step": "s3"}, {"kind": "change", "step": "b1", "does": "x"},
                                    {"kind": "add", "after": "s3", "node": {}}])
def test_a_route_changes_only_its_own_steps(change):
    from harness.host import replan

    with pytest.raises(replan.ReplanError, match="is not in this route"):
        replan.replan(FORK, at="a1", nxt="join", trail=["a1"], changes=[change], path=["both", "a"])


# A chat in the middle of a long turn (an agents' discussion) is written to once that ends: the
# question is never lost, or the run would wait with nothing to answer.
def test_a_question_waits_for_a_busy_chat_and_is_then_said(home, monkeypatch):
    d = Drive(home, monkeypatch, [DROP])
    lock = groupchat._lock(d.cid)
    assert lock.acquire(timeout=5)
    try:
        assert d.run()["reason"] == "plan"
        assert d.said() == [] and len(d.driver._unsaid) == 1 and d.notes
        d.driver.tick(wait=True)
        assert d.said() == []
    finally:
        lock.release()
    d.driver.tick(wait=True)
    d.driver.tick(wait=True)
    [m] = d.said()
    assert m["proposals"][0]["id"] == run_changes.proposals(d.w.run_dir)[0]["id"] and not d.driver._unsaid


# Haskap ended before it could ask: the next one finds the question and asks it, once.
def test_a_question_never_said_is_said_after_a_restart(home, monkeypatch):
    d = Drive(home, monkeypatch, [DROP])
    monkeypatch.setattr(driving, "_say", lambda *a: False)
    d.run()
    assert d.said() == []
    monkeypatch.undo()
    for name, value in (("driven", lambda state: []), ("root_of", lambda state: d.w.run_dir.parent),
                        ("plan_of", lambda state, rid: {"conversation": d.cid})):
        monkeypatch.setattr(host_runs, name, value)
    monkeypatch.setenv("HASKAP_HOME", str(home / "home"))
    after = driving.Driver(SimpleNamespace())
    after.tick(wait=True)
    after.tick(wait=True)
    assert len(d.said()) == 1
    again = driving.Driver(SimpleNamespace())
    again.tick(wait=True)
    assert len(d.said()) == 1


# A run started before Haskap was restarted is driven on; one whose process is gone is not.
def test_a_run_started_by_an_earlier_haskap_is_driven_on(tmp_path, monkeypatch):
    import json

    for rid, state in (("host-20261221-100000-aaaaaa", "running"),
                       ("host-20261221-100000-bbbbbb", "interrupted")):
        host = tmp_path / rid / "host"
        host.mkdir(parents=True)
        (host / "run.json").write_text(json.dumps({"live": True}), encoding="utf-8")
        (host / "live.json").write_text(json.dumps({"pid": 1, "state": state}), encoding="utf-8")
    monkeypatch.setattr(host_runs, "run_dir", lambda state, rid: tmp_path / rid)
    monkeypatch.setattr(host_runs, "_describe", lambda folder: {
        "state": json.loads((folder / "host" / "live.json").read_text(encoding="utf-8"))["state"]})
    host_runs._PROCS.clear()
    assert host_runs.driven(SimpleNamespace(host_runs_root=tmp_path)) == ["host-20261221-100000-aaaaaa"]


# The last step is looked at whatever it is (a scan that calls no model too): Haskap holds all the run
#   made to each part of "done when" before its checks and the person's decision, and is shown what
#   each earlier step made, not only the last.
def test_after_the_last_step_all_the_run_made_is_held_to_done_when(home, monkeypatch):
    from harness.entries import manifest, registry

    d = Drive(home, monkeypatch, [_decide("go_on")], [_decide("go_on")],
              [_decide("go_on", "The fix and its write-up are both there.")])
    monkeypatch.setattr(registry, "ran", lambda eid: SimpleNamespace(manifest=eid))
    monkeypatch.setattr(manifest, "calls_model", lambda m, point: m != "claude-code")
    flow = {**FLOW, "edges": [*FLOW["edges"][:4],
                              {"from": "s3", "to": "check", "when": ["completed"]},
                              {"from": "s3", "to": "blocked"}, {"from": "check", "to": "end"}]}
    flow["nodes"] = [*FLOW["nodes"], {"id": "check", "type": "check", "of": ["s3"], "kinds": ["files"]}]
    d.run(flow)
    assert d.rows() == [("s1", "on"), ("s2", "on"), ("s3", "on")]
    first, _second, last = (m.texts[0] for m in d.made)
    assert "That was the last step" not in first
    assert "That was the last step" in last and 'each part of "Done when"' in last
    assert "Earlier, s2: Write it up (researcher) made" in last and "# Report 0" in last
    assert "## After the last step" in d.made[-1].kw["instructions"]
    assert "Done when:" in last


# One that ends its turn in words alone is asked once more, in the same session.
def test_a_look_that_only_talks_is_asked_once_more(home, monkeypatch):
    d = Drive(home, monkeypatch)
    op, made = opener([[("text", "It looks good.")], [_decide("go_on", "The bug is gone.")]],
                      [[("text", "Fine.")], [("text", "Really.")]])
    d.driver.opener = op
    assert d.run()["outcome"] == "completed"
    assert [len(s.texts) for s in made] == [2, 2] and "call `decide` now" in made[0].texts[1]
    assert d.rows() == [("s1", "on"), ("s2", "late")]


# What an agent's last commands gave is in its own log, far past the start that is shown: it is told
# (a test run says how it went at its end), so no step is added only to see it. Other data is not.
def test_it_is_shown_what_the_last_commands_gave(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, git=True)
    log = json.dumps({"info": {"config": "c" * 3000}, "messages": [
        {"role": "user", "content": "Do it"},
        *[{"role": "tool", "content": f"answer {k}"} for k in range(6)],
        {"role": "tool", "content": "." * 5000 + "Ran 9 tests in 0.067s OK"},
        {"role": "exit", "content": ""}]})
    w.script = {"coder": lambda n: act(outputs={"log": ("data", "log.json", log)})}
    w.host({"format": "haskap-host/1", "name": "t", "start": "code", "nodes": [
        {"id": "code", "type": "entry", "entry": "coder", "entry_point": "solve"}],
        "edges": [{"from": "code", "to": "end"}]}).start()
    told = driving.digest(w.run_dir, {"at": "code", "next": "end", "trail": ["code"],
                                      "status": "completed", "outcome": "completed"})
    assert "Ran 9 tests in 0.067s OK" in told and "answer 5" in told and "answer 2" not in told
    assert "." * (driving.ANSWER_CHARS + 1) not in told
    for other in ("no json", "[1, 2]", '{"messages": 3}', '{"messages": ["x"]}', "{}"):
        assert driving._answers(other) == ""


# However much a step changed, a look is given a bounded part of it, what ran and how it ended first.
def test_a_look_is_given_a_bounded_part_of_a_huge_change(tmp_path, monkeypatch):
    from harness.host import graph

    w = World(tmp_path, monkeypatch, git=True)
    big = "".join(f"line {i} " + "y" * 3000 + "\n" for i in range(400))
    w.script = {"coder": lambda n: act(workspace={f"part{k}.txt": big for k in range(6)})}
    w.host({"format": "haskap-host/1", "name": "t", "start": "code", "nodes": [
        {"id": "code", "type": "entry", "entry": "coder", "entry_point": "solve"}],
        "edges": [{"from": "code", "to": "end"}]}).start()
    graph.write_json(w.run_dir / graph.HOST_DIR / "run.json", {"base": w.base})
    told = driving.digest(w.run_dir, {"at": "code", "next": "end", "trail": ["code"],
                                      "status": "completed", "outcome": "completed"})
    assert len(told) <= driving.DIGEST_CHARS + 60 and "It ended completed" in told
    assert "more characters]" in told and "y" * (driving.LINE_CHARS + 1) not in told


# Each look is a session apart from the chat: the ledger tells Haskap there what it did and why.
def test_haskap_in_the_chat_knows_what_it_did_as_it_drove(home, monkeypatch):
    from harness.haskap_agents import ledger

    d = Drive(home, monkeypatch, [_decide("note", "The cookie was renamed.", note="It is now sid.")], [DROP])
    d.run()
    conv = groupchat._load_conv(planner.Planner, d.cid, None)
    monkeypatch.setattr(ledger, "run_folders", lambda c, root=None: [d.w.run_dir])
    ledger.sync_runs(conv)
    told = ledger.text(d.cid)
    assert "What you did as you drove it:" in told
    assert "after s1: you left s2 a note: It is now sid. (The cookie was renamed.)" in told
    assert "you asked the person whether to change the plan: leave out “Polish”; they have not answered" in told
    [rec] = run_changes.proposals(d.w.run_dir)
    d.driver.opener = opener([[_decide("go_on")]])[0]
    host_runs.answer_proposal(None, d.w.run_id, {"id": rec["id"], "decision": "not_now"})
    ledger.sync_runs(conv)
    assert "they kept the plan (The report covers it" in ledger.text(d.cid)
    d.until_still()
