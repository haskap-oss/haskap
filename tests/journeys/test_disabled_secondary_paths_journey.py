# tests/journeys/test_disabled_secondary_paths_journey.py
# Purpose: Journey 14: connections turned off in Model providers and Web search turned off stay off on
#   the secondary paths a real run and the background work take.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The person has the OpenAI API, the Anthropic API, the Kimi Platform and the Claude subscription
# connected, and saved agent profiles earlier with the Anthropic API or the Claude subscription
# first. Then, in Chrome, they turn the Claude subscription and the Anthropic API off (Settings,
# Model providers), see Web search off (Settings, Web search: off until a person turns it on, and
# they leave it so although some profiles say On), press Refresh availability (Agent
# profiles), start Create workflow (Workflows: a conversation with Designer) and ask Designer to draft
# an agent's text. Two real runs follow:
# * run A, the built-in team for this run only: a Lead Researcher whose helper begins on the Claude
#   subscription; a builder on the Anthropic API first; a security reviewer whose primary is refused
#   by its provider (a model the key is not given), with the Anthropic API as its next backup and
#   an OpenAI model after it, which answers one outage that the SDK retries; an architecture reviewer on
#   the Anthropic API first;
# * run B, a workflow of one agent step: a custom agent (Web search Off for the workflow) whose
#   chain is the Anthropic API, two OpenAI models and the Claude subscription. The OpenAI models are
#   at a rate limit, so the run pauses; the person presses Retry now on its page and the resumed run
#   passes over the turned-off entries again. Its review uses the saved reviewer profiles (the Claude
#   subscription and the Anthropic API first, Kimi Platform backups).
# What must hold: the turned-off connections get no request at all (no model request, no model
# list read, no sign-in use, no Designer turn or draft); no request any stand-in receives offers a
# web tool and no run may search; the records name each passed-over entry and why (turned off); the
# page says it where a person looks (the connection cards, Refresh availability, Designer's note,
# Troubleshooting's fallbacks, the paused run).
# Real: the UI server, Chrome, the sandboxed `harness run` children and the resumed run, the egress
# proxy, the dispatch gate, the chain loop and every record. Stand-ins: the providers
# (tests/support/provider_standin.py, kimi_standin.py and the Claude Code world of
# tests/support/journey_world.py), and every model answer and provider error, scripted.
# HASKAP_TEST_SHOTS names a directory for screenshots (disabled-secondary-paths/j14-*).

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest

from harness.runtime import confine, sandbox
from tests.support import signin
from tests.support.browser import CHROME
from tests.support.journey_world import (
    FIX_BASIC,
    JourneyWorld,
    Roster,
    Scripted,
    Seen,
    Step,
    leading,
    say,
    tagged,
)
from tests.support.loop_journeys import finish_props
from tests.support.shots import shots_folder

CAN, WHY = sandbox.available()
pytestmark = [pytest.mark.slow, pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]

SHOTS = shots_folder("disabled-secondary-paths")
OFF = ("claude-code", "anthropic")
CLAUDE_SUB = {"route": "claude-code", "model": "anthropic/claude-sonnet-5"}
CLAUDE_API = {"route": "anthropic", "model": "anthropic/claude-sonnet-5"}
OPUS_API = {"route": "anthropic", "model": "anthropic/claude-opus-5"}
TERRA = {"route": "openai", "model": "openai/gpt-5.6-terra"}
SOL = {"route": "openai", "model": "openai/gpt-5.6-sol"}
LUNA = {"route": "openai", "model": "openai/gpt-5.6-luna"}
KIMI = {"route": "kimi", "model": "kimi/kimi-k3"}
KIMI_CODE = {"route": "kimi", "model": "kimi/kimi-k2.7-code"}
KIMI_26 = {"route": "kimi", "model": "kimi/kimi-k2.6"}
TURNED_OFF = "Turned off in Model providers."
# OpenAI's documented rate limit answer (tests/support/provider_standin.py DOCUMENTED), resetting
# in two seconds so Retry now is not held up by it.
RATE = {"status": 429, "error": {"error": {
    "message": "Rate limit reached for requests", "type": "requests", "param": None,
    "code": "rate_limit_exceeded"}},
    "headers": {"x-ratelimit-remaining-requests": "0", "x-ratelimit-reset-requests": "2s"}}
