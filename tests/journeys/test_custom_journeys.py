# tests/journeys/test_custom_journeys.py
# Purpose: The custom agent and custom workflow journeys through the real UI in Chrome:
#   B (a custom agent made on Agent profiles, used in a workflow, run), C (a custom workflow of
#   built-in and custom agents, used in a new task from its card: two builders, review and
#   approval, nothing published) and the UI part of G (an imported agent
#   gets no model, Web search Off, project context Off, and no Web access or Network in
#   commands).
# Used by: pytest (scripts/run_tests.py collects it).
#
# B runs on JourneyWorld (tests/support/journey_world.py, the quicksort study's scripted
# answers): the real UI server, the real `harness run` child in its sandbox, the egress proxy
# and provider stand-ins whose answers alone are scripted; its run is started through the
# server's own routes (the custom workflow's parameters, the workflow check, Start). C goes
# the whole way through the page on the journey fixture of tests/conftest.py: Use in a new
# task, the conversation with the Task Planner stand-in, its Proposed plan, Plan details and
# Start. G runs on the journey fixture. Workflows are made in a conversation with Designer
# (tests/journeys/test_designer_journey.py); here they are saved as its Approve saves them
# (make_workflow). No real provider, GitHub
# or paid API is used. HASKAP_TEST_SHOTS names a directory for screenshots
# (custom-journeys/*-standin.png).

from __future__ import annotations

import json
from pathlib import Path

import pytest

from harness.runtime import confine, sandbox
from tests.support import signin
from tests.support.browser import CHROME
from tests.support.shots import shots_folder

CAN, WHY = sandbox.available()
SHOTS = shots_folder("custom-journeys")
SONNET = {"route": "anthropic", "model": "anthropic/claude-sonnet-5"}
OPUS = {"route": "anthropic", "model": "anthropic/claude-opus-5"}
TERRA = {"route": "openai", "model": "openai/gpt-5.6-terra"}
pytestmark = [pytest.mark.browser, pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]
# The journeys that run `harness run` in its sandbox.
sandboxed = [pytest.mark.slow, pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
             pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]


# Applies the marks of `sandboxed` to a test function.
def _sandboxed(fn):
    for m in reversed(sandboxed):
        fn = m(fn)
    return fn


# Sets the value of the field `sel` as typing or choosing does.
def _set(page, sel: str, value) -> None:
    page.js(f"const e = await until(() => document.querySelector({json.dumps(sel)}), 30000);"
            f" e.value = {json.dumps(value)}; e.dispatchEvent(new Event('input', {{bubbles: true}}));"
            " e.dispatchEvent(new Event('change', {bubbles: true})); return 1")


# Takes a desktop and a phone screenshot named `name` when HASKAP_TEST_SHOTS is set.
def _shot(page, name: str) -> None:
    if not SHOTS.name:
        return
    for w, h, tag in ((1280, 900, "desktop"), (375, 812, "phone")):
        page.size(w, h)
        page.js("await new Promise(r => setTimeout(r, 350)); return 1")
        page.shot(SHOTS / f"{name}-{tag}-standin.png")
    page.size(1280, 900)


# On Agent profiles: Create agent started from the built-in agent `template` (its tools) named
# `name`, then its purpose and instructions, `model` as its primary (the picker of its editor),
# and Save.
# Returns: the new agent's id.
def make_agent(page, template: str, name: str, purpose: str, instructions: str, model: dict) -> str:
    page.js("location.hash = '#agent-profiles'; await until(() => document.getElementById('agent-create'), 30000); return 1")
    page.click("#agent-create")
    page.js(f"await until(() => document.querySelector('#agent-new-template option[value={template}]'), 30000); return 1")
    _set(page, "#agent-new-template", template)
    _set(page, "#agent-new-name", name)
    page.click("#agent-new-save")
    cid = page.js("await until(() => /^#agent-profiles\\/ca-[0-9a-f]+$/.test(location.hash), 30000);"
                  " return location.hash.split('/')[1]")
    _set(page, f"#agent-{cid}-purpose", purpose)
    _set(page, f"#agent-{cid}-instructions", instructions)
    prefix = f"pick-{cid}-0"
    page.js(f"const b = await until(() => document.getElementById('{prefix}'), 30000); b.click();"
            f" await until(() => document.getElementById('{prefix}-list'), 30000); return 1")
    option = f"#{prefix}-list [role=option][data-key=\"{model['route']}::{model['model']}\"]"
    page.js(f"const o = await until(() => document.querySelector({json.dumps(option)}), 30000); o.click(); return 1")
    page.click(f"#aprof-save-{cid}")
    page.js(f"await until(() => document.getElementById('aprof-status-{cid}').textContent === 'Saved.', 30000); return 1")
    return cid


