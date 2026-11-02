# tests/journeys/test_default_setup.py
# Purpose: Checks the default configuration end to end through the real UI server's
#   routes, as a signed-in person uses the Agent profiles page and the setup page over
#   HTTP.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Covered: a fresh installation applies the recommended setup and every
# supported workflow, single and composed, passes the Start check (Research and
# the Evaluator on different model families, reviewers outside every builder's
# family, the web search settings with the Evaluator and reviewers Off); applying
# the recommended setup keeps customised profiles; a turned-off or limited
# connection falls to the next tier, and a profile with nothing usable is
# refused at Start with the agent named; a ticked replacement is previewed,
# applied and restored from its backup; combinations that cannot work are
# refused before Start with what to do. The connections are simulated
# (accounts.routes answers from tests/support/team_world.py); nothing is sent to
# a provider. A run's own process does not see these simulated connections, so
# the Start check here is the server's.

from __future__ import annotations

import json
import urllib.error
import urllib.request

import pytest

from harness import providers
from harness.providers import accounts
from harness.runtime import agent_profiles as ap
from harness.runtime import profile_defaults as pd
from tests.support import signin
from tests.support import team_world as tw

WORLDS = {"four": ("claude-code", "chatgpt", "kimi-code", "glm-coding"),
          "live": ("claude-code", "chatgpt", "kimi-code"),
          "claude-chatgpt": ("claude-code", "chatgpt"),
          "no-claude": ("chatgpt", "kimi-code")}
CHANGE = ["prepare", "implement", "independent-review"]
# Every workflow the setup page can start, alone or with what it needs.
SUPPORTED = [["prepare"], ["evidence-research"], ["computational-research"], ["browser-validation"],
             ["browser-validation", "browser-screenshots"], ["implement", "independent-review"],
             ["implement-delegated", "independent-review"],
             ["diagnose-repair", "independent-review"],
             ["measured-optimization", "independent-review"],
             ["long-horizon", "independent-review"], ["quality-refinement", "independent-review"]]
COMPOSED = [["prepare", "long-horizon", "quality-refinement", "independent-review"],
            ["prepare", "long-horizon", "quality-refinement", "browser-validation",
             "independent-review"]]
JUDGES = ("evaluator", "reviewer-security", "reviewer-architecture")


# Sends one JSON request to the UI with the signed-in session header.
# Returns: (HTTP status, decoded JSON body), also for HTTP error answers.
def call(ui, method, path, body=None):
    req = urllib.request.Request(ui["base"] + path, method=method,
                                 data=json.dumps(body).encode() if body is not None else None)
    req.add_header(signin.HEADER, ui["session"])
    if body is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


# Reads the setup page's team for stack from the saved profiles, optionally edits its
# parameters, then posts the check Start makes.
# Returns: The /api/workflow/check answer.
def start_check(ui, stack, edit=None) -> dict:
    s, setup = call(ui, "GET", "/api/setup?stack=" + ",".join(stack))
    assert s == 200 and setup.get("parameters"), (stack, setup)
    params = setup["parameters"]
    if edit:
        edit(params)
    s, checked = call(ui, "POST", "/api/workflow/check", {"parameters": params, "version": 4})
    assert s == 200, checked
    return checked


# Applies the recommended setup as the page does: gets the preview (with include as the
# profiles ticked for replacement), then posts Apply with its digest.
# Returns: The Apply answer with the preview added under "preview".
def apply_recommended(ui, include=()) -> dict:
    s, preview = call(ui, "GET", "/api/profile-defaults"
                      + ("?include=" + ",".join(include) if include else ""))
    assert s == 200 and preview["digest"], preview
    s, out = call(ui, "POST", "/api/profile-defaults/apply",
                  {"digest": preview["digest"], "include": list(include)})
    assert s == 200 and out["ok"], out
    return {"preview": preview, **out}


# Returns: The model family of a chain entry's model.
def family(e: dict) -> str:
    return providers.family_of(e["model"])