# OpenAI's answer for a model the key is not given (that model only).
NO_MODEL = {"status": 404, "error": {"error": {
    "message": "The model `gpt-5.6-sol` does not exist or you do not have access to it.",
    "type": "invalid_request_error", "param": None, "code": "model_not_found"}}}
# A transient server error, answered once.
OUTAGE = {"status": 503, "error": {"error": {
    "message": "The server is overloaded or not ready yet.", "type": "server_error",
    "param": None, "code": None}}}
DESCRIBE = "A builder fixes the bug, then a reviewer checks the change, then my approval."
REPORT = "total_pages now rounds up, with a regression test."
# The Troubleshooting section that lists the fallbacks, the last one drawn.
FALLBACKS = ("[...document.querySelectorAll('.dx-sec')].filter("
             "s => (s.querySelector('h4') || {}).textContent === 'Fallbacks and limits').pop()")


# Takes a desktop and a phone screenshot named j14-<name>, scrolled to the element the JS
# expression `find` gives (when given), when HASKAP_TEST_SHOTS is set.
def _shot(page, name: str, find: str = "") -> None:
    if not SHOTS.name:
        return
    for w, h, tag in ((1280, 900, "desktop"), (390, 844, "phone")):
        page.size(w, h)
        page.js((f"({find})?.scrollIntoView({{block: 'start'}});" if find else "")
                + " await new Promise(r => setTimeout(r, 400)); return 1")
        page.shot(SHOTS / f"j14-{name}-{tag}-standin.png")
    page.size(1280, 900)


# The web tools by name, without an MCP server prefix ("mcp__haskap__"): Haskap's web_search
# and fetch_url, Claude Code's and Kimi's WebSearch and WebFetch, Kimi Platform's $web_search.
# A provider's own (versioned) types start with WEB_PREFIXES: web_search_20250305,
# web_search_preview, web_fetch_..., Z.ai's web_search_prime. Not a web tool: code_search.
WEB_NAMES = frozenset({"web_search", "fetch_url", "websearch", "webfetch", "$web_search"})
WEB_PREFIXES = ("web_search", "web_fetch")


# The names of the web tools a request offers (WEB_NAMES, WEB_PREFIXES), whatever the protocol.
def web_tools(body: dict) -> set[str]:
    out = set()
    for t in (body or {}).get("tools") or []:
        if not isinstance(t, dict):
            continue
        fn = t.get("function") if isinstance(t.get("function"), dict) else {}
        for name in (t.get("type"), t.get("name"), fn.get("name")):
            n = str(name or "").lower().rsplit("__", 1)[-1]
            if n in WEB_NAMES or n.startswith(WEB_PREFIXES):
                out.add(str(name))
    return out


# The scripted answers of this journey on top of the default ones (Scripted): the security
# reviewer's refused primary and its backup's one outage, the agent step of run B (its answer
# after the build at a rate limit until `phase` is "resumed"), and the Lead Researcher's delegation
# to its helper. Every request is observed for its web tools.
# State: phase, counts (scripted failures by name), web ((route, model, tools) of each request
#   offering any).
class Journey:
    # Adds the answers and the observer to `script`.
    def __init__(self, script: Scripted):
        self.phase = "first"
        self.outage_sent = False
        self.counts: dict[str, int] = {}
        self.web: list[tuple[str, str, list[str]]] = []
        lead = Roster()
        lead.add("lead researcher", leading("rnd_compare"),
                 say("delegate", operation="assign", agent="research.helper", wait=False,
                     task="Say what a partial last page should count as [helper research.helper]",
                     expected_output="Your findings.",
                     context="The task is in the ticket: total_pages drops the final partial page."),
                 say("delegate", operation="results"),
                 say("finish", message="three approaches", approaches=[
                     {"id": f"A{i}", "overview": f"approach {i}", "tradeoffs": "t", "risks": ""}
                     for i in (1, 2, 3)]))
        lead.add("research.helper", tagged("[helper research.helper]"),
                 say("finish", message="done", report="A partial last page is a page",
                     findings=["total_pages([1, 2, 3], 2) should be 2"], evidence=[], tests=[],
                     alternatives=[], uncertainties=[], incomplete=[], changed_files=[]))
        script.custom += [self.answer, lead]
        script.observers.append(self.look)

    # Notes a request that offers a web tool.
    def look(self, s: Seen) -> None:
        found = web_tools(s.body)
        if found:
            self.web.append((s.route, s.model, sorted(found)))

    # Counts one scripted failure by name.
    def count(self, name: str) -> None:
        self.counts[name] = self.counts.get(name, 0) + 1

    # The answers of the scripted failures and of the agent step; None for any other request.
    def answer(self, s: Seen):
        role = s.role.value if s.role is not None else ""
        props = finish_props(s)
        if "report" in props and "artifacts" in props and "done" in props:
            # Run B's agent step, its answer after the build: at a rate limit on every OpenAI
            # model until the resume; then the fix and its report.
            if self.phase == "first":
                self.count("step-rate-limit")
                return Step(raw=RATE)
            if s.results == 0:
                return say("terminal", command=FIX_BASIC)
            return say("finish", message="done", report=REPORT, artifacts=[], done=True)
        if s.route == "openai" and role == "security_reviewer" and s.model.endswith("gpt-5.6-sol"):
            self.count("reviewer-no-model")
            return Step(raw=NO_MODEL)
        if s.route == "openai" and role == "security_reviewer" and not self.outage_sent:
            self.outage_sent = True
            self.count("reviewer-outage")
            return Step(raw=OUTAGE)
        return None


