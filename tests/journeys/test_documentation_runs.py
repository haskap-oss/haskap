# tests/journeys/test_documentation_runs.py
# Purpose: Checks the Documentation role in real sandboxed runs with stand-in agents
#   (tests/support/standin.py), started through the server calls the setup page makes.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Three runs, made once for the module. "docs": an Implementation whose task
# asks for its documentation; the rule holds, the role runs after the builder
# and before Haskap's tests and the reviews, Haskap's link check finds a link to
# a missing file and gives the role its one correction turn, and the corrected
# README is in the candidate the reviewers (of another family than the builder's
# and the role's) examine. "plain": the same change without that ask; the rule
# does not hold, which is recorded, and no documentation call is made.
# "stopped": the "docs" lane stopped while its reviewers work, then resumed; the
# role's finished call is taken up from the record and not asked again. The
# models are scripted (the Documentation stand-in writes one broken link on
# purpose).

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest

from harness.runtime import confine, sandbox
from tests.support.shots import shots_dir

ROOT = Path(__file__).resolve().parents[2]
CAN, WHY = sandbox.available()
pytestmark = [pytest.mark.slow,
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]
XDG = ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME")
STACK = ["implement", "independent-review"]
ASKS = "Count a partial last page and update its documentation"


# Module-scoped fixture: the stand-in UI with the stand-in GitHub selected and the
# "docs", "plain" and "stopped" runs made through demo_walkthrough's helpers.
# Returns: The UI dict plus "runs" (run ids by lane) and "env" (the XDG directories in
#   use).
# Side effects: Stops runs and the server and removes the switch directory afterwards.
@pytest.fixture(scope="module")
def runs(tmp_path_factory):
    import sys

    from harness.github import auth
    from harness.github import client as gh_client
    from harness.ui import reader
    from tests.support import standin

    sys.path.insert(0, str(ROOT / "scripts"))
    import demo_walkthrough

    data = tmp_path_factory.mktemp("documentation")
    switches = standin.switches_dir("documentation", data.name)
    with pytest.MonkeyPatch.context() as mp:
        for name in (*XDG, "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "OPENHANDS_SUPPRESS_BANNER"):
            mp.setenv(name, os.environ.get(name, ""))
        mp.setattr(gh_client, "urllib_transport", gh_client.urllib_transport)
        ui = standin.start_ui(data, switches)
        ui["switches"] = switches
        state = ui["state"]
        env = {k: os.environ[k] for k in XDG}
        try:
            auth.save_token(standin.TOKEN)
            assert state.github_select(standin.FULL)["ok"]

            # Starts a conversation for objective and runs it to the end with one
            # builder.
            # Returns: The run id.
            def lane(objective, rid):
                conv = demo_walkthrough._conversation(state, objective, rid)
                return demo_walkthrough._run(state, conv, rid, builders=1, stack=STACK)

            # Starts a run with the review hold switch on, waits until the security
            # reviewer has started, stops the run and waits for its process to end.
            # Returns: The run id.
            # Side effects: Removes the switch files it turned on.
            def stopped_in_review(objective, rid):
                conv = demo_walkthrough._conversation(state, objective, rid)
                on = demo_walkthrough._switched(ui, conv, "review-hold")
                try:
                    run_id = demo_walkthrough._run(state, conv, rid, builders=1, stack=STACK,
                                                   until_running=True)
                    run_dir = state.runs_root / run_id
                    demo_walkthrough._wait(lambda: any(
                        '"event": "role_started"' in ln and '"security_reviewer"' in ln
                        for ln in (run_dir / "audit.jsonl").read_text().splitlines()),
                        "the review")
                    state.stop_run(run_id)
                    demo_walkthrough._wait(lambda: not reader.live_view(run_dir)["running"],
                                           "the stop")
                    state.started[run_id].process.wait(timeout=300)
                    return run_id
                finally:
                    for path in on:
                        path.unlink()

            out = {"docs": lane(ASKS, "req-doc-asks"),
                   "plain": lane("Count a partial last page", "req-doc-plain"),
                   "stopped": stopped_in_review(ASKS, "req-doc-stopped")}
            yield {**ui, "runs": out, "env": env}
        finally:
            standin.stop_runs(ui)
            ui["httpd"].shutdown()
            ui["httpd"].server_close()
            shutil.rmtree(switches, ignore_errors=True)


# Function-scoped fixture: the module's runs with this test's environment pointed at
# their XDG directories.
@pytest.fixture
def run(runs, monkeypatch):
    for k, v in runs["env"].items():
        monkeypatch.setenv(k, v)
    return runs


# Returns: The rows of run_dir/audit.jsonl.
def _records(run_dir: Path) -> list[dict]:
    return [json.loads(x) for x in (run_dir / "audit.jsonl").read_text().splitlines() if x.strip()]


# Returns: The records whose event is name.
def _events(recs, name):
    return [r for r in recs if r.get("event") == name]


# In the "docs" run the rule holds because the task asks, the role's broken link is sent
# back once and corrected, the update comes before the tests and every review, the
# reviewers are of another family, and the candidate holds the corrected README.
def test_the_rule_holds_and_the_documentation_runs_before_the_tests_and_reviews(run):
    run_dir = run["state"].runs_root / run["runs"]["docs"]
    recs = _records(run_dir)
    [rule] = _events(recs, "documentation_rule")
    assert rule["applies"] and [r["clause"] for r in rule["reasons"]] == ["task_asks"], rule
    [upd] = _events(recs, "documentation_update")
    assert upd["outcome"] == "updated" and upd["files"] == ["README.md"], upd
    # Haskap's own check found the link to a file that is not there; one turn
    # corrected it; what it records is the check after that turn.
    assert upd["corrected"] and upd["links"]["checked"] == 2 and upd["links"]["broken"] == []
    assert [b["target"] for b in upd["sent_back"]] == ["src/pagination.py"], upd["sent_back"]
    assert (upd["model"], upd["route"], upd["family"]) == (
        "anthropic/claude-sonnet-5", "anthropic", "anthropic"), upd
    doc_calls = [e for e in _events(recs, "role_started") if e.get("role") == "documentation"]
    assert len(doc_calls) == 2 and all(e.get("stage") == "document" for e in doc_calls)
    # Before the tests and before every review: the candidate they see holds it.
    [build] = _events(recs, "build")
    assert "README.md" in build["files"], build["files"]
    first_review = min(e["ts"] for e in _events(recs, "role_started")
                       if e.get("role") in ("security_reviewer", "architecture_reviewer"))
    assert upd["ts"] < first_review
    tests = [e for e in _events(recs, "check_started") if e.get("check") == "tests"]
    assert tests and upd["ts"] < tests[0]["ts"]
    # Independence: the reviewers are of neither the builder's family nor the role's.
    verdicts = _events(recs, "verdict")
    assert verdicts and all(v["family"] not in ("anthropic", "") for v in verdicts), \
        [(v["model"], v["family"]) for v in verdicts]
    assert [e for e in _events(recs, "ticket_outcome")][-1]["status"] == "awaiting_approval"
    # The candidate's README is the corrected one.
    assert "[source](src/paginate.py)" in _candidate_file(run_dir, "README.md")


# Returns: The text of rel at the last recorded candidate's commit, read with git show
#   from the run's working copy.
# Errors: subprocess.CalledProcessError when git fails.
def _candidate_file(run_dir: Path, rel: str) -> str:
    import subprocess

    from harness.runtime import workcopy_state

    rec = workcopy_state.recorded(run_dir)
    cand = [c for c in rec["candidates"] if c.get("commit")][-1]
    return subprocess.run(["git", "show", f"{cand['commit']}:{rel}"], cwd=rec["copy"]["path"],
                          check=True, capture_output=True, text=True).stdout


# In the "plain" run the rule is recorded as not applying (private code) and no
# documentation call is made.
def test_when_the_rule_does_not_hold_it_is_recorded_and_nothing_is_asked(run):
    recs = _records(run["state"].runs_root / run["runs"]["plain"])
    [rule] = _events(recs, "documentation_rule")
    assert not rule["applies"] and rule["reasons"] == [] and "private code" in rule["detail"]
    assert set(rule["files"]) == {"src/paginate.py", "test_paginate.py"}
    assert not _events(recs, "documentation_update")
    assert not [e for e in _events(recs, "role_started") if e.get("role") == "documentation"]
    assert [e for e in _events(recs, "ticket_outcome")][-1]["status"] == "awaiting_approval"


# The Graph draws a completed Documentation card with its model, its first call as an
# attempt sent back by the link check, and a conditional, not completed card in the
# "plain" run.
def test_the_graph_and_activity_show_the_documentation_role_and_what_it_did(run):
    from harness.ui import run_graph

    g = run_graph.build(run["state"].runs_root / run["runs"]["docs"])
    node = next(n for n in g["nodes"] if n["id"] == "agent:documentation")
    assert node["state"] == "completed" and node["label"] == "Documentation", node
    assert (node["model"] or {}).get("ref") == "anthropic/claude-sonnet-5", node["model"]
    row = next(r for r in g["rows"] if r["id"] == node["row"])
    assert row["label"] == "Documentation"
    # Its first call, sent back once by Haskap's link check, is drawn as that.
    [att] = [n for n in g["nodes"] if n["kind"] == "attempt" and n.get("role") == "documentation"]
    assert att["cause"] == "sent back by Haskap's link check" and "src/pagination.py" in att["detail"]
    plain = run_graph.build(run["state"].runs_root / run["runs"]["plain"])
    pn = next(n for n in plain["nodes"] if n["id"] == "agent:documentation")
    assert pn["state"] != "completed" and pn.get("conditional"), pn


# Resuming the "stopped" run takes the finished documentation update up with the same
# inputs, replays the role without dispatching a call, and reaches approval.
def test_a_resume_takes_up_the_finished_documentation_and_asks_nothing_again(run):
    from harness.ui import reader

    state = run["state"]
    old = run["runs"]["stopped"]
    before = _records(state.runs_root / old)
    [upd] = _events(before, "documentation_update")
    assert upd["outcome"] == "updated" and not _events(before, "verdict")
    started = state.resume_run(old, "req-doc-resume")
    assert started.get("started"), started
    new_dir = state.runs_root / started["run_id"]
    import demo_walkthrough

    demo_walkthrough._wait(lambda: (new_dir / "audit.jsonl").exists()
                           and not reader.live_view(new_dir)["running"], "the resume")
    recs = _records(new_dir)
    [again] = _events(recs, "documentation_update")
    assert again["outcome"] == "taken_up" and again["files"] == ["README.md"], again
    assert again["inputs_sha"] == upd["inputs_sha"]
    ended = [e for e in _events(recs, "role_ended") if e.get("role") == "documentation"]
    assert ended and {e["outcome"] for e in ended} == {"replayed"}, ended
    assert not [e for e in _events(recs, "call_dispatched") if e.get("stage") == "document"]
    [build] = _events(recs, "build")
    assert "README.md" in build["files"]
    assert [e for e in _events(recs, "ticket_outcome")][-1]["status"] == "awaiting_approval"


# Each run records an advisory authoring check (harness.decide.authoring) of its changed
# Python files with no findings, and the run is not stopped.
def test_the_authoring_policy_is_checked_by_code_and_recorded_as_advice(run):
    for lane in ("docs", "plain"):
        recs = _records(run["state"].runs_root / run["runs"][lane])
        [ac] = _events(recs, "authoring_check")
        assert ac["advisory"] is True and "src/paginate.py" in ac["checked"], ac
        assert ac["findings"] == [], ac
        assert [e for e in _events(recs, "ticket_outcome")][-1]["status"] == "awaiting_approval"


# In Chrome the Graph shows the Documentation card with its model, and the 300-DPI PNG
# export holds it with the right pHYs chunk. HASKAP_TEST_SHOTS keeps a screenshot and
# the export.
def test_the_run_graph_draws_the_documentation_role_and_exports_it(run, tmp_path):
    import base64
    import struct
    import time

    from tests.support import signin
    from tests.support.browser import CHROME, Page
    from tests.ui.test_graph_modal import _png_chunks

    if CHROME is None:
        pytest.skip("no headless Chrome here")
    rid = run["runs"]["docs"]
    page = Page(tmp_path / f"chrome-{time.monotonic_ns()}", width=1440, height=960)
    try:
        signin.open_signed_in(page, run, f"/#run/{rid}/graph")
        page.js("await until(() => document.querySelector('#panel-graph .g-node[data-node=\"agent:documentation\"]'),"
                " 30000); await document.fonts.ready; await new Promise(r => setTimeout(r, 400)); return 1",
                timeout=60)
        card = page.js("""const n = document.querySelector('#panel-graph .g-node[data-node="agent:documentation"]');
            return {text: n.textContent, state: n.dataset.state || n.getAttribute('data-state') || ''}""")
        shots = shots_dir("documentation-runs")
        if shots:
            Path(shots).mkdir(parents=True, exist_ok=True)
            page.js("document.querySelector('#tab-graph').scrollIntoView({block: 'start'}); return 1")
            time.sleep(0.3)
            page.shot(Path(shots) / "run-graph-documentation-desktop-standin.png")
        meta = page.js(f"""const r = await HaskapGraph.exportPng({json.dumps(rid)}, {{download: false}});
            const b = new Uint8Array(await r.blob.arrayBuffer()); let s = '';
            for (let i = 0; i < b.length; i += 0x8000) s += String.fromCharCode.apply(null, b.subarray(i, i + 0x8000));
            delete r.blob; r.png = btoa(s); return r""", timeout=120)
        assert page.errors == [], page.errors
    finally:
        page.close()
    png = base64.b64decode(meta.pop("png"))
    assert "Documentation" in card["text"] and "Claude Sonnet 5" in card["text"], card
    assert meta["texts"]["agent:documentation"][0] == "Documentation", meta["texts"]
    assert [d for k, d, _ in _png_chunks(png) if k == b"pHYs"] == [struct.pack(">IIB", 11811, 11811, 1)]
    if (keep := shots_dir("documentation-runs")) is not None:
        (keep / "run-graph-documentation-export-300dpi-standin.png").write_bytes(png)


# Haskap ran the README's safe command in the run's sandbox and recorded its exit code
# and output, did not run the command that needs the network, and Activity says so in
# one line.
def test_haskap_runs_the_safe_example_in_the_runs_sandbox_and_never_the_other(run):
    from harness.ui import reader

    run_dir = run["state"].runs_root / run["runs"]["docs"]
    [upd] = _events(_records(run_dir), "documentation_update")
    ex = upd["examples"]
    items = {i["text"]: i for i in ex["items"]}
    safe = items["grep -c 'def total_pages' src/paginate.py"]
    assert (safe["class"], safe["result"], safe["exit_code"], safe["excerpt"]) == (
        "safe", "passed", 0, "1"), safe
    other = items["pip install widgets"]
    assert (other["class"], other["result"], other["exit_code"]) == (
        "external_access", "not_executed", None), other
    assert ex["not_executed_by_class"] == {"external_access": 1} and ex["executed"] == 1
    # Not sent back for it: the one correction turn was the broken link's.
    assert all(b.get("check") != "example" for b in upd["sent_back"])
    said = [r["what"] for r in reader.activity(reader.read_audit(run_dir), [], limit=10_000)
            if r["event"] == "documentation_update"]
    assert said == [("Documentation updated README.md; Haskap checked 2 links and 0 file "
                     "references; Haskap ran 1 of 2 commands (1 passed); not executed: "
                     "1 external access; not run but checked: 1 by syntax; "
                     "after one correction turn")], said


# In Chrome, Activity shows the line that says what Haskap ran and what it did not.
# HASKAP_TEST_SHOTS keeps a screenshot.
def test_the_activity_page_says_what_haskap_ran_and_what_it_did_not(run, tmp_path):
    import time

    from tests.support import signin
    from tests.support.browser import CHROME, Page

    if CHROME is None:
        pytest.skip("no headless Chrome here")
    rid = run["runs"]["docs"]
    page = Page(tmp_path / f"chrome-{time.monotonic_ns()}", width=1440, height=960)
    try:
        signin.open_signed_in(page, run, f"/#run/{rid}/activity")
        text = page.js("""await until(() => [...document.querySelectorAll('#panel-activity li.tl')]
              .find(l => l.innerText.includes('Haskap ran')), 30000);
            const l = [...document.querySelectorAll('#panel-activity li.tl')]
              .find(l => l.innerText.includes('Haskap ran'));
            l.scrollIntoView({block: 'center'}); return l.innerText""", timeout=60)
        shots = shots_dir("documentation-runs")
        if shots:
            Path(shots).mkdir(parents=True, exist_ok=True)
            time.sleep(0.3)
            page.shot(Path(shots) / "run-activity-documentation-examples-desktop-standin.png")
        assert page.errors == [], page.errors
    finally:
        page.close()
    assert "Haskap ran 1 of 2 commands (1 passed)" in text and "1 external access" in text, text