# Function-scoped fixture: the conftest journey UI with every profile cleared and no
# backup, as on a fresh installation.
@pytest.fixture
def fresh(journey):
    for d in ap.PROFILES:
        ap.clear(d.id)
    assert ap.saved() == {} and pd.backups() == []
    return journey


# For each set of connected subscriptions, the recommended setup fills every profile
# within the backup limit on connected routes only, starts the Evaluator off Research's
# family and the Evaluator and reviewers off the builder's and Documentation's, and every
# supported workflow then passes Start with judges' search Off.
@pytest.mark.parametrize("world", list(WORLDS))
def test_a_fresh_installation_applies_the_recommended_setup_and_every_workflow_passes_start(
        fresh, monkeypatch, world):
    tw.routes(monkeypatch, connected=WORLDS[world])
    s, _ = call(fresh, "GET", "/api/agent-profiles")
    assert s == 200
    out = apply_recommended(fresh)
    rows = {a["profile"]: a for a in out["preview"]["proposal"]["agents"]}
    assert {a["action"] for a in rows.values()} == {"fill"}, rows
    assert out["gaps"] == [] and out["kept"] == 0
    saved = {k: v.chain() for k, v in ap.saved().items()}
    assert set(saved) == {d.id for d in ap.PROFILES}
    # Primary and up to five backups, subscriptions only.
    assert all(1 <= len(c) <= 1 + ap.MAX_BACKUPS for c in saved.values())
    assert {e["route"] for c in saved.values() for e in c} <= set(WORLDS[world])
    # Research and the Evaluator that judges its work: the Evaluator's primary
    # is of another family (a live run's finding).
    assert family(saved["evaluator"][0]) != family(saved["research"][0]), saved
    # Reviewers begin outside every builder's family (a later backup of theirs
    # may be one: the run skips it while that family wrote the candidate).
    for r in ("reviewer-security", "reviewer-architecture", "evaluator"):
        assert family(saved[r][0]) not in {family(saved[w][0]) for w in ("builder",
                                                                          "documentation")}, (r, saved)
    for stack in [CHANGE, *SUPPORTED, *COMPOSED]:
        checked = start_check(fresh, stack)
        assert checked["ok"], (world, stack, [p["message"] for p in checked["problems"]])
        params = checked["definition"]["parameters"]
        # The run's web search permissions are part of what Start approves:
        # the Evaluator and reviewers are Off by default, never searched for.
        pol = params["search_policy"]["agents"]
        for aid, e in pol.items():
            if e["profile"] in JUDGES:
                assert (e["setting"], e["search"]) == ("off", False), (aid, e)
        if "research" in pol:
            assert pol["research"]["setting"] == "auto", pol["research"]


# Applies the recommended setup, then saves customised builder and Evaluator chains over
# it.
# Returns: The customised chains by profile id.
def _customised_settings(rts) -> dict:
    pd.apply(rts)
    mine = {"builder": [{"route": "claude-code", "model": "anthropic/claude-opus-5-5"},
                        {"route": "chatgpt", "model": "openai/gpt-6.1-sol"}],
            "evaluator": [{"route": "glm-coding", "model": "glm-coding/glm-5.3"}]}
    for pid, chain in mine.items():
        ap.save(pid, chain[0], chain[1:], rts=rts)
    return mine


# Applying the recommended setup over customised profiles keeps them unchanged, and the
# change and composed stacks still pass Start.
def test_applying_the_recommended_setup_keeps_what_was_customised_and_starts(fresh, monkeypatch):
    rts = tw.routes(monkeypatch, connected=WORLDS["four"])
    mine = _customised_settings(rts)
    out = apply_recommended(fresh)
    rows = {a["profile"]: a for a in out["preview"]["proposal"]["agents"]}
    assert rows["builder"]["action"] == "keep" and rows["evaluator"]["action"] == "keep", rows
    saved = {k: v.chain() for k, v in ap.saved().items()}
    assert {k: saved[k] for k in mine} == mine
    for stack in (CHANGE, COMPOSED[0]):
        checked = start_check(fresh, stack)
        assert checked["ok"], [p["message"] for p in checked["problems"]]