# Run A's team for this run only (see the module comment).
def team_a(p: dict) -> None:
    agents = p["agents"]
    for k in [k for k, v in agents.items() if v.get("parent")]:
        del agents[k]

    # A run-specific chain for `agent`.
    def chain(agent: str, *entries: dict) -> None:
        agents[agent]["chain"] = [dict(e) for e in entries]
        agents[agent]["edited"] = True

    chain("research", TERRA)
    chain("builder-a", CLAUDE_API, KIMI_CODE)
    chain("security-reviewer", SOL, CLAUDE_API, TERRA)
    chain("design-reviewer", OPUS_API, LUNA)
    agents["research.helper"] = {"profile": "research-helper", "parent": "research",
                                 "chain": [dict(CLAUDE_SUB), dict(KIMI)], "edited": True}


# What the person saved before this journey: the profiles a run of the default team and of an agent
# step uses, and Designer, each with a connection that is turned off later first; the
# research profiles' Web search On; and the custom agent of run B with its own chain.
# Returns: the custom agent's id.
def earlier_choices(w: JourneyWorld) -> str:
    from harness.catalog import custom
    from harness.runtime import search_settings

    w.save_profiles({
        "builder": (CLAUDE_API, [KIMI_CODE]), "documentation": (CLAUDE_API, [KIMI_CODE]),
        "test-engineer": (CLAUDE_API, [KIMI_CODE]), "escalation": (CLAUDE_API, [KIMI_CODE]),
        "dependency-check": (CLAUDE_SUB, [TERRA]), "coordinator": (OPUS_API, [KIMI]),
        "reviewer-security": (CLAUDE_SUB, [KIMI]), "reviewer-architecture": (OPUS_API, [KIMI_26]),
        "designer": (CLAUDE_SUB, []),
    })
    for pid in ("research", "lead-researcher", "research-helper"):
        assert search_settings.save_profile(pid, "on")["ok"]
    a = custom.create({"name": "Change maker", "template": "builder",
                       "description": "Makes the change with its test.",
                       "purpose": "Makes the smallest change that fixes the task, with a test.",
                       "instructions": "Make the smallest change that fixes the task, with a test for it."})
    w.save_profiles({a.id: (CLAUDE_API, [LUNA, CLAUDE_SUB, SOL])})
    return a.id


# On Settings, Model providers: turns `route` off with its switch and waits for the card to say so.
# Returns: the lower-right toast the page shows (the switch itself changes state only, and
# nothing around it moves).
def turn_off(page, route: str) -> str:
    page.js(f"location.hash = '#settings/providers'; await until(() => document.getElementById('use-{route}'), 30000); return 1")
    assert page.js(f"return document.getElementById('use-{route}').getAttribute('aria-checked')") == "true"
    page.click(f"#use-{route}")
    return page.js(f"""return (await until(() => document.getElementById('use-{route}').getAttribute('aria-checked') === 'false'
                   && document.querySelector('#toasts .toast'), 30000)).innerText""")


# Waits until `cond` (no arguments) is true, every half second.
# Errors: AssertionError naming `what` after `timeout` seconds.
def wait_for(cond, what: str, timeout: float = 600) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if cond():
            return
        time.sleep(0.5)
    raise AssertionError(f"{what} did not happen in {timeout}s")


