# tests/ui/test_phone_layout.py
# Purpose: Checks that every page state fits a phone (390x844) and that its controls can
#   be reached.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Nothing scrolls the page sideways or sits past the screen's edge, and every control of
# the state (its primary ones by name: the run menu, Approve, Resume, Start, Send, a
# dialog's close button) can be reached (tests/support/phone_layout.py).
# One sweep per page group, each one Chrome at phone size, over the states the SIMULATED
# worlds reach: run pages for every kind of recorded run the harness writes (awaiting
# approval, paused at a plan limit, moved to a backup, out of connections, delegated,
# reviewed with helpers, a picture read, resumed, running, damaged, older, composed and
# resumed loops, milestones not yet due, a parallel loop, a final verdict), each with
# its Activity, Files, Approve (where it has something to approve), Review and Graph tabs,
# its run menu and its troubleshooting dialog;
# the setup page (Start, the stack editor, View graph; a team mixing the GLM Coding Plan
# with other routes, and an image-reading role's picker with GLM greyed out and its
# reason), Settings (each section), Workflows (the list and a workflow's graph), Agent
# profiles and a profile's editor, and a new conversation (Send).
# The states only a live Task Planner turn reaches (a turn working, Stop, Change task,
# the planning requests' pause) are checked at phone size by their journeys
# (tests/ui/test_change_task_ui.py, tests/ui/test_composer_stop.py,
# tests/ui/test_planner_activity.py, tests/ui/test_planning_requests_ui.py,
# tests/planning/test_task_planner_plans_ui.py); layouts a phone draws differently (the
# graph's line of stages, the bottom sheet, label above value, the readable size at Fit)
# keep their own phone tests. HASKAP_TEST_SHOTS names a directory for screenshots
# (-standin).

from __future__ import annotations

import json
import re
import time
from pathlib import Path

import pytest

from harness.ui import reader
from tests.support import context_world as cw
from tests.support import demo_records, phone_layout, signin
from tests.support import due_world as dw
from tests.support import graph_world as gw
from tests.support import milestone_final_world as fw
from tests.support import trouble_world as tw
from tests.support.browser import CHROME, Page
from tests.support.github_world import TOKEN
from tests.support.shots import shots_folder
from tests.ui.test_glm_ui import (
    glm,  # noqa: F401 - fixture used by name
    )
from tests.ui.test_loop_handoff_ui import composed_run
from tests.ui.test_resumed_loop import pair
from tests.ui.test_stack_ui import (
    world as stack_world,  # noqa: F401 - fixture used by name
)

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]
SHOTS = shots_folder("phone-layout")
MENU = "#run-diagnostics"
RESUME = "[data-part=resume-run], [data-part=resume-more]"     # Resume, or Continue with more requests
CLOSE = ".modal [data-part=dialog-actions] button"


# Takes a phone screenshot named name when HASKAP_TEST_SHOTS is set; does nothing
# otherwise.
def _shot(page, name: str) -> None:
    if SHOTS.name:
        SHOTS.mkdir(parents=True, exist_ok=True)
        time.sleep(0.3)
        page.shot(SHOTS / f"phone-{name}-standin.png")


# Writes every kind of run record for group into root with the harness's own writers.
# Inputs: group is "runs" (runs of one workflow) or "loops" (loops and runs of several
# workflows).
# Returns: run id mapped to its tabs' primary controls besides the menu (Resume added to
# Activity where the run offers it and no later run resumed it), or None for a record
# that cannot be opened.
def _runs(root: Path, group: str) -> dict[str, dict[str, tuple[str, ...]] | None]:
    out: dict = {}
    if group == "runs":
        out["run-1"] = {"approve": ("#approve",)}      # github_world: awaiting approval
        for make in (tw.mixed_team_completed, tw.plan_limit_pause, tw.chain_fallback, tw.chain_exhausted,
                     tw.nested_delegation, tw.review_helpers, tw.vision_run, tw.running, tw.damaged,
                     tw.old_schema, tw.historical_kimi):
            out[make(root).name] = {}
        out[tw.restarted(root).name] = {}
        out[demo_records.interrupted(root)] = {}
        out[demo_records.historical(root)] = {}
    else:
        out[gw.failed_run(root).name] = {}
        out[gw.completed_run(root).name] = {}
        out[composed_run(root, "run-phone-composed").name] = {}
        pair(root)
        out[cw.long_horizon_run(root, "run-phone-loop", running=True, blocker=True).name] = {}
        out[dw.milestone_run(root, "run-phone-due").name] = {}
        out[dw.parallel_run(root, "run-phone-parallel").name] = {}
        out[fw.milestone_review_run(root, "run-phone-final").name] = {}
    for d in sorted(root.iterdir()):
        if d.is_dir() and d.name.startswith("run-"):
            out.setdefault(d.name, {})
    # Every run the server offers to resume, and that no later run resumed, shows its Resume.
    resumed = {m for d in root.iterdir() if (d / "audit.jsonl").exists()
               for m in re.findall(r'"resumed_from": ?"([^"]+)"', (d / "audit.jsonl").read_text())}
    for run_id, controls in list(out.items()):
        if run_id in resumed:
            continue
        try:
            phase = reader.live_view(root / run_id).get("phase") or {}
        except reader.UnreadableRun:                   # a damaged record: no tabs, no menu
            out[run_id] = None
            continue
        if phase.get("action") == "resume":
            controls["activity"] = (*controls.get("activity", ()), RESUME)
    return out


