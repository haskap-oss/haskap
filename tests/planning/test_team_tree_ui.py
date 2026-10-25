# tests/planning/test_team_tree_ui.py
# Purpose: Checks the setup page's team (the tree of agents, the routing summary and Start)
#   through the real page in headless Chrome, with real clicks and keys, at desktop and phone
#   widths and from the keyboard alone, plus the run page's views of a run's recorded team.
# Used by: pytest (scripts/run_tests.py collects it); its world fixture and helpers are also
#   imported by tests/delegation/test_delegation_ui.py, tests/ui/test_review_page.py and 7 other
#   test modules.
# What the tests hold, each as a person meets it: with no agent profile saved the page says what
# is missing with a link to each profile, preselects nothing, writes nothing, and Start waits;
# with profiles saved the tree shows each agent on its own model and connection (a lead and its
# helpers on different providers, a subscription and API routes among them) with its ordered
# backups; an edit made on the page is for this run only, and the saved profiles stay untouched
# (read back through the API) until Save to profile writes exactly that; a change of who leads
# whom is the validator's to accept or refuse, and a refusal says why and changes nothing; the
# routing summary is the server's, lists each paid route once with the agents that start on it
# or reach it as a backup, and Start waits for the spending limit; there are no usage-policy
# radios, one vision-recovery message tells "not connected" from "not permitted", and the phone
# layouts stack their label and value pairs. No provider is contacted: the server runs in this
# process on the stand-ins (the `journey` fixture) and every route is judged from local records.
# With HASKAP_TEST_SHOTS set, screenshots of each step go to its team-tree-ui folder.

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

# With no profile saved: each role this run uses is linked from the missing list, every card says
# Not configured, Start is disabled, nothing is written, and no operating-mode radios remain.
@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_with_no_profile_saved_the_page_says_what_is_missing_and_chooses_nothing(world, tmp_path, size):
    _connect(world, *CONNECTIONS)
    sid = _task(world)
    page = _open(world, tmp_path, size, sid)
    try:
        missing = page.js("""return [...document.querySelectorAll('#setup-missing a')].map(a => a.getAttribute('href'))""")
        cards = page.js("""return [...document.querySelectorAll('li.agent-node')].map(li => ({
            id: li.dataset.agent, text: li.querySelector('[data-part=agent-card]').innerText,
            models: li.querySelectorAll('[data-part=agent-chain] [data-part=chain-entry]').length}))""")
        start = page.js("return {disabled: document.getElementById('start').disabled, why: document.getElementById('start-blocked').innerText}")
        # The workflow choice, apart from the run's Web search section (its own
        # per-run choices: the run level and the search connection).
        radios = page.js("return [...document.querySelectorAll('input[type=radio]')]"
                         ".filter(r => !r.closest('#search')).map(r => r.name)")
        search_radios = page.js("return [...document.querySelectorAll('#search input[type=radio]')].map(r => r.name)")
        body = page.js("return document.body.innerText")
        _shot(page, f"setup-empty-profiles-{size}.png", target="recommendation")
        if size == "phone":
            _fits(page)
        assert not page.errors, page.errors
    finally:
        page.close()
    # Every role this run uses is named with a direct link to its profile.
    assert "#agent-profiles/builder" in missing and "#agent-profiles/research" in missing
    assert "#agent-profiles/reviewer-security" in missing and len(missing) == len(set(missing))
    # Nothing is preselected: no card shows a model, each says Not configured.
    assert cards and all(c["models"] == 0 and "Not configured" in c["text"] for c in cards), cards
    assert start["disabled"] and "no saved model" in start["why"], start
    assert _saved() == {}, "the page wrote no profile"
    # No global operating-mode radios and no workflow picker: only the Web search section's own.
    assert not radios, radios
    assert set(search_radios) <= {"run-ws-mode", "run-search-opt"}, search_radios
    for words in ("API keys only", "first, then API keys", "Continue on the API allowance"):
        assert words not in body, words
    status, out = _api(world, "GET", "/api/agent-profiles")
    assert status == 200 and all(p["saved"] is None for p in out["profiles"])


# A saved profile leaves its role out of what blocks Start; an unsaved role the workflow uses is
# listed and linked, and one it does not use (the visual inspector) is never mentioned.
def test_only_the_roles_that_run_block_start(world, tmp_path):
    _connect(world, *CONNECTIONS)
    _save_profiles(world, only={"research", "builder", "reviewer-security", "reviewer-architecture", "coordinator"})
    sid = _task(world)
    team = _team(world, sid)
    blocking = {m["profile"] for m in team["missing"] if m["blocks_start"]}
    assert "builder" not in blocking and "research" not in blocking
    # Conditional roles (the Documentation role among them).
    assert blocking <= {"dependency-check", "escalation", "documentation"}, blocking
    assert "visual-inspector" not in {m["profile"] for m in team["missing"]}
    page = _open(world, tmp_path, "desktop", sid)
    try:
        listed = page.js("return [...document.querySelectorAll('#setup-missing li')].map(li => li.innerText)")
        links = page.js("return [...document.querySelectorAll('#setup-missing a')].map(a => a.getAttribute('href'))")
    finally:
        page.close()
    assert listed and not any("Builder" in t for t in listed), listed
    # Exactly the roles that block Start are linked, each to its own profile.
    assert sorted(links) == sorted(m["anchor"] for m in team["missing"] if m["blocks_start"]), links


# ------------------------------------------------------------------ the tree

# The LEADS team draws the Lead Builder over its two helpers, each card with its own model,
# connection and billing badge, and the lead's ordered list as Primary then Backup 1.
@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_saved_profiles_show_as_a_tree_with_a_lead_and_helpers_on_different_routes(world, tmp_path, size):
    _connect(world, *CONNECTIONS)
    _save_profiles(world)
    sid = _task(world, LEADS)
    team = _team(world, sid)
    lead = _agent(team, "builder-a")
    assert lead["profile"] == "lead-builder" and lead["lead"] is True
    kids = {a["profile"]: a for a in team["agents"] if a["parent"] == "builder-a"}
    assert set(kids) == {"builder-helper", "research-helper"}
    page = _open(world, tmp_path, size, sid, height=2000 if size == "desktop" else None)
    try:
        shape = _tree_shape(page)
        # The lead's ordered list is one click away (each card says the model it uses once).
        page.js("document.getElementById('backups-builder-a').click();"
                " await until(() => !document.getElementById('chain-builder-a').hidden); return 1")
        cards = page.js("""const out = {};
            for (const li of document.querySelectorAll('li.agent-node')) {
              const c = li.querySelector(':scope > [data-part=agent-card]');
              out[li.dataset.agent] = {text: c.innerText, rows: [...c.querySelectorAll('[data-part=agent-chain] dt')].map(d => d.innerText),
                                       helper: (c.querySelector('[data-part=helper-tag]') || {}).innerText || ''}; }
            return out""")
        _shot(page, f"setup-team-tree-{size}.png", target="agent-research" if size == "phone" else "team")
        if size == "phone":
            _fits(page)
        assert not page.errors, page.errors
    finally:
        page.close()
    assert sorted(shape["builder-a"]) == sorted(a["id"] for a in kids.values()), shape
    # The lead and each helper show their own model and connection: the Coding
    # Plan, Kimi Platform and OpenAI, with the lead's backup in order.
    text = cards["builder-a"]["text"]
    assert "Lead Builder" in text and "GLM Coding Plan" in text and "Kimi K2.6" in text and "Kimi Platform" in text
    assert cards["builder-a"]["rows"] == ["Primary", "Backup 1"]
    helper = cards[kids["builder-helper"]["id"]]["text"]
    assert "Kimi Platform" in helper and "Lead Builder" in cards[kids["builder-helper"]["id"]]["helper"], "a helper, under its lead"
    assert "OpenAI API" in cards[kids["research-helper"]["id"]]["text"]
    assert "Available" not in text.replace("Unavailable", ""), "nothing says Available when all is well"
    # A plan and API routes are in the one team, each named, with how it is billed as a badge.
    joined = " ".join(c["text"] for c in cards.values())
    assert "GLM Coding Plan" in joined and "Kimi Platform" in joined
    assert "Subscription" in joined and "API" in joined


