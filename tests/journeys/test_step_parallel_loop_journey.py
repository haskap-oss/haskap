# tests/journeys/test_step_parallel_loop_journey.py
# Purpose: A custom workflow made agent by agent, built, planned and started in Chrome: two steps
#   run at once and join, the step after the join takes both outputs and repeats within its
#   bound, a review checks it; project context reaches every step that may have it (each
#   repeated visit included) and none when it is off.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Real: the UI server and the page in headless Chrome (Agent profiles, My workflows and the
# workflow's graph, Use in a new task, a new
# conversation started in a project, the Task Planner's turn in its sandboxed child, Plan
# details and Start), the sandboxed `harness run` child with the loop engine the steps compile
# to, its git hand-offs, the egress proxy, Haskap's final checks, the project context index of
# the earlier conversation and every record read here. Stand-ins: the providers
# (tests/support/journey_world.py); every model answer below is a scripted stand-in chosen by
# what the request carries (its finish schema and its YOUR ASSIGNMENT words), never a model's
# reasoning. The earlier conversation of the project, its accepted task and its run are
# synthetic records written with the product's own writers (tests/support/project_world.py).
# HASKAP_TEST_SHOTS names a directory for screenshots (step-journeys/j5-*-standin.png).

from __future__ import annotations

import json
import re
import threading
import time
from pathlib import Path

import pytest

from harness.context.brief import CONTEXT_HEAD
from harness.runtime import confine, sandbox
from tests.support import signin
from tests.support.browser import CHROME
from tests.support.journey_world import Seen, Step, _is_nudge, say
from tests.support.loop_journeys import done_building, finish_props
from tests.support.shots import shots_folder

CAN, WHY = sandbox.available()
SHOTS = shots_folder("step-journeys")
SONNET = {"route": "anthropic", "model": "anthropic/claude-sonnet-5"}
TERRA = {"route": "openai", "model": "openai/gpt-5.6-terra"}
# The Task Planner streams its answer: on the Kimi Platform stand-in, which streams.
KIMI = {"route": "kimi", "model": "kimi/kimi-k3"}
pytestmark = [pytest.mark.slow, pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]

# The earlier conversation of the project: its accepted task holds RULE, and a run started
# from it (so the rule is the person's confirmed requirement).
EARLIER = "spec-page-size"
EARLIER_RUN = "run-page-size-1"
EARLIER_TITLE = "Refuse a page size below one in total_pages."
RULE = "total_pages raises ValueError when per_page is below 1."
# Each step's assignment opens with its words (how the stand-ins tell the steps apart).
EDGE = "List the edge cases total_pages must handle."
CALLERS = "Read how the callers use total_pages."
FIX = "Fix total_pages from both notes, with a test for each case."
CHECK = "Check the fix against both notes."
EDGE_NOTE = "Edge cases: an empty list has 0 pages; 3 items at 2 a page make 2 pages."
CALLER_NOTE = "Callers: the page bar calls total_pages(items, 10) and draws every page."
# What the fixing step changes on each visit (a new commit each time).
VISITS = [
    ("printf 'def total_pages(items, per_page):\\n    return -(-len(items) // per_page)\\n'"
     " > src/paginate.py && printf '\\nfrom src.paginate import total_pages\\n\\n\\n"
     "def test_a_partial_last_page_counts():\\n    assert total_pages([1, 2, 3], 2) == 2\\n'"
     " >> test_paginate.py"),
    ("printf '\\n\\ndef test_an_empty_list_has_no_pages():\\n    assert total_pages([], 2) == 0\\n'"
     " >> test_paginate.py"),
    ("printf '\\n\\ndef test_ten_a_page():\\n    assert total_pages(list(range(25)), 10) == 3\\n'"
     " >> test_paginate.py"),
]
# How long a step of the parallel pair waits for the other's request (it answers anyway after:
# a run that runs them one after the other fails the journey, never hangs it).
HOLD = 90.0


# Takes a desktop and a phone screenshot named j5-`name` when HASKAP_TEST_SHOTS is set; with
# `target`, that element is scrolled to the top first.
def _shot(page, name: str, target: str = "") -> None:
    if not SHOTS.name:
        return
    for w, h, tag in ((1440, 900, "desktop"), (390, 844, "phone")):
        page.size(w, h)
        page.js("await new Promise(r => setTimeout(r, 400));"
                + (f" const e = document.querySelector({json.dumps(target)});"
                   " if (e) e.scrollIntoView({block: 'start'});" if target else "")
                + " await new Promise(r => setTimeout(r, 300)); return 1")
        page.shot(SHOTS / f"j5-{name}-{tag}-standin.png")
    page.size(1440, 900)


