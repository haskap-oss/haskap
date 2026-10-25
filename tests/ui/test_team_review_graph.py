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

import base64
import json
import struct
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
from tests.support.browser import CHROME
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

# Through the API, the review graph carries the definition's own digest, the stack in
# order, the nested helpers, each agent's resolved chain, the backup start, the one
# blocked agent and the plan's own branch rules; no run is made and no model is asked.
def test_the_review_graph_is_the_resolved_definition_start_runs(world):
    from harness.workflow import definition as wf
    from harness.workflow import resolve

    sid = _task(world)
    runs = Path(world["state"].config.runs_root)
    before = sorted(p.name for p in runs.iterdir()) if runs.exists() else []
    params = _params(world, sid)
    checked = _check(world, sid, params)
    assert checked["definition"] and not checked["ok"], "browser acceptance cannot start"
    g = _graph(world, sid, checked, params)
    rv = g["review"]
    # The digest is the definition's own (what the run saves and records).
    assert rv["definition_sha256"] == checked["sha256"] == wf.sha256(checked["definition"])
    assert rv["startable"] is False and rv["resolved"] is True
    nodes = {n["id"]: n for n in g["nodes"]}
    assert {n["state"] for n in g["nodes"]} == {"planned"} and g["run"]["preview"]
    # The stack, in order.
    assert [c["id"] for c in g["stack"]["components"]] == STACK
    assert rv["order"][:4] == ["Task", "Research", "Tests", "Build"], rv["order"]
    # The hierarchy: the Lead Builder, its helpers, and the nested one.
    assert nodes["agent:builder-a--builder-helper"]["parent"] == "agent:builder-a"
    assert nodes[f"agent:{NESTED}"]["parent"] == "agent:builder-a"
    assert nodes[f"agent:{DEEP}"]["parent"] == f"agent:{NESTED}"
    edges = {e["id"]: e for e in g["edges"]}
    assert f"delegation:agent:{NESTED}->agent:{DEEP}" in edges
    # Each agent's models, in order, as resolved.
    chain = nodes["agent:builder-a"]["chain"]
    assert [(c["position"], c["model"]["ref"], c["connection"]["id"], c["begins"]) for c in chain] == [
        ("Primary", GPT["model"], "chatgpt", True), ("Backup 1", GPT_B["model"], "chatgpt", False)]
    assert chain[0]["model"]["name"] == resolve.model_name(GPT["model"])
    design = nodes["agent:design-reviewer"]
    assert [c["available"] for c in design["chain"]] == [False, True]
    assert design["chain"][1]["begins"] and design["planned_model"]["ref"] == SONNET["model"]
    assert design["preflight_tab"] == "Begins on a backup" and not design["blocked_start"]
    # The blocker, on the agent it stops.
    ba = nodes["agent:browser-acceptance"]
    assert ba["blocked_start"] and ba["preflight_tab"] == "Cannot start", ba.get("preflight")
    assert any("cannot start" in x["message"].lower() for x in ba["preflight"])
    assert rv["blocked"] == ["agent:browser-acceptance"]
    assert not any(n.get("blocked_start") for nid, n in nodes.items() if nid != "agent:browser-acceptance")
    # Conditional branches carry the plan's own rule, never "if needed".
    rules = _expected_rules(checked["definition"])
    into_coord = [e for e in g["edges"] if e["to"] == "agent:coordinator" and e.get("conditional")]
    assert rules["decide"] in {e["label"] for e in into_coord}, into_coord
    assert nodes["agent:coordinator"]["condition"]["short"] == rules["decide"]
    assert any(e["kind"] == "revision" and e["label"] for e in g["edges"])
    words = json.dumps(g).lower()
    assert "if needed" not in words
    after = sorted(p.name for p in runs.iterdir()) if runs.exists() else []
    assert before == after
    assert _counts(world) == ZERO


# A team that does not resolve is drawn from its parameters, its security reviewer
# marked for independence, with no digest: there is nothing Start could run.
def test_a_reviewer_that_is_not_independent_is_marked_and_nothing_is_resolved(world):
    sid = _task(world)
    params = _params(world, sid, nested=False)
    # The security reviewer on the builder's own family.
    params["agents"]["security-reviewer"] = {**params["agents"]["security-reviewer"],
                                             "chain": [GPT], "edited": True}
    checked = _check(world, sid, params)
    assert not checked.get("definition"), checked
    g = _graph(world, sid, checked, params)
    sec = {n["id"]: n for n in g["nodes"]}["agent:security-reviewer"]
    assert sec["blocked_start"] and [x["kind"] for x in sec["preflight"]] == ["independence"], sec
    assert g["review"]["definition_sha256"] == "" and g["review"]["startable"] is False
    assert {n["state"] for n in g["nodes"]} == {"planned"}
    assert _counts(world) == ZERO


