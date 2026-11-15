# tests/ui/test_proposed_plan_ui.py
# Purpose: Checks the Proposed plan card (harness/ui/page/plan.js), in a real Chrome at desktop and
#   phone sizes: the plan flow on the Task Planner of the catalog (a new conversation's request
#   goes to it when the Task Planner's model is on a plan; its card names the catalog entries with
#   their credit, the connection, what it works on, the spending limit and how approval goes;
#   Adjust plan opens the box for the change; Start run opens the run's page on the LangGraph
#   host, which goes back to the plan), and the card of a conversation started with today's Task
#   Planner (below).
# Used by: pytest (scripts/run_tests.py collects it).
#
# The plan flow: the planner's client is the fake host sessions of tests/haskap_agents in place of
# the session broker, and `harness host` is never started (host_spawn records it); nothing reaches
# a provider.
#
# Today's planner's card:
# A simple task needs nothing set: the card says Goal, Steps, Workflow and Resources, Start is
# ready, and the agents, models and settings are folded. A paid API route keeps its spending limit
# in view (never inside a closed disclosure) and Start waits for it, said once. A reviewer that
# shares a family with the builder and a connection an agent cannot start without are each said
# once as visible text, with the way to fix it. The card's header says the project conversations
# the plan used, once, and no reply says another count. The Goal shows code as code. A team that cannot
# start still says its request limit. Start leaves a compact record of the plan started, linked to
# its run. Adjust plan opens the composer for the change,
# the suggestions only fill the box, and Send sends the plan as the card has it.
# Connections are simulated (tests/support/team_world.routes); the Task Planner's turn is not run;
# the one run started is the scripted stand-in's (tests/support/standin.py). HASKAP_TEST_SHOTS names a directory for screenshots.

from __future__ import annotations

import json
from pathlib import Path

import pytest

from harness.decide import spec_session
from harness.runtime import agent_profiles as ap
from tests.planning.test_adjust_plan import (
    GPT,
    ONE,
    PAID,
    PROFILES,
    TICKET,
    _adjust,
    _ready,
)
from tests.support import signin
from tests.support import team_world as tw
from tests.support.browser import CHROME
from tests.support.shots import shots_folder

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]
SHOTS = shots_folder("proposed-plan")
SIZES = {"desktop": (1440, 900), "phone": (390, 844)}
CARD = ("await until(() => document.getElementById('plan-start') && document.querySelector("
        "'#plan-card [data-part=plan-steps] ol') && !document.querySelector('#plan-card ul.agent-tree[aria-busy=true]'),"
        " 90000); await new Promise(r => setTimeout(r, 1500)); return 1")
# What the card shows: its visible text, its height, Start, the folded part, visible agent cards.
SEEN = """const c = document.getElementById('plan-card'), more = document.getElementById('plan-more');
  return {text: c.innerText, h: c.offsetHeight, start: document.getElementById('plan-start').disabled,
          blocked: document.getElementById('plan-blocked').hidden ? '' : document.getElementById('plan-blocked').innerText,
          folded: !more.open, agents: [...c.querySelectorAll('.agent-card')].filter(x => x.checkVisibility()).length,
          page: document.getElementById('thread').innerText, next: !!document.getElementById('next-action'),
          goal: c.querySelector('[data-part=plan-goal]').innerText,
          reasons: [...c.querySelectorAll('#plan-blocked [data-part=start-reason]')].map(li => li.innerText),
          wide: document.documentElement.scrollWidth, win: innerWidth}"""


# The stand-in installation with every profile saved, connections as `connected`, and the Task
# Planner's turn start recorded instead of run.
@pytest.fixture
def world(journey, monkeypatch):
    for d in ap.PROFILES:
        ap.clear(d.id)
    journey["routes"] = lambda *c: tw.routes(monkeypatch, connected=c)
    journey["routes"]("claude-code", "chatgpt", "anthropic", "openai")
    for pid, sel in PROFILES.items():
        ap.save(pid, sel, [])
    turns: list[str] = []
    monkeypatch.setattr(journey["state"], "_start_turn", lambda sid: turns.append(sid))
    yield {**journey, "turns": turns}


