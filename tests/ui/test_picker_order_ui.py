# tests/ui/test_picker_order_ui.py
# Purpose: Checks that every model picker lists subscriptions before API connections,
#   and that a team's API spending shows only where paid routes exist, through the real
#   page in Chrome.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Pickers: Agent profiles (a primary and a backup), the Task Planner's profile, and a
# run's team editor. Each groups its choices by connection, every subscription group
# before every API group (pickGroupOrder in harness/ui/index.html, the same rule as
# harness.providers.availability.pick_rank), with a "Subscription" or "Paid API" label,
# searchable by model name; a choice that cannot be used is listed with a short reason
# and is not selectable.
# Team page: a team on subscriptions only has no API spending section, no forecast and
# nothing to approve; one paid API backup shows one API spending limit for the whole
# run, and Start waits for it.
# Run header: recorded API spend is shown against the run's limit, apart from
# subscription usage, which is never in dollars. A conversation's API spend says the
# confirmed spend apart from what is held for requests whose usage was not reported.
# The connections are simulated (tests/support/team_world.routes): the Claude
# subscription, ChatGPT plan, Kimi Code (HighSpeed refused for this account), the GLM
# Coding Plan, and OpenAI, Anthropic and Kimi Platform API keys. Nothing is sent to any
# provider. HASKAP_TEST_SHOTS names a directory for screenshots at desktop size.

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from harness.decide import spec_session
from harness.providers import accounts
from harness.runtime import agent_profiles as ap
from tests.support import signin
from tests.support import team_world as tw
from tests.support.browser import CHROME
from tests.support.shots import shots_folder

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

SHOTS = shots_folder("picker-order-ui")
SIZES = {"desktop": (1440, 900), "phone": (390, 844)}
HS = "kimi-for-coding-highspeed"
REFUSED = {HS: {"problem": "plan", "limited": True,
                "reason": "Not included in your Kimi Code plan: Kimi refused it for this account."}}
FULL = ("claude-code", "chatgpt", "kimi-code", "glm-coding", "openai", "anthropic", "kimi")
SONNET = {"route": "claude-code", "model": "anthropic/claude-sonnet-5"}
GPT = {"route": "chatgpt", "model": "openai/gpt-5.6-sol"}
GLM = {"route": "glm-coding", "model": "glm-coding/glm-5.3"}
API_BACKUP = {"route": "anthropic", "model": "anthropic/claude-opus-5"}
SUB_KINDS = {"Claude subscription", "ChatGPT plan", "Kimi Code", "GLM Coding Plan"}

TICKET = ("# T-1: Add a CSV export.\n\n<!-- haskap-ticket v2 -->\n"
          "<!-- written 2026-01-01 00:00:00Z by spec -->\n\n## Problem\n\nNo export.\n\n"
          "## Expected files\n\n- src/export.py\n- tests/test_export.py\n\n"
          "## Definition of done\n\n1. Export writes a CSV. 2. The suite passes.\n\n"
          "## Notes\n\n(none)\n")


# Makes every route in FULL connected, with Kimi Code refusing the HighSpeed model for
# this account.
# Returns: the routes mapping from team_world.routes.
def _routes(monkeypatch):
    r = tw.route("kimi-code")
    kimi = accounts.Route(adapter=r.adapter, connected=True, permitted=True, state="ready",
                          model_limits=REFUSED)
    return tw.routes(monkeypatch, connected=FULL, **{"kimi-code": kimi})


# The journey UI with every agent profile saved on a subscription and no API route:
# builders, the Task Planner, the test engineer and vision profiles on the Claude
# subscription, reviewers on the ChatGPT plan, the rest on the GLM Coding Plan.
# Returns: the journey dict plus its monkeypatch.
@pytest.fixture
def world(journey, monkeypatch):
    _routes(monkeypatch)
    for d in ap.PROFILES:
        ap.clear(d.id)
    for d in ap.PROFILES:
        pick = (GPT if d.id.startswith("reviewer") or d.id == "lead-reviewer"
                else SONNET if "builder" in d.id or "vision" in d.needs or d.id in ("spec", "test-engineer")
                else GLM)
        ap.save(d.id, pick, [])
    return {**journey, "monkeypatch": monkeypatch}


