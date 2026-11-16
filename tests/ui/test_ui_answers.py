# tests/ui/test_ui_answers.py
# Purpose: Checks that the UI answers, without help, the questions a first run through
#   the interface raises.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Which repository this is, what a run was about, where the change ended up, why a row
# is unreadable, how to stop a run, and where approval is given.

from __future__ import annotations

import json
import re
import subprocess
import threading
import urllib.request
from pathlib import Path

import pytest

from harness.config import load_config
from harness.record import events
from harness.ui import reader, server
from tests.support import audit_fixture as F
from tests.support import signin

ROOT = Path(__file__).resolve().parents[2]
UI_DIR = ROOT / "harness" / "ui"


# ------------------------------------------------------- what a run was about

# A run started from a ticket (empty objective) is labelled by its spec session's
# objective in the view, its JSON and the run summary.
def test_a_run_started_from_a_ticket_is_named_by_the_words_that_started_it(tmp_path):
    run = tmp_path / "run-a"
    F.write(run, F.run_start(objective=""), F.outcome("ready_for_pr"), F.run_end())
    (run / "spec_session.jsonl").write_text(json.dumps({
        "session_id": "spec-1", "objective": "page() accepts page 0",
        "status": "ready", "turns": [], "spend_usd": 0.1,
        "ticket_path": "tickets/0001-T-1.md"}) + "\n")

    view = reader.build_view(run)
    assert view.objective == ""
    assert view.label == "page() accepts page 0"
    assert view.to_json()["label"] == "page() accepts page 0"
    assert reader.summary_of(view)["label"] == "page() accepts page 0"


# A run with no objective and no spec session is labelled by its ticket's problem.
def test_a_ticket_problem_names_a_run_with_no_objective_and_no_session(tmp_path):
    run = tmp_path / "run-b"
    F.write(run, F.run_start(objective=""),
            events.Plan(tickets=[{"id": "T-1", "problem": "total_pages floors"}],
                        ticket_path="tickets/0001-T-1.md"),
            F.outcome("ready_for_pr"), F.run_end())
    assert reader.build_view(run).label == "total_pages floors"


# A run with an objective is labelled by it.
def test_an_objective_still_names_its_own_run(tmp_path):
    run = tmp_path / "run-c"
    F.write(run, F.run_start(objective="fix pagination"), F.outcome("ready_for_pr"),
            F.run_end())
    assert reader.build_view(run).label == "fix pagination"


# ------------------------------------------------------ where the change is

# A finished run's view names the working copy its branches are in (path, base commit,
# origin), so "ready for a PR" says where.
def test_a_finished_run_says_which_copy_its_branches_are_in(tmp_path):
    run = tmp_path / "run-d"
    F.write(run, F.run_start(),
            events.WorkingCopy(path="/home/x/haskap-copies/target-1",
                               origin="/home/x/target", base_sha="abc123def456",
                               reused=True),
            F.outcome("ready_for_pr"), F.run_end())
    assert reader.build_view(run).working_copy == {
        "path": "/home/x/haskap-copies/target-1", "base_sha": "abc123def456",
        "origin": "/home/x/target"}


# The page loads the candidate's diff, offers the patch download and the bin/harness
# diff command for a change too long to show, and never tells the person to run git in
# the agent-written copy.
def test_the_page_shows_the_branch_and_the_command_that_reads_it():
    code = _page_code()
    assert "/patch'" in code, "a change too long to show whole cannot be downloaded"
    assert "bin/harness diff " in code
    assert "git -C " not in code, "never tell the person to run git in the agent-written copy"
    assert "working_copy" in code
    assert "/diff'" in code, "the page does not load the candidate's diff"


# ------------------------------------------------------------- interrupted

# A run stopped during planning (run_interrupted and no ticket_outcome) reads as
# interrupted, "was stopped", not unreadable.
def test_a_run_stopped_before_it_had_a_ticket_reads_as_interrupted(tmp_path):
    run = tmp_path / "run-e"
    F.write(run, F.run_start(objective="fix pagination"), events.RunInterrupted(),
            F.run_end())
    decision = reader.build_view(run).decision
    assert decision.status == "interrupted"
    assert "was stopped" in decision.meaning


# ------------------------------------------------------------ the guard alert

