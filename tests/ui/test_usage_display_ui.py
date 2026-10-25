# tests/ui/test_usage_display_ui.py
# Purpose: Checks that a paused run's page says its usage as the request ledger counts
#   it, and its pause once, in Chrome at desktop and phone widths.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Activity has one "The run paused" row, in the pause's glyph, and no done (green) row
# saying the run paused. Usage details: the "Model requests" figure is the ledger's
# (request_ledger.consumed), with its confirmed part and the part counted at the most it
# could have been shown apart; the per-runtime line is labelled as the runtime reported
# it; a resumed run's whole-task figure is the sum of its lineage's ledgers, "at least"
# when a run kept no count.
# The run is written by the harness's own writers (tests/ui/test_token_pause_words.py);
# its ledger by request_limit itself. HASKAP_TEST_SHOTS names a directory for
# screenshots (labelled -standin). SIMULATED; no provider is contacted.

from __future__ import annotations

import time
from pathlib import Path

import pytest

from harness.subscription import (
    plan_role,
    request_ledger,
    request_limit,
    token_enforcement,
)
from tests.support import signin
from tests.support.browser import CHROME
from tests.support.shots import shots_folder
from tests.ui.test_token_pause_words import _token_paused_run

pytestmark = [pytest.mark.browser, pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]
SHOTS = shots_folder("usage-display-ui")
SIZES = {"desktop": (1440, 900), "phone": (390, 844)}


# Writes the run's request ledger through request_limit: two turns that reported their
# requests, one stopped mid-request, one that reported nothing, and two proxy takes.
# Side effects: configures and then resets request_limit's process-wide state.
def _ledger(run_dir: Path) -> None:
    request_limit.configure(limit=60, run_dir=run_dir)
    for spent in (8, 3):
        g, _ = request_limit.reserve(12)
        request_limit.settle(g, spent)
        request_limit.note_tokens(g.rid, input=spent * 9_000, output=spent * 400)
    g, _ = request_limit.reserve(12)
    out = {"status": "interrupted", "requests": 4}
    request_limit.settle(g, plan_role.turn_requests(out, [], g),
                         reported=plan_role.reported_requests(out, []))
    request_limit.note_tokens(g.rid, input=4 * 9_000, output=4 * 400)
    g, _ = request_limit.reserve(5)
    request_limit.settle(g, None)
    request_limit.note_unknown_tokens(g.rid)
    for _ in range(2):
        request_limit.take_one(request_ledger.new_id())
    request_limit.reset()


# Saves the run's workflow definition with graph_world.team()'s agent chains (the test
# engineer on Kimi Code, then the GLM Coding Plan).
def _with_team(run_dir: Path) -> None:
    from harness.workflow import definition as wf
    from tests.support import graph_world

    wf.save(run_dir, graph_world.team())


# Rewrites the run's first resumed_from field in audit.jsonl to name origin.
def _continues(run_dir: Path, origin: str) -> None:
    audit = run_dir / "audit.jsonl"
    audit.write_text(audit.read_text().replace('"resumed_from": ""', f'"resumed_from": "{origin}"', 1))