# Opens conversation sid at size and waits for its card. Returns the page.
def _open(world, tmp_path, sid: str, size: str):
    from tests.support.browser import Page

    w, h = SIZES[size]
    page = Page(tmp_path / f"chrome-{size}", width=w, height=h)
    signin.open_signed_in(page, world, f"/#session/{sid}")
    page.js(CARD, timeout=120)
    return page


# Saves a screenshot named name when HASKAP_TEST_SHOTS is set; does nothing otherwise.
def _shot(page, name: str) -> None:
    if SHOTS.name:
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(SHOTS / name)


# A one-function fix on subscriptions: Goal, the steps the plan runs, its workflow and resources;
# Start ready with nothing to set; the agents folded; no second action; nothing wider than the page.
@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_a_simple_task_needs_nothing_set(world, tmp_path, size):
    sid = _ready(world["state"], ONE)
    page = _open(world, tmp_path, sid, size)
    try:
        got = page.js(SEEN)
        _shot(page, f"simple-{size}.png")
        # A colon inside the first sentence (a path, "the division: ...") never cuts it short.
        cut = page.js("return [planGoal({problem: 'src/paginate.py:total_pages floors the division: "
                      "5 items with 2 per page give 2 pages. It should give 3.'}),"
                      " planGoal({problem: 'Speed up the export parser; keep its output the same.'})]")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert cut == ["src/paginate.py:total_pages floors the division: 5 items with 2 per page give 2 pages.",
                   "Speed up the export parser."], cut
    for k in ("Goal", "Steps", "Workflow", "Resources", "Start run", "Adjust plan", "Plan details"):
        assert k in got["text"], (k, got["text"])
    assert "The builder implements the task" in got["text"] and "Haskap adds:" in got["text"]
    assert "Build: Build · Verify: Review independently" in got["text"]
    assert "Up to " in got["text"] and "model requests" in got["text"] and "Subscriptions only." in got["text"]
    assert got["start"] is False and got["blocked"] == "", got
    assert got["folded"] and got["agents"] == 0, "the team is one press away"
    assert got["page"].count("Proposed plan") == 1 and not got["next"]
    # The Goal is one short line, never the task's whole description again.
    goal = got["goal"].replace("Read the full task", "").strip()
    assert goal == "src/paginate.py:total_pages returns one page too many for an exact multiple of the page size.", goal
    assert "Fix it" not in goal and len(goal) <= 101
    assert got["wide"] <= got["win"] + 1, got
    if size == "desktop":
        assert got["h"] < 620, got["h"]


# The builders on OpenAI's API: the spending limit is in view (not in a closed disclosure),
# Start waits and says so once; set, Start is ready.
@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_a_paid_route_keeps_its_spending_limit_in_view_and_start_waits(world, tmp_path, size):
    for pid in ("builder", "lead-builder", "builder-helper", "documentation"):
        ap.save(pid, PAID, [])
    sid = _ready(world["state"], ONE)
    page = _open(world, tmp_path, sid, size)
    try:
        page.js("await until(() => document.getElementById('wf-allowance'), 30000); return 1")
        before = page.js("""const i = document.getElementById('wf-allowance');
            return {shown: i.checkVisibility() && !i.closest('details:not([open])'), in_card: !!i.closest('#plan-card'),
                    start: document.getElementById('plan-start').disabled, page: document.getElementById('thread').innerText}""")
        _shot(page, f"paid-{size}.png")
        page.js("const i = document.getElementById('wf-allowance'); i.value = '5';"
                " i.dispatchEvent(new Event('change')); await until(() => !document.getElementById('plan-start').disabled, 30000);"
                " return 1", timeout=60)
        after = page.js(SEEN)
        assert not page.errors, page.errors
    finally:
        page.close()
    assert before["shown"] and before["in_card"] and before["start"], before
    assert before["page"].count("Set the API spending limit to start.") == 1, before["page"]
    assert "Paid API: within the spending limit below." in before["page"]
    assert after["start"] is False and after["blocked"] == "", after


