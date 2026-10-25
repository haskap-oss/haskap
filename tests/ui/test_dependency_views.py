# tests/ui/test_dependency_views.py
# Purpose: Checks that Activity, the Graph and Review agree on a dependency check, and
#   that the Graph shows each round's Documentation as recorded.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The scenario: the dependency check runs between rounds 1 and 2 on round 1's revision
# and cannot complete; Documentation runs in round 1 and is skipped by its rule in round
# 2. Activity shows one compact warning line with the reasons behind its details; the
# Graph places the check in round 1 only and does not count it among the final checks;
# Review names the check that applies to each candidate. The browser check's card gives
# the failed count, keeps single backslashes in its evidence and does not attribute 404s
# the record does not tie to the change.
# Synthetic records (tests/support/depcheck_world.py); the pages in Chrome.
# HASKAP_TEST_SHOTS names a directory for screenshots.

from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest

from harness.record import truthful
from harness.ui import dependency_view, evidence_text, execution, reader, run_graph
from tests.support import depcheck_world as dw
from tests.support import signin
from tests.support.browser import CHROME, Page
from tests.support.shots import shots_folder

SHOTS = shots_folder("dependency-views")


# A synthetic run whose dependency check ran between rounds 1 and 2 and could not
# complete.
# Returns: the run folder.
@pytest.fixture
def run(tmp_path):
    return dw.between_rounds(tmp_path / "runs" / "run-1")


# Returns the graph's agent node for role.
def _node(g, role):
    return next(n for n in g["nodes"] if n.get("role") == role and n["kind"] == "agent")


# ------------------------------------------------------------------ one account

# With or without a recorded outcome, the check reads as an incomplete warning bound to
# round 1's candidate in Activity and the execution model.
@pytest.mark.parametrize("recorded", [True, False])
def test_could_not_complete_is_read_the_same_from_new_and_older_records(tmp_path, recorded):
    d = dw.between_rounds(tmp_path / "runs" / "run-1", recorded_outcome=recorded)
    [op] = [o for o in reader.live_view(d)["timeline"] if o.get("role") == "dependency_check"]
    assert op["state"] == "warning" and op["result"]["outcome"] == "incomplete"
    # Bound to the round and candidate whose revision it examined.
    assert (op["round"], op["candidate_id"]) == (1, "candidate-a")
    assert op["result"]["where"] == "between rounds 1 and 2"
    assert any(r.startswith("Could not assess acme-slugs") for r in op["result"]["reasons"])
    # The execution model the Graph and Review read binds it the same way.
    [x] = [x for x in execution.model(d)["executions"] if x["role"] == "dependency_check"]
    assert (x["round"], x["candidate_id"], x["state"]) == (1, "candidate-a", "warning")


# harness/ui/index.html's script, read as source text, holds the compact "could not
# complete" line and the dependency-reasons details element.
def test_activity_says_one_compact_line_with_the_reasons_behind_details():
    js = (Path(__file__).resolve().parents[2] / "harness/ui/index.html").read_text()
    assert "'The dependency check could not complete' + on + ': it could not verify '" in js
    assert "d.dataset.part = 'dependency-reasons'" in js


# The Graph draws the check in round 1's row as "Could not complete", round 2 not
# reached, and does not count it for the final candidate.
def test_the_graph_places_it_in_the_round_it_examined_and_counts_it_there_only(run):
    g = run_graph.build(run)
    dep = _node(g, "dependency_check")
    row = next(r for r in g["rows"] if r["id"] == dep["row"])
    assert row["within"] == "rounds" and row["label"] == "Dependency check"
    v = dep["rounds_view"]
    assert v["1"]["state"] == "warning" and v["1"]["line"] == "Could not complete"
    assert v["2"]["state"] == "not_reached" and "round 1's change" in v["2"]["detail"]
    # The final candidate's round (shown first) does not count it.
    assert dep["state"] == "not_reached"
    ex = execution.model(run)
    assert ex["stages"]["0:deps"]["state"] != "warning"
    assert not [n for n in g["nodes"] if n["state"] == "failed" and n.get("role") == "dependency_check"]


# A dependency check recorded without a round stays among the final checks and shows a
# refusal as failed.
def test_a_check_at_the_final_checks_stays_among_them(tmp_path):
    from harness.record import events
    from tests.support import audit_fixture as af

    d = tmp_path / "runs" / "run-2"
    af.finished(d, "escalated_gate", af.round_start(1),
                af.role_started(stage="dependency_check", role="dependency_check",
                                builder_id=None, round=None),
                af.role_ended(stage="dependency_check", role="dependency_check",
                              builder_id=None, round=None),
                events.DependencyCheck(ticket_id="T-1", round=1, branch="b1", changes=["x"],
                                       approved=False, risk="high", outcome="refused"))
    g = run_graph.build(d)
    dep = _node(g, "dependency_check")
    assert next(r for r in g["rows"] if r["id"] == dep["row"])["within"] == ""
    assert dep["state"] == "failed"