# Returns: A copy of the routes with rid connected but turned off (not permitted).
def _off(rts, rid):
    return {**rts, rid: accounts.Route(adapter=rts[rid].adapter, connected=True, permitted=False,
                                       state="not_permitted", reason="Turned off.", switch=False)}


# With the builder's primary connection off, its backup is used and the saved order
# kept; with every entry unavailable, Start refuses the builder and links to its
# profile.
def test_a_turned_off_or_limited_connection_falls_to_the_next_tier_or_is_named_at_start(
        fresh, monkeypatch):
    rts = tw.routes(monkeypatch, connected=WORLDS["four"])
    apply_recommended(fresh)
    saved = {k: v.chain() for k, v in ap.saved().items()}
    builder = saved["builder"]
    assert len(builder) >= 2 and builder[1]["route"] != builder[0]["route"], builder
    # The builder's primary connection turned off: its backup is used, the
    # saved order is kept, and the profile row says which entry is used.
    off = _off(rts, builder[0]["route"])
    monkeypatch.setattr(accounts, "routes", lambda cwd=None: off)
    _, view = call(fresh, "GET", "/api/agent-profiles")
    row = next(p for p in view["profiles"] if p["id"] == "builder")
    assert [e["route"] for e in row["chain"]] == [e["route"] for e in builder]
    assert row["chain"][0]["available"] is False and row["status"]["available"] is True, row
    assert row["status"]["index"] >= 1, row["status"]
    checked = start_check(fresh, CHANGE)
    assert checked["ok"], [p["message"] for p in checked["problems"]]
    agents = {a["id"]: a for a in checked["team"]["agents"]}
    assert agents["builder-a"]["effective"]["route"] != builder[0]["route"]
    # Every connection of the builder's chain unavailable (one off, the rest
    # at a limit): refused at Start, the agent and its profile named.
    gone = dict(off)
    for e in builder[1:]:
        gone[e["route"]] = accounts.Route(adapter=rts[e["route"]].adapter, connected=True,
                                          permitted=True, state="limited",
                                          reason="At its usage limit.")
    monkeypatch.setattr(accounts, "routes", lambda cwd=None: gone)
    checked = start_check(fresh, CHANGE)
    assert not checked["ok"]
    said = [p for p in checked["problems"] if "builder-a" in p["path"]]
    assert said and said[0]["message"].startswith("Builder cannot start"), checked["problems"]
    # The setup page's card links to the profile to change.
    card = next(a for a in checked["team"]["agents"] if a["id"] == "builder-a")
    assert {"label": "Agent profiles", "anchor": "#agent-profiles/builder"} in card["blocked"]["links"], card


# Apply with a preview made before the replacement tick is refused as stale, Apply with
# the recomputed preview replaces the profiles, and Restore brings back the earlier
# chains exactly.
def test_a_ticked_replacement_is_previewed_and_applied_and_restore_puts_it_back(fresh, monkeypatch):
    rts = tw.routes(monkeypatch, connected=WORLDS["live"])
    earlier = {"builder": {"route": "chatgpt", "model": "openai/gpt-6.1-sol"},
               "research": {"route": "claude-code", "model": "anthropic/claude-opus-5-5"}}
    for pid, sel in earlier.items():
        ap.save(pid, sel, [], rts=rts)
    before = {k: v.chain() for k, v in ap.saved().items()}
    # Replacing a customised Research re-fits the Evaluator around it: Apply
    # with the preview made before the tick is refused as changed, never
    # applied unseen; the page works the preview out again with the tick.
    s, stale_preview = call(fresh, "GET", "/api/profile-defaults")
    s, stale = call(fresh, "POST", "/api/profile-defaults/apply",
                    {"digest": stale_preview["digest"], "include": ["builder", "research"]})
    assert s == 409 and stale["stale"], stale
    out = apply_recommended(fresh, include=["builder", "research"])
    rows = {a["profile"]: a for a in out["preview"]["proposal"]["agents"]}
    assert rows["research"]["action"] == "replace" and rows["builder"]["action"] == "replace"
    assert {k: v.chain() for k, v in ap.saved().items()} != before
    s, restored = call(fresh, "POST", "/api/profile-defaults/restore", {"backup": out["backup"]})
    assert s == 200 and restored["ok"], restored
    assert {k: v.chain() for k, v in ap.saved().items()} == before


