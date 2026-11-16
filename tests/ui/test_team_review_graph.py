# tests/ui/test_team_review_graph.py
# Purpose: Checks the setup page's "View graph": the exact run Start would start,
#   reviewed before Start.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Covers harness/ui/review_graph.py, harness/ui/page/teamgraph.js, openPlanGraph in
# harness/ui/page/stack.js and harness/ui/page/graph.js, in a real Chrome at desktop
# size and through the API.
# The graph is of the resolved definition the team on the page was drawn from: the stack
# in order, the agents with their configured helpers nested under their leads (a lead's
# helper that leads its own helper), each agent's models and connections in order as
# resolved (primary and backup, the one it begins on), the branches with the plan's own
# conditions, and what stops the start on the agent it concerns (an agent whose every
# connection is unavailable, one that begins on a backup, a reviewer that is not
# independent of the builders). Planned states only.
# Changing the stack while the graph is open redraws it in place (the same graph, the
# view kept) with a new digest.
# Start sends back the digest of what the page showed. A press made while an edit is
# still being answered is refused (the team now resolves to another plan) and starts
# nothing; reviewed again, Start starts the plan shown, and the run is given the digest
# to check as well (--reviewed-workflow-sha256, refused by the run itself when it
# differs).
# Opening, inspecting and exporting the graph send no model request and start nothing;
# the export is the whole graph at 300 DPI.
# The connections are SIMULATED (accounts.routes answers from a fixed state: Claude
# subscription and ChatGPT plan connected, Kimi Code and the GLM Coding Plan not).
# Requests are counted where every provider's API would be (proxy.UPSTREAM), at
# litellm's entry points and at the journey's provider stand-in, and runs are counted
# where the UI would launch one.
# HASKAP_TEST_SHOTS names a directory for screenshots (planned, stand-in setup).

from __future__ import annotations

import json
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from harness.decide import spec_session
from harness.runtime import agent_profiles as ap
from tests.support import signin
from tests.support import team_world as tw
from tests.support.shots import shots_folder

SHOTS = shots_folder("team-review-graph")
SIZES = {"desktop": (1440, 900), "phone": (390, 844)}
GPT = {"route": "chatgpt", "model": "openai/gpt-6.1-sol"}
GPT_B = {"route": "chatgpt", "model": "openai/gpt-5.6-terra"}
CLAUDE = {"route": "claude-code", "model": "anthropic/claude-opus-5-5"}
SONNET = {"route": "claude-code", "model": "anthropic/claude-sonnet-5"}
GLM_PLAN = {"route": "glm-coding", "model": "glm-coding/glm-5.3"}       # not connected here
KIMI_CODE = {"route": "kimi-code", "model": "kimi-code/k3"}              # not connected here
# Builders (and every helper under the Lead Builder) on the ChatGPT plan;
# reviewers on the Claude subscription (another family). The architecture reviewer's
# primary is on a connection that is not connected, so it begins on its
# backup; browser acceptance has only an unconnected one, so it cannot start.
PROFILES = {"research": [SONNET], "builder": [GPT], "lead-builder": [GPT, GPT_B],
            "builder-helper": [GPT], "lead-researcher": [GPT], "research-helper": [GPT],
            "test-engineer": [GPT], "reviewer-security": [CLAUDE],
            "reviewer-architecture": [GLM_PLAN, SONNET], "coordinator": [SONNET],
            "dependency-check": [SONNET], "escalation": [SONNET],
            "browser-acceptance": [KIMI_CODE], "visual-inspector": [CLAUDE],
            # The Documentation role, on the builders' side.
            "documentation": [GPT]}
STACK = ["prepare", "test-design", "implement-delegated", "browser-validation",
         "independent-review"]
NESTED = "builder-a--lead-researcher"
DEEP = "builder-a--lead-researcher--research-helper"
TICKET = ("# T-1: Add export.\n\n<!-- haskap-ticket v2 -->\n"
          "<!-- written 2026-01-01 00:00:00Z by spec -->\n\n## Problem\n\nNo export.\n\n"
          "## Expected files\n\n- src/export.py\n- tests/test_export.py\n\n"
          "## Definition of done\n\n1. Export writes a CSV. 2. The suite passes.\n\n"
          "## Notes\n\n(none)\n")


