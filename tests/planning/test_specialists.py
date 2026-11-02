# tests/planning/test_specialists.py
# Purpose: Checks the specialist roles end to end: the test engineer's commit rule, the browser
#   sandbox boundary, browser acceptance with one repair, Test in a browser's appearance option
#   and the research investigation.
# Used by: pytest (scripts/run_tests.py collects it); its helpers `_need_browser`, `_ready_task`
#   and `_run` are also imported by tests/planning/test_browser_value.py and 23 other test
#   modules.
# The specialists run for real: a sandboxed run, the browser broker, a headless Chrome in a
# network-less sandbox, and scripted models (tests/support/standin.py). Nothing leaves the
# machine. Each journey checks what executes, not what a page says: browser evidence that
# reproduces without the model, a blocking failure that sends the candidate back for one
# bounded repair, screenshots that reach the vision request, a report written from the
# records, and a test engineer whose commit may add tests and nothing else.

from __future__ import annotations

import hashlib
import json
import os
import shutil
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar

import pytest

from harness.specialists import browser, launch, runners

ROOT = Path(__file__).resolve().parents[2]


# Skips the test when this computer lacks bubblewrap, Chrome or Playwright, or fails it when
# HASKAP_BROWSER_TESTS is "required".
def _need_browser():
    from harness.runtime import exec_hosts

    missing = {"bubblewrap", "chrome", "playwright"} - exec_hosts.local_capabilities()
    if missing:
        if os.environ.get("HASKAP_BROWSER_TESTS") == "required":
            pytest.fail(f"this computer lacks {', '.join(sorted(missing))}")
        pytest.skip(f"this computer lacks {', '.join(sorted(missing))} for the browser roles")


# --------------------------------------------------------------- the test engineer

# check_test_commit accepts a commit that only adds test files and names the reason otherwise
# (a non-test file added, an existing file changed, no test file added).
@pytest.mark.parametrize(("added", "changed", "says"), [
    (["tests/test_new.py"], [], ""),
    (["tests/test_new.py", "src/helper.py"], [], "not tests"),
    (["tests/test_new.py"], ["src/paginate.py"], "changes existing files"),
    (["tests/test_new.py"], ["test_paginate.py"], "changes existing files"),
    ([], [], "adds no test file"),
])
def test_a_test_engineer_commit_may_add_tests_and_nothing_else(added, changed, says):
    why = runners.check_test_commit(added, changed)
    assert (says in why) if says else why == "", why


# --------------------------------------------------------------- the boundary

# HTTP handler on this computer's loopback that records every path requested in `hits` and
# answers "reached"; a hit means the sandboxed browser got out.
class _Probe(BaseHTTPRequestHandler):
    hits: ClassVar[list] = []

    # Records the request path and answers 200 "reached".
    def do_GET(self):
        _Probe.hits.append(self.path)
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"reached")

    # Silences the server's request log.
    def log_message(self, *a):
        return


# The sandbox serves the application on a kernel-ephemeral port in its own network namespace
# (browser_worker._free_port binds 127.0.0.1:0). A probe bound to 127.0.0.1:0 draws from the SAME
# ephemeral range on the host, so the two can land on the same number; the sandboxed fetch to
# 127.0.0.1:{that number} then reaches the application on the sandbox's own loopback and reads
# "reached" even though nothing escaped to the host (_Probe.hits stays empty). Binding the probe
# BELOW the ephemeral range makes a collision with the app's port impossible: nothing listens on
# that port inside the sandbox, so the fetch is refused — the boundary this test asserts. Scanning
# for a free port (not retrying the assertion) just finds a usable setup port under contention.
def _probe_below_ephemeral() -> ThreadingHTTPServer:
    try:
        lo = int(Path("/proc/sys/net/ipv4/ip_local_port_range").read_text().split()[0])
    except (OSError, ValueError, IndexError):
        lo = 32768
    for p in range(lo - 1, 1024, -1):
        try:
            return ThreadingHTTPServer(("127.0.0.1", p), _Probe)
        except OSError:
            continue
    raise RuntimeError("no free loopback port below the ephemeral range for the probe")


