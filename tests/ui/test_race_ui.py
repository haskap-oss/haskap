# tests/ui/test_race_ui.py
# Purpose: Checks a step two agents try at the same time (harness.host.race) from its plan to the run's page:
#   the plan card says who the two are and what it costs, and its graph shows the one step with its two
#   attempts inside; a live run shows both at work as one step; the person's choice is the run's question,
#   with what the checks said of each; a finished one says whose work went on and why, shows what the other
#   changed and takes it instead in a new attempt; each at desktop and phone width, light and dark, and in
#   Arabic.
# Used by: pytest (scripts/run_tests.py collects it). HASKAP_TEST_SHOTS names a directory for screenshots.
#
# The finished runs are real host runs around stand-in entries (tests/ui/test_go_back_server.Page); the live
# one is a folder as the host leaves it, with a stand-in process. No model is called.

from __future__ import annotations

import json
import types
from datetime import UTC, datetime, timedelta

import pytest

from harness.entries import registry
from harness.haskap_agents import hosting, planner
from harness.host import workflow as hw
from harness.runtime import confine
from harness.ui import go_back, host_runs, plan_graph, race_view
from tests.host.host_world import FIXED, MODEL, act
from tests.host.test_host_jail import _bwrap_works
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.support.shots import shots_folder
from tests.ui.test_go_back_server import Page, plan

SHOTS = shots_folder("race2")
OTHER = "openai/gpt-6-luna"
NAMES = ["Claude Code (Claude Haiku 5.5)", "Claude Code (GPT-6 Luna)"]
AUTO = json.dumps([{"kind": "approval_mode", "step": "", "settings": {"mode": "full_auto"}}])
needs_sandbox = pytest.mark.skipif(not _bwrap_works(), reason="the sandbox the tests run in cannot start here")
browser = [pytest.mark.browser, pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
           pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
           pytest.mark.skipif(not _bwrap_works(), reason="no sandbox for the host run"),
           pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]


# Returns: plan() whose step that fixes the greeting two agents try: Claude Code, and it again on OTHER.
def raced() -> dict:
    wf = plan(checked=False)
    wf["nodes"][0]["race"] = {"model": OTHER}
    return wf


# Returns: A workflow whose one step an agent does with a team of two, and two agents try.
def led() -> dict:
    return hw.parse({"format": "haskap-host/1", "name": "t", "start": "boss", "nodes": [
        {"id": "boss", "type": "agent", "agent": "claude-code", "title": "Build the shop", "task": "Lead it.", "race": {},
         "team": [{"id": "a", "title": "Pages", "start": "pages"}, {"id": "b", "title": "Orders", "start": "api"}]},
        {"id": "pages", "type": "entry", "entry": "claude-code", "entry_point": "change", "title": "Make the pages"},
        {"id": "api", "type": "entry", "entry": "claude-code", "entry_point": "change", "title": "Take the orders"}],
        "edges": [{"from": "boss", "to": "end"}, {"from": "pages", "to": "join"},
                  {"from": "api", "to": "join"}]}).dump()


# Returns: The graph of led() in a run, once the first one's work went on.
def picked() -> dict:
    pair = race_view.planned(led()["nodes"][0], MODEL)
    done = [{**x, "id": t, "node": f"boss-{t}", "state": "completed", "won": t == "try1", "take": t == "try2",
             "line": "Its work went on" if t == "try1" else "Kept, not used"}
            for t, x in zip(hw.TRIES, pair, strict=True)]
    states = {f"{k}-{t}": "completed" for k in ("boss", "pages", "api") for t in hw.TRIES} | {"boss": "completed"}
    return plan_graph.of_workflow(led(), states, races={"boss": {
        "state": "decided", "winner": "try1", "visit": 1, "words": "", "attempts": done,
        "said": f"{pair[0]['name']}'s work went on"}}, model=MODEL)


# Has the two attempts of ``w``'s first step make changes of their own: the first fixes the greeting, the
# second leaves the project's test failing.
def _two(w: Page, monkeypatch) -> Page:
    monkeypatch.setattr(registry.get("claude-code").manifest, "name", "Claude Code")

    def works(_n) -> dict:
        c = w.mine.call
        if "README" in c["task"]:
            return act(workspace={"README.md": "greet says more\n"})
        if c["model"] == OTHER:
            return act(workspace={"app.py": "def greet():\n    return 'hi'\n", "notes.txt": "a shorter way\n"})
        return act(workspace={"app.py": FIXED})
    w.script = {"claude-code": works}
    return w