# A reviewer on the builder's family (the Evaluator of a computational study) and a connection
# the builder cannot start without: each blocking sentence once as visible text, with its fix.
@pytest.mark.parametrize("case", ["family", "connection"])
def test_each_reason_start_waits_is_said_once(world, tmp_path, case):
    state = world["state"]
    if case == "family":
        ap.save("evaluator", GPT, [])
        sid = _ready(state, {"stack": ["computational-research"], "builders": 1})
        fix = "Agent profiles"
    else:
        world["routes"]("claude-code", "anthropic")
        sid = _ready(state, ONE)
        fix = "Open Model providers"
    page = _open(world, tmp_path, sid, "desktop")
    try:
        page.js("await until(() => !document.getElementById('plan-blocked').hidden, 30000); return 1")
        got = page.js(SEEN)
        links = page.js("return [...document.querySelectorAll('#plan-blocked a, #plan-blocked button')].map(a => a.innerText)")
        _shot(page, f"blocked-{case}-desktop.png")
        assert not page.errors, page.errors
    finally:
        page.close()
    reason = got["blocked"].split("\n")[0]
    for x in links:
        reason = reason.replace(x, "").strip()
    assert reason and got["start"] is True, got
    head = reason[:60]
    assert got["page"].count(head) == 1, (head, got["page"])
    assert any(fix in x for x in links), links


# The project conversations the plan used: "Used context from N project conversations." once, in
# the card's header, by the count of the reply that wrote the plan; while the card shows, no reply
# says a count (an earlier reply that used 2 and the ready reply that used 3 show 3 once, never
# two figures), and it opens that reply's sources.
def test_the_card_says_once_the_context_its_reply_used_and_no_reply_another_count(world, tmp_path):
    from harness.decide import conversations as conv

    state = world["state"]
    root = Path(state.tickets_root)
    sid = _ready(state, ONE)
    pid = conv.create_project(root, "Paging")["id"]
    for i, cid in enumerate(("spec-a1", "spec-b2", "spec-c3")):
        s = spec_session.Session(session_id=cid, objective=f"Earlier paging work {i}.")
        spec_session.append(s, "human", s.objective)
        spec_session.save(s, root)
        conv.set_project(root, cid, pid)
    conv.set_project(root, sid, pid)
    s = spec_session.load(root, sid)
    # An earlier reply of this conversation used two of them; the reply that wrote the plan, three.
    s.turns.insert(1, spec_session.Turn(who="spec", text="Which page size?"))
    s.turns.insert(2, spec_session.Turn(who="human", text="Two per page."))
    first, reply = s.turns[1], next(t for t in reversed(s.turns) if t.who == "spec")
    first.context = {"project_id": pid, "supplied": [
        {"conversation_id": c, "ref": f"K{n}a2b3c9", "kind": "decision", "text": f"Earlier {n}."}
        for n, c in enumerate(("spec-a1", "spec-b2"), 1)]}
    reply.context = {"project_id": pid, "supplied": [
        {"conversation_id": c, "ref": f"K{n}a2b3c4", "kind": "decision", "text": f"Decision {n}."}
        for n, c in enumerate(("spec-a1", "spec-b2", "spec-c3"), 1)]}
    spec_session.save(s, root)
    page = _open(world, tmp_path, sid, "desktop")
    try:
        got = page.js("""return {labels: [...document.querySelectorAll('[data-part=context-used]')].map(b => b.innerText),
            card: document.querySelectorAll('#plan-card .plan-hd [data-part=context-used]').length}""")
        _shot(page, "plan-context-desktop.png")
        page.js("document.querySelector('#plan-card [data-part=context-used]').click();"
                " await until(() => document.querySelector('[data-part=context-sources]')); return 1")
        sheet = page.js("return [...document.querySelectorAll('[data-part=context-source]')].length")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert got == {"labels": ["Used context from 3 project conversations."], "card": 1}, got
    assert sheet == 3