# A page that tries this computer's own services and the internet reaches neither: the sandbox
# has no network but its loopback, and the request filter records both attempts as blocked.
@pytest.mark.browser
def test_the_browser_reaches_its_application_and_nothing_else(tmp_path):
    _need_browser()
    host = _probe_below_ephemeral()
    threading.Thread(target=host.serve_forever, daemon=True).start()
    port = host.server_address[1]
    site = tmp_path / "site"
    site.mkdir()
    (site / "index.html").write_text(f"""<!doctype html><title>probe</title>
<p id="out">waiting</p><script>
const out = [];
Promise.allSettled([fetch('http://127.0.0.1:{port}/from-the-sandbox'), fetch('https://example.com/')])
  .then(rs => {{ document.getElementById('out').textContent =
    rs.map(r => r.status === 'fulfilled' ? 'reached' : 'blocked').join(','); }});
</script>""")
    s = browser.open_session(site, tmp_path / "art", launch.resolve(site, None, base=True))
    try:
        s.request({"op": "goto", "path": "/"})
        s.request({"op": "wait_for", "selector": "#out:not(:has-text('waiting'))"})
        shown = s.request({"op": "read", "selector": "#out"})["result"]
    finally:
        rec = s.close()
        host.shutdown()
    assert shown == "blocked,blocked", shown
    assert _Probe.hits == [], "a request from the sandboxed page reached this computer"
    assert any("example.com" in u for u in rec["blocked"]) and any(str(port) in u for u in rec["blocked"])


# A failed browser assertion is recorded with its steps and trace, and replaying the recorded
# steps without a model fails the same way.
@pytest.mark.browser
def test_a_failure_is_replayed_without_the_model_and_reproduces(tmp_path):
    _need_browser()
    site = tmp_path / "site"
    site.mkdir()
    (site / "index.html").write_text('<p id="n">0</p><button id="b" onclick="">Add</button>')
    app = launch.resolve(site, None, base=True)
    s = browser.open_session(site, tmp_path / "first", app)
    for a in ({"op": "goto", "path": "/"}, {"op": "click", "selector": "#b"},
              {"op": "assert_text", "selector": "#n", "text": "1"}):
        s.request(a)
    first = s.close()
    steps = json.loads((tmp_path / "first" / "steps.json").read_text())
    again = runners.replay(site, tmp_path / "again", app, steps)
    assert [a["passed"] for a in first["assertions"]] == [False]
    assert [a["passed"] for a in again["assertions"]] == [False], "the same failure, without a model"
    assert (tmp_path / "first" / "trace.zip").stat().st_size > 0


# --------------------------------------------------------------- the journeys

# Provides the real UI and real sandboxed runs on the web-app stand-in scenario, signed in to
# the stand-in GitHub with its repository selected; skips without a browser sandbox.
# Side effects: shuts the server down, ends its runs and removes the switches directory after
#   the test; the listed environment variables and the GitHub transport are restored.
@pytest.fixture
def web(tmp_path, monkeypatch):
    _need_browser()
    from harness.github import auth
    from harness.github import client as gh_client
    from tests.support import standin

    for name in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "ANTHROPIC_API_KEY",
                 "OPENAI_API_KEY", "OPENHANDS_SUPPRESS_BANNER", "HASKAP_JOURNEY_BARE",
                 "HASKAP_JOURNEY_HOLD", "HASKAP_JOURNEY_BLOCK", "HASKAP_JOURNEY_SPEC_HOLD",
                 "HASKAP_JOURNEY_SPEC_FAIL", "HASKAP_JOURNEY_AUTH_FAIL",
                 "HASKAP_JOURNEY_PUBLISH_FAIL", "HASKAP_DEMO_CAREFUL", "HASKAP_DEMO_LARGE"):
        monkeypatch.setenv(name, os.environ.get(name, ""))
    monkeypatch.setattr(gh_client, "urllib_transport", gh_client.urllib_transport)
    switches = standin.switches_dir("web", tmp_path.name)
    ui = standin.start_ui(tmp_path, switches, scenario="webapp")
    auth.save_token(standin.TOKEN)
    assert ui["state"].github_select(standin.FULL)["ok"]
    yield ui
    ui["httpd"].shutdown()
    ui["httpd"].server_close()
    standin.end_runs(ui)
    shutil.rmtree(switches, ignore_errors=True)