@pytest.fixture
def page(tmp_path, monkeypatch) -> Page:
    return _two(Page(tmp_path, monkeypatch), monkeypatch)


# ------------------------------------------------------------------ the server's side

# Returns: The one item of graph ``g``'s flow for step ``nid``, with what is inside it.
def _inside(g: dict, nid: str = "code") -> dict:
    [it] = [x for x in g["flow"] if x.get("lead") == "wf:" + nid]
    return it


# The plan's graph: the step's card says that two agents try it, with its two attempts inside it.
def test_the_plans_graph_shows_one_step_with_two_attempts():
    wf = hw.parse(raced()).dump()
    wf["edges"].insert(-1, {"from": "ask", "to": "code", "when": ["revise"], "max": 2})
    g = plan_graph.of_workflow(wf, model=MODEL)
    cards = {n["id"]: n for n in g["nodes"]}
    step, two = cards["wf:code"], [cards["wf:code-try1"], cards["wf:code-try2"]]
    assert (step["label"], step["who"], step["state"]) == ("Fix the greeting", "Two agents try it", "planned")
    assert [[x["card"] for x in p["flow"]] for p in _inside(g)["parts"]] == [["wf:code-try1"], ["wf:code-try2"]]
    assert [c["label"] for c in two] == ["Claude Code"] * 2 and not any("mark" in c or "won" in c for c in two), two
    assert "Haiku" in two[0]["who"] and "Luna" in two[1]["who"], two
    # It is one step of the flow, and one place to go back to.
    assert [next(iter(x.values())) for x in g["flow"]][:3] == ["wf:uses", "wf:code", "wf:docs"], g["flow"]
    assert [b["to"] for b in cards["wf:ask"]["goes_back"]] == ["wf:code"]
    # With no model known yet, the second is still told from the first.
    named = {n["id"]: n.get("who") for n in plan_graph.of_workflow(
        {**wf, "nodes": [{**n, "race": {}} if n["id"] == "code" else n for n in wf["nodes"]]})["nodes"]}
    assert named["wf:code-try1"] != named["wf:code-try2"], named


# A raced step whose agent leads a team: each attempt holds the team it leads, one inside the other.
def test_each_attempt_of_a_lead_holds_its_own_team():
    g = plan_graph.of_workflow(led(), model=MODEL)
    cards = {n["id"]: n for n in g["nodes"]}
    assert cards["wf:boss"]["who"] == "Two agents try it"
    for t, part in zip(hw.TRIES, _inside(g, "boss")["parts"], strict=True):
        [mine] = part["flow"]
        assert mine["lead"] == f"wf:boss-{t}" and "leads a team of 2" in cards[mine["lead"]]["who"], mine
        assert [p["flow"] for p in mine["parts"]] == [[{"card": f"wf:pages-{t}"}], [{"card": f"wf:api-{t}"}]], mine
    assert not {"wf:pages", "wf:api"} & set(cards), sorted(cards)
    # The same agent twice on one model (no other is connected): numbered, so one is told from the other.
    assert [cards[f"wf:boss-{t}"]["label"][-1] for t in hw.TRIES] == ["1", "2"], cards
    # Everywhere else they are called what their cards say, and one kept with its model in it is too.
    assert [x["name"] for x in race_view.planned(led()["nodes"][0], MODEL)] == ["Claude Code 1", "Claude Code 2"]
    assert [race_view.RACES.called(n, "Claude Code") for n in ("Claude Code (Claude Haiku 5.5) 2", NAMES[0], "Claude Code 1")] == [
        "Claude Code 2", NAMES[0], "Claude Code 1"]
    done = {n["id"]: n for n in picked()["nodes"]}
    assert done["wf:boss"]["who"] == f"{done['wf:boss-try1']['label']}'s work went on", done["wf:boss"]


