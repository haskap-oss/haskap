# tests/ui/test_nested_lead_requirement.py
# Purpose: Checks how the run page shows a lead under a lead whose own delegation
#   requirement was not met.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The records are simulated (tests/support/exec_world.delegation_run): the Lead Builder
# asks d1 and d2; d1 leads and asks d3. Haskap's check of d1's own delegation
# requirement is recorded not met, as in a live run where the nested lead's helper was
# never integrated; the top lead's is met.
# Graph: the top group counts the helpers that lead asked itself (2), not every helper
# below it (3); folded, the one below is counted apart. The nested lead's card is in the
# warning state with its requirement as its result, never green "Completed".
# Activity: the nested lead's helper row and the requirement's own line say it was not
# met, in the warning tone, and name that lead.
# The browser test runs in Chrome at desktop size; HASKAP_TEST_SHOTS names a directory
# for screenshots (labelled -standin).

from __future__ import annotations

import re
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest

from harness.record import events
from harness.record.audit import AuditLog
from tests.support import exec_world as xw
from tests.support import signin
from tests.support.browser import CHROME, Page
from tests.support.shots import shots_folder

RID = "run-nested-unmet"
SHOTS = shots_folder("nested-lead-requirement")


# Writes the simulated delegation run RID under `root` plus two delegation-requirement
# records: d1's not met after one correction, the top lead's met.
# Returns: the run folder.
def _records(root: Path) -> Path:
    run_dir = xw.delegation_run(root, RID)
    log = AuditLog(root, RID)
    at = datetime(2026, 10, 11, 9, 4, 50, tzinfo=UTC)
    log.record(events.BlueprintCondition(
        ticket_id="T-1", blueprint="implement-delegated", role="helper", stage="build", round=1,
        builder_id=f"{xw.BUILDER}.d1", required=1, met=False, corrected=True, helpers=[],
        detail="0 integrated helper changes (required: 1); this work does not meet the "
               "delegated workflow it was approved as after one correction turn", ts=at))
    log.record(events.BlueprintCondition(
        ticket_id="T-1", blueprint="implement-delegated", role="builder", stage="build", round=1,
        builder_id=xw.BUILDER, required=1, met=True, corrected=False,
        helpers=[{"node": "d1", "agent": "builder-a--builder-helper", "integrated": True}],
        detail="1 integrated helper change (required: 1)", ts=at))
    return run_dir


# In the run graph and live view, d1's card is a warning whose result names the unmet
# requirement, while the top lead and d2, d3 stay completed.
def test_the_nested_leads_unmet_requirement_is_on_its_card_and_its_row(tmp_path):
    from harness.ui import reader, run_graph

    d = _records(tmp_path / "runs")
    g = run_graph.build(d)
    nodes = {n["id"]: n for n in g["nodes"]}
    d1 = nodes["helper:d1"]
    assert d1["state"] == "warning" and d1["result_tone"] == "warn", d1
    assert d1["result"].startswith("Its delegation requirement was not met"), d1["result"]
    assert [c["met"] for c in d1["workflow_conditions"]] == [False]
    # The top lead's own requirement was met: it stays as it was.
    assert nodes["agent:builder-a"]["state"] == "completed"
    assert [c["met"] for c in nodes["agent:builder-a"]["workflow_conditions"]] == [True]
    # Helpers whose lead had no requirement of its own: unchanged.
    assert nodes["helper:d2"]["state"] == nodes["helper:d3"]["state"] == "completed"
    lv = reader.live_view(d)
    rows = {n["id"]: n for n in lv["delegation"]}
    assert rows["d1"]["requirement"]["met"] is False and "requirement" not in rows["d2"]
    said = [e for e in lv["timeline"] if e.get("event") == "workflow"]
    assert {(e["role"], e["state"]) for e in said} == {("helper", "failed"), ("builder", "done")}


