# tests/host/test_lead.py
# Purpose: Checks that an agent leads a team in a run (harness.host.lead): it starts members on tasks,
#   several at once and again, each on a copy of its own, waits for them, and what it brings in is in
#   its working copy, a place both changed marked for it to settle; what becomes of members still
#   working, of a question, a pause, a used-up allowance and a crash; what the agent is told; and the
#   teams that are refused (harness.host.workflow). The agent is a stand-in that makes the calls its
#   tools would make (harness.entries.ask_person carries them: tests/entries/test_ask_person.py).
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import threading
import time

import pytest

from harness.host import asked, graph, lead
from harness.host import workflow as hw
from harness.record import events
from harness.runtime import pause_request
from tests.host.host_world import CATALOG, World, _entry, _point, act


# Returns: A workflow: Claude Code leads Page (left, then third) and API (right), then a last step.
def _wf(**node) -> dict:
    def step(nid, entry):
        return {"id": nid, "type": "entry", "entry": entry, "entry_point": "solve", "task": f"do {nid}",
                "label": f"Makes {nid}"}

    return {"format": "haskap-host/1", "name": "A team", "start": "boss", "nodes": [
        {"id": "boss", "type": "agent", "agent": "claude-code", "task": "Build it", "team": [
            {"id": "page", "title": "Page", "start": "p1"},
            {"id": "api", "title": "API", "start": "a1"}], **node},
        step("p1", "left"), step("p2", "third"), step("a1", "right"),
        {**step("last", "coder"), "inputs": ["a1"]},
        {"id": "blocked", "type": "end", "outcome": "external_blocker", "detail": "stopped"}],
        "edges": [{"from": "boss", "to": "last", "when": ["completed"]}, {"from": "boss", "to": "blocked"},
                  {"from": "p1", "to": "p2", "when": ["completed"]}, {"from": "p1", "to": "blocked"},
                  {"from": "p2", "to": "join", "when": ["completed"]}, {"from": "p2", "to": "blocked"},
                  {"from": "a1", "to": "join", "when": ["completed"]}, {"from": "a1", "to": "blocked"},
                  {"from": "last", "to": "end"}]}


# A world whose Claude Code runs ``world.lead(do, n)`` as its turn (its n-th), do(what, member, task) being a
#   call of its team's tools; it ends as that returns (None: completed).
@pytest.fixture
def world(tmp_path, monkeypatch):
    for eid in ("left", "right", "third"):
        monkeypatch.setitem(CATALOG, eid, _entry(
            eid, "own-client", _point("solve", ("change", "files", True, ""),
                                      ("notes", "document", False, "notes.md"))))
    w = World(tmp_path, monkeypatch)
    w.answers, w.asked, turns = [], [], [0]

    def turn(_n):
        kw = w.calls[-1]["kw"]

        def ask(question, choices):
            w.asked.append((question, choices))
            return w.answers.pop(0) if w.answers else {"answered": False, "why": "no answer came"}

        def do(what, member="", task=""):
            got = kw["team"]({"op": "team", "do": what, "member": member, "task": task}, ask,
                             lambda: False)
            return got["text"] if got["ok"] else "NO " + got["text"]

        n, turns[0] = turns[0], turns[0] + 1
        return w.lead(do, n) or act()

    w.script["claude-code"] = turn
    return w


def _team_events(w) -> list[tuple[str, str]]:
    return [(e.route, e.status) for e in w.events() if isinstance(e, events.HostRoute)]


