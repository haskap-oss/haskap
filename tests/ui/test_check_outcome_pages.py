# tests/ui/test_check_outcome_pages.py
# Purpose: Checks five run-page behaviours: check outcomes, the test engineer's
#   send-back, grouped acceptance tests, wide graphs and paused runs.
# Used by: pytest (scripts/run_tests.py collects it).
#
# SIMULATED records (tests/support/fix_world.py, in the shape of a live journey run)
# served by the real UI server in Chrome, signed in as the owner.
# 1. A finished check shows its outcome: browser acceptance that finished and whose
# recorded result failed and blocks is "Failed" (its glyph and word) in Activity, Review
# and the graph alike; the one that passed is completed. The application-start checks
# are said as what they are, never "Evidence re-run"; a check outcome that is not a pass
# is never a green check.
# 2. The test engineer's second call is explained: why its tests were sent back, by
# criterion, is an Activity entry and in the test-design node's details (and on the
# earlier attempt's retry edge).
# 3. Review groups the 146 parametrised acceptance test ids: per test function with
# counts by outcome, what did not pass always in view, every id behind one expansion.
# 4. A graph wider than the view opens readable, its height in view, and says there is
# more to the right (a "More" button that pans); one that fits opens fitted with nothing
# to say; desktop and phone. A proposal's graph in Designer's card opens readable on the
# workflow's own steps.
# 5. A paused run reads paused in the run list and in its header, with the same words
# and the paused glyph, for every paused status.
# HASKAP_TEST_SHOTS names a directory for screenshots (stand-in records).

from __future__ import annotations

import json
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest

from tests.support import fix_world as fw
from tests.support import signin
from tests.support.browser import CHROME, Page
from tests.support.shots import shots_folder

SHOTS = shots_folder("check-outcome-pages")
RUN = "run-fix-journey"
PAUSED = {"escalated_request_bound": "run-fix-paused-bound", "paused_limit": "run-fix-paused-limit",
          "paused_budget": "run-fix-paused-budget"}
browser = [pytest.mark.browser, pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]


# ------------------------------------------------------------------ records

# The simulated journey run RUN under tmp_path/runs.
# Returns: its run folder.
@pytest.fixture
def journey(tmp_path):
    return fw.journey_run(tmp_path / "runs", RUN)


# Round 1's browser acceptance, finished with a failing blocking result, is failed in
# the execution model, Activity, the specialists list and the graph; round 2's pass is
# completed.
def test_a_finished_specialist_is_its_recorded_outcome_in_every_account(journey):
    from harness.ui import execution, reader, run_graph

    ex = execution.model(journey)
    ba = {x["round"]: x for x in ex["executions"] if x["role"] == "browser_acceptance"}
    assert (ba[1]["completion"], ba[1]["state"], ba[1]["outcome"]) == ("finished", "failed", "failed")
    assert ba[1]["specialist"]["blocking"] and ba[1]["specialist"]["word"] == "Failed"
    assert (ba[2]["state"], ba[2]["outcome"]) == ("completed", "passed")
    # The acceptance step of round 1 is failed, not completed.
    assert ex["stages"]["1:acceptance"]["state"] == "failed"
    lv = reader.live_view(journey)
    rows = {(o["round"], o.get("role") or o.get("check")): o for o in lv["timeline"] if o["kind"] != "event"}
    assert rows[(1, "browser_acceptance")]["state"] == "failed"
    assert rows[(1, "browser_acceptance")]["result"]["specialist"]["outcome"] == "failed"
    assert rows[(2, "browser_acceptance")]["state"] == "done"
    assert {(x["round"], x["state"], x["word"]) for x in lv["specialists"]} == {
        (1, "failed", "Failed"), (2, "completed", "Passed")}
    g = run_graph.build(journey)
    node = next(n for n in g["nodes"] if n.get("role") == "browser_acceptance" and n["kind"] == "agent")
    assert node["rounds_view"]["1"]["state"] == "failed" and node["rounds_view"]["2"]["state"] == "completed"
    assert node["rounds_view"]["1"]["result"].startswith("Failed: 1 of 14 assertions failed")


# execution.check_state gives each check outcome its state; only a passing outcome is
# completed.
@pytest.mark.parametrize(("check", "outcome", "state"), [
    ("tests", "collected_nothing", "failed"), ("app_launch", "environment", "warning"),
    ("app_launch", "failed", "failed"), ("app_launch", "ready", "completed"),
    ("efficacy", "unverified", "failed"), ("efficacy", "new_code", "completed"),
    ("evidence_rerun", "reproduced", "completed"), ("acceptance_tests", "error", "interrupted")])
def test_a_finished_check_is_never_a_pass_unless_its_outcome_is(check, outcome, state):
    from harness.ui import execution

    assert execution.check_state(check, outcome) == state


