# tests/host/test_go_back.py
# Purpose: Checks going back to a step of a run (harness.host.go_back): a new run stands where the old one
#   did as that step began, its working copy, results, visits, records and spending, does the step again
#   as the person says and goes on, and the old run is left as it was. In a step inside routes, a routes
#   node, a member of a team and the agent that leads it, a step that ran more than once, a run whose
#   plan changed, one waiting for the person, one with keys for runs (never kept), and one that kept too
#   little (refused, with why).
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import copy
import json
import shutil
import zlib
from pathlib import Path

import pytest

from harness.host import cli, estimate, go_back, graph, routes, step_starts, step_time
from harness.host import workflow as hw
from harness.record import events
from harness.record.audit import AuditLog
from harness.record.budget import Ledger
from harness.runtime import run_keys
from tests.host.host_world import (
    CATALOG,
    FIXED,
    MODEL,
    REVIEWER,
    TEST_COMMAND,
    TEST_ID,
    World,
    _entry,
    _point,
    act,
)

OTHER = "openai/gpt-6-luna"


# Returns: An entry step.
def _step(nid: str, entry: str, **kw) -> dict:
    return {"id": nid, "type": "entry", "entry": entry, "entry_point": "solve", "task": f"do {nid}", **kw}


def _ends(*pairs) -> list[dict]:
    return [e for a, b in pairs for e in ({"from": a, "to": b, "when": ["completed"]}, {"from": a, "to": "no"})]


NO = {"id": "no", "type": "end", "outcome": "external_blocker", "detail": "stopped"}
# One, two, three, one after another.
LINE = {"format": hw.FORMAT, "name": "Line", "start": "one", "nodes": [
    _step("one", "left"), _step("two", "right"), _step("three", "third"), NO],
    "edges": [*_ends(("one", "two"), ("two", "three")), {"from": "three", "to": "end"}]}
# One, then routes a (a1, a2) and b (b1) at the same time, then a last step.
ROUTES = {"format": hw.FORMAT, "name": "Routes", "start": "one", "nodes": [
    _step("one", "coder"), {"id": "both", "type": "routes", "routes": [
        {"id": "a", "title": "API", "start": "a1"}, {"id": "b", "title": "Page", "start": "b1"}]},
    _step("a1", "left"), _step("a2", "left"), _step("b1", "right"), _step("last", "third"), NO],
    "edges": [*_ends(("one", "both"), ("a1", "a2"), ("a2", "join"), ("b1", "join"), ("both", "last")),
              {"from": "last", "to": "end"}]}
# Claude Code leads Page (p1, p2) and API (a1), then a last step.
TEAM = {"format": hw.FORMAT, "name": "Team", "start": "boss", "nodes": [
    {"id": "boss", "type": "agent", "agent": "claude-code", "task": "Build it", "team": [
        {"id": "page", "title": "Page", "start": "p1"}, {"id": "api", "title": "API", "start": "a1"}]},
    _step("p1", "left"), _step("p2", "third"), _step("a1", "right"), _step("last", "coder"), NO],
    "edges": [*_ends(("boss", "last"), ("p1", "p2"), ("p2", "join"), ("a1", "join")),
              {"from": "last", "to": "end"}]}