# A saved choice whose OpenAI key is disconnected stays in the list with the backup in use, and its
# connection problem is said once in the connection problems section, not on the card.
def test_an_unavailable_choice_stays_in_the_tree_with_one_reason(world, tmp_path):
    _connect(world, *CONNECTIONS)
    _save_profiles(world)
    assert _api(world, "POST", "/api/providers/openai/disconnect", {})[0] == 200
    sid = _task(world)
    team = _team(world, sid)
    sec = _agent(team, "security-reviewer")
    assert sec["chain"][0]["model"] == "openai/gpt-5.6-terra" and sec["chain"][0]["available"] is False
    page = _open(world, tmp_path, "desktop", sid)
    try:
        card = _text(page, "li[data-agent=security-reviewer] > [data-part=agent-card]")
        page.js("await until(() => document.getElementById('connection-problems')); return 1")
        conn = _text(page, "#connection-problems")
        kept = page.js("return document.getElementById('chain-security-reviewer').textContent")
        _shot(page, "setup-unavailable-saved-choice.png")
    finally:
        page.close()
    # Kept in its place in the list; the backup is used. Its connection is said
    # once for every agent that needs it, not again on the card.
    assert "GPT-5.6 Terra" in kept and "backup 1" in card, (kept, card)
    assert "disconnected" not in card.lower() and "OpenAI" in conn and "Security reviewer" in conn, (card, conn)
    assert ap.get("reviewer-security").primary["model"] == "openai/gpt-5.6-terra"


# ------------------------------------------------- run-specific edits, saving

# Opens the model picker for one chain slot of an agent and chooses the route::model option.
def _choose(page, agent, slot, route, model):
    prefix = f"pick-{agent}-{slot}"
    page.js(f"const b = document.getElementById('{prefix}'); b.scrollIntoView({{block: 'center'}}); b.click();"
            f" await until(() => document.getElementById('{prefix}-list')); return 1")
    option = f"#{prefix}-list [role=option][data-key=\"{route}::{model}\"]"
    page.js(f"await until(() => document.querySelector('{option}')); document.querySelector('{option}').click(); return 1")
    _settled(page)


# Changing the builder's model is marked as a run edit and leaves the saved profiles unchanged
# until Save to profile, which writes only the builder's profile.
def test_an_edit_is_for_this_run_only_until_save_to_profile(world, tmp_path):
    _connect(world, *CONNECTIONS)
    _save_profiles(world)
    before = _saved()
    sid = _task(world)
    page = _open(world, tmp_path, "desktop", sid)
    try:
        _click(page, "#edit-builder-a")
        page.js("await until(() => document.getElementById('pick-builder-a-0')); return 1")
        _choose(page, "builder-a", 0, "glm-coding", "glm-coding/glm-5.3-flash")
        page.js("await until(() => document.querySelector('li[data-agent=builder-a] [data-part=edited-tag]')); return 1")
        card = _text(page, "li[data-agent=builder-a] > [data-part=agent-card]")
        note = page.js("return document.getElementById('agent-saved-builder-a').dataset.state")
        shown = page.js("return document.getElementById('save-profile-builder-a').disabled")
        edited = _team(world, sid)  # a new setup fetch: the profile is what it was
        # The saved profiles are exactly what they were.
        unchanged = _saved() == before
        _shot(page, "setup-edit-for-this-run.png")
        # Save to profile is the explicit act: it writes this chain to the profile.
        _click(page, "#save-profile-builder-a")
        page.js("await until(() => document.getElementById('agent-saved-builder-a').innerText.startsWith('Saved')); return 1")
        _settled(page)
        saved_note = _text(page, "#agent-saved-builder-a")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert "GLM-5.3-Flash" in card
    # Marked as changed for this run, and the saved profile as not matching it.
    assert note == "changed" and shown is False
    assert unchanged and _agent(edited, "builder-a")["chain"][0]["model"] == "glm-coding/glm-5.3"
    assert "Saving does not authorise spending" in saved_note
    now = _saved()
    assert now["builder"][0] == _sel("glm-coding", "glm-coding/glm-5.3-flash")
    assert {k: v for k, v in now.items() if k != "builder"} == {k: v for k, v in before.items() if k != "builder"}


# A builder edit that leaves the architecture reviewer (Claude Opus only) without a model outside the
# builder's family is kept, not refused: the conflict is said and only Start waits, until the
# reviewer is moved to another family (both edits on the page, builder first).
def test_a_team_not_yet_independent_is_kept_while_built_and_only_start_waits(world, tmp_path):
    _connect(world, *CONNECTIONS)
    _save_profiles(world, **{"reviewer-architecture": (_sel("anthropic", "anthropic/claude-opus-5"), [])})
    sid = _task(world)
    page = _open(world, tmp_path, "desktop", sid)
    try:
        # The API spending limit set first, so nothing else keeps Start waiting.
        page.js("const i = document.getElementById('wf-allowance'); i.value = '12'; i.dispatchEvent(new Event('change')); return 1")
        _settled(page)
        page.js("await until(() => !document.getElementById('start').disabled); return 1")
        _click(page, "#edit-builder-a")
        page.js("await until(() => document.getElementById('pick-builder-a-0')); return 1")
        _choose(page, "builder-a", 0, "anthropic", "anthropic/claude-sonnet-5")
        refused = page.js("return !!document.getElementById('refused-builder-a')")
        card = _text(page, "li[data-agent=builder-a] > [data-part=agent-card]")
        edited = page.js("return !!document.querySelector('li[data-agent=builder-a] [data-part=edited-tag]')")
        problems = page.js("return [...document.querySelectorAll('[data-part=team-problem]')].map(p => p.innerText)")
        blocked = page.js("const w = document.getElementById('start-blocked');"
                          " return {hidden: w.hidden, text: w.innerText, disabled: document.getElementById('start').disabled}")
        _shot(page, "setup-independence-pending.png")
        # The next edit: the architecture reviewer to another family.
        _click(page, "#edit-design-reviewer")
        page.js("await until(() => document.getElementById('pick-design-reviewer-0')); return 1")
        _choose(page, "design-reviewer", 0, "kimi", "kimi/kimi-k3")
        page.js("await until(() => !document.getElementById('start').disabled, 20000); return 1")
        after = page.js("""const w = document.getElementById('start-blocked');
            return {hidden: w.hidden, text: w.innerText, disabled: document.getElementById('start').disabled, problems: [...document.querySelectorAll('[data-part=team-problem]')].map(p => p.innerText),
              builder: document.querySelector('li[data-agent=builder-a] > [data-part=agent-card]').innerText}""")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert refused is False, "not refused: an intermediate state of the team"
    assert "Claude Sonnet 5" in card and edited is True, "the edit is kept"
    # The conflict is said once, as Start's reason, naming the reviewer; not again in the list.
    assert not [p for p in problems if "shares a model family" in p], problems
    assert blocked["disabled"] and not blocked["hidden"] and "shares a model family" in blocked["text"], blocked
    assert "Architecture reviewer" in blocked["text"], blocked
    # Independent again: nothing waits on it, and both edits stand.
    assert not any("shares a model family" in p for p in after["problems"]), after
    assert after["disabled"] is False and after["hidden"], after
    assert "Claude Sonnet 5" in after["builder"]
    assert ap.get("builder").primary == _sel("glm-coding", "glm-coding/glm-5.3"), "run-only: no profile changed"