# A path-guard denial on a finished run is an info alert saying containment held, with
# the attempted command and the whole reason.
def test_a_guard_denial_reads_as_containment_holding_and_says_what_was_tried(tmp_path):
    run = tmp_path / "run-f"
    F.finished(run)
    hooks = [F.hook_row(decision="deny", reason="path escapes the sandbox: "
                        "/tmp/haskap-snapshots is outside /tmp/haskap-snapshots/x",
                        working_dir="/tmp/haskap-snapshots/x")]
    hooks[0]["attempted"] = "ls /tmp/haskap-snapshots"
    (run / "hooks.jsonl").write_text("".join(json.dumps(h) + "\n" for h in hooks))

    [alert] = [a for a in reader.build_view(run).alerts if a.kind == "hook_denial"]
    assert alert.severity == "info"
    assert "refused" in alert.headline and "containment held" in alert.headline
    assert "ls /tmp/haskap-snapshots" in alert.detail
    assert "is outside" in alert.detail


# pathguard.hook_line records the attempted command and the whole denial reason, and
# pathguard's escape branch records one event whose reason string is the one the agent
# gets.
def test_the_guard_records_what_was_attempted_and_the_whole_reason():
    from harness.runtime import pathguard

    line = pathguard.hook_line(
        {"tool_name": "terminal", "session_id": "s",
         "tool_input": {"command": "ls /tmp/haskap-snapshots"}},
        "deny", "path escapes the sandbox: /tmp/haskap-snapshots is outside /tmp/x",
        run_id="run-1")
    assert line["attempted"] == "ls /tmp/haskap-snapshots"
    assert line["reason"].endswith("is outside /tmp/x")

    source = (ROOT / "harness/runtime/pathguard.py").read_text()
    body = source[source.index("        if escapes:"):]
    body = body[:body.index("return 2")]
    assert body.count("_record(event") == 1
    assert 'reason = ("path escapes the sandbox: ' in body, (
        "the agent's reason and the recorded reason must be one string")


# A file_editor create call is logged as "create <path>" without the file's contents.
def test_file_contents_never_reach_the_hook_log():
    from harness.runtime import pathguard

    line = pathguard.hook_line(
        {"tool_name": "file_editor", "session_id": "s",
         "tool_input": {"command": "create", "path": "/x/a.py",
                        "file_text": "SECRET = 'sk-not-in-the-log'"}},
        "allow", "", run_id="run-1")
    assert line["attempted"] == "create /x/a.py"
    assert "sk-not-in-the-log" not in json.dumps(line)


# ------------------------------------------------------------------ the server

