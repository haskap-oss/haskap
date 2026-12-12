# tests/ui/test_conversation_run_ui.py
# Purpose: Checks in a real Chrome that a run lives in the conversation it was started from
#   (page/conversation_run.js, page/new_planner.js, page/plan.js): Start run on Haskap's plan
#   card stays in the same conversation, whose top shows the run's status strip (where it is,
#   "step 2 of 2", its spend of its limit, amber while it waits for you); its progress is quiet
#   one-line notes under a "Run started" divider, and Haskap's last card says what you can do (the
#   finish card: Done, with Approve);
#   Workflow, Deliverables and Activity open beside the chat from the strip and close again, the
#   chat staying in view (a full-screen sheet with Close at phone width); an old run page's
#   address opens the conversation with that run's panel; the sidebar has one row for the
#   conversation, showing the run's state, and none for the run; a later round (Ask for changes,
#   or the plan run again) is a "Round 2" divider in the same conversation. Light and dark.
# Used by: pytest (scripts/run_tests.py collects it). HASKAP_TEST_SHOTS names a directory for
#   screenshots.
#
# Haskap's client is the planner stand-in (tests/support/planner_standin.py) and `harness host`
# a stand-in that writes the run's folder as the host leaves it (tests/ui/test_entry_start.py
# _waiting); nothing reaches a provider and nothing runs.

from __future__ import annotations

import json

import pytest

from harness.runtime import confine
from harness.ui import host_runs
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.support.shots import shots_folder
from tests.ui.test_entry_run_ui import _fake_host, _page
from tests.ui.test_entry_start import _waiting

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]
SHOTS = shots_folder("conversation-run")
PLAN = {"title": "Look for leaked secrets", "goal": "No secret in the project",
        "kill_criteria": ["a secret is found"],
        "plan": [{"entry": "gitleaks", "entry_point": "scan", "does": "look for secrets"}]}


def _shot(page, name: str, width: int = 1280) -> None:
    if SHOTS.name:
        page.screenshot(SHOTS / name, width)


# The stand-ins: the host writes the run waiting for the person; Haskap proposes the plan.
def _ready(journey, tmp_path, monkeypatch):
    from harness.entries import install
    from harness.runtime import child_reaper
    from tests.support import planner_standin

    state = journey["state"]
    state.host_runs_root = tmp_path / "host-runs"
    seen = _fake_host(state, state.host_runs_root)
    monkeypatch.setattr(install, "installed", lambda entry: tmp_path)
    monkeypatch.setattr(child_reaper, "watch", lambda proc: None)
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.setattr(host_runs, "_project", lambda st: {"path": str(project), "name": "project"})
    standin = planner_standin.install(monkeypatch)
    standin.queue.append([("call", "propose_task", PLAN), ("text", "Here is the plan.")])
    return state, seen, standin


STRIP = """const s = document.querySelector('[data-part=run-strip]'), c = document.getElementById('chat');
  const side = document.querySelector('[data-part=run-side]');
  return {hash: location.hash, strip: s ? s.innerText : '', wait: s ? s.dataset.wait || '' : '',
    stuck: s ? getComputedStyle(s).position : '', panels: s ? [...s.querySelectorAll('[data-panel]')].map(b => [b.dataset.panel, b.getAttribute('aria-pressed')]) : [],
    notes: [...document.querySelectorAll('[data-part=run-note]')].map(n => n.innerText),
    dividers: [...document.querySelectorAll('[data-part=run-divider]')].map(n => n.innerText),
    card: (document.querySelector('[data-part=run-state-card]') || {}).innerText || '',
    logo: (x => x ? getComputedStyle(x, '::before').backgroundImage : '')(document.querySelector('[data-part=run-state-card]')),
    side: !!side && !side.hidden, sideBox: side && !side.hidden ? (r => [r.left, r.width])(side.getBoundingClientRect()) : null,
    chatBox: (r => [r.left, r.right, r.width])(c.getBoundingClientRect()),
    wide: document.documentElement.scrollWidth, win: innerWidth}"""