@needs_sandbox
def test_a_finished_race_on_the_runs_page(page):
    v = page.begin(wf=raced(), extra=("--modifiers", AUTO))
    [code, docs, *_] = v["stages"]
    assert code["id"] == "code" and code["state"] == "completed" and docs["state"] == "completed", v["stages"]
    r = code["race"]
    assert (r["state"], r["winner"], r["by"]) == ("decided", "try1", "checks"), r
    assert r["words"].startswith(f"{NAMES[0]}'s work goes on. {NAMES[0]}'s work passed Haskap's checks"), r["words"]
    first, second = r["attempts"]
    assert [a["name"] for a in r["attempts"]] == NAMES
    assert first["won"] and first["line"] == "Its work went on" and not first["take"]
    assert not second["won"] and second["line"] == "Kept, not used" and second["take"] and second["patch"]
    assert "The project's tests" in [c["name"] for c in second["checks"] if c["status"] == "failed"]
    # Its attempts are not steps, and what happened is said in order, once.
    assert {s["id"] for s in v["stages"]} == {"code", "docs", "ask"}, v["stages"]
    said = [e["text"] for e in host_runs.events_of(page.runs / "host-one")]
    assert sum("work goes on" in x for x in said) == 1 and any("started its attempt" in x for x in said), said
    assert v["back"]["steps"] == {"code": [1], "docs": [1]}, v["back"]
    code_, g = host_runs.run_graph(page.state, "host-one")
    assert code_ == 200
    cards = {n["id"]: n for n in g["nodes"]}
    assert cards["wf:code-try1"]["won"] and cards["wf:code-try2"]["won"] is False
    assert cards["wf:code-try2"]["attempt"]["take"] and not cards["wf:code-try1"]["attempt"]["take"]
    assert [cards[f"wf:code-{t}"]["mark"] for t in hw.TRIES] == ["Its work went on", "Kept, not used"]
    step = cards["wf:code"]
    assert step["who"] == f"{NAMES[0]}'s work went on" and step["state"] == "completed" and step["back"] == "code", step
    assert step["race"]["words"] == r["words"] and step["elapsed_s"] is not None and "details" not in step, step
    assert "back" not in cards["wf:code-try1"] and cards["wf:code-try1"]["details"]["model"]["ref"] == MODEL
    # What each changed, and the run's own change the winner's.
    status, got = host_runs.change(page.state, "host-one", "code", "try2")
    assert status == 200 and [f["path"] for f in got["files"]] == ["app.py", "notes.txt"], got
    assert "notes.txt" not in json.dumps(host_runs.change(page.state, "host-one")[1])
    assert host_runs.change(page.state, "host-one", "code", "try9")[0] == 404
    assert host_runs.change(page.state, "host-one", "../code", "try2")[0] == 404


# Haskap in the chat is told of one step, with what both spent, and whose work went on.
@needs_sandbox
def test_haskap_in_the_chat_knows_who_won(page):
    from harness.haskap_agents import ledger

    page.begin(wf=raced(), extra=("--modifiers", AUTO))
    ev = ledger.run_event(page.runs / "host-one")
    assert [(s["node"], s["state"]) for s in ev["steps"]] == [("code", "completed"), ("docs", "completed")], ev
    [did] = ev["drove"]
    assert did["at"] == "code" and f"{NAMES[0]}'s work goes on" in did["did"], did


@needs_sandbox
def test_the_other_is_taken_instead(page):
    page.begin(wf=raced(), extra=("--modifiers", AUTO))
    status, out = go_back.look(page.state, "host-one", "code", 1, "try2")
    assert status == 200 and out["take"] == {"name": NAMES[1], "other": NAMES[0]}, out
    assert out["again"] == ["Write what changed in the README"] and out["kept"] == ["Fix the greeting"], out
    tried = len(page.calls)
    new = page.back("host-one", "code", take="try2", request_id="press-1")
    assert "'hi'" in page.app(new) and "'hi'" not in page.app("host-one")
    assert ["README" in c["task"] for c in page.calls[tried:]] == [True]        # (nobody tried it again)
    v = page.view(new)
    r = v["stages"][0]["race"]
    assert (r["winner"], r["by"]) == ("try2", "person") and r["words"].startswith(f"You took {NAMES[1]}'s work.")
    assert v["back"]["from"]["take"] == NAMES[1]
    assert page.view("host-one")["back"]["attempts"][0]["take"] == NAMES[1]
    # What went on is not offered again; the one taken first is.
    assert go_back.look(page.state, new, "code", 1, "try2")[0] == 409
    assert go_back.look(page.state, new, "code", 1, "try1")[0] == 200