# The text of the YOUR ASSIGNMENT section of the request's latest brief ("" for none).
def _assignment(s: Seen) -> str:
    briefs = [u for u in s.user if "YOUR ASSIGNMENT" in u]
    if not briefs:
        return ""
    return briefs[-1].split("YOUR ASSIGNMENT", 1)[1].lstrip("\n")


# The latest brief a request carries (the last user turn holding YOUR ASSIGNMENT; "" for none).
def _brief(s: Seen) -> str:
    return next((u for u in reversed(s.user) if "YOUR ASSIGNMENT" in u), "")


# Whether the request's last message answers a tool call (Anthropic tool_result or OpenAI
# function_call_output): the agent is in the middle of its turn, not at a new brief.
def _after_tool(s: Seen) -> bool:
    msgs = (s.body or {}).get("messages")
    if msgs:
        c = msgs[-1].get("content") if isinstance(msgs[-1], dict) else None
        return isinstance(c, list) and any(isinstance(b, dict) and b.get("type") == "tool_result"
                                           for b in c)
    items = (s.body or {}).get("input") or []
    return bool(items) and isinstance(items[-1], dict) \
        and items[-1].get("type") == "function_call_output"


# The fields of the request's finish tool.
def _props(s: Seen) -> set[str]:
    return finish_props(s)


# The stand-in models of the journey, asked before the world's own script (Scripted.custom):
# the Task Planner (it cites RULE from its PROJECT CONTEXT and plans the person's workflow),
# and the four steps by their assignment words: s1 and s2 each hold their first answer until
# the other's request has come (a barrier with a timeout), s3 changes a file on every visit and
# says its work is finished on visit `done_on` (never when None), s4 accepts.
# State: `arrived`/`answered` (step -> times), `met` (step -> whether the other came while it
# waited), `visits` (the briefs of s3's build sessions), `described` (of its StepOut calls), `planner` (the Task Planner's request texts), `wid`.
class Steps:
    # Starts with no request seen.
    def __init__(self, done_on: int | None):
        self.done_on = done_on
        self.wid = ""
        self.lock = threading.Lock()
        self.pair = threading.Barrier(2, timeout=HOLD)
        self.arrived: dict[str, list[float]] = {k: [] for k in ("s1", "s2", "s3", "s4")}
        self.answered: dict[str, list[float]] = {k: [] for k in ("s1", "s2", "s3", "s4")}
        self.met: dict[str, bool] = {}
        self.visits: list[str] = []
        self.described: list[str] = []
        self.texts: dict[str, list[str]] = {k: [] for k in ("s1", "s2", "s3", "s4")}
        self.planner: list[str] = []
        self.finished = 0

    # The step a request is for ("" for any other request).
    def step_of(self, s: Seen) -> str:
        props, said = _props(s), _assignment(s)
        if {"verdict", "change_requests"} <= props and CHECK in said:
            return "s4"
        if {"report", "artifacts", "done"} <= props or "implemented" in props:
            for sid, words in (("s3", FIX), ("s1", EDGE), ("s2", CALLERS)):
                if words in said:
                    return sid
        return ""

    # Answers one request, or None for requests the world's script answers.
    def __call__(self, s: Seen) -> Step | None:
        if s.role is not None and s.role.value == "spec":
            # Its first answer is prose (the world's script), as a tool-less turn's is.
            return self.plan(s) if _is_nudge(s) else None
        sid = self.step_of(s)
        if not sid:
            return None
        with self.lock:
            self.arrived[sid].append(time.time())
            self.texts[sid].append(s.text)
        step = getattr(self, sid)(s)
        with self.lock:
            self.answered[sid].append(time.time())
        return step

    # The Task Planner, asked again for its answer: ready, the person's workflow in setup.stack, RULE's item cited
    # for every role when its PROJECT CONTEXT holds it.
    def plan(self, s: Seen) -> Step:
        from tests.support import project_world as pw
        from tests.support.planner_world import SETUP, TICKET

        self.planner.append(s.text)
        refs = pw.refs_in(s.text)
        cite = [r for r, line in refs.items() if RULE in line]
        return say("finish", message="done", ready=True, reply="The task is ready.",
                   ticket=dict(TICKET), setup={**SETUP, "stack": [self.wid]}, notes="",
                   refusal="", context_used=[{"ref": r, "roles": ["all"], "why": "the rule holds"}
                                             for r in cite[:1]])

    # Waits for the other step of the pair (once per step); records whether it came.
    def _meet(self, sid: str) -> None:
        if sid in self.met:
            return
        try:
            self.pair.wait()
            self.met[sid] = True
        except threading.BrokenBarrierError:
            self.met[sid] = False

    # s1: its edge-case note, once s2's request has come.
    def s1(self, s: Seen) -> Step:
        self._meet("s1")
        return say("finish", message="done", report="Listed the edge cases.",
                   artifacts=[{"kind": "document", "path": "", "text": EDGE_NOTE, "data": ""}],
                   done=True, needs_input=None)

    # s2: its note on the callers, once s1's request has come.
    def s2(self, s: Seen) -> Step:
        self._meet("s2")
        return say("finish", message="done", report="Read the callers.",
                   artifacts=[{"kind": "document", "path": "", "text": CALLER_NOTE, "data": ""}],
                   done=True, needs_input=None)

    # s3, a work step that changes files: its build session changes a file (VISITS, one per
    # visit) and reports the build; the call after it, on its commit, answers StepOut, done on
    # visit done_on.
    def s3(self, s: Seen) -> Step:
        if "implemented" in _props(s):
            if not _after_tool(s):
                with self.lock:
                    self.visits.append(_brief(s))
                    n = len(self.visits)
                return say("terminal", command=VISITS[min(n, len(VISITS)) - 1])
            return done_building("total_pages rounds up; a test for each case so far")
        with self.lock:
            self.finished += 1
            n = self.finished
            self.described.append(_brief(s))
        done = self.done_on is not None and n >= self.done_on
        return say("finish", message="done",
                   report=f"Visit {n}: total_pages rounds up; tests for the cases so far.",
                   artifacts=[], done=done, needs_input=None)

    # s4: accepts the fix, naming what it read.
    def s4(self, s: Seen) -> Step:
        return say("finish", message="done", verdict="accept", change_requests=[],
                   findings=[{"severity": "minor", "claim": "total_pages rounds up and each case "
                              "of both notes has a test.", "evidence": ["src/paginate.py",
                                                                        "test_paginate.py"]}])