# Documentation shows completed in round 1 and its recorded skip in round 2; without a
# recorded skip, round 2 is not shown as skipped.
def test_documentation_says_done_in_round_1_and_its_recorded_skip_in_round_2(run, tmp_path):
    doc = _node(run_graph.build(run), "documentation")
    v = doc["rounds_view"]
    assert v["1"]["state"] == "completed" and v["1"]["line"] == ""
    assert v["2"]["state"] == "skipped"
    assert v["2"]["line"] == "Skipped: the documentation rule does not hold"
    assert v["2"]["detail"].startswith("Skipped: the documentation rule does not hold: ")
    # No skip recorded, no Skipped: round 2 is not reached, not skipped.
    quiet = dw.between_rounds(tmp_path / "runs" / "run-3", doc_skip=False)
    assert _node(run_graph.build(quiet), "documentation")["rounds_view"]["2"]["state"] != "skipped"


# Review says the check applies to round 1's candidate, and to round 2's only as an
# earlier result on round 1's revision.
def test_review_names_the_check_that_applies_to_each_candidate(run):
    cands = {c["key"]: c for c in reader.live_view(run)["candidates"]}
    here, earlier = cands["r1:candidate-a"]["dependency"], cands["r2:candidate-a"]["dependency"]
    assert (here["applies"], here["state"], here["word"]) == ("here", "warning", "could not complete")
    assert earlier["applies"] == "earlier" and earlier["round"] == 1
    assert earlier["word"] == "could not complete on round 1's revision"
    assert "not on this revision" in earlier["line"]


# A candidate whose manifests differ from the checked ones is said to have no check run
# on its revision.
def test_other_manifests_or_none_say_so(run):
    audit = reader.read_audit(run)
    other = [e.model_copy(update={"manifests": {"requirements.txt": "9" * 64}})
             if e.EVENT == "dependency_set" and e.round == 2 else e for e in audit]
    said = dependency_view.for_candidate(other, 2, "candidate-a")
    assert said["applies"] == "none" and said["word"] == "not run on this revision"


# truthful.unbacked finds no claim in the run that its records do not back.
def test_the_records_still_back_every_claim(run):
    assert truthful.unbacked(run) == []


# ------------------------------------------------------------------ the browser card's words

# evidence_text.plain_line shows a found text with single backslashes and leaves plain
# lines unchanged.
def test_found_text_keeps_its_single_backslash():
    line = "assertion A15 (assert_text body): expected 'Crème', found " + repr(dw.FOUND)
    assert "\\\\u00e8" in line
    assert evidence_text.plain_line(line) == (
        "assertion A15 (assert_text body): expected 'Crème', found '" + dw.FOUND + "'")
    assert evidence_text.plain_line("the replay failed the same way") == \
        "the replay failed the same way"


# ------------------------------------------------------------------ in Chrome