# Opens a signed-in Chrome page of the given size at `path`.
# Returns: the Page.
def _page(ui, tmp_path, size, path, name="chrome"):
    from tests.support.browser import Page

    w, h = SIZES[size]
    page = Page(tmp_path / f"{name}-{size}", width=w, height=h)
    signin.open_signed_in(page, ui, path)
    return page


# When HASKAP_TEST_SHOTS is set, scrolls `selector` (if given) to the top of the chat or
# the window and saves a screenshot under SHOTS.
def _shot(page, name, selector=None):
    if not SHOTS.name:
        return
    SHOTS.mkdir(parents=True, exist_ok=True)
    if selector:
        page.js(f"const e = document.querySelector({json.dumps(selector)}), c = document.getElementById('chat');"
                " if (e && c) c.scrollTop += e.getBoundingClientRect().top - c.getBoundingClientRect().top - 8;"
                " else if (e) e.scrollIntoView({block: 'start'});"
                " await new Promise(r => setTimeout(r, 400)); return 1")
    time.sleep(0.3)
    page.shot(SHOTS / name)


# Writes the ticket TICKET and a ready Task Planner conversation pointing at it.
# Returns: the conversation's session id.
def _task(ui) -> str:
    tickets = Path(ui["state"].tickets_root)
    tickets.mkdir(parents=True, exist_ok=True)
    (tickets / "0001-T-1.md").write_text(TICKET)
    s = spec_session.Session(session_id=spec_session.new_session_id(), objective="add export",
                             status="ready", recommendation={})
    s.ticket_path = str(tickets / "0001-T-1.md")
    spec_session.save(s, tickets)
    return s.session_id


GROUPS = """return [...document.querySelectorAll('#PICK-list [role=group]')].map(g => ({
    kind: g.dataset.kind, name: g.querySelector('[data-part=group-name]').innerText,
    label: g.querySelector('.gkind').innerText, line: g.classList.contains('kind-first'),
    options: [...g.querySelectorAll('[role=option]')].map(o => ({key: o.dataset.key,
      name: o.querySelector('[data-part=option-name]').innerText,
      disabled: o.getAttribute('aria-disabled') === 'true',
      reason: (o.querySelector('[data-part=option-reason]') || {}).innerText || ''}))}))"""


# Opens the picker `pick_id` once it exists and lists its groups and options.
# Returns: the GROUPS summary, one dict per group with its kind, name, label, divider
# flag and options.
def _open_picker(page, pick_id):
    page.js(f"const b = await until(() => document.getElementById('{pick_id}'), 30000);"
            " b.scrollIntoView({block: 'center'}); return 1")
    page.click(f"#{pick_id}")
    page.js(f"await until(() => document.querySelector('#{pick_id}-list [role=option]'), 30000); return 1")
    return page.js(GROUPS.replace("PICK", pick_id))


# Types `text` into the picker's search box.
# Returns: the GROUPS summary of what is listed after the search.
def _search(page, pick_id, text):
    page.js(f"const q = document.getElementById('{pick_id}-search'); q.value = {json.dumps(text)};"
            " q.dispatchEvent(new Event('input')); return 1")
    return page.js(GROUPS.replace("PICK", pick_id))


# Asserts every subscription group precedes every API group, the labels match the kinds,
# and one divider marks the first API group only when subscriptions come first.
def _assert_subscriptions_first(groups):
    kinds = [g["kind"] for g in groups]
    assert kinds == sorted(kinds, key=lambda k: k != "subscription"), kinds
    assert {g["name"] for g in groups if g["kind"] == "subscription"} <= SUB_KINDS
    assert all(g["label"] == ("Subscription" if g["kind"] == "subscription" else "Paid API") for g in groups)
    # One line where the API connections begin, nowhere else.
    lines = [g["name"] for g in groups if g["line"]]
    first_api = next((g["name"] for g in groups if g["kind"] == "api"), None)
    assert lines == ([first_api] if first_api and groups[0]["kind"] == "subscription" else []), lines


