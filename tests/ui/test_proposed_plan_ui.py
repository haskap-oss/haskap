# tests/ui/test_proposed_plan_ui.py
# Purpose: Checks the Proposed plan card (harness/ui/page/plan.js), in a real Chrome at desktop and
#   phone sizes: the plan flow on Haskap of the catalog (a new conversation's request
#   goes to it when Haskap's model is on a plan; its card is one document: the goal, the
#   catalog entries with their credit, the workflow and its graph, one line of how it runs from
#   Haskap's questions, Start run, and no form, Adjust plan or estimate; Start run keeps the
#   conversation, the run on the LangGraph host living in it), a licence answer remembered for
#   the project said on one quiet line with Forget (light and dark, desktop and 390 wide), and
#   the card of a conversation started with today's Task Planner (below).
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
# Connections are simulated (tests/support/team_world.routes); Haskap's turn is not run;
# the one run started is the scripted stand-in's (tests/support/standin.py). HASKAP_TEST_SHOTS names a directory for screenshots.

from __future__ import annotations

import pytest

from harness.runtime import agent_profiles as ap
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


GPT = {"route": "chatgpt", "model": "openai/gpt-6.1-sol"}
CLAUDE = {"route": "claude-code", "model": "anthropic/claude-opus-5-5"}
SONNET = {"route": "claude-code", "model": "anthropic/claude-sonnet-5"}
# Every agent profile saved (tests/planning/test_adjust_plan.py's, which went with the earlier
# Haskap's turns, M13 S5).
PROFILES = {"research": SONNET, "lead-researcher": SONNET, "research-helper": SONNET,
            "builder": GPT, "lead-builder": GPT, "builder-helper": GPT, "test-engineer": GPT,
            "documentation": GPT, "reviewer-security": CLAUDE, "reviewer-architecture": SONNET,
            "coordinator": SONNET, "dependency-check": SONNET, "escalation": SONNET,
            "evaluator": CLAUDE, "spec": CLAUDE}


# The stand-in installation with every profile saved and connections as `connected`.
@pytest.fixture
def world(journey, monkeypatch):
    for d in ap.PROFILES:
        ap.clear(d.id)
    journey["routes"] = lambda *c: tw.routes(monkeypatch, connected=c)
    journey["routes"]("claude-code", "chatgpt", "anthropic", "openai")
    for pid, sel in PROFILES.items():
        ap.save(pid, sel, [])
    yield journey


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


# ---- The plan flow on Haskap of the catalog

# The conversation box's first message goes to Haskap of the catalog (its model is on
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
        page.js("await until(() => document.querySelector('#plan-card [data-part=plan-workflow-graph] svg'), 30000); return 1")
        card = page.js("""const c = document.getElementById('plan-card');
            return {text: c.innerText, start: document.getElementById('plan-start').disabled,
                    forms: c.querySelectorAll('select, input[type=number], input[type=radio], fieldset').length,
                    gone: ['plan-model', 'plan-usd', 'plan-adjust'].filter(id => document.getElementById(id)),
                    parts: [...c.children].map(x => x.dataset.part || x.className).filter(Boolean),
                    setup: c.querySelector('[data-part=plan-setup]').innerText,
                    graph: !!c.querySelector('[data-part=plan-workflow-graph] svg'),
                    links: [...c.querySelectorAll('[data-part=plan-steps] a')].map(a => a.href),
                    intro: [...document.querySelectorAll('[data-part=agent-conversation] p.dim')].map(p => p.innerText)
                      .filter(t => /^Runs on |^On your project/.test(t)),
                    blocked: document.getElementById('plan-blocked').hidden}""")
        _shot(page, "host-plan-desktop.png")
        page.size(390, 844)
        phone = page.js("return [document.documentElement.scrollWidth, innerWidth]")
        page.size(1280, 900)
        page.js("document.getElementById('plan-start').click();"
                " await until(() => document.querySelector('[data-part=run-strip]:not([hidden])')"
                " && document.querySelector('#plan-card [data-part=plan-started]'), 30000); return 1")
        run = page.js("""return {hash: location.hash, strip: document.querySelector('[data-part=run-strip]').innerText,
            title: document.getElementById('title').textContent}""")
        record = page.js("return document.querySelector('#plan-card [data-part=plan-runs]').innerText")
        # Open the run: its Workflow beside the chat, in the same conversation.
        page.js("document.querySelector('#plan-card [data-part=plan-started-open]').click();"
                " await until(() => document.querySelector('[data-part=run-side]:not([hidden]) [data-part=entry-run-workflow]:not([hidden])'), 20000); return 1")
        opened = page.js("return location.hash")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert made and made[0].kw["provider"] and made[0].kw["model"] == "claude-opus-5-5", made[0].kw
    for k in ("Proposed plan", "Goal", "Fix the login bug", "Steps", "Superpowers", "gitleaks",
              "Workflow", "Start run", "Alternative:"):
        assert k in card["text"], (k, card["text"])
    for k in ("Resources", "Spending limit", "Adjust plan", "Where it runs", "What it works on",
              "Usually"):
        assert k not in card["text"], (k, card["text"])
    assert card["start"] is False and card["blocked"] and card["forms"] == 0 and not card["gone"]
    # One document: goal and steps, then the workflow with its graph, then how it runs, then Start.
    order = [p for p in card["parts"] if p in ("plan-workflow", "plan-setup", "plan-acts")]
    assert order == ["plan-workflow", "plan-setup", "plan-acts"], card["parts"]
    assert card["graph"] and card["setup"] == ("claude-opus-5-5 on Claude plan · This PC · works on a "
                                               "copy of your project · up to $5.00"), card["setup"]
    assert any("github.com" in h for h in card["links"]) and card["intro"] == []
    assert phone[0] <= phone[1] + 1, phone
    assert len(started) == 1 and started[0][started[0].index("--model") + 1] == ref
    # The run lives in the conversation: its strip at the top, the plan's record of it.
    assert run["hash"].startswith("#planner/planner-") and run["strip"], run
    assert "Started host-" in record and "Open the run" in record
    assert opened.endswith("/workflow"), opened