# Opens a conversation on `text` through the server state and waits (up to about 5 minutes)
# for the Task Planner's answer.
# Returns: the ready ticket's file name.
def _ready_task(st, text: str) -> str:
    from harness.decide import spec_session

    _, s = st.open_conversation(text, "trial", "req-" + hashlib.sha1(text.encode()).hexdigest()[:8])
    sid = s["session_id"]
    for _ in range(1500):
        v = st.session_view(spec_session.load(st.tickets_root, sid))
        if not v["in_flight"] and v["turns"] and v["turns"][-1]["who"] != "human":
            break
        time.sleep(0.2)
    assert v["status"] == "ready", v["turns"]
    return Path(v["ticket_path"]).name


# Sets up and starts a trial-mode run of the stack `ids` on `ticket` with the allowance
# approved, then waits (up to about 15 minutes) for it to finish.
# Inputs: edit, when given, is called with the setup parameters before the workflow check.
# Returns: (run directory, audit events). Asserts the post-run checks found nothing beyond the
#   stand-in's missing proxy log.
def _run(st, ticket: str, ids: list[str], edit=None) -> tuple[Path, list[dict]]:
    from harness.ui import reader

    setup = st.setup(stack=list(ids))
    assert setup["ok"], setup
    params = setup["parameters"]
    # The team from the saved profiles, every role on an API key: the
    # allowance approved, as the setup page asks before Start, within the
    # trial mode's ceiling and rounds (the mode these runs start in).
    from harness.config import load_config

    trial = load_config(ROOT / "config/pipeline.yaml", mode="trial")
    params["run_usd"] = trial.budget.run_usd
    if "max_rounds" in params:                  # a change has rounds; a report has none
        params["max_rounds"] = trial.max_rounds
    params["allowance_approved"] = True
    if edit:
        edit(params)
    checked = st.workflow_check(parameters=params, mode="trial", version=4)
    assert checked["ok"], [(p["path"], p["message"]) for p in checked["problems"]]
    run = st.start_run(ticket_path=ticket, mode="trial", workflow=checked["definition"],
                       request_id=f"req-{ids[0]}-{time.time_ns()}")
    run_dir = st.runs_root / run["run_id"]
    for _ in range(4500):
        if (run_dir / "audit.jsonl").exists() and not reader.live_view(run_dir)["running"]:
            break
        time.sleep(0.2)
    events = [json.loads(line) for line in (run_dir / "audit.jsonl").read_text().splitlines()]
    violations = {v["invariant"] for e in events if e["event"] == "postrun_failed"
                  for v in e["violations"]}
    # The stand-in model answers without the egress proxy, as in every
    # stand-in run (tests/journeys/test_end_to_end.py); nothing else may be wrong.
    assert violations <= {"proxy-log-missing"}, violations
    return run_dir, events