# The builder's primary and backup pickers and the Task Planner's picker list
# subscriptions first; HighSpeed is disabled with its reason, and a search for "opus"
# keeps the grouping across both kinds.
@pytest.mark.parametrize("size", ["desktop"])
def test_agent_profiles_and_task_planner_pickers_list_subscriptions_then_apis(world, tmp_path, size):
    page = _page(world, tmp_path, size, "/#agent-profiles/builder")
    try:
        groups = _open_picker(page, "pick-builder-0")
        _shot(page, f"picker-builder-subscriptions-first-{size}.png", "#pick-builder-0")
        # Scrolled to where the API connections begin, after every subscription.
        page.js("const lb = document.getElementById('pick-builder-0-list'), g = lb.querySelector('.kind-first');"
                " lb.scrollTop = g.offsetTop - lb.clientHeight / 2; return 1")
        _shot(page, f"picker-builder-where-apis-begin-{size}.png")
        searched = _search(page, "pick-builder-0", "opus")
        _shot(page, f"picker-builder-search-opus-{size}.png", "#pick-builder-0")
        # A backup's picker reads the same.
        page.js("document.getElementById('pick-builder-0-search').dispatchEvent("
                "new KeyboardEvent('keydown', {key: 'Escape', bubbles: true})); return 1")
        page.js("await until(() => !document.getElementById('pick-builder-0-list')); return 1")
        page.click("#pick-builder-add")
        backup = page.js("await until(() => document.querySelector('#pick-builder-1-list [role=option]'), 30000);"
                         + GROUPS.replace("PICK", "pick-builder-1").replace("return ", "return ", 1))
        assert not page.errors, page.errors
    finally:
        page.close()
    _assert_subscriptions_first(groups)
    _assert_subscriptions_first(backup)
    assert [g["name"] for g in groups] == [g["name"] for g in backup]
    by = {g["name"]: g for g in groups}
    hs = next(o for o in by["Kimi Code"]["options"] if o["key"].endswith(HS))
    assert hs["disabled"] and "Not included in your Kimi Code plan" in hs["reason"]
    # Searching by model name keeps the grouping, across both kinds.
    _assert_subscriptions_first(searched)
    names = {o["name"] for g in searched for o in g["options"]}
    assert names and all("opus" in n.lower() for n in names), names
    assert {g["kind"] for g in searched} == {"subscription", "api"}

    page = _page(world, tmp_path, size, "/#agent-profiles/spec", name="planner")
    try:
        planner = _open_picker(page, "pick-spec-0")
        _shot(page, f"picker-task-planner-{size}.png", "#pick-spec-0")
        assert not page.errors, page.errors
    finally:
        page.close()
    _assert_subscriptions_first(planner)


# A subscription-only team shows no spending limit, forecast, approval or dollar figure,
# and the team editor's picker lists subscriptions first.
@pytest.mark.parametrize("size", ["desktop"])
def test_the_team_editor_picker_and_a_subscription_only_team_have_no_spending_section(
        world, tmp_path, size):
    sid = _task(world)
    page = _page(world, tmp_path, size, f"/#setup/{sid}")
    try:
        page.js("await until(() => document.querySelector('ul.agent-tree') && !document.querySelector("
                "'ul.agent-tree[aria-busy=true]'), 90000); return 1", timeout=120)
        page.js("await until(() => document.getElementById('limits')"
                " && document.getElementById('limits').innerText.includes('Rounds'), 30000); return 1")
        seen = page.js("""return {routing_hidden: document.getElementById('routing').hidden,
            limit: !!document.getElementById('wf-allowance'), estimate: !!document.getElementById('estimate'),
            approve: !!document.getElementById('allowance-approve'),
            text: ['routing', 'limits'].map(id => document.getElementById(id).innerText).join(' '),
            start_blocked: (document.getElementById('start-blocked') || {}).innerText || ''}""")
        _shot(page, f"team-subscription-only-{size}.png", "#limits")
        agent = page.js("return [...document.querySelectorAll('li.agent-node')].map(li => li.dataset.agent)"
                        ".find(id => /^builder/.test(id))")
        page.js(f"const b = await until(() => document.getElementById('edit-{agent}'));"
                " b.scrollIntoView({block: 'center'}); b.click(); return 1")
        groups = _open_picker(page, f"pick-{agent}-0")
        _shot(page, f"picker-team-editor-{size}.png", f"#pick-{agent}-0")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert seen["routing_hidden"] and not seen["limit"] and not seen["estimate"] and not seen["approve"], seen
    assert "$" not in seen["text"] and "allowance" not in seen["text"].lower(), seen["text"]
    assert "spending" not in seen["start_blocked"].lower(), seen
    _assert_subscriptions_first(groups)