# A world whose entries each write a line of their own into log.txt, and whose runs can be gone back in.
class Back(World):

    def __init__(self, tmp_path, monkeypatch, **kw) -> None:
        super().__init__(tmp_path, monkeypatch, **kw)
        self.cost, self.top = 0.1, self
        self.script = dict.fromkeys(("left", "right", "third", "coder"), self.writes)

    # A step that says in a file of its own which call it was and what it saw.
    def writes(self, _n) -> dict:
        c = self.mine.call
        name = c["call_id"].split("/")[-1].split(":")[-1]
        saw = sorted(p.name for p in c["workspace"].glob("*.txt"))
        task = c["task"].split("\n")[0].removeprefix("do ")
        return act(workspace={f"{task}.txt": f"{len(self.calls)} {name} saw {saw}\n"})

    # Keeps the run's settings as the CLI does, then starts plan ``wf``.
    def go(self, wf: dict, **settings) -> dict:
        self.settings = {"run_id": self.run_id, "model": MODEL, "workspace": str(self.workspace),
                         "goal": "Do it", "repo": str(self.repo or ""), "base": self.base, "max_usd": 5.0,
                         "started": graph._now(), "allowance": [{"usd": 5.0, "at": graph._now()}], **settings}
        graph.write_json(self.run_dir / graph.HOST_DIR / "run.json", self.settings)
        return cli._host(self.run_dir, self.settings, hw.parse(wf), self.proxy, self.audit).start()

    # Goes back to ``step``. Returns: the new run's world, its host ready to go on.
    def back(self, step: str, visit: int = 0, new: str = "host-again", **kw) -> Back:
        run_dir, settings, left = go_back.prepare(self.run_dir, new, step, visit, **kw)
        w = copy.copy(self)
        w.run_id, w.run_dir, w.settings, w.left = new, run_dir, settings, left
        w.audit, w.workspace = AuditLog(self.root, new), Path(settings["workspace"])
        w.ledger = Ledger(run_usd_ceiling=settings["max_usd"])
        w.ledger.carry(json.loads((run_dir / "host" / "ledger.json").read_text()))
        w.proxy = copy.copy(self.proxy)
        w.proxy.state = type(self.proxy.state)(ledger=w.ledger)
        self.top.ledger = w.ledger           # (What an entry costs is charged to the run at work.)
        w._was = len(self.calls)
        return w

    def resume(self, decision=None) -> dict:
        wf = hw.parse(json.loads((self.run_dir / "host" / "workflow.json").read_text()))
        return cli._host(self.run_dir, self.settings, wf, self.proxy, self.audit).resume(decision)

    # Returns: The tasks of the entries run since the run was gone back in, by their first line.
    def did(self) -> list[str]:
        return [c["task"].split("\n")[0].removeprefix("do ") for c in self.calls[getattr(self, "_was", 0):]
                if not c["review"]]

    def files(self) -> dict[str, str]:
        return {p.relative_to(self.workspace).as_posix(): p.read_text() for p in self.workspace.rglob("*")
                if p.is_file() and ".git" not in p.parts}


# Returns: Every file of run folder ``d`` with its content.
def _whole(d: Path) -> dict:
    return {p.relative_to(d).as_posix(): p.read_bytes() for p in d.rglob("*") if p.is_file() and not p.is_symlink()}


@pytest.fixture
def world(tmp_path, monkeypatch) -> Back:
    for eid in ("left", "right", "third"):
        monkeypatch.setitem(CATALOG, eid, _entry(eid, "own-client", _point("solve", ("change", "files", True, ""))))
    return Back(tmp_path, monkeypatch)


def test_a_finished_run_goes_on_from_an_earlier_step_and_stays_as_it_was(world):
    assert world.go(LINE)["outcome"] == "completed"
    old, before = _whole(world.run_dir), world.files()
    seen = go_back.look(world.run_dir, "two")
    assert seen["kept"] == [["one", 1]] and seen["again"] == ["two", "three"] and seen["visits"] == [1]
    assert seen["spent_usd"] == pytest.approx(0.1) and seen["max_usd"] == 5.0
    assert (seen["note"], seen["model"], seen["left_out"], seen["changed_plan"]) == (True, True, [], False)
    w = world.back("two", note="use SQLite instead", model=OTHER)
    # It stands where the old one did as that step began.
    assert w.files() == {"app.py": before["app.py"], "one.txt": before["one.txt"]}
    assert w.ledger.summary()["usd"] == pytest.approx(0.1)
    assert w.steps() == ["one"]
    out = w.resume()
    assert (out["outcome"], out["trail"]) == ("completed", ["one", "two", "three"]), out
    assert w.did() == ["two", "three"]                            # nothing already paid for runs again
    call = w.calls[-2]
    assert "use SQLite instead" in call["task"] and call["model"] == OTHER and w.calls[-1]["model"] == MODEL
    assert w.workspace.is_relative_to(w.run_dir) and all(
        c["workspace"].is_relative_to(w.run_dir) for c in w.calls[-2:])
    assert w.steps() == ["one", "two", "three"] and w.ledger.summary()["usd"] == pytest.approx(0.3)
    went = next(e for e in w.events() if isinstance(e, events.HostWentBack))
    assert (went.from_run, went.node, went.visit, went.kept, went.again) == (
        "host-test", "two", 1, ["one-1"], ["two", "three"])
    assert _whole(world.run_dir) == old                           # and the old run is as it was
    assert str(world.run_dir) + "/" not in json.dumps(w.host(LINE).results())
    # From there it can be gone back in again, to a step it took over too.
    again = w.back("one", new="host-third")
    assert again.files() == {"app.py": before["app.py"]} and again.steps() == []
    assert again.resume()["outcome"] == "completed" and again.did() == ["one", "two", "three"]


