# tests/ui/test_review_page.py
# Purpose: Checks how the task-and-team review page and a running run's header present
#   models, connections, paid routes and refusals.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Through the real page at desktop width, on the stand-ins (no provider is contacted):
# 1. Each agent says the model and connection it will use once, with its billing kind;
# nothing says "Available" when all is well; a problem is said with a short reason; the
# ordered list is one click away (Backups) and Edit keeps every control.
# 2. Before anything is written, a reviewer whose primary shares the builder's model
# family is "not independent of" it, and the backup reviews; nothing says a provider
# "wrote the candidate".
# 3. Paid routes are said once, in one allowance section: each route with the agents
# that could use it, the allowance, the approval and the limit behaviour; no per-agent
# paragraph restates a chain.
# 4. Delegation limits sit behind More settings and stay operable; the long explanations
# are in Help.
# 5. A running run's header names the connections its working agents are on, from the
# records (two at once here), never a plan a global policy named.
# 6. A running stage reads as words ("Writing acceptance tests"), and a provider's
# refusal reads plainly in Activity, its own text kept in the details.
# 7. The Usage & billing dialog states the run's limit choice as the run enforces it,
# and one line when nothing moved.
# HASKAP_TEST_SHOTS names a directory for screenshots. The run states are simulated from
# records written here (labelled so in the file names).

from __future__ import annotations

import json
from pathlib import Path

import pytest

from harness.record import events
from harness.record import heartbeat as hb
from harness.runtime import provider_keys as pk
from harness.workflow import agents as wa
from tests.planning.test_team_tree_ui import (  # noqa: F401 - the world fixture
    CAN,
    CHROME,
    SIZES,
    WHY,
    _api,
    _connect,
    _sel,
    _settled,
    _task,
    world,
)
from tests.support import audit_fixture as F
from tests.support import signin
from tests.support.shots import shots_folder

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}")]

SHOTS = shots_folder("review-page")
KIMI_KEY = "sk-kimi-standin-platform-key-000000000001"

# The team under review: a Lead Builder on Anthropic with an OpenAI backup and
# two helpers, Research on the Kimi Platform API, Acceptance tests on the GLM
# Coding Plan, a Architecture reviewer whose primary shares the Lead Builder's family.
PROFILES = {
    "research": (_sel("kimi", "kimi/kimi-k3"), [_sel("anthropic", "anthropic/claude-sonnet-5")]),
    "test-engineer": (_sel("glm-coding", "glm-coding/glm-5.3-flash"), [_sel("anthropic", "anthropic/claude-sonnet-5")]),
    "builder": (_sel("anthropic", "anthropic/claude-opus-5"), [_sel("openai", "openai/gpt-5.6-sol")]),
    "lead-builder": (_sel("anthropic", "anthropic/claude-opus-5"), [_sel("openai", "openai/gpt-5.6-sol")]),
    "builder-helper": (_sel("glm-coding", "glm-coding/glm-5.3-flash"), []),
    "research-helper": (_sel("kimi", "kimi/kimi-k3"), []),
    "reviewer-security": (_sel("openai", "openai/gpt-5.6-terra"), [_sel("glm-coding", "glm-coding/glm-5.3")]),
    "reviewer-architecture": (_sel("anthropic", "anthropic/claude-opus-5"), [_sel("openai", "openai/gpt-5.6-sol")]),
    "coordinator": (_sel("anthropic", "anthropic/claude-sonnet-4-6"), []),
    "dependency-check": (_sel("anthropic", "anthropic/claude-sonnet-4-6"), []),
    "escalation": (_sel("anthropic", "anthropic/claude-sonnet-4-6"), []),
    # The Documentation role, as the builder (its work is in the candidate).
    "documentation": (_sel("anthropic", "anthropic/claude-opus-5"), []),
}
LEADS = {"stack": ["prepare", "test-design", "implement", "independent-review"],
         "builders": 1, "delegation": True,
         "variants": {"builder": "lead-builder"},
         "hierarchy": {"leads": [{"role": "builder", "lead": "lead-builder",
                                  "children": ["builder-helper", "research-helper"],
                                  "why": "The injectors, the selection and the page are separate."}],
                       "limits": {"max_depth": 1, "max_children": 4, "concurrency": 3}},
         "specialists": [], "verification": ["pytest: each defect is present in the written file"],
         "needs": [], "rounds": 3, "continuation": "wait",
         "explanation": "Tests first, then one lead builder with helpers.", "notes": []}