# The Goal draws the task's code marks as code: no literal backtick, even where the line is cut
# inside a code span.
def test_the_goal_shows_code_as_code(world, tmp_path):
    ticket = {**TICKET, "problem": "`total_pages(items, per_page)` in `src/paginate.py` rounds "
                                       "down, so a partial last page is dropped from `the_page_count_of_every_listing`."}
    sid = _ready(world["state"], ONE, ticket)
    page = _open(world, tmp_path, sid, "desktop")
    try:
        got = page.js("""const g = document.querySelector('#plan-card [data-part=plan-goal]');
            return {text: g.innerText, code: [...g.querySelectorAll('code')].map(c => c.innerText)}""")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert "`" not in got["text"], got
    assert got["code"][:2] == ["total_pages(items, per_page)", "src/paginate.py"], got


# A team that cannot start yet (an agent with no model) still says its request limit in the card.
def test_a_team_that_cannot_start_still_says_its_request_limit(world, tmp_path):
    for pid in ("reviewer-security",):
        ap.clear(pid)
    sid = _ready(world["state"], ONE)
    page = _open(world, tmp_path, sid, "desktop")
    try:
        got = page.js("""await until(() => !document.getElementById('plan-blocked').hidden, 30000);
            const r = document.getElementById('plan-request-limit');
            return {shown: !!r && !r.hidden && r.checkVisibility(), text: r ? r.innerText : '',
                    start: document.getElementById('plan-start').disabled}""")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert got["start"] is True and got["shown"], got
    assert "model requests" in got["text"], got


# Start: the conversation shows the plan as started at once and keeps a compact record of it (its
# workflow and resources) linked to the run, after a reload too; no card is left "Starting…".
def test_start_leaves_a_record_of_the_plan_started(world, tmp_path):
    import subprocess

    from tests.support import standin

    state = world["state"]
    repo = tmp_path / "widgets"
    subprocess.run(["git", "clone", "-q", str(world["bare"]), str(repo)], check=True)
    sid = _ready(state, ONE, repo=str(repo))
    page = _open(world, tmp_path, sid, "desktop")
    try:
        said = page.js("await until(() => !document.getElementById('plan-start').disabled, 60000);"
                       " document.getElementById('plan-start').click();"
                       " try { await until(() => location.hash.startsWith('#run/'), 60000); } catch (e) {"
                       " return String(e).slice(0, 600) + ' @ ' + location.hash + ' ' + (document.getElementById('plan-card') || {}).innerText; } return ''", timeout=90)
        assert said == "", said
        run_id = page.js("return location.hash.split('/')[1]")
        page.js(f"location.hash = '#session/{sid}';"
                " await until(() => document.querySelector('[data-part=plan-started]'), 5000); return 1")
        # Each read once the run list names the run (its start recorded, which a loaded machine
        # may take a while to write): the record is then named by its run's name, and stays so.
        named = ("for (let i = 0; i < 120; i++) { await loadSidebar(); const n = document.querySelector('[data-part=plan-started] b');"
                 " if (n && n.innerText.startsWith('Started Run ')) break; await new Promise(r => setTimeout(r, 500)); }")
        now = page.js(named + """ const x = document.querySelector('[data-part=plan-started]');
            if (!x) return {rec: 'none @ ' + location.hash + ' ' + document.getElementById('thread').innerText.slice(-600)};
            return {rec: document.querySelector('[data-part=plan-started]').innerText,
            run: document.querySelector('[data-part=plan-started]').dataset.run,
            card: !!document.getElementById('plan-card'), starting: document.body.innerText.includes('Starting…')}""")
        page.js("window.__beforeReload = true; location.reload(); return 1")
        page.js("await until(() => !window.__beforeReload && "
                "document.querySelector('[data-part=plan-started]'), 30000); return 1")
        later = page.js(named + """ const x = document.querySelector('[data-part=plan-started]');
            return x ? x.innerText : 'none @ ' + location.hash + ' ' + document.getElementById('thread').innerText.slice(-600)""")
        assert not page.errors, page.errors
    finally:
        page.close()
        standin.stop_runs(world)
    assert now["run"] == run_id and not now["card"] and not now["starting"], now
    assert now["rec"].startswith("Started Run 1:"), now["rec"]
    for words in ("Started", "Build, Review independently", "model requests", "Open the run"):
        assert words in now["rec"], (words, now["rec"])
    assert "subscriptions only" in now["rec"], now["rec"]
    assert later == now["rec"], (later, now["rec"])
    rec = spec_session.load(state.tickets_root, sid).started_plans
    assert [r["run_id"] for r in rec] == [run_id] and rec[0]["billing"] == "subscriptions", rec