def test_a_failed_step_and_a_first_one_can_be_done_again(world):
    world.script["third"] = lambda _n: act("failed", workspace={"half.txt": "half"}, note="no")
    assert world.go(LINE)["outcome"] == "external_blocker"
    world.script["third"] = world.writes
    w = world.back("three")
    assert "half.txt" not in w.files() and w.resume()["outcome"] == "completed" and w.did() == ["three"]
    first = world.back("one", new="host-first")
    assert first.resume()["outcome"] == "completed" and first.did() == ["one", "two", "three"]


# A step that ran twice: each time is a place of its own.
def test_a_step_that_ran_more_than_once(world):
    wf = {"format": hw.FORMAT, "name": "Loop", "start": "make", "nodes": [
        _step("make", "left", inputs=["ask"]), {"id": "ask", "type": "person", "question": "Ship it?", "of": ["make"]}, NO],
        "edges": [{"from": "make", "to": "ask", "when": ["completed"]}, {"from": "make", "to": "no"},
                  {"from": "ask", "to": "end", "when": ["accept"]},
                  {"from": "ask", "to": "make", "when": ["revise"], "max": 3}, {"from": "ask", "to": "no"}]}
    n = iter(range(9))
    world.script["left"] = lambda _n: act(workspace={f"try{next(n)}.txt": "x"})
    assert world.go(wf)["status"] == "waiting"
    assert world.resume({"decision": "revise", "note": "bolder", "by": "owner"})["status"] == "waiting"
    assert go_back.look(world.run_dir, "make")["visits"] == [1, 2]
    second, first = world.back("make", 2, new="host-2"), world.back("make", 1, new="host-1")
    assert set(second.files()) == {"app.py", "try0.txt"} and set(first.files()) == {"app.py"}
    out = second.resume()
    assert out["status"] == "waiting" and out["trail"][:3] == ["make", "ask", "make"]
    assert set(second.files()) == {"app.py", "try0.txt", "try2.txt"}
    assert "bolder" in second.calls[-1]["task"]                   # what was said then is still told
    assert second.resume({"decision": "approve", "note": "", "by": "owner"})["outcome"] == "completed"
    # The old one still waits, and can still be answered.
    assert graph.read_json(world.run_dir / "host" / "status.json")["status"] == "waiting"
    assert world.resume({"decision": "approve", "note": "", "by": "owner"})["outcome"] == "completed"