# The rows of a run file (JSON lines); [] when it is missing.
def rows(run_dir: Path, name: str) -> list[dict]:
    p = Path(run_dir) / name
    return [json.loads(x) for x in p.read_text().splitlines() if x.strip()] if p.exists() else []


# Waits until run `rid` has ended (JourneyWorld.wait_end), first until its record exists or its
# process ended without one.
# Returns: the run directory.
# Errors: AssertionError with what the process printed when it ended before writing its record.
def ended(w: JourneyWorld, rid: str) -> Path:
    child = w.state.started[rid]
    wait_for(lambda: (w.run_dir(rid) / "audit.jsonl").exists() or child.process.poll() is not None,
             f"the start of {rid}", timeout=300)
    assert (w.run_dir(rid) / "audit.jsonl").exists(), child.stderr.text() if child.stderr else rid
    return w.wait_end(rid, timeout=900)


# Opens Troubleshooting for run `rid` on its page and reads its Fallbacks and limits section.
# Returns: the section's text.
def fallbacks(page, rid: str) -> str:
    page.js(f"location.hash = '#run/{rid}'; await until(() => document.querySelector('[data-part=run-summary]'), 60000); return 1")
    page.js(f"troubleshooting('run', {rid!r}); return 1")
    return page.js(f"const sec = await until(() => {FALLBACKS}, 30000); return sec.innerText")


# Closes the Troubleshooting sheet with its Close button.
def close_reader(page) -> None:
    page.js("for (const m of document.querySelectorAll('div.modal')) [...m.querySelectorAll('button')].find(b => b.textContent === 'Close')?.click();"
            " await until(() => !document.querySelector('div.modal'), 10000); return 1")


# On run `rid`'s page: presses Retry now when it is enabled and waits for the new run's page.
# Returns: {"run_id"} of the new run, {"error"} the page's refusal, or {"waiting"} with the hint
#   of a disabled Retry now.
def retry_now(page, rid: str) -> dict:
    page.js(f"location.hash = '#run/{rid}'; await until(() => document.getElementById('cont-retry'), 60000); return 1")
    if page.js("return document.getElementById('cont-retry').disabled"):
        hint = page.js("return document.getElementById('cont-retry-why').textContent")
        page.js("location.hash = '#'; await new Promise(r => setTimeout(r, 1000)); return 1")
        return {"waiting": hint}
    page.click("#cont-retry")
    return page.js(f"""await until(() => (/^#run\\//.test(location.hash) && location.hash.split('/')[1] !== {json.dumps(rid)})
        || document.querySelector('[data-part=continuation-refused]'), 60000);
      const e = document.querySelector('[data-part=continuation-refused]');
      return e ? {{error: e.textContent}} : {{run_id: location.hash.split('/')[1]}}""")