# Adjust plan on a conversation of the earlier Task Planner: the composer opens to continue it with
# the Task Planner (the earlier planner's change chips and note are gone). The earlier planner's
# own change route, reached on purpose, still takes the change with the plan as the card has it
# (its stack and builders).
def test_adjust_plan_opens_the_change_and_sends_the_plan_as_shown(world, tmp_path):
    state = world["state"]
    sid = _ready(state, ONE)
    page = _open(world, tmp_path, sid, "desktop")
    try:
        page.click("#plan-adjust")
        page.js("await new Promise(r => setTimeout(r, 300)); return 1")
        before = page.js("""return {ph: document.getElementById('input').placeholder,
            chips: document.querySelectorAll('[data-part=adjust-chips] button').length,
            note: !!document.getElementById('change-task-note'),
            hint: document.getElementById('hint').innerText}""")
        sent_before = list(world["turns"])
        # The earlier planner's change route, with the plan as the card has it (planNow).
        page.js(f"""const r = await post('/api/session/{sid}/change-task', {{text: 'Use two independent builders.',
                request_id: requestId(), plan: planNow.get('{sid}')()}});
            if (!r.session_id) throw new Error(JSON.stringify(r)); drawSession(r, true);
            await until(() => document.querySelector('[data-part=change-marker]'), 30000); return 1""")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert before["ph"] == "Continue with the Task Planner…" and before["chips"] == 0, before
    assert not before["note"] and "Task Planner" in before["hint"], before
    assert sent_before == []
    s = spec_session.load(state.tickets_root, sid)
    assert world["turns"] == [sid]
    assert s.plan_state["stack"] == ["implement", "independent-review"] and s.plan_state["builders"] == 1
    assert "model" not in json.dumps(sorted(s.plan_state)), "no model choice in the plan sent"


# The person's own workflow, named by the planner: the card says its name with "My workflow", its
# builders and its own steps; opened again (the page's kept state holds its stack), it is still
# that workflow, built as saved, not the built-in workflows of the same names.
def test_the_person_s_own_workflow_is_named_and_stays_theirs(world, tmp_path):
    from harness.workflow import custom_workflows

    state = world["state"]
    rec = custom_workflows.create(
        {"name": "Careful fix", "description": "Research first, two builders, review.",
         "stages": [{"workflow": "prepare", "purpose": "", "agents": {}},
                    {"workflow": "implement", "purpose": "", "agents": {}, "builders": 2},
                    {"workflow": "independent-review", "purpose": "", "agents": {}}],
         "settings": {"web_research": "default", "project_context": "default",
                      "approval": "required"}},
        config=state.config, config_path=state.config_path)
    sid = _ready(state, {**ONE, "stack": [rec.id]})
    page = _open(world, tmp_path, sid, "desktop")
    try:
        first = page.js("return document.querySelector('#plan-card [data-part=plan-workflow]').innerText")
        _shot(page, "custom-desktop.png")
        page.js("location.reload(); return 1")
        page.js(CARD, timeout=120)
        again = page.js("""return {flow: document.querySelector('#plan-card [data-part=plan-workflow]').innerText,
            kept: JSON.parse(localStorage.getItem('haskap_setup:' + location.hash.split('/')[1]) || '{}').choice}""")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert "Careful fix" in first and "My workflow" in first and "2 builders" in first, first
    assert again["flow"] == first and again["kept"]["custom_workflow"] == rec.id, again


