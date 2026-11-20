# tests/troubleshooting/test_troubleshooting_explain.py
# Purpose: Checks that Troubleshooting says what is true of a run in words a person reads:
#   damaged and older records are read-only everywhere, the post-run validation state comes
#   from recorded evidence only, the readable summary holds names and no identifiers, and
#   provider cards judge models for the connection alone.
# Used by: pytest (scripts/run_tests.py collects it).
# The assertions are on state and on what the server and the page said, never on one fixed
#   wording alone. A run whose record is damaged or written by an older version is never
#   "waiting for approval": the run list, the run page, Troubleshooting and the publish
#   endpoint all say it can be read and cannot be approved, published or resumed, from the
#   same diagnosis (reader.record_restriction). A damaged line cannot be vouched for even
#   when the surviving validation matches the evidence on disk (integrity.state). The
#   validation is passed, failed, incomplete, not recorded, unknown or pending; an older
#   schema is never read as unfinished, and a current run that ended without a result is
#   incomplete. Agent ids, route ids, event names and failure kinds are in the technical
#   details and the downloaded report only. A role that needs tool calls or images is named
#   where a role is chosen. Run directories are written by tests.support.trouble_world and
#   tests.support.demo_records; no provider is contacted. HASKAP_TEST_SHOTS names a
#   directory for screenshots.

from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from harness.record import events
from tests.support import audit_fixture as af
from tests.support import settings_models, signin
from tests.support import trouble_world as tw
from tests.support.browser import CHROME
from tests.support.github_world import FULL
from tests.support.shots import shots_folder

SHOTS = shots_folder("troubleshooting-explain")
SIZES = {"desktop": (1280, 900), "phone": (390, 844)}
TIP = "a" * 40


# Asks the server to authorize publishing run_id's candidate at TIP as a draft pull request (the
# Approve tab's default operation), with spawn recorded.
# Returns: (the answer, the argv of every child spawned).
def _approve(ui, run_id):
    spawned = []
    state = ui["state"]
    before = state.spawn
    state.spawn = lambda argv, **kw: spawned.append(argv)
    try:
        _status, answer = state.git_authorize(run_id, {
            "operation": "open_pr", "confirm": True, "repo": FULL, "base": "main",
            "head_branch": f"haskap/{run_id}", "candidate_commit": TIP, "candidate_tree": "",
            "commit_message": "fix", "pr_title": "fix", "pr_body": ""})
    finally:
        state.spawn = before
    return answer, spawned


# Returns: the UI's runs root.
def _runs(ui) -> Path:
    return Path(ui["state"].runs_root)


# Writes a run whose log has a line cut in half before its validation ran, so the recorded
#   validation still matches the evidence on disk.
# Returns: the run directory.
def _cut_before_validation(root: Path, run_id: str = "run-cut-first") -> Path:
    log, run_dir = tw.start(root, run_id)
    log.record(af.round_start(1))
    log.record(af.role_started(builder_id="builder-a", candidate_id="candidate-a"))
    log.record(af.role_ended(builder_id="builder-a", candidate_id="candidate-a"))
    log.record(af.build(builder_id="builder-a", candidate_id="candidate-a", model="anthropic/claude-sonnet-5",
                        branch="b-builder-a", family="anthropic"))
    log.record(af.outcome("awaiting_approval"))
    log.record(af.run_end())
    with open(run_dir / "audit.jsonl", "a", encoding="utf-8") as fh:
        fh.write("{this line was cut in half\n")
    af.validated(run_dir)
    return run_dir