# One model family only, a workflow missing Review independently, and a simulated user
# journey without persona and goal are each refused with words that say what to do.
def test_what_cannot_work_is_refused_before_start_with_what_to_do(fresh, monkeypatch):
    # One model family connected: no independent reviewer. The recommended
    # setup says so when applied, and Start names each agent without a model
    # and where to choose one.
    tw.routes(monkeypatch, connected=("claude-code",))
    out = apply_recommended(fresh)
    assert out["gaps"] and "No independent reviewer" in out["gaps"][0], out["gaps"]
    assert "Connect one of" in out["gaps"][0]
    checked = start_check(fresh, CHANGE)
    assert not checked["ok"]
    msgs = [p["message"] for p in checked["problems"]]
    assert "Security reviewer has no model. Choose one in Agent profiles." in msgs, msgs
    # A workflow missing what it needs is refused on the setup page itself.
    _, setup = call(fresh, "GET", "/api/setup?stack=implement")
    assert "Needs Review independently" in json.dumps(setup), setup
    # A workflow Haskap no longer has: refused with the sentence that says why.
    _, setup = call(fresh, "GET", "/api/setup?stack=user-journey")
    assert "Haskap no longer has the Simulated user journey workflow." in json.dumps(setup), setup


# In Chrome, ticking "Replace my choice" on a customised Research recomputes the preview
# with the tick (the Evaluator row changes), and Apply applies it.
@pytest.mark.browser
def test_on_the_page_a_ticked_replacement_is_worked_out_again_and_applies(fresh, monkeypatch,
                                                                           tmp_path):
    from tests.support.browser import CHROME, Page

    if CHROME is None:
        pytest.skip("no headless Chrome here")
    rts = tw.routes(monkeypatch, connected=WORLDS["live"])
    ap.save("research", {"route": "chatgpt", "model": "openai/gpt-6.1-sol"}, [], rts=rts)
    page = Page(tmp_path / "chrome", width=1440, height=900)
    try:
        signin.open_signed_in(page, fresh, "/#agent-profiles")
        page.js("await until(() => document.querySelector('#defaults-apply:not([disabled])'), 30000); return 1")
        page.click("#defaults-apply")
        page.js("await until(() => document.querySelector('#defaults-preview[open] [data-profile=research]"
                " [data-part=defaults-replace]'), 30000); return 1")
        before = page.js("return document.querySelector('#defaults-preview [data-profile=evaluator]').innerText")
        page.click("#defaults-preview [data-profile=research] [data-part=defaults-replace]")
        page.js("await until(() => { const r = document.querySelector('#defaults-preview [data-profile=research]');"
                " return r && r.dataset.action === 'replace' && !document.getElementById('defaults-preview').hasAttribute('aria-busy'); }, 30000);"
                " return 1")
        shown = page.js("""const q = p => document.querySelector('#defaults-preview [data-profile=' + p + ']');
            return {evaluator: q('evaluator').innerText, ticked: q('research').querySelector('[data-part=defaults-replace]').checked,
                    focus: document.activeElement && document.activeElement.dataset.part,
                    button: document.getElementById('defaults-preview-apply').textContent}""")
        assert shown["ticked"] and shown["focus"] == "defaults-replace", shown
        _, now = call(fresh, "GET", "/api/profile-defaults?include=research")
        assert shown["button"] == f"Apply {len(now['changes'])} changes", (shown, len(now["changes"]))
        page.click("#defaults-preview-apply")
        page.js("await until(() => { const n = document.getElementById('defaults-notice');"
                " return n && !n.hidden && n.textContent.startsWith('Applied to'); }, 30000); return 1")
        assert not page.errors, page.errors
    finally:
        page.quit()
    saved = {k: v.chain() for k, v in ap.saved().items()}
    assert family(saved["research"][0]) != "openai", saved["research"]
    assert family(saved["evaluator"][0]) != family(saved["research"][0])
    assert before != shown["evaluator"], (before, shown)