# HTTP handler standing in for every provider's upstream API: records each request in
# server.hits and answers 500.
class _Counter(BaseHTTPRequestHandler):
    # Records (method, path) and answers 500 with no body.
    def _any(self):
        self.server.hits.append((self.command, self.path))
        self.send_response(500)
        self.end_headers()

    do_GET = do_POST = do_PUT = _any

    # Silences the default request logging.
    def log_message(self, *a):
        pass


# Stand-in for a launched run's process: started, never run; it reports exit code 0 at
# once.
class _Proc:
    pid = 1

    # Returns 0: the process has already ended.
    def poll(self):
        return 0

    # Returns 0 at once.
    def wait(self, timeout=None):
        return 0

    # Does nothing.
    def kill(self):
        pass


# Returns how many model requests reached the upstream counter, litellm and the provider
# stand-in since the fixture started, and how many runs were launched.
def _counts(world) -> dict:
    seen = [r for r in world["isolation"]["provider_standin"].seen
            if any(k in r["path"] for k in ("messages", "completions", "responses"))]
    return {"upstream": len(world["counter"].hits), "litellm": world["litellm"][0],
            "provider_standin": len(seen) - world["seen0"], "runs": len(world["spawned"])}


ZERO = {"upstream": 0, "litellm": 0, "provider_standin": 0, "runs": 0}


# The journey's UI with PROFILES saved while every connection was there, then Kimi Code
# and the GLM Coding Plan disconnected; upstream requests, litellm calls and launched
# runs are counted, and Start's process launch is recorded instead of run.
# Yields: the journey dict plus counter, litellm, seen0 and spawned; stops the upstream
# counter afterwards.
@pytest.fixture
def world(journey, monkeypatch):
    import litellm

    from harness.runtime import proxy

    for d in ap.PROFILES:
        ap.clear(d.id)
    # Saved while every connection was there; Kimi Code and the GLM Coding
    # Plan have gone since.
    tw.routes(monkeypatch, connected=("claude-code", "chatgpt", "kimi-code", "glm-coding"))
    for pid, chain in PROFILES.items():
        ap.save(pid, chain[0], chain[1:])
    tw.routes(monkeypatch, connected=("claude-code", "chatgpt"))
    counter = ThreadingHTTPServer(("127.0.0.1", 0), _Counter)
    counter.hits = []
    threading.Thread(target=counter.serve_forever, daemon=True).start()
    for k in list(proxy.UPSTREAM):
        monkeypatch.setitem(proxy.UPSTREAM, k, f"http://127.0.0.1:{counter.server_address[1]}")
    calls = [0]

    # Wraps a litellm entry point so each call is counted.
    def counted(real):
        # Counts one call, then calls the real entry point.
        def f(*a, **kw):
            calls[0] += 1
            return real(*a, **kw)
        return f

    for name in ("completion", "acompletion", "responses", "aresponses"):
        if hasattr(litellm, name):
            monkeypatch.setattr(litellm, name, counted(getattr(litellm, name)))
    seen0 = len([r for r in journey["isolation"]["provider_standin"].seen
                 if any(k in r["path"] for k in ("messages", "completions", "responses"))])
    # Every process a Start would launch, recorded and not run.
    spawned: list[list[str]] = []
    journey["state"].spawn = lambda argv, **kw: spawned.append(list(argv)) or _Proc()
    journey["state"].target_chosen = lambda: True
    journey["state"].target_path = lambda: Path(journey["tmp"])
    journey["state"].refresh_base = lambda repo: {"checked": True, "sha": "0" * 40, "branch": "main"}
    yield {**journey, "counter": counter, "litellm": calls, "seen0": seen0, "spawned": spawned}
    counter.shutdown()
    counter.server_close()


# Writes the ticket and a ready task session recommending STACK with delegation.
# Returns: the session id.
def _task(ui) -> str:
    tickets = Path(ui["state"].tickets_root)
    tickets.mkdir(parents=True, exist_ok=True)
    (tickets / "0001-T-1.md").write_text(TICKET)
    s = spec_session.Session(session_id=spec_session.new_session_id(), objective="add export",
                             status="ready", recommendation={
                                 "stack": STACK, "delegation": True,
                                 "explanation": "Tests first, a Lead Builder, a browser check."})
    s.ticket_path = str(tickets / "0001-T-1.md")
    spec_session.save(s, tickets)
    return s.session_id


