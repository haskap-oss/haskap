# tests/journeys/test_report_specialists.py
# Purpose: Runs Test in a browser with its appearance option as a report, and checks the
#   appearance check's report, records and run page.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Real sandboxed runs with scripted agents on the walkthrough's counter page
# (the application with a build), started through the server calls the setup
# page makes (scripts/demo_walkthrough.py), once for the module. Test in a browser
# with Also check appearance at each screen size (["browser-validation",
# "browser-screenshots"], an investigation): Haskap starts the application from the
# project's own declaration, browser acceptance checks it, and Haskap takes
# screenshots at the plan's screen sizes; the scripted inspector reports on what it
# was shown (advisory). The same run before the counter page declared how it starts:
# nothing is started, the inspection says it could not look, and "Application
# started" reads failed, not "not reached".
# Each run ends with its report ready and passes its integrity validation; the
# planned phases are the phases that ran; the Graph, Activity and Review agree.

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sys
from pathlib import Path

import pytest

from harness.runtime import confine, sandbox
from tests.support.shots import shots_folder

ROOT = Path(__file__).resolve().parents[2]
CAN, WHY = sandbox.available()
pytestmark = [pytest.mark.slow, pytest.mark.browser,
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]
LOOK = ["browser-validation", "browser-screenshots"]
SIZES = [[1280, 800], [390, 844]]
# Prepares the vendored dependency, builds dist/ and serves it on $PORT
# (tests/support/webapp_fixture.py), all offline.
PROCFILE = ("web: python -m pip install -q --no-index --find-links vendor/wheels --target .deps"
            " -r requirements.txt && python build.py && exec python serve.py\n")
# Each run's specialist: its plan step, role and agent (the Graph's node).
SPECIALIST = {"visual": ("inspection", "visual_inspector", "visual-inspector"),
              "no_launch": ("inspection", "visual_inspector", "visual-inspector")}
XDG = ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME")
# Opt in: keep each run's directory here, and the run page's screenshots.
KEEP = Path(os.environ.get("HASKAP_REPORT_SPECIALISTS_KEEP") or "")
SHOTS = shots_folder("report-specialists")