# A UI server in this process on a scratch port over the simulated run, with a signed-in
# session; shuts the server down afterwards.
@pytest.fixture
def served(tmp_path):
    from harness.config import load_config
    from harness.ui import server

    data = tmp_path / "ui"
    root = data / "runs"
    _records(root)
    repo = Path(__file__).resolve().parents[2]
    config = load_config(repo / "config/pipeline.yaml").model_copy(update={"runs_root": root})
    srv = server.serve(config=config, config_path=repo / "config/pipeline.yaml",
                       tickets_root=data / "tickets", port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        yield {"base": base, "session": signin.owner_session(base)}
    finally:
        srv.shutdown()
        srv.server_close()


# Saves a screenshot under SHOTS after a short pause when HASKAP_TEST_SHOTS is set.
def _shot(page, name: str) -> None:
    if SHOTS.name:
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.js("await new Promise(r => setTimeout(r, 300)); return 1")
        page.shot(SHOTS / name)


# In Chrome at 1440x1000, the Graph counts each lead's own helpers and shows d1 as a
# warning, and Activity marks d1's row and requirement line as not met.
@pytest.mark.browser
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
@pytest.mark.parametrize("size", [(1440, 1000)], ids=["desktop"])
def test_graph_counts_direct_helpers_and_activity_says_the_unmet_requirement(served, tmp_path,
                                                                               size):
    tag = "desktop" if size[0] > 800 else "phone"
    page = Page(tmp_path / f"chrome-{time.monotonic_ns()}", width=size[0], height=size[1])
    try:
        signin.open_signed_in(page, served["base"], f"/#run/{RID}/graph",
                              session=served["session"])
        page.js("await until(() => document.querySelector('#panel-graph .g-node[data-node]'), 20000);"
                " await document.fonts.ready; await new Promise(r => setTimeout(r, 400)); return 1")
        page.js("document.getElementById('graph-fit').click(); return 1")
        g = page.js("""const q = s => document.querySelector(s);
            return {heads: [...document.querySelectorAll('#panel-graph .g-chead')].map(t => t.textContent),
                    d1: q('#panel-graph .g-node[data-node="helper:d1"]').dataset.state,
                    d1cls: q('#panel-graph .g-node[data-node="helper:d1"]').getAttribute('class'),
                    d2: q('#panel-graph .g-node[data-node="helper:d2"]').dataset.state}""")
        _shot(page, f"nested-unmet-graph-{tag}-standin.png")
        page.js("document.querySelector('#panel-graph .g-node[data-node=\"helper:d1\"]')"
                ".dispatchEvent(new MouseEvent('click', {bubbles: true})); return 1")
        panel = page.js("await until(() => !document.querySelector('#panel-graph .g-panel').hidden);"
                        " await new Promise(r => setTimeout(r, 300));"
                        " return document.querySelector('#panel-graph .g-panel').innerText")
        _shot(page, f"nested-unmet-graph-details-{tag}-standin.png")
        page.js("document.querySelector('#panel-graph .g-panel button.close, #panel-graph .g-panel [data-part=graph-close]')?.click();"
                " document.getElementById('graph-helpers').click();"
                " await new Promise(r => setTimeout(r, 300)); return 1")
        pills = page.js("return Object.fromEntries([...document.querySelectorAll('#panel-graph .g-pill')]"
                        ".map(p => [p.dataset.cluster, p.textContent]))")
        page.js("document.querySelector('#tab-activity').click();"
                " await until(() => document.querySelector('[data-part=helper-group]'));"
                " await new Promise(r => setTimeout(r, 1500));"
                " for (const d of document.querySelectorAll('[data-part=helper-group]')) d.open = true; return 1")
        act = page.js("""const li = document.getElementById('helper-d1');
            const rq = li.querySelector('[data-part=helper-requirement]');
            li.scrollIntoView({block: 'center'});
            return {state: li.querySelector('.hstate').textContent,
                    dot: li.querySelector('[data-part=helper-head] .dot').className,
                    req: rq ? [rq.className, rq.dataset.met, rq.textContent] : null,
                    other: !!document.querySelector('#helper-d2 [data-part=helper-requirement]'),
                    group: li.closest('[data-part=helper-group]').querySelector('summary').textContent,
                    lines: document.body.innerText.split('\\n').filter(l => /delegation requirement/.test(l))}""")
        _shot(page, f"nested-unmet-activity-{tag}-standin.png")
        assert page.errors == [], page.errors
    finally:
        page.close()
    # The top lead asked 2 helpers itself; the lead under it asked 1.
    # (Each header then says how they stand, as Activity does: "...: 2 done".)
    assert any(re.search(r"(^|asked )2 helpers(:|$)", h) for h in g["heads"]), g["heads"]
    assert any(re.search(r"(^|asked )1 helper(:|$)", h) for h in g["heads"]), g["heads"]
    assert not any(re.search(r"(^|asked )3 helpers", h) for h in g["heads"]), g["heads"]
    folded = next(t for k, t in pills.items() if k == "agent:builder-a")
    assert "2 helpers (+1 below)" in folded, pills
    # Its card: the warning state, never green "Completed"; its result says why.
    assert g["d1"] == "warning" and "s-warning" in g["d1cls"] and g["d2"] == "completed", g
    assert "delegation requirement was not met" in panel, panel
    # Its row in Activity, and the requirement's own line naming that lead.
    assert act["state"] == "Requirement not met" and "warn" in act["dot"], act
    assert act["req"] and "warn-note" in act["req"][0] and act["req"][1] == "false", act
    assert "was not met: 0 helper contributions (required 1)" in act["req"][2], act
    assert not act["other"]
    assert act["group"].endswith("2 done, 1 requirement not met"), act["group"]
    nested = [x for x in act["lines"] if "NOT met" in x]
    top = [x for x in act["lines"] if "requirement met" in x]
    assert nested and top, act["lines"]
    assert nested[0].split(",")[0] != "Delegated implementation: delegation requirement NOT met"
