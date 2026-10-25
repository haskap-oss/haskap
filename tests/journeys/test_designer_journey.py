# tests/journeys/test_designer_journey.py
# Purpose: Workflow creation in a conversation with Designer, through the real UI in Chrome: Create workflow, a question, a proposal checked before it is shown, the embedded graph navigated, Request changes, Approve, Use in a new task, and Change in chat.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Real: the UI server and its pages in headless Chrome (Workflows, the conversation, the graph
# renderer, My workflows), the sandboxed `harness spec-turn` child for each of Designer's turns,
# the plan broker and the pinned Codex runtime, Haskap's check of each proposal
# (harness.workflow.designer.check: custom_workflows.validate), the conversation's request
# ledger and the custom workflow store. Stand-in: the ChatGPT plan's Responses API
# (tests/support/planner_world.py), whose answers are Designer's, scripted in order; nothing is
# a model's reasoning. HASKAP_TEST_SHOTS names a directory for screenshots
# (designer/*-standin.png, desktop 1440x900 and phone 390x844).

from __future__ import annotations

import json

import pytest

from harness.runtime import confine, sandbox
from tests.support import signin
from tests.support.browser import CHROME
from tests.support.shots import shots_folder

CAN, WHY = sandbox.available()
SHOTS = shots_folder("designer")
CHATGPT = {"route": "chatgpt", "model": "openai/gpt-5.6-terra"}


# Returns: One step of Designer's answer with every field present.
def _step(sid: str, agent: str, **more) -> dict:
    return {"type": "agent", "id": sid, "agent": agent, "label": "", "do": "work",
            "assignment": "", "inputs": [], "outputs": [], "needs_images": False, "of": "",
            "revisions": 1, "with_step": "", "when": "", "repeat": None, "workflow": "",
            "purpose": "", "roles": [], **more}


# Returns: Designer's proposal of steps, named name.
def _proposal(*steps: dict, name: str = "Build and review") -> dict:
    return {"name": name, "description": "A builder makes the change; a design review checks it.",
            "steps": list(steps), "web_research": "default", "project_context": "default"}


BUILD = _step("s1", "builder", label="Build the change",
              assignment="Make the change the task asks for, with a test.",
              outputs=[{"kind": "candidate", "path": ""}])


# Returns: The review step, sending the work back at most `rounds` times.
def _review(rounds: int) -> dict:
    return _step("s2", "reviewer-architecture", label="Review the design", do="review", of="s1",
                 revisions=rounds, assignment="Check the change's design against the task.",
                 inputs=[{"kind": "candidate", "from_step": "s1"}])


# Takes a desktop and a phone screenshot named `name` when HASKAP_TEST_SHOTS is set, with the
# conversation or page scrolled so that `target` starts at its top (`end`: its end at the bottom).
def _shot(page, name: str, target: str = "", end: bool = False) -> None:
    if not SHOTS.name:
        return
    for w, h, tag in ((1440, 900, "desktop"), (390, 844, "phone")):
        page.size(w, h)
        if target:
            page.js(f"""const e = document.querySelector({json.dumps(target)}), c = document.getElementById('chat');
                if (e && c) {{ const r = e.getBoundingClientRect(), b = c.getBoundingClientRect();
                  c.scrollTop += {'r.bottom - b.bottom + 8' if end else 'r.top - b.top - 8'}; }}
                await new Promise(r => setTimeout(r, 400)); return 1""")
        page.shot(SHOTS / f"{name}-{tag}-standin.png")
    page.size(1440, 900)


# Where the first proposal's graph cards are against its canvas: {nodes, ids, out (the ids of cards
# not wholly inside the canvas), fit (the graph's fit mark), zoom, more (the edges with more),
# name (the smallest name of the workflow's own steps as drawn, in px)}.
FITTED = """const host = document.querySelector('#designer-proposal-1 .g-host'), r = host.querySelector('svg').getBoundingClientRect();
  const nodes = [...host.querySelectorAll('.g-node[data-node]')], k = +(host.dataset.zoom || 0);
  const names = [...host.querySelectorAll('.g-node[data-node^="state:agent-steps:s"] .g-title')].map(t => parseFloat(getComputedStyle(t).fontSize) * k);
  return {nodes: nodes.length, ids: nodes.map(n => n.dataset.node), fit: host.dataset.fit || '', zoom: k, more: host.dataset.more || '', name: Math.min(...names),
          out: nodes.filter(n => { const b = n.getBoundingClientRect();
            return b.left < r.left - 1 || b.right > r.right + 1 || b.top < r.top - 1 || b.bottom > r.bottom + 1; }).map(n => n.dataset.node)}"""