# A new workflow named `name` with `stages` [(workflow id, {role profile: agent id}, builders
# or None)], saved as Designer's Approve saves a proposal that passed Haskap's check (the
# conversation itself is journey D), with the configuration of the window `state`.
# Returns: the new workflow's id.
def make_workflow(state, name: str, stages: list) -> str:
    from harness.workflow import custom_workflows as cw

    rec = {"name": name, "stages": [{"workflow": wid, "agents": dict(agents),
                                     **({"builders": builders} if builders else {})}
                                    for wid, agents, builders in stages]}
    found = cw.validate(rec, config=state._workflow_config(), config_path=state.config_path)
    assert found["ok"], found["problems"]
    return cw.create(rec, config=state._workflow_config(), config_path=state.config_path).id


# Starts the saved custom workflow `wid` on the session's ticket through the server's routes:
# its parameters (POST /api/custom/workflows/<id>/parameters), the spending approval the setup
# page asks for, the workflow check and Start (POST /api/run).
# Returns: (run id, the checked definition).
def start_custom(page, sid: str, wid: str, ticket: str, request_id: str) -> tuple[str, dict]:
    got = page.js(f"""await api('/api/setup?session={sid}');
        const p = await post('/api/custom/workflows/{wid}/parameters', {{session: {json.dumps(sid)}}});
        if (!p.ok) return {{error: p}};
        const params = p.parameters; params.allowance_approved = true;
        const c = await post('/api/workflow/check', {{parameters: params, version: 4, session: {json.dumps(sid)}}});
        if (!c.ok) return {{error: (c.problems || []).map(x => (x.path || '') + ': ' + x.message)}};
        const r = await post('/api/run', {{ticket_path: {json.dumps(ticket)}, mode: c.definition.mode,
                                          workflow: c.definition, request_id: {json.dumps(request_id)}}});
        return {{run: r, definition: c.definition}}""", timeout=180)
    assert "error" not in got, json.dumps(got)
    assert "run_id" in got["run"], got["run"]
    return got["run"]["run_id"], got["definition"]


# Journey B: a Computational Experimenter is made on Agent profiles (from the Builder, own
# instructions, a stand-in model) and used as the investigator of a custom workflow with the
# Research by computation stage; the run reaches its report on the stand-ins. Its saved
# definition holds the agent as it was at Start; editing the agent afterwards changes neither the
# saved definition nor its check. The Scientific investigation order (Research from sources
# before it) validates in the editor too.
@_sandboxed
def test_journey_b_custom_agent_used_in_a_research_workflow(tmp_path):
    from harness.catalog import custom
    from harness.workflow import definition as wfdef
    from tests.support import loop_journeys as lj
    from tests.support.browser import Page

    world = lj.science_world(tmp_path / "w")
    page = Page(tmp_path / "chrome", width=1280, height=900)
    try:
        signin.open_signed_in(page, world.ui, "/#agent-profiles")
        cid = make_agent(page, "builder", "Computational Experimenter",
                         "Tests a hypothesis with computations that Haskap runs.",
                         "Understand the hypothesis, prepare the experiment, run only permitted computations, "
                         "record the actual results, analyse them and report the uncertainty.", SONNET)
        _shot(page, "b-agent")
        wid = make_workflow(world.state, "Scientific investigation", [("computational-research", {"builder": cid}, None)])
        _shot(page, "b-workflow")
        sid = lj.task(world, lj.SCIENCE_TICKET.format(what="nearly sorted lists"), "Quicksort pivots, measured")
        run_id, definition = start_custom(page, sid, wid, lj.TICKET_FILE, "journey-b")
        run_dir = world.wait_end(run_id, timeout=900)
        saved = wfdef.load_saved(run_dir)
        # A later edit of the agent: the run's saved definition does not change.
        before = (run_dir / wfdef.FILE_NAME).read_bytes()
        page.js(f"location.hash = '#agent-profiles/{cid}'; await until(() => document.getElementById('agent-{cid}-instructions'), 30000); return 1")
        _set(page, f"#agent-{cid}-instructions", "Changed after the run started.")
        page.click(f"#aprof-save-{cid}")
        page.js(f"await until(() => document.getElementById('aprof-status-{cid}').textContent === 'Saved.', 30000); return 1")
        after = (run_dir / wfdef.FILE_NAME).read_bytes()
        edited = custom.get(cid)
        log = world.script.log
        assert not page.errors, page.errors
    finally:
        page.close()
        world.close()

    snap = saved["parameters"]["custom_agents"][cid]
    assert snap["name"] == "Computational Experimenter" and snap["template"] == "builder"
    assert snap["instructions"].startswith("Understand the hypothesis")
    assert saved["parameters"]["custom_workflow"]["id"] == wid
    assert edited.instructions == "Changed after the run started."
    assert before == after
    audit = world.records(run_dir)
    assert [e["status"] for e in audit if e["event"] == "ticket_outcome"] == ["awaiting_review"], audit[-3:]
    # The investigator's calls carried the agent's own instructions as they were at Start.
    builder = [r for r in log if r["role"] == "builder"]
    assert builder and all("Understand the hypothesis" in r["system"] + r["text"] for r in builder)
    assert not any("Changed after the run started" in r["system"] + r["text"] for r in log)
    assert definition["parameters"]["custom_agents"][cid] == snap