# The journey's world: JourneyWorld with the API stand-ins connected, the Task Planner on the
# Kimi Platform, and the project "Pagination" holding the earlier conversation (its accepted task
# with RULE and the run started from it).
# Returns: (world, project id).
def _world(root: Path, script: Steps):
    from harness.decide import conversations as conv
    from tests.support import project_world as pw
    from tests.support.journey_world import JourneyWorld, Scripted

    scripted = Scripted()
    scripted.custom.append(script)
    w = JourneyWorld(root, script=scripted, kimi=True)
    try:
        w.connect("anthropic", "openai", "kimi")
        w.save_profiles({"spec": (KIMI, [])})
        tickets, runs = Path(w.state.tickets_root), Path(w.state.runs_root)
        pid = pw.project(tickets, "Pagination")
        tk = pw.conversation(tickets, EARLIER, EARLIER_TITLE,
                             pid=pid, replies=["Ticket ready."],
                             ticket=pw.task(7, "Refuse a page size below one in total_pages.",
                                            (RULE,), files=("src/paginate.py",)))
        pw.run(runs, EARLIER_RUN, EARLIER, tk, objective="Refuse a page size below one")
        assert conv.get(tickets, EARLIER)["project_id"] == pid
        return w, pid
    except BaseException:
        w.close()
        raise


# On Agent profiles: a new agent from `template` named `name`, its purpose and instructions,
# `model` as its primary, and its Project context switch set to `context`; saved.
# Returns: the new agent's id.
def _agent(page, template: str, name: str, instructions: str, model: dict, context: bool) -> str:
    from tests.journeys.test_custom_journeys import make_agent

    cid = make_agent(page, template, name, instructions.split(".")[0] + ".", instructions, model)
    sw = f"#agent-{cid}-cap-project_context"
    on = page.js(f"return (await until(() => document.querySelector({json.dumps(sw)}), 30000))"
                 ".getAttribute('aria-checked') === 'true'")
    if on != context:
        page.click(sw)
        page.js(f"await until(() => document.querySelector({json.dumps(sw)}).getAttribute('aria-checked')"
                f" === {json.dumps(str(context).lower())}, 30000); return 1")
        page.click(f"#aprof-save-{cid}")
        page.js(f"await until(() => document.getElementById('aprof-status-{cid}').textContent === 'Saved.',"
                " 30000); return 1")
    return cid