# A run-only edit is kept for the conversation in local storage, so a reload without this tab's
# session storage (another tab, a restarted browser) finds it; the page says it is kept until Start.
def test_run_only_edits_survive_a_reload_and_another_tab_until_start(world, tmp_path):
    _connect(world, *CONNECTIONS)
    _save_profiles(world)
    sid = _task(world)
    page = _open(world, tmp_path, "desktop", sid)
    try:
        intro = _text(page, "#team-intro")
        _click(page, "#edit-builder-a")
        page.js("await until(() => document.getElementById('pick-builder-a-0')); return 1")
        _choose(page, "builder-a", 0, "glm-coding", "glm-coding/glm-5.3-flash")
        page.js("await until(() => document.querySelector('li[data-agent=builder-a] [data-part=edited-tag]')); return 1")
        # A new tab's storage: this tab's session storage gone, the page loaded again.
        page.js("sessionStorage.clear(); location.reload(); return 1")
        page.js("await until(() => document.querySelector('li[data-agent=builder-a] > [data-part=agent-card]'), 30000); return 1")
        _settled(page)
        card = _text(page, "li[data-agent=builder-a] > [data-part=agent-card]")
        edited = page.js("return !!document.querySelector('li[data-agent=builder-a] [data-part=edited-tag]')")
        stored = page.js(f"return !!localStorage.getItem('haskap_setup:{sid}')")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert "kept for this conversation until you start it" in intro, intro
    assert "GLM-5.3-Flash" in card and edited is True, card
    assert stored
    assert ap.get("builder").primary == _sel("glm-coding", "glm-coding/glm-5.3"), "run-only: no profile changed"


# Moving the first backup down reorders the run's chain while the saved profile keeps its order.
def test_reordering_a_backup_is_a_run_edit_and_a_reload_returns_to_the_saved_profile(world, tmp_path):
    _connect(world, *CONNECTIONS)
    _save_profiles(world, builder=(_sel("glm-coding", "glm-coding/glm-5.3"),
                                   [_sel("kimi", "kimi/kimi-k3"), _sel("anthropic", "anthropic/claude-sonnet-5")]))
    sid = _task(world)
    page = _open(world, tmp_path, "desktop", sid)
    try:
        _click(page, "#edit-builder-a")
        page.js("await until(() => document.getElementById('pick-builder-a-2-down') || document.getElementById('pick-builder-a-1-down')); return 1")
        _click(page, "#pick-builder-a-1-down")
        _settled(page)
        order = page.js("return [...document.querySelectorAll('li[data-agent=builder-a] > [data-part=agent-card] [data-part=agent-chain] dd')].map(d => d.innerText)")
    finally:
        page.close()
    assert "Claude Sonnet 5" in order[1] and "Kimi K3" in order[2], order
    assert ap.get("builder").backups[0] == _sel("kimi", "kimi/kimi-k3"), "the saved order is untouched"


# --------------------------------------------------------------- hierarchy edits

# Making the builder a Lead Builder and adding a helper draws the helper under it with an
# announced Undo and the delegation limits; Undo removes the helper and no profile changes.
def test_a_person_can_make_an_agent_a_lead_and_add_a_helper(world, tmp_path):
    _connect(world, *CONNECTIONS)
    _save_profiles(world)
    sid = _task(world)
    assert _agent(_team(world, sid), "builder-a")["lead"] is False
    page = _open(world, tmp_path, "desktop", sid, height=1700)
    try:
        _click(page, "#edit-builder-a")
        page.js("await until(() => document.getElementById('lead-builder-a-lead-builder')); return 1")
        _click(page, "#lead-builder-a-lead-builder")
        _settled(page)
        page.js("await until(() => document.querySelector('li[data-agent=builder-a] [data-part=lead-tag]')); return 1")
        led = _text(page, "li[data-agent=builder-a] > [data-part=agent-card]")
        _click(page, "#add-child-go-builder-a")
        _settled(page)
        page.js("await until(() => document.querySelector('li[data-agent=builder-a] ul.agent-children li')); return 1")
        shape = _tree_shape(page)
        undo = page.js("const u = document.getElementById('team-undo');"
                       " return {role: u.getAttribute('role'), button: !!u.querySelector('#undo-edit')}")
        limits = page.js("return [...document.querySelectorAll('#delegation-limits input')].map(i => i.id)")
        _shot(page, "setup-hierarchy-edit.png")
        # Undo takes the helper away again.
        _click(page, "#undo-edit")
        _settled(page)
        after = _tree_shape(page)
        assert not page.errors, page.errors
    finally:
        page.close()
    assert "Lead Builder" in led and "Lead" in led
    assert shape["builder-a"] == ["builder-a--builder-helper"]
    assert undo == {"role": "status", "button": True}, "the edit is announced with its Undo"
    assert {"delegation-max_depth", "delegation-max_children", "delegation-concurrency"} <= set(limits)
    assert after["builder-a"] == []
    assert ap.get("lead-builder").primary == _sel("glm-coding", "glm-coding/glm-5.3"), "profiles untouched"


# Moving a helper under itself is refused by the validator with an alert and the tree unchanged.
def test_a_refused_hierarchy_edit_says_why_and_changes_nothing(world, tmp_path):
    _connect(world, *CONNECTIONS)
    _save_profiles(world)
    sid = _task(world, LEADS)
    page = _open(world, tmp_path, "desktop", sid, height=1700)
    try:
        before = _tree_shape(page)
        helper = "builder-a--builder-helper"
        # Moving the helper under itself is for the validator to refuse.
        page.js(f"""const sel = document.getElementById('edit-{helper}'); sel.click();
            await until(() => document.getElementById('move-{helper}')); return 1""")
        page.js(f"""const s = document.getElementById('move-{helper}');
            const o = document.createElement('option'); o.value = '{helper}'; o.textContent = 'itself'; s.append(o); s.value = '{helper}';
            document.getElementById('move-go-{helper}').click(); return 1""")
        page.js(f"await until(() => document.getElementById('refused-{helper}')); return 1")
        reason = page.js(f"const r = document.getElementById('refused-{helper}'); return {{role: r.getAttribute('role'), said: !!r.innerText.trim()}}")
        after = _tree_shape(page)
        _shot(page, "setup-hierarchy-refused.png")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert reason == {"role": "alert", "said": True}, reason
    assert after == before