# The pause is one paused row, and the usage details give the ledger's request figure
# and parts, the lineage total as "at least" with the unrecorded run, the token totals
# with the unknown turn, and runtime-reported per-call figures.
@pytest.mark.parametrize("size", list(SIZES))
def test_the_pause_is_said_once_and_the_usage_is_the_ledgers(ui, tmp_path, size):
    from tests.support.browser import Page

    state = ui["state"]
    root = Path(state.runs_root)
    # The lineage's first run kept no count of its requests (no ledger): unknown.
    _token_paused_run(tmp_path, root, token_enforcement.RUN_INPUT_CODE, "run-usage-0")
    first = _token_paused_run(tmp_path, root, token_enforcement.RUN_INPUT_CODE, "run-usage-a")
    _continues(first.dir, "run-usage-0")
    _ledger(first.dir)
    run = _token_paused_run(tmp_path, root, token_enforcement.RUN_INPUT_CODE, "run-usage-b")
    # run-usage-b continues run-usage-a (its record says so), with its own ledger.
    _continues(run.dir, "run-usage-a")
    _ledger(run.dir)
    _with_team(run.dir)
    c, lin = request_ledger.consumed(run.dir), request_ledger.lineage_used(run.dir)
    w, h = SIZES[size]
    page = Page(tmp_path / f"chrome-{size}", width=w, height=h)
    try:
        signin.open_signed_in(page, ui, f"/#run/{run.run_id}")
        every = page.js("""await until(() => document.querySelector('[data-part=timeline] li.tl'), 30000);
            return [...document.querySelectorAll('[data-part=timeline] li.tl')]
              .map(li => [li.dataset.st || '', li.querySelector('.tl-what').textContent])""", timeout=60)
        rows = [r for r in every if any(w in r[1].lower() for w in ("paus", "resume", "escalat"))]
        if SHOTS.name:
            SHOTS.mkdir(parents=True, exist_ok=True)
            page.js("""const li = [...document.querySelectorAll('[data-part=timeline] li.tl')]
                .find(li => /The run paused/.test(li.textContent)); if (li) li.scrollIntoView({block: 'center'});
                await new Promise(r => setTimeout(r, 300)); return 1""")
            page.shot(SHOTS / f"pause-row-{size}-standin.png")
        shown = page.js("""document.getElementById('billing-details').click();
            await until(() => document.querySelector('[data-part=request-usage]'), 15000);
            const dd = p => document.querySelector('[data-part=' + p + ']');
            const facts = [...document.querySelectorAll('dl.pfacts dt')].map(dt => [dt.textContent, dt.nextElementSibling.textContent]);
            return {usage: dd('request-usage').textContent, lineage: (dd('request-lineage') || {}).textContent || '',
                    tokens: dd('token-usage').textContent, facts}""",
                        timeout=30)
        if SHOTS.name:
            page.js("""document.querySelector('[data-part=request-usage]').scrollIntoView({block: 'center'});
                await new Promise(r => setTimeout(r, 300)); return 1""")
            time.sleep(0.2)
            page.shot(SHOTS / f"usage-line-{size}-standin.png")
        assert page.errors == [], page.errors
    finally:
        page.close()
    # One pause row, in the pause's glyph; none done.
    assert [st for st, t in rows if "The run paused" in t] == ["paused"], rows
    assert all(st in ("paused", "not_reached") for st, _ in rows), rows
    # The Model requests figure is the ledger's, its parts said apart.
    safe = c["requests"] - c["confirmed"]
    assert c["requests"] == 8 + 3 + 5 + 5 + 2 and c["confirmed"] == 8 + 3 + 4 + 2 and safe == 6
    assert shown["usage"].startswith(f"run {c['requests']} (the run’s limit: 60). "
                                     f"{c['confirmed']} confirmed: reported by the runtimes"), shown
    assert f"{safe} counted at the most they could have been: " in shown["usage"]
    assert "1 for turns Haskap stopped while a request may have been in flight" in shown["usage"]
    assert "5 for turns that never reported their requests" in shown["usage"]
    # A run that kept no count is unknown, never 0: the task's figure is "at least".
    assert lin["unsupported"] == ["run-usage-0"] and lin["requests"] == 2 * c["requests"]
    assert shown["lineage"].startswith(f"At least {lin['requests']} in this run and the 2 runs it "
                                       "continues (1 run not recorded"), shown
    # Tokens: the ledger's, a turn that reported none unknown, never 0.
    b = request_ledger.read(run.dir)
    assert shown["tokens"] == (f"{b.tokens['input']:,} input and {b.tokens['output']:,} output tokens; "
                               "unknown for 1 turn that reported none."), shown
    # Per call, the runtime's own figure, labelled as such.
    for k, v in shown["facts"]:
        if k.startswith("Subscription usage"):
            assert "as its runtime reported them" in v, (k, v)