# Module-scoped fixture: one walkthrough UI on the application with a build, as the demo
# starts it, and the three runs made one after another (they share the repository's
# working copy); the launch declaration is pushed between the first run and the others.
# Returns: The UI dict with "runs" (run ids by name) and "env" (the XDG and TMPDIR
#   values tests sign in under).
# Side effects: With HASKAP_REPORT_SPECIALISTS_KEEP set, copies each run directory
#   there; stops runs, the server and its children afterwards.
@pytest.fixture(scope="module")
def world(tmp_path_factory):
    from tests.execution.test_webapp_build import _own_tmp
    from tests.planning.test_specialists import _need_browser

    _need_browser()
    from harness.github import auth
    from harness.github import client as gh_client
    from tests.support import standin

    sys.path.insert(0, str(ROOT / "scripts"))
    import demo_walkthrough as demo

    tmp = tmp_path_factory.mktemp("report-specialists")
    with pytest.MonkeyPatch.context() as mp:
        for name in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "ANTHROPIC_API_KEY",
                     "OPENAI_API_KEY", "OPENHANDS_SUPPRESS_BANNER", "HASKAP_JOURNEY_BARE",
                     "HASKAP_JOURNEY_HOLD", "HASKAP_JOURNEY_DELEGATE", "HASKAP_JOURNEY_BLOCK",
                     "HASKAP_JOURNEY_SPEC_HOLD", "HASKAP_JOURNEY_SPEC_FAIL",
                     "HASKAP_JOURNEY_AUTH_FAIL", "HASKAP_JOURNEY_PUBLISH_FAIL",
                     "HASKAP_DEMO_CAREFUL", "HASKAP_DEMO_LARGE", "HASKAP_SCRIPTED_TOKENS"):
            mp.setenv(name, os.environ.get(name, ""))
        mp.setattr(gh_client, "urllib_transport", gh_client.urllib_transport)
        own = _own_tmp(mp)
        next(own)
        switches = standin.switches_dir("report-specialists", tmp.name)
        ui = standin.start_ui(tmp, switches, scenario="walkthrough", webapp="build")
        ui["switches"] = switches
        try:
            auth.save_token(standin.TOKEN)
            state = ui["state"]
            assert state.github_select(standin.FULL)["ok"]

            # Prepares a conversation for objective and runs stack with edit to the end.
            # Returns: The run id.
            def one(objective, rid, stack, edit):
                conv = demo._ready_conversation(state, objective, rid)
                run_id = demo._run(state, conv, rid, stack=stack, edit=edit)
                state.started[run_id].process.wait(timeout=300)
                return run_id

            # Sets the plan's viewports to SIZES.
            def sizes(p):
                p.update(viewports=[list(v) for v in SIZES])

            ui["runs"] = {"no_launch": one("Review how the counter page looks at each size",
                                           "req-specialists-nolaunch", LOOK, sizes)}
            # The counter page as its owner keeps it from here on: the project
            # declares how it starts (a Procfile web process), which an
            # investigation needs, since no builder states a launch for the
            # revision it looks at.
            seed = tmp / "seed"
            (seed / "Procfile").write_text(PROCFILE)
            standin.git(seed, "add", "Procfile")
            standin.git(seed, "commit", "-qm", "declare how the counter page starts")
            standin.git(seed, "push", "-q", "origin", "main")
            ui["runs"]["visual"] = one("Review how the counter page looks at each size",
                                       "req-specialists-visual", LOOK, sizes)
            if KEEP.name:
                for name, run_id in ui["runs"].items():
                    shutil.copytree(state.runs_root / run_id, KEEP / f"{name}-{run_id}",
                                    dirs_exist_ok=True)
            # What each test signs a page in with (the owner is enrolled in
            # this configuration directory) and starts its browsers under.
            ui["env"] = {k: os.environ[k] for k in (*XDG, "TMPDIR")}
            yield ui
        finally:
            standin.stop_runs(ui)
            ui["httpd"].shutdown()
            ui["httpd"].server_close()
            for child in list(ui["state"].started.values()):
                try:
                    child.process.wait(timeout=30)
                except Exception:  # noqa: BLE001 - a child that will not end is killed
                    child.process.kill()
            shutil.rmtree(switches, ignore_errors=True)
            next(own, None)


# Function-scoped fixture: the module's world with this test's environment pointed at
# it.
@pytest.fixture
def runs(world, monkeypatch):
    for k, v in world["env"].items():
        monkeypatch.setenv(k, v)
    return world


# Returns: (the run directory of run name, its audit rows).
def _records(runs, name) -> tuple[Path, list[dict]]:
    d = runs["state"].runs_root / runs["runs"][name]
    return d, [json.loads(x) for x in (d / "audit.jsonl").read_text().splitlines() if x.strip()]


# Returns: The records whose event is name.
def _events(recs, name):
    return [r for r in recs if r.get("event") == name]


# Asserts what each of these runs does: an investigation's ending, one advisory
# appearance result (beside browser acceptance's), the report the page reads holding
# it, and integrity passed.
# Returns: (run directory, audit rows, the specialist_checked record).
def _ended_with_its_report(runs, name) -> tuple[Path, list[dict], dict]:
    from harness.ui import reader

    d, recs = _records(runs, name)
    stage, role, _ = SPECIALIST[name]
    [outcome] = _events(recs, "ticket_outcome")
    assert outcome["status"] == "awaiting_review" and outcome["rounds_used"] == 0, outcome
    assert _events(recs, "run_end"), "the run did not end"
    [checked] = [e for e in _events(recs, "specialist_checked") if e["role"] == role]
    assert (checked["role"], checked["stage"], checked["round"], checked["candidate_id"]) == (
        role, stage, 0, None), checked
    assert not checked["blocking"] and checked["authority"] == "advisory", checked
    [written] = _events(recs, "investigation_report")
    assert written["stages"] == ["acceptance", stage], written
    assert (d / written["path"]).read_text(encoding="utf-8") == reader.live_view(d)["report"]["text"]
    # Its post-run integrity validation, recorded and as the page reads it.
    assert [e["state"] for e in _events(recs, "postrun_result")] == ["passed"], \
        _events(recs, "postrun_result")
    assert reader.integrity_of(d)["state"] == "passed", reader.integrity_of(d)
    return d, recs, checked