# A UI server on a free port over the run's folder.
# Returns: yields the base URL and a signed-in owner session; shuts the server down
# afterwards.
@pytest.fixture
def served(run):
    from harness.config import load_config
    from harness.ui import server

    repo = Path(__file__).resolve().parents[2]
    config = load_config(repo / "config/pipeline.yaml").model_copy(
        update={"runs_root": run.parent})
    srv = server.serve(config=config, config_path=repo / "config/pipeline.yaml",
                       tickets_root=run.parent.parent / "tickets", port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        yield {"base": base, "session": signin.owner_session(base)}
    finally:
        srv.shutdown()
        srv.server_close()


# Takes a screenshot named name when HASKAP_TEST_SHOTS is set; does nothing otherwise.
def _shot(page, name):
    if SHOTS.name:
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.shot(SHOTS / f"{name}-standin.png")


# In Chrome: Activity, Review and the Graph's round 1 and round 2 views show the same
# account of the dependency check, the Documentation skip and the browser check's
# evidence.
@pytest.mark.browser
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
@pytest.mark.parametrize("size", [(1440, 900)], ids=["desktop"])
def test_the_three_tabs_agree_in_chrome(served, tmp_path, size):
    label = "desktop" if size[0] > 500 else "phone"
    page = Page(tmp_path / f"chrome-{time.monotonic_ns()}", *size)
    try:
        signin.open_signed_in(page, served["base"], "/#run/run-1/activity", session=served["session"])
        act = page.js("""
          const row = await until(() => [...document.querySelectorAll('[data-part="activity-step"]')]
            .find(b => /dependency check/i.test(b.textContent)), 30000);
          row.scrollIntoView({block: 'center'});
          return {text: row.innerText, tone: row.closest('li').className};""")
        _shot(page, f"depcheck-activity-{label}")
        page.js("""const row = [...document.querySelectorAll('[data-part="activity-step"]')]
            .find(b => /dependency check/i.test(b.textContent)); row.click();
            await until(() => document.querySelector('[data-part="dependency-reasons"]'), 15000); return 1""")
        details = page.js("return document.querySelector('[data-part=\"dependency-reasons\"]').innerText")
        _shot(page, f"depcheck-activity-details-{label}")
        signin.open_signed_in(page, served["base"], "/#run/run-1/review", session=served["session"])
        rev = page.js("""
          const d = await until(() => document.querySelector('[data-part="dependency-check"]'), 30000);
          const b = document.querySelector('[data-part="specialist-check"]');
          // The Review tab's sections are folded: opened to read them.
          for (const s of document.querySelectorAll('#panel-review details.rv-sec')) s.open = true;
          b.querySelector('details.ck-more').open = true;
          const ev = await until(() => [...document.querySelectorAll('.spec-card ul.evidence li')], 15000);
          d.scrollIntoView({block: 'center'});
          return {dep: d.innerText, browser: b.innerText,
                  evidence: [...document.querySelectorAll('.spec-card ul.evidence li')].map(x => x.textContent),
                  attributed: document.querySelector('.spec-card .warn-note b')?.textContent || ''};""")
        _shot(page, f"depcheck-review-{label}")
        signin.open_signed_in(page, served["base"], "/#run/run-1/graph", session=served["session"])
        graph = {}
        for r in (1, 2):
            graph[r] = page.js(f"""
              const b = await until(() => [...document.querySelectorAll('button')]
                .find(x => x.textContent.trim() === 'Round {r}'), 30000);
              b.click(); await new Promise(res => setTimeout(res, 1200));
              const nodes = [...document.querySelectorAll('.g-node')];
              const doc = nodes.find(n => /^Documentation/.test(n.getAttribute('aria-label') || ''));
              const dep = nodes.find(n => /^Dependency check/.test(n.getAttribute('aria-label') || ''));
              (doc || dep).scrollIntoView({{block: 'center'}});
              await new Promise(res => setTimeout(res, 300));
              const why = doc ? doc.querySelector('[data-part="graph-skip-why"]') : null;
              const shown = doc ? [...doc.querySelectorAll('text.g-model')].map(t => [...t.childNodes]
                .filter(c => c.nodeType === 3).map(c => c.textContent).join('')).join(' ') : '';
              return {{doc: doc ? doc.textContent : null, why: why ? why.textContent : null, shown, dep: dep ? dep.getAttribute('aria-label') : null,
                       head: document.querySelector('.g-chip').parentElement.innerText}};""")
            _shot(page, f"depcheck-graph-round{r}-{label}")
        assert not page.errors, page.errors
    finally:
        page.close()
    # Activity: one line, a warning, not a refusal; its reasons in its details.
    assert "could not complete" in act["text"] and "not a refusal" in act["text"], act
    assert "typosquat" not in act["text"] and "tl-failed" not in act["tone"], act
    assert "between rounds 1 and 2" in details and "acme-slugs" in details, details
    # Review: the check that applies to the final candidate, and the browser count.
    assert "could not complete on round 1's revision" in rev["dep"], rev
    assert "3 of 17 failed (14 held)" in rev["browser"], rev
    assert any(dw.FOUND in x for x in rev["evidence"]), rev["evidence"]
    assert not any("\\\\u00e8" in x for x in rev["evidence"]), rev["evidence"]
    assert "does not show whether this change caused it" in rev["attributed"], rev
    assert "Attributed to the change" not in rev["attributed"]
    # Graph: round 1 Documentation done; round 2 its recorded skip; the check counted in neither.
    assert "Completed" in graph[1]["doc"] and "Skipped" not in graph[1]["doc"], graph
    # Said on the card itself, whole (not only in a cut line's hover title).
    assert (graph[2]["why"] or "").startswith("Skipped: the documentation"), graph
    assert "Skipped: the documentation" in graph[2]["shown"] and "does not hold" in graph[2]["shown"], graph
    assert "…" not in graph[2]["shown"], graph
    assert graph[1]["dep"].startswith("Dependency check, Warning") or "Could not complete" in graph[1]["dep"]
    assert "Not reached" in graph[2]["dep"], graph
    assert "2 failed" not in graph[2]["head"], graph