# A removed helper leaves the tree; the workflow's own research slot has controls but no Remove.
def test_removing_a_helper_and_the_workflow_slot_that_cannot_be_removed(world, tmp_path):
    _connect(world, *CONNECTIONS)
    _save_profiles(world)
    sid = _task(world, LEADS)
    page = _open(world, tmp_path, "desktop", sid, height=1700)
    try:
        helper = "builder-a--research-helper"
        _click(page, f"#edit-{helper}")
        page.js(f"await until(() => document.getElementById('remove-{helper}')); return 1")
        _click(page, f"#remove-{helper}")
        _settled(page)
        shape = _tree_shape(page)
        _click(page, "#edit-research")
        page.js("await until(() => document.getElementById('agent-edit-research')); return 1")
        required = page.js("return {remove: !!document.getElementById('remove-research'),"
                           " controls: !!document.getElementById('agent-edit-research')}")
    finally:
        page.close()
    assert helper not in shape and helper not in shape["builder-a"]
    # Its controls are open (a removable helper had a Remove there, above), with no Remove for the workflow's slot.
    assert not required["remove"] and required["controls"]


# --------------------------------------------------------------- routing summary

# The routing summary lists each of the server's paid routes once with who uses them, without
# separate API and subscription lists; setting the spending limit lets Start go, clearing it
# holds Start again.
def test_the_routing_summary_is_the_servers_and_start_waits_for_the_approval(world, tmp_path):
    _connect(world, *CONNECTIONS)
    _save_profiles(world)
    sid = _task(world, LEADS)
    team = _team(world, sid)
    routing = team["routing"]
    assert routing["requires_allowance"] is True
    paid = {a["agent"] for a in routing["api_assigned"]}
    backed = {a["agent"] for a in routing["subscription_with_backup"]}
    assert "builder-a" in backed and "builder-a" not in paid
    assert "builder-a--builder-helper" in paid
    page = _open(world, tmp_path, "desktop", sid, height=1900)
    try:
        # One list: each paid route once, with the agents that start
        # on it and, marked "(backup)", those that reach it only as a backup.
        possible = page.js("""return [...document.querySelectorAll('#routing-possible [data-route]')].map(li =>
            ({route: li.dataset.route, model: li.dataset.model, text: li.innerText}))""")
        legacy = page.js("return [!!document.getElementById('routing-api'), !!document.getElementById('routing-sub')]")
        before = page.js("return {disabled: document.getElementById('start').disabled, why: document.getElementById('start-blocked').innerText,"
                         " limit: document.getElementById('wf-allowance').value, approve: !!document.getElementById('allowance-approve'),"
                         " estimate: !!document.getElementById('estimate')}")
        stated = page.js("return document.getElementById('routing').textContent.split('One limit for every paid call').length - 1")
        _shot(page, "setup-routing-summary.png", target="routing")
        # Setting the one limit is the approval: no box to tick, nothing per agent.
        page.js("const i = document.getElementById('wf-allowance'); i.value = '12'; i.dispatchEvent(new Event('change')); return 1")
        _settled(page)
        page.js("await until(() => !document.getElementById('start').disabled); return 1")
        after = page.js("return {disabled: document.getElementById('start').disabled, hidden: document.getElementById('start-blocked').hidden}")
        # Clearing it withdraws it, and Start waits again.
        page.js("const i = document.getElementById('wf-allowance'); i.value = ''; i.dispatchEvent(new Event('change')); return 1")
        _settled(page)
        page.js("await until(() => document.getElementById('start').disabled); return 1")
        # Said once, as Start's reason (no second note in the spending section).
        cleared = page.js("return document.getElementById('start-blocked').innerText.includes('Set the API spending limit')"
                          " && !document.getElementById('approval-needed')")
        assert not page.errors, page.errors
    finally:
        page.close()
    # Every paid route of the server's summary once, with who could use it; no per-agent chain paragraphs.
    keys = [(p["route"], p["model"]) for p in possible]
    want = {(a["route"], a["model"]) for a in routing["api_assigned"] + routing["possible_api_routes"]}
    assert len(keys) == len(set(keys)) and set(keys) == want, (keys, want)
    for a in routing["api_assigned"]:
        assert any(p["model"] == a["model"] and a["name"] in p["text"] for p in possible), (a, possible)
    k26 = next(p["text"] for p in possible if p["model"] == "kimi/kimi-k2.6")
    assert "Lead Builder, backup" in k26, k26
    assert legacy == [False, False]
    assert before["disabled"] and "spending limit" in before["why"] and before["limit"] == ""
    assert before["approve"] is False and before["estimate"] is False, "no checkbox, no forecast"
    assert stated == 1, "said once"
    assert after["disabled"] is False and after["hidden"] is True
    assert cleared is True


# Writes a ChatGPT plan sign-in on record (what Continue with ChatGPT writes), so the route is
# connected and offers these models.
# Side effects: saves the "openai" subscription store record.
def _sign_in_chatgpt():
    import time

    from harness.subscription import store

    store.save("openai", {"refresh_token": "r", "access_token": "a", "expires_at": time.time() + 3600,
                          "email": "owner@example.test", "plan": "plus", "connected_at": time.time(),
                          "models": ["gpt-5.6-terra", "gpt-5.6-sol"]})


# The builder and research on the GLM Coding Plan and everyone else on a ChatGPT plan: nothing can
# bill an API key, so there is no spending section, no dollar figure, and Start is not held.
def test_a_team_with_no_api_route_needs_no_approval(world, tmp_path):
    _connect(world, "glm-coding")
    _sign_in_chatgpt()
    plan = _sel("glm-coding", "glm-coding/glm-5.3")
    gpt = _sel("chatgpt", "openai/gpt-5.6-terra")
    for pid, sel in {"research": plan, "builder": plan, "reviewer-security": gpt,
                     "reviewer-architecture": _sel("chatgpt", "openai/gpt-5.6-sol"), "coordinator": gpt,
                     "dependency-check": gpt, "escalation": gpt, "documentation": plan}.items():
        status, out = _api(world, "PUT", f"/api/agent-profiles/{pid}", {"primary": sel, "backups": []})
        assert status == 200, (pid, out)
    sid = _task(world)
    team = _team(world, sid)
    assert team["routing"]["requires_allowance"] is False and team["routing"]["possible_api_routes"] == []
    page = _open(world, tmp_path, "desktop", sid)
    try:
        page.js("await until(() => !document.getElementById('start').disabled, 20000); return 1")
        has = page.js("return {limit: !!document.getElementById('wf-allowance'), hidden: document.getElementById('routing').hidden,"
                      " estimate: !!document.getElementById('estimate'), dollars: /\\$\\d/.test(['routing', 'limits', 'team'].map(id => document.getElementById(id).innerText).join(' ')),"
                      " paid: document.querySelectorAll('#routing-possible [data-route]').length}")
        _shot(page, "setup-subscriptions-only.png", target="routing")
    finally:
        page.close()
    # No API spending section, no forecast and no dollar figure at all.
    assert has == {"limit": False, "hidden": True, "estimate": False, "dollars": False, "paid": 0}, has


