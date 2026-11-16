# tests/ui/test_stack_ui.py
# Purpose: Checks the composable-workflow stack editor and the plan graph preview on the
#   team page, in Chrome.
# Used by: pytest (scripts/run_tests.py collects it); imported by
#   tests/ui/test_blueprint_previews.py (GPT, SONNET, ZERO, _model_requests, _page,
#   _task, world), tests/ui/test_diagnose_repair_preview.py (ZERO, _model_requests,
#   _page, _task, world), tests/ui/test_execution_limits_ui.py (_page, world),
#   tests/ui/test_loop_compose_previews.py (ZERO, _model_requests, _rows, world),
#   tests/ui/test_loop_previews.py (GPT, SONNET, ZERO, _model_requests, _page, _rows,
#   _task, world), tests/ui/test_phone_layout.py (_task, world),
#   tests/ui/test_process_preview.py (ZERO, _model_requests, world),
#   tests/ui/test_request_allowance_ui.py (_page, _task, world),
#   tests/ui/test_request_budget_ui.py (world), tests/ui/test_settings_notice_ui.py (_page,
#   world), tests/ui/test_setup_plan_said.py (_page, world), tests/ui/test_workflow_sections_ui.py (SIZES, ZERO, _model_requests, _page,
#   _task, _wait_rows, world).
#
# The team page shows the task's workflow as a stack of components that a person adds,
# removes and reorders before Start. An order that cannot run is explained beside the
# component and not applied (the team keeps the last stack that can run); one that can
# is applied and the team follows it. "View plan graph" draws the stacked plan before
# Start: branches (the revision round, the escalation), the hierarchy (a Lead Builder's
# helpers) and each agent's selected model, all as planned. The Workflows page's "View
# graph" for every blueprint is checked in tests/ui/test_blueprint_previews.py.
# Previews and edits send no model request: a counting stand-in replaces every
# provider's API (harness.runtime.proxy.UPSTREAM), litellm's entry points are counted in
# this process, the journey's provider stand-in records every request it gets, and no
# run is started. All of them stay at zero.
# The connections are SIMULATED (accounts.routes answers from a fixed state: Claude
# subscription and ChatGPT plan connected). HASKAP_TEST_SHOTS names a directory for
# screenshots (the phone layout is tests/ui/test_phone_layout.py).

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from harness.decide import spec_session
from harness.runtime import agent_profiles as ap
from tests.support import signin
from tests.support import team_world as tw
from tests.support.browser import CHROME
from tests.support.shots import shots_folder

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

SHOTS = shots_folder("stack-ui")
SIZES = {"desktop": (1440, 900), "phone": (390, 844)}
GPT = {"route": "chatgpt", "model": "openai/gpt-6.1-sol"}
CLAUDE = {"route": "claude-code", "model": "anthropic/claude-opus-5-5"}
SONNET = {"route": "claude-code", "model": "anthropic/claude-sonnet-5"}
# Builders on the ChatGPT plan, reviewers on the Claude subscription (another
# family), the checks that read screenshots on Claude.
PROFILES = {"research": SONNET, "builder": GPT, "lead-builder": GPT, "builder-helper": GPT,
            "test-engineer": GPT, "reviewer-security": CLAUDE, "reviewer-architecture": SONNET,
            "coordinator": SONNET, "dependency-check": SONNET, "escalation": SONNET,
            "browser-acceptance": CLAUDE, "visual-inspector": CLAUDE,
            # The Documentation role, on the builders' side.
            "documentation": GPT}
STACK = ["prepare", "test-design", "implement-delegated", "browser-validation", "independent-review"]
# The rows its Workflow box shows: the workflows (an option's add-on part has none).
SHOWN = ["prepare", "implement-delegated", "browser-validation", "independent-review"]
TICKET = ("# T-1: Add export.\n\n<!-- haskap-ticket v2 -->\n"
          "<!-- written 2026-01-01 00:00:00Z by spec -->\n\n## Problem\n\nNo export.\n\n"
          "## Expected files\n\n- src/export.py\n- tests/test_export.py\n\n"
          "## Definition of done\n\n1. Export writes a CSV. 2. The suite passes.\n\n"
          "## Notes\n\n(none)\n")


# HTTP handler standing in for every provider API: records each request on server.hits
# and answers 500.
class _Counter(BaseHTTPRequestHandler):
    # Records the method and path, then answers 500 with no body.
    def _any(self):
        self.server.hits.append((self.command, self.path))
        self.send_response(500)
        self.end_headers()

    do_GET = do_POST = do_PUT = _any

    # Silences the default request logging.
    def log_message(self, *a):
        pass


# Counts model requests made since the world was set up.
# Returns: a dict of the upstream stand-in hits, litellm calls, provider stand-in model
# requests and started runs (compare with ZERO).
def _model_requests(world) -> dict:
    seen = [r for r in world["isolation"]["provider_standin"].seen
            if any(k in r["path"] for k in ("messages", "completions", "responses"))]
    return {"upstream": len(world["counter"].hits), "litellm": world["litellm"][0],
            "provider_standin": len(seen) - world["seen0"], "runs": len(world["state"].started)}


ZERO = {"upstream": 0, "litellm": 0, "provider_standin": 0, "runs": 0}