# A step inside a route: the route beside it is taken as it ended, not run again.
def test_a_step_inside_a_route_keeps_the_route_beside_it(world):
    assert world.go(ROUTES)["outcome"] == "completed"
    before = world.files()
    seen = go_back.look(world.run_dir, "a2")
    assert sorted(map(tuple, seen["kept"])) == [("a1", 1), ("b1", 1), ("one", 1)]
    assert seen["again"] == ["a2", "both", "last"]
    w = world.back("a2", note="shorter")
    out = w.resume()
    assert out["outcome"] == "completed", out
    assert w.did() == ["a2", "last"] and "shorter" in w.calls[-2]["task"]
    now = w.files()
    assert set(now) == set(before) and now["b1.txt"] == before["b1.txt"] and now["a1.txt"] == before["a1.txt"]
    assert now["a2.txt"] != before["a2.txt"]
    assert sorted(w.steps()) == ["a1", "a2", "b1", "both", "last", "one"]
    assert [(e.route, e.status) for e in w.events() if isinstance(e, events.HostRoute)][-2:] == [
        ("a", "merged"), ("b", "merged")]
    assert w.host(ROUTES).results()["both"]["routes"]["b"]["files"] == ["b1.txt"]
    # The first step of a route, and going back again from there.
    first = w.back("b1", new="host-b1")
    assert first.resume()["outcome"] == "completed" and first.did() == ["b1", "last"]
    assert first.files()["a2.txt"] == now["a2.txt"]


# The route beside it waits for the person: in the new run too, and in the old one still.
def test_a_route_that_waits_beside_it_still_waits(world):
    wf = copy.deepcopy(ROUTES)
    wf["nodes"].append(_step("b2", "right"))
    wf["edges"] = [e for e in wf["edges"] if e["from"] != "b1"] + _ends(("b1", "b2"), ("b2", "join"))
    ask = {"kind": "checkpoint", "scope": "step", "step": "b2", "settings": {"question": "Go on?"}, "words": ""}
    yes = {"decision": "approve", "note": "", "by": "owner"}
    assert world.go(wf, modifiers=[ask])["status"] == "waiting"
    assert go_back.look(world.run_dir, "a1")["beside"] == {"redo": [], "live": ["Page"]}
    w = world.back("a1")
    out = w.resume()
    assert out["status"] == "waiting" and w.did() == ["a1", "a2"], (out, w.did())
    assert w.resume(yes)["outcome"] == "completed" and w.did() == ["a1", "a2", "b2", "last"]
    assert world.resume(yes)["outcome"] == "completed"
    assert set(world.files()) == set(w.files())


# What each request cost is counted by the step that made it: the route beside it, and what came before.
def test_what_was_spent_inside_routes(world):
    real = world._run_entry

    def run(*a, **kw):
        out = real(*a, **kw)
        n = len(world.calls)
        with open(world.run_dir / "proxy.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps({"grant_id": f"g-{n}", "call_id": world.calls[n - 1]["call_id"], "status": 200,
                                "model": MODEL, "calculated_usd": 0.1, "tokens": 10,
                                "run_id": world.run_id}) + "\n")
        return out

    from harness.entries import run as entry_run

    patch = pytest.MonkeyPatch()
    patch.setattr(entry_run, "run_entry", run)
    try:
        assert world.go(ROUTES)["outcome"] == "completed"
    finally:
        patch.undo()
    # (One, a1 and b1; not a2 and last.)
    assert go_back.look(world.run_dir, "a2")["spent_usd"] == pytest.approx(0.3)
    assert go_back.look(world.run_dir, "last")["spent_usd"] == pytest.approx(0.4)
    w = world.back("a2")
    rows = [json.loads(x) for x in (w.run_dir / "proxy.jsonl").read_text().splitlines()]
    assert len(rows) == 3 and {r["run_id"] for r in rows} == {"host-again"}
    # What it took over is the old run's to count: a later estimate does not see it twice.
    assert estimate.usage_of(world.run_dir)["requests"] == 5
    assert estimate.usage_of(w.run_dir)["requests"] == 3
    assert estimate.usage_of(w.run_dir, own=True) | {"usd": 0} == {
        "steps": [], "reviews": [], "explanations": 0, "requests": 0, "usd": 0}
    assert step_time._times_of(w.run_dir) == []


# The route beside it had failed: it is done again from the step that failed, or they could never meet.
def test_a_route_that_failed_beside_it_goes_on_too(world):
    world.script["right"] = lambda _n: act("failed", workspace={"half.txt": "x"}, note="no")
    assert world.go(ROUTES)["outcome"] == "external_blocker"
    world.script["right"] = world.writes
    assert go_back.look(world.run_dir, "a2")["beside"] == {"redo": ["Page"], "live": []}
    w = world.back("a2")
    out = w.resume()
    assert out["outcome"] == "completed", out
    assert sorted(w.did()) == ["a2", "b1", "last"] and "half.txt" not in w.files()