# The on-exhaustion choice offers pause or save-and-resume and keeps the value chosen.
def test_the_exhaustion_choice_is_a_run_level_setting(world, tmp_path):
    _connect(world, *CONNECTIONS)
    _save_profiles(world)
    sid = _task(world)
    page = _open(world, tmp_path, "desktop", sid)
    try:
        options = page.js("return [...document.querySelectorAll('#on-exhaustion option')].map(o => o.textContent)")
        page.js("const s = document.getElementById('on-exhaustion'); s.value = 'save_and_resume'; s.dispatchEvent(new Event('change')); return 1")
        _settled(page)
        value = page.js("return document.getElementById('on-exhaustion').value")
    finally:
        page.close()
    assert options == ["Pause and ask me", "Save the work and resume when the provider says the limit resets"]
    assert value == "save_and_resume"


# --------------------------------------------------------------- vision recovery

# A change checked by the visual inspector (it reads the screenshots): Browser validation with
# its appearance option.
VISION_STACK = ["prepare", "implement", "browser-validation", "browser-screenshots",
                "independent-review"]


# Creates a task whose workflow includes visual review and needs vision. Returns: the session id.
def _vision_task(w):
    return _task(w, {"stack": VISION_STACK, "builders": 1,
                     "delegation": False, "variants": {}, "hierarchy": {"leads": [], "limits": {}},
                     "verification": [], "needs": ["vision"], "rounds": 3, "continuation": "ask",
                     "explanation": "", "notes": []})


# With no connected model that reads images the page shows one no_credentials message; with an
# Anthropic key turned off it shows one not_permitted message linking to that provider.
def test_vision_recovery_is_one_message_that_tells_not_connected_from_not_permitted(world, tmp_path):
    # Only the GLM Coding Plan is connected (the journey's stand-in keys for OpenAI and Anthropic
    # are disconnected): no connected model reads images, and that is said once.
    _connect(world, "glm-coding")
    for route in ("openai", "anthropic"):
        assert _api(world, "POST", f"/api/providers/{route}/disconnect", {})[0] == 200
    only = {pid: (_sel("glm-coding", "glm-coding/glm-5.3"), []) for pid in PROFILES}
    _save_profiles(world, **only)
    sid = _vision_task(world)
    page = _open(world, tmp_path, "desktop", sid)
    try:
        none = page.js("return {n: document.querySelectorAll('#vision-recovery').length, state: document.getElementById('vision-recovery').dataset.state,"
                       " links: [...document.querySelectorAll('#vision-recovery a')].map(a => a.getAttribute('href'))}")
        body = page.js("return document.body.innerText")
        _shot(page, "setup-vision-recovery-not-connected.png", target="recommendation")
    finally:
        page.close()
    from harness.providers import accounts
    from harness.workflow import resolve

    said = resolve.vision_recovery(accounts.routes())
    assert none["n"] == 1 and none["state"] == said["state"] == "no_credentials", none
    assert any(h.startswith("#settings/providers/") for h in none["links"])
    assert body.count(said["message"]) == 1, "one message, not one per role"
    # An Anthropic key that exists but is turned off is a different message.
    _connect(world, "anthropic")
    assert _api(world, "POST", "/api/providers/anthropic/switch", {"on": False})[0] == 200
    page = _open(world, tmp_path, "desktop", sid, name="chrome2")
    try:
        off = page.js("return {n: document.querySelectorAll('#vision-recovery').length, state: document.getElementById('vision-recovery').dataset.state,"
                      " links: [...document.querySelectorAll('#vision-recovery a')].map(a => a.getAttribute('href'))}")
        body = page.js("return document.body.innerText")
        _shot(page, "setup-vision-recovery-not-permitted.png", target="recommendation")
    finally:
        page.close()
    said = resolve.vision_recovery(accounts.routes())
    assert off["n"] == 1 and off["state"] == said["state"] == "not_permitted", off
    assert off["links"] == ["#settings/providers/anthropic"], off
    assert body.count(said["message"]) == 1, "one message, not one per role"


# --------------------------------------------------------------- phone layouts

# On a phone, every visible label and value pair in the team and routing stacks with a wide value,
# no list entry overflows, the page fits, and the last control stays above the start bar.
def test_label_and_value_pairs_stack_on_a_phone_and_start_stays_reachable(world, tmp_path):
    _connect(world, *CONNECTIONS)
    _save_profiles(world)
    sid = _task(world, LEADS)
    page = _open(world, tmp_path, "phone", sid)
    try:
        _click(page, "#edit-builder-a")
        page.js("await until(() => document.getElementById('agent-edit-builder-a')); return 1")
        _click(page, "#backups-builder-a")
        page.js("await until(() => !document.getElementById('chain-builder-a').hidden); return 1")
        pairs = page.js("""const out = [];
            for (const dl of document.querySelectorAll('#team dl, #routing dl')) {
              if (!dl.checkVisibility()) continue;     // an agent's ordered list, shown on request
              const dts = [...dl.querySelectorAll(':scope > dt')];
              for (const dt of dts) { const dd = dt.nextElementSibling; if (!dd) continue;
                const a = dt.getBoundingClientRect(), b = dd.getBoundingClientRect();
                out.push({label: dt.innerText, stacked: b.top >= a.bottom - 1 && Math.abs(a.left - b.left) < 2, valueWidth: b.width}); } }
            return out""")
        # No routing entry or chain value is wider than its own box.
        overflow = page.js("""const bad = [];
            const ls = [...document.querySelectorAll('#routing li, [data-part=agent-chain] dd')];
            for (const e of ls) if (e.scrollWidth > e.clientWidth + 1) bad.push(e.innerText.slice(0, 40));
            return bad""")
        _fits(page)
        _shot(page, "setup-phone-agent-editor.png", target="agent-builder-a")
        # The last control is reachable above the start bar: scroll to the end, the bar is below it.
        reach = page.js("""const chat = document.getElementById('chat'); chat.scrollTop = chat.scrollHeight;
            const last = [...document.querySelectorAll('#where, #limits')].pop().getBoundingClientRect();
            const bar = document.getElementById('actionbar').getBoundingClientRect();
            return {lastBottom: last.bottom, barTop: bar.top, start: document.getElementById('start').getBoundingClientRect().bottom, win: innerHeight}""")
        _shot(page, "setup-phone-layout.png", target="routing")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert pairs and all(p["stacked"] for p in pairs), [p for p in pairs if not p["stacked"]]
    assert all(p["valueWidth"] > 200 for p in pairs), [p for p in pairs if p["valueWidth"] <= 200]
    assert not overflow, overflow
    assert reach["lastBottom"] <= reach["barTop"] + 1 and reach["start"] <= reach["win"], reach


# ------------------------------------------------------------------ keyboard

