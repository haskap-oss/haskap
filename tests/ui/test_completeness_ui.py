# tests/ui/test_completeness_ui.py
# Purpose: Checks the completeness report on the run page, and approving a run as
#   incomplete, in a browser at desktop width.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The real UI server runs over the GitHub stand-in (tests/support/github_world) on a
# finished run whose acceptance criteria are 3 of 4 covered. The run's completeness
# records are simulated (tests/support/completeness_world); the approval runs the real
# `harness publish --authorization` in process, with the arguments the approve button
# would spawn it with.
# The headline says the run is ready for review with 1 acceptance criterion not shown
# met.
# The Review tab says "3 of 4 verified; 1 criterion needs verification", names the one not covered
# plainly, and lists each criterion with its evidence.
# Approve stays disabled until both acknowledgements (reviewed the change, criteria not
# independently verified) are ticked; the decision reaches the publisher, is recorded with the
# approval, and the published run says so.
# HASKAP_TEST_SHOTS names a directory for screenshots.

from __future__ import annotations

import subprocess

import pytest

from tests.support import signin
from tests.support.browser import CHROME
from tests.support.completeness_world import make_incomplete
from tests.support.github_world import TOKEN
from tests.support.shots import shots_folder

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

SHOTS = shots_folder("completeness-ui")
SIZES = {"desktop": (1280, 900), "phone": (390, 844)}

REPORT = """
  // Completeness is part of the Review tab's checklist, not above the tabs.
  selectTab('review');
  const b = document.querySelector('#panel-review [data-part=completeness]');
  b.open = true;
  const rule = b.querySelector('[data-part=completeness-rule]');
  const crit = [...b.querySelectorAll('[data-part=criterion]')];
  return {complete: b.dataset.complete, covered: b.dataset.covered, total: b.dataset.total,
    head: document.querySelector('#panel-review [data-row=criteria] dd').innerText,
    outstanding: document.querySelector('#panel-review [data-row=outstanding] dd').innerText,
    boxes: document.querySelectorAll('[data-part=completeness]').length,
    missing: crit.filter(li => li.dataset.status !== 'covered').map(li =>
      [li.dataset.criterion, li.dataset.status, li.querySelector('.ck-head').innerText]),
    rows: crit.map(li =>
      [li.dataset.criterion, li.dataset.status, li.querySelector('.ck-word').innerText,
       [...li.querySelectorAll('.ck-body li')].map(x => x.textContent)]),
    headline: document.querySelector('[data-part=run-headline]').textContent,
    rule: rule ? [rule.open, rule.querySelector('summary').innerText] : null,
    visible: (() => { const r = b.getBoundingClientRect(); return r.width > 0 && r.right <= innerWidth + 1; })()};
"""


# Stand-in for the spawned `harness publish` process: it reports itself running until
# `done` is set, after the test has run the publish in process.
# The page reads a publisher that exited without a record as a failure, so it must not
# exit early.
class _Publisher:
    pid = 1
    done = False

    # Returns 0 once `done` is set, otherwise None (still running), like Popen.poll.
    def poll(self):
        return 0 if self.done else None


# Saves a screenshot under SHOTS after fonts load when HASKAP_TEST_SHOTS is set;
# otherwise does nothing.
def _shot(page, name: str) -> None:
    if SHOTS.parts:
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.js("await document.fonts.ready; await new Promise(r => setTimeout(r, 200)); return 1")
        page.shot(SHOTS / name)