# Two members at once, each on the agent's words and its copy as it was; what it brings in is there, and
# the next step has it and what they handed on.
def test_the_agent_starts_its_team_at_once_and_brings_its_work_in(world):
    meet = threading.Barrier(2, timeout=20)
    seen = {}

    def left(_n):
        meet.wait()
        seen["shared"] = (world.calls[0]["workspace"] / "shared.py").exists()
        return act(workspace={"page.html": "<p>page</p>\n"})

    def right(_n):
        meet.wait()
        return act(workspace={"api.py": "api = 1\n"}, outputs={"notes": ("document", "notes.md", "GET /api")})

    def boss(do, _n):
        (world.workspace / "shared.py").write_text("port = 80\n")
        assert "Page is working" in do("start_work", "page", "Build the page. It calls GET /api.")
        assert "API is working" in do("start_work", "API", "Build the API.")
        assert do("start_work", "api", "Again").startswith("NO API is still working")
        first = do("wait_for_work")
        if "Still working" in first:
            first += do("wait_for_work")
        assert "Page finished." in first and "API finished." in first and "GET /api" in first
        assert not (world.workspace / "api.py").exists()       # nothing is merged by itself
        assert "api.py" in do("bring_in", "api")
        assert "page.html" in do("bring_in", "page")
        assert (world.workspace / "api.py").read_text() == "api = 1\n"
        assert "Work brought in" in do("team")

    world.lead, world.script["left"], world.script["right"] = boss, left, right
    out = world.host(_wf(), asked=asked.of(_wf())).start()
    assert (out["status"], out["outcome"]) == ("ended", "completed"), out
    assert seen["shared"] and (world.workspace / "page.html").exists()
    task = next(c["task"] for c in world.calls if c["entry"] == "claude-code")
    assert "Build it" in task and "## Your team" in task and "Makes p1 (left); then Makes p2 (third)" in task
    p1, p2 = (next(c["task"] for c in world.calls if c["entry"] == e) for e in ("left", "third"))
    assert "do p1" in p1 and "Build the page. It calls GET /api." in p1 and "Build the page." in p2
    # (What the leader asks of a member is not the person's.)
    assert {c["kw"]["person_asked"] for c in world.calls if c["entry"] in ("left", "right")} == {"do p1", "do a1"}
    assert "GET /api" in next(c["task"] for c in world.calls if c["entry"] == "coder")
    assert out["trail"][-2:] == ["boss", "last"] and set(out["trail"][:3]) == {"p1", "p2", "a1"}
    got = world.host(_wf()).results()
    assert got["boss"]["team"]["api"] | {"detail": ""} == {
        "title": "API", "status": "completed", "starts": 1, "brought_in": True, "left_out": False,
        "files": ["api.py"], "detail": ""}
    assert got["a1"]["workspace"] == got["last"]["workspace"]
    assert _team_events(world)[-2:] == [("api", "merged"), ("page", "merged")]
    assert {e.lead for e in world.events() if isinstance(e, events.HostRoute)} == {"Claude-Code"}


# A member whose work is not right is started again on a copy of what is there now; its first try is
# left out.
def test_a_member_is_started_again_with_what_to_do_differently(world):
    world.script["right"] = lambda n: act(workspace={"api.py": f"api = {n}\n"})

    def boss(do, _n):
        do("start_work", "api", "Build the API.")
        assert "API finished." in do("wait_for_work", "api")
        do("start_work", "api", "It returns 0; return 1.")
        assert "do not" not in do("wait_for_work", "api")
        do("bring_in", "api")
        assert "already" in do("bring_in", "api")

    world.lead = boss
    out = world.host(_wf()).start()
    assert out["outcome"] == "completed", out
    assert (world.workspace / "api.py").read_text() == "api = 1\n"
    tasks = [c["task"] for c in world.calls if c["entry"] == "right"]
    assert "return 1" in tasks[1] and "return 1" not in tasks[0]
    visits = [e.visit for e in world.events() if isinstance(e, events.HostStep) and e.node == "a1"]
    assert len(set(visits)) == 2


def test_a_place_both_changed_is_left_for_the_agent_to_settle(world):
    world.script["right"] = lambda _n: act(workspace={"app.py": "print('api')\n"})

    def boss(do, _n):
        do("start_work", "api", "Greet.")
        do("wait_for_work")
        (world.workspace / "app.py").write_text("print('boss')\n")
        said = do("bring_in", "api")
        assert "app.py" in said and "<<<<<<<" in said
        text = (world.workspace / "app.py").read_text()
        assert "<<<<<<< " in text and "print('api')" in text and "print('boss')" in text
        (world.workspace / "app.py").write_text("print('both')\n")

    world.lead = boss
    assert world.host(_wf()).start()["outcome"] == "completed"
    assert (world.workspace / "app.py").read_text() == "print('both')\n"
    assert ("api", "conflict") in _team_events(world)