# Sends text in the conversation as a person does (the message box, then Send) and waits until
# Designer's turn is over.
def _send(page, text: str) -> None:
    page.click("#input")
    page.type(text)
    page.click("#send")
    page.js("await until(() => document.querySelector('#thread [data-part=message][data-who=agent][data-state=working]'), 30000).catch(() => 1);"
            " await until(() => !document.querySelector('#thread [data-part=message][data-who=agent][data-state=working]')"
            " && document.getElementById('send').dataset.mode === 'send', 240000); return 1", timeout=300)


# Provides `plan_ui_for(route)`, the real UI on that subscription plan's stand-ins; stopped after.
@pytest.fixture
def plan_ui_for(tmp_path, monkeypatch):
    from tests.support.planner_world import plan_ui_factory

    yield from plan_ui_factory(tmp_path, monkeypatch)


# Applies the marks of a journey on the pinned Codex runtime in the sandbox, in Chrome.
def _on_codex(fn):
    from tests.support.plan_standin import needs_codex

    for m in (pytest.mark.slow, pytest.mark.toolchain, needs_codex(),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6"),
              pytest.mark.skipif(CHROME is None, reason="no Chrome here")):
        fn = m(fn)
    return fn


# Journey D: Create workflow opens a conversation with Designer (no repository needed). Designer
# asks one question; to the answer it first proposes a workflow with an agent that does not
# exist: Haskap's check sends it back in the same turn, and no card for it ever appears on the
# page; the corrected proposal is shown under Designer's explanation with its graph. Selecting
# a step shows its agent, assignment, inputs and outputs; zoom changes the view. Request
# changes asks in the conversation; the new proposal replaces the first, which can no longer be
# approved. Approve saves exactly the shown workflow and offers Use in a new task. On My
# workflows, Change in chat opens a conversation that shows the saved workflow. Every answer is
# one request of the conversation on the plan; nothing runs.
@_on_codex
def test_journey_d_designer_creates_a_workflow_in_chat(plan_ui_for, tmp_path):
    from harness.runtime import agent_profiles as ap
    from harness.subscription import planning_requests
    from harness.workflow import custom_workflows as cw
    from harness.workflow import designer
    from tests.support.browser import Page
    from tests.support.plan_standin import fill
    from tests.support.standin_responses import text

    ui, plan = plan_ui_for("chatgpt")
    ui["state"].target_override = None
    ap.save(designer.PROFILE, CHATGPT, [])
    bad = _proposal(BUILD, _step("s2", "Data Wizard", label="Review the design", do="review",
                                 of="s1"))
    answers = [
        {"reply": "Who should check the change, and how many times may it go back?",
         "proposal": None},
        {"reply": "It builds, then a wizard reviews.", "proposal": bad},
        {"reply": "This workflow is for changes that need a design check. The Builder makes "
                  "the change with a test; the Architecture reviewer checks it against the task and "
                  "may send it back twice.", "proposal": _proposal(BUILD, _review(2))},
        {"reply": "Now the review may send the work back three times, and the workflow is "
                  "called Careful build.",
         "proposal": _proposal(BUILD, _review(3), name="Careful build")},
        {"reply": "What should change in Careful build?", "proposal": None}]
    seen: list[dict] = []

    # The stand-in Designer: the next answer, in the request's own schema.
    def answer(body, n):
        schema = ((body.get("text") or {}).get("format") or {}).get("schema") or {}
        if "proposal" not in (schema.get("properties") or {}):
            return {"status": 400, "error": {"code": "unscripted", "message": "not Designer"}}
        seen.append(body)
        return text(json.dumps(fill(answers[len(seen) - 1], schema)))

    plan.api.script = answer
    page = Page(tmp_path / "chrome", width=1440, height=900)
    out: dict = {}
    try:
        signin.open_signed_in(page, ui, "/#workflows", session=ui["session"])
        page.click("#workflow-create")
        out["new"] = page.js("""await until(() => document.getElementById('new-designer'), 30000);
            // Every proposal card the page ever shows, as it is added.
            window.__cards = [];
            new MutationObserver(() => { for (const c of document.querySelectorAll('[data-part=designer-proposal]'))
              if (!window.__cards.includes(c.innerText)) window.__cards.push(c.innerText); })
              .observe(document.body, {childList: true, subtree: true, characterData: true});
            return {said: document.getElementById('new-designer').innerText, send: document.getElementById('send').disabled,
                    placeholder: document.getElementById('input').placeholder}""")
        _shot(page, "d1-create-workflow")
        _send(page, "A workflow for changes that need a design check.")
        out["asked"] = page.js("""const m = [...document.querySelectorAll('#thread [data-part=message][data-who=agent]')].pop();
            return {who: m.querySelector('[data-part=author]').textContent, text: m.innerText, hash: location.hash}""")
        _send(page, "The architecture reviewer, at most twice.")
        page.js("await until(() => document.querySelector('#designer-proposal-1 .g-node[data-node]'), 60000); return 1", timeout=90)
        sid = page.js("return view.id")
        out["card"] = page.js("""const c = document.getElementById('designer-proposal-1');
            const m = c.previousElementSibling;
            return {text: c.innerText, state: c.dataset.state, explained: m.innerText,
                    buttons: [...c.querySelectorAll('[data-part=designer-proposal-actions] button')].map(b => b.textContent),
                    cards: document.querySelectorAll('[data-part=designer-proposal]').length}""")
        # The graph's first view in the card, on a desktop and on a phone.
        out["fitted"] = [page.js(FITTED)]
        page.size(390, 844)
        out["fitted"].append(page.js("await new Promise(r => setTimeout(r, 600));" + FITTED))
        page.size(1440, 900)
        page.js("await new Promise(r => setTimeout(r, 600)); return 1")
        out["footer"] = page.js("return document.getElementById('planning-requests').innerText")
        _shot(page, "d2-proposal-first-view", "#designer-proposal-1")
        # The graph: select the review step; zoom in.
        node = "#designer-proposal-1 .g-node[data-node='state:agent-steps:s2']"
        page.click(node)
        out["details"] = page.js("""const p = await until(() => { const x = document.querySelector('#designer-proposal-1 [data-part=graph-details]'); return x && !x.hidden && x; }, 30000);
            const f = k => (p.querySelector('[data-part=' + k + ']') || {}).textContent || '';
            return {title: p.querySelector('h3').textContent, agent: f('graph-step-agent'), assignment: f('graph-assignment'),
                    takes: f('graph-takes'), makes: f('graph-makes'), note: f('graph-detail-note')}""")
        _shot(page, "d2-proposal-step-selected", "#designer-proposal-1")
        out["zoom"] = page.js("""const vp = document.querySelector('#designer-proposal-1 .g-canvas svg g[transform]');
            const before = vp.getAttribute('transform');
            document.querySelector('#designer-proposal-1 [id$=graph-zoom-in]').click();
            await new Promise(r => setTimeout(r, 400));
            return [before, vp.getAttribute('transform')]""")
        page.click("#designer-change-1")
        out["change_focus"] = page.js("return [document.activeElement.id, document.getElementById('input').placeholder]")
        _send(page, "Let it send the work back three times, and call it Careful build.")
        page.js("await until(() => document.querySelector('#designer-proposal-2 .g-node[data-node]'), 60000); return 1", timeout=90)
        out["replaced"] = page.js("""const c = document.getElementById('designer-proposal-1');
            return {state: c.dataset.state, buttons: [...c.querySelectorAll('button')].filter(b => !b.closest('.g-host')).map(b => b.textContent),
                    chip: c.querySelector('[data-part=designer-proposal-state]').textContent}""")
        view = page.js(f"return await api('/api/session/{sid}')")
        shown = view["designer"]["proposals"][1]
        page.click("#designer-approve-2")
        out["saved"] = page.js("""await until(() => document.getElementById('designer-saved-2'), 30000);
            const c = document.getElementById('designer-proposal-2');
            return {said: document.getElementById('designer-saved-2').textContent, chip: c.querySelector('[data-part=designer-proposal-state]').textContent,
                    use: !!document.getElementById('designer-use-2')}""")
        _shot(page, "d3-approved", "#designer-proposal-2", end=True)
        # The sidebar row says the workflow is saved; it no longer waits for the person.
        out["row"] = page.js(f"""const r = await until(() => {{ const a = document.querySelector('#list a.conv[data-id="{sid}"]');
              return a && a.innerText.includes('Workflow saved') && a; }}, 30000).catch(() => null);
            return {{row: r ? r.innerText : '', needs: [...document.querySelectorAll('[data-part=waiting] a.conv')].map(a => a.dataset.id)}}""")
        wid = view["designer"]["workflow_id"] or page.js(f"return (await api('/api/session/{sid}')).designer.workflow_id")
        # My workflows: the saved workflow, then Change in chat.
        page.click("#designer-open-mine-2")
        page.js(f"await until(() => document.getElementById('mywf-chat-{wid}'), 30000); return 1")
        _shot(page, "d4-my-workflows", f"#mywf-{wid}")
        page.click(f"#mywf-chat-{wid}")
        out["change_new"] = page.js("return (await until(() => document.getElementById('new-designer'), 30000)).innerText")
        _send(page, "Add a documentation step.")
        out["base"] = page.js("""const b = await until(() => document.querySelector('#designer-base .g-node[data-node]') && document.getElementById('designer-base'), 60000);
            return b.innerText""", timeout=90)
        _shot(page, "d5-change-in-chat", "#designer-base")
        out["cards_seen"] = page.js("return window.__cards || []")
        out["errors"] = list(page.errors)
    finally:
        page.close()

    assert out["errors"] == [], out["errors"]
    assert "Designer · New workflow" in out["new"]["said"] and not out["new"]["send"], out["new"]
    assert out["asked"]["who"] == "Designer" and "how many times" in out["asked"]["text"], out["asked"]
    assert out["asked"]["hash"].startswith("#session/"), out["asked"]
    # Only the checked proposal reached the page; the one Haskap sent back never did.
    card = out["card"]
    assert card["cards"] == 1 and card["state"] == "proposed", card
    assert card["buttons"] == ["Approve", "Request changes"], card
    assert "for changes that need a design check" in card["explained"], card
    assert "Build the change, reviewed by Review the design" in card["text"], card
    assert not [c for c in out["cards_seen"] if "Data Wizard" in c or "wizard" in c.lower()], out["cards_seen"]
    assert out["details"]["title"] == "Review the design", out["details"]
    assert out["details"]["agent"] == "Architecture reviewer", out["details"]
    assert out["details"]["assignment"] == "Check the change's design against the task.", out["details"]
    assert "from step 1 (Build the change)" in out["details"]["takes"], out["details"]
    assert out["details"]["makes"] == "review findings", out["details"]
    # The step's moves in its own words: never the engine's conditions or state ids.
    assert out["details"]["note"] == (
        "Sends the work back to Build the change when it asks for changes, at most 2 times. When "
        "it accepts, the work goes on to Haskap's final checks. Stops if it is blocked or fails."), out["details"]
    # The proposal's graph is its workflow view and opens on its own steps: both whole in the
    # card's canvas, each name at 11 px or more; what it uses is above them, one move away;
    # Haskap's frame (your approval) is not in it. On a phone it opens readable on the first
    # step, the rest one move away.
    desk, phone = out["fitted"]
    steps = ["state:agent-steps:s1", "state:agent-steps:s2"]
    assert desk["nodes"] >= 4 and desk["fit"] == "work" and desk["name"] >= 11 - 0.05, desk
    assert not set(steps) & set(desk["out"]) and "step:approve" not in desk["ids"], desk
    assert phone["zoom"] >= 0.99 and "state:agent-steps:s1" not in phone["out"], phone
    assert "right" in phone["more"].split(), phone
    # The conversation's request line names Designer, not the Task Planner.
    assert out["footer"].startswith("Designer: 3 of ") and "Planning" not in out["footer"], out["footer"]
    assert out["zoom"][0] != out["zoom"][1], out["zoom"]
    assert out["change_focus"] == ["input", "What should change in Build and review?"], out
    assert out["replaced"] == {"state": "superseded", "buttons": [], "chip": "Replaced"}, out["replaced"]
    assert out["saved"]["chip"] == "Saved" and out["saved"]["use"], out["saved"]
    assert "Careful build is saved in My workflows." == out["saved"]["said"], out["saved"]
    assert "Designer · Workflow saved" in out["row"]["row"] and sid not in out["row"]["needs"], out["row"]
    # Approve saved exactly the shown record.
    assert cw.get(wid).body() == shown["record"] and cw.get(wid).stages[1].revisions == 3
    assert "Designer · Change Careful build" in out["change_new"], out["change_new"]
    assert "Changing Careful build (version 1)" in out["base"], out["base"]
    # Five answers, five requests of the conversations on the plan, and nothing else.
    assert len(seen) == 5
    assert len([r for r in plan.api.requests if r["path"].endswith("/responses")]) == 5
    assert planning_requests.usage(ui["state"].tickets_root, sid)["used"] == 4
    assert not ui["state"].started