# Start with a digest the team no longer resolves to is refused as plan_changed and
# launches nothing; with the current digest it launches one run given that definition
# and --reviewed-workflow-sha256.
def test_start_refuses_a_plan_other_than_the_reviewed_one(world):
    from harness.workflow import definition as wf

    sid = _task(world)
    ticket = spec_session.load(Path(world["state"].tickets_root), sid).ticket_path
    params = _params(world, sid, stack=[x for x in STACK if x != "browser-validation"])
    first = _check(world, sid, params)
    assert first["ok"], first["problems"]
    reviewed = _graph(world, sid, first, params)["review"]["definition_sha256"]
    # The team changes after the review (a delegation limit): Start with the
    # digest that was reviewed is refused, and nothing is launched.
    params["delegation"] = {**params["delegation"], "max_children": 5}
    changed = _check(world, sid, params)
    assert changed["ok"] and changed["sha256"] != reviewed
    # The graph is of the definition the page shows, not of parameters edited
    # since (an edit not yet answered draws nothing new).
    assert _graph(world, sid, first, params)["review"]["definition_sha256"] == reviewed
    body = {"ticket_path": ticket, "workflow": changed["definition"], "request_id": "r-1"}
    status, out = _api(world, "POST", "/api/run", {**body, "reviewed_sha256": reviewed})
    assert status == 200 and out["kind"] == "plan_changed" and not out.get("run_id"), out
    assert out["sha256"] == changed["sha256"] and world["spawned"] == []
    # The plan shown now: started, and the run is told which plan was reviewed.
    status, out = _api(world, "POST", "/api/run", {**body, "request_id": "r-2",
                                                    "reviewed_sha256": changed["sha256"]})
    assert status == 200 and out.get("run_id"), out
    [argv] = world["spawned"]
    sent = json.loads(argv[argv.index("--workflow-json") + 1])
    assert wf.sha256(sent) == changed["sha256"]
    assert argv[argv.index("--reviewed-workflow-sha256") + 1] == changed["sha256"]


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


