# tests/ui/test_step_details_ui.py
# Purpose: Checks in a real Chrome that clicking a step of a run's Workflow graph (the side panel
#   beside its conversation: page/conversation_run.js) opens its live details (page/graph.js over
#   GET /api/entry-runs/<id>/graph, harness.ui.step_details): the step
#   working now says Now (running, its time so far, how long it usually takes), Runs on, Agent,
#   Model (with Spread's reason), Spent (billed, requests on the plan, the plan's limit used),
#   Using, Takes and Makes ("not made yet"); its time ticks and its numbers follow the next poll;
#   a step still to run says where it runs with "you asked on <day>"; Watch its output opens
#   Activity showing that step only, and Ask Haskap about it puts the question in the
#   conversation's chat box without sending it; a finished step keeps its numbers; the panel works
#   at phone width, in light and dark; the plan card's steps say the same reasons quietly.
# Used by: pytest (scripts/run_tests.py collects it). The host is not run: a host-written run
#   folder stands in for it, kept running by a stand-in driver process; no model is called.

from __future__ import annotations

import json
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta

import pytest

from harness.runtime import confine
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.ui.test_step_details import ASK, SCAN, SPREAD_WHY, WRITE, _jsonl, stage

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]

from tests.support.shots import shots_folder

SHOTS = shots_folder("graph-step-details")
RID = "host-20261121-100000-dddddd"

# The details panel's facts, {name: text}, and its buttons.
FACTS = """const p = document.querySelector('[data-part=graph-details]');
  if (!p || p.hidden) return null;
  const out = {}; for (const dt of p.querySelectorAll('dl > dt')) out[dt.innerText] = dt.nextElementSibling.innerText;
  return {facts: out, title: p.querySelector('h3').innerText,
          buttons: [...p.querySelectorAll('[data-part=graph-step-actions] button')].map(b => b.innerText)}"""


# Clicks the graph's first card whose node id starts with prefix (a step's own cards); a folded
# step (its group card) is opened first.
def _click(page, prefix: str) -> None:
    page.js(f"""const sel = '.g-node[data-node^="{prefix}/"]';
      if (!document.querySelector(sel)) {{
        const g = document.querySelector('.g-node[data-node="grp:{prefix}"]');
        g.dispatchEvent(new MouseEvent('click', {{bubbles: true}}));
        await until(() => document.querySelector(sel), 10000); }}
      document.querySelector(sel).dispatchEvent(new MouseEvent('click', {{bubbles: true}}));
      await until(() => {{ const p = document.querySelector('[data-part=graph-details]');
        return p && !p.hidden && (p.dataset.node || '').startsWith('{prefix}/'); }}, 10000);
      return 1""")


def _facts(page) -> dict:
    return page.js(FACTS)


# Waits until the details panel's fact ``name`` passes ``test`` (a JS expression of ``v``).
def _until_fact(page, name: str, test: str, timeout: int = 15000) -> dict:
    page.js(f"""await until(() => {{ const r = (() => {{ {FACTS} }})();
      const v = r && r.facts[{json.dumps(name)}]; return v != null && ({test}); }}, {timeout}); return 1""",
            timeout=timeout / 1000 + 10)
    return _facts(page)