def test_routes_themselves_are_done_again_with_every_route(world):
    assert world.go(ROUTES)["outcome"] == "completed"
    w = world.back("both", note="as one page")
    assert set(w.files()) == {"app.py", "one.txt"}
    assert w.resume()["outcome"] == "completed" and sorted(w.did()) == ["a1", "a2", "b1", "last"]
    told = {c["task"].split("\n")[0][3:]: "as one page" in c["task"] for c in w.calls[-4:]}
    assert told == {"a1": True, "b1": True, "a2": False, "last": False}
    with pytest.raises(go_back.GoBackError):
        world.back("both", new="host-m", model=OTHER)


# Routes inside a route: each level is put back.
def test_a_step_in_routes_inside_a_route(world):
    wf = copy.deepcopy(ROUTES)
    wf["nodes"] += [{"id": "in", "type": "routes", "routes": [
        {"id": "x", "title": "X", "start": "x1"}, {"id": "y", "title": "Y", "start": "y1"}]},
        _step("x1", "left"), _step("y1", "right")]
    wf["edges"] = [e for e in wf["edges"] if e["from"] != "a1"] + _ends(
        ("a1", "in"), ("in", "a2"), ("x1", "join"), ("y1", "join"))
    assert world.go(wf)["outcome"] == "completed"
    before = world.files()
    w = world.back("x1")
    out = w.resume()
    assert out["outcome"] == "completed", out
    assert w.did() == ["x1", "a2", "last"]
    now = w.files()
    assert set(now) == set(before) and {n for n in now if now[n] != before[n]} == {"x1.txt", "a2.txt", "last.txt"}


# The turn of Claude Code: ``lead(do, n)``, do(what, member, task) a call of its team's tools.
def _lead(world: Back, lead) -> None:
    turns = [0]

    def turn(_n):
        kw = world.calls[-1]["kw"]

        def do(what, member="", task=""):
            got = kw["team"]({"op": "team", "do": what, "member": member, "task": task},
                             lambda *_a: {"answered": False, "why": "no"}, lambda: False)
            return got["text"] if got["ok"] else "NO " + got["text"]

        n, turns[0] = turns[0], turns[0] + 1
        return lead(do, n) or act()

    world.script["claude-code"] = turn


# A step of a member: its agent starts its turn again, told where the team stands; the member started
# before it is kept, and the member goes on from that step.
def test_a_step_of_a_team_member(world):
    said = []

    def boss(do, n):
        if n:
            said.append(world.calls[-1]["task"])
            do("wait_for_work", "page")
            do("bring_in", "page")
            return
        do("start_work", "api", "Build the API.")
        do("wait_for_work", "api")
        do("bring_in", "api")
        do("start_work", "page", "Build the page.")
        do("wait_for_work", "page")
        do("bring_in", "page")

    _lead(world, boss)
    assert world.go(TEAM)["outcome"] == "completed"
    before = world.files()
    seen = go_back.look(world.run_dir, "p2")
    assert seen["lead"] == "boss" and seen["again"] == ["p2", "boss", "last"]
    w = world.back("p2", note="in blue")
    assert w.files().keys() == {"app.py", "a1.txt"}               # the agent's copy, as Page started
    out = w.resume()
    assert out["outcome"] == "completed", out
    assert sorted(w.did()) == ["Build it", "last", "p2"]
    assert "in blue" in next(c["task"] for c in w.calls[w._was:] if c["task"].startswith("do p2"))
    now = w.files()
    assert now["p1.txt"] == before["p1.txt"] and now["a1.txt"] == before["a1.txt"] != "" and \
        now["p2.txt"] != before["p2.txt"]
    assert said and "API" in said[0]
    # The one that leads: its whole team again.
    lead = world.back("boss", new="host-boss")
    assert lead.files().keys() == {"app.py"}