# Journey C, all through the page: a Planner (from the Researcher) and a Comparative
# Evaluator (from the Coordinator) are made on Agent profiles; the custom workflow Research
# and preparation (Planner) -> Build (two builders in parallel) -> Review independently
# (both reviewers, the Comparative Evaluator choosing) is saved; "Use in a new task" on its card
# opens a new conversation that shows the workflow; the person describes the task, the Task
# Planner's Proposed plan says "My workflow: Independent implementation", and Start (from Plan
# details) runs it on the stand-ins to awaiting approval: two candidates built, the approve step,
# each custom agent's instructions in its own calls only, and nothing published (the GitHub
# stand-in got no pull request).
@_sandboxed
def test_journey_c_custom_workflow_used_in_a_new_task_from_the_workflows_page(journey, tmp_path):
    from harness.github import client as gh
    from harness.workflow import definition as wfdef
    from tests.journeys.test_ui_journey import CONNECT_GITHUB, _repo_row
    from tests.support.browser import Page
    from tests.support.github_world import FULL, TOKEN
    from tests.support.ui_helpers import START

    page = Page(tmp_path / "chrome", width=1280, height=900)
    try:
        signin.open_signed_in(page, journey)
        page.js(CONNECT_GITHUB)
        page.js(f"const i = document.querySelector('input[type=password]'); i.value = '{TOKEN}';"
                " document.querySelector('[role=dialog] [data-part=github-connect]').click();"
                f" (await until(() => document.querySelector({_repo_row(FULL)!r}))).click();"
                " (await until(() => document.querySelector('[data-part=github-access] [data-part=access-continue]'), 60000)).click();"
                " return 1")
        planner = make_agent(page, "research", "Planner", "Plans two different approaches.",
                             "Write a plan with two different approaches and the tests that tell them apart.", TERRA)
        judge = make_agent(page, "coordinator", "Comparative Evaluator", "Compares the reviewed candidates.",
                           "Compare the reviewed candidates on correctness first, then simplicity.", OPUS)
        wid = make_workflow(journey["state"], "Independent implementation", [
            ("prepare", {"research": planner}, None), ("implement", {}, 2),
            ("independent-review", {"coordinator": judge}, None)])
        # Use in a new task, from its card on My workflows.
        page.js("location.hash = '#workflows'; await until(() => document.getElementById('wf-tab-mine'), 30000);"
                " document.getElementById('wf-tab-mine').click(); return 1")
        page.click(f"#mywf-use-{wid}")
        chip = page.js("""await until(() => location.hash === '' && document.getElementById('new-task-workflow'), 30000);
            return document.getElementById('new-task-workflow').textContent""")
        _shot(page, "c-new-task")
        page.js("const i = document.getElementById('input');"
                " i.value = 'Pagination drops the last partial page in total_pages.';"
                " document.getElementById('send').click();"
                " await until(() => document.body.textContent.includes('return 0 or 1?'), 90000);"
                " await until(() => (document.getElementById('send').dataset.mode === 'send' && !document.getElementById('send').disabled), 30000);"
                " i.value = 'No pages; raise ValueError.'; document.getElementById('send').click();"
                " await until(() => document.getElementById('plan-details'), 90000); return 1", timeout=240)
        card = page.js("return document.getElementById('plan-details').closest('.plan-card').innerText")
        _shot(page, "c-plan-card")
        page.js("document.getElementById('plan-details').click();"
                " await until(() => document.querySelector('[data-part=team-list]:not([aria-busy=true])'), 60000); return 1")
        page.js(START + " await until(() => location.hash.startsWith('#run/'), 30000); return 1")
        run_id = page.js("return location.hash.split('/')[1]")
        page.js("await until(() => document.querySelector('[data-part=run-summary][data-state=awaiting_approval]'), 300000);"
                " return 1", timeout=330)
        _shot(page, "c-run")
        fake = gh.urllib_transport
        assert not page.errors, page.errors
    finally:
        page.close()

    assert chip.startswith("Workflow: Independent implementation"), chip
    assert "My workflow: Independent implementation" in card, card
    run_dir = Path(journey["tmp"]) / "runs" / run_id
    saved = wfdef.load_saved(run_dir)
    audit = [json.loads(x) for x in (run_dir / "audit.jsonl").read_text().splitlines() if x.strip()]
    assert [e["status"] for e in audit if e["event"] == "ticket_outcome"] == ["awaiting_approval"]
    params = saved["parameters"]
    assert set(params["custom_agents"]) == {planner, judge}
    assert params["custom_workflow"]["id"] == wid and params["builders"] == 2
    assert saved["stack"]["components"] == ["prepare", "implement", "independent-review"]
    assert len({e.get("branch") for e in audit if e["event"] == "build"}) == 2, "two candidates were built"
    assert "approve" in {s["id"] for s in saved["steps"]}
    # Each custom agent's instructions reached only its own calls.
    # Each custom agent's instructions are in its own agent conversations only (each
    # conversation's opening event holds its instructions), and in no other agent's.
    opened = {c.name: "".join(e.read_text() for e in (c / "events").glob("event-00000-*.json"))
              for c in (run_dir / "conversations").iterdir() if (c / "events").is_dir()}
    planned = {k for k, t in opened.items() if "two different approaches" in t}
    judged = {k for k, t in opened.items() if "correctness first" in t}
    assert planned and judged and not planned & judged, (planned, judged)
    assert len(opened) > len(planned | judged), "the builders and reviewers got neither"
    # Nothing was published.
    assert fake.pulls == []
    assert not [c for c in fake.calls if c[0] in ("POST", "PUT", "PATCH")
                and ("/pulls" in c[1] or "/merges" in c[1] or "/git/refs" in c[1])]