# Start run keeps the conversation: its strip at the top, quiet notes under a divider, Haskap's
# card with the decision; the panels open beside the chat and close; an old run page's address
# opens the conversation with its panel; the sidebar has the conversation's row only.
def test_a_plan_started_in_a_conversation_stays_in_it(journey, tmp_path, monkeypatch):
    from tests.support import planner_standin

    _state, seen, _standin = _ready(journey, tmp_path, monkeypatch)
    page = _page(journey, tmp_path)
    try:
        cid = page.js("""const r = await post('/api/agents/planner', {request: 'Check for secrets',
                connection: '""" + planner_standin.CONNECTION + """'});
            location.hash = '#planner/' + r.id;
            await until(() => document.querySelector('#plan-card #plan-start') && !document.getElementById('plan-start').disabled, 30000);
            document.getElementById('plan-start').click();
            await until(() => document.querySelector('[data-part=run-strip]:not([hidden])')
              && document.querySelector('[data-part=run-state-card] [data-part=entry-run-decide]'), 30000);
            await until(() => document.querySelectorAll('[data-part=run-note]').length >= 2, 20000);
            return r.id""", timeout=120)
        rid = seen[0][seen[0].index("--run-id") + 1]
        got = page.js(STRIP)
        _shot(page, "strip-desktop.png")
        assert got["hash"] == "#planner/" + cid, got["hash"]
        assert got["strip"].startswith("Waiting for your decision · step 2 of 2"), got["strip"]
        assert "$2.00" in got["strip"] and got["wait"] == "1" and got["stuck"] == "sticky", got
        assert [p for p, _ in got["panels"]] == ["workflow", "deliverables", "activity"]
        assert got["notes"][:2] == ["✓ gitleaks finished · 1 s", "✓ Haskap’s checks passed"], got["notes"]
        assert got["dividers"] == ["Run started"], got["dividers"]
        assert "is done. Everything passed." in got["card"] and "Approve" in got["card"], got["card"]
        assert "haskap-oss.svg" in got["logo"], got["logo"]
        assert not page.js("return !!document.querySelector('.er-av') || /(^|\\n)H(\\n|$)/.test(document.getElementById('thread').innerText)")
        # Workflow beside the chat: the chat stays in view, to its left.
        page.js("document.querySelector('[data-part=run-strip] [data-panel=workflow]').click();"
                " await until(() => /gitleaks/.test((document.querySelector('[data-part=run-side] [data-part=entry-run-graph] svg') || {}).textContent || ''), 20000);"
                " await new Promise(r => setTimeout(r, 600)); return 1")
        wf = page.js(STRIP)
        assert wf["side"] and wf["hash"] == f"#planner/{cid}/workflow", wf
        assert ["workflow", "true"] in wf["panels"]
        assert wf["chatBox"][2] >= 400 and wf["chatBox"][1] <= wf["sideBox"][0] + 1, wf
        _shot(page, "workflow-panel-desktop.png")
        page.js("document.querySelector('[data-part=run-strip] [data-panel=deliverables]').click();"
                " await until(() => document.querySelector('[data-part=run-side] [data-part=entry-run-deliverable-view] [data-part=entry-run-deliverable-open]'), 20000); return 1")
        dv = page.js("return document.querySelector('[data-part=run-side] [data-part=entry-run-deliverables]').innerText")
        assert "report" in dv and "gitleaks" in dv, dv
        _shot(page, "deliverables-panel-desktop.png")
        page.js("document.querySelector('[data-part=run-strip] [data-panel=activity]').click();"
                " await until(() => document.querySelector('[data-part=run-side] [data-part=entry-run-activity-feed] li'), 20000); return 1")
        _shot(page, "activity-panel-desktop.png")
        page.js("document.querySelector('[data-part=run-side-close]').click(); return 1")
        closed = page.js(STRIP)
        assert not closed["side"] and closed["hash"] == "#planner/" + cid, closed
        assert not page.js("return document.querySelector('.main').classList.contains('cr-open')")
        # The sidebar: one row for the conversation, with the run's state; none for the run.
        row = page.js("""const r = await until(() => { const x = document.querySelector('.side #list [data-part=side-row][data-kind=planner][data-id="CID"]');
              return x && /step 2 of 2/.test(x.innerText) && x; }, 30000);
            return {meta: r.querySelector('.m').innerText, dot: r.dataset.state,
              runs: document.querySelectorAll('.side [data-part=side-row][data-kind=entryrun]').length}""".replace("CID", cid))
        assert row["meta"] == "Waiting for your decision · step 2 of 2" and row["dot"] == "warn", row
        assert row["runs"] == 0, row
        # An old run page's address opens the conversation with the run's panel.
        page.js(f"location.hash = '#entryrun/{rid}';"
                f" await until(() => location.hash === '#planner/{cid}/workflow'"
                "   && document.querySelector('[data-part=run-side]:not([hidden]) [data-part=entry-run-graph]')"
                # (The panel opens at once; the strip is drawn once the run has been read.)
                "   && (document.querySelector('[data-part=run-strip]') || {}).innerText, 30000); return 1")
        old = page.js(STRIP)
        assert old["side"] and old["strip"], old
        # Dark, then a phone: the panel is a full-screen sheet with Close.
        page.js("document.documentElement.setAttribute('data-theme', 'dark'); await new Promise(r => setTimeout(r, 300)); return 1")
        _shot(page, "workflow-panel-dark.png")
        page.size(390, 844)
        page.js("await new Promise(r => setTimeout(r, 400)); return 1")
        phone = page.js(STRIP)
        assert phone["sideBox"] == [0, 390], phone["sideBox"]
        _shot(page, "workflow-panel-phone-dark.png", 390)
        page.js("document.querySelector('[data-part=run-side-close]').click(); await new Promise(r => setTimeout(r, 300)); return 1")
        phone = page.js(STRIP)
        assert not phone["side"] and phone["wide"] <= phone["win"] + 1, phone
        _shot(page, "strip-phone-dark.png", 390)
        page.js("document.documentElement.setAttribute('data-theme', 'light'); await new Promise(r => setTimeout(r, 300)); return 1")
        _shot(page, "strip-phone-light.png", 390)
        page.size(1280, 900)
        # Approve on Haskap's card ends it as Finished, in the strip and the sidebar row.
        page.js("document.querySelector('[data-part=run-state-card] [data-decision=approve]').click();"
                " await until(() => /^Finished/.test(document.querySelector('[data-part=run-strip-state]').innerText), 20000); return 1")
        done = page.js(STRIP)
        assert not done["wait"] and done["hash"].startswith("#planner/" + cid), done
        assert not page.errors, page.errors
    finally:
        page.close()