# Asserts that every service of the specialist's browser session launch answered 200.
# Returns: The launch record.
def _ready_session(d: Path, checked: dict) -> dict:
    launched = json.loads((d / checked["artifacts"] / "launch.json").read_text())
    assert launched["services"] and all(s["ready"].get("status") == 200
                                        for s in launched["services"]), launched
    return launched


# Asserts that the approved plan's steps are the steps the audit shows ran, in order,
# that none was skipped, and that the execution model has no incomplete step.
# Returns: The execution model's state per step.
def _phases_are_the_plan(d: Path, recs: list[dict]) -> dict:
    from harness.ui import execution

    plan = json.loads((d / "workflow.json").read_text())["stack"]["plan"]["steps"]
    planned = [s["id"] for s in plan]
    ran = []
    for e in recs:
        step = {"ticket_validated": "ticket", "investigation_report": "report"}.get(e["event"], "")
        if e["event"] == "app_launch" and not e.get("candidate_id"):
            step = "app"
        elif e["event"] in ("role_started", "specialist_checked"):
            step = e["stage"]
        elif e["event"] == "ticket_outcome" and e["status"] == "awaiting_review":
            step = "read"
        if step and step not in ran:
            ran.append(step)
    assert ran == planned, (ran, planned)
    skipped = {e["stage"] for e in _events(recs, "stage_skipped")}
    assert not skipped & set(planned), (skipped, planned)
    model = execution.model(d)
    states = {st["step"]: st["state"] for st in model["stages"].values()}
    assert set(states) == set(planned), states
    assert not model["incomplete"], model["incomplete"]
    return states


# Asserts that the Graph, Activity and Review (the report and its card) give the same
# specialist, outcome, summary and findings, and that the Graph's application step has
# state app.
def _views_agree(d: Path, checked: dict, name: str, app: str) -> None:
    from harness.ui import reader, run_graph

    _, role, agent = SPECIALIST[name]
    g = run_graph.build(d)
    nodes = {n["id"]: n for n in g["nodes"]}
    lv = reader.live_view(d)
    [card] = [c for c in lv["specialists"] if c["role"] == role]
    [entry] = [e for e in lv["timeline"] if e.get("role") == role]
    said = entry["result"]["specialist"]
    node = nodes[f"agent:{agent}"]
    assert card["role"] == role and card["outcome"] == said["outcome"] == checked["outcome"], (
        card, said)
    assert card["summary"] == said["summary"] == checked["summary"]
    assert node["state"] == card["state"] == said["state"], (node["state"], card, said)
    assert node["result"].startswith(card["word"]) and card["word"] == said["word"], (
        node["result"], card["word"], said["word"])
    assert nodes["step:app"]["state"] == app, nodes["step:app"]
    assert nodes["step:report"]["state"] == "completed" and nodes["step:read"]["state"] == "waiting"
    assert lv["outcome"]["status"] == "awaiting_review" and lv["integrity"]["state"] == "passed"
    # The report the Review shows holds each finding the specialist recorded.
    for f in checked["findings"]:
        assert f["finding"] in lv["report"]["text"], (f, lv["report"]["text"])
    assert [f["finding"] for f in card["findings"]] == [f["finding"] for f in checked["findings"]]