# One paid API backup gives one empty spending limit for the whole run that Start waits
# on, with no approval or forecast; setting it clears the wait.
@pytest.mark.parametrize("size", ["desktop"])
def test_one_paid_api_backup_shows_one_spending_limit_for_the_run(world, tmp_path, size):
    ap.save("builder", SONNET, [API_BACKUP])
    ap.save("lead-builder", SONNET, [API_BACKUP])
    sid = _task(world)
    page = _page(world, tmp_path, size, f"/#setup/{sid}")
    try:
        page.js("await until(() => document.querySelector('ul.agent-tree') && !document.querySelector("
                "'ul.agent-tree[aria-busy=true]'), 90000); return 1", timeout=120)
        page.js("await until(() => document.getElementById('wf-allowance'), 30000); return 1")
        before = page.js("""return {limits: document.querySelectorAll('#wf-allowance').length,
            value: document.getElementById('wf-allowance').value,
            routes: [...document.querySelectorAll('#routing-possible [data-route]')].map(s => s.innerText),
            waits: document.getElementById('start-blocked').innerText.includes('Set the API spending limit'),
            start: document.getElementById('start').disabled,
            approve: !!document.getElementById('allowance-approve'), estimate: !!document.getElementById('estimate'),
            text: document.getElementById('routing').innerText}""")
        _shot(page, f"team-one-api-route-limit-{size}.png", "#routing")
        page.js("const i = document.getElementById('wf-allowance'); i.value = '5';"
                " i.dispatchEvent(new Event('change')); return 1")
        page.js("await until(() => document.getElementById('start-blocked').hidden"
                " && !document.querySelector('ul.agent-tree[aria-busy=true]'), 30000); return 1")
        _shot(page, f"team-one-api-route-limit-set-{size}.png", "#routing")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert before["limits"] == 1 and before["value"] == "" and before["waits"] and before["start"], before
    assert not before["approve"] and not before["estimate"], before
    assert len(before["routes"]) == 1 and "Claude Opus 5" in before["routes"][0], before
    assert "backup" in before["routes"][0]
    assert "One limit for every paid call" in before["text"]
    assert "I approve" not in before["text"] and "estimate" not in before["text"].lower()


# ------------------------------------------------------------------ the run header

# Writes a simulated team run's records: its audit (run start plus `records`) and a
# saved workflow with these agents and allowance approval.
# Returns: the run folder.
def _team_run(root: Path, run_id: str, agents: dict, approved, *records) -> Path:
    from tests.support import audit_fixture as F

    run = root / "runs" / run_id
    F.write(run, F.run_start(), *records)
    params = {"stack": ["prepare", "implement", "independent-review"],
              "builders": 1, "specialists": [], "max_rounds": 3,
              "run_usd": 40, "on_threshold": "checkpoint", "reserve_pct": 10,
              "allowance_approved": approved, "on_chain_exhausted": "pause", "sharing": [],
              "search_mode": "disable", "agents": agents}
    (run / "workflow.json").write_text(json.dumps({"version": 4, "id": "wf", "parameters": params}))
    return run


HEADER = """const s = document.querySelector('[data-part=run-spend]');
    return {text: s ? s.innerText : '', api: s ? s.dataset.api : '',
            costs: !!document.getElementById('cost-basis')}"""