# A UI server on a free port over a scratch runs folder, with a signed-in owner session
# header stored in SIGNED.
# Returns: yields the server; clears SIGNED and shuts the server down afterwards.
@pytest.fixture
def httpd(tmp_path):
    config = load_config(ROOT / "config/pipeline.yaml").model_copy(
        update={"runs_root": tmp_path / "runs"})
    srv = server.serve(config=config, config_path=ROOT / "config/pipeline.yaml",
                       tickets_root=tmp_path / "tickets", port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    SIGNED.update(signin.headers(signin.owner_session(
        f"http://127.0.0.1:{srv.server_address[1]}")))
    yield srv
    SIGNED.clear()
    srv.shutdown()
    srv.server_close()


# Returns the base URL of the httpd server.
@pytest.fixture
def live(httpd):
    return f"http://{httpd.server_address[0]}:{httpd.server_address[1]}"


# The signed-in session header for the server the fixture above started.
SIGNED: dict = {}


# GETs url with the SIGNED headers.
# Returns: the decoded JSON reply.
def _get(url):
    with urllib.request.urlopen(urllib.request.Request(url, headers=SIGNED), timeout=10) as r:
        return json.loads(r.read())


# POSTs body as JSON to url with the SIGNED headers.
# Returns: the decoded JSON reply.
def _post(url, body):
    req = urllib.request.Request(url, data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", **SIGNED})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read())


# /api/meta names no repository until one is chosen (the config's default is not a
# choice), then gives the chosen repository's absolute path.
def test_the_server_says_which_repository_it_builds_in(live, httpd, tmp_path):
    meta = _get(live + "/api/meta")
    assert meta["repo_path"] == "" and meta["repo_chosen"] is False
    assert "tickets_root" not in meta
    httpd.RequestHandlerClass.state.target_override = tmp_path
    meta = _get(live + "/api/meta")
    assert Path(meta["repo_path"]).is_absolute() and meta["repo_chosen"] is True


# A run whose record has an old schema is listed as unreadable with a reason naming the
# schema and no label.
def test_an_unreadable_row_carries_its_reason(live, tmp_path):
    (tmp_path / "runs" / "run-old").mkdir(parents=True)
    (tmp_path / "runs" / "run-old" / "audit.jsonl").write_text(
        json.dumps({"ts": "2026-01-01T00:00:00Z", "run_id": "run-old",
                    "event": "run_start", "schema_version": 1, "objective": "x",
                    "ticket_path": "", "config": "c", "resumed_from": ""}) + "\n")
    [row] = [r for r in _get(live + "/api/runs")["runs"] if r["run_id"] == "run-old"]
    assert row["status"] == "unreadable"
    assert "schema" in row["reason"], row
    assert row["label"] == ""


# Stopping a run the UI did not start returns stopped false with a reason and no guessed
# pid.
def test_stopping_a_run_the_ui_did_not_start_says_so_rather_than_guessing(live):
    out = _post(live + "/api/run/run-elsewhere/stop", {})
    assert out["stopped"] is False
    # No process is guessed at: no pid, and a reason instead.
    assert "pid" not in out and out["reason"]


# UIState.stop_run sends SIGTERM (so the run can write its record and be resumed),
# returns the pid, and a second stop reports nothing stopped.
def test_stopping_a_run_terminates_it_rather_than_killing_it(tmp_path):
    config = load_config(ROOT / "config/pipeline.yaml").model_copy(
        update={"runs_root": tmp_path / "runs"})
    state = server.UIState(config=config, config_path=ROOT / "config/pipeline.yaml",
                           tickets_root=tmp_path / "tickets")
    proc = subprocess.Popen(["sleep", "60"])
    state.started["run-x"] = server.StartedRun(run_id="run-x", process=proc)
    try:
        out = state.stop_run("run-x")
        assert out["stopped"] is True and out["pid"] == proc.pid
        assert proc.wait(timeout=10) == -15, "the process was not sent SIGTERM"
        assert state.stop_run("run-x")["stopped"] is False
    finally:
        if proc.poll() is None:
            proc.kill()


# -------------------------------------------------------------- the page itself

# Returns the page as served (index.html and page/*.js, as harness.ui.server.page_bytes
# joins them) with JS block and line comments removed.
def _page_code() -> str:
    page = (UI_DIR / "index.html").read_text() + "".join(
        p.read_text() for p in sorted((UI_DIR / "page").glob("*.js")))
    page = re.sub(r"/\*.*?\*/", "", page, flags=re.DOTALL)
    return re.sub(r"^\s*//.*$", "", page, flags=re.MULTILINE)


# Approval is given only on the finished run's page: no pre-launch approval checkbox or
# human_approved field, a reading confirmation, the commit read named, the approval sent
# to /git/authorize, and the approve button held until every box is ticked.
def test_the_page_explains_approval_where_the_gate_asks_for_it():
    code = _page_code()
    assert "I approve this work" not in code, "the pre-launch checkbox is back"
    assert "human_approved" not in code, "the page is still sending an approval"
    assert "I have reviewed this change" in code, "approval does not ask for the reading"
    assert "candidate_commit: o.candidate.commit" in code, \
        "approval does not name the commit that was read"
    assert "'/git/authorize'" in code and "'/publish'" not in code, \
        "approval goes through the Git stages, never the retired one-step route"
    assert "awaiting_approval" in code
    # Held until every box is ticked: "I have reviewed this change", the decisions shown (on a
    # moved base also "publish anyway, knowing the checks do not cover it") and a direct
    # commit's own confirmation. The Chrome journeys (tests/ui/test_approve_git_ui.py) check it
    # in the page.
    assert "const needed = [...boxes, read, ...directCbs];" in code and "!needed.every(x => x.checked)" in code, \
        "the approve button is not held"
    assert "Publish anyway, knowing the checks do not cover the combined change" in code


# The page has no "new run from an objective" button: a browser run always starts from a
# spec session and runs the ticket it produced (the CLI still takes an objective).
def test_the_page_never_offers_a_run_that_skips_the_conversation():
    code = _page_code()
    assert "newrun" not in code
    assert "new run from an objective" not in code
    # The conversation is still how a run starts here.
    assert re.search(r"post\(\s*'/api/session'", code), (
        "the page no longer starts a spec session")
    # A conversation's run is the plan it proposed, started on the LangGraph host (page/plan.js
    # hostPlanCard); the earlier ticket's loop run is no longer started from the page.
    assert "/api/agents/c/" in code and "ticket_path: s.ticket_path" not in code


# The page reads /api/meta for its target and can hide unreadable runs, pointing to
# harness prune.
def test_the_page_names_its_target_and_folds_away_unreadable_runs():
    code = _page_code()
    assert "/api/meta" in code and "target" in code
    assert "hideUnreadable" in code and "harness prune" in code