# In Chrome, with a helper nested under a helper: the planned graph shows the stack, the
# hierarchy, the plan's branch rules, the blocker and the backup start on their agents,
# node details and a 300 DPI export of every node, then redraws in place with a new
# digest when the stack changes; no model request, no run.
@pytest.mark.parametrize("size", ["desktop"])
@pytest.mark.browser
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
def test_view_graph_on_team_review_shows_the_exact_proposed_run(world, tmp_path, size):
    from harness.workflow import blueprints as bp_mod
    from harness.workflow import resolve
    from tests.ui.test_graph_modal import _png_chunks

    sid = _task(world)
    page = _page(world, tmp_path, size, f"/#setup/{sid}")
    try:
        _settled(page)
        # A helper nested under a helper: Lead Builder -> Lead
        # Researcher -> Research helper.
        _add_child(page, "builder-a", "lead-researcher", NESTED)
        _add_child(page, NESTED, "research-helper", DEEP)
        assert page.js("return document.getElementById('view-plan-graph').textContent") == "View graph"
        _open_graph(page)
        g = page.js(READ)
        assert g["open"] and g["title"] == "Planned run" and g["chip"] == "Preview", g["title"]
        assert g["states"] == ["planned"], g["states"]
        # The stack, in order (the chips), and the stages in order (the details).
        names = {k: c.name for k, c in bp_mod.blueprints().items()}
        # (Haskap's independent reviews and an option's own steps are no workflow of their own.)
        assert g["stack"] == [names[x] for x in STACK if not bp_mod.hidden_part(x)], g["stack"]
        assert "Task → Research → Tests → Build" in g["details"], g["details"]
        # The hierarchy, nested helpers included.
        assert {f"delegation:agent:builder-a->agent:{NESTED}",
                f"delegation:agent:{NESTED}->agent:{DEEP}",
                "delegation:agent:builder-a->agent:builder-a--builder-helper"} <= set(g["delegation"]), g["delegation"]
        # A conditional branch with the plan's own rule; nothing "if needed".
        assert "If the candidate is not eligible" in g["labels"], g["labels"]
        assert "runs when the candidate is not eligible" in g["aria"]["agent:coordinator"]
        assert any(x.startswith("If no candidate is eligible") for x in g["labels"]), g["labels"]
        assert "if needed" not in (g["text"] + json.dumps(g["aria"]) + " ".join(g["labels"])).lower()
        # What stops the start, on the agent it stops; a backup start, on its agent.
        assert g["tabs"] == {"ba": "Cannot start", "design": "Begins on a backup", "builder": ""}, g["tabs"]
        assert g["cannot"] == ["agent:browser-acceptance"]
        assert "1 agent cannot start" in g["problems"], g["problems"]
        reviewed_before = g["digest"]
        assert len(reviewed_before) == 64
        _shot(page, f"teamgraph-{size}-planned-stand-in-setup.png")
        # Node details: the models in order, as resolved, and the blocker's reason.
        b = _details(page, sid, "agent:builder-a")
        assert [(x["available"], x["begins"]) for x in b["chain"]] == [(True, True), (True, False)], b
        assert b["chain"][0]["text"].startswith("Primary: " + resolve.model_name(GPT["model"]) + " · ChatGPT plan")
        assert b["chain"][1]["text"].startswith("Backup 1: " + resolve.model_name(GPT_B["model"]))
        d = _details(page, sid, "agent:design-reviewer")
        assert [(x["available"], x["begins"]) for x in d["chain"]] == [(False, False), (True, True)], d
        assert "will begin on backup 1" in " ".join(d["preflight"]).lower(), d["preflight"]
        ba = _details(page, sid, "agent:browser-acceptance")
        assert ba["chain"] and not ba["chain"][0]["available"]
        assert any("cannot start" in x.lower() for x in ba["preflight"]), ba["preflight"]
        _shot(page, f"teamgraph-{size}-details-blocker-planned-stand-in-setup.png")
        nested = _details(page, sid, f"agent:{DEEP}")
        assert "Asked by" in nested["text"] and nested["chain"][0]["begins"], nested
        # The whole graph, exported at 300 DPI: every node, helpers included.
        meta = page.js(f"""const r = await HaskapGraph.exportPng({json.dumps(KEY + sid)}, {{download: false}});
            const b = new Uint8Array(await r.blob.arrayBuffer()); let s = '';
            for (let i = 0; i < b.length; i += 0x8000) s += String.fromCharCode.apply(null, b.subarray(i, i + 0x8000));
            delete r.blob; r.png = btoa(s); return r""", timeout=120)
        png = base64.b64decode(meta.pop("png"))
        assert set(meta["texts"]) == set(g["ids"]) and meta["nodes"] == len(g["ids"])
        assert any("Cannot start" in w for w in meta["texts"]["agent:browser-acceptance"])
        chunks = _png_chunks(png)
        assert all(ok for _, _, ok in chunks) and chunks[1][0] == b"pHYs"
        assert [d2 for k, d2, _ in chunks if k == b"pHYs"] == [struct.pack(">IIB", 11811, 11811, 1)]
        assert meta["dpi"] == 300
        if SHOTS.name:
            (SHOTS / f"teamgraph-{size}-export-300dpi-planned-stand-in-setup.png").write_bytes(png)
        # Opening, inspecting and exporting: no model request, nothing started.
        assert _counts(world) == ZERO
        # The stack changes while the graph is open: redrawn in place (the same
        # graph, its view kept), with the new plan's digest.
        view0 = page.js(f"return HaskapGraph.state({json.dumps(KEY + sid)}).t")
        page.js("document.querySelector('#stack-browser-validation button[data-act=remove]').click(); return 1")
        page.js(f"""await until(() => !document.querySelector('#plan-graph-host .g-node[data-node="agent:browser-acceptance"]')
            && (document.querySelector('[data-part=plan-digest]') || {{dataset: {{}}}}).dataset.sha256
            && document.querySelector('[data-part=plan-digest]').dataset.sha256 !== {json.dumps(reviewed_before)}, 60000);
            await new Promise(r => setTimeout(r, 400)); return 1""", timeout=90)
        g2 = page.js(READ)
        assert g2["open"] and g2["hostEl"], "redrawn in place, not mounted again"
        assert g2["states"] == ["planned"] and g2["cannot"] == [] and not g2["problems"], g2["problems"]
        assert names["browser-validation"] not in g2["stack"]
        assert page.js(f"return HaskapGraph.state({json.dumps(KEY + sid)}).t")["k"] == pytest.approx(view0["k"])
        _shot(page, f"teamgraph-{size}-after-stack-edit-planned-stand-in-setup.png")
        assert _counts(world) == ZERO
    finally:
        page.quit()


