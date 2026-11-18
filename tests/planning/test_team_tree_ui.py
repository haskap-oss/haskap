# tests/planning/test_team_tree_ui.py
# Purpose: The world fixture and helpers of the earlier team pages' tests (a UI server on the
#   stand-ins, saved agent profiles, the page in headless Chrome), shared by other test modules.
# Used by: tests/compute/test_compute_api.py, tests/providers/test_card_details_ui.py and 9
#   other test modules import its world fixture and helpers. Its own tests of the setup page's
#   team and the run page's views went with those pages (M13 S3, S4).
# No provider is contacted: the server runs in this process on the stand-ins (the `journey`
# fixture) and every route is judged from local records.

from __future__ import annotations

import json
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from harness.decide import spec_session
from harness.runtime import agent_profiles as ap
from harness.runtime import confine
from harness.runtime import provider_keys as pk
from harness.subscription import claude_code
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.support import kimi_standin, provider_standin, signin
from tests.support.shots import shots_folder

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]

SHOTS = shots_folder("team-tree-ui")
SIZES = {"desktop": (1280, 900), "phone": (390, 844)}
CODING_KEY = "a1b2c3d4e5f60718293a4b5c6d7e8f90.CodingPlanKey0001"
INSTALLED = {"version": "2.1.285", "home": "/nonexistent", "binary": "/nonexistent/claude"}
TICKET = ("# T-1: total_pages drops the final partial page.\n\n"
          "<!-- haskap-ticket v2 -->\n<!-- written 2026-01-01 00:00:00Z by spec -->\n\n"
          "## Problem\n\nsrc/paginate.py:total_pages floors where it must round up.\n\n"
          "## Expected files\n\n- src/paginate.py\n- test_paginate.py\n\n"
          "## Definition of done\n\n1. total_pages([1,2,3], 2) == 2. 2. The suite passes.\n\n"
          "## Notes\n\n(none)\n")


# Stand-in for a process the page spawned: already exited with code.
class Exited:
    # Stores the exit code poll reports.
    def __init__(self, code=1):
        self.code = code

    # Returns the exit code, as Popen.poll does for a finished process.
    def poll(self):
        return self.code


# The journey's UI with Claude Code reported as installed (the GLM Coding Plan runs through it),
# every process the page starts recorded in "spawned" instead of run, and every saved agent
# profile cleared.
@pytest.fixture
def world(journey, monkeypatch):
    monkeypatch.setattr(claude_code, "installed", lambda: INSTALLED)
    spawned: list[list[str]] = []
    monkeypatch.setattr(journey["state"], "spawn", lambda argv, **kw: spawned.append(argv) or Exited())
    # The journey's person has saved profiles for its own runs; these tests
    # start from a person who has saved none and saves what each one needs.
    for d in ap.PROFILES:
        ap.clear(d.id)
    return {**journey, "spawned": spawned}


# ------------------------------------------------------------------ the world

# Calls the UI's HTTP API with the world's session header, sending body as JSON when given.
# Returns: (HTTP status, parsed JSON body), for error statuses too.
def _api(w, method, path, body=None):
    req = urllib.request.Request(w["base"] + path, method=method,
                                 data=json.dumps(body).encode() if body is not None else None)
    req.add_header("X-Haskap-Session", w["session"])
    if body is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


# Saves a stand-in key for each named connection (nothing is sent; a saved key makes a route
# connected and offered): glm-coding and kimi through the page's API, the others directly. A key
# saved through the API fills empty profiles with the default setup
# (profile_defaults.fill_new_connections); those are cleared, so each test saves its own.
def _connect(w, *names):
    before = set(ap.saved())
    for n in names:
        if n == "glm-coding":
            assert _api(w, "POST", "/api/providers/glm-coding/key", {"key": CODING_KEY})[0] == 200
        elif n == "kimi":
            assert _api(w, "POST", "/api/providers/kimi/key", {"key": kimi_standin.PLATFORM_KEY})[0] == 200
        else:
            pk.save(n, provider_standin.GOOD[n])
    for pid in set(ap.saved()) - before:
        ap.clear(pid)


# Returns a chain entry {"route", "model"}.
def _sel(route, model):
    return {"route": route, "model": model}