# The run page reports 3 of 4 criteria covered with AC4 not covered, and Approve needs
# both acknowledgements; the publish records AC4 as accepted incomplete.
# In Chrome at 1280x900; the spawned publisher is replaced and `harness publish` is run
# in process with its arguments.
@pytest.mark.parametrize("size", ["desktop"])
def test_the_run_page_reports_completeness_and_approval_needs_accepting_it_as_incomplete(
        ui, tmp_path, size):
    from harness import cli
    from harness.github import auth
    from harness.github import client as gh_client
    from harness.github.record import read_publication
    from tests.support.browser import Page

    make_incomplete(ui["world"]["run_dir"])
    auth.save_token(TOKEN)
    state, argv, child = ui["state"], [], _Publisher()
    state.spawn = lambda a, **kw: argv.extend(a) or child
    page = Page(tmp_path / "chrome", *SIZES[size])
    try:
        signin.open_signed_in(page, ui, "/#run/run-1")
        page.js("await until(() => document.querySelector('[data-part=completeness]'), 30000); return 1")
        report = page.js(REPORT)
        page.js("document.querySelector('[data-part=run-summary]').scrollIntoView(); return 1")
        _shot(page, f"completeness-1-report-{size}.png")
        # The approval, on the Approve tab: two acknowledgements.
        page.js("document.getElementById('tab-approve').click();"
                " await until(() => document.getElementById('ack-read') && document.getElementById('ack-incomplete')"
                " && document.querySelector('[data-part=approve-sentence][data-source=server]'), 30000);"
                " return 1")
        steps = page.js("""
          const go = () => document.getElementById('approve');
          const out = [go().disabled, go().textContent,
            [...document.querySelectorAll('[data-part=approve-exceptions] li')].map(li => li.dataset.criterion + ' ' + li.dataset.class),
            document.getElementById('ack-incomplete').parentElement.textContent];
          document.getElementById('ack-read').click(); await new Promise(r => setTimeout(r, 300)); out.push(go().disabled);
          document.getElementById('ack-incomplete').click(); await until(() => !go().disabled, 15000); out.push(go().disabled);
          out.push(document.querySelector('[data-part=approve-sentence]').textContent);
          document.querySelector('[data-part=approve-exceptions]').scrollIntoView();
          return out;""")
        _shot(page, f"completeness-2-accept-incomplete-{size}.png")
        page.js("document.getElementById('approve').click();"
                " await until(() => document.getElementById('approve') === null"
                " || document.getElementById('approve').textContent === 'Approval recorded'"
                " || document.querySelector('[data-part=approve-result] .problem'), 30000);"
                " return (document.querySelector('[data-part=approve-result]') || {}).innerText || ''")
        assert "--authorization" in argv, argv
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(cli, "_config_for", lambda _args: ui["config"])
            mp.setattr(gh_client, "urllib_transport", ui["fake"])
            assert cli.main(argv[3:]) == 0
        child.done = True
        page.js("await until(() => document.querySelector('[data-part=run-summary][data-state=published]'), 60000);"
                " selectTab('approve'); await until(() => document.querySelector('[data-part=published] [data-part=pub-state]'), 30000); return 1")
        approved = page.js("return document.querySelector('[data-part=published]').innerText")
        page.js("document.querySelector('[data-part=published]').scrollIntoView(); return 1")
        _shot(page, f"completeness-3-published-{size}.png")
        assert not page.errors, page.errors
    finally:
        state.spawn = subprocess.Popen
        page.close()

    assert report["visible"], report
    assert (report["complete"], report["covered"], report["total"]) == ("false", "3", "4"), report
    # The summary's count: the server's acceptance line, the Approve tab's words.
    assert report["head"] == "3 of 4 verified; 1 criterion needs verification", report["head"]
    assert report["outstanding"] == "AC4 needs verification (unverified)", report
    # Not shown met by Haskap's own measure: said in the headline, with the count.
    assert report["headline"].endswith("Ready for your review: 1 criterion needs verification"), report
    # The one not covered, prominently and in plain words.
    [(cid, status, text)] = report["missing"]
    assert (cid, status) == ("AC4", "uncovered") and text.startswith("AC4: unverified"), text
    rows = {r[0]: r for r in report["rows"]}
    assert [r[1] for r in report["rows"]] == ["covered", "covered", "covered", "uncovered"]
    assert rows["AC3"][2] == rows["AC1"][2]
    assert any("passed" in x for x in rows["AC1"][3])
    assert rows["AC4"][2] == "unverified"
    # Said once: in Review, not in the run header as well.
    assert report["boxes"] == 1
    # How criteria are linked is one short line, its detail folded away.
    assert report["rule"] == [False, "How a criterion is linked to evidence"], report["rule"]
    # Approve is offered only once both decisions are made.
    assert steps[:3] == [True, "Approve and open draft PR", ["AC4 unverified"]], steps
    assert steps[3] == "I understand that 1 criterion has not been independently verified.", steps
    assert steps[4] is True and steps[5] is False, steps
    assert steps[6].endswith("You accept AC4 as not independently verified."), steps[6]
    [rec] = [r for r in read_publication("run-1") if r["event"] == "approved"]
    assert rec["incomplete_accepted"] == ["AC4"] and rec["approver"] == "octo", rec
    assert "accepting AC4 as not independently verified" in approved, approved