# Writes a run in which the Builder's GLM Coding Plan and GLM API keys were both refused:
#   the chain ran out for credentials and the run failed.
# Returns: the run directory.
def _credentials_refused(root: Path, run_id: str = "run-refused") -> Path:
    log, run_dir = tw.start(root, run_id)
    log.record(af.round_start(1))
    log.record(af.role_started(builder_id="builder-a", candidate_id="candidate-a"))
    cause = {"class": "unavailable", "kind": "auth_expired", "code": "zai_auth_failed",
             "label": "Z.ai rejected the API key", "reset_at": None, "confirmed": True,
             "detail": "Authentication Failed"}
    log.record(events.ChainTransition(
        agent_id="builder-a", profile="builder", role="builder", stage="build", from_index=0,
        from_route="glm-coding", from_model="glm-coding/glm-5.3", to_index=1, to_route="glm",
        to_model="glm/glm-5.3", outcome="switched", allowance_admitted=True, builder_id="builder-a",
        candidate_id="candidate-a", round=1, ticket_id="T-1", cause=cause,
        constraints={"capability": {"ok": True, "applies": True, "reason": ""},
                     "availability": {"ok": True, "applies": True, "reason": ""}}))
    log.record(events.ChainExhausted(
        agent_id="builder-a", profile="builder", role="builder", stage="build", action="failed",
        reason="credentials", builder_id="builder-a", candidate_id="candidate-a", round=1,
        entries=[{"index": 0, "route": "glm-coding", "model": "glm-coding/glm-5.3", "outcome": "failed",
                  "reason": "Z.ai rejected the API key", "cause": cause},
                 {"index": 1, "route": "glm", "model": "glm/glm-5.3", "outcome": "failed",
                  "reason": "Z.ai rejected the API key", "cause": {**cause, "detail": "Authentication failed"}}]))
    log.record(af.role_ended(builder_id="builder-a", candidate_id="candidate-a", outcome="error"))
    log.record(events.RunFailed(stage="build", outcome="error", detail=(
        "no model in builder-a's chain could run it: 1. glm-coding/glm-5.3 on glm-coding: Authentication Failed; "
        "2. glm/glm-5.3 on glm: Authentication failed, please check your API key")))
    log.record(af.run_end())
    return run_dir


# ------------------------------------------------- 4a. what is true of a record


# ------------------------------------------------------ 4b. the validation states


# ------------------------------------------------- 4c. names, not identifiers

WORKFLOW = {"parameters": {"builders": 2, "agents": {
    "builder-a": {"profile": "lead-builder", "parent": None, "chain": []},
    "builder-a.code": {"profile": "builder-helper", "parent": "builder-a", "chain": []},
    "builder-a.tests": {"profile": "builder-helper", "parent": "builder-a", "chain": []},
    "builder-b": {"profile": "builder", "parent": None, "chain": []},
    "security-reviewer": {"profile": "lead-reviewer", "parent": None, "chain": []},
    "design-reviewer": {"profile": "reviewer-architecture", "parent": None, "chain": []},
    "research": {"profile": "research", "parent": None, "chain": []}}}}


# Returns: the open dialog's text without its collapsible details.
def _readable(page) -> str:
    return page.js("""const c = document.querySelector('.modal').cloneNode(true);
        c.querySelectorAll('details').forEach(d => d.remove()); return c.textContent""")


# Returns: True when token occurs in text as a whole identifier.
def _found(text: str, token: str) -> bool:
    return re.search(r"(?<![\w/.-])" + re.escape(token) + r"(?![\w/-])", text) is not None


SCENARIOS = {
    "chain_exhausted": lambda root: tw.chain_exhausted(root, "run-s-exhausted"),
    "chain_fallback": lambda root: tw.chain_fallback(root, "run-s-fallback"),
    "plan_limit": lambda root: tw.plan_limit_pause(root, "run-s-limit"),
    "delegation": lambda root: tw.nested_delegation(root, "run-s-nested"),
    "review_helpers": lambda root: tw.review_helpers(root, "run-s-review-helpers"),
    "credentials": lambda root: _credentials_refused(root, "run-s-refused"),
}


# --------------------------------------------------- 4d. cards and role pickers

