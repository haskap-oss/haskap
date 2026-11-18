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
    from harness.machines import capabilities as exec_hosts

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
# for Haskap's answer.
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
    from harness.record import run_dirs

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
        if (run_dir / "audit.jsonl").exists() and not run_dirs.is_running(run_dir):
            break
        time.sleep(0.2)
    events = [json.loads(line) for line in (run_dir / "audit.jsonl").read_text().splitlines()]
    violations = {v["invariant"] for e in events if e["event"] == "postrun_failed"
                  for v in e["violations"]}
    # The stand-in model answers without the egress proxy, as in every
    # stand-in run (tests/journeys/test_end_to_end.py); nothing else may be wrong.
    assert violations <= {"proxy-log-missing"}, violations
    return run_dir, events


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