# The journey world with every agent profile saved (builders on the ChatGPT plan,
# reviewers on the Claude subscription), the provider upstreams pointed at a counting
# stand-in and litellm's entry points counted.
# Returns: yields the journey dict plus the counter server, the litellm call count and
# the provider stand-in's starting count; stops the counter server afterwards.
@pytest.fixture
def world(journey, monkeypatch):
    import litellm

    from harness.runtime import proxy

    for d in ap.PROFILES:
        ap.clear(d.id)
    tw.routes(monkeypatch, connected=("claude-code", "chatgpt"))
    for pid, s in PROFILES.items():
        ap.save(pid, s, [])
    counter = ThreadingHTTPServer(("127.0.0.1", 0), _Counter)
    counter.hits = []
    threading.Thread(target=counter.serve_forever, daemon=True).start()
    for k in list(proxy.UPSTREAM):
        monkeypatch.setitem(proxy.UPSTREAM, k, f"http://127.0.0.1:{counter.server_address[1]}")
    calls = [0]

    # Wraps a litellm entry point so each call is counted in calls.
    def counted(real):
        # Counts the call, then calls the real entry point.
        def f(*a, **kw):
            calls[0] += 1
            return real(*a, **kw)
        return f

    for name in ("completion", "acompletion", "responses", "aresponses"):
        if hasattr(litellm, name):
            monkeypatch.setattr(litellm, name, counted(getattr(litellm, name)))
    seen0 = len([r for r in journey["isolation"]["provider_standin"].seen
                 if any(k in r["path"] for k in ("messages", "completions", "responses"))])
    yield {**journey, "counter": counter, "litellm": calls, "seen0": seen0}
    counter.shutdown()
    counter.server_close()


# Writes the T-1 ticket and a ready Task Planner session recommending STACK (or
# recommendation).
# Returns: the session id.
def _task(ui, recommendation=None) -> str:
    tickets = Path(ui["state"].tickets_root)
    tickets.mkdir(parents=True, exist_ok=True)
    (tickets / "0001-T-1.md").write_text(TICKET)
    s = spec_session.Session(session_id=spec_session.new_session_id(), objective="add export",
                             status="ready", recommendation=recommendation or {
                                 "stack": STACK, "delegation": True,
                                 "explanation": "Tests first, a Lead Builder, a browser check."})
    s.ticket_path = str(tickets / "0001-T-1.md")
    spec_session.save(s, tickets)
    return s.session_id


# Opens a signed-in Chrome page of size size at path.
# Returns: the Page.
def _page(ui, tmp_path, size, path):
    from tests.support.browser import Page

    w, h = SIZES[size]
    page = Page(tmp_path / f"chrome-{size}", width=w, height=h)
    signin.open_signed_in(page, ui, path)
    return page


# Takes a screenshot named name, scrolled to selector when given, when HASKAP_TEST_SHOTS
# is set; does nothing otherwise.
def _shot(page, name, selector=None):
    if not SHOTS.name:
        return
    SHOTS.mkdir(parents=True, exist_ok=True)
    if selector:
        page.js(f"const e = document.querySelector({json.dumps(selector)}), c = document.getElementById('chat');"
                " if (e && c) c.scrollTop += e.getBoundingClientRect().top - c.getBoundingClientRect().top - 8;"
                " return 1")
    time.sleep(0.6)
    page.shot(SHOTS / name)


# Returns the stack editor's rows as dicts of component id, whether it is marked bad,
# and why.
def _rows(page):
    return page.js("""return [...document.querySelectorAll('#stack-editor .stack-row')].map(r => ({
        id: r.dataset.component, bad: r.dataset.bad === 'true',
        why: (r.querySelector('[data-part=stack-why]') || {}).innerText || ''}))""")


# Returns the agent ids in the team tree.
def _agents(page):
    return page.js("return [...document.querySelectorAll('li.agent-node')].map(li => li.dataset.agent)")


# Waits until the stack shown is ids and the team runs it (applied and resolved).
def _wait_rows(page, ids, timeout=90000):
    page.js(f"""await until(() => JSON.stringify([...document.querySelectorAll('#stack-editor .stack-row')]
        .map(r => r.dataset.component)) === {json.dumps(json.dumps(ids, separators=(",", ":")))}
        && document.querySelector('#stack-editor[data-state=applied]') && document.querySelector('ul.agent-tree')
        && !document.querySelector('ul.agent-tree[aria-busy=true]'), {timeout}); await new Promise(r => setTimeout(r, 300)); return 1""",
            timeout=timeout / 1000 + 30)


# Clicks the act button (up, down, remove) of the component's stack row.
def _click(page, component, act):
    page.js(f"document.querySelector('#stack-{component} button[data-act={act}]').click(); return 1")


# Returns: [[option id, checked or selected value]] of the component's stack row's options.
def _options(page, component):
    selector = (f"#stack-{component} [data-part=stack-options] input, "
                f"#stack-{component} [data-part=stack-options] select")
    return page.js(f"return [...document.querySelectorAll({json.dumps(selector)})]"
                   ".map(i => [i.dataset.option, i.tagName === 'SELECT' ? i.value : i.checked])")


# Changes an option's check box or select on the component's stack row.
def _option(page, component, option, value=""):
    page.js(f"const e = document.querySelector('#stack-{component} [data-option={option}]');"
            f"if (e.tagName === 'SELECT') {{ e.value = {json.dumps(value)};"
            " e.dispatchEvent(new Event('change', {bubbles: true})); } else e.click(); return 1")