# Checks that a provider card's model states give no role-related reason, while availability
#   for a chosen role refuses a model without tool calls, naming the role and the
#   capability, as the role's options do.
def test_a_connections_models_are_judged_for_the_connection_alone_and_a_role_for_the_role(
        journey, monkeypatch):
    from harness.providers import accounts, availability, connections
    from harness.runtime import agent_profiles as ap
    from tests.support.catalogue import without_caps

    # Every catalogued model records tool calls: here one has them taken away.
    without_caps(monkeypatch, "openai/gpt-6-astra")

    rts = accounts.routes()
    openai = connections.route_entry(rts["openai"], rts)
    # No role is chosen on a card: a model that offers no tool calls is as available
    # as the connection says, with no role's needs in its reason.
    model = next(m for m in openai["models"] if m["ref"] == "openai/gpt-6-astra") if openai["models"] else None
    if model is not None:
        assert model["state"] == ("Available" if openai["usable"] else "Unavailable")
        assert not re.search(r"tool calls|image input|requires|needs", model["reason"], re.IGNORECASE), model
    for route in rts.values():
        for m in connections.route_entry(route, rts)["models"]:
            assert not re.search(r"tool calls|image input|This role", m["reason"], re.IGNORECASE), m
    # Where a role is chosen, the same model is judged for that role by name.
    sel = {"route": "openai", "model": "openai/gpt-6-astra"}
    a = availability.of(sel, ap.BY_ID["reviewer-security"].needs, profile="reviewer-security", rts=rts)
    assert a["available"] is False and a["kind"] == "capability"
    # The role by its name, and the capability it lacks.
    assert ap.BY_ID["reviewer-security"].name in a["reason"] and availability.WORDS["tool_calls"] in a["reason"], a
    assert availability.of(sel, (), rts=rts)["kind"] != "capability", "the card's question names no role"
    options = {(o["route"], o["model"]): o for o in availability.options("reviewer-security", rts)}
    assert options[("openai", "openai/gpt-6-astra")]["reason"] == a["reason"]


# Checks through the server that profile options mark a model without a needed capability as
#   incompatible, naming the role and capability, while the same model's provider card says
#   nothing of a role.
def test_the_profile_pickers_keep_the_role_reasons_and_name_the_role(journey, monkeypatch):
    from tests.support.catalogue import without_caps

    without_caps(monkeypatch, "openai/gpt-6-astra")

    # Returns: the JSON answer of a signed-in GET of path on the journey server.
    def call(path):
        req = urllib.request.Request(journey["base"] + path, headers=signin.headers(journey["session"]))
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.loads(r.read())

    from harness.providers import availability
    from harness.runtime import agent_profiles as ap

    for profile, needs in (("reviewer-security", "tool_calls"), ("builder", "tool_calls")):
        options = {(o["route"], o["model"]): o for o in availability.options(profile)}
        astra = options[("openai", "openai/gpt-6-astra")]
        assert astra["available"] is False and astra["incompatible"] is True and astra["kind"] == "capability"
        assert ap.BY_ID[profile].name in astra["reason"] and availability.WORDS[needs] in astra["reason"], astra
    inspector = {(o["route"], o["model"]): o for o in availability.options("visual-inspector")}
    glm = inspector[("glm-coding", "glm-coding/glm-5.3")]
    assert glm["kind"] == "capability", glm
    assert ap.BY_ID["visual-inspector"].name in glm["reason"] and availability.WORDS["vision"] in glm["reason"], glm
    # The same model on its card says nothing of any role.
    listing = call("/api/providers")
    cards = [m for r in listing["providers"] for m in r["models"] if m["ref"] == "openai/gpt-6-astra"]
    assert cards and all(not re.search(r"needs|requires|tool calls", m["reason"]) for m in cards), cards


# Checks that after saving an OpenAI key the providers listing has no role wording and the
#   card's model is available with no reason.
def test_the_card_route_of_an_api_connection_lists_models_without_role_wording(journey):
    from harness.providers import accounts, connections
    from tests.providers.test_provider_keys import _call

    _call(journey, "POST", "/api/providers/openai/key", {"key": "sk-proj-" + "a" * 40})
    status, listing = _call(journey, "GET", "/api/providers")
    assert status == 200
    blob = json.dumps(listing)
    assert not re.search(r"This role (requires|needs)|needs tool calls|requires tool calls", blob)
    rts = accounts.routes()
    models = connections.route_entry(rts["openai"], rts)["models"]
    astra = next(m for m in models if m["ref"] == "openai/gpt-6-astra")
    assert astra["reason"] == "" and astra["available"] is True, astra


# ------------------------------------------------------------ the browser flows