# With the test engineer in the team, a page failing browser acceptance blocks the first round,
# is repaired once and passes on the new revision, which is the candidate offered for approval.
# Builders get the browser contract (`engine.BROWSER_UI_BRIEF`); the web stand-in builder tells
# a revision only by the revision heading (`prompts.REPAIR_HEADING`), never by the contract.
@pytest.mark.browser
def test_a_web_feature_failing_browser_acceptance_is_repaired_once_and_rechecked(web):
    from harness.agents import prompts
    from harness.specialists import engine, review_evidence

    st = web["state"]
    ticket = _ready_task(st, "The counter's Add one button adds two")
    run_dir, events = _run(st, ticket, ["prepare", "test-design", "implement", "browser-validation",
                                        "independent-review"])
    checks = [e for e in events if e["event"] == "specialist_checked"]
    statuses = [e for e in events if e["event"] == "candidate_statuses"]
    outcome = next(e for e in events if e["event"] == "ticket_outcome")

    # First round: the page did not show the count. The harness's assertion failed, the recorded
    # steps failed again without the model, and only then did it block.
    first = checks[0]
    assert first["round"] == 1 and first["outcome"] == "failed" and first["reproduced"]
    assert first["blocking"] and first["authority"] == "blocking"
    assert first["assertions"][0]["expected"] == "1" and first["assertions"][0]["actual"] == "0"
    assert statuses[0]["statuses"][0]["state"] == "failed_check"
    assert "browser acceptance" in statuses[0]["statuses"][0]["reasons"][0]
    art = run_dir / first["artifacts"]
    for f in ("trace.zip", "steps.json", "console.log", "replay/steps.json"):
        assert (art / f).exists(), f
    assert any(p.suffix == ".png" for p in (art / "screenshots").iterdir())

    # The second round is the one repair: checked again on its own revision, passed.
    second = checks[1]
    assert second["round"] == 2 and second["outcome"] == "passed" and not second["blocking"]
    assert second["revision"] != first["revision"], "a new candidate is checked again"
    assert statuses[1]["statuses"][0]["state"] == "eligible"
    assert outcome["status"] == "awaiting_approval" and outcome["rounds_used"] == 2

    # The second round's builder was told why, from the record.
    spans = [json.loads(line) for line in (run_dir / "spans.jsonl").read_text().splitlines()]
    r2 = next(s for s in spans if s.get("stage") == "build" and s.get("round") == 2 and s.get("prompt"))
    assert "browser acceptance: 1 of 1 assertions failed" in r2["prompt"]
    # Both rounds' builders are given the contract; only the revision's task carries the revision
    # heading (the first round failed with the contract in its task, so the contract's words are
    # not what the stand-in repairs on).
    builds = {s["round"]: s["prompt"] for s in spans if s.get("stage") == "build" and s.get("prompt")}
    assert set(builds) == {1, 2} and all(engine.BROWSER_UI_BRIEF in p for p in builds.values())
    assert prompts.REPAIR_HEADING not in builds[1] and prompts.REPAIR_HEADING in builds[2]
    # The reviewers of the repaired candidate are given Haskap's browser results on it, every
    # assertion held.
    reviews = [s["prompt"] for s in spans if s.get("stage") == "review" and s.get("round") == 2
               and s.get("prompt")]
    assert reviews, sorted({str(s.get("stage")) for s in spans})
    for p in reviews:
        section = p[p.index(review_evidence.HEAD):p.index(review_evidence.END)]
        assert "Outcome: PASSED." in section and "FAILED" not in section, section
    # The acceptance agent's request carries the criterion's words for the browser check.
    acc = next(s for s in spans if s.get("stage") == "acceptance" and s.get("prompt"))
    assert "Pressing Add one once shows 1" in acc["prompt"]
    # The candidate offered for approval is the revision the browser passed.
    build2 = next(e for e in events if e["event"] == "build" and e["round"] == 2)
    gate = next(e for e in events if e["event"] == "gate")
    assert gate["branch"] == build2["branch"]
    assert second["candidate_id"] == build2["candidate_id"]


# Test in a browser's appearance option sends the harness's own screenshots (by digest) to the
# model, drops a finding about a screenshot it never saw, and writes a report without building
# anything; its findings are advisory.
@pytest.mark.browser
def test_the_appearance_option_sends_the_screenshots_to_the_model_and_writes_a_report(web):
    st = web["state"]
    ticket = _ready_task(st, "Review how the counter page looks at each size")
    run_dir, events = _run(st, ticket, ["browser-validation", "browser-screenshots"])
    check = next(e for e in events if e["event"] == "specialist_checked"
                 and e["stage"] == "inspection")
    assert check["stage"] == "inspection" and check["authority"] == "advisory" and not check["blocking"]
    shots = check["screenshots"]
    assert [s["viewport"] for s in shots] == [[1280, 800], [390, 844]]
    # The model's answer lists the digests of the images its request carried:
    # they are the screenshots the harness took, byte for byte.
    sent = check["answer"]["overall"].removeprefix("images received: ").split(", ")
    taken = [hashlib.sha256((run_dir / s["path"]).read_bytes()).hexdigest() for s in shots]
    assert sent == taken
    # A finding about a screenshot it was never shown is not kept.
    assert [f["screenshot"] for f in check["findings"]] == ["S1"]
    assert [f["screenshot"] for f in check["dropped"]] == ["S9"]
    report = (run_dir / "report.md").read_text()
    assert "## Visual inspection" in report and "screenshot S1" in report
    assert next(e for e in events if e["event"] == "ticket_outcome")["status"] == "awaiting_review"
    assert not any(e["event"] in ("build", "gate") for e in events), "nothing was built"