# Every team control is labelled; arrows move between cards and fold or unfold a lead's helpers,
# Enter and Tab reach the model picker, and choosing from it is a run edit that saves nothing.
def test_the_tree_is_operable_from_the_keyboard_alone(world, tmp_path):
    _connect(world, *CONNECTIONS)
    _save_profiles(world)
    sid = _task(world, LEADS)
    page = _open(world, tmp_path, "desktop", sid, height=1400)
    try:
        unlabeled = page.js("""return [...document.querySelectorAll('#team button, #team select, #team input')]
            .filter(i => !i.disabled && !(i.labels && i.labels.length) && !i.getAttribute('aria-label') && !i.innerText.trim()).map(i => i.id)""")
        page.js("document.getElementById('edit-research').focus(); return 1")
        order = [_active(page)]
        for _ in range(2):
            _arrow(page, "ArrowDown")
            order.append(_active(page))
        # Left on a lead with helpers folds them; Right unfolds.
        page.js("document.getElementById('edit-builder-a').focus(); return 1")
        _arrow(page, "ArrowLeft")
        folded = page.js("return document.querySelectorAll('li[data-agent=builder-a] ul.agent-children').length")
        page.js("await until(() => document.activeElement.id === 'edit-builder-a'); return 1")
        _arrow(page, "ArrowRight")
        unfolded = page.js("return document.querySelectorAll('li[data-agent=builder-a] ul.agent-children').length")
        # Enter opens the controls; Tab reaches the model picker; Enter opens its search and list
        # (a combobox: the option it points at is its active descendant); arrows and Enter choose.
        page.js("document.getElementById('edit-research').focus(); return 1")
        _enter(page)
        page.js("await until(() => document.getElementById('agent-edit-research')); return 1")
        expanded = page.js("return document.getElementById('edit-research').getAttribute('aria-expanded')")
        page.press("Tab")
        reached = _active(page)
        _enter(page)
        page.js("await until(() => document.activeElement.id === 'pick-research-0-search'"
                " && document.activeElement.getAttribute('aria-activedescendant')); return 1")
        _arrow(page, "ArrowDown")
        _enter(page)
        _settled(page)
        page.js("await until(() => document.querySelector('li[data-agent=research] [data-part=edited-tag]')); return 1")
        focus_back = _active(page)
        assert not page.errors, page.errors
    finally:
        page.close()
    assert not unlabeled, unlabeled
    assert order[0] == "edit-research" and order[1] != order[0] and order[2] != order[1], order
    assert folded == 0 and unfolded == 1
    assert expanded == "true" and reached == "pick-research-0"
    assert focus_back == "pick-research-0"
    assert ap.get("research").primary == _sel("anthropic", "anthropic/claude-sonnet-5"), "a run edit saved nothing"


# ---------------------------------------------------- mixed GLM and vision team

# With GLM on every text role, the visual inspector shows Claude with its GPT backup, and no agent
# that needs vision (the Task Planner included) starts on a GLM model.
def test_a_mixed_team_has_glm_on_text_and_a_vision_model_on_images(world, tmp_path):
    _connect(world, *CONNECTIONS)
    mixed = {pid: (_sel("glm-coding", "glm-coding/glm-5.3"), [_sel("kimi", "kimi/kimi-k3")]) for pid in PROFILES}
    mixed["visual-inspector"] = (_sel("anthropic", "anthropic/claude-sonnet-5"), [_sel("openai", "openai/gpt-5.6-sol")])
    mixed["browser-acceptance"] = mixed["visual-inspector"]
    # The Task Planner sees pictures itself, so it is never on GLM.
    mixed["spec"] = (_sel("anthropic", "anthropic/claude-sonnet-5"), [])
    mixed["reviewer-security"] = (_sel("openai", "openai/gpt-5.6-terra"), [])
    mixed["reviewer-architecture"] = (_sel("anthropic", "anthropic/claude-opus-5"), [])
    _save_profiles(world, **mixed)
    sid = _task(world, {"stack": VISION_STACK, "builders": 1,
                        "delegation": False, "variants": {}, "hierarchy": {"leads": [], "limits": {}}, "verification": [],
                        "needs": ["vision"], "rounds": 3, "continuation": "ask", "explanation": "", "notes": []})
    page = _open(world, tmp_path, "desktop", sid, height=2000)
    try:
        # The card says the model in use; its backup is in its ordered list (shown on request).
        vision = page.js("return document.querySelector('li[data-agent=visual-inspector] > [data-part=agent-card]').textContent")
        glm = _text(page, "li[data-agent=builder-a] > [data-part=agent-card]")
        _shot(page, "setup-mixed-glm-vision.png")
    finally:
        page.close()
    assert "Claude Sonnet 5" in vision and "GPT-5.6 Sol" in vision and "GLM" not in vision
    assert "GLM-5.3" in glm
    team = _team(world, sid)
    assert all("vision" not in a.get("needs", []) or not a["chain"][0]["model"].startswith("glm") for a in team["agents"])


# ------------------------------------------------- the run view's phone layouts

# On a phone, the run's Usage details dialog puts each label above a value at least 200 px wide
# and does not scroll sideways.
def test_the_usage_dialog_stacks_label_above_value_on_a_phone(world, tmp_path):
    from harness.record import events
    from tests.support import audit_fixture as F
    from tests.support.browser import Page

    run_id = "run-glm-plan-phone"
    F.write(
        world["tmp"] / "runs" / run_id, F.run_start(),
        events.BillingRoutes(policy="subscription_first", provider="glm-coding", fallback_usd=2.0,
                             fallback_on=[], plan_roles=[["builder", "glm-coding/glm-5.3"]]),
        events.PlanCall(call_id="c1", stage="build", role="builder", model="glm-coding/glm-5.3",
                        provider="glm-coding", outcome="completed", requests=4,
                        input_tokens=5000, output_tokens=700),
        F.outcome("ready_for_pr"), F.run_end())
    # The run's definition holds the agent's chain: where its work is billed.
    from harness.workflow import definition as wf
    from tests.support.chain_billing import agents_for

    wf.save(world["tmp"] / "runs" / run_id, {"version": 4, "parameters": {
        "stack": ["implement"], "agents": agents_for(("builder", "glm-coding", "glm-coding/glm-5.3")),
        "on_chain_exhausted": "pause"}})
    width, height = SIZES["phone"]
    page = Page(tmp_path / "chrome", width=width, height=height)
    try:
        signin.open_signed_in(page, world, f"/#run/{run_id}")
        page.js("await until(() => document.getElementById('billing-details'), 30000); return 1")
        page.js("document.getElementById('billing-details').click(); await until(() => document.querySelector('[role=dialog] dl')); return 1")
        pairs = page.js("""const out = [];
            for (const dt of document.querySelectorAll('[role=dialog] dl > dt')) { const dd = dt.nextElementSibling;
              const a = dt.getBoundingClientRect(), b = dd.getBoundingClientRect();
              out.push({label: dt.innerText, stacked: b.top >= a.bottom - 1 && Math.abs(a.left - b.left) < 2, width: b.width}); }
            return out""")
        wide = page.js("const s = document.querySelector('[role=dialog]'); return [s.scrollWidth, s.clientWidth, document.documentElement.scrollWidth, innerWidth]")
        _shot(page, "run-usage-details-phone.png", target="thread")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert pairs and all(p["stacked"] and p["width"] > 200 for p in pairs), pairs
    assert wide[0] <= wide[1] and wide[2] <= wide[3], wide


# ------------------------------------------------- links, and saved teams

# A missing profile's link opens that profile page, and Back returns to the setup page.
def test_a_profile_link_opens_that_profile_and_back_returns_to_the_unchanged_setup(world, tmp_path):
    _connect(world, *CONNECTIONS)
    sid = _task(world)
    page = _open(world, tmp_path, "desktop", sid)
    try:
        href = page.js("return document.querySelector('#setup-missing a').getAttribute('href')")
        page.js("document.querySelector('#setup-missing a').click();"
                f" await until(() => location.hash === {json.dumps(href)} && !document.getElementById('team')); return 1")
        profile_page = page.js("return document.getElementById('thread').innerText.slice(0, 200)")
        page.js("history.back(); await until(() => location.hash.startsWith('#setup/') && document.getElementById('setup-missing')"
                " && document.querySelector('ul.agent-tree:not([aria-busy=true])')); return 1")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert href.startswith("#agent-profiles/") and profile_page.strip()