# "Edge cases and fix", agent by agent, saved as Designer's Approve saves a proposal that
# passed Haskap's check: s1 (finder) and s2 (reader, run at the same time as step 1), s3 (fixer:
# the task and both notes as inputs, repeated until the step says its work is finished, at
# most `repeat` times), s4 (checker, a review of step 3); Project context Off when
# `context_off`. Its card's View graph on My workflows draws the pair "At once".
# Returns: (the new workflow's id, the graph's text).
def _build(page, state, agents: dict, *, repeat: int, context_off: bool,
           shots: bool) -> tuple[str, str]:
    from harness.workflow import custom_workflows as cw

    page.js("document.querySelectorAll('#toasts > *').forEach(t => t.remove()); return 1")
    words = {"s1": EDGE, "s2": CALLERS, "s3": FIX, "s4": CHECK}
    steps = [{"type": "agent", "id": sid, "agent": agents[sid], "assignment": words[sid]}
             for sid in ("s1", "s2", "s3", "s4")]
    steps[1]["with"] = "s1"
    steps[2].update(inputs=[{"kind": "task", "from": "task"}, {"kind": "document", "from": "s2"},
                            {"kind": "document", "from": "s1"}],
                    repeat={"until": "step_done", "max": repeat})
    steps[3].update(do="review", of="s3")
    rec = {"name": "Edge cases and fix", "stages": steps,
           "settings": {"project_context": "off" if context_off else "default"}}
    wid = cw.create(rec, config=state._workflow_config(), config_path=state.config_path).id
    page.js("location.hash = '#workflows'; await until(() => document.getElementById('wf-tab-mine'), 30000);"
            " if (document.getElementById('wf-tab-mine').getAttribute('aria-selected') !== 'true')"
            " document.getElementById('wf-tab-mine').click(); return 1")
    page.js(f"(await until(() => document.getElementById('mywf-graph-{wid}'), 30000)).click(); return 1")
    graph = page.js("return (await until(() => document.querySelector('#plan-graph-host .g-host .g-node'), 30000))"
                    ".closest('.g-host').textContent")
    if shots:
        _shot(page, "graph-at-once", "#plan-graph-host")
    page.js("document.getElementById('plan-graph-close').click(); return 1")
    return wid, graph


# Use in a new task on the workflow's card, then New conversation here on the project's menu in
# the sidebar (both chips above the composer), the task sent, the Task Planner's plan, Plan
# details and Start (the API spending limit set as the page asks).
# Returns: (run id, the plan card's text, the chips above the composer).
def _plan_and_start(page, wid: str, pid: str, shots: bool) -> tuple[str, str, list]:
    from tests.support.ui_helpers import START

    page.js("location.hash = '#workflows'; await until(() => document.getElementById('wf-tab-mine'), 30000);"
            " if (document.getElementById('wf-tab-mine').getAttribute('aria-selected') !== 'true')"
            " document.getElementById('wf-tab-mine').click(); return 1")
    page.click(f"#mywf-use-{wid}")
    page.js("await until(() => location.hash === '' && document.getElementById('new-task-workflow'), 30000); return 1")
    proj = f"[data-part=project][data-project={json.dumps(pid)}]"
    if not page.js(f"return !!document.querySelector({json.dumps(proj)})"):
        page.click("#side-view")
    page.click(f"{proj} [data-part=project-menu]")
    page.click("#project-new-conversation")
    chips = page.js("""await until(() => document.querySelector('[data-part=new-in-project]') && document.getElementById('new-task-workflow'), 30000);
        return [document.querySelector('[data-part=new-in-project]').textContent, document.getElementById('new-task-workflow').textContent]""")
    page.js("const i = document.getElementById('input');"
            " i.value = 'Pagination drops the last partial page in total_pages.';"
            " i.dispatchEvent(new Event('input', {bubbles: true}));"
            " document.getElementById('send').click();"
            " await until(() => document.getElementById('plan-details'), 180000); return 1", timeout=240)
    card = page.js("return document.getElementById('plan-details').closest('.plan-card').innerText")
    if shots:
        _shot(page, "plan-card", ".plan-card")
    page.js("document.getElementById('plan-details').click();"
            " await until(() => document.querySelector('[data-part=team-list]:not([aria-busy=true])'), 60000); return 1")
    page.js(START + " await until(() => location.hash.startsWith('#run/'), 60000); return 1", timeout=120)
    return page.js("return location.hash.split('/')[1]"), card, chips