# In the default pagination scenario the test engineer's tests are checked to be tests only,
# run on the base (new behaviour fails, preserved behaviour passes), then on the candidate.
@pytest.mark.slow
def test_test_engineering_writes_tests_before_building_and_runs_them_on_each_candidate(journey):
    st = journey["state"]
    from harness.github import auth
    from tests.support import standin

    auth.save_token(standin.TOKEN)
    assert st.github_select(standin.FULL)["ok"]
    ticket = _ready_task(st, "Pagination drops the last partial page. An empty list has no pages.")
    _run_dir, events = _run(st, ticket, ["prepare", "test-design", "implement",
                                               "independent-review"])
    tests = next(e for e in events if e["event"] == "acceptance_tests")
    assert tests["rejected"] == "" and tests["files"] == ["tests/test_acceptance.py"]
    # On the base, a partial page is dropped (fails) and an empty list has
    # none (passes): new behaviour and preserved behaviour, as measured.
    base = tests["base_results"]
    assert base["tests/test_acceptance.py::test_a_partial_last_page_counts"] == "failed"
    assert base["tests/test_acceptance.py::test_an_empty_list_has_no_pages"] == "passed"
    run = next(e for e in events if e["event"] == "acceptance_tests_run")
    assert set(run["results"].values()) == {"passed"}, run
    # The order is what the plan said: tests before any build.
    order = [e["event"] for e in events]
    assert order.index("acceptance_tests") < order.index("build")


# A research investigation set up through the setup page runs research after the task check,
# reports its approaches, builds nothing and records the stages it skips.
def test_a_research_investigation_reports_approaches_and_changes_nothing(journey):
    from harness.github import auth
    from harness.ui import reader
    from tests.support import standin

    st = journey["state"]
    auth.save_token(standin.TOKEN)
    assert st.github_select(standin.FULL)["ok"]
    import sys
    sys.path.insert(0, str(ROOT / "scripts"))
    import demo_walkthrough

    conv = demo_walkthrough._conversation(st, "Pagination drops the last partial page. "
                                              "Which fix is safest?", "req-research")
    ticket = Path(conv.ticket_path).name
    setup = st.setup(conv.session_id, stack=["prepare"])
    assert setup["ok"] and not [m for m in setup["team"]["missing"] if m["blocks_start"]], setup
    assert [s["id"] for s in setup["slots"]] == ["research"]
    checked = st.workflow_check(parameters={**setup["parameters"], "allowance_approved": True},
                                version=4)
    assert checked["ok"], checked
    steps = [s["id"] for s in checked["definition"]["steps"]]
    assert steps == ["ticket", "research", "report", "read"], steps
    run = st.start_run(ticket_path=ticket, mode=checked["definition"]["mode"],
                       workflow=checked["definition"], request_id=f"req-research-{time.time_ns()}")
    run_dir = st.runs_root / run["run_id"]
    for _ in range(900):
        if (run_dir / "audit.jsonl").exists() and not reader.live_view(run_dir)["running"]:
            break
        time.sleep(1)
    events = [json.loads(line) for line in (run_dir / "audit.jsonl").read_text().splitlines()]
    kinds = [e["event"] for e in events]
    assert kinds.index("ticket_validated") < kinds.index("approaches") < kinds.index("investigation_report")
    [outcome] = [e for e in events if e["event"] == "ticket_outcome"]
    assert outcome["status"] == "awaiting_review", outcome
    skipped = {e["stage"] for e in events if e["event"] == "stage_skipped"}
    assert "compare" not in skipped and {"build", "review", "synthesize"} <= skipped
    assert not [e for e in events if e["event"] == "build"], "nothing is built"
    report = (run_dir / "report.md").read_text()
    assert "## Research (the agent's account)" in report and "### A1" in report
    started = [e for e in events if e["event"] == "role_started"]
    assert [e["role"] for e in started] == ["rnd_compare"]


# A sentence the page shows, wrapped and indented by its HTML, is found by assert_text; words
# it does not show are not (raw textContent would break the sentence over lines).
@pytest.mark.browser
def test_text_is_compared_as_a_person_reads_it_not_as_the_markup_wraps_it(tmp_path):
    _need_browser()
    site = tmp_path / "site"
    site.mkdir()
    (site / "index.html").write_text(
        '<details open id="d"><summary>Source catalogue</summary>\n'
        '      316 STEP entries in 2 archives\n'
        '    (36 excluded);   62 selected.\n</details>')
    app = launch.resolve(site, None, base=True)
    s = browser.open_session(site, tmp_path / "art", app)
    try:
        s.request({"op": "goto", "path": "/"})
        s.request({"op": "assert_text", "selector": "#d",
                   "text": "316 STEP entries in 2 archives (36 excluded); 62 selected."})
        s.request({"op": "assert_text", "selector": "#d", "text": "Job queued"})
    finally:
        rec = s.close()
    assert [a["passed"] for a in rec["assertions"]] == [True, False], rec["assertions"]