def test_a_steps_live_details(journey, tmp_path, monkeypatch):
    from harness.haskap_agents import planner
    from tests.support import planner_standin
    from tests.support.browser import Page
    from tests.ui.test_ui_conversation import _signed_in

    state = journey["state"]
    root = tmp_path / "host-runs"
    state.host_runs_root = root
    begun = datetime.now(UTC) - timedelta(seconds=192)
    start = begun.strftime("%Y-%m-%dT%H:%M:%SZ")
    said = datetime.now(UTC).astimezone().date() - timedelta(days=4)
    planner_standin.install(monkeypatch)
    page = Page(tmp_path / "chrome")
    driver = None
    try:
        _signed_in(page, journey)
        # The conversation the plan was started from (Haskap's client is the stand-in), its run.
        cid = page.js("const r = await post('/api/agents/planner', {request: 'Fix login', connection: '"
                      + planner_standin.CONNECTION + "'}); return r.id", timeout=60)
        d = stage(root, monkeypatch, rid=RID, start=start, said=said.isoformat(), cid=cid)
        (d / "host" / "status.json").write_text(json.dumps({"status": "running"}), encoding="utf-8")
        driver = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)", "host", RID],
                                  start_new_session=True)
        (d / "host" / "live.json").write_text(json.dumps({"pid": driver.pid}), encoding="utf-8")
        # (Once Haskap's first reply is saved, so its save keeps the run.)
        for _ in range(200):
            v = planner.get(cid)
            if not v.get("speaking") and len(v.get("messages") or []) >= 2:
                break
            time.sleep(0.1)
        planner.record_run(cid, {"run_id": RID, "at": time.time(), "task_version": 1})
        assert [r["run_id"] for r in planner.get(cid)["runs"]] == [RID]
        # The run's old address opens its conversation with its Workflow beside the chat; the same as a graph.
        page.js(f"location.hash = '#entryrun/{RID}';"
                f" await until(() => location.hash.startsWith('#planner/{cid}')"
                f" && document.querySelector('[data-part=run-steps] [data-node=\"{WRITE}\"]'), 30000);"
                " document.querySelector('[data-part=run-view] [data-view=graph]').click();"
                f" await until(() => document.querySelector('[data-part=ws-side] .g-node[data-node^=\"{WRITE}/\"]'), 30000);"
                " return 1", timeout=60)
        # The step working now: every field.
        _click(page, WRITE)
        got = _facts(page)
        f = got["facts"]
        assert list(f)[:8] == ["Now", "Runs on", "Agent", "Model", "Spent", "Using", "Takes", "Makes"], f
        assert f["Now"].startswith("Running · 3 min") and f["Now"].endswith("so far · usually about 5 min"), f
        assert f["Runs on"] == "This computer" and f["Agent"] == "Claude Code"
        assert f["Model"].endswith(" on ChatGPT plan · " + SPREAD_WHY), f
        assert f["Spent"] == "$0.00 billed · 3 requests on your plan · plan at 62% of its 5-hour limit", f
        assert f["Using"].startswith("Claude Code 2.1.332 (pinned)"), f
        assert f["Takes"] == "Your request" and f["Makes"] == "Code change (not made yet)", f
        assert got["buttons"] == ["Watch its output", "Ask Haskap about it"]
        if SHOTS.name:
            page.shot(SHOTS / "running-step-1280-light.png")
        # Its time ticks, and its numbers follow the next poll.
        before = f["Now"]
        _until_fact(page, "Now", f"v !== {json.dumps(before)}")
        _jsonl(d / "proxy.jsonl", [{"ts": start, "grant_id": "g1", "call_id": "c1", "status": 200}
                                   for _ in range(2)])
        f = _until_fact(page, "Spent", "v.includes('5 requests')")["facts"]
        assert f["Spent"] == "$0.00 billed · 5 requests on your plan · plan at 62% of its 5-hour limit"
        # Watch its output: Activity, showing this step only, until Show everything.
        page.js("document.querySelector('[data-part=graph-step-watch]').click(); return 1")
        act = page.js("""await until(() => document.getElementById('ws-tab-activity').getAttribute('aria-selected') === 'true', 5000);
          const groups = [...document.querySelectorAll('[data-part=activity-line]')];
          return {only: document.querySelector('[data-part=activity-only]').innerText,
                   shown: groups.map(g => g.dataset.node || ''), rows: document.querySelectorAll('[data-part=activity-list] .pa-rows li').length}""")
        assert act["only"].startswith("Showing Claude Code only."), act
        assert act["shown"] == [WRITE] and act["rows"], act
        page.js("document.querySelector('[data-part=activity-all]').click(); return 1")
        assert page.js("return document.querySelectorAll('[data-part=activity-line]').length") > 1
        assert page.js("return document.querySelector('[data-part=activity-only]').hidden")
        # Ask Haskap about it: the question in the conversation's chat box, not sent; the
        # graph stays beside the chat.
        before = len(planner.get(cid).get("messages") or [])
        page.js("document.getElementById('ws-tab-workflow').click();"
                " await until(() => document.querySelector('[data-part=graph-step-ask]'), 5000);"
                " document.querySelector('[data-part=graph-step-ask]').click(); return 1")
        ask = page.js("""const box = document.getElementById('input');
          return {value: box.value, focused: document.activeElement === box,
                  side: !!document.querySelector('[data-part=ws-side]'),
                  thread: document.getElementById('thread').innerText}""")
        assert ask["value"] == "Tell me about the Claude Code step" and ask["focused"] and ask["side"], ask
        time.sleep(1)
        assert "Tell me about" not in page.js("return document.getElementById('thread').innerText")
        assert len(planner.get(cid).get("messages") or []) == before
        page.js("const i = document.getElementById('input'); i.value = ''; i.dispatchEvent(new Event('input', {bubbles: true}));"
                " document.getElementById('ws-tab-workflow').click(); return 1")
        # The step still to run: where the plan put it, and the standing request behind it.
        _click(page, SCAN)
        f = _facts(page)["facts"]
        day = said.strftime("%A")
        assert f["Now"] == "Not started yet" and f["Runs on"] == f"Lab box · you asked on {day}", f
        assert page.js("return document.querySelector('[data-part=graph-step-asked]').title") == f"“{ASK}”"
        assert "Agent" not in f and "Model" not in f and f["Spent"] == "Nothing: it calls no model", f
        assert f["Using"].startswith("gitleaks ") and f["Takes"] == "Your request; What “Claude Code” made", f
        if SHOTS.name:
            page.shot(SHOTS / "step-to-run-1280-light.png")
        # A finished step keeps its numbers.
        _click(page, WRITE)
        end = (begun + timedelta(seconds=242)).strftime("%Y-%m-%dT%H:%M:%SZ")
        _jsonl(d / "audit.jsonl", [{"ts": end, "event": "adapter_finished", "entry_id": "claude-code",
                                    "entry_point": "change", "state": WRITE, "status": "completed",
                                    "outputs": []}])
        f = _until_fact(page, "Now", "v.startsWith('Finished')")["facts"]
        assert f["Now"] == "Finished · took 4 min 2 s · usually about 5 min", f
        assert f["Spent"] == "$0.00 billed · 5 requests on your plan", f
        time.sleep(4.5)                    # two more polls
        assert _facts(page)["facts"] == f
        # Phone width, light and dark: the panel is a sheet at the bottom, nothing scrolls sideways.
        colours = {}
        for scheme in ("light", "dark"):
            page.call("Emulation.setEmulatedMedia", features=[{"name": "prefers-color-scheme", "value": scheme}])
            for width, height in ((1280, 900), (390, 844)):
                page.size(width, height)
                _click(page, WRITE)
                got = page.js("""const p = document.querySelector('[data-part=graph-details]'), r = p.getBoundingClientRect();
                  return {wide: document.documentElement.scrollWidth > innerWidth + 1,
                          inside: r.left >= -1 && r.right <= innerWidth + 1 && r.bottom <= innerHeight + 1,
                          bg: getComputedStyle(p).backgroundColor,
                          why: getComputedStyle(p.querySelector('.g-why')).color,
                          ink: getComputedStyle(p.querySelector('dd')).color}""")
                assert not got["wide"] and got["inside"], (scheme, width, got)
                assert got["why"] != got["ink"], got
                assert set(_facts(page)["facts"]) >= {"Now", "Runs on", "Agent", "Model", "Spent", "Using", "Takes", "Makes"}
                colours[scheme] = got["bg"]
                if SHOTS.name:
                    page.shot(SHOTS / f"finished-step-{width}-{scheme}.png")
        assert colours["light"] != colours["dark"], colours
        # At phone width the panel is a sheet over the chat: Ask Haskap about it closes it, so the
        # chat box with the question is in view.
        page.js("document.querySelector('[data-part=graph-step-ask]').click(); return 1")
        ask = page.js("""const box = document.getElementById('input'), r = box.getBoundingClientRect();
          return {value: box.value, side: !!document.querySelector('[data-part=ws-side]'),
                  seen: r.bottom > 0 && r.top < innerHeight}""")
        assert ask == {"value": "Tell me about the Claude Code step", "side": False, "seen": True}, ask
        if SHOTS.name:
            page.shot(SHOTS / "ask-390-dark.png")
        assert not page.errors, page.errors
    finally:
        page.close()
        if driver is not None:
            driver.kill()
            driver.wait()