# A member that was started again: the start the step is of, with the one before it kept as it stood (here not
# brought in), and nothing of a start after it.
def test_a_step_of_a_member_that_was_started_twice(world):
    def boss(do, n):
        if not n:
            do("start_work", "api", "Build the API.")
            do("wait_for_work", "api")
            do("start_work", "page", "Build the page.")
            do("wait_for_work", "page")
            do("start_work", "api", "Again.")
            do("wait_for_work", "api")
            do("bring_in", "api")
        else:
            do("wait_for_work", "page")
            do("bring_in", "api")
        do("bring_in", "page")

    _lead(world, boss)
    assert world.go(TEAM)["outcome"] == "completed"
    before = world.files()
    w = world.back("p1")
    assert [(r.route, r.status) for r in w.events() if isinstance(r, events.HostRoute)].count(
        ("api", "started")) == 1
    out = w.resume()
    assert out["outcome"] == "completed", out
    assert sorted(w.did()) == ["Build it", "last", "p1", "p2"]
    assert set(w.files()) == set(before) and w.files()["a1.txt"] != before["a1.txt"]      # (its first try's)
    state = json.loads(next((w.run_dir / "host" / "teams").glob("boss-1/state.json")).read_text())
    assert [(x["member"], x["status"], x["merged"]) for x in state["starts"]] == [
        ("api", "completed", True), ("page", "completed", True)]


# The plan is the run's own as it was then: a change made to it since is not in it.
def test_the_plan_is_the_one_the_run_had_then(world):
    assert world.go(LINE)["outcome"] == "completed"
    now = json.loads((world.run_dir / "host" / "workflow.json").read_text())
    now["nodes"][2]["task"] = "do another thing"
    graph.write_json(world.run_dir / "host" / "workflow.json", now)
    assert go_back.look(world.run_dir, "two")["changed_plan"]
    w = world.back("two")
    assert w.resume()["outcome"] == "completed" and w.did() == ["two", "three"]


# The keys for runs are in its .env while its steps work: they are never kept, and the new run gets them itself.
# What a step left in its folder is copied with its links as links: nothing is written, read or waited for through one.
def test_no_link_a_step_left_is_followed(world, tmp_path):
    assert world.go(LINE)["outcome"] == "completed"
    theirs, run = tmp_path / "theirs", world.run_dir
    (theirs / "info").mkdir(parents=True)
    (theirs / "info" / "alternates").write_text(f"{run}/x\r\n")
    left = next((run / "host" / "nodes").glob("one-1*")) / "outputs"
    for name in ("a", "b", "c"):
        (left / name).mkdir(parents=True)
    (left / "a" / "objects").symlink_to(theirs)
    (left / "b" / "objects").mkdir()
    (left / "b" / "objects" / "info").symlink_to(theirs / "info")
    # (A file of the run's folder kept then, its folder a link since.)
    start = run / "host" / "steps" / "two-1.json"
    start.write_text(json.dumps({**json.loads(start.read_text()), "loose": ["old/info/alternates"]}))
    (run / "old").symlink_to(theirs)
    w = world.back("two")
    assert (theirs / "info" / "alternates").read_bytes() == f"{run}/x\r\n".encode()
    assert not (w.run_dir / "old").exists()