# A team with every kind of route: the Lead Builder on the GLM Coding Plan with
# a Kimi Platform backup, its builder helper on Kimi Platform, a research helper on
# OpenAI, reviewers on OpenAI and Anthropic, each with the other as backup so
# that a reviewer always has a model outside the builder's (and its helpers') families.
PROFILES = {
    "research": (_sel("anthropic", "anthropic/claude-sonnet-5"), []),
    "builder": (_sel("glm-coding", "glm-coding/glm-5.3"), [_sel("kimi", "kimi/kimi-k3")]),
    "lead-builder": (_sel("glm-coding", "glm-coding/glm-5.3"), [_sel("kimi", "kimi/kimi-k2.6")]),
    "builder-helper": (_sel("kimi", "kimi/kimi-k2.7-code"), []),
    "research-helper": (_sel("openai", "openai/gpt-5.6-sol"), []),
    "reviewer-security": (_sel("openai", "openai/gpt-5.6-terra"), [_sel("anthropic", "anthropic/claude-opus-5")]),
    "reviewer-architecture": (_sel("anthropic", "anthropic/claude-opus-5"), [_sel("openai", "openai/gpt-5.6-sol")]),
    "coordinator": (_sel("anthropic", "anthropic/claude-sonnet-4-6"), []),
    "dependency-check": (_sel("anthropic", "anthropic/claude-sonnet-4-6"), []),
    "escalation": (_sel("anthropic", "anthropic/claude-sonnet-4-6"), []),
    # The Documentation role writes part of the candidate, so it is on
    # the builders' side (GLM, Kimi), outside both reviewers' families.
    "documentation": (_sel("glm-coding", "glm-coding/glm-5.3"), [_sel("kimi", "kimi/kimi-k3")]),
}
CONNECTIONS = ("glm-coding", "kimi", "anthropic", "openai")


# Saves PROFILES (with replace's entries overriding them) through the API, limited to the ids in
# only when given; asserts each save succeeds.
def _save_profiles(w, only=None, **replace):
    for pid, (primary, backups) in {**PROFILES, **replace}.items():
        if only is not None and pid not in only:
            continue
        status, out = _api(w, "PUT", f"/api/agent-profiles/{pid}", {"primary": primary, "backups": backups})
        assert status == 200, (pid, out)


# Returns the saved profiles as {profile id: (primary, backups)}.
def _saved():
    return {pid: (c.primary, c.backups) for pid, c in ap.saved().items()}


# The structure the Task Planner proposes: a Lead Builder over the builder,
# with a builder helper and a research helper under it. No model is in it.
LEADS = {"stack": ["prepare", "implement-delegated", "independent-review"], "builders": 1,
         "delegation": True,
         "variants": {"builder": "lead-builder"},
         "hierarchy": {"leads": [{"role": "builder", "lead": "lead-builder",
                                  "children": ["builder-helper", "research-helper"],
                                  "why": "The change splits cleanly into a model part and a page part."}],
                       "limits": {"max_depth": 2, "max_children": 4, "concurrency": 2}},
         "verification": [], "needs": [], "rounds": 3, "continuation": "ask",
         "explanation": "A lead builder with two helpers.", "notes": []}


# Writes TICKET into the tickets folder and saves a ready Task Planner session for it, with
# recommendation as its proposed workflow.
# Returns: the session id.
def _task(w, recommendation=None):
    tickets = Path(w["state"].tickets_root)
    tickets.mkdir(parents=True, exist_ok=True)
    (tickets / "0001-T-1.md").write_text(TICKET)
    s = spec_session.Session(session_id=spec_session.new_session_id(), objective="fix totals", status="ready",
                             recommendation=recommendation or {})
    s.ticket_path = str(tickets / "0001-T-1.md")
    spec_session.save(s, tickets)
    return s.session_id


# Opens the setup page for session sid in a signed-in headless Chrome at a SIZES width (height
# overrides the size's height) and waits until the tree and routing summary are drawn.
# Returns: the Page; the caller closes it.
def _open(w, tmp_path, size, sid, name="chrome", height=None):
    from tests.support.browser import Page

    width, h = SIZES[size]
    page = Page(tmp_path / name, width=width, height=height or h)
    signin.open_signed_in(page, w, f"/#setup/{sid}")
    _settled(page)
    return page


# Waits up to 90 s until the agent tree is drawn and not busy and the routing summary exists.
def _settled(page):
    page.js("await until(() => document.querySelector('ul.agent-tree') && !document.querySelector('ul.agent-tree[aria-busy=true]')"
            " && document.getElementById('routing')); return 1", timeout=90)


# Scrolls target into view and saves a screenshot named name, only when HASKAP_TEST_SHOTS is set.
def _shot(page, name, target="team"):
    if not SHOTS.name:
        return
    SHOTS.mkdir(parents=True, exist_ok=True)
    page.js(f"document.getElementById('{target}')?.scrollIntoView({{block: 'start'}});"
            " await new Promise(r => setTimeout(r, 500)); await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));"
            " return 1")
    page.shot(SHOTS / name)


# Returns the innerText of the first element matching selector, or "".
def _text(page, selector):
    return page.js(f"return (document.querySelector({json.dumps(selector)}) || {{}}).innerText || ''")