# Writes run folder root/rid of raced() under way: both attempts at work, or with ``ended`` both done and the
#   person asked whose goes on. Returns: its folder.
def _live(root, rid: str, ended: bool = False):
    from harness.entries import ask_person
    from harness.host import race
    from harness.host import refusals as rf

    d = root / rid
    (d / "host").mkdir(parents=True)
    t0 = datetime.now(UTC) - timedelta(seconds=240)

    def at(s: float) -> str:
        return (t0 + timedelta(seconds=s)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")

    wf = raced()
    wf["nodes"][0].update(title="Fix the login", task="Fix the login: an expired session signs people out.")
    wf["nodes"][1].update(label="Write what changed in the README")
    (d / "host" / "workflow.json").write_text(json.dumps(hw.parse(wf).dump()), encoding="utf-8")
    (d / "host" / "run.json").write_text(json.dumps(
        {"run_id": rid, "model": MODEL, "max_usd": 5, "started": at(0)}), encoding="utf-8")
    (d / "host" / "status.json").write_text(json.dumps({"status": "running"}), encoding="utf-8")
    rows = [{"ts": at(0), "event": "host_started", "resumed": False}]
    for k, (t, name, model) in enumerate(zip(hw.TRIES, NAMES, (MODEL, OTHER), strict=True)):
        rows += [{"ts": at(1 + k), "event": "host_route", "node": "code", "visit": 1, "route": t, "title": name,
                  "status": "started", "race": True},
                 {"ts": at(3 + k), "event": "adapter_started", "entry_id": "claude-code", "entry_point": "change",
                  "model": model, "connection": "api_key", "state": f"code-{t}", "grant_id": t}]
        if ended:
            rows += [{"ts": at(100 + k), "event": "adapter_finished", "entry_id": "claude-code",
                      "entry_point": "change", "state": f"code-{t}", "status": "completed", "detail": "done",
                      "outputs": []},
                     {"ts": at(101 + k), "event": "host_route", "node": "code", "visit": 1, "route": t,
                      "title": name, "status": "completed", "race": True}]
    rows.sort(key=lambda r: r["ts"])
    (d / "audit.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    if not ended:
        return d
    tests = {"check": "tests", "status": "passed", "detail": "pytest: 34 passed"}
    held = {t: {"id": t, "node": f"code-{t}", "name": name, "agent": "Claude Code", "entry": "claude-code",
                "model": model, "status": "completed", "detail": "", "files": files, "commit": "c",
                "checks": [tests, {"check": "secrets", "status": "passed", "detail": "none"}], "passed": True}
            for t, name, model, files in zip(hw.TRIES, NAMES, (MODEL, OTHER), (
                ["auth/session.py", "tests/test_session.py"], ["auth/session.py"]), strict=True)}
    folder = d / "host" / race.FOLDER / "code-1"
    folder.mkdir(parents=True)
    (folder / "state.json").write_text(json.dumps({"attempts": held}), encoding="utf-8")
    for t in hw.TRIES:
        (folder / f"{t}.patch").write_text(
            "diff --git a/auth/session.py b/auth/session.py\n--- a/auth/session.py\n+++ b/auth/session.py\n"
            "@@ -1,2 +1,2 @@\n def valid(s):\n-    return s.expires > now()\n+    return s.expires >= now()\n",
            encoding="utf-8")
    say = [rf.saying("Two agents tried “{step}”. Whose work goes on?", step="Fix the login"),
           rf.saying("Haskap would take {name}'s work.", name=NAMES[0]),
           rf.saying("{model} compared both without knowing who made which. {why}", model="GPT-6.1 Sol",
                     why=f"{NAMES[0]} also renews a session that is about to end, and tests it.")]
    picks = [[rf.saying("Take {name}'s work", name=held[t]["name"]), race.checks_said(held[t])] for t in hw.TRIES]
    ask_person.ask(d, "\n".join(map(rf.english, say)), [
        {"label": rf.english(a), "detail": rf.english(b)} for a, b in picks], False, step="code", max_s=0,
        say={"question": say, "choices": picks})
    return d


# Live: one step at work with two attempts; both done, the person is asked, and the step waits.
def test_a_live_race_is_one_step(tmp_path):
    from tests.ui.test_run_questions_ui import _running

    state = types.SimpleNamespace(host_runs_root=tmp_path)
    for rid, ended, stands, each in (("host-20261121-100000-aaaaaa", False, "working", "working"),
                                     ("host-20261121-100000-bbbbbb", True, "asking", "completed")):
        d = _live(tmp_path, rid, ended)
        wf = json.loads((d / "host" / "workflow.json").read_text())
        driver = _running(d)
        try:
            stages = host_runs.stages_of(d, wf, "running")
            assert [s["id"] for s in stages if s["id"].startswith("code")] == ["code"]
            # (Waiting for the person's pick, not working; and the step after it has not begun.)
            assert stages[0]["race"]["state"] == stands, stages[0]
            assert [s["state"] for s in stages[:2]] == ["waiting" if ended else "running", "planned"], stages
            assert [a["state"] for a in stages[0]["race"]["attempts"]] == [each] * 2, stages[0]["race"]
            code, g = host_runs.run_graph(state, rid)
            assert code == 200, g
            cards = {n["id"]: n for n in g["nodes"]}
            assert cards["wf:code"]["state"] == ("waiting" if ended else "working"), cards["wf:code"]
            assert cards["wf:code"]["who"] == ("You pick whose work goes on" if ended else "Two agents are trying it")
            assert [cards[f"wf:code-{t}"].get("mark") for t in hw.TRIES] == ["Passed the checks" if ended else None] * 2
        finally:
            driver.kill()
            driver.wait()


# An attempt whose own agent asks something says so; the other still works.
def test_an_attempt_that_asks_says_it_waits(tmp_path):
    from harness.entries import ask_person

    d = _live(tmp_path, "host-20261121-100000-cccccc")
    ask_person.ask(d, "Which session?", ["The web one"], entry_id="claude-code", step="code-try2")
    wf = json.loads((d / "host" / "workflow.json").read_text())
    rows = [json.loads(x) for x in (d / "audit.jsonl").read_text().splitlines()]
    a, b = race_view.of_run(d, wf, rows, True, MODEL)["code"]["attempts"]
    assert (a["state"], b["state"], b["line"]) == ("working", "waiting", "Waiting for you")


# ------------------------------------------------------------------ in Chrome

# Looks at the page for what is wider than it, light and dark, at both widths, with a screenshot of each.
def _looks(page, name: str, see: str = "") -> None:
    for theme in ("light", "dark"):
        page.js(f"document.documentElement.setAttribute('data-theme', '{theme}'); return 1")
        for w, h in ((1280, 900), (390, 844)):
            page.size(w, h)
            page.js("await new Promise(r => setTimeout(r, 450)); " + (
                f"const x = document.querySelector('{see}'); if (x) x.scrollIntoView({{block: 'center'}});"
                " await new Promise(r => setTimeout(r, 250)); " if see else "") + "return 1")
            over = page.js("return document.documentElement.scrollWidth - innerWidth")
            assert over <= 1, (name, theme, w, over)
            if SHOTS.name:
                page.screenshot(SHOTS / f"{name}-{theme}-{w}.png", w)
    page.size(1280, 900)
    page.js("document.documentElement.setAttribute('data-theme', 'light'); return 1")


# Looks at workflows as ``how``, "graph" or "text", in every place on the page.
def _view(page, how: str) -> None:
    page.js(f"wfChoose('{how}'); await new Promise(r => setTimeout(r, 500)); return 1")


# Opens run ``rid``'s page with its Workflow panel as text, and waits for ``want`` in it.
def _open(page, rid: str, want: str) -> None:
    page.js(f"""location.hash = '#entryrun/{rid}';
        await until(() => document.querySelector('[data-part=ws-open][data-state]'), 30000);
        if (!document.querySelector('[data-part=ws-side] [data-part=run-status]')) document.querySelector('[data-part=ws-open]').click();
        wfChoose('text');
        await until(() => document.querySelector('{want}'), 20000); return 1""", timeout=70)


# Shows the run's graph with its race. Returns: the two attempts' cards ([classes, words]).
def _graph(page) -> list:
    page.js("""wfChoose('graph');
        await until(() => document.querySelectorAll('[data-part=entry-run-graph] .g-node[data-node^="wf:code-try"]').length === 2, 20000);
        await new Promise(r => setTimeout(r, 600)); return 1""", timeout=40)
    return page.js("""return [...document.querySelectorAll('[data-part=entry-run-graph] .g-node[data-node^="wf:code-try"]')]
        .sort((a, b) => a.dataset.node < b.dataset.node ? -1 : 1).map(n => [n.getAttribute('class'), n.textContent])""")


class TestInChrome:
    pytestmark = browser

    # The plan card says who tries the step and what it costs; its graph has both, inside the step.
    def test_the_plan_card(self, journey, tmp_path, monkeypatch):
        from harness.entries import install
        from tests.haskap_agents.test_haskap_agents import CLAUDE as REF
        from tests.haskap_agents.test_haskap_agents import TASK, opener
        from tests.support import signin
        from tests.support.browser import Page as Chrome

        second = "chatgpt/gpt-6.1-sol"
        monkeypatch.setattr(install, "installed", lambda entry: tmp_path)
        monkeypatch.setattr(hosting, "connected_refs", lambda prefer="", paid=False: [REF, second])
        monkeypatch.setattr(planner, "_offered", lambda: [REF, second])
        monkeypatch.setattr(host_runs, "connections_for", lambda m: [
            {"ref": REF, "route": "claude-code", "route_name": "Claude", "model": "claude-haiku-5-5",
             "connection": "claude_sub", "connection_name": "Claude plan", "works": True, "why": ""}])
        task = {**TASK, "alternatives": [], "plan": [
            {"entry": "superpowers", "entry_point": "plan-and-build", "title": "Fix the login",
             "does": "find why an expired session signs people out, and fix it", "race": {"model": second}},
            {"entry": "gitleaks", "entry_point": "scan", "title": "Look for secrets",
             "does": "check the change for secrets", "uses": [1], "check": {"fail_at": "error"}}]}
        op, made = opener([[("call", "propose_task", task), ("text",
                            "Two agents will try the login fix at the same time, which costs about twice as much for that step.")]])
        v = planner.first_turn(planner.create("Have two agents try the login fix", REF), op)
        assert not made[0].results[0]["isError"], made[0].results
        page = Chrome(tmp_path / "chrome", width=1280, height=900)
        try:
            signin.open_signed_in(page, journey, f"/#planner/{v['id']}")
            page.js("await until(() => document.querySelectorAll('#plan-card .g-node[data-node*=\"-try\"]').length === 2, 60000);"
                    " await new Promise(r => setTimeout(r, 400)); return 1", timeout=90)
            got = page.js("""const c = document.getElementById('plan-card');
                return {lines: [...c.querySelectorAll('[data-part=plan-step-race]')].map(x => x.innerText),
                  at: [...c.querySelectorAll('[data-part=plan-needs] > li')].map(l => l.innerText),
                  steps: c.querySelector('[data-part=graph-steps]').textContent,
                  cards: [...c.querySelectorAll('.g-node[data-node*="-try"]')].map(x => x.textContent)}""")
            # (Under the graph, as what is to be known before it starts; and in the step's own card.)
            assert len(got["at"]) == 1 and got["at"][0].startswith("Fix the login"), got
            assert "Two agents try it" in got["steps"], got
            [line] = got["lines"]
            assert "Superpowers (" in line and "about twice as much" in line and "Sol" in line, line
            assert "Sol" in got["cards"][1], got
            _looks(page, "plan-graph", "#plan-card [data-part=plan-workflow]")
            _view(page, "text")
            at = page.js("""return [...document.querySelectorAll('#plan-card ol.plan-steps > li')].map(
                l => !!l.querySelector('[data-part=plan-step-race]'))""")
            assert at == [True, False], at
            _looks(page, "plan-text", "#plan-card [data-part=plan-step-race]")
            assert not page.errors, page.errors
        finally:
            page.close()

    # A step whose agent leads a team: each attempt's box is inside the step's, with its team in it.
    def test_a_team_for_each_attempt(self, journey, tmp_path):
        from tests.support import signin
        from tests.support.browser import Page as Chrome

        page = Chrome(tmp_path / "chrome", width=1280, height=900)
        try:
            signin.open_signed_in(page, journey)
            page.js("await until(() => window.HaskapGraph && window.HaskapGraph.mountGraph, 30000); return 1", timeout=40)
            for name, g in (("teams-plan", plan_graph.of_workflow(led(), model=MODEL)), ("teams-picked", picked())):
                page.js(f"""const b = document.createElement('div'); b.id = 'rc-box'; document.body.append(b);
                    b.style.cssText = 'position:fixed;inset:0;z-index:9999;background:var(--bg);display:flex;flex-direction:column';
                    window.HaskapGraph.mountGraph(b, {json.dumps(g)}, {{key: 'rc', preview: true, poll: false}}); return 1""")
                # (A team is one pile until it is opened.)
                page.js("""for (let p; (p = document.querySelector('#rc-box .g-node:has(.g-pile)'));) {
                    document.querySelector('#rc-box .g-open[data-open="' + p.dataset.node + '"]').dispatchEvent(new MouseEvent('click', {bubbles: true}));
                    await until(() => document.getAnimations().every(a => a.playState !== 'running' || a.effect.getTiming().iterations === Infinity)); }
                    return 1""")
                _looks(page, name)
                boxes = page.js("return [...document.querySelectorAll('#rc-box .g-inside')].map(x => x.dataset.lead)")
                assert sorted(boxes) == ["wf:boss", "wf:boss-try1", "wf:boss-try2"], boxes
                page.js("window.HaskapGraph.unmount('rc'); document.getElementById('rc-box').remove(); return 1")
            assert not page.errors, page.errors
        finally:
            page.close()

    # Both at work: one step, two attempts, in the list and in the graph.
    def test_a_live_race(self, journey, tmp_path):
        from tests.ui.test_entry_run_ui import _page
        from tests.ui.test_run_questions_ui import _running

        state = journey["state"]
        state.host_runs_root = tmp_path / "host-runs"
        d = _live(state.host_runs_root, "host-20261121-100000-dddddd")
        driver = _running(d)
        page = _page(journey, tmp_path)
        try:
            _open(page, d.name, "[data-part=run-race]")
            got = page.js("""return {steps: [...document.querySelectorAll('[data-part=run-step]')].map(l => l.dataset.node),
                tries: [...document.querySelectorAll('[data-part=run-attempt]')].map(l => l.innerText),
                step: document.querySelector('[data-part=run-step][data-node=code]').innerText}""")
            assert got["steps"].count("code") == 1 and not any("try" in s for s in got["steps"]), got
            assert [NAMES[k] in x and "Working" in x for k, x in enumerate(got["tries"])] == [True, True], got
            assert got["step"].count("Two agents") == 1, got
            _looks(page, "live-text", "[data-part=run-race]")
            cards = _graph(page)
            assert not any("g-won" in c or "g-kept" in c for c, _ in cards), cards
            _looks(page, "live-graph")
            assert not page.errors, page.errors
        finally:
            page.close()
            driver.kill()
            driver.wait()

    # The person picks: the run's question, with both and what the checks said; each one's change can be seen.
    def test_the_persons_choice(self, journey, tmp_path):
        from harness.entries import ask_person
        from tests.ui.test_entry_run_ui import _page
        from tests.ui.test_run_questions_ui import _running

        state = journey["state"]
        state.host_runs_root = tmp_path / "host-runs"
        d = _live(state.host_runs_root, "host-20261121-100000-eeeeee", ended=True)
        driver = _running(d)
        page = _page(journey, tmp_path)
        try:
            _open(page, d.name, "[data-part=run-race][data-state=asking]")
            page.js("await until(() => document.getElementById('np-survey'), 20000); return 1", timeout=30)
            asked = page.js("return document.getElementById('np-survey').innerText")
            assert "Two agents tried “Fix the login”. Whose work goes on?" in asked, asked
            assert all(f"Take {n}'s work" in asked for n in NAMES) and "Passed Haskap's checks" in asked, asked
            assert page.js("return document.querySelector('[data-part=run-step][data-node=code]').dataset.state") == "waiting"
            _looks(page, "choice")
            assert ["Passed the checks" in words for _, words in _graph(page)] == [True, True]
            _looks(page, "choice-graph")
            _view(page, "text")
            page.js("document.querySelector('[data-part=run-attempt][data-attempt=try2] [data-part=run-attempt-changes]').click();"
                    " await until(() => /auth\\/session.py/.test((document.querySelector('.er-diff-pop') || {}).innerText || ''), 15000); return 1", timeout=30)
            _looks(page, "choice-change")
            page.js("document.querySelector('.er-diff-pop').dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true}));"
                    " await until(() => !document.querySelector('.er-diff-pop'), 5000); return 1")
            [q] = ask_person.pending(d)
            page.js("document.querySelector('#np-survey .np-survey-opt[data-n=\"2\"]').click();"
                    " await until(() => !document.getElementById('np-survey'), 20000); return 1", timeout=30)
            assert ask_person.take(d, q["id"])["choice"] == 1
            assert not page.errors, page.errors
        finally:
            page.close()
            driver.kill()
            driver.wait()

    # A finished race says who won and why; the other's work is taken instead in a new attempt.
    @pytest.mark.parametrize("lang", ["en", "ar"])
    def test_a_finished_race(self, journey, tmp_path, monkeypatch, lang):
        from harness.runtime import language
        from tests.ui.test_entry_run_ui import _page

        page = _page(journey, tmp_path)
        w = _two(Page(tmp_path / "w", monkeypatch, state=journey["state"]), monkeypatch)
        w.begin(wf=raced(), extra=("--modifiers", AUTO))
        if lang != "en":
            monkeypatch.setattr(language, "current", lambda: lang)
            page.js("location.reload(); return 1")
            page.js("await until(() => document.documentElement.lang === 'ar' && typeof T === 'function', 30000); return 1", timeout=40)
        suffix = "" if lang == "en" else "-" + lang
        try:
            _open(page, "host-one", "[data-part=run-race][data-state=decided]")
            got = page.js("""const li = [...document.querySelectorAll('[data-part=run-attempt]')];
                return {won: li.map(x => x.dataset.won || ''), kept: li.map(x => x.dataset.kept || ''), words: li.map(x => x.innerText),
                  why: document.querySelector('[data-part=run-race-why]').innerText,
                  take: li.map(x => !!x.querySelector('[data-part=run-attempt-take]'))}""")
            assert (got["won"], got["kept"], got["take"]) == (["true", ""], ["", "true"], [False, True]), got
            if lang == "en":
                assert "passed Haskap's checks" in got["why"] and "Kept, not used" in got["words"][1], got
            _looks(page, "finished-text" + suffix, "[data-part=run-race]")
            cards = _graph(page)
            assert ["g-won" in c for c, _ in cards] == [True, False] and "g-kept" in cards[1][0], cards
            _looks(page, "finished-graph" + suffix)
            page.js("""document.querySelector('[data-part=entry-run-graph] .g-node[data-node="wf:code-try2"]').dispatchEvent(new MouseEvent('click', {bubbles: true}));
                await until(() => document.querySelector('[data-part=graph-attempt-checks]'), 10000); return 1""", timeout=20)
            acts = page.js("return [...document.querySelectorAll('[data-part=graph-step-actions] button')].map(b => b.dataset.part)")
            assert {"graph-step-take", "graph-step-changes"} <= set(acts), acts
            _looks(page, "finished-details" + suffix)
            page.js("""document.querySelector('[data-part=graph-step-take]').click();
                await until(() => { const s = document.querySelector('#go-back [data-part=go-back-start]'); return s && !s.disabled; }, 20000); return 1""", timeout=30)
            if lang == "en":
                text = page.js("return document.getElementById('go-back').innerText")
                assert f"Take {NAMES[1]}’s work instead" in text and "Neither tries it again" in text, text
            _looks(page, "take" + suffix)
            page.js("document.querySelector('[data-part=go-back-start]').click();"
                    " await until(() => /^#entryrun\\/host-/.test(location.hash) && !/host-one/.test(location.hash), 60000); return 1", timeout=80)
            new = page.js("return location.hash.split('/')[1]")
            _open(page, new, "[data-part=run-race][data-state=decided]")
            assert page.js("return [...document.querySelectorAll('[data-part=run-attempt]')].map(x => x.dataset.won || '')") == ["", "true"]
            assert "'hi'" in w.app(new)
            _looks(page, "taken" + suffix, "[data-part=run-race]")
            assert not page.errors, page.errors
        finally:
            page.close()