# The appearance check takes one screenshot per plan size, the inspector names their
# digests, a finding about an unseen screenshot is dropped from the report, and plan,
# phases and views agree.
def test_the_appearance_check_inspects_the_plan_s_screen_sizes(runs):
    d, recs, checked = _ended_with_its_report(runs, "visual")
    [app] = _events(recs, "app_launch")
    assert (app["round"], app["candidate_id"], app["status"], app["resolved_from"]) == (
        0, None, "resolved", "project"), app
    _ready_session(d, checked)
    # Haskap took one screenshot at each of the plan's sizes, and those very
    # pictures reached the inspector (it says their digests back).
    taken = checked["screenshots"]
    assert [s["viewport"] for s in taken] == SIZES, taken
    for s in taken:
        sent = (d / s["path"]).read_bytes()
        assert sent[:8] == b"\x89PNG\r\n\x1a\n"
        assert hashlib.sha256(sent).hexdigest() in checked["summary"], (s, checked["summary"])
    assert checked["outcome"] == "reported" and checked["findings"], checked
    # A finding about a screenshot it was never shown is dropped, and kept
    # out of the report.
    assert {f["screenshot"] for f in checked["findings"]} <= {s["id"] for s in taken}
    report = (d / "report.md").read_text()
    assert checked["dropped"] and all(f["finding"] not in report for f in checked["dropped"])
    states = _phases_are_the_plan(d, recs)
    assert {k: v for k, v in states.items() if k != "acceptance"} == {
        "ticket": "completed", "app": "completed", "inspection": "completed",
        "report": "completed", "read": "waiting"}, states
    _views_agree(d, checked, "visual", app="completed")


# Without a declared launch nothing is started or inspected, the result is incomplete,
# the application step reads failed, the inspector not reached for its result's reason,
# and Activity says no stop.
def test_without_a_declared_launch_nothing_is_inspected_and_the_start_reads_failed(runs):
    from harness.ui import execution, reader, run_graph

    d, recs, checked = _ended_with_its_report(runs, "no_launch")
    [app] = _events(recs, "app_launch")
    assert app["status"] == "missing" and app["problems"], app
    # No session started it, no picture was taken, and the inspector was not
    # asked: the result says it could not look.
    assert checked["outcome"] == "incomplete" and not checked["screenshots"], checked
    assert not [e for e in _events(recs, "role_started") if e.get("role") == "visual_inspector"]
    assert not (d / checked["artifacts"] / "launch.json").exists() if checked["artifacts"] else True
    states = _phases_are_the_plan_but_the_inspection(d, recs)
    # The step reads as the inspection's own result, not as a stop.
    want, _ = execution.specialist_state(checked["outcome"], checked["blocking"],
                                         checked["authority"])
    assert want != "completed"
    assert {k: v for k, v in states.items() if k != "acceptance"} == {
        "ticket": "completed", "app": "failed", "inspection": want, "report": "completed",
        "read": "waiting"}, states
    # Graph: the application's start failed; the inspector was not reached,
    # for the reason its result gives. Review: that result, in its report.
    # Activity: no line says the run stopped before it.
    g = {n["id"]: n for n in run_graph.build(d)["nodes"]}
    assert g["step:app"]["state"] == "failed", g["step:app"]
    node = g["agent:visual-inspector"]
    assert node["state"] == "not_reached" and node["detail"].startswith(checked["summary"][:60]), node
    lv = reader.live_view(d)
    [card] = [c for c in lv["specialists"] if c["role"] == "visual_inspector"]
    assert (card["outcome"], card["state"]) == ("incomplete", want), card
    assert checked["summary"][:60] in lv["report"]["text"]
    assert not [e for e in lv["timeline"] if e.get("event") == "not_reached"], lv["timeline"][-2:]
    assert lv["outcome"]["status"] == "awaiting_review" and lv["integrity"]["state"] == "passed"


# Asserts that the no-launch run's plan has the five expected steps and the execution
# model has no incomplete step.
# Returns: The execution model's state per step.
def _phases_are_the_plan_but_the_inspection(d: Path, recs: list[dict]) -> dict:
    from harness.ui import execution

    plan = [s["id"] for s in json.loads((d / "workflow.json").read_text())["stack"]["plan"]["steps"]]
    assert plan == ["ticket", "app", "acceptance", "inspection", "report", "read"], plan
    model = execution.model(d)
    assert not model["incomplete"], model["incomplete"]
    return {st["step"]: st["state"] for st in model["stages"].values()}