# Sends a JSON request with the signed-in session header to the UI.
# Returns: (HTTP status, decoded JSON body), also for HTTP errors.
def _api(world, method, path, body=None):
    req = urllib.request.Request(world["base"] + path, method=method,
                                 data=json.dumps(body).encode() if body is not None else None)
    req.add_header("X-Haskap-Session", world["session"])
    req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b"{}")


# Fetches the setup's run parameters for session `sid` (optionally with another stack),
# adding the nested Lead Researcher and its Research helper under the Lead Builder when
# `nested`.
# Returns: the parameters dict.
def _params(world, sid, *, nested=True, stack=None) -> dict:
    status, s = _api(world, "GET", f"/api/setup?session={sid}"
                     + (f"&stack={','.join(stack)}" if stack else ""))
    assert status == 200 and s.get("ok"), s
    params = s["parameters"]
    if nested:
        # The Lead Builder's helper that leads a helper of its own.
        params["agents"][NESTED] = {"profile": "lead-researcher", "parent": "builder-a",
                                    "chain": [GPT], "edited": True}
        params["agents"][DEEP] = {"profile": "research-helper", "parent": NESTED,
                                  "chain": [GPT], "edited": True}
    return params


# Posts the parameters to /api/workflow/check and returns its answer (ok, problems,
# definition, sha256).
def _check(world, sid, params) -> dict:
    status, r = _api(world, "POST", "/api/workflow/check",
                     {"version": 4, "parameters": params, "session": sid})
    assert status == 200, r
    return r


# Posts the checked definition and parameters to /api/plan/graph in review mode and
# returns the graph.
def _graph(world, sid, checked, params) -> dict:
    status, g = _api(world, "POST", "/api/plan/graph",
                     {"review": True, "session": sid, "definition": checked.get("definition"),
                      "parameters": params})
    assert status == 200, g
    return g


# Maps each conditional step id of `definition` to the branch words run_graph.short_rule
# makes from its rule.
def _expected_rules(definition) -> dict:
    from harness.ui import run_graph

    return {s["id"]: run_graph.short_rule(s["when"])
            for s in definition["stack"]["plan"]["steps"] if s.get("when")}


# ------------------------------------------------------------------ the API



# harness run --reviewed-workflow-sha256: the run's own check (cli._resolve_workflow)
# accepts the matching definition and refuses one that resolves to another digest.
def test_the_run_itself_refuses_a_definition_other_than_the_reviewed_one(tmp_path):
    import argparse

    from harness import cli
    from harness.config import load_config
    from harness.workflow import definition as wf

    repo = tmp_path / "repo"
    repo.mkdir()
    cfg = load_config(tw.CONFIG, repo_path=str(repo))
    d = wf.default_definition(cfg, tw.CONFIG)
    ns = argparse.Namespace(workflow_json=json.dumps(d), reviewed_workflow_sha256=wf.sha256(d))
    got, why = cli._resolve_workflow(ns, cfg, tw.CONFIG)
    assert why == "" and wf.sha256(got) == wf.sha256(d)
    ns.reviewed_workflow_sha256 = "0" * 64
    got, why = cli._resolve_workflow(ns, cfg, tw.CONFIG)
    assert got is None and "reviewed before Start" in why


# ------------------------------------------------------------------ the page

# Opens a Chrome page of `size` signed in to the UI at `path`.
# Returns: the Page; the caller closes it.
def _page(world, tmp_path, size, path):
    from tests.support.browser import Page

    w, h = SIZES[size]
    page = Page(tmp_path / f"chrome-{size}-{time.monotonic_ns()}", width=w, height=h)
    signin.open_signed_in(page, world, path)
    return page


# Saves a viewport screenshot after a short settle, when HASKAP_TEST_SHOTS is set.
def _shot(page, name):
    if not SHOTS.name:
        return
    SHOTS.mkdir(parents=True, exist_ok=True)
    page.js("await new Promise(r => setTimeout(r, 400)); return 1")
    page.shot(SHOTS / name)