# Module-scoped fixture: the whole journey, run once (see the module comment); its tests read what
# it collected. The world is closed after the module.
@pytest.fixture(scope="module")
def journey(tmp_path_factory):
    from tests.journeys.test_custom_journeys import start_custom
    from tests.support.browser import Page

    root = tmp_path_factory.mktemp("j14")
    script = Scripted()
    j = Journey(script)
    w = JourneyWorld(root / "w", plans=True, script=script, kimi=True)
    out: dict = {"world": w, "j": j}
    page = None
    try:
        # One SDK retry after a failed request, so a retried request shows.
        os.environ["HASKAP_API_RETRIES"] = "1"
        w.connect("openai", "anthropic", "kimi")
        w.sign_in_claude()
        out["cid"] = cid = earlier_choices(w)
        w.freeze_env()

        page = Page(root / "chrome", width=1280, height=900)
        signin.open_signed_in(page, w.ui, "/#settings/providers")
        out["notes"] = {r: turn_off(page, r) for r in OFF}
        # What the Claude Code world had been sent (the sign-in) when the switches went off.
        out["claude_before"] = len(w.coding.anthropic_log)
        _shot(page, "providers-off", "document.getElementById('route-claude-code')")
        # Agent profiles decide search; the retired global switch is absent.
        page.js("location.hash = '#settings/search'; await until(() => document.getElementById('ws-profile-policy'), 30000); return 1")
        out["search_default"] = page.js("return !!document.getElementById('ws-enabled')")
        out["search_hint"] = page.js("return document.getElementById('ws-profile-policy').textContent")
        _shot(page, "web-search-off", "document.getElementById('web-search-settings')")

        # Background work: Refresh availability (nothing applied), then Create workflow with
        # Designer and Designer's draft of an agent's text.
        page.js("location.hash = '#agent-profiles'; await until(() => document.querySelector('#defaults-apply:not([disabled])'), 30000); return 1")
        page.click("#defaults-apply")
        page.js("await until(() => document.querySelector('#defaults-preview[open] [data-part=defaults-connection]'), 30000); return 1")
        page.click("#defaults-refresh")
        page.js("await until(() => /^Checked now/.test((document.querySelector('#defaults-preview [data-part=defaults-checked]')"
                " || {}).textContent || ''), 30000); return 1")
        out["conns"] = page.js("""return Object.fromEntries([...document.querySelectorAll('#defaults-preview [data-part=defaults-connection]')]
            .map(li => [li.dataset.route, {state: li.dataset.state, text: li.innerText}]))""")
        _shot(page, "refresh-availability", "document.getElementById('defaults-connections-h')")
        page.js("document.getElementById('defaults-preview').close(); return 1")
        # The same refresh's answer, as the page's route gives it.
        out["refresh"] = page.js("return await post('/api/catalog/refresh', {why: 'user'})")
        page.js("location.hash = '#workflows'; await until(() => document.getElementById('workflow-create'), 30000); return 1")
        page.click("#workflow-create")
        page.js("await until(() => document.getElementById('new-designer'), 30000); return 1")
        page.click("#input")
        page.type(DESCRIBE)
        page.click("#send")
        out["draft_note"] = page.js("return (await until(() => document.querySelector('[data-part=send-state][data-state=unsent]'), 90000)).textContent")
        _shot(page, "designer-no-model", "document.querySelector('[data-part=send-state]')")
        out["draft"] = page.js(f"return await post('/api/custom/agents/draft', {{notes: {json.dumps(DESCRIBE)}}})")

        # Run A: the built-in team with a lead and its helper, backups and a retry.
        definition = w.setup(w.task(), variants={"research": "lead-researcher"}, edit=team_a)
        definition["parameters"]["search_mode"] = "disable"
        out["a"] = w.start(definition, request_id="j14-a")
        out["a_dir"] = ended(w, out["a"])
        out["a_fallbacks"] = fallbacks(page, out["a"])
        _shot(page, "run-a-fallbacks", FALLBACKS)
        close_reader(page)

        # Run B: the agent-step workflow of the custom agent, Web search Off for the workflow,
        # saved as Designer's Approve saves it and started as journey B starts one.
        from harness.workflow import custom_workflows as cw

        made = cw.create({
            "name": "Fix it", "stages": [{"type": "agent", "id": "s1", "agent": cid,
                                          "assignment": "Fix the task's bug and add a test for it."}],
            "settings": {"web_research": "off"}}, config=w.state._workflow_config(),
            config_path=w.state.config_path)
        out["b"], _ = start_custom(page, w.task(), made.id, "0001-T-1.md", "j14-b")
        out["b_dir"] = ended(w, out["b"])
        page.js(f"location.hash = '#run/{out['b']}'; await until(() => document.getElementById('cont-retry'), 60000); return 1")
        out["b_page"] = page.js("return document.querySelector('main').innerText")
        _shot(page, "run-b-paused", "document.querySelector('[data-part=run-summary]')")
        out["b_fallbacks"] = fallbacks(page, out["b"])
        close_reader(page)

        # The person presses Retry now on run B's page once the limit has passed.
        j.phase = "resumed"
        got: dict = {}

        # One press of Retry now; true once a resumed run started.
        def resumed() -> bool:
            got.clear()
            got.update(retry_now(page, out["b"]))
            return "run_id" in got

        try:
            wait_for(resumed, "a resume of run B", timeout=90)
        except AssertionError as exc:
            raise AssertionError(f"{exc}: {got}") from None
        out["c"] = got["run_id"]
        out["c_dir"] = ended(w, out["c"])
        out["c_fallbacks"] = fallbacks(page, out["c"])
        _shot(page, "run-b-resumed-fallbacks", FALLBACKS)
        close_reader(page)
        out["errors"] = list(page.errors)
        yield out
    finally:
        if page is not None:
            page.close()
        w.close()