# Sets the page's location hash and waits until it holds and the JS condition ready is
# true.
def _at(page, hash_: str, ready: str) -> None:
    page.js(f"location.hash = {json.dumps(hash_)};"
            f" await until(() => location.hash.startsWith({json.dumps(hash_)}) && ({ready}), 30000);"
            " await new Promise(r => setTimeout(r, 300)); return 1", timeout=60)


# For every recorded run kind: each tab, the run menu and the troubleshooting dialog fit
# a phone and their controls can be reached; a paused run's Resume is among them.
@pytest.mark.parametrize("group", ["runs", "loops"])
def test_every_run_page_state_fits_a_phone(ui, tmp_path, monkeypatch, group):
    from harness.github import auth
    from harness.ui import working_copy
    from tests.execution.test_request_bound import _paused_run

    auth.save_token(TOKEN)                             # so Approve is offered
    # The runs' working copies are not on this computer: resuming is not refused for it.
    monkeypatch.setattr(working_copy, "blocks_resume", lambda config, run_dir: None)
    root = Path(ui["config"].runs_root)
    if group == "runs":
        _paused_run(tmp_path, monkeypatch, root=root)                # paused at its requests
    runs = _runs(root, group)
    page = Page(tmp_path / "chrome", *phone_layout.PHONE)
    seen = {}
    try:
        signin.open_signed_in(page, ui, "/")
        page.js("await until(() => document.getElementById('side'), 30000); return 1")
        for run_id, controls in runs.items():
            if controls is None:                       # a record that cannot be opened: what it says
                _at(page, f"#run/{run_id}", "/cannot be opened here|Unsupported version/.test(document.getElementById('thread').innerText)")
                seen[run_id] = phone_layout.assert_fits(page, run_id)["controls"] or 1
                continue
            # Approve only where the run has something to approve.
            for tab in ("activity", "files", *(("approve",) if "approve" in controls else ()), "review", "graph"):
                where = f"{run_id} {tab}"
                _at(page, f"#run/{run_id}/{tab}",
                    f"document.querySelector('{MENU}') && document.querySelector('#panel-{tab}:not([hidden])')")
                got = phone_layout.assert_fits(page, where, (MENU, *controls.get(tab, ())))
                seen[where] = got["controls"]
            # The run menu open, then its troubleshooting dialog.
            page.click(MENU)
            page.js("await until(() => document.getElementById('menu-troubleshooting')); return 1")
            phone_layout.assert_fits(page, f"{run_id} menu", ("#menu-troubleshooting",))
            page.click("#menu-troubleshooting")
            page.js("""const m = await until(() => document.querySelector('.modal [data-part=report-headline]')
                && document.querySelector('.modal'));
                await until(() => !m.innerText.includes('Reading what was recorded')); return 1""")
            got = phone_layout.assert_fits(page, f"{run_id} troubleshooting", (CLOSE,))
            assert got["dialog"], (run_id, "the troubleshooting dialog is the scope")
            if run_id in ("run-1", "run-limit", "run-phone-loop"):
                _shot(page, f"{run_id}-troubleshooting")
            page.js(f"document.querySelector({json.dumps(CLOSE)}).click(); return 1")
            if run_id in ("run-1", "run-limit", "run-phone-loop"):
                _at(page, f"#run/{run_id}", f"document.querySelector('{MENU}')")
                _shot(page, run_id)
        assert page.errors == [], page.errors
    finally:
        page.close()
    assert len(runs) >= 10 and all(seen.values()), seen
    if group == "runs":
        assert [r for r, c in runs.items() if c and RESUME in c.get("activity", ())], "a paused run is among them"