# Waits until the stack editor is applied and the agent tree is drawn and not busy.
def _settled(page, timeout=90000):
    page.js(f"""await until(() => document.querySelector('#stack-editor[data-state=applied]')
        && document.querySelector('ul.agent-tree') && !document.querySelector('ul.agent-tree[aria-busy=true]'), {timeout});
        await new Promise(r => setTimeout(r, 300)); return 1""", timeout=timeout / 1000 + 30)


# Adds a helper of profile `profile` under agent `lead` through its edit panel and waits
# for node `new_id` to appear.
def _add_child(page, lead, profile, new_id):
    page.js(f"""const ed = document.getElementById({json.dumps('edit-' + lead)});
        if (ed.getAttribute('aria-expanded') !== 'true') ed.click();
        await until(() => document.getElementById({json.dumps('add-child-' + lead)}), 30000);
        document.getElementById({json.dumps('add-child-' + lead)}).value = {json.dumps(profile)};
        document.getElementById({json.dumps('add-child-go-' + lead)}).click();
        await until(() => document.querySelector('li.agent-node[data-agent="{new_id}"]')
          && !document.querySelector('ul.agent-tree[aria-busy=true]'), 60000); return 1""", timeout=120)


KEY = "plan:setup:"
READ = """
const host = document.getElementById('plan-graph-host');
const nodes = [...host.querySelectorAll('.g-node[data-node]')];
const edges = [...host.querySelectorAll('[data-edge]')];
const dlg = document.getElementById('plan-graph-dialog');
const tab = id => { const n = host.querySelector('.g-node[data-node="' + id + '"] [data-part=graph-blocker-tab]'); return n ? n.textContent : ''; };
return {ids: nodes.map(n => n.dataset.node), states: [...new Set(nodes.map(n => n.dataset.state))],
  delegation: edges.filter(e => (e.dataset.edge || '').startsWith('delegation:')).map(e => e.dataset.edge),
  labels: [...host.querySelectorAll('.g-elabel')].map(t => t.textContent),
  aria: Object.fromEntries(nodes.map(n => [n.dataset.node, n.getAttribute('aria-label')])),
  tabs: {ba: tab('agent:browser-acceptance'), design: tab('agent:design-reviewer'), builder: tab('agent:builder-a')},
  cannot: nodes.filter(n => n.classList.contains('g-cannot')).map(n => n.dataset.node),
  stack: [...document.querySelectorAll('#plan-graph-stack li')].map(l => l.title || l.textContent),
  digest: (document.querySelector('[data-part=plan-digest]') || {dataset: {}}).dataset.sha256 || '',
  details: (document.querySelector('[data-part=plan-details]') || {}).textContent || '',
  problems: (document.querySelector('[data-part=plan-problems]') || {}).innerText || '',
  title: document.getElementById('plan-graph-title').textContent,
  chip: (host.querySelector('.g-status .g-chip') || {}).textContent || '',
  text: dlg.innerText, open: !dlg.hidden,
  hostEl: host.querySelector('.g-host') === window.__graphHost};
"""


# Presses "View graph", waits for nodes and the digest, and remembers the graph host
# element to detect a remount.
def _open_graph(page):
    page.js("document.getElementById('view-plan-graph').click(); return 1")
    page.js("await until(() => document.querySelector('#plan-graph-host .g-node[data-node]')"
            " && document.querySelector('[data-part=plan-digest]'), 60000);"
            " await new Promise(r => setTimeout(r, 500));"
            " window.__graphHost = document.querySelector('#plan-graph-host .g-host'); return 1", timeout=90)


# Opens one node's details with a click on its card.
# Returns: the details panel's node id, text, chain entries (text, available, begins)
# and preflight lines.
def _details(page, sid, node):
    return page.js(f"""const el = document.querySelector('#plan-graph-host .g-node[data-node="{node}"]');
        el.dispatchEvent(new MouseEvent('click', {{bubbles: true}}));
        await until(() => document.querySelector('#plan-graph-host [data-part=graph-details]:not([hidden])'), 10000);
        const p = document.querySelector('#plan-graph-host [data-part=graph-details]');
        return {{node: p.dataset.node, text: p.innerText,
          chain: [...p.querySelectorAll('[data-part=graph-chain] li')].map(li => ({{text: li.textContent,
            available: li.dataset.available === 'true', begins: li.dataset.begins === 'true'}})),
          preflight: [...p.querySelectorAll('[data-part=graph-preflight] li')].map(li => li.textContent)}}""")