# The chain_transition rows of a run for `agent`, as (from route, to route, outcome, the cause's
# code, the checks that failed on the entry moved to).
def moves(w, run_dir: Path, agent: str) -> list[tuple]:
    return [(e["from_route"], e["to_route"], e["outcome"], (e.get("cause") or {}).get("code"),
             sorted(k for k, v in (e.get("constraints") or {}).items() if not v.get("ok")))
            for e in w.events(run_dir, "chain_transition") if e.get("agent_id") == agent]


# The person turns both connections off on the Settings page and Web search is off (its default),
# and the background work keeps to it: Refresh availability reads nothing for either connection
# and says each is turned off; Describe your workflow sends nothing, and its answer names the
# reason.
def test_the_switches_and_the_background_work(journey):
    assert journey["notes"] == {"claude-code": "Connection disabled. Saved profiles are kept.",
                                "anthropic": "Connection disabled. Saved profiles are kept."}
    assert journey["search_default"] is False
    assert journey["search_hint"].startswith("Each agent searches as its Agent profile says;"), journey["search_hint"]
    conns, routes = journey["conns"], journey["refresh"]["routes"]
    for r in OFF:
        assert conns[r]["state"] == "unavailable", conns
        assert conns[r]["text"].endswith("Turned off: never in this setup or a run."), conns[r]
        assert (routes[r]["state"], routes[r]["reason"], routes[r]["requests"]) == (
            "skipped", "Turned off: not checked.", 0), routes[r]
    assert journey["refresh"]["inference_requests"] == 0
    d = journey["draft"]
    assert (d["ok"], d["kind"], d["requests"]) == (False, "no_model", 0), d
    assert d["tried"] == [{**CLAUDE_SUB, "reason": TURNED_OFF}], d["tried"]
    assert journey["draft_note"].startswith(
        "Not sent. Designer has no model it can use now. Claude Sonnet 5 on Claude subscription: "
        "Turned off in Model providers."), journey["draft_note"]
    assert journey["errors"] == []


# Over the whole journey the turned-off connections were sent nothing: no request reached the
# Anthropic API stand-in (no model list read either), the Claude Code world saw nothing after the
# sign-in, no scripted answer came from either, and the egress proxy of every run forwarded only to
# the connections left on. No request offered a web tool, and every agent of every run, helpers
# and the step's agent included, was kept from searching by the run and workflow settings.
def test_nothing_reached_a_turned_off_connection_and_nothing_searched(journey):
    w = journey["world"]
    assert [p for p in w.providers.posts if p["provider"] == "anthropic"] == []
    assert [g for g in w.providers.seen if "x-api-key" in {k.lower() for k in g["headers"]}] == []
    assert w.coding.anthropic_log[journey["claude_before"]:] == []
    assert not [r for r in w.script.log if r["route"] in OFF], w.transcript()
    assert journey["j"].web == []
    for key in ("a_dir", "b_dir", "c_dir"):
        run_dir = journey[key]
        forwarded = {r.get("provider") for r in rows(run_dir, "proxy.jsonl")}
        assert forwarded and forwarded <= {"openai", "kimi"}, (key, forwarded)
        kept = json.loads((run_dir / "workflow.json").read_text())["parameters"]["search_policy"]
        assert {a: (e["search"], e["reason"]) for a, e in kept["agents"].items()} == {
            a: (False, "run_off") for a in kept["agents"]}, (key, kept["agents"])
        assert not [x for x in rows(run_dir, "research.jsonl") if x.get("kind") == "search"]
    agents_a = json.loads((journey["a_dir"] / "workflow.json").read_text())["parameters"]["search_policy"]["agents"]
    assert "research.helper" in agents_a and "step-s1" in json.loads(
        (journey["b_dir"] / "workflow.json").read_text())["parameters"]["search_policy"]["agents"]