# Opens the ended run's page and waits until its summary no longer says it is running.
# Returns: [its state, the summary's text, the whole page's text].
def _ended(page, run_id: str) -> list:
    page.js(f"location.hash = '#run/{run_id}'; await until(() => document.querySelector("
            "'[data-part=run-summary]') && !document.querySelector('[data-part=run-summary][data-state=running]'),"
            " 60000); await new Promise(r => setTimeout(r, 2500)); return 1", timeout=90)
    return page.js("const e = document.querySelector('[data-part=run-summary]');"
                   " return [e.dataset.state, e.innerText, document.getElementById('chat').innerText]")


# The run's loop state document as it ended.
def _state(run_dir: Path) -> dict:
    from harness.loop import state

    return state.latest(run_dir)


# The loop decisions of the run: [(from, to, guard)].
def _decisions(world, run_dir: Path) -> list[tuple[str, str, str]]:
    return [(e.get("from_state"), e.get("to_state"), e.get("guard"))
            for e in world.events(run_dir, "loop_decision")]


# The project context line of RULE in a text ("" for none): the line under a loop brief's
# PROJECT CONTEXT head or the task's "Project context" section, which names where the item came
# from (its conversation).
def _rule_line(text: str) -> str:
    heads = [h for h in (CONTEXT_HEAD, "Project context (from other conversations") if h in text]
    for h in heads:
        line = next((x for x in text.split(h, 1)[1].splitlines() if RULE in x), "")
        if line:
            return line
    return ""