# execution.specialist_state maps each specialist outcome, blocking flag and authority
# to one state.
@pytest.mark.parametrize(("outcome", "blocking", "authority", "state"), [
    ("passed", False, "blocking", "completed"), ("reported", False, "advisory", "completed"),
    ("failed", True, "blocking", "failed"), ("failed", False, "advisory", "warning"),
    ("incomplete", False, "blocking", "warning"), ("inconclusive", False, "blocking", "warning")])
def test_a_specialist_outcome_has_one_state(outcome, blocking, authority, state):
    from harness.ui import execution

    assert execution.specialist_state(outcome, blocking, authority)[0] == state


# The test engineer's send-back is an Activity entry between its two calls with the
# criterion and reason, and is on the graph's attempt node, its retry edge and the main
# test-design node.
def test_the_send_back_is_recorded_on_activity_and_the_test_design_node(journey):
    from harness.ui import reader, run_graph

    lv = reader.live_view(journey)
    te = [o for o in lv["timeline"] if o.get("role") == "test_engineer" and o["kind"] == "agent"]
    assert [o["result"] for o in te] == [{"sent_back": 1}, {"correction": True, "corrects": 1}]
    [sb] = [o for o in lv["timeline"] if o.get("event") == "sent_back"]
    assert te[0]["start"] < sb["start"] < te[1]["start"]
    assert [c["id"] for c in sb["criteria"]] == ["AC8"] and sb["criteria"][0]["status"] == "existence_only"
    assert sb["general"] and "can skip itself" in sb["general"][0]
    g = run_graph.build(journey)
    [att] = [n for n in g["nodes"] if n["kind"] == "attempt" and n.get("role") == "test_engineer"]
    assert att["sent_back"]["criteria"][0]["id"] == "AC8" and "AC8" in att["detail"]
    [edge] = [e for e in g["edges"] if e["kind"] == "retry" and e["from"] == att["id"]]
    assert edge["label"] == "sent back by Haskap's test rules"
    main = next(n for n in g["nodes"] if n["id"] == att["attached_to"])
    assert main["sent_back"]["criteria"][0]["id"] == "AC8"


# For every paused status, the live view's phase is paused with the same label the run
# list uses.
@pytest.mark.parametrize("status", sorted(PAUSED))
def test_a_paused_run_is_paused_in_the_list_and_the_header(tmp_path, status):
    from harness.ui import reader

    d = fw.paused_run(tmp_path / "runs", PAUSED[status], status)
    lv = reader.live_view(d)
    ph = lv["phase"]
    assert ph["paused"] is True and ph["state"] == "paused" and ph["label"].startswith("Paused")
    assert ph["label"] == reader.phase_of(status, running=False)["label"]


# ------------------------------------------------------------------ the page