# ---- A licence answer remembered for the project

# A plan whose licence check an answer remembered for the conversation's project satisfies (What-If
# Oracle, free for non-commercial use only) says so on one quiet line, "Non-commercial use of
# What-If Oracle confirmed for thesis.", with Forget; Start does not wait for the licence. Forget
# forgets it (the project's memory), and the card then waits for Haskap to ask again. Desktop and
# 390 wide, light and dark, nothing wider than the page.
def test_a_remembered_licence_answer_is_shown_with_forget(world, tmp_path, monkeypatch):
    from harness.entries import install
    from harness.haskap_agents import licence_memory, planner
    from harness.ui import host_runs
    from tests.haskap_agents.test_haskap_agents import CLAUDE as REF
    from tests.haskap_agents.test_haskap_agents import TASK, opener
    from tests.support.browser import Page

    monkeypatch.setattr(install, "installed", lambda entry: tmp_path)
    monkeypatch.setattr(host_runs, "connections_for", lambda m: [
        {"ref": REF, "route": "claude-code", "route_name": "Claude", "model": "claude-haiku-5-5",
         "connection": "claude_sub", "connection_name": "Claude plan", "works": True, "why": ""}])
    project = tmp_path / "thesis"
    project.mkdir()
    proj = {"path": str(project), "name": "thesis"}
    licence_memory.remember(str(project), "what-if-oracle", "non-commercial",
                            "Yes, and remember for thesis")
    plan = {**TASK, "plan": [{"entry": "what-if-oracle", "does": "imagine what could go wrong"}],
            "alternatives": []}
    op, made = opener([[("call", "propose_task", plan), ("text", "Here is a plan.")]])
    conv = planner.create("Stress-test my thesis plan", REF, project=proj)
    v = planner.first_turn(conv, op)
    assert not made[0].results[0]["isError"] and v["task"]["version"] == 1, made[0].results
    line = "[data-part=plan-licence-remembered][data-entry=what-if-oracle]"
    seen = f"""const c = document.getElementById('plan-card'), l = c.querySelector('{line}');
      const b = document.getElementById('plan-blocked');
      return {{line: l ? l.innerText : '', forget: !!(l && l.querySelector('[data-part=plan-licence-forget]')),
              blocked: b.hidden ? '' : b.innerText, wide: document.documentElement.scrollWidth, win: innerWidth}}"""
    page = Page(tmp_path / "chrome-licence", width=1440, height=900)
    try:
        signin.open_signed_in(page, world, f"/#planner/{v['id']}")
        page.js(f"await until(() => document.querySelector('#plan-card {line}'), 60000);"
                " await new Promise(r => setTimeout(r, 500)); return 1", timeout=90)
        got = page.js(seen)
        assert got["line"] == "Non-commercial use of What-If Oracle confirmed for thesis. Forget", got
        assert got["forget"] and "licence" not in got["blocked"].lower(), got
        for scheme in ("light", "dark"):
            page.call("Emulation.setEmulatedMedia",
                      features=[{"name": "prefers-color-scheme", "value": scheme}])
            for size, (w, h) in SIZES.items():
                page.size(w, h)
                page.js(f"document.querySelector('#plan-card {line}').scrollIntoView({{block: 'center'}});"
                        " await new Promise(r => setTimeout(r, 300)); return 1")
                at = page.js(seen)
                assert at["line"].startswith("Non-commercial use of What-If Oracle"), (size, scheme, at)
                assert at["wide"] <= at["win"] + 1, (size, scheme, at)
                if SHOTS.name:
                    page.shot(SHOTS / f"licence-remembered-{size}-{scheme}.png")
        page.call("Emulation.setEmulatedMedia",
                  features=[{"name": "prefers-color-scheme", "value": "light"}])
        page.size(1440, 900)
        # Forget: the project's answer is forgotten, the line goes and Start waits for Haskap to ask.
        page.click(f"#plan-card {line} [data-part=plan-licence-forget]")
        page.js("await until(() => document.querySelector('#plan-card #plan-start')"
                f" && !document.querySelector('#plan-card {line}'), 30000); return 1")
        after = page.js(seen)
        assert after["line"] == "" and "Haskap has not asked whether this work is within it" \
            in after["blocked"], after
        assert page.js("return document.getElementById('plan-start').disabled")
        assert licence_memory.remembered(str(project), "what-if-oracle") is None
        if SHOTS.name:
            page.js("document.getElementById('plan-blocked').scrollIntoView({block: 'center'});"
                    " return 1")
            page.shot(SHOTS / "licence-forgotten-desktop-light.png")
        assert not page.errors, page.errors
    finally:
        page.close()