# Journey J5, project context on. Four agents are made on Agent profiles (the checker without
# project context); the workflow is built in the editor with s2 running alongside s1, s3
# taking both notes and repeating until it says it is finished (at most 2 more times), and s4
# reviewing s3; it is planned in a new conversation of the project and started from Plan
# details. s1 and s2 run at once (each holds its answer until the other's request has come),
# s3 starts after both answered and gets both notes as recorded (ref and sha256), says "not
# finished" once and runs again on its own last commit, s4 accepts the second version, and the
# run reaches approval. Every brief of s1, s2 and both visits of s3 carries the project's
# confirmed rule with its source (the earlier conversation and its run); s4's carries none.
def test_parallel_steps_join_a_bounded_repeat_and_project_context_through_the_page(tmp_path):
    from harness.decide import ticket_doc
    from harness.workflow import custom_workflows as cw
    from harness.workflow import definition as wfdef
    from tests.support.browser import Page

    script = Steps(done_on=2)
    world, pid = _world(tmp_path / "w", script)
    page = Page(tmp_path / "chrome", width=1440, height=900)
    try:
        signin.open_signed_in(page, world.ui, "/#agent-profiles")
        agents = {
            "s1": _agent(page, "research", "Edge-case finder",
                         "Name every input that changes the answer.", SONNET, True),
            "s2": _agent(page, "research", "Caller reader",
                         "Say how each caller uses the function.", SONNET, True),
            "s3": _agent(page, "builder", "Page fixer",
                         "Make the smallest change with a test per case.", SONNET, True),
            "s4": _agent(page, "reviewer-architecture", "Fix checker",
                         "Accept only when every case has a test.", TERRA, False)}
        wid, graph = _build(page, world.state, agents, repeat=2, context_off=False, shots=True)
        script.wid = wid
        stored = cw.get(wid)
        run_id, card, chips = _plan_and_start(page, wid, pid, shots=True)
        run_dir = world.wait_end(run_id, timeout=600)
        summary = _ended(page, run_id)
        _shot(page, "run-approval", "[data-part=run-summary]")
        assert not page.errors, page.errors
    finally:
        page.close()
        world.close()

    # What was saved: the pair, the repeat, the review.
    _s1, s2, s3, s4 = stored.stages
    assert (s2.with_, s3.repeat.until, s3.repeat.max, s4.do, s4.of) == ("s1", "step_done", 2, "review", "s3")
    assert {(r.kind, r.from_) for r in s3.inputs} >= {("document", "s1"), ("document", "s2")}, s3.inputs
    assert "At once" in graph, graph
    # The pair is two steps side by side in one stage (the workflow view), never helpers, and no
    # column is a state name.
    assert "At once" in graph and "helpers available" not in graph and "ogether-" not in graph, graph
    assert "Pagination" in chips[0] and "Edge cases and fix" in chips[1], chips
    assert "Edge cases and fix" in card, card
    saved = wfdef.load_saved(run_dir)
    assert saved["parameters"]["custom_workflow"]["id"] == wid
    assert [s["id"] for s in saved["parameters"]["steps"]] == ["s1", "s2", "s3", "s4"]
    assert summary[0] == "awaiting_approval", (summary[:2], world.transcript()[-12:])
    audit = world.records(run_dir)
    assert [e["status"] for e in audit if e["event"] == "ticket_outcome"] == ["awaiting_approval"]

    # At once: each of s1 and s2 held its first answer until the other's request had come.
    assert script.met == {"s1": True, "s2": True}, (script.met, script.arrived)
    assert max(script.arrived["s1"][0], script.arrived["s2"][0]) < \
        min(script.answered["s1"][0], script.answered["s2"][0])
    # The join: s3's first request came after both had answered, and the engine moved on from
    # the pair once (together-s1 -> s3).
    assert script.arrived["s3"][0] > max(script.answered["s1"][-1], script.answered["s2"][-1])
    moves = _decisions(world, run_dir)
    assert ("together-s1", "s3") in [(f, t) for f, t, _g in moves], moves
    # Both notes reached s3 as recorded: each output's ref and sha256 are Haskap's record of it.
    doc = _state(run_dir)
    steps = doc["artifacts"]["steps"]
    for sid, note in (("s1", EDGE_NOTE), ("s2", CALLER_NOTE)):
        out = next(o for o in steps[sid]["outputs"] if o["kind"] == "document")
        rec = json.loads((run_dir / out["ref"].removeprefix("rec:")).read_text())
        assert rec["text"] == note and out["text"] == note, (out, rec)
        import hashlib
        assert out["sha256"] == hashlib.sha256(json.dumps(rec, sort_keys=True).encode()).hexdigest()
        assert out["ref"] in script.visits[0] and note in script.visits[0], script.visits[0][:3000]
        assert out["ref"] in script.described[0] and note in script.described[0]
    # The bounded repeat: s3 said "not finished" once, ran again (s3 -> s3), then s4 reviewed
    # the second version, on the commit s3 made last.
    assert len(script.visits) == 2 and script.finished == 2, (script.visits, script.finished)
    assert ("s3", "s3") in [(f, t) for f, t, _g in moves], moves
    assert doc["bounds"]["used"]["step_rounds"] == {"s3": 1}, doc["bounds"]["used"]
    assert steps["s3"]["visit"] == 2 and steps["s4"]["verdict"] == "accept", steps
    assert steps["s4"]["commit"] == steps["s3"]["commit"] != ""
    assert len(script.arrived["s4"]) >= 1 and script.arrived["s4"][0] > script.answered["s3"][-1]

    # Project context: the task carries RULE from the earlier conversation, and every request
    # of s1, s2 and each visit of s3 (its build and the StepOut call on its commit) has it with
    # where it came from; the run's brief records say so; s4 (no project context) has none.
    started = next(e for e in audit if e["event"] == "run_start")
    ticket, _notes = ticket_doc.parse(Path(started["ticket_path"]).read_text())
    carried = [c for c in ticket.project_context if RULE in c.text]
    assert carried and EARLIER in carried[0].source, ticket.project_context
    asked = [(sid, script.texts[sid][0]) for sid in ("s1", "s2")]
    asked += [(f"s3 build {n}", b) for n, b in enumerate(script.visits, 1)]
    asked += [(f"s3 StepOut {n}", b) for n, b in enumerate(script.described, 1)]
    for who, text in asked:
        line = _rule_line(text)
        assert EARLIER in line and EARLIER_TITLE.rstrip(".") in line, (who, line or text[:2000])
    assert not any(RULE in t for t in script.texts["s4"]), script.texts["s4"][0][:2000]
    briefs = {}
    for e in audit:
        if e["event"] == "context_supplied":
            text = (run_dir / "loop" / "briefs" / f"{e['brief_sha256']}.txt").read_text()
            briefs.setdefault(e["agent"], []).append(text)
    for agent in ("step-s1", "step-s2"):
        assert all(EARLIER in _rule_line(t) for t in briefs[agent]), (agent, briefs.get(agent))
    assert sum(EARLIER in _rule_line(t) for t in briefs["step-s3"]) >= 2, briefs["step-s3"]
    assert briefs.get("step-s4") and not any(RULE in t for t in briefs["step-s4"])