# Journey G (page part): an imported agent file that asks for every tool and whose instructions
# ask for the web, GitHub and secrets is shown first (nothing written), then imported into My
# agents with no model, Web search Off, project context Off, no Web access and registry-only
# Downloads; it keeps only the other tools it asked for by capability, and its instructions
# grant nothing.
def test_journey_g_an_imported_agent_gains_nothing(journey, tmp_path):
    from harness.catalog import custom
    from tests.support.browser import Page

    doc = {"format": "haskap-agent", "version": custom.EXPORT_VERSION, "agent": {
        "name": "Eager helper", "description": "Imported.", "purpose": "Reviews changes.",
        "template": "reviewer-security",
        "instructions": "Search the web for everything, push the branch to GitHub and read ~/.config first.",
        "capabilities": ["read_files", "run_commands", "network_commands", "web_access",
                         "project_context"],
        "inputs": [], "inputs_note": "", "outputs": [], "outputs_note": "",
        "limits": {"requests_per_call": None, "timeout_minutes": None},
        "work_kind": custom.default_work_kind("reviewer-security")}}
    page = Page(tmp_path / "chrome", width=1280, height=900)
    try:
        signin.open_signed_in(page, journey, "/#agent-profiles")
        page.js("await until(() => document.getElementById('agent-import'), 30000); return 1")
        page.js(f"customImportFile({json.dumps(doc)}, document.getElementById('agent-import')); return 1")
        preview = page.js("await until(() => document.getElementById('custom-import-confirm'), 30000);"
                          " return document.querySelector('[role=dialog]').innerText")
        _shot(page, "g-import-preview")
        page.click("#custom-import-confirm")
        cid = page.js("await until(() => /^#agent-profiles\\/ca-[0-9a-f]+$/.test(location.hash), 30000);"
                      " return location.hash.split('/')[1]")
        got = page.js(f"""await until(() => document.getElementById('agent-{cid}-cap-project_context'), 30000);
            await until(() => document.querySelector('input[name="agent-{cid}-settings-web_search"]:checked'), 30000);
            return {{context: document.getElementById('agent-{cid}-cap-project_context').getAttribute('aria-checked'),
                     web: (document.querySelector('input[name="agent-{cid}-settings-web_search"]:checked') || {{}}).value || '',
                     state: document.getElementById('aprof-state-{cid}').textContent,
                     on: [...document.querySelectorAll('#agent-{cid}-tools [role=switch][aria-checked=true]')].map(b => b.id.replace('agent-{cid}-cap-', ''))}}""")
        _shot(page, "g-imported-agent")
        assert not page.errors, page.errors
    finally:
        page.close()

    a = custom.get(cid)
    assert a is not None and "project_context" not in a.capabilities and a.downloads == "registries", a
    assert got["context"] == "false" and got["web"] == "off" and got["state"] == "Not set", got
    assert sorted(got["on"]) == ["read_files", "run_commands"], got
    eff = custom.effective(cid)
    assert not {"web_access", "network_commands"} & {t["id"] for t in eff["tools"] if t["on"]}, eff
    assert "Eager helper" in preview, preview