# A UI server on a free port over the journey run and one run per paused status.
# Returns: yields the base URL, the runs root and a signed-in owner session; shuts the
# server down afterwards.
@pytest.fixture
def served(tmp_path):
    from harness.config import load_config
    from harness.ui import server

    data = tmp_path / "fix-ui"
    root = data / "runs"
    fw.journey_run(root, RUN)
    for status, rid in PAUSED.items():
        fw.paused_run(root, rid, status)
    repo = Path(__file__).resolve().parents[2]
    config = load_config(repo / "config/pipeline.yaml").model_copy(update={"runs_root": root})
    srv = server.serve(config=config, config_path=repo / "config/pipeline.yaml",
                       tickets_root=data / "tickets", port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        yield {"base": base, "root": root, "session": signin.owner_session(base)}
    finally:
        srv.shutdown()
        srv.server_close()


# Review: the final candidate's checklist, an earlier round's opened in
# place; ``window.__s`` is the checklist named, its checks' Details open.
SCOPE = """const id = %r;
  await until(() => document.querySelector('#panel-review [data-part=review-checklist]'), 20000);
  const e = document.getElementById(id);
  if (e && e.matches('[data-part=earlier-round]')) { document.querySelector('[data-part=earlier-rounds]').open = true; e.open = true;
    await until(() => e.querySelector('[data-part=review-checklist]'), 20000); }
  const s = e && e.matches('[data-part=earlier-round]') ? e.querySelector('[data-part=review-checklist]')
    : document.querySelector('#panel-review > [data-part=review-checklist]');
  s.querySelectorAll('[data-part=specialist-check] details.ck-more, [data-part=acceptance-check] details.ck-more').forEach(d => { d.open = true; });
  await new Promise(r => setTimeout(r, 300)); window.__s = s; return s.dataset.candidate;"""


# Opens a signed-in Chrome page at path and waits for the selector want, the fonts and a
# short settle.
# Returns: the Page.
def _open(served, tmp_path, path: str, want: str, size=(1440, 1000)) -> Page:
    page = Page(tmp_path / f"chrome-{time.monotonic_ns()}", width=size[0], height=size[1])
    signin.open_signed_in(page, served["base"], path, session=served["session"])
    page.js(f"await until(() => document.querySelector({want!r}), 20000);"
            " await document.fonts.ready; await new Promise(r => setTimeout(r, 400)); return 1")
    return page


# Takes a screenshot named name after a short pause when HASKAP_TEST_SHOTS is set; does
# nothing otherwise.
def _shot(page, name: str) -> None:
    if not SHOTS.name:
        return
    SHOTS.mkdir(parents=True, exist_ok=True)
    page.js("await new Promise(r => setTimeout(r, 300)); return 1")
    page.shot(SHOTS / name)


ROWS = """return [...document.querySelectorAll('li.tl')].map(li => ({round: li.dataset.round || '', st: li.dataset.st || '',
  text: [...(li.querySelector('.tl-what') || li).childNodes].filter(n => !(n.classList && (n.classList.contains('tl-tag') || n.classList.contains('st-ic'))))
    .map(n => n.textContent).join('').trim(),
  tag: (li.querySelector('.tl-tag') || {}).textContent || '', icon: (li.querySelector('.tl-what > .st-ic') || {dataset: {}}).dataset.st || ''}))"""


# In Chrome, Activity, Review and the graph show round 1's browser acceptance as Failed
# with the failed glyph, the application starts as such, and the send-back by criterion
# in Activity and the graph's details.
@pytest.mark.parametrize("_", [pytest.param(0, marks=browser)])
def test_activity_review_and_graph_agree_on_a_failed_finished_check(served, tmp_path, _):
    page = _open(served, tmp_path, f"/#run/{RUN}/activity", "li.tl")
    try:
        rows = page.js(ROWS)
        _shot(page, "activity-journey-STAND-IN.png")
        # The send-back entry, opened: why, by criterion.
        page.js("[...document.querySelectorAll('[data-part=activity-step]')].find(b => /sent the test engineer/.test(b.textContent)).click();"
                " await until(() => document.querySelector('[data-part=sent-back]')); return 1")
        sent = page.js("return [...document.querySelectorAll('[data-part=sent-back] li')].map(l => l.textContent)")
        _shot(page, "activity-sent-back-STAND-IN.png")
        page.js("[...document.querySelectorAll('button.primary')].find(b => b.textContent === 'Close' && b.offsetParent).click(); return 1")
        page.js(f"location.hash = '#run/{RUN}/review'; return 1")
        assert page.js(SCOPE % "cand-r1-candidate-a") == "r1:candidate-a"
        review1 = page.js("""const h = window.__s.querySelector('.spec-card[data-stage=acceptance] .spec-head');
            const s = h.querySelector('.status'); const cs = getComputedStyle(s, '::before');
            return {state: h.dataset.state, cls: s.className, word: s.textContent, mask: cs.maskImage || cs.webkitMaskImage}""")
        _shot(page, "review-round1-STAND-IN.png")
        page.js(f"location.hash = '#run/{RUN}/graph'; await until(() => document.querySelector('#panel-graph .g-node[data-node]'), 20000);"
                " document.querySelector('[data-part=graph-rounds] button[data-round=\"1\"]').click();"
                " await new Promise(r => setTimeout(r, 400)); return 1")
        g1 = page.js("""const n = [...document.querySelectorAll('#panel-graph .g-node[data-node]')].find(g => /Browser acceptance/.test(g.textContent));
            return {state: n.dataset.state, word: (n.querySelector('.g-word') || {}).textContent || ''}""")
        att = page.js("return document.querySelector('#panel-graph .g-node[data-node^=\"attempt:\"]').id")
        page.click("#" + att)
        page.js("await until(() => document.querySelector('[data-part=graph-sent-back]')); return 1")
        detail = page.js("""return {items: [...document.querySelectorAll('[data-part=graph-sent-back] li')].map(l => l.textContent),
            note: (document.querySelector('[data-part=graph-detail-note]') || {}).textContent || ''}""")
        _shot(page, "graph-round1-sent-back-STAND-IN.png")
        assert page.errors == [], page.errors
    finally:
        page.close()
    ba = [r for r in rows if r["text"].startswith("Browser acceptance")]
    r1 = next(r for r in ba if r["round"] == "1")
    r2 = next(r for r in ba if r["round"] == "2")
    # Round 1: finished, and FAILED by its recorded result: the failed glyph and word, never a check.
    assert r1["st"] == "failed" and r1["icon"] == "failed" and r1["tag"] == "Failed", r1
    assert "failed on" in r1["text"] and "1 of 14 assertions failed" in r1["text"] and "blocks" in r1["text"]
    assert r2["st"] == "completed" and "passed" in r2["text"], r2
    # The application starts are said as such; no row claims an evidence re-run.
    assert not any("Evidence re-run" in r["text"] for r in rows), [r["text"] for r in rows]
    assert sum(r["text"].startswith("Application started and ready") for r in rows) == 2
    # Item 2: the test engineer's calls and why the second happened.
    te = [r["text"] for r in rows if r["text"].startswith("Test engineer")]
    assert te == ["Test engineer wrote acceptance tests; Haskap sent them back: 1 criterion not tested by behaviour",
                  "Test engineer corrected its tests after Haskap sent them back"], te
    sb = next(r for r in rows if "sent the test engineer" in r["text"])
    assert "AC8 only checked that files or names exist" in sb["text"]
    assert any(s.startswith("AC8: its tests (test_requirements_mention_flask)") for s in sent), sent
    assert any("can skip itself" in s for s in sent)
    # Review: the same state and word, with the failed mark.
    assert review1["state"] == "failed" and "st-failed" in review1["cls"].split() and review1["word"] == "Failed"
    assert "data:image/svg+xml" in review1["mask"]
    # Graph, round 1: the same.
    assert g1["state"] == "failed", g1
    assert any(i.startswith("AC8: ") for i in detail["items"]) and "sent its tests back" in detail["note"], detail


# Review groups 146 parametrised tests by function with counts, keeps the failing test
# (its kind, cause, excerpt and output link) in view, and lists every id behind one
# expansion; round 2's record without failures still reads.
@pytest.mark.parametrize("_", [pytest.param(0, marks=browser)])
def test_review_groups_the_parametrised_acceptance_tests(served, tmp_path, _):
    page = _open(served, tmp_path, f"/#run/{RUN}/review", "#panel-review [data-part=review-checklist]")
    try:
        assert page.js(SCOPE % "cand-r1-candidate-a") == "r1:candidate-a"
        before = page.js("""const vis = e => e.checkVisibility(), s = window.__s;
            const all = s.querySelector('[data-part=acceptance-all]');
            return {tally: s.querySelector('[data-part=acceptance-tally]').textContent,
              failing: [...s.querySelectorAll('[data-part=acceptance-failing] li')].filter(vis).map(l => l.firstChild.textContent),
              groups: [...s.querySelectorAll('[data-part=acceptance-groups] tr')].slice(1).map(r => [...r.cells].map(c => c.textContent)),
              shownIds: [...all.querySelectorAll('li')].filter(vis).length, total: all.querySelectorAll('li').length,
              open: all.open, height: document.querySelector('#panel-review, main').scrollHeight}""")
        page.js("window.__s.querySelector('[data-part=acceptance-tally]').scrollIntoView({block: 'start'}); return 1")
        why = page.js("""const li = window.__s.querySelector('[data-part=acceptance-failing] li');
            const d = li.querySelector('[data-part=acceptance-excerpt]');
            const closed = d && !d.querySelector('.pre').checkVisibility(); if (d) d.querySelector('summary').click();
            return {kind: li.dataset.kind, text: li.textContent, closed, shown: d ? d.querySelector('.pre').checkVisibility() : false,
              excerpt: d ? d.querySelector('.pre').textContent : '',
              log: [...window.__s.querySelectorAll('[data-part=acceptance-failing] button')].map(b => b.textContent)}""")
        _shot(page, "review-acceptance-grouped-STAND-IN.png")
        page.js("window.__s.querySelector('[data-part=acceptance-all] > summary').click(); await new Promise(r => setTimeout(r, 200)); return 1")
        after = page.js("""const vis = e => e.checkVisibility();
            return [...window.__s.querySelectorAll('[data-part=acceptance-all] li')].filter(vis).map(l => l.textContent)""")
        # Round 2 (the final candidate): a record with no failures kept (as an older one) still reads.
        assert page.js(SCOPE % "cand-r2-candidate-a") == "r2:candidate-a"
        r2 = page.js("return {failing: !!window.__s.querySelector('[data-part=acceptance-failing]'),"
                     " tally: window.__s.querySelector('[data-part=acceptance-tally]').textContent}")
        assert page.errors == [], page.errors
    finally:
        page.close()
    assert "146 tests in 29 test functions" in before["tally"] and "145 passed" in before["tally"] \
        and "1 failed" in before["tally"], before["tally"]
    # What did not pass is in view, by its full id; nothing else is listed inline.
    assert before["failing"] == [fw.FAILING + ": failed"]
    assert before["shownIds"] == 0 and before["total"] == 146 and not before["open"]
    groups = {g[0]: g for g in before["groups"]}
    # Each parametrised function on its own row, the failing one too; the 25
    # single tests that passed as one row (each is in the full list).
    assert len(groups) == 5, groups
    assert groups["25 other test functions, one case each"][1:] == ["25", "25 passed"]
    assert groups["test_convert_value_length_pairs"][1:] == ["64", "64 passed"]
    assert groups["test_convert_value_temperature_pairs"][1:] == ["36", "36 passed"]
    assert groups["test_page_options_have_values"][1:] == ["1", "1 failed"]
    assert before["groups"][0][0] == "test_page_options_have_values", "the failing function first"
    # Why the failing test failed: its kind and cause in view, its excerpt one step away,
    # the run's output linked.
    assert why["kind"] == "environment" and "Environment problem" in why["text"], why
    assert "Executable doesn't exist" in why["text"] and why["closed"] and why["shown"], why
    assert "chromium.launch()" in why["excerpt"] and why["log"] == ["The test run’s output"], why
    assert r2["failing"] is False and "146 passed" in r2["tally"], r2
    # Every id stays reachable, one expansion away.
    assert len(after) == 146 and fw.FAILING + ": failed" in after
    assert sorted(a.rsplit(": ", 1)[0] for a in after) == sorted(fw.acceptance_ids())


# ------------------------------------------------------------------ item 4

# Builds a synthetic preview plan graph with n_rows stages of per_row cards, the stages
# from loop_from on inside one rounds section ("Up to 2 rounds").
# Returns: the graph data.
def _wide(n_rows: int, per_row: int, *, loop_from: int = 2) -> dict:
    from tests.ui.test_graph_view import synthetic

    d = synthetic(n_rows, per_row, preview=True)
    inside = [r["id"] for r in d["rows"][loop_from:]]
    for r in d["rows"]:
        r["within"] = "loop" if r["id"] in inside else ""
    d["loops"] = [{"id": "loop", "label": "Up to 2 rounds", "rows": inside}] if inside else []
    return d


VIEW = """const st = document.querySelector('#fix-box [data-part=graph]'), svg = st.querySelector('svg');
  const r = svg.getBoundingClientRect();
  const nodes = [...st.querySelectorAll('.g-node[data-node]')].map(n => n.getBoundingClientRect());
  const right = Math.max(...nodes.map(n => n.right)), left = Math.min(...nodes.map(n => n.left));
  const bottom = Math.max(...nodes.map(n => n.bottom)), top = Math.min(...nodes.map(n => n.top));
  const more = st.querySelector('[data-part=graph-more-right]');
  return {zoom: +st.dataset.zoom, more: st.dataset.more || '', right: right - r.right, left: left - r.left,
    bottom: bottom - r.bottom, top: top - r.top, w: r.width,
    btn: more && !more.hidden ? (b => ({x: b.right - r.left, y: b.top - r.top, w: b.width, text: more.textContent}))(more.getBoundingClientRect()) : null,
    out: !!st.querySelector('#graph-zoom-out:not([disabled]), [id$=graph-zoom-out]:not([disabled])')}"""


# At desktop and phone sizes, a graph wider than the view opens at a readable zoom with
# its height in view and a "More" button at the right edge that pans to the end at the
# same zoom.
@pytest.mark.parametrize("size", [pytest.param((1440, 900), marks=browser, id="desktop"),
                                  pytest.param((390, 844), marks=browser, id="phone")])
def test_a_wide_graph_opens_readable_and_says_more_is_to_the_right(served, tmp_path, size):
    from tests.ui.test_graph_view import _blank

    page = _blank(served, tmp_path, size=size)
    try:
        page.js("""const box = document.createElement('div'); box.id = 'fix-box';
            box.style.cssText = 'position:fixed;inset:20px;background:var(--bg);z-index:50;display:flex;flex-direction:column';
            document.body.append(box); return 1""")
        page.js(f"HaskapGraph.mountGraph(document.getElementById('fix-box'), {json.dumps(_wide(9, 1))}, {{key: 'fix-wide', preview: true}});"
                " await until(() => document.querySelector('#fix-box .g-node[data-node]')); await new Promise(r => setTimeout(r, 500)); return 1")
        first = page.js(VIEW)
        _shot(page, f"graph-wide-initial-{'desktop' if size[0] > 600 else 'phone'}-STAND-IN.png")
        page.js("document.querySelector('#fix-box [data-part=graph-more-right]').click(); await new Promise(r => setTimeout(r, 300)); return 1")
        moved = page.js(VIEW)
        for _ in range(12):
            if "right" not in page.js(VIEW)["more"]:
                break
            page.js("document.querySelector('#fix-box [data-part=graph-more-right]').click(); await new Promise(r => setTimeout(r, 150)); return 1")
        end = page.js(VIEW)
        _shot(page, f"graph-wide-panned-{'desktop' if size[0] > 600 else 'phone'}-STAND-IN.png")
        assert page.errors == [], page.errors
    finally:
        page.close()
    # The graph's first-view rule: 0.92 on a desktop, or less where that cuts no
    # card at an edge, never below readable (9/11; page/graph.js clearEdges).
    readable = 9 / 11 if size[0] >= 640 else 0.78
    # Readable, and its height in view.
    assert first["zoom"] >= readable - 1e-3, first
    assert first["top"] >= -2 and first["bottom"] <= 2, first
    # More to the right: said, by a visible button at the right edge.
    assert first["right"] > 20 and first["more"].split() == ["right"], first
    assert first["btn"] and first["btn"]["x"] > first["w"] - 140 and first["btn"]["text"].startswith("More"), first
    # The button shows it, at the same size, and the end of the graph can be reached.
    assert moved["zoom"] == first["zoom"] and moved["right"] < first["right"] - 50 and "left" in moved["more"]
    assert "right" not in end["more"] and end["right"] <= 6 and end["zoom"] == first["zoom"], end


# A plan that starts with Haskap's own check (the task checked) before its first agent: a
# desktop opens at the beginning; a phone, where that check takes much of the view, opens
# readable on the first agent's step (the work), with the check one move to the left.
@pytest.mark.parametrize("size", [pytest.param((1440, 900), marks=browser, id="desktop"),
                                  pytest.param((390, 844), marks=browser, id="phone")])
def test_a_plan_opens_on_its_first_step_on_a_phone(served, tmp_path, size):
    from tests.ui.test_graph_view import _blank

    data = _wide(9, 1)
    data["nodes"][0].update(kind="check", label="Task checked")
    page = _blank(served, tmp_path, size=size)
    try:
        page.js("""const box = document.createElement('div'); box.id = 'fix-box';
            box.style.cssText = 'position:fixed;inset:20px;background:var(--bg);z-index:50;display:flex;flex-direction:column';
            document.body.append(box); return 1""")
        page.js(f"HaskapGraph.mountGraph(document.getElementById('fix-box'), {json.dumps(data)}, {{key: 'fix-first', preview: true}});"
                " await until(() => document.querySelector('#fix-box .g-node[data-node]')); await new Promise(r => setTimeout(r, 500)); return 1")
        first = page.js(VIEW)
        # Each card's place against the view: wholly in it or not.
        inside = page.js("""const st = document.querySelector('#fix-box [data-part=graph]'), r = st.querySelector('svg').getBoundingClientRect();
            return Object.fromEntries([...st.querySelectorAll('.g-node[data-node]')].map(n => { const b = n.getBoundingClientRect();
              return [n.dataset.node, b.left >= r.left - 1 && b.right <= r.right + 1]; }))""")
        _shot(page, f"graph-plan-first-step-{'desktop' if size[0] > 600 else 'phone'}-STAND-IN.png")
        assert page.errors == [], page.errors
    finally:
        page.close()
    check, work = data["nodes"][0]["id"], data["nodes"][1]["id"]
    readable = 9 / 11 if size[0] >= 640 else 0.78
    assert first["zoom"] >= readable - 1e-3 and inside[work], (first, inside)
    if size[0] >= 640:
        assert inside[check] and first["more"].split() == ["right"], (first, inside)
    else:
        assert not inside[check] and sorted(first["more"].split()) == ["left", "right"], (first, inside)


# A graph that fits opens with every card inside the view and no "More" button.
@pytest.mark.parametrize("_", [pytest.param(0, marks=browser)])
def test_a_graph_that_fits_opens_fitted_with_nothing_beyond_its_edges(served, tmp_path, _):
    from tests.ui.test_graph_view import _blank

    page = _blank(served, tmp_path, size=(1440, 900))
    try:
        page.js("""const box = document.createElement('div'); box.id = 'fix-box';
            box.style.cssText = 'position:fixed;inset:20px;background:var(--bg);z-index:50;display:flex;flex-direction:column';
            document.body.append(box); return 1""")
        page.js(f"HaskapGraph.mountGraph(document.getElementById('fix-box'), {json.dumps(_wide(2, 1))}, {{key: 'fix-small', preview: true}});"
                " await until(() => document.querySelector('#fix-box .g-node[data-node]')); await new Promise(r => setTimeout(r, 500)); return 1")
        got = page.js(VIEW)
        assert page.errors == [], page.errors
    finally:
        page.close()
    assert got["more"] == "" and got["btn"] is None, got
    assert got["right"] <= 0 and got["left"] >= 0 and got["bottom"] <= 0 and got["top"] >= 0, got


# Returns: the custom workflow record of a Designer proposal with the first n of four steps
#   (build, design review, security review, documentation), as the card draws it.
def _proposal_record(n: int) -> dict:
    from harness.workflow import designer

    took = [{"kind": "candidate", "from_step": "s1"}]
    steps = [{"type": "agent", "id": "s1", "agent": "builder", "label": "Build the change",
              "outputs": [{"kind": "candidate"}]},
             {"type": "agent", "id": "s2", "agent": "reviewer-architecture", "label": "Review the design",
              "do": "review", "of": "s1", "revisions": 2, "inputs": took},
             {"type": "agent", "id": "s3", "agent": "reviewer-security", "label": "Check security",
              "do": "review", "of": "s1", "revisions": 1, "inputs": took},
             {"type": "agent", "id": "s4", "agent": "documentation", "label": "Write the docs",
              "inputs": took}]
    return designer.to_record({"name": "Build and review", "steps": steps[:n]})


# Draws record in a proposal card as Designer's conversation does (myworkflows.js designerGraph).
CARD = """const wrap = document.createElement('div');
  wrap.style.cssText = 'position:fixed;inset:0;overflow:auto;background:var(--bg);z-index:50;padding:20px';
  const c = document.createElement('section'); c.className = 'dz-card'; c.id = 'fix-card'; c.style.cssText = 'max-width:772px;margin:0 auto';
  const host = document.createElement('div'); host.className = 'dz-graph'; const why = document.createElement('p');
  c.append(host, why); wrap.append(c); document.body.append(wrap);
  designerGraph(host, 'designer:fix', %s, why);
  await until(() => host.querySelector('.g-node[data-node]'), 20000); await new Promise(r => setTimeout(r, 600)); return 1"""
# The card graph's first view: {fit, zoom, more, h (the canvas height), inside (each card wholly in the
# canvas), name (the smallest name of the workflow's own steps as drawn, in px)}.
CARD_VIEW = """const host = document.querySelector('#fix-card .g-host'), r = host.querySelector('svg').getBoundingClientRect();
  const k = +host.dataset.zoom, steps = [...host.querySelectorAll('.g-node[data-node^="state:agent-steps:s"] .g-title')];
  return {fit: host.dataset.fit || '', zoom: k, more: host.dataset.more || '', h: r.height,
    name: Math.min(...steps.map(t => parseFloat(getComputedStyle(t).fontSize) * k)),
    inside: Object.fromEntries([...host.querySelectorAll('.g-node[data-node]')].map(n => { const b = n.getBoundingClientRect();
      return [n.dataset.node, b.left >= r.left - 1 && b.right <= r.right + 1 && b.top >= r.top - 1 && b.bottom <= r.bottom + 1]; }))}"""


# A proposal's graph in Designer's card opens on a desktop on the workflow's own steps: every step
# name at 11 px or more, every step whole in view when they fit at that size (else from the first,
# with more to the right), what it uses and produces around them a move away (Haskap's frame is
# not drawn in it), the card at most 70% of the window high. On a phone it opens readable on its
# first step.
@pytest.mark.parametrize(("size", "n"), [pytest.param((1440, 900), 2, marks=browser, id="desktop-2"),
                                         pytest.param((1440, 900), 4, marks=browser, id="desktop-4"),
                                         pytest.param((390, 844), 2, marks=browser, id="phone-2")])
def test_a_proposal_card_opens_readable_on_its_own_steps(served, tmp_path, size, n):
    from tests.ui.test_graph_view import _blank

    page = _blank(served, tmp_path, size=size)
    try:
        page.js(CARD % json.dumps(_proposal_record(n)))
        got = page.js(CARD_VIEW)
        _shot(page, f"graph-proposal-card-{n}-{'desktop' if size[0] > 600 else 'phone'}-STAND-IN.png")
        assert page.errors == [], page.errors
    finally:
        page.close()
    steps = [f"state:agent-steps:s{i}" for i in range(1, n + 1)]
    if size[0] < 640:
        assert got["zoom"] >= 0.99 and got["inside"][steps[0]] and "right" in got["more"].split(), got
        return
    assert got["fit"] == "work" and got["name"] >= 11 - 0.05 and got["h"] <= 0.7 * size[1], got
    # Its workflow view: Haskap's frame (your approval) is not in it; what it produces is.
    assert "step:approve" not in got["inside"] and "io:out:candidate" in got["inside"], got
    if n == 2:
        assert all(got["inside"][s] for s in steps), got
    else:
        # Every step whole, or from the first with more to the right.
        assert got["inside"][steps[0]] and (all(got["inside"][s] for s in steps)
                                            or "right" in got["more"].split()), got


# ------------------------------------------------------------------ item 5

# In Chrome, every paused run's run-list row and header show the paused glyph and the
# paused label, never an error dot or "Stopped".
@pytest.mark.parametrize("_", [pytest.param(0, marks=browser)])
def test_a_paused_run_reads_paused_in_the_sidebar_and_the_header(served, tmp_path, _):
    page = _open(served, tmp_path, "/", "[data-part=side-row]")
    out = {}
    try:
        page.js("await until(() => document.querySelectorAll('[data-part=side-row]').length >= 4, 20000); return 1")
        for status, rid in PAUSED.items():
            side = page.js(f"""const rows = [...document.querySelectorAll('a[data-part=side-row][href="#run/{rid}"]')];
                return rows.map(a => ({{dot: a.querySelector('.dot').className, text: a.textContent}}))""")
            page.js(f"location.hash = '#run/{rid}/activity'; await until(() => document.querySelector('[data-part=run-headline]'), 20000);"
                    " await new Promise(r => setTimeout(r, 400)); return 1")
            head = page.js("""const hl = document.querySelector('[data-part=run-headline]');
                return {st: hl.dataset.st, icon: (hl.querySelector('.st-ic') || {dataset: {}}).dataset.st || '', text: hl.textContent}""")
            out[status] = (side, head)
            if status == "escalated_request_bound":
                _shot(page, "paused-bound-header-sidebar-STAND-IN.png")
        assert page.errors == [], page.errors
    finally:
        page.close()
    from harness.ui import reader

    for status, (side, head) in out.items():
        label = reader.PAUSED_LABEL[status]
        assert side, status
        for row in side:
            assert "st-paused" in row["dot"].split() and "err" not in row["dot"].split(), (status, row)
            assert label in row["text"] and "Stopped" not in row["text"], (status, row)
        assert head["st"] == "paused" and head["icon"] == "paused", (status, head)
        assert head["text"].strip().startswith("Paused"), (status, head)


# A dependency check that did not approve, a coordinator that could not decide, an
# application that does not start and a suite that collected nothing are never shown as
# done, and each is placed in the round its record names.
def test_other_finished_rows_say_their_outcome_not_a_green_check(journey):
    from harness.record import events
    from harness.record.audit import AuditLog
    from harness.ui import execution, reader
    from tests.support import exec_world as xw

    log = AuditLog(journey.parent, journey.name)
    c = fw.gw.Clock(datetime(2026, 10, 12, 11, 30, 0, tzinfo=UTC))
    xw._role(log, c, 0, 5, stage="dependency_check", role="dependency_check", model=fw.gw.SOL)
    log.record(events.DependencyCheck(ticket_id="T-1", round=2, branch="b2", changes=["flask"],
                                      approved=False, ts=c(6)))
    xw._role(log, c, 10, 20, stage="synthesize", role="synthesizer", rnd=3, model=fw.gw.KIMI_CODE)
    log.record(events.Synthesis(ticket_id="T-1", round=3, action="cannot_decide", branches=[],
                                rationale="simulated", ts=c(21)))
    for check, outcome in (("app_launch", "environment"), ("tests", "collected_nothing")):
        log.record(events.CheckStarted(check=check, ticket_id="T-1", round=3, candidate_id="candidate-b",
                                       builder_id=fw.BUILDER, ts=c(30)))
        log.record(events.CheckEnded(check=check, outcome=outcome, duration_ms=10, detail="", ticket_id="T-1",
                                     round=3, candidate_id="candidate-b", builder_id=fw.BUILDER, ts=c(31)))
    lv = reader.live_view(journey)
    rows = {(o.get("role") or o.get("check"), o["round"]): o for o in lv["timeline"] if o["kind"] != "event"}
    # Placed in the round its record names, not round 0.
    assert rows[("dependency_check", 2)]["state"] == "failed"
    assert rows[("dependency_check", 2)]["result"]["approved"] is False
    assert rows[("synthesizer", 3)]["state"] == "warning"
    assert rows[("app_launch", 3)]["state"] == "warning" and rows[("tests", 3)]["state"] == "failed"
    ex = {x["role"] or x.get("check"): x for x in execution.model(journey)["executions"]
          if x["round"] in (0, 2, 3) and x["kind"] in ("agent", "check")}
    assert (ex["dependency_check"]["state"], ex["dependency_check"]["outcome"]) == ("failed", "not_approved")
    assert ex["synthesizer"]["state"] == "warning"


# A record without the acceptance_tests_sent_back event (an older record's shape) says
# the tests were sent back but not why, in Activity and the graph.
def test_a_record_from_before_the_send_back_event_says_it_happened_not_why(tmp_path):
    from harness.ui import reader, run_graph

    d = fw.journey_run(tmp_path / "runs", "run-fix-older")
    lines = (d / "audit.jsonl").read_text().splitlines()
    (d / "audit.jsonl").write_text("".join(x + "\n" for x in lines if '"acceptance_tests_sent_back"' not in x))
    lv = reader.live_view(d)
    assert [o["result"] for o in lv["timeline"] if o.get("role") == "test_engineer"] == [
        {"sent_back_unrecorded": True}, {"correction": True}]
    assert not [o for o in lv["timeline"] if o.get("event") == "sent_back"]
    [att] = [n for n in run_graph.build(d)["nodes"] if n["kind"] == "attempt"]
    assert att["cause"] == "sent back by Haskap's test rules" and "did not record why" in att["detail"]


# A browser role's node details state its own requests-per-call bound and that each page
# action is one request.
@pytest.mark.parametrize("_", [pytest.param(0, marks=browser)])
def test_the_graph_details_say_an_agents_requests_per_call(served, tmp_path, _):
    from tests.ui.test_graph_view import _blank

    data = _wide(2, 1)
    data["nodes"][0].update(role="browser_acceptance", requests_per_call=120, requests_per_call_browser=True)
    page = _blank(served, tmp_path, size=(1440, 900))
    try:
        page.js("""const box = document.createElement('div'); box.id = 'fix-box';
            box.style.cssText = 'position:fixed;inset:20px;background:var(--bg);z-index:50;display:flex;flex-direction:column';
            document.body.append(box); return 1""")
        page.js(f"HaskapGraph.mountGraph(document.getElementById('fix-box'), {json.dumps(data)}, {{key: 'fix-bound', preview: true}});"
                " await until(() => document.querySelector('#fix-box .g-node[data-node]')); await new Promise(r => setTimeout(r, 400)); return 1")
        nid = page.js(f"return document.querySelector('#fix-box .g-node[data-node=\"{data['nodes'][0]['id']}\"]').id")
        page.click("#" + nid)
        page.js("await until(() => document.querySelector('#fix-box [data-part=graph-requests-per-call]')); return 1")
        said = page.js("return document.querySelector('#fix-box [data-part=graph-requests-per-call]').innerText")
        assert page.errors == [], page.errors
    finally:
        page.close()
    assert said.startswith("At most 120") and "each page action is one request" in said