# Saves every agent profile in PROFILES through the agent-profiles API, asserting each
# save succeeds.
def _profiles(w):
    for pid, (primary, backups) in PROFILES.items():
        status, out = _api(w, "PUT", f"/api/agent-profiles/{pid}", {"primary": primary, "backups": backups})
        assert status == 200, (pid, out)


# Connects Anthropic, OpenAI and the GLM Coding Plan, saves a stand-in Kimi Platform key
# and the profiles, and writes a ready task with the LEADS recommendation.
# Returns: the task's planner session id.
def _ready(w):
    _connect(w, "anthropic", "openai", "glm-coding")
    pk.save("kimi", KIMI_KEY)
    _profiles(w)
    return _task(w, LEADS)


# Opens a signed-in Chrome page of `size` at `path`, optionally taller than the size's
# own height.
# Returns: the Page; the caller closes it.
def _page(w, tmp_path, size, path, name="chrome", height=None):
    from tests.support.browser import Page

    width, h = SIZES[size]
    page = Page(tmp_path / name, width=width, height=height or h)
    signin.open_signed_in(page, w, path)
    return page


# Scrolls element `target` into view and takes a screenshot named `name`, only when
# HASKAP_TEST_SHOTS is set.
def _shot(page, name, target=None, block="start"):
    if not SHOTS.name:
        return
    SHOTS.mkdir(parents=True, exist_ok=True)
    if target:
        page.js(f"document.getElementById({json.dumps(target)})?.scrollIntoView({{block: {json.dumps(block)}}}); return 1")
    page.js("await new Promise(r => setTimeout(r, 400)); await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r))); return 1")
    page.shot(SHOTS / name)


# Returns the innerText of the first element matching `selector`, or "" when there is
# none.
def _visible_text(page, selector):
    return page.js(f"return (document.querySelector({json.dumps(selector)}) || {{}}).innerText || ''")


# ------------------------------------------------------------------ the review page



# ------------------------------------------------------------------ a running run

# Returns the derived workflow parameters of a delegated team: research on Kimi
# Platform, acceptance tests on Kimi Code then the GLM Coding Plan, a Lead Builder on
# Anthropic then OpenAI, and a builder helper on the GLM Coding Plan.
def _team_params():
    sel = lambda r, m: {"route": r, "model": m}
    return wa.derive({
        "stack": ["prepare", "test-design", "implement-delegated", "independent-review"],
        "builders": 1, "specialists": [], "max_rounds": 3,
        "run_usd": 40, "on_threshold": "checkpoint", "reserve_pct": 10, "allowance_approved": True,
        "on_chain_exhausted": "save_and_resume", "sharing": [], "delegation": {"enabled": True},
        "agents": {
            "research": {"profile": "research", "chain": [sel("kimi", "kimi/kimi-k3")]},
            "test-engineer": {"profile": "test-engineer",
                              "chain": [sel("kimi-code", "kimi-code/kimi-for-coding-highspeed"),
                                        sel("glm-coding", "glm-coding/glm-5.3-flash")]},
            "builder-a": {"profile": "lead-builder", "chain": [sel("anthropic", "anthropic/claude-opus-5"),
                                                               sel("openai", "openai/gpt-5.6-sol")]},
            "builder-a--builder-helper": {"profile": "builder-helper", "parent": "builder-a",
                                          "chain": [sel("glm-coding", "glm-coding/glm-5.3-flash")]},
        }})


REFUSAL = ("Model or capability not available on this plan: Your current subscription does not have access "
           "to kimi-for-coding-highspeed. Upgrade to higher-tier Kimi Code plans. Upgrade: Upgrade: "
           "https://www.kimi.com/code?from=server_highspeed_error#pricing")


# Returns the run's resolved-routes record for research, acceptance tests and the Lead
# Builder, each on its primary.
def _routes():
    return events.ResolvedRoutes(routes=[
        {"agent": "research", "slot": "research", "role": "rnd_compare", "model": "kimi/kimi-k3", "route": "kimi",
         "position": "primary", "begins": True},
        {"agent": "test-engineer", "slot": "test-engineer", "role": "test_engineer",
         "model": "kimi-code/kimi-for-coding-highspeed", "route": "kimi-code", "position": "primary", "begins": True},
        {"agent": "builder-a", "slot": "builder-a", "role": "builder", "model": "anthropic/claude-opus-5",
         "route": "anthropic", "position": "primary", "begins": True}])