# On simulated runs, a subscription-only header shows no dollars and its usage details
# count subscription requests; with a paid API route, the header shows API spend against
# the run's one limit and subscription usage stays out of dollars.
@pytest.mark.parametrize("size", ["desktop"])
def test_the_run_header_shows_recorded_api_spend_apart_from_subscription_usage(world, tmp_path, size):
    from harness.record import events
    from tests.support import audit_fixture as F

    sub = {"builder-a": {"profile": "lead-builder", "chain": [SONNET]},
           "security-reviewer": {"profile": "reviewer-security", "chain": [GPT]}}
    plan_call = events.PlanCall(call_id="p1", stage="build", role="builder", model=SONNET["model"],
                                provider="claude-code", outcome="ok", requests=7,
                                input_tokens=12000, output_tokens=3000, route="claude-code",
                                agent_id="builder-a")
    _team_run(world["tmp"], "run-sub-only", sub, False, plan_call,
              F.outcome("paused"), F.run_end(usd=0.0))
    paid = {"research": {"profile": "research", "chain": [{"route": "kimi", "model": "kimi/kimi-k3"}]},
            **sub}
    charged = events.CallCharged(call_id="c1", stage="compare", role="rnd_compare", calculated_usd=1.37,
                                 tokens=51234, requests=3, outcome="ok")
    run = _team_run(world["tmp"], "run-paid", paid, True, plan_call, charged,
                    F.outcome("paused"), F.run_end(usd=1.37))
    # The calculated cost of its API call, as the run's trace records it.
    (run / "spans.jsonl").write_text(json.dumps(F.span_row(
        run_id="run-paid", stage="compare", role="rnd_compare", model="kimi/kimi-k3",
        cost_usd=1.37)) + "\n")
    page = _page(world, tmp_path, size, "/#run/run-sub-only")
    try:
        page.js("await until(() => document.querySelector('[data-part=run-spend]'), 30000); return 1")
        free = page.js(HEADER)
        _shot(page, f"run-header-subscriptions-only-{size}-simulated.png", "[data-part=run-summary]")
        page.click("#billing-details")
        page.js("await until(() => document.querySelector('[role=dialog]'), 10000); return 1")
        free_details = page.js("return document.querySelector('[role=dialog]').innerText")
        _shot(page, f"run-usage-details-subscriptions-only-{size}-simulated.png")
        page.js("document.querySelector('[role=dialog] [data-part=dialog-actions] button').click();"
                " await until(() => !document.querySelector('[role=dialog]'), 10000); return 1")
        page.js("location.hash = '#run/run-paid';"
                " await until(() => /API spend so far: .1\\.37/.test((document.querySelector('[data-part=run-spend]') || {}).innerText || ''), 30000);"
                " return 1")
        spent = page.js(HEADER)
        _shot(page, f"run-header-api-spend-{size}-simulated.png", "[data-part=run-summary]")
        page.click("#billing-details")
        page.js("await until(() => /API spending limit/.test((document.querySelector('[role=dialog]') || {}).innerText || ''), 10000); return 1")
        paid_details = page.js("return document.querySelector('[role=dialog]').innerText")
        _shot(page, f"run-usage-details-api-spend-{size}-simulated.png")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert free == {"text": "Subscriptions only: no API spending", "api": "none", "costs": False}, free
    assert "$" not in free_details, free_details
    assert "7 requests" in free_details and "Subscription usage" in free_details
    assert spent["api"] == "paid" and spent["text"].startswith("API spend so far: $1.37 of $40.00 limit"), spent
    assert "$40.00, for every API call in the run" in paid_details
    usage = next(ln for ln in paid_details.splitlines() if "requests" in ln)
    assert "$" not in usage, usage