# In Chrome at desktop and phone sizes, the Graph draws the application started and the
# specialist completed, Review shows every finding with a completed card, and Activity
# names the result. HASKAP_TEST_SHOTS keeps screenshots.
def test_the_run_page_shows_the_same_specialist_and_outcome_in_each_tab(runs, tmp_path):
    import time

    from tests.support import signin
    from tests.support.browser import CHROME, Page

    if CHROME is None:
        pytest.skip("no headless Chrome here")
    for name in ("visual",):
        _, recs = _records(runs, name)
        [checked] = [e for e in _events(recs, "specialist_checked")
                     if e["role"] == SPECIALIST[name][1]]
        rid, agent = runs["runs"][name], SPECIALIST[name][2]
        label = "browser-screenshots"
        for size, (wd, ht) in {"desktop": (1440, 960), "phone": (390, 844)}.items():
            page = Page(tmp_path / f"chrome-{name}-{size}", width=wd, height=ht)
            try:
                signin.open_signed_in(page, runs, f"/#run/{rid}/graph")
                page.js("await until(() => document.querySelector('#panel-graph .g-node[data-node]'), 30000);"
                        " await document.fonts.ready; await new Promise(r => setTimeout(r, 600)); return 1",
                        timeout=60)
                states = page.js("""return Object.fromEntries([...document.querySelectorAll('#panel-graph .g-node[data-node]')]
                    .map(e => [e.dataset.node, e.dataset.state]))""")
                assert states.get(f"agent:{agent}") == "completed", states
                assert states.get("step:app") == "completed", states
                if SHOTS.name:
                    SHOTS.mkdir(parents=True, exist_ok=True)
                    page.shot(SHOTS / f"{label}-graph-{size}-standin.png")
                page.js(f"location.hash = '#run/{rid}/review'; return 1")
                text = page.js("""await until(() => document.querySelector('#panel-review section.report .spec-card'), 30000);
                    await new Promise(r => setTimeout(r, 400));
                    return document.querySelector('#panel-review section.report').innerText""", timeout=60)
                for f in checked["findings"]:
                    assert f["finding"] in text, (f, text)
                card = page.js("return document.querySelector('#panel-review .spec-card[data-stage=inspection] .spec-head').dataset.state")
                assert card == "completed", card
                if SHOTS.name:
                    page.shot(SHOTS / f"{label}-review-{size}-standin.png")
                page.js(f"location.hash = '#run/{rid}/activity'; return 1")
                page.js(f"""await until(() => document.querySelector('#panel-activity') &&
                    document.querySelector('#panel-activity').innerText.includes({json.dumps(checked['summary'][:60])}), 30000);
                    return 1""", timeout=60)
                if SHOTS.name:
                    time.sleep(0.4)
                    page.shot(SHOTS / f"{label}-activity-{size}-standin.png")
                assert not page.errors, page.errors
            finally:
                page.quit()


# ------------------------------------------------------------- the investigations as shown
# Activity has the application's start, as the Graph does; the Graph's row is
# named by what ran; on a phone the Graph opens fitted and the Review tab never
# breaks a digest mid-word. ``HASKAP_TEST_SHOTS`` names a directory for the
# screenshots (-standin).

DISPLAY_SHOTS = shots_folder("report-specialists")
DISPLAY_SIZES = {"desktop": (1440, 960), "phone": (390, 844)}
HEX = re.compile(r"[0-9a-f]{32,}")


# Returns: The rows of run_dir/audit.jsonl.
def _audit(run_dir: Path) -> list[dict]:
    return [json.loads(x) for x in (run_dir / "audit.jsonl").read_text().splitlines() if x.strip()]