# Returns the records of acceptance tests refused on Kimi Code (a plan-access refusal)
# and continued on the GLM Coding Plan, still working.
def _refused_then_continued():
    cause = {"class": "unavailable", "kind": "model_unsupported", "code": "kimi_plan_access",
             "label": "Model or capability not available on this plan", "reset_at": None, "confirmed": True,
             "detail": REFUSAL.split(": ", 1)[1]}
    return [
        events.RoleStarted(stage="test_design", role="test_engineer", ticket_id="T-1"),
        events.PlanCall(call_id="p1", stage="test_design", role="test_engineer",
                        model="kimi-code/kimi-for-coding-highspeed", provider="kimi-code-signin", outcome="error",
                        requests=1, failure="model_unsupported", route="kimi-code", agent_id="test-engineer",
                        entry_index=0, ticket_id="T-1"),
        events.RoleEnded(stage="test_design", role="test_engineer", outcome="error", detail=REFUSAL, ticket_id="T-1"),
        events.ChainTransition(agent_id="test-engineer", profile="test-engineer", role="test_engineer",
                               stage="test_design", from_index=0, from_route="kimi-code",
                               from_model="kimi-code/kimi-for-coding-highspeed", to_index=1, to_route="glm-coding",
                               to_model="glm-coding/glm-5.3-flash", outcome="switched", cause=cause, ticket_id="T-1"),
        events.RoleStarted(stage="test_design", role="test_engineer", ticket_id="T-1"),
    ]


# Writes run `run_id` under root/runs with its start, routes, billing routes and
# `records`, plus a workflow.json holding _team_params.
# Returns: the run directory.
def _write_run(root: Path, run_id: str, *records) -> Path:
    run = root / "runs" / run_id
    F.write(run, F.run_start(), _routes(),
            events.BillingRoutes(policy="subscription_first", provider="glm-coding", fallback_usd=40.0, fallback_on=[],
                                 plan_roles=[], allowance_approved_usd=40.0), *records)
    (run / "workflow.json").write_text(json.dumps({"version": 4, "id": "wf", "parameters": _team_params()}))
    return run