# A run whose API call had a request answered with no usage report: the strict count keeps that
# request at its worst case against the limit, and the header and Usage details say the confirmed
# spend apart from what is held, never the worst case as money charged.
@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_the_run_header_shows_confirmed_spend_apart_from_what_is_held_for_unreported_usage(
        world, tmp_path, size):
    from harness.record import events
    from tests.support import audit_fixture as F

    paid = {"research": {"profile": "research", "chain": [{"route": "kimi", "model": "kimi/kimi-k3"}]}}
    charged = events.CallCharged(call_id="c1", stage="compare", role="rnd_compare", calculated_usd=2.06,
                                 tokens=51234, requests=3, outcome="error", unreported_usd=1.64)
    run = _team_run(world["tmp"], "run-held", paid, True, charged,
                    F.outcome("paused"), F.run_end(usd=2.06, unreported_usd=1.64))
    (run / "spans.jsonl").write_text(json.dumps(F.span_row(
        run_id="run-held", stage="compare", role="rnd_compare", model="kimi/kimi-k3",
        cost_usd=2.06)) + "\n")
    page = _page(world, tmp_path, size, "/#run/run-held")
    try:
        page.js("await until(() => /held/.test((document.querySelector('[data-part=run-spend]') || {}).innerText || ''), 30000); return 1")
        header = page.js(HEADER)
        _shot(page, f"run-header-held-for-unreported-{size}-simulated.png", "[data-part=run-summary]")
        page.click("#billing-details")
        page.js("await until(() => /API spending limit/.test((document.querySelector('[role=dialog]') || {}).innerText || ''), 10000); return 1")
        details = page.js("return document.querySelector('[role=dialog]').innerText")
        _shot(page, f"run-usage-details-held-for-unreported-{size}-simulated.png")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert header["text"].startswith("API spend so far: $0.42 confirmed of $40.00 limit"), header
    assert "up to $1.64 more held for calls whose usage was not reported" in header["text"], header
    assert "$2.06" not in header["text"], "the worst case is never said as money charged"
    assert "$0.42 spent (confirmed) · up to $1.64 more held for calls whose usage was not reported" in details
    assert "$2.06" not in details


CONVERSATION_SPEND = """const c = document.querySelector('[data-part=conversation-spend]'),
    n = document.querySelector('[data-part=conversation-limit]');
  return {line: c ? c.innerText : null, note: n ? n.innerText : null,
          W: document.documentElement.clientWidth, scroll: document.documentElement.scrollWidth}"""


# A Task Planner conversation one of whose API requests had no usage report, near its API
# spending limit: the line under the composer and the note above the messages say the
# confirmed spend apart from what is held, and the held part is never said as money charged.
@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_a_conversation_shows_confirmed_spend_apart_from_what_is_held_for_unreported_usage(
        world, tmp_path, size):
    state = world["state"]
    allowance = state.allowance_for(state.conversation_mode(""))
    assert allowance, "the configuration gives a conversation an API spending limit"
    tickets = Path(state.tickets_root)
    tickets.mkdir(parents=True, exist_ok=True)
    s = spec_session.Session(session_id=spec_session.new_session_id(), objective="add export")
    spec_session.append(s, "human", "Add a CSV export.")
    spec_session.append(s, "spec", "Which file should hold it?")
    total, held = round(allowance * 0.9, 2), round(allowance * 0.6, 2)
    s.spend_usd, s.spend_unreported_usd = total, held
    spec_session.save(s, tickets)
    page = _page(world, tmp_path, size, "/#session/" + s.session_id)
    try:
        page.js("await until(() => document.querySelector('[data-part=conversation-spend]')"
                " && document.querySelector('[data-part=conversation-limit]'), 30000); return 1")
        got = page.js(CONVERSATION_SPEND)
        _shot(page, f"conversation-spend-held-for-unreported-{size}-simulated.png",
              "[data-part=conversation-limit]")
        page.js("document.querySelector('[data-part=conversation-spend]').scrollIntoView({block: 'end'});"
                " await new Promise(r => setTimeout(r, 300)); return 1")
        _shot(page, f"conversation-spend-line-{size}-simulated.png")
        assert not page.errors, page.errors
    finally:
        page.close()
    money = lambda v: f"${v:,.2f}"
    assert got["line"] == (f"API spend: {money(total - held)} spent (confirmed) · up to {money(held)} more "
                           "held for calls whose usage was not reported."), got
    assert got["note"] == (f"This conversation has used {money(total)} of its {money(allowance)} API "
                           f"spending limit: {money(total - held)} confirmed, and up to {money(held)} held "
                           "for requests whose usage was not reported (not confirmed spending)."), got
    assert got["scroll"] <= got["W"], got