# For each run, Activity's application-start check has the launch's outcome, state and
# revision, the Graph's application step agrees, and the Graph row is named by what ran.
def test_an_investigation_s_activity_has_its_application_start_as_the_graph_does(runs):
    from harness.ui import reader, run_graph

    for name, outcome, state, row in (("visual", "ready", "done", "Acceptance and inspection"),
                                      ("no_launch", "missing", "failed",
                                       "Acceptance and inspection")):
        rd = Path(runs["state"].runs_root) / runs["runs"][name]
        launch = next(e for e in _audit(rd) if e["event"] == "app_launch")
        lv = reader.live_view(rd)
        [start] = [t for t in lv["timeline"] if t["kind"] == "check" and t["check"] == "app_launch"]
        assert (start["outcome"], start["state"], start["base"]) == (outcome, state, True), start
        assert start["revision"] == launch["revision"][:12]
        g = run_graph.build(rd)
        app = next(n for n in g["nodes"] if n["id"] == "step:app")
        assert app["state"] == {"done": "completed"}.get(state, state), app
        labels = [r["label"] for r in g["rows"]]
        assert row in labels, labels


# At each size the visual run's Graph opens fitted and readable, the Review report shows
# digests as whole abbreviations (the revision among them, no bare hex), and Activity
# names the application start.
@pytest.mark.parametrize("size", list(DISPLAY_SIZES))
def test_an_investigation_page_opens_fitted_and_keeps_digests_whole(runs, tmp_path, size):
    from tests.support import signin
    from tests.support.browser import Page

    rid = runs["runs"]["visual"]
    rd = Path(runs["state"].runs_root) / rid
    revision = next(e for e in _audit(rd) if e["event"] == "app_launch")["revision"]
    page = Page(tmp_path / "chrome", width=DISPLAY_SIZES[size][0], height=DISPLAY_SIZES[size][1])
    try:
        signin.open_signed_in(page, runs, f"/#run/{rid}/graph")
        st = page.js(f"""await until(() => document.querySelector('#panel-graph .g-node[data-node]'), 30000);
            await document.fonts.ready; await new Promise(r => setTimeout(r, 800));
            const s = HaskapGraph.state({json.dumps(rid)});
            return {{k: s.t.k, fit: s.limits.kFit, bounds: s.bounds, more: document.querySelector('#panel-graph [data-more]')
              ? document.querySelector('#panel-graph [data-more]').dataset.more : ''}}""", timeout=60)
        # Fitted on open: the whole graph in view, readable, nothing past an edge (a report of
        # browser acceptance and the appearance check side by side fits a phone at 0.64).
        assert abs(st["k"] - min(st["fit"], 1.25)) < 1e-3 and st["k"] >= 0.6 and not st["more"], st
        if DISPLAY_SHOTS.name:
            DISPLAY_SHOTS.mkdir(parents=True, exist_ok=True)
            page.shot(DISPLAY_SHOTS / f"investigation-graph-{size}-standin.png")
        # A report is what there is to review (the Review tab).
        page.js(f"location.hash = '#run/{rid}/review'; return 1")
        got = page.js("""await until(() => document.querySelector('#panel-review section.report .spec-card'), 30000);
            const sec = document.querySelector('#panel-review section.report');
            return {text: sec.innerText, digests: [...sec.querySelectorAll('abbr.digest')].map(a => a.title)}""",
                      timeout=60)
        assert not HEX.search(got["text"]), got["text"]
        assert revision in got["digests"], got["digests"]
        if DISPLAY_SHOTS.name:
            page.shot(DISPLAY_SHOTS / f"investigation-review-{size}-standin.png")
        page.js(f"location.hash = '#run/{rid}/activity'; return 1")
        page.js("""await until(() => document.querySelector('#panel-activity')
            && document.querySelector('#panel-activity').innerText.includes('Application started and ready'), 30000);
            return 1""", timeout=60)
        if DISPLAY_SHOTS.name:
            page.shot(DISPLAY_SHOTS / f"investigation-activity-{size}-standin.png")
        assert not page.errors, page.errors
    finally:
        page.quit()