# Both reviewers on the builders' family and a paid route with no limit: Start's reasons are a
# list, one line each with its fix; the reviewers' shared reason is said once, naming both.
def test_reasons_are_one_line_each_and_the_same_reason_is_merged(world, tmp_path):
    for pid in ("builder", "lead-builder", "builder-helper", "documentation"):
        ap.save(pid, PAID, [])
    for pid in ("reviewer-security", "reviewer-architecture"):
        ap.save(pid, GPT, [])
    sid = _ready(world["state"], ONE)
    page = _open(world, tmp_path, sid, "phone")
    try:
        page.js("await until(() => document.querySelectorAll('#plan-blocked [data-part=start-reason]').length >= 2, 30000); return 1")
        got = page.js(SEEN)
        _shot(page, "reasons-phone.png")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert len(got["reasons"]) == 2, got["reasons"]
    merged = [r for r in got["reasons"] if "shares a model family" in r]
    assert len(merged) == 1 and "Security reviewer and Architecture reviewer:" in merged[0], merged
    assert "Agent profiles" in merged[0] and got["page"].count("shares a model family") == 1
    assert any(r.startswith("Set the API spending limit to start.") for r in got["reasons"])


# A Design a CAD part plan's Plan details page (and so Adjust plan, which shows the same setup): its
# workflow is "Design a CAD part" with its steps, never "Your steps" or "There is no workflow
# 'agent-steps'", and Start is enabled as on the card. The CAD tools are said ready (no CAD
# program runs).
@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_plan_details_of_a_cad_design_plan_can_start(world, tmp_path, monkeypatch, size):
    from harness.agents import spec
    from harness.cad import runtime

    monkeypatch.setattr(runtime, "preflight", lambda probe=False: {"state": "ready"})
    ap.save("cad-builder", GPT, [])
    ap.save("cad-reviewer", PROFILES["evaluator"], [])
    tok = spec._TURN_SET.set(spec.custom_set())
    try:
        sid = _ready(world["state"], {"stack": ["cad-design"]})
    finally:
        spec._TURN_SET.reset(tok)
    page = _open(world, tmp_path, sid, size)
    try:
        card = page.js(SEEN)
        page.js(f"location.hash = '#setup/{sid}';"
                " await until(() => document.getElementById('stack-editor') &&"
                " document.getElementById('stack-editor').dataset.state === 'applied', 60000);"
                " await new Promise(r => setTimeout(r, 2500)); return 1", timeout=90)
        # A stack check of the order as shown (what each edit sends).
        got = page.js("""const ed = document.getElementById('stack-editor');
          const starts = [...document.querySelectorAll('button')].filter(b => /^Start/.test(b.innerText.trim()));
          return {text: document.body.innerText, rows: [...ed.querySelectorAll('.stack-nm')].map(x => x.innerText),
                  stages: [...ed.querySelectorAll('.stack-stage')].map(x => x.textContent),
                  state: ed.dataset.state, start: starts.map(b => b.disabled),
                  wide: document.documentElement.scrollWidth, win: innerWidth}""")
        _shot(page, f"cad-plan-details-{size}.png")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert card["start"] is False, card
    # The card says what Haskap's CAD check measures of this task's criteria (none, as worded).
    assert "Haskap's CAD check measures none of the criteria as worded." in card["text"], card
    assert "There is no workflow" not in got["text"] and "Your steps" not in got["text"], got["text"]
    assert got["rows"] and got["rows"][0].startswith("Design a CAD part"), got["rows"]
    assert got["stages"][0] == "Build", got["stages"]
    assert "Changed from the Task Planner" not in got["text"], "the plan as proposed"
    assert got["state"] == "applied" and got["start"] and got["start"][0] is False, got
    assert got["wide"] <= got["win"] + 1


# After Adjust plan the card says what changed, as Haskap compared the two plans (never the Task
# Planner's "everything else unchanged"), and that the workflow was kept when the planner
# proposed another one the person did not ask for.
@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_the_card_says_what_an_adjustment_changed(world, tmp_path, size):
    state = world["state"]
    sid = _ready(state, ONE)
    reworded = {**TICKET, "acceptance_criteria": ["total_pages(10, 5) returns 2",
                                                  "The suite passes."]}
    _adjust(world, sid, "Say AC1 as a return value.", None,
            {**ONE, "stack": ["prepare", "implement", "independent-review"]}, reworded)
    page = _open(world, tmp_path, sid, size)
    try:
        got = page.js("""const q = s => (document.querySelector('#plan-card ' + s) || {}).innerText || '';
            return {changes: q('[data-part=plan-changes]'), notes: q('[data-part=plan-notes]'),
                    flow: q('[data-part=plan-workflow]'),
                    wide: document.documentElement.scrollWidth, win: innerWidth}""")
        _shot(page, f"adjusted-{size}.png")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert got["changes"] == ("Changes: Changed from the plan before: criteria AC1 reworded. "
                              "Everything else is unchanged."), got
    assert "The workflow Build, Review independently is kept: you did not ask to change " \
           "it" in got["notes"], got
    assert "Research" not in got["flow"], got
    assert got["wide"] <= got["win"] + 1, got


