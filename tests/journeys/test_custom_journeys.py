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