# A second round is a divider in the same conversation: Ask for changes on the run ("Round 2"),
# then the plan run again ("Round 3"), each run's notes below its own divider.
def test_later_rounds_are_dividers_in_the_same_conversation(journey, tmp_path, monkeypatch):
    from harness.haskap_agents import planner
    from tests.support import planner_standin

    state, _seen, _standin = _ready(journey, tmp_path, monkeypatch)
    first = _waiting(state.host_runs_root, "host-20261121-100000-aaaaa1")
    with open(first / "audit.jsonl", "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"ts": "2026-11-14T10:00:05Z", "event": "host_step", "node": "approve",
                             "node_type": "person", "outcome": "revise",
                             "detail": "scan the tests folder too"}) + "\n")
        fh.write(json.dumps({"ts": "2026-11-14T10:00:06Z", "event": "adapter_started",
                             "entry_id": "gitleaks", "state": "run"}) + "\n")
        fh.write(json.dumps({"ts": "2026-11-14T10:00:09Z", "event": "adapter_finished",
                             "entry_id": "gitleaks", "state": "run", "status": "completed",
                             "outputs": [], "problems": []}) + "\n")
    second = _waiting(state.host_runs_root, "host-20261121-100000-aaaaa2")
    page = _page(journey, tmp_path)
    try:
        cid = page.js("""const r = await post('/api/agents/planner', {request: 'Check for secrets',
                connection: '""" + planner_standin.CONNECTION + """'});
            await until(async () => !(await api('/api/agents/c/' + r.id)).speaking, 30000); return r.id""", timeout=60)
        from datetime import datetime

        for d, at in ((first, "2026-11-14T09:59:59Z"), (second, "2026-11-14T10:05:00Z")):
            planner.record_run(cid, {"run_id": d.name, "folder": str(d), "task_version": 1,
                                     "at": datetime.fromisoformat(at).timestamp()})
        page.js(f"location.hash = '#planner/{cid}';"
                " await until(() => document.querySelectorAll('[data-part=run-divider]').length >= 3, 30000);"
                " await new Promise(r => setTimeout(r, 500)); return 1", timeout=60)
        got = page.js("""const m = document.querySelector('[data-part=np-messages]');
            return [...m.querySelectorAll(':scope > .cr-divider, :scope > .cr-note')].map(x => x.innerText)""")
        _shot(page, "rounds-desktop.png")
        assert not page.errors, page.errors
    finally:
        page.close()
    dividers = [x for x in got if not x.startswith(("✓", "✗", "·", "●"))]
    assert dividers == ["Run started", "Round 2", "Round 3"], got
    # Each round's notes come after its divider.
    assert got.index("Round 2") < got.index("Round 3") and got.count("✓ gitleaks finished · 1 s") == 2, got
    assert got.index("✓ gitleaks finished · 3 s") > got.index("Round 2"), got