# "Change task" after the task already started a run: the revised version shows its own Proposed
# plan card with Start in the conversation, as a first plan does (the server says no run started
# from this version: task_started), and the earlier run's "Review changes" does not take its place.
@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_a_task_changed_after_its_run_shows_the_revised_plan_card_with_start(world, tmp_path, size):
    import subprocess

    from tests.support import standin

    state = world["state"]
    repo = tmp_path / "widgets"
    subprocess.run(["git", "clone", "-q", str(world["bare"]), str(repo)], check=True)
    sid = _ready(state, ONE, repo=str(repo))
    page = _open(world, tmp_path, sid, size)
    try:
        said = page.js("await until(() => !document.getElementById('plan-start').disabled, 60000);"
                       " document.getElementById('plan-start').click();"
                       " await until(() => location.hash.startsWith('#run/'), 60000); return ''", timeout=90)
        assert said == "", said
        status, _out = _adjust(world, sid, "Make the bore 10 mm.", None, ONE)
        assert status == 202, _out
        page.js(f"location.hash = '#session/{sid}'; return 1")
        page.js(CARD, timeout=120)
        got = page.js("""const c = document.getElementById('plan-card'), n = document.getElementById('next-action');
          c.scrollIntoView({block: 'start'});
          return {card: !!c, start: !!document.getElementById('plan-start'), next: n ? n.innerText : '',
                  started: document.querySelectorAll('[data-part=plan-started]').length,
                  wide: document.documentElement.scrollWidth, win: innerWidth}""")
        if SHOTS.name:
            SHOTS.mkdir(parents=True, exist_ok=True)
            page.screenshot(SHOTS / f"revised-plan-card-{size}.png", width=SIZES[size][0])
        assert not page.errors, page.errors
    finally:
        page.close()
        standin.stop_runs(world)
    assert got["card"] and got["start"] and got["next"] != "Review changes", got
    assert got["wide"] <= got["win"] + 1, got
    view = state.session_view(spec_session.load(state.tickets_root, sid))
    assert view["task_version"] == 2 and view["task_started"] is False, view["task_version"]


# ---- The plan flow on the Task Planner of the catalog