# A project may have files and folders of the names Haskap uses beside its copies: they are the project's.
@pytest.mark.parametrize("wf", [ROUTES, TEAM])
def test_the_projects_own_files_named_as_haskaps_are_left_as_they_are(world, wf):
    if wf is TEAM:
        _lead(world, lambda do, n: [do(*x) for m in ("page", "api") for x in (
            ("start_work", m, "Go."), ("wait_for_work", m), ("bring_in", m))] and None)
    assert world.go(wf)["outcome"] == "completed"
    host = world.run_dir / "host"
    at = next(host.glob("routes/*/a") if wf is ROUTES else host.glob("teams/*/*/api")) / "workspace"
    theirs = {"checkpoint.json": b'{"epoch": 3}\n', "vendor/x.git/objects/info/alternates": b"/caf\xe9/objects\n",
              "tools/workspace/app.py": b"theirs\n"}
    for rel, data in theirs.items():
        (at / rel).parent.mkdir(parents=True, exist_ok=True)
        (at / rel).write_bytes(data)
    assert go_back.Back(world.run_dir, "last")._sources() == [host / "workspace", at]
    w = world.back("last")
    there = w.run_dir / at.relative_to(world.run_dir)
    assert {rel: (there / rel).read_bytes() for rel in theirs} == theirs
    # (Haskap's own repositories beside it read the new run's objects, not the old one's.)
    lists = [p.read_text() for p in (w.run_dir / "host").glob("*/*/*.git/objects/info/alternates")]
    assert lists and all(x.startswith(str(w.run_dir)) for x in lists)
    assert w.resume()["outcome"] == "completed"


def test_the_keys_for_runs_are_not_kept(world):
    secret, seen = "sk-test-0123456789abcdefXYZ", []
    run_keys.save("STRIPE_SECRET_KEY", secret, "api.stripe.com")

    def reads(n):
        seen.append((world.calls[-1]["workspace"] / ".env").read_text())
        return world.writes(n)

    world.script = dict.fromkeys(("left", "right", "third", "coder"), reads)
    try:
        assert world.go(LINE, run_keys=["STRIPE_SECRET_KEY"])["outcome"] == "completed"
        w = world.back("two")
        kept = [zlib.decompress(p.read_bytes()) for d in (world.run_dir, w.run_dir)
                for p in (d / "host" / "steps" / "files" / "objects").rglob("*") if p.is_file()]
        assert kept and not any(secret.encode() in x for x in kept)
        assert w.resume()["outcome"] == "completed"
        assert len(seen) == 5 and all(secret in x for x in seen) and not (w.workspace / ".env").exists()
    finally:
        run_keys.remove("STRIPE_SECRET_KEY")


def test_what_cannot_be_gone_back_to_says_why(world, monkeypatch):
    assert world.go(LINE)["outcome"] == "completed"
    host = world.run_dir / "host"
    for step, visit, kind in (("nothing", 0, "not_run"), ("two", 7, "not_run")):
        with pytest.raises(go_back.GoBackError) as exc:
            go_back.look(world.run_dir, step, visit)
        assert exc.value.kind == kind
    # A file of the project that is there no more: refused, and nothing half made is left.
    kept = step_starts.contents(world.run_dir)
    sha = kept.get_json(step_starts.read(world.run_dir, "three", 1)["files"])["files"]["two.txt"][3]
    kept._path(sha).unlink()
    (world.workspace / "two.txt").unlink()
    with pytest.raises(go_back.GoBackError, match="two.txt"):
        go_back.look(world.run_dir, "three")
    with pytest.raises(go_back.GoBackError):
        world.back("three")
    assert not (world.root / "host-again").exists()
    # A run made before Haskap kept steps.
    shutil.rmtree(host / "steps")
    with pytest.raises(go_back.GoBackError, match="did not keep") as exc:
        go_back.look(world.run_dir, "two")
    assert exc.value.kind == "not_kept"
    # One still working.
    from harness.host import runs

    monkeypatch.setattr(runs, "describe", lambda _d: {"state": "running"})
    with pytest.raises(go_back.GoBackError, match="still working"):
        go_back.look(world.run_dir, "two")


# A step whose working copy could not be kept (no room, say) does not stop the run, and says so.
def test_a_copy_that_could_not_be_kept_is_said(world, monkeypatch):
    from harness.host import kept_copies

    real = kept_copies.Kept.keep
    monkeypatch.setattr(kept_copies.Kept, "keep", lambda self, ws, **kw: (_ for _ in ()).throw(
        OSError(28, "No space left on device")) if (ws / "one.txt").exists() else real(self, ws, **kw))
    assert world.go(LINE)["outcome"] == "completed"
    go_back.look(world.run_dir, "one")
    with pytest.raises(go_back.GoBackError, match="No space left"):
        go_back.look(world.run_dir, "two")