# A saved team keeps the run edit of the builder's model but never the spending approval, and
# using it on a new page brings the edit back without changing any profile.
def test_a_saved_team_keeps_a_run_edit_and_never_an_approval(world, tmp_path):
    _connect(world, *CONNECTIONS)
    _save_profiles(world)
    sid = _task(world)
    page = _open(world, tmp_path, "desktop", sid)
    try:
        _click(page, "#edit-builder-a")
        page.js("await until(() => document.getElementById('pick-builder-a-0')); return 1")
        _choose(page, "builder-a", 0, "glm-coding", "glm-coding/glm-5.3-flash")
        page.js("const i = await until(() => document.getElementById('wf-allowance')); i.value = '7';"
                " i.dispatchEvent(new Event('change')); return 1")
        _settled(page)
        _click(page, "#saved-teams")
        page.js("const n = await until(() => document.getElementById('team-name')); n.value = 'Flash builder'; return 1")
        _click(page, "#save-team")
        page.js("await until(() => document.querySelector('[role=dialog] .pmsg').innerText.startsWith('Saved as')); return 1")
        [kept] = [t for t in _api(world, "GET", "/api/teams")[1]["teams"] if t["name"] == "Flash builder"]
        page.js("document.querySelector('[role=dialog] [data-part=dialog-actions] button').click(); return 1")
        # A new page: nothing carried over but the saved team.
        page.close()
        page = _open(world, tmp_path, "desktop", sid, name="chrome2")
        before = page.js("return [document.querySelector('li[data-agent=builder-a] [data-part=agent-chain] dd').innerText,"
                         " document.getElementById('wf-allowance').value !== '']")
        _click(page, "#saved-teams")
        _click(page, f"#use-team-{kept['id']}")
        _settled(page)
        after = page.js("return [document.querySelector('li[data-agent=builder-a] [data-part=agent-chain] dd').innerText,"
                        " document.getElementById('wf-allowance').value !== '']")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert kept["parameters"]["agents"]["builder-a"]["chain"][0]["model"] == "glm-coding/glm-5.3-flash"
    assert kept["parameters"]["allowance_approved"] is False
    assert "GLM-5.3 (Coding Plan)" in before[0] and before[1] is False
    assert "GLM-5.3-Flash" in after[0] and after[1] is False, "the saved choice is back; the approval is for a run"
    assert ap.get("builder").primary == _sel("glm-coding", "glm-coding/glm-5.3"), "no profile changed"


# ------------------------------------------------- the other edits

# The research helper moves from the Lead Builder to a Lead Reviewer, the test engineer joins and
# leaves with its component, Team settings opens and closes, and resetting the security reviewer
# takes the moved helper along; the profiles never change.
def test_a_helper_moves_to_another_lead_and_an_added_agent_can_be_taken_away(world, tmp_path):
    _connect(world, *CONNECTIONS)
    _save_profiles(world, **{"lead-reviewer": (_sel("anthropic", "anthropic/claude-opus-5"), []),
                             "reviewer-helper": (_sel("anthropic", "anthropic/claude-sonnet-5"), []),
                             "test-engineer": (_sel("anthropic", "anthropic/claude-sonnet-4-6"), [])})
    before = _saved()
    sid = _task(world, LEADS)
    helper = "builder-a--research-helper"
    page = _open(world, tmp_path, "desktop", sid, height=1900)
    try:
        # The security reviewer becomes a Lead Reviewer; then the research helper is moved under it.
        _click(page, "#edit-security-reviewer")
        _click(page, "#lead-security-reviewer-lead-reviewer")
        _settled(page)
        page.js("await until(() => document.querySelector('li[data-agent=security-reviewer] [data-part=lead-tag]')); return 1")
        _click(page, f"#edit-{helper}")
        page.js(f"const s = await until(() => document.getElementById('move-{helper}'));"
                " s.value = 'security-reviewer'; return s.value")
        _click(page, f"#move-go-{helper}")
        _settled(page)
        page.js(f"await until(() => document.querySelector('li[data-agent=security-reviewer] ul.agent-children li[data-agent=\"{helper}\"]')); return 1")
        shape = _tree_shape(page)
        # An option's agent joins the team with it, and leaves with it
        # (roles are never optional: the workflow's stack says who takes part).
        _click(page, "#stack-implement-delegated input[data-option=tests_first]")
        page.js("await until(() => document.getElementById('agent-test-engineer')); return 1")
        _settled(page)
        _click(page, "#stack-implement-delegated input[data-option=tests_first]")
        page.js("await until(() => !document.getElementById('agent-test-engineer')); return 1")
        _settled(page)
        # Team settings still opens and closes without the parts that moved into the tree.
        _click(page, "#customise")
        sheet = page.js("return (await until(() => document.querySelector('[role=dialog]'))).innerText")
        page.js("[...document.querySelectorAll('[role=dialog] button')].find(b => b.textContent === 'Done').click();"
                " await until(() => !document.querySelector('[role=dialog]')); return 1")
        # Undo my changes to one agent: back to what the server proposed.
        _click(page, "#reset-security-reviewer")        # its controls are still open from the first edit
        _settled(page)
        page.js("await until(() => !document.querySelector('li[data-agent=security-reviewer] [data-part=edited-tag]')); return 1")
        again = _tree_shape(page)
        assert not page.errors, page.errors
    finally:
        page.close()
    assert shape["security-reviewer"] == [helper] and shape["builder-a"] == ["builder-a--builder-helper"], shape
    assert "Leads" not in sheet and "Delegation" not in sheet and "model" not in sheet.lower(), sheet
    assert again["security-reviewer"] == [], "the lead reviewer was an edit of mine, so undoing it takes the helper along"
    assert _saved() == before


# ------------------------------------------------- the run page, from its own records

# An audit log whose last line is unfinished: the Raw records view says it is still being written
# and shows the rest.
def test_raw_records_say_when_the_last_line_was_unfinished(world, tmp_path):
    from tests.support import audit_fixture as F
    from tests.support.browser import Page

    run_dir = world["tmp"] / "runs" / "run-unfinished-tail"
    F.write(run_dir, F.run_start(objective="raw records"),
            F.build(candidate_id="candidate-a", builder_id="builder-anthropic", branch="harness/x/a"),
            F.outcome("ready_for_pr"), F.run_end())
    with open(run_dir / "audit.jsonl", "a", encoding="utf-8") as fh:
        fh.write('{"event": "run_e')            # a line still being written
    page = Page(tmp_path / "chrome")
    try:
        signin.open_signed_in(page, world, "/#run/run-unfinished-tail/activity")
        page.js("await until(() => document.querySelector('[data-part=activity-step]'), 30000); document.querySelector('[data-part=activity-step]').click(); return 1")
        page.js("(await until(() => [...document.querySelectorAll('button')].find(b => b.textContent === 'Raw records'))).click(); return 1")
        text = page.js("return (await until(() => [...document.querySelectorAll('.modal')].find(m => m.innerText.includes('Audit records')))).innerText")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert "still being written" in text and "Audit records" in text