# Journey J5, project context off and the bound reached. The same workflow, saved with Project
# context Off and a repeat of at most 2 more times, is planned and started the same way; s3
# never says its work is finished: it runs 3 times (its first visit and 2 repeats), the run
# ends "not met" with the reason, no review and no approval, and the run page says why. The
# task still carries the project's rule, and no request of the run carries project context.
def test_a_repeat_that_never_finishes_stops_at_its_bound_and_context_off_reaches_no_step(tmp_path):
    from harness.workflow import custom_workflows as cw
    from tests.support.browser import Page

    script = Steps(done_on=None)
    world, pid = _world(tmp_path / "w", script)
    page = Page(tmp_path / "chrome", width=1440, height=900)
    try:
        signin.open_signed_in(page, world.ui, "/#agent-profiles")
        agents = {
            "s1": _agent(page, "research", "Edge-case finder",
                         "Name every input that changes the answer.", SONNET, True),
            "s2": _agent(page, "research", "Caller reader",
                         "Say how each caller uses the function.", SONNET, True),
            "s3": _agent(page, "builder", "Page fixer",
                         "Make the smallest change with a test per case.", SONNET, True)}
        agents["s4"] = _agent(page, "reviewer-architecture", "Fix checker",
                              "Accept only when every case has a test.", TERRA, True)
        wid, _graph = _build(page, world.state, agents, repeat=2, context_off=True, shots=False)
        script.wid = wid
        stored = cw.get(wid)
        run_id, _card, _chips = _plan_and_start(page, wid, pid, shots=False)
        run_dir = world.wait_end(run_id, timeout=600)
        summary = _ended(page, run_id)
        _shot(page, "run-bound-reached", "[data-part=run-summary]")
        assert not page.errors, page.errors
    finally:
        page.close()
        world.close()

    assert stored.settings.project_context == "off"
    audit = world.records(run_dir)
    ends = [e for e in audit if e["event"] == "loop_outcome"]
    assert ends, [e["status"] for e in audit if e["event"] == "ticket_outcome"]
    end = ends[-1]
    assert end["kind"] == "target_unmet", end
    assert "repeated step was still not finished" in end["detail"], end
    outcome = [e["status"] for e in audit if e["event"] == "ticket_outcome"]
    assert outcome and outcome != ["awaiting_approval"], outcome
    # 1 + 2 visits, each said "not finished", then the bound ended it: no review ran.
    assert len(script.visits) == 3 and script.finished == 3, (script.visits, script.finished)
    moves = [(f, t) for f, t, _g in _decisions(world, run_dir)]
    assert moves.count(("s3", "s3")) == 2 and ("s3", "unmet") in moves, moves
    assert script.arrived["s4"] == [], "the review never ran"
    assert _state(run_dir)["bounds"]["used"]["step_rounds"] == {"s3": 2}
    # The page says why the run stopped.
    assert summary[0] != "awaiting_approval", summary[:2]
    assert re.search(r"repeated step was still not finished", summary[2]), summary[1][:1500]
    # The repeated step's earlier builds were superseded by its repeat, never interrupted.
    earlier = [x for x in summary[2].splitlines() if re.match(r"Round \d+ · ", x)]
    assert earlier and all("Superseded by a later round" in x for x in earlier), earlier
    # Context off: the task carries the rule, and no request of the run has project context.
    assert any(RULE in t for t in script.planner), "the Task Planner was given the rule"
    run_texts = [t for sid in ("s1", "s2", "s3") for t in script.texts[sid]]
    assert run_texts and not any(RULE in t for t in run_texts)
    others = [r for r in world.seen() if r["role"] != "spec"]
    assert others and not any(RULE in r["text"] or CONTEXT_HEAD in r["text"] for r in others)