# In Chrome: Start pressed while a delegation or stack edit is still being answered is
# refused with nothing launched; after a new review, Start launches one run carrying the
# reviewed digest, and the setup's saved edits are cleared.
@pytest.mark.parametrize("size", ["desktop"])
@pytest.mark.browser
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
def test_start_carries_the_reviewed_plan_and_a_stale_one_is_refused(world, tmp_path, size):
    import hashlib

    sid = _task(world)
    page = _page(world, tmp_path, size, f"/#setup/{sid}")
    try:
        _settled(page)
        # A team that can start: the component whose agent cannot start removed.
        page.js("document.querySelector('#stack-browser-validation button[data-act=remove]').click(); return 1")
        page.js("""await until(() => !document.querySelector('li.agent-node[data-agent=browser-acceptance]')
            && !document.querySelector('ul.agent-tree[aria-busy=true]') && !document.getElementById('start').disabled, 60000);
            await new Promise(r => setTimeout(r, 300)); return 1""", timeout=90)
        _open_graph(page)
        shown = page.js(READ)["digest"]
        page.js("document.getElementById('plan-graph-close').click(); return 1")
        assert _counts(world) == ZERO
        # Start pressed while an edit is still being answered: the plan shown
        # is not the plan the team now makes. Refused; nothing launched.
        page.js("""const n = document.getElementById('delegation-max_children'); n.value = String(Number(n.value) - 1);
            n.dispatchEvent(new Event('change')); document.getElementById('start').click(); return 1""")
        page.js("""await until(() => /changed after you reviewed it/.test(document.getElementById('actionbar').innerText)
            && document.getElementById('start').textContent === 'Start run', 60000); return 1""", timeout=90)
        assert world["spawned"] == [], "a plan other than the one shown is never started"
        said = page.js("return document.getElementById('actionbar').innerText")
        assert "Review the team and its graph again" in said, said
        _shot(page, f"teamgraph-{size}-start-refused-stale-plan-stand-in-setup.png")
        # The same with the stack (Write the tests first turned off): Start pressed while
        # a new order is still being checked is refused too (never the old plan started
        # instead).
        page.js("""await until(() => !document.querySelector('ul.agent-tree[aria-busy=true]'), 60000);
            document.querySelector('#stack-editor input[data-option=tests_first]').click();
            document.getElementById('start').click(); return 1""", timeout=90)
        page.js("""await until(() => /changed after you reviewed it/.test(document.getElementById('actionbar').innerText)
            && document.getElementById('start').textContent === 'Start run'
            && !document.querySelector('li.agent-node[data-agent=test-engineer]'), 60000); return 1""", timeout=90)
        assert world["spawned"] == [], "the order shown being checked is not the plan started"
        # Reviewed again: the graph shows the plan the team makes now.
        _open_graph(page)
        fresh = page.js(READ)["digest"]
        assert fresh and fresh != shown
        page.js("document.getElementById('plan-graph-close').click(); return 1")
        kept = page.js(f"return !!localStorage.getItem('haskap_setup:{sid}')")
        page.js("document.getElementById('start').click(); return 1")
        page.js("await until(() => /^#run\\//.test(location.hash), 60000); return 1", timeout=90)
        # The run-only edits were kept for the conversation until Start, and not after.
        assert kept and not page.js(f"return localStorage.getItem('haskap_setup:{sid}')")
        [argv] = world["spawned"]
        sent = argv[argv.index("--workflow-json") + 1]
        assert argv[argv.index("--reviewed-workflow-sha256") + 1] == fresh
        assert hashlib.sha256((json.dumps(json.loads(sent), sort_keys=True, indent=2) + "\n").encode()).hexdigest() == fresh
        # Only the Start made a run; nothing else asked a model anything.
        assert {**_counts(world), "runs": 0} == ZERO
    finally:
        page.quit()