# builder_names reads a run's builder slots and models from its saved definition, never from the
# current configuration (load_config is made to fail).
def test_a_runs_builder_names_come_from_its_own_definition_not_todays_configuration(world, monkeypatch, tmp_path):
    from harness import config as config_mod
    from harness.workflow import definition as wf

    saved = {"parameters": {"builders": 2, "models": {"builder-a": "anthropic/claude-opus-5"},
                            "agents": {"builder-a": {"profile": "builder", "parent": None, "edited": False,
                                                     "chain": [{"route": "glm-coding", "model": "glm-coding/glm-5.3"}]},
                                       "builder-b": {"profile": "builder", "parent": None, "edited": False,
                                                     "chain": [{"route": "anthropic", "model": "anthropic/claude-sonnet-5"},
                                                               {"route": "kimi", "model": "kimi/kimi-k3"}]}}}}
    monkeypatch.setattr(wf, "load_saved", lambda run_dir: saved)

    # Fails the test if the current configuration is read.
    def boom(*a, **k):
        raise AssertionError("today's configuration was read")

    monkeypatch.setattr(config_mod, "load_config", boom)
    names = world["state"].builder_names(tmp_path / "run-x")
    assert names == {"builder-glm-coding": {"slot": "builder-a", "letter": "A", "name": "Builder A", "model": "glm-coding/glm-5.3"},
                     "builder-anthropic": {"slot": "builder-b", "letter": "B", "name": "Builder B", "model": "anthropic/claude-sonnet-5"}}


# Task settings shows each agent's chain as the run's definition recorded it, even after the
# builder's profile is saved differently.
def test_task_settings_read_each_agents_chain_as_the_run_recorded_it(world, tmp_path):
    from harness.workflow import definition as wf
    from tests.support import audit_fixture as F
    from tests.support.browser import Page

    _connect(world, *CONNECTIONS)
    _save_profiles(world)
    sid = _task(world, LEADS)
    params = _api(world, "GET", f"/api/setup?session={sid}")[1]["parameters"]
    params["allowance_approved"] = True
    status, checked = _api(world, "POST", "/api/workflow/check", {"version": 4, "parameters": params})
    assert status == 200 and checked["ok"], json.dumps(checked)[:800]
    run_dir = world["tmp"] / "runs" / "run-task-settings"
    F.write(run_dir, F.run_start(objective="task settings"), F.outcome("ready_for_pr"), F.run_end())
    wf.save(run_dir, checked["definition"])
    # Whatever is saved afterwards, the run reads as it recorded.
    _save_profiles(world, builder=(_sel("anthropic", "anthropic/claude-opus-5"), []))
    page = Page(tmp_path / "chrome")
    try:
        signin.open_signed_in(page, world, "/#run/run-task-settings")
        page.js("(await until(() => document.getElementById('run-diagnostics'))).click();"
                " (await until(() => document.getElementById('menu-task-settings'))).click(); return 1")
        text = page.js("return (await until(() => [...document.querySelectorAll('.modal')].find(m => m.innerText.includes('Recorded when this run started')))).innerText")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert "Lead Builder" in text and "GLM-5.3 (Coding Plan) · GLM Coding Plan" in text and "then Kimi K2.6" in text
    assert "helper under Lead Builder" in text and "Pause and ask me" in text
    import re

    assert re.search(r"Lead Builder\s+GLM-5.3 \(Coding Plan\)", text), "the builder is as recorded, not as saved since"


# Turning the Lead Builder back into the plain Builder takes its helpers with it; Undo restores
# the lead and its helpers.
def test_a_lead_can_go_back_to_the_plain_role_and_its_helpers_go_with_it(world, tmp_path):
    _connect(world, *CONNECTIONS)
    _save_profiles(world)
    sid = _task(world, LEADS)
    page = _open(world, tmp_path, "desktop", sid, height=1500)
    try:
        before = _tree_shape(page)
        _click(page, "#edit-builder-a")
        _click(page, "#unlead-builder-a-builder")
        _settled(page)
        page.js("await until(() => !document.querySelector('li[data-agent=builder-a] ul.agent-children')); return 1")
        after = _tree_shape(page)
        card = _text(page, "li[data-agent=builder-a] > [data-part=agent-card]")
        _click(page, "#undo-edit")
        _settled(page)
        undone = _tree_shape(page)
        assert not page.errors, page.errors
    finally:
        page.close()
    assert before["builder-a"] and after["builder-a"] == []
    assert card.startswith("Builder") and "Lead Builder" not in card.split("\n")[0]
    assert undone == before, "Undo brings the lead and its helpers back"


# Through /api/workflow/check: a helper moved into the architecture reviewer's only family is a problem
# with code reviewer_independence (not a code-less refusal); with the reviewer moved too the team
# checks clean, whichever edit comes first.
def test_the_independence_conflict_is_a_state_in_either_edit_order(world):
    _connect(world, *CONNECTIONS)
    _save_profiles(world, **{"reviewer-architecture": (_sel("anthropic", "anthropic/claude-opus-5"), [])})
    sid = _task(world, {"stack": ["prepare", "test-design", "implement-delegated", "independent-review"],
                        "builders": 1, "delegation": True,
                        "variants": {"builder": "lead-builder"},
                        "hierarchy": {"leads": [{"role": "builder", "lead": "lead-builder",
                                                 "children": ["builder-helper"], "why": "x"}],
                                      "limits": {"max_depth": 1, "max_children": 4, "concurrency": 3}},
                        "verification": [], "needs": [], "rounds": 3,
                        "continuation": "wait", "explanation": "x", "notes": []})
    status, s = _api(world, "GET", f"/api/setup?session={sid}")
    assert status == 200 and s["ok"], s
    params = s["parameters"]
    helper = next(k for k, a in params["agents"].items() if a.get("parent") == "builder-a")

    # Checks parameters p with the server.
    # Returns: (the "shares a model family" problems, the response).
    def check(p):
        status, r = _api(world, "POST", "/api/workflow/check", {"version": 4, "parameters": p, "session": sid})
        assert status in (200, 400, 422), r
        return [x for x in [*((r.get("team") or {}).get("problems") or []), *(r.get("problems") or [])]
                if "shares a model family" in x.get("message", "")], r

    # 1. The helper first: into the architecture reviewer's (only) family.
    p1 = json.loads(json.dumps(params))
    p1["agents"][helper] = {**p1["agents"][helper], "chain": [_sel("anthropic", "anthropic/claude-sonnet-5")],
                            "edited": True}
    conflict, r1 = check(p1)
    assert conflict and all(x.get("code") == "reviewer_independence" for x in conflict), conflict
    assert not r1.get("ok")
    # 2. Then the reviewer off it: clean.
    p2 = json.loads(json.dumps(p1))
    p2["agents"]["design-reviewer"] = {**p2["agents"]["design-reviewer"],
                                       "chain": [_sel("openai", "openai/gpt-5.6-terra")], "edited": True}
    conflict2, _ = check(p2)
    assert conflict2 == []
    # The other order reaches the same team, through no conflict at all.
    p3 = json.loads(json.dumps(params))
    p3["agents"]["design-reviewer"] = p2["agents"]["design-reviewer"]
    assert check(p3)[0] == []
    p3["agents"][helper] = p1["agents"][helper]
    assert check(p3)[0] == [] and p3["agents"] == p2["agents"]