# Run A reaches approval with every passed-over entry recorded and why: the lead's helper, the
# builder and the architecture reviewer move from their turned-off primaries; the security reviewer's
# refused primary moves past the turned-off Anthropic API to Terra, whose one outage is retried on
# Terra itself. Troubleshooting says each move, with "Turned off in Model providers.".
def test_run_a_passes_over_the_turned_off_entries_of_helpers_backups_and_retries(journey):
    w, run_dir = journey["world"], journey["a_dir"]
    [o] = w.events(run_dir, "ticket_outcome")
    assert o["status"] == "awaiting_approval", w.transcript()
    assert moves(w, run_dir, "research.helper") == [("claude-code", "kimi", "switched", "permitted", [])]
    assert moves(w, run_dir, "builder-a") == [("anthropic", "kimi", "switched", "permitted", [])]
    assert moves(w, run_dir, "design-reviewer") == [("anthropic", "openai", "switched", "permitted", [])]
    sec = moves(w, run_dir, "security-reviewer")
    refused = sec[0][3] if sec else ""
    assert refused and refused != "permitted" and sec == [
        ("openai", "anthropic", "skipped", refused, ["permitted"]),
        ("openai", "openai", "switched", refused, [])], sec
    # The outage on Terra was retried by the SDK on Terra: two requests, the second answered.
    terra = [r["status"] for r in rows(run_dir, "proxy.jsonl")
             if r.get("role") == "security_reviewer" and r.get("model") == TERRA["model"]]
    assert terra[:2] == [503, 200] and journey["j"].counts["reviewer-outage"] == 1, terra
    assert journey["j"].counts["reviewer-no-model"] == 1
    text = journey["a_fallbacks"]
    for who in ("Research helper", "Builder", "Architecture reviewer", "Security reviewer"):
        assert who in text, (who, text)
    assert text.count(TURNED_OFF) >= 4, text


# Run B pauses at the rate limit with its turned-off entries recorded as passed over and the page
# naming them; Retry now starts a resumed run that takes up the step's finished build and asks
# only the paused call again: it answers on OpenAI, and a turned-off entry it meets is recorded
# as passed over, never sent anything.
def test_run_b_pauses_and_its_resume_passes_over_the_turned_off_entries(journey):
    w, b, c = journey["world"], journey["b_dir"], journey["c_dir"]
    [ex] = w.events(b, "chain_exhausted")
    assert (ex["agent_id"], ex["action"], ex["reason"]) == ("step-s1", "paused", "limit"), ex
    assert [(e["route"], e["outcome"], e.get("failed_checks")) for e in ex["entries"]] == [
        ("anthropic", "skipped", ["permitted"]), ("openai", "failed", None),
        ("claude-code", "skipped", ["permitted"]), ("openai", "skipped", ["availability"])]
    assert journey["j"].counts["step-rate-limit"] >= 1
    page = journey["b_page"]
    assert "Anthropic API: Unavailable, turned off in Model providers." in page, page
    assert "Claude subscription: Unavailable, turned off in Model providers." in page, page
    # The limit is said as OpenAI's rate limit, each OpenAI entry by its model, no wait for a
    # reset nobody gave, and a resume names only the connections it can use.
    assert "Paused at a rate limit of OpenAI API" in page and "subscription limit" not in page
    assert "OpenAI API (GPT-5.6 Luna): Available" in page and "OpenAI API (GPT-5.6 Sol):" in page
    assert "did not say when" not in page, page
    [line] = [x for x in page.splitlines() if x.startswith("A resume can make requests for:")]
    assert "Anthropic API" not in line and "Claude subscription" not in line, line
    assert w.events(c, "run_resumed")
    assert all(m[3] == "permitted" for m in moves(w, c, "step-s1") if {m[0], m[1]} & set(OFF)), \
        moves(w, c, "step-s1")
    assert w.events(b, "build") and not w.events(c, "build"), \
        "the build run B finished is taken up, not made again"
    steps = [e for e in w.events(c, "call_dispatched") if e.get("agent_id") == "step-s1"]
    assert steps and {e["route"] for e in steps} == {"openai"}, steps
    assert TURNED_OFF in journey["c_fallbacks"]


# The resumed run B goes on to its review and approval: its two reviewers begin on a connection
# the person turned off and both run on their paid Kimi Platform backups, each with its own place
# in the review stage's spending batch (the batch is sized by the entries that are dispatched).
def test_the_resumed_run_b_reaches_approval(journey):
    w, c = journey["world"], journey["c_dir"]
    [o] = w.events(c, "ticket_outcome")
    assert o["status"] == "awaiting_approval", [
        (e.get("agent_id"), [(x["route"], x["outcome"], x.get("reason")) for x in e["entries"]])
        for e in w.events(c, "chain_exhausted")]