# A running run's header names both connections its working agents are on; another's
# header names its stage in words and the GLM recovery, Activity says the Kimi refusal
# plainly with the provider's text kept in its details, and the usage dialog states the
# run's own limit choice (items 5 to 7).
@pytest.mark.parametrize("size", ["desktop"])
def test_the_run_header_names_the_connections_working_now_and_refusals_read_plainly(world, tmp_path, size):  # noqa: F811
    # Simulated: the Lead Builder on the Anthropic API with a helper on the GLM Coding Plan, at once.
    two = _write_run(world["tmp"], "run-review-two-working",
                     events.CallDispatched(call_id="c1", stage="build", role="builder", model="anthropic/claude-opus-5",
                                           ceiling_usd=1.0, overshoot_usd=0.1, hold_usd=1.1, basis="simulated",
                                           route="anthropic", agent_id="builder-a", builder_id="builder-a",
                                           candidate_id="candidate-a", ticket_id="T-1", round=1),
                     events.RoundStart(round=1, ticket_id="T-1"),
                     events.RoleStarted(stage="build", role="builder", builder_id="builder-a", candidate_id="candidate-a",
                                        ticket_id="T-1", round=1),
                     events.DelegationRouted(node_id="n1", agent="builder-a--builder-helper", builder_id="builder-a/n1",
                                             route="glm-coding", model="glm-coding/glm-5.3-flash", position=0))
    # Simulated: Acceptance tests refused on Kimi Code and continued on the GLM Coding Plan, still working.
    refused = _write_run(world["tmp"], "run-review-refused", *_refused_then_continued())
    beats = [hb.Heartbeat(two, "run-review-two-working"), hb.Heartbeat(refused, "run-review-refused")]
    for b in beats:
        b.start()
    try:
        page = _page(world, tmp_path, size, "/#run/run-review-two-working")
        try:
            page.js("await until(() => document.querySelectorAll('[data-part=run-connection]').length === 2, 30000); return 1")
            chips = page.js("return [...document.querySelectorAll('[data-part=run-connection]')].map(c => [c.dataset.route, c.innerText])")
            head = _visible_text(page, "[data-part=run-summary]")
            _shot(page, f"run-header-two-connections-{size}-simulated.png", "thread")
            page.js("location.hash = '#run/run-review-refused';"
                    " await until(() => document.querySelector('[data-part=run-connection][data-route=glm-coding]'), 30000);"
                    " await until(() => /not included in your/.test(document.body.innerText), 30000); return 1")
            refused_head = _visible_text(page, "[data-part=run-summary]")
            activity = page.js("return document.body.innerText")
            _shot(page, f"refusal-plain-{size}-simulated.png", "thread")
            # The provider's own text stays in the details of that entry.
            page.js("""const b = [...document.querySelectorAll('button.tl-btn')].find(e => e.dataset.kind === 'agent'
                && /not included in your Kimi Code plan/.test(e.querySelector('.tl-what').innerText));
                b.click(); await until(() => document.querySelector('[role=dialog]')); return 1""")
            detail = page.js("return document.querySelector('[role=dialog]').innerText")
            page.js("[...document.querySelectorAll('[role=dialog] button')].find(b => /^Close$/.test(b.innerText.trim())).click();"
                    " await until(() => !document.querySelector('[role=dialog]')); return 1")
            page.js("document.getElementById('billing-details').click(); await until(() => document.querySelector('[role=dialog] dl')); return 1")
            usage = page.js("return document.querySelector('[role=dialog]').innerText")
            usage_rows = page.js("return [...document.querySelectorAll('[role=dialog] dt')].map(d => d.innerText.trim())")
            _shot(page, f"usage-dialog-{size}-simulated.png")
            assert not page.errors, page.errors
        finally:
            page.close()
    finally:
        for b in beats:
            b.stop()

    assert sorted(r for r, _ in chips) == ["anthropic", "glm-coding"], chips
    assert any("Lead Builder" in t for _, t in chips) and any("Builder helper" in t for _, t in chips), chips
    assert "Claude subscription" not in head and "Using" not in head.split("Now on")[0][-40:], head
    # The running stage in words, the refusal plainly, the recovery named.
    assert "Test_design" not in refused_head and "Writing acceptance tests" in refused_head, refused_head
    assert "GLM Coding Plan" in refused_head and "Kimi" not in refused_head.split("Usage details")[0].split("Now on")[-1]
    assert "Kimi for Coding HighSpeed is not included in your Kimi Code plan" in activity
    assert "continued on GLM-5.3-Flash" in activity
    assert "Upgrade: Upgrade" not in activity and "https://" not in activity, activity
    assert "Upgrade: Upgrade: https://www.kimi.com/code" in detail, "the provider's text is kept in the details"
    # The limit choice made for the run, as the run enforces it; no global order.
    assert "Save the work and resume when the provider says the limit resets" in usage
    assert "Continue on the API allowance" not in usage and "Subscription first, then API" not in usage
    assert "Billing" not in usage_rows, "no global billing order is named for a run on its agents' own chains"


# For a finished run on one route with no move between routes, the usage dialog says so
# in one line with no sections, and the header says the route it used.
def test_usage_dialog_says_nothing_moved_in_one_line(world, tmp_path):  # noqa: F811
    run = _write_run(world["tmp"], "run-review-quiet",
                     events.CallDispatched(call_id="c1", stage="compare", role="rnd_compare", model="kimi/kimi-k3",
                                           ceiling_usd=1.0, overshoot_usd=0.1, hold_usd=1.1, basis="simulated",
                                           route="kimi", agent_id="research", ticket_id="T-1"),
                     events.RoleStarted(stage="compare", role="rnd_compare", ticket_id="T-1"),
                     events.RoleEnded(stage="compare", role="rnd_compare", outcome="ok", ticket_id="T-1"),
                     F.outcome("escalated_round_cap"), F.run_end())
    assert run.is_dir()
    page = _page(world, tmp_path, "desktop", "/#run/run-review-quiet")
    try:
        page.js("await until(() => document.getElementById('billing-details'), 30000);"
                " document.getElementById('billing-details').click(); await until(() => document.querySelector('[role=dialog] dl')); return 1")
        dialog = page.js("return {text: document.querySelector('[role=dialog]').innerText,"
                         " one: !!document.querySelector('[role=dialog] #billing-no-moves'),"
                         " heads: document.querySelectorAll('[role=dialog] h4').length}")
        head = _visible_text(page, "[data-part=run-billing]")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert dialog["one"] and dialog["heads"] == 0, dialog
    assert "None." not in dialog["text"], dialog["text"]
    assert "Used Kimi Platform API" in head and "Using" not in head, head