# What it leaves working is stopped as it ends, and work it did not bring in is left out and said.
def test_what_is_not_brought_in_is_left_out(world, monkeypatch):
    monkeypatch.setattr(graph, "PAUSE_POLL_SECONDS", 0.05)
    world.script["right"] = lambda _n: act(workspace={"api.py": "api = 1\n"})
    going, stopped = threading.Event(), []

    def left(_n):
        going.set()
        stopped.append(world.calls[-1]["kw"]["controls"].stop.wait(20))
        return act("stopped", note="stopped")

    def boss(do, _n):
        do("start_work", "api", "Build the API.")
        do("wait_for_work", "api")
        do("start_work", "page", "Build the page.")
        assert going.wait(20)

    world.lead, world.script["left"] = boss, left
    out = world.host(_wf()).start()
    assert out["outcome"] == "completed", out
    got = world.host(_wf()).results()["boss"]
    assert stopped == [True] and world.ran("third") == 0
    assert "Not brought in: API" in got["detail"] and got["team"]["page"]["status"] in ("stopped", "failed")
    assert not (world.workspace / "api.py").exists()


def test_a_member_that_fails_is_told_and_brings_nothing(world):
    world.script["right"] = lambda _n: act("failed", note="no compiler")

    def boss(do, _n):
        do("start_work", "api", "Build the API.")
        assert "API did not finish" in do("wait_for_work")
        assert do("bring_in", "api").startswith("NO API did not finish")
        assert do("bring_in", "page").startswith("NO Page has not been started")
        assert do("start_work", "nobody", "x").startswith("NO No member")
        assert do("start_work", "page").startswith("NO Say in `task`")

    world.lead = boss
    assert world.host(_wf()).start()["outcome"] == "completed"


# A member's checkpoint is the person's question, asked through the agent's run while it waits.
@pytest.mark.parametrize("go", [True, False])
def test_a_members_question_reaches_the_person(world, go):
    world.answers = [{"answered": True, "choice": 0 if go else 1}]
    said = []

    def boss(do, _n):
        do("start_work", "api", "Build the API.")
        said.append(do("wait_for_work"))

    world.lead = boss
    before = {"kind": "checkpoint", "scope": "step", "step": "a1", "settings": {"question": "Start a1?"},
              "words": ""}
    assert world.host(_wf(), modifiers=(before,)).start()["outcome"] == "completed"
    assert world.asked == [("API: Start a1?", ["Go on", "Stop it"])]
    assert ("API finished." if go else "API did not finish") in said[0]
    assert world.ran("right") == (1 if go else 0)


# A member at the run's spending limit stops the agent and pauses the run; raised, both go on, and the
# agent is told where its team stands.
def test_a_used_up_allowance_pauses_the_run_and_a_raised_one_goes_on(world, monkeypatch):
    monkeypatch.setattr(graph, "PAUSE_POLL_SECONDS", 0.05)
    world.script["left"] = lambda _n: act(workspace={"page.html": "1\n"})
    told = []

    def boss(do, n):
        told.append(world.calls[-1]["task"])
        if n == 0:
            do("start_work", "page", "Build the page.")
            do("wait_for_work")
            do("bring_in", "page")
            world.ledger.charge(stage="build", role="builder", cost_usd=4.9999)
            do("start_work", "api", "Build the API.")
            assert "stopping here" in do("wait_for_work")
            return act("stopped", note="stopped by Haskap")
        assert "API finished." in do("wait_for_work", "api")
        do("bring_in", "api")
        return None

    world.lead = boss
    world.script["right"] = lambda _n: act(workspace={"api.py": "api = 1\n"})
    out = world.host(_wf()).start()
    assert (out["status"], out["reason"]) == ("paused", "budget"), out
    assert world.ran("right") == 0
    world.raise_allowance(50)
    out = world.host(_wf()).resume()
    assert out["outcome"] == "completed", out
    assert (world.workspace / "api.py").exists() and world.ran("left") == 1
    assert "interrupted" not in told[0] and "interrupted" in told[-1] and "Work brought in" in told[-1]


# The person's pause holds the members between their steps, and they go on with the run.
def test_a_pause_holds_the_members(world):
    def left(_n):
        pause_request.request_pause(world.run_dir, "owner")
        return act()

    def boss(do, _n):
        do("start_work", "page", "Build the page.")
        time.sleep(1)
        assert world.ran("third") == 0
        (world.run_dir / pause_request.PAUSE_FILE).unlink()
        assert "Page finished." in do("wait_for_work")

    world.lead, world.script["left"] = boss, left
    assert world.host(_wf()).start()["outcome"] == "completed"
    assert world.ran("third") == 1