# The plan card's step list says the same reasons, quietly: the step the standing request placed
# says "· you asked on <date>" (beyond the last 7 days: the date), and the step Spread put on a
# model of its own says "· spread", with Spread's reason on hover.
def test_the_plan_cards_steps_say_their_reasons(journey, tmp_path, monkeypatch):
    from harness.haskap_agents import planner
    from tests.support.browser import Page
    from tests.ui.test_step_details import CID, TASK, plan_of
    from tests.ui.test_ui_conversation import _signed_in

    said = datetime.now(UTC).astimezone().date() - timedelta(days=20)
    monkeypatch.setattr(planner, "get", lambda cid: {"id": cid, "task": TASK, "plan": plan_of(said.isoformat())})
    page = Page(tmp_path / "chrome")
    try:
        _signed_in(page, journey)
        got = page.js(f"""wfChoose('text'); const node = document.createElement('div'), loading = document.createElement('div');
          node.id = 'test-plan-card'; node.append(loading); document.getElementById('thread').append(node);
          await hostPlanFill({{id: {json.dumps(CID)}, task: {json.dumps(TASK)}}}, node, loading, {{say: () => {{}}}});
          const steps = [...node.querySelectorAll('[data-part=plan-steps] li[data-entry]')];
          const q = (li, part) => {{ const e = li.querySelector('[data-part=' + part + ']'); return e ? e.innerText : ''; }};
          return {{machine: steps.map(li => q(li, 'plan-step-machine')), model: steps.map(li => q(li, 'plan-step-model')),
                   spreadWhy: (node.querySelector('[data-part=plan-step-spread]') || {{}}).title,
                   askedWhat: (node.querySelector('[data-part=plan-step-asked]') || {{}}).title}}""", timeout=60)
        when = f"{said.day} {said.strftime('%B')}" + ("" if said.year == datetime.now(UTC).astimezone().date().year else f" {said.year}")
        assert got["machine"][0] == "" and got["machine"][1].startswith(f"Runs on Lab box · you asked on {when}"), got
        assert got["askedWhat"] == f"“{ASK}”"
        assert got["model"][0].startswith("Model: ") and got["model"][0].endswith(" · spread"), got
        assert got["model"][1] == "" and got["spreadWhy"] == SPREAD_WHY
        # A model the plan itself gave the step is named the same way, without "spread".
        pinned = plan_of(said.isoformat())
        pinned[0].update(spread=False, model_why="")
        monkeypatch.setattr(planner, "get", lambda cid: {"id": cid, "task": TASK, "plan": pinned})
        own = page.js(f"""wfChoose('text'); const node = document.createElement('div'), loading = document.createElement('div');
          node.append(loading); document.getElementById('thread').append(node);
          await hostPlanFill({{id: {json.dumps(CID)}, task: {json.dumps(TASK)}}}, node, loading, {{say: () => {{}}}});
          return [...node.querySelectorAll('[data-part=plan-step-model]')].map(e => e.innerText)""", timeout=60)
        assert own == [got["model"][0].removesuffix(" · spread")], own
        if SHOTS.name:
            page.js("document.getElementById('test-plan-card').scrollIntoView(); return 1")
            page.shot(SHOTS / "plan-card-steps-1280-light.png")
        assert not page.errors, page.errors
    finally:
        page.close()
