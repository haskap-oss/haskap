# tests/ui/test_review_presentation.py
# Purpose: Checks in Chrome how the Review tab, the Files tab and the run header
#   present a stand-in run's verdicts, reports and Haskap fault.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Through the real page at desktop width; no provider is contacted and no model is asked
# to summarise anything.
# HASKAP_TEST_SHOTS names a directory for screenshots.

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import pytest

from tests.support import signin
from tests.support.browser import CHROME
from tests.support.shots import shots_folder

ROOT = Path(__file__).resolve().parents[2]
pytestmark = [pytest.mark.browser, pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

SIZES = {"desktop": (1280, 900), "phone": (390, 844)}
SHOTS = shots_folder("review-presentation")


# A signed-in UI server on a scratch port over empty runs, archive and copies folders,
# with XDG_CONFIG_HOME under tmp_path.
# Yields: base, session, runs and srv; stops the server afterwards.
@pytest.fixture
def ui(tmp_path, monkeypatch):
    from harness.config import load_config
    from harness.ui import server

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    config = load_config(ROOT / "config/pipeline.yaml").model_copy(
        update={"runs_root": tmp_path / "runs", "archive_root": tmp_path / "archive",
                "copy_root": tmp_path / "copies"})
    (tmp_path / "runs").mkdir()
    srv = server.serve(config=config, config_path=ROOT / "config/pipeline.yaml",
                       tickets_root=tmp_path / "tickets", port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    yield {"base": base, "session": signin.owner_session(base), "runs": tmp_path / "runs", "srv": srv}
    srv.shutdown()
    srv.server_close()


# Opens a signed-in Chrome page at `path` in the given size.
def _page(ui, tmp_path, size, path, name="chrome"):
    from tests.support.browser import Page

    w, h = SIZES[size]
    page = Page(tmp_path / f"{name}-{size}", width=w, height=h)
    signin.open_signed_in(page, ui, path)
    return page


# Takes a screenshot named `name` when HASKAP_TEST_SHOTS is set: the whole page at
# `width` when full, else the view.
def _shot(page, name, *, full=False, width=1280):
    if not SHOTS.name:
        return
    SHOTS.mkdir(parents=True, exist_ok=True)
    time.sleep(0.3)
    if full:
        page.screenshot(SHOTS / name, width=width)
    else:
        page.shot(SHOTS / name)


# ---------------------------------------------------------------- stand-in
# A stand-in run written by the harness's own writers
# (tests.support.audit_fixture): round 1's candidate blocked by both
# reviewers (one witness reproduced, the other not), round 2's candidate built
# and tested, then Haskap's own fault while it was checked further. The
# builder's report carries markdown and HTML a page must show as text.
RUN = "run-review-presentation"
FAULT = "[Errno 16] Device or resource busy: '/tmp/haskap-acceptance-q1w2e3/tree'"
INJECT = ('<img src=x onerror="window.__pwned=1"><script>window.__pwned=2</script>'
          '<b id="injected-bold">bold?</b>')
REPORT_R1 = ("I built the whole tool myself, without helpers. All 12 tests pass on the sample data.\n\n"
             "## What is in it\n"
             "- **`gen/app.py`**: the HTTP service; it binds to `127.0.0.1` only.\n"
             "- **`gen/catalog.py`** (selection):\n"
             "  - archives are extracted safely;\n"
             "  - every entry gets a reason.\n\n"
             "```\npython -m gen --port 8080\n```\n\n"
             "A note an agent wrote: " + INJECT + "\n\n" + "More detail. " * 60)
REPORT_R2 = ("I fixed both findings on top of round 1's change.\n\n"
             "1) Host guard (gen/app.py)\n- Added `HostGuard`.\n\n2) No module-global cache\n- Removed `SHARED_CACHE`.")


# Appends round `rnd`'s builder span to the run's spans.jsonl, its response reporting
# `text` as what changed and `tests` as the tests added.
def _span(run_dir: Path, rnd: int, text: str, tests: str) -> None:
    from tests.support.audit_fixture import span_row

    row = span_row(run_id=run_dir.name, span_id=f"{rnd:016d}", role="builder", builder_id="builder-x",
                   candidate_id="candidate-a", round=rnd, model="anthropic/claude-opus-5",
                   provider="anthropic",
                   response=json.dumps({"implemented": True, "no_change_needed": False,
                                        "what_changed": text, "test_added": tests,
                                        "unrelated_observations": ["The editor refused one edit."]}))
    with open(run_dir / "spans.jsonl", "a") as fh:
        fh.write(json.dumps(row) + "\n")


# Writes the stand-in run: round 1's candidate blocked by both reviewers (the security
# witness reproduced, the architecture witness `arch_witness`), round 2's candidate
# built and tested, then a Haskap fault (FAULT).
# Also keeps a conversations folder and round 2's bundle in working-state, so the run
# reads as resumable with round 2 saved.
# Returns: the run directory.
def _standin(runs: Path, *, arch_witness: str = "inconclusive") -> Path:
    from harness.record import events
    from tests.support import audit_fixture as F

    run = runs / RUN
    F.write(run, F.run_start(),
            events.Plan(tickets=[{"id": "T-1", "problem": "Generate defect samples.", "expected_files": [],
                                  "definition_of_done": "d"}], ticket_path="t.md"),
            events.TicketValidated(ticket_id="T-1"), F.round_start(1),
            F.role_started(candidate_id="candidate-a"))
    _span(run, 1, REPORT_R1, "- `tests/test_app.py`: the service answers.")
    common = {"branch": "harness/run-review-r1/a7e6166bad", "model": "openai/gpt-6.1-sol", "family": "openai"}
    F.write(run, F.role_ended(candidate_id="candidate-a"),
            F.build(branch=common["branch"], builder_id="builder-x", model="anthropic/claude-opus-5",
                    family="anthropic", lineage=["anthropic"], tests_passed=False,
                    failing_tests=["tests/test_browser.py::test_browser_generate_preview_download_and_compare_variants"], efficacy_outcome="new_code",
                    files=["gen/app.py", "gen/catalog.py"], lines_changed=420),
            F.verdict(verdict="block", role="security_reviewer", reasoning="The service accepts any Host header.",
                      findings=["F-SEC gen/app.py accepts a foreign Host and Origin (DNS rebinding)."], **common),
            F.verdict(verdict="block", role="architecture_reviewer", reasoning="A module-global cache is shared.",
                      findings=["F-ARCH gen/generation.py rebinds SHARED_CACHE for every caller."], **common),
            F.rerun(role="security_reviewer", outcome="reproduced",
                    detail="1 of 1 witness case(s) fail against this candidate, as claimed"),
            F.rerun(role="architecture_reviewer", outcome=arch_witness, witness_ran=arch_witness != "inconclusive",
                    exit_code=2 if arch_witness == "inconclusive" else 0, witness_failed=0,
                    witness_passed=1 if arch_witness == "witness_passed" else 0,
                    detail="the runner did not complete: the suite was interrupted"
                    if arch_witness == "inconclusive" else "1 of 1 witness case(s) pass against this candidate"),
            events.CandidateStatuses(ticket_id="T-1", round=1, statuses=[
                {"branch": common["branch"], "candidate_id": "candidate-a", "builder_id": "builder-x",
                 "state": "failed_check", "reasons": ["tests: 1 test(s) failed",
                                                      "review: 2/2 blocked (architecture_reviewer, security_reviewer)"]}]),
            events.Synthesis(ticket_id="T-1", round=1, action="revise", branches=[], rationale="Fix both blocks."),
            F.round_start(2), F.role_started(candidate_id="candidate-a", round=2))
    _span(run, 2, REPORT_R2, "")
    F.write(run, F.role_ended(candidate_id="candidate-a", round=2),
            F.build(round=2, branch="harness/run-review-r2/9aec587a57", builder_id="builder-x",
                    model="anthropic/claude-opus-5", family="anthropic", lineage=["anthropic", "anthropic"],
                    tests_passed=True, efficacy_outcome="new_code", files=["gen/app.py", "gen/generation.py"],
                    parent_ref="f" * 40),
            events.RunFailed(stage=None, outcome="error", detail=FAULT), F.run_end())
    (run / "conversations" / "c1").mkdir(parents=True)
    ws = run / "working-state"
    ws.mkdir()
    (ws / "candidate-a-r2.bundle").write_bytes(b"bundle")
    (ws / "index.jsonl").write_text(json.dumps({"kind": "candidate", "round": 2, "candidate_id": "candidate-a",
                                                "bundle": "candidate-a-r2.bundle", "commit": "9" * 40,
                                                "snapshot": "complete"}) + "\n")
    return run


OPEN = ("await until(() => document.querySelector('[data-part=run-summary]')"
        " && document.querySelector('#panel-review [data-part=review-checklist]'), 60000); return 1")
# Review: the final candidate's checklist; an earlier round's opens in place.
ROUND1 = ("document.querySelector('[data-part=earlier-rounds]').open = true;"
          " document.getElementById('cand-r1-candidate-a').open = true;"
          " await until(() => document.querySelector('#cand-r1-candidate-a [data-part=review-checklist]'), 30000); return 1")
# What a person sees without opening anything: the text of rendered elements,
# not the contents of a closed <details>.
VISIBLE = """const vis = e => !!(e && e.getClientRects().length && !e.closest('details:not([open]) > :not(summary)'));"""


# The header says Haskap stopped the run, what is saved and that it can be resumed,
# without the exception or its path, which stay in closed details and in the
# troubleshooting download.
@pytest.mark.parametrize("size", ["desktop"])
def test_header_says_what_stopped_and_keeps_the_error_in_details(ui, tmp_path, size):
    _standin(ui["runs"])
    page = _page(ui, tmp_path, size, f"/#run/{RUN}/files")
    try:
        page.js(OPEN)
        got = page.js(VISIBLE + """
            const box = document.querySelector('[data-part=run-summary]');
            const det = box.querySelector('[data-part=fault-details]');
            const shown = box.innerText;
            const closed = {resume: !!(det && det.querySelector('[data-part=fault-resume]')), open: det && det.open, error: det && det.querySelector('[data-part=fault-error]').textContent,
                            errorVisible: vis(det && det.querySelector('[data-part=fault-error]'))};
            // The troubleshooting download, as the button in the details hands it to the browser.
            let blob = null; const real = URL.createObjectURL;
            URL.createObjectURL = b => { blob = b; return real.call(URL, b); };
            det.open = true;
            document.getElementById('download-report-fault').click();
            await until(() => blob, 30000);
            URL.createObjectURL = real;
            return {shown, closed, head: document.querySelector('[data-part=run-headline]').innerText,
                    report: await blob.text(), wide: document.getElementById('chat').scrollWidth,
                    win: document.getElementById('chat').clientWidth};""")
        _shot(page, f"standin-header-details-{size}.png")
        assert page.errors == [], page.errors
    finally:
        page.close()
    # The header's own words carry no exception and no path; the details do.
    for raw in ("Errno", "/tmp/haskap-acceptance", "Device or resource busy"):
        assert raw not in got["shown"], raw
    assert got["closed"]["open"] is False and got["closed"]["errorVisible"] is False
    assert got["closed"]["error"] == FAULT
    assert "Haskap" in got["head"] and "error" not in got["head"].lower()
    # What is saved and what can be done, from the records: round 2's
    # candidate frozen in the run folder, conversations kept (resumable).
    assert "Round 2" in got["shown"] and "saved" in got["shown"] and "resumed" in got["shown"]
    assert got["closed"]["resume"] is True
    # The download keeps the original error and the path it names.
    rep = json.loads(got["report"])
    assert rep["run_id"] == RUN
    assert FAULT.replace("'", "") in got["report"].replace("\\'", "").replace("'", "") or FAULT in got["report"]
    assert "/tmp/haskap-acceptance-q1w2e3/tree" in got["report"]
    assert got["wide"] <= got["win"] + 1


# Review shows round 2's candidate as interrupted with no review rows and its steps not
# reached, and keeps round 1's two blocks, findings and witness outcomes on round 1's
# candidate.
@pytest.mark.parametrize("size", ["desktop"])
def test_review_keeps_each_rounds_verdicts_to_its_own_candidate(ui, tmp_path, size):
    _standin(ui["runs"])
    page = _page(ui, tmp_path, size, f"/#run/{RUN}/review")
    try:
        page.js(OPEN)
        r2 = page.js(VISIBLE + """
            const p = document.getElementById('panel-review'), c = p.querySelector(':scope > [data-part=review-checklist]');
            return {title: p.querySelector('.cand-title').dataset.state, text: p.innerText,
                    picks: [[c.dataset.candidate, p.querySelector('.cand-title').dataset.state],
                            ...[...p.querySelectorAll('[data-part=earlier-round]')].map(b => [b.id, b.dataset.state])],
                    blocks: c.querySelectorAll('[data-part=review-check][data-state=failed]').length,
                    reviewRows: c.querySelectorAll('[data-part=review-check]').length,
                    // What the run did not reach: said in the summary without opening anything.
                    notReached: vis(p.querySelector('[data-part=review-summary] [data-row=reviews] dd'))
                      && p.querySelector('[data-row=reviews] dd').innerText === 'Not run: the run stopped'
                      && !!c.querySelector('[data-key=not-reached]'),
                    steps: [...c.querySelectorAll('[data-part=not-reached]')].map(r => r.dataset.key),
                    finalReached: (c.querySelector('[data-part=final-checks]') || {dataset: {}}).dataset.reached};""")
        _shot(page, f"standin-review-round2-{size}.png")
        page.js(ROUND1)
        r1 = page.js(VISIBLE + """
            const r = document.getElementById('cand-r1-candidate-a'), c = r.querySelector('[data-part=review-checklist]');
            const rows = [...c.querySelectorAll('[data-part=review-check][data-state=failed]')];
            return {title: r.dataset.state,
                    cards: rows.map(x => ({role: x.dataset.key,
                      findings: vis(x.querySelector('.ck-line')) ? x.querySelector('.ck-line').innerText : '',
                      witness: x.dataset.witness, witnessText: x.querySelector('.ck-line').innerText,
                      witnessVisible: vis(x.querySelector('.ck-line')),
                      // The whole block card, one "Details" away.
                      card: !!x.querySelector('.ck-body [data-part=finding] [data-part=blocking-findings]')})),
                    reviewRows: [...c.querySelectorAll('[data-part=review-check]')].map(x => x.dataset.key),
                    wide: document.getElementById('chat').scrollWidth, win: document.getElementById('chat').clientWidth};""")
        page.js("document.getElementById('cand-r1-candidate-a').scrollIntoView({block: 'start'}); return 1")
        _shot(page, f"standin-review-round1-findings-{size}.png")
        assert page.errors == [], page.errors
    finally:
        page.close()
    # Round 2: interrupted, not "being checked"; round 1's verdicts are not its.
    assert r2["title"] == "interrupted", r2
    assert dict(r2["picks"]) == {"r2:candidate-a": "interrupted", "cand-r1-candidate-a": "failed_check"}
    assert r2["blocks"] == 0 and r2["reviewRows"] == 0
    assert r2["notReached"] and r2["finalReached"] == "false"
    # The steps it did not get, as the shared execution model says them.
    assert "not_reached" in r2["steps"] and set(r2["steps"]) <= {"interrupted", "not_reached", "skipped"}
    assert "F-SEC" not in r2["text"] and "F-ARCH" not in r2["text"]
    # Round 1: both blocks, each one's main finding and its witness's outcome
    # in its line without opening anything, kept apart; the card in Details.
    assert r1["title"] == "failed_check"
    by = {c["role"]: c for c in r1["cards"]}
    assert set(by) == {"security_reviewer", "architecture_reviewer"}
    assert "F-SEC" in by["security_reviewer"]["findings"] and "F-ARCH" in by["architecture_reviewer"]["findings"]
    assert by["security_reviewer"]["witness"] == "reproduced"
    assert by["architecture_reviewer"]["witness"] == "inconclusive"
    assert all(c["witnessVisible"] and c["card"] for c in r1["cards"])
    assert "witness reproduced" in by["security_reviewer"]["witnessText"]
    assert "witness inconclusive" in by["architecture_reviewer"]["witnessText"]
    assert "reproduced" not in by["architecture_reviewer"]["witnessText"]
    assert sorted(r1["reviewRows"]) == ["architecture_reviewer", "security_reviewer"]
    # Nothing in the findings widens the page (long test ids and paths wrap).
    assert r1["wide"] <= r1["win"] + 1, r1


# A reviewer's witness that passed is shown as witness_passed, with a line different
# from the reproduced one and never as reproduced.
def test_a_witness_that_passed_is_not_shown_as_reproduced(ui, tmp_path):
    _standin(ui["runs"], arch_witness="witness_passed")
    page = _page(ui, tmp_path, "desktop", f"/#run/{RUN}/review")
    try:
        page.js(OPEN)
        page.js(ROUND1)
        got = page.js("""return Object.fromEntries([...document.querySelectorAll('#cand-r1-candidate-a [data-part=review-check][data-state=failed]')]
            .map(c => [c.dataset.key, [c.dataset.witness, c.querySelector('.ck-line').innerText,
                                       c.querySelector('[data-part=witness]').dataset.witness, c.querySelector('[data-part=witness]').innerText]]))""")
        assert page.errors == [], page.errors
    finally:
        page.close()
    assert got["architecture_reviewer"][0] == got["architecture_reviewer"][2] == "witness_passed"
    assert got["security_reviewer"][0] == got["security_reviewer"][2] == "reproduced"
    assert len({got["architecture_reviewer"][1], got["security_reviewer"][1]}) == 2
    assert "reproduced in a clean copy" not in got["architecture_reviewer"][1]
    assert not got["architecture_reviewer"][3].startswith("Witness reproduced")


# A builder report shows its first paragraph in place and the rest formatted one click
# away, renders the agent's HTML as text, and Review says the model-family explanation
# once.
@pytest.mark.parametrize("size", ["desktop"])
def test_reports_are_readable_safe_and_said_once(ui, tmp_path, size):
    _standin(ui["runs"])
    page = _page(ui, tmp_path, size, f"/#run/{RUN}/files")
    try:
        page.js(OPEN)
        # Round 1's builder report: with its own diff, under Files' earlier candidates.
        page.js("const d = await until(() => document.getElementById('ec-r1-candidate-a'), 30000); d.open = true;"
                " await until(() => d.querySelector('[data-part=what-changed]'), 30000); return 1")
        got = page.js(VISIBLE + """
            const p = document.getElementById('panel-files');
            const rep = document.querySelector('#ec-r1-candidate-a [data-part=what-changed]');
            const more = rep.querySelector('[data-part=report-more]');
            const before = {lead: vis(rep.querySelector('[data-part=report-lead]')), open: more.open,
                            height: rep.getBoundingClientRect().height};
            more.open = true;
            await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
            const md = more.querySelector('.md');
            const after = {lists: md.querySelectorAll('ul li').length, nested: md.querySelectorAll('ul ul li').length,
                           code: md.querySelectorAll('code').length, pre: md.querySelectorAll('pre').length,
                           heads: md.querySelectorAll('h3,h4,h5').length,
                           text: more.innerText, height: rep.getBoundingClientRect().height};
            const injected = {img: document.querySelectorAll('#panel-files img').length,
                              bold: !!document.getElementById('injected-bold'),
                              scripts: [...document.querySelectorAll('#panel-files script')].length,
                              pwned: window.__pwned || null};
            // Every expansion of Review open: the model-family explanation is said once.
            selectTab('review');
            const rv = document.getElementById('panel-review');
            rv.querySelector('[data-part=earlier-rounds]').open = true;
            rv.querySelectorAll('[data-part=earlier-round]').forEach(d => { d._fill(); d.open = true; });
            rv.querySelectorAll('details').forEach(d => { d.open = true; });
            await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
            const all = rv.innerText;
            const count = s => all.split(s).length - 1;
            return {before, after, injected, family: rv.querySelectorAll('[data-part=model-family]').length,
                    told: count('not told who built'), judgement: count('judgement. Reviewers'),
                    wide: document.documentElement.scrollWidth, win: innerWidth};""")
        _shot(page, f"standin-report-open-{size}.png", full=True, width=SIZES[size][0])
        assert page.errors == [], page.errors
    finally:
        page.close()
    b, a, inj = got["before"], got["after"], got["injected"]
    # In place: the first paragraph; the rest one click away, then formatted.
    assert b["lead"] and b["open"] is False and a["height"] > b["height"] * 2
    assert a["lists"] >= 4 and a["nested"] == 2 and a["code"] >= 3 and a["pre"] == 1 and a["heads"] == 1
    # The agent's HTML is text: no element made from it, nothing ran.
    assert inj == {"img": 0, "bold": False, "scripts": 0, "pwned": None}
    assert "<img src=x onerror=" in a["text"], a["text"][a["text"].find("A note"):][:300]
    assert got["family"] == 1 and got["told"] == 1 and got["judgement"] == 1
    assert got["wide"] <= got["win"] + 1