# The conversation box's first message goes to the Task Planner of the catalog (its model is on
# the Claude plan here); its conversation opens with the Proposed plan card: Goal, each step's
# entry with its credit, the workflow, the connection, what it works on, the spending limit and
# how approval goes, Start run ready. Adjust plan opens the box for the change. Start run opens the
# run's page, which names the plan's steps and goes back to the plan; the plan then lists the run.
# Nothing is wider than a phone.
def test_a_plan_from_the_conversation_box_runs_on_the_host(world, tmp_path, monkeypatch):
    from harness.entries import install
    from harness.haskap_agents import hosting
    from harness.runtime import child_reaper
    from harness.subscription import broker
    from harness.ui import host_runs
    from tests.haskap_agents.test_haskap_agents import TASK, opener
    from tests.support.browser import Page

    op, made = opener([[("call", "propose_task", TASK), ("text", "Here is a plan.")]])
    monkeypatch.setattr(broker, "session", op)
    state = world["state"]
    state.host_runs_root = tmp_path / "host-runs"
    started: list[list[str]] = []

    class _Proc:
        pid = 999999

        def poll(self):
            return 0

    state.host_spawn = lambda argv, **kw: (started.append(list(argv)), _Proc())[1]
    monkeypatch.setattr(child_reaper, "watch", lambda proc: None)
    monkeypatch.setattr(install, "installed", lambda entry: tmp_path)
    ref = "claude-code/claude-opus-5-5"
    monkeypatch.setattr(host_runs, "connections_for", lambda m: [
        {"ref": ref, "route": "claude-code", "route_name": "Claude", "model": "claude-opus-5-5",
         "connection": "claude_sub", "connection_name": "Claude plan", "works": True, "why": ""}])
    monkeypatch.setattr(hosting, "connected_refs", lambda prefer="", **_kw: [ref])
    host_runs._REQUESTS.clear()
    from tests.support.standin import FULL, TOKEN

    state.github_connect(TOKEN)
    assert state.github_select(FULL).get("ok"), "the stand-in repository could not be chosen"
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.setattr(host_runs, "_project", lambda st: {"path": str(project), "name": "widgets"})
    page = Page(tmp_path / "chrome-flow", width=1280, height=900)
    try:
        signin.open_signed_in(page, world, "/")
        page.js("""const i = await until(() => document.getElementById('input'), 30000);
            await until(() => document.getElementById('planner-catalog'), 30000);
            i.value = 'Fix my login bug'; i.dispatchEvent(new Event('input', {bubbles: true}));
            await until(() => !document.getElementById('send').disabled, 30000);
            document.getElementById('send').click();
            await until(() => location.hash.startsWith('#planner/planner-')
              && document.querySelector('#plan-card[data-flow=host] #plan-start'), 60000);
            await new Promise(r => setTimeout(r, 500)); return 1""", timeout=120)
        card = page.js("""const c = document.getElementById('plan-card');
            return {text: c.innerText, start: document.getElementById('plan-start').disabled,
                    model: document.getElementById('plan-model').value, usd: document.getElementById('plan-usd').value,
                    links: [...c.querySelectorAll('[data-part=plan-steps] a')].map(a => a.href),
                    works: [...c.querySelectorAll('[data-part=plan-works] input')].map(i => [i.value, i.checked]),
                    blocked: document.getElementById('plan-blocked').hidden}""")
        _shot(page, "host-plan-desktop.png")
        page.js("document.getElementById('plan-adjust').click(); return 1")
        adjust = page.js("""const a = document.activeElement;
            return [a.tagName, a.placeholder, a.id]""")
        page.size(390, 844)
        phone = page.js("return [document.documentElement.scrollWidth, innerWidth]")
        page.size(1280, 900)
        page.js("document.getElementById('plan-start').click();"
                " await until(() => location.hash.startsWith('#entryrun/host-')"
                " && document.querySelector('[data-part=entry-run-steps]'), 30000); return 1")
        run = page.js("""return {text: document.querySelector('[data-part=entry-run]').innerText,
            back: document.querySelector('[data-part=entry-run] .back').innerText}""")
        page.js("document.querySelector('[data-part=entry-run] .back').click();"
                " await until(() => document.querySelector('#plan-card [data-part=plan-started]'), 30000); return 1")
        record = page.js("return document.querySelector('#plan-card [data-part=plan-runs]').innerText")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert made and made[0].kw["provider"] and made[0].kw["model"] == "claude-opus-5-5", made[0].kw
    for k in ("Proposed plan", "Goal", "Fix the login bug", "Steps", "Superpowers", "gitleaks",
              "Workflow", "Resources", "Spending limit", "LangGraph host", "approval mode",
              "Start run", "Adjust plan", "Design a workflow from this plan", "Alternative:"):
        assert k in card["text"], (k, card["text"])
    assert card["start"] is False and card["blocked"] and card["model"] == ref and card["usd"] == "5"
    assert any("github.com" in h for h in card["links"]) and card["works"] == [["project", True]]
    # The change is typed in the composer, the conversation's chat box.
    assert adjust == ["TEXTAREA", "What should change in the plan?", "input"], adjust
    assert phone[0] <= phone[1] + 1, phone
    assert len(started) == 1 and started[0][started[0].index("--model") + 1] == ref
    assert "Your plan, on the LangGraph host" in run["text"] and "Superpowers" in run["text"]
    assert "gitleaks" in run["text"] and run["back"] == "← Back to the plan"
    assert "Started host-" in record and "Open the run" in record