# Haskap ended while a member worked: the resumed run starts the agent again and the member goes on
# after the step it had finished.
def test_a_crash_goes_on_where_the_members_were(world, monkeypatch):
    end = threading.Event()

    def boss(do, n):
        if n == 0:
            do("start_work", "page", "Build the page.")
            assert end.wait(20)
            raise KeyboardInterrupt
        assert "Page finished." in do("wait_for_work", "page")

    def third(n):
        if n == 0:
            end.set()
            raise KeyboardInterrupt
        return act()

    world.lead, world.script["third"] = boss, third
    # (A process that is gone ends nothing: what its team was doing stays as it was written.)
    ended = lead.Team._ended
    monkeypatch.setattr(lead.Team, "_ended", lambda *a: None)
    with pytest.raises(KeyboardInterrupt):
        world.host(_wf()).start()
    monkeypatch.setattr(lead.Team, "_ended", ended)
    out = world.host(_wf()).resume()
    assert out["outcome"] == "completed", out
    assert world.ran("left") == 1 and world.ran("third") == 2


def test_a_team_is_started_only_so_often(world, monkeypatch):
    monkeypatch.setattr(hw, "MAX_STARTS", 2)

    def boss(do, _n):
        for _ in range(2):
            do("start_work", "api", "Again.")
            do("wait_for_work")
        assert "the most in one turn" in do("start_work", "api", "Again.")

    world.lead = boss
    assert world.host(_wf()).start()["outcome"] == "completed"


# A member may lead a team of its own, and hold routes.
def test_a_member_may_lead_a_team_of_its_own(world):
    wf = _wf()
    wf["nodes"][3] = {"id": "a1", "type": "agent", "agent": "codex", "task": "Lead the API", "team": [
        {"id": "db", "title": "Database", "start": "d1"}]}
    wf["nodes"].append({"id": "d1", "type": "entry", "entry": "right", "entry_point": "solve", "task": "db"})
    wf["edges"] += [{"from": "d1", "to": "join", "when": ["completed"]}, {"from": "d1", "to": "blocked"}]
    CATALOG["codex"] = _entry("codex", "host-agent", _point("change", ("change", "files", True, "")))
    try:
        world.script["right"] = lambda _n: act(workspace={"db.sql": "x\n"})

        def codex(_n):
            team = next(c for c in reversed(world.calls) if c["entry"] == "codex")["kw"]["team"]
            for do, member, task in (("start_work", "db", "Make it"), ("wait_for_work", "", ""),
                                     ("bring_in", "db", "")):
                assert team({"do": do, "member": member, "task": task}, None, lambda: False)["ok"]
            return act()

        def boss(do, _n):
            do("start_work", "api", "Lead it.")
            assert "db.sql" in do("wait_for_work")
            do("bring_in", "api")

        world.script["codex"], world.lead = codex, boss
        out = world.host(wf).start()
    finally:
        CATALOG.pop("codex")
    assert out["outcome"] == "completed", out
    assert (world.workspace / "db.sql").exists() and {"d1", "a1", "boss"} <= set(out["trail"])


@pytest.mark.parametrize("change, says", [
    ({"agent": "aider"}, "cannot lead a team"),
    ({"machine": "lab"}, "works on this computer"),
    ({"verdict_file": "v.json"}, "leads no team"),
    ({"team": [{"id": "page", "start": "p1"}, {"id": "api", "start": "p2"}]}, "no path from the start|share"),
    ({"team": [{"id": "page", "start": "p1"}, {"id": "api", "start": "boss"}]}, "leads back into"),
])
def test_teams_that_cannot_work_are_refused(world, change, says):
    with pytest.raises(hw.HostWorkflowError, match=says):
        hw.parse(_wf(**change))


def test_a_member_takes_nothing_from_its_leader_or_a_member_beside_it(world):
    for src, says in (("boss", "is given its task by boss"), ("p1", "runs at the same time")):
        wf = _wf()
        wf["nodes"][3]["inputs"] = [src]
        with pytest.raises(hw.HostWorkflowError, match=says):
            hw.parse(wf)