# The run's change was put on a branch: the new run makes its own, and the old branch is not touched.
def test_a_run_whose_change_was_approved(tmp_path, monkeypatch):
    from harness.runtime import host_git

    w = Back(tmp_path, monkeypatch, git=True)
    w.script["claude-code"] = lambda _n: act(workspace={"app.py": FIXED})
    wf = {"format": hw.FORMAT, "name": "Change", "start": "code", "nodes": [
        {"id": "code", "type": "agent", "agent": "claude-code", "task": "Greet."},
        {"id": "check", "type": "check", "of": ["code"], "kinds": ["files"]},
        {"id": "ask", "type": "person", "question": "Ship it?", "of": ["code"]}, NO],
        "edges": [{"from": "code", "to": "check", "when": ["completed"]}, {"from": "code", "to": "no"},
                  {"from": "check", "to": "ask", "when": ["passed"]}, {"from": "check", "to": "no"},
                  {"from": "ask", "to": "end", "when": ["accept"]}, {"from": "ask", "to": "no"}]}
    settings = {"test_command": TEST_COMMAND, "fail_to_pass": [TEST_ID], "protected": ["tests/**"],
                "reviewers": [REVIEWER]}
    assert w.go(wf, **settings)["status"] == "waiting"
    done = w.resume({"decision": "approve", "note": "", "by": "owner"})
    assert done["outcome"] == "completed", (done, w.host(wf).results()["ask"])
    branch = host_git.out(w.repo, "rev-parse", "haskap/host-test").strip()
    w.script["claude-code"] = lambda _n: act(workspace={"app.py": FIXED + "\n# another way\n"})
    again = w.back("code")
    assert again.resume()["status"] == "waiting"
    assert again.resume({"decision": "approve", "note": "", "by": "owner"})["outcome"] == "completed"
    assert host_git.out(w.repo, "rev-parse", "haskap/host-test").strip() == branch
    assert "another way" in host_git.out(w.repo, "show", "haskap/host-again:app.py")


def test_routes_folders_are_named_as_the_engine_names_them(world):
    assert world.go(ROUTES)["outcome"] == "completed"
    w = world.back("a2")
    folder = w.run_dir / "host" / routes.FOLDER / "both-1"
    assert (folder / "a" / "workspace" / "a1.txt").is_file() and (folder / "b" / "workspace" / "b1.txt").is_file()
    assert json.loads((folder / "state.json").read_text())["base"]


# `harness host back` through the real CLI, with the real proxy and ledger.
def test_the_cli_goes_back(world, tmp_path, capsys):
    from harness.cli import main
    from tests.host.host_world import APP, git_repo

    world.script["left"] = lambda _n: act(workspace={"one.txt": "1\n"})
    repo, plan = git_repo(tmp_path / "repo", {"app.py": APP}), tmp_path / "plan.json"
    plan.write_text(json.dumps(LINE))
    root = ["--runs-root", str(tmp_path / "cli")]
    assert main(["host", "run", str(plan), "--repo", str(repo), "--model", MODEL, "--run-id", "host-a",
                 "--max-usd", "2", *root]) == 0
    assert main(["host", "back", "host-a", "--step", "two", "--note", "in French", "--run-id", "host-b", *root]) == 0
    got = capsys.readouterr()
    assert json.loads(got.out[got.out.rindex("\n{"):])["trail"] == ["one", "two", "three"]
    assert "host-b: host-a from step two again" in got.err and "in French" in world.calls[-2]["task"]
    settings = json.loads((tmp_path / "cli" / "host-b" / "host" / "run.json").read_text())
    assert settings["max_usd"] == 2 and settings["went_back"]["run_id"] == "host-a"
    assert main(["host", "back", "host-a", "--step", "nothing", *root]) == 2
    assert main(["host", "back", "host-a", "--step", "two", "--run-id", "host-b", *root]) == 2
    assert "already" in capsys.readouterr().err
    assert (tmp_path / "cli" / "host-b" / "host" / "status.json").is_file()       # (the refusal removed nothing)