LAYOUT = """
  const m = document.querySelector('.modal'); const body = m.querySelector('[role=dialog] > .body');
  const own = [...m.querySelectorAll('*')].filter(e => e !== body && e !== m.querySelector('[role=dialog]') && (() => {
    const s = getComputedStyle(e); return /(auto|scroll)/.test(s.overflowY + s.overflowX)
      && (e.scrollHeight > e.clientHeight + 1 || e.scrollWidth > e.clientWidth + 1); })());
  const right = innerWidth + 1;
  return {own: own.map(e => e.tagName + '.' + e.className),
          sideways: body.scrollWidth - body.clientWidth,
          off: [...body.querySelectorAll('li, p, dd > span, pre')].filter(e => e.getBoundingClientRect().right > right).length};"""


# Returns: a headless Chrome page at the named size with its profile under tmp_path/name.
def _page(tmp_path, size="desktop", name="chrome"):
    from tests.support.browser import Page

    w, h = SIZES[size]
    return Page(tmp_path / name, width=w, height=h)


# Saves a screenshot of the whole open dialog body (the viewport grown to fit, at most 5000
#   pixels) when a shots folder is set.
def _shot(page, name: str) -> None:
    if not SHOTS.name:
        return
    SHOTS.mkdir(parents=True, exist_ok=True)
    w = page.js("return innerWidth")
    h = page.js("""const b = document.querySelector('.modal [role=dialog] > .body'); return b ? b.scrollHeight + 200 : 900""")
    page.size(w, min(int(h), 5000))
    time.sleep(0.5)
    page.shot(SHOTS / name)


# Checks in headless Chrome that the OpenAI provider card lists its models and the cards
#   have no role or tool call wording.
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
@pytest.mark.parametrize("size", ["desktop"])
def test_a_provider_card_lists_its_models_without_a_role(journey, tmp_path, size):
    from tests.providers.test_provider_keys import _call

    _call(journey, "POST", "/api/providers/openai/key", {"key": "sk-proj-" + "a" * 40})
    page = _page(tmp_path, size)
    try:
        signin.open_signed_in(page, journey, "/#settings/providers")
        page.js("await until(() => document.querySelector('#provider-cards [data-part=provider-route]'), 30000); return 1")
        settings_models.open_all(page)
        card = page.js("return document.getElementById('route-openai').innerText")
        wording = page.js("return document.getElementById('provider-cards').innerText")
        if SHOTS.name:
            SHOTS.mkdir(parents=True, exist_ok=True)
            page.js("document.getElementById('route-openai').scrollIntoView({block: 'start'}); return 1")
            time.sleep(0.4)
            page.shot(SHOTS / f"provider-card-no-role-{size}.png")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert "GPT-6 Astra" in card or "gpt-6-astra" in card.lower() or "Astra" in card
    assert not re.search(r"This role|requires tool calls|needs tool calls|tool calls", wording, re.IGNORECASE), wording


# Writes a run whose Builder ran on API keys only (or made no call at all) and paused as the
# chain loop records it: the run's billing state starts at "plan", so the billing move is
# recorded from "plan" whatever the agent ran on.
# Returns: the run directory.
def _api_agent_paused(root: Path, run_id: str, *, called: bool) -> Path:
    log, run_dir = tw.start(root, run_id)
    log.record(af.round_start(1))
    log.record(af.role_started(builder_id="builder-a", candidate_id="candidate-a"))
    if called:
        log.record(events.CallDispatched(call_id="call-1", stage="build", role="builder", model="openai/gpt-5.6-terra",
                                         builder_id="builder-a", candidate_id="candidate-a", round=1, ticket_id="T-1",
                                         ceiling_usd=1.0, overshoot_usd=0.1, hold_usd=1.1, basis="estimated"))
        tw.proxy(run_dir, call_id="call-1", builder_id="builder-a", model="openai/gpt-5.6-terra", provider="openai",
                 billing="api", calculated_usd=0.01)
    log.record(af.role_ended(builder_id="builder-a", candidate_id="candidate-a", outcome="paused",
                             detail="no connection in the chain could take the work"))
    log.record(events.BillingTransition(billed_from="plan", billed_to="paused", reason="credentials_refused",
                                        role="builder", model="openai/gpt-5.6-terra", policy="chains"))
    log.record(af.outcome("paused_limit"))
    log.record(af.run_end())
    return run_dir