# Waits for the element matching selector, scrolls it to the centre and clicks it.
def _click(page, selector):
    page.js(f"const e = await until(() => document.querySelector({json.dumps(selector)}));"
            " e.scrollIntoView({block: 'center'}); e.click(); return 1")


# Returns the id of the focused element, or its tag name when it has none.
def _active(page):
    return page.js("return document.activeElement.id || document.activeElement.tagName")


# Sends a real key press (CDP keyDown and keyUp) to whatever has focus.
def _key(page, key, code=None, vk=0, text=""):
    extra = {"text": text} if text else {}
    page.call("Input.dispatchKeyEvent", type="keyDown", key=key, code=code or key, windowsVirtualKeyCode=vk, **extra)
    page.call("Input.dispatchKeyEvent", type="keyUp", key=key, code=code or key, windowsVirtualKeyCode=vk)


# Presses one arrow key by name, with its Windows virtual key code.
def _arrow(page, name):
    _key(page, name, name, {"ArrowUp": 38, "ArrowDown": 40, "ArrowLeft": 37, "ArrowRight": 39}[name])


# Presses Enter.
def _enter(page):
    _key(page, "Enter", "Enter", 13, "\r")


# Fetches /api/setup for session sid (query appended) and asserts it succeeded.
# Returns: the setup's "team".
def _team(w, sid, query=""):
    status, out = _api(w, "GET", f"/api/setup?session={sid}{query}")
    assert status == 200 and out["ok"], out
    return out["team"]


# Returns the agent with id aid from a setup team.
def _agent(team, aid):
    return next(a for a in team["agents"] if a["id"] == aid)


# Returns the nesting the page draws: {agent id: [child agent ids]}.
def _tree_shape(page):
    return page.js("""const out = {};
        for (const li of document.querySelectorAll('li.agent-node')) {
          out[li.dataset.agent] = [...li.querySelectorAll(':scope > ul.agent-children > li.agent-node')].map(x => x.dataset.agent); }
        return out""")


# Asserts that the page does not scroll sideways and no element of #team or #routing passes the
# window's right edge.
def _fits(page):
    m = page.js("return {doc: document.documentElement.scrollWidth, win: innerWidth, "
                "wide: [...document.querySelectorAll('#team *, #routing *')].filter(e => e.getBoundingClientRect().right > innerWidth + 1)"
                ".map(e => e.id || e.className || e.tagName).slice(0, 5)}")
    assert m["doc"] <= m["win"] and not m["wide"], m


# --------------------------------------------------------------- empty profiles


# ------------------------------------------------------------------ the tree


# ------------------------------------------------- run-specific edits, saving

# Opens the model picker for one chain slot of an agent and chooses the route::model option.
def _choose(page, agent, slot, route, model):
    prefix = f"pick-{agent}-{slot}"
    page.js(f"const b = document.getElementById('{prefix}'); b.scrollIntoView({{block: 'center'}}); b.click();"
            f" await until(() => document.getElementById('{prefix}-list')); return 1")
    option = f"#{prefix}-list [role=option][data-key=\"{route}::{model}\"]"
    page.js(f"await until(() => document.querySelector('{option}')); document.querySelector('{option}').click(); return 1")
    _settled(page)


# --------------------------------------------------------------- hierarchy edits


# --------------------------------------------------------------- routing summary


# Writes a ChatGPT plan sign-in on record (what Continue with ChatGPT writes), so the route is
# connected and offers these models.
# Side effects: saves the "openai" subscription store record.
def _sign_in_chatgpt():
    import time

    from harness.subscription import store

    store.save("openai", {"refresh_token": "r", "access_token": "a", "expires_at": time.time() + 3600,
                          "email": "owner@example.test", "plan": "plus", "connected_at": time.time(),
                          "models": ["gpt-5.6-terra", "gpt-5.6-sol"]})


# --------------------------------------------------------------- vision recovery

# A change checked by the visual inspector (it reads the screenshots): Test in a browser with
# its appearance option.
VISION_STACK = ["prepare", "implement", "browser-validation", "browser-screenshots",
                "independent-review"]


# Creates a task whose workflow includes visual review and needs vision. Returns: the session id.
def _vision_task(w):
    return _task(w, {"stack": VISION_STACK, "builders": 1,
                     "delegation": False, "variants": {}, "hierarchy": {"leads": [], "limits": {}},
                     "verification": [], "needs": ["vision"], "rounds": 3, "continuation": "ask",
                     "explanation": "", "notes": []})


# --------------------------------------------------------------- phone layouts


# ------------------------------------------------------------------ keyboard


# ---------------------------------------------------- mixed GLM and vision team


# ------------------------------------------------- the run view's phone layouts


# ------------------------------------------------- links, and saved teams


# ------------------------------------------------- the other edits


# ------------------------------------------------- the run page, from its own records


