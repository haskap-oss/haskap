# tests/ui/test_baseline_view.py
# Purpose: Checks how a failed assertion's comparison with the original code
#   (harness.specialists.baseline) appears on the Review page.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The run is the synthetic resumed run of tests/support/resumed_views_world.py, whose
# round 2 browser acceptance result is rewritten here as a failure with a baseline
# comparison on its record.
# The comparison is information beside the failed rows ("On the original code: ..."),
# never the result: the card still says failed and carries its status and revision as
# data on the page.
# The browser test uses the UI's own server and a real Chrome at desktop size;
# HASKAP_TEST_SHOTS names a directory for screenshots (labelled -standin).

from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest

from harness.record import truthful
from harness.specialists import baseline
from tests.support import audit_fixture as af
from tests.support import resumed_views_world as vw
from tests.support import signin
from tests.support.browser import CHROME, Page
from tests.support.shots import shots_folder

SHOTS = shots_folder("baseline-view")


# The resumed run with its round 2 browser acceptance failed (A1 introduced by the
# change, A2 also failing on the original code) and the baseline record written beside
# its artifacts.
# Returns: the run directory, with a post-run integrity result appended.
@pytest.fixture
def run(tmp_path):
    run = vw.resumed(tmp_path / "runs" / "run-1")
    rows = [json.loads(x) for x in (run / "audit.jsonl").read_text().splitlines()]
    r = next(r for r in rows if r["event"] == "specialist_checked" and r["round"] == 2)
    art = "specialists/acceptance/candidate-a-r2"
    by = {a["id"]: a for a in r["assertions"]}
    by["A1"].update(passed=False, actual="Notez")
    by["A2"].update(passed=False, actual="0 notes")
    rec = {"by": baseline.BY, "model_requests": 0, "candidate_revision": r["revision"],
           "base_revision": "d" * 40, "artifacts": art + "/baseline", "limit": 3,
           "not_compared": [], "items": []}
    for aid, cls, base in (("A1", baseline.INTRODUCED, True), ("A2", baseline.AT_BASELINE, False)):
        it = {"id": aid, "criteria": ["AC1"], "classification": cls,
              "candidate": [{"replay": "replay", "passed": False},
                            {"replay": "baseline/candidate-2", "passed": False}],
              "base": [{"replay": f"baseline/base-{k}", "passed": base,
                        "actual": None if base else "0 notes"} for k in (1, 2)]}
        it["words"] = baseline.item_words(it, rec["base_revision"])
        rec["items"].append(it)
    r.update(outcome="failed", blocking=True, classification="application", reproduced=True,
             artifacts=art, baseline=rec,
             summary="2 of 17 assertions failed; replaying the recorded steps without the model "
                     "failed the same way.")
    (run / "audit.jsonl").write_text("".join(json.dumps(x) + "\n" for x in rows))
    (run / art / "baseline").mkdir(parents=True)
    (run / art / "baseline" / "baseline.json").write_text(json.dumps(rec))
    af.validated(run)
    return run


# The UI server on a free port over the run's runs folder, with a signed-in session.
# Yields: {"base": address, "session": session token}; shuts the server down afterwards.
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


# The live view keeps round 2's check failed and carries the comparison items
# separately; the truthfulness check finds no unbacked "original code" claim.
def test_the_view_carries_the_comparison_apart_from_the_result(run):
    from harness.ui import reader

    [x] = [s for s in reader.live_view(run)["specialists"] if s["round"] == 2]
    assert x["outcome"] == "failed" and x["state"] == "failed"
    assert [i["classification"] for i in x["baseline"]["items"]] == [baseline.INTRODUCED,
                                                                   baseline.AT_BASELINE]
    assert not [c for c in truthful.unbacked(run) if "original code" in c]


CARD_JS = """
  await until(() => document.querySelector('[data-part="specialist-check"]'), 30000);
  const rows = [...document.querySelectorAll('[data-part="specialist-check"]')];
  const last = rows[rows.length - 1];
  // Its section of the Review tab is folded until opened.
  const sec = last.closest('details.rv-sec'); if (sec) sec.open = true;
  last.querySelector('details.ck-more').open = true;
  const card = await until(() => last.querySelector('.spec-card'), 15000);
  const notes = [...card.querySelectorAll('[data-part="assert-baseline"]')];
  if (notes.length) notes[0].closest('tr').scrollIntoView({block: 'center'});
  await new Promise(res => setTimeout(res, 300));
  return {status: card.dataset.status, revision: card.dataset.revision,
          head: card.querySelector('.spec-head').innerText,
          notes: notes.map(n => [n.dataset.baseline, n.closest('tr').className,
                                 n.closest('tr').children[0].innerText, n.textContent, n.title])};"""


# In Chrome: the last Review card stays failed with its revision, and each failed row
# carries its comparison note and the original revision's finding in its title.
@pytest.mark.browser
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
@pytest.mark.parametrize("size", [(1440, 900)], ids=["desktop"])
def test_the_review_card_says_it_beside_the_failed_rows_in_chrome(served, tmp_path, size):
    label = "desktop" if size[0] > 500 else "phone"
    page = Page(tmp_path / f"chrome-{label}", *size)
    try:
        signin.open_signed_in(page, served["base"], "/#run/run-1/review",
                              session=served["session"])
        got = page.js(CARD_JS)
        if SHOTS.name:
            page.js("""const n = document.querySelector('[data-part="assert-baseline"]');
              n.closest('table').scrollIntoView({block: 'start'});
              await new Promise(res => setTimeout(res, 500)); return 1;""")
            SHOTS.mkdir(parents=True, exist_ok=True)
            page.shot(SHOTS / f"baseline-review-{label}-standin.png")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert got["status"] == "failed" and got["revision"] == "b" * 40, got
    assert "Failed" in got["head"], got["head"]
    assert [n[:2] for n in got["notes"]] == [[baseline.INTRODUCED, "fail"],
                                             [baseline.AT_BASELINE, "fail"]], got["notes"]
    assert got["notes"][0][3] == "On the original code: passes there; introduced by the change."
    assert got["notes"][1][3] == ("On the original code: also fails there; the change still "
                                  "fails it.")
    assert "also fails on the original revision dddddddddddd (found '0 notes' there)" \
        in got["notes"][1][4]
