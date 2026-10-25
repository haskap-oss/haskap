# tests/review_gate/test_review_fixes.py
# Purpose: Checks fixes on the browser (UI server) path: the run mode follows the run,
#   every child process gets the UI's config, target and test command, an early exit is
#   explained, the synthesizer is told which passes cannot approve, cross-port writes
#   and hung spec turns are refused or stopped, prune keeps runs awaiting approval, and
#   a spec session records the chosen repository.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The matching publish-path checks are in tests/github/test_github_publish.py; the
# changed-test and evidence ones in test_test_changes.py and test_evidence_repair.py.

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from harness import cli
from harness.config import load_config
from harness.decide.gate import resolve_consensus
from harness.models import ReviewVerdict, Role, TestChangeAnalysis, Verdict
from harness.ui import server

ROOT = Path(__file__).resolve().parents[2]


# Returns a UI server state on config/pipeline.yaml (optionally in `mode`) with runs
# and tickets under tmp_path.
def _state(tmp_path, mode=None):
    config = load_config(ROOT / "config/pipeline.yaml", mode=mode).model_copy(
        update={"runs_root": tmp_path / "runs"})
    return server.UIState(config, ROOT / "config/pipeline.yaml", tmp_path / "tickets")


# Stand-in for a started child process that is still running (pid 1).
class _P:
    pid = 1

    # Returns None: the process has not exited.
    def poll(self):
        return None


# Replaces state.spawn so a started child is recorded and not run.
# Returns: a dict that receives the child's argv.
def _capture(state):
    seen = {}
    state.spawn = lambda argv, **kw: seen.update(argv=argv) or _P()
    return seen


# --------------------------------------------------------------------------
# Modes: the $6 trial ceiling must follow the run, not the browser's memory
# --------------------------------------------------------------------------

# Checks that a run started from a trial-mode UI gets --mode trial, and the page's
# mode wins when it names one.
def test_a_run_started_from_a_trial_ui_is_a_trial_run_unless_the_page_says_otherwise(
        tmp_path, monkeypatch):
    state = _state(tmp_path, mode="trial")
    state.target_override = tmp_path
    seen = _capture(state)
    state.start_run(objective="x")
    assert seen["argv"][seen["argv"].index("--mode") + 1] == "trial"
    state.start_run(objective="x", mode="balanced")
    assert seen["argv"][seen["argv"].index("--mode") + 1] == "balanced"


# Checks that the UI starts `resume` without --mode and the CLI then runs it in the
# mode the original run recorded.
def test_resume_continues_under_the_mode_the_original_run_recorded(tmp_path, monkeypatch):
    from tests.support import audit_fixture as af

    state = _state(tmp_path, mode="balanced")
    run = af.write(tmp_path / "runs" / "run-1", af.run_start(mode="trial"),
                   af.outcome("interrupted"), af.run_end())
    (run / "conversations").mkdir()
    seen = _capture(state)
    state.resume_run("run-1")
    assert "--mode" not in seen["argv"], "the UI's mode must not override the recorded one"
    ran = {}
    config = state.config
    monkeypatch.setattr(cli, "_config_for", lambda _args: config)
    monkeypatch.setattr(cli, "SANDBOXED_COMMANDS", frozenset())
    monkeypatch.setattr(cli, "cmd_run", lambda args: ran.setdefault("mode", args.mode) and 0)
    cli.main(seen["argv"][3:])
    assert ran["mode"] == "trial"


# Checks that a run, a resume and a spec turn each get the UI's --config, --repo,
# --test-command and --tickets-root.
def test_every_child_carries_the_uis_config_target_and_test_command(tmp_path, monkeypatch):
    import types

    from tests.support import audit_fixture as af

    state = _state(tmp_path, mode="trial")
    state.target_override, state.test_command_override = tmp_path / "repo", "npm test"
    af.write(tmp_path / "runs" / "run-1", af.run_start(), af.outcome("interrupted"))
    argvs = []
    state.spawn = lambda argv, **kw: argvs.append(argv) or _P()

    # Stand-in for subprocess.Popen as a spec turn starts it: records the argv and is
    # already finished with empty output.
    class Child:
        returncode = 0

        # Records the argv instead of starting a process.
        def __init__(self, argv, **kw):
            argvs.append(argv)

        # Returns empty stdout and stderr.
        def communicate(self, timeout=None):
            return "", ""

        # Returns 0: the child has exited successfully.
        def poll(self):
            return 0

    monkeypatch.setattr(server, "subprocess", types.SimpleNamespace(
        run=lambda argv, **kw: argvs.append(argv) or types.SimpleNamespace(
            returncode=0, stderr="", stdout=""),
        TimeoutExpired=subprocess.TimeoutExpired, DEVNULL=subprocess.DEVNULL,
        PIPE=subprocess.PIPE, Popen=Child))
    state.start_run(objective="x")
    state.resume_run("run-1")
    state.run_spec_turn("sid-1")
    assert len(argvs) == 3
    for argv in argvs:
        for flag, value in (("--config", str(state.config_path)),
                            ("--repo", str(tmp_path / "repo")), ("--test-command", "npm test")):
            assert argv[argv.index(flag) + 1] == value, (flag, argv)
        assert "--tickets-root" in argv


# --------------------------------------------------------------------------
# A run that ends before its record exists still says so
# --------------------------------------------------------------------------

# Checks that a started run whose process exited (code 7) before writing a record is
# explained with its exit code and a recovery hint, and an unknown run id is named.
def test_a_run_that_exited_before_writing_a_record_is_explained(tmp_path):
    state = _state(tmp_path)
    proc = subprocess.Popen(["sh", "-c", "exit 7"])
    proc.wait()
    state.started["run-x"] = server.StartedRun(run_id="run-x", process=proc)
    handler = server.Handler.__new__(server.Handler)
    handler.state = state
    msg = handler._not_written_yet("run-x")
    assert "exited (code 7)" in msg["error"] and msg["recovery"]
    assert handler._not_written_yet("run-unknown") == {"error": "no run 'run-unknown'"}


# --------------------------------------------------------------------------
# The synthesiser is told which passes cannot approve
# --------------------------------------------------------------------------

# Checks that the synthesis prompt names each reviewer whose pass cannot approve
# because of a lost or missing test change, with the test id.
def test_the_synthesiser_is_told_a_pass_cannot_approve(monkeypatch, config, tmp_path):
    from tests.planning.test_synthesis_prompt import _build, _synthesis_prompt

    lost = TestChangeAnalysis(test_id="tests/test_s.py::test_a", protected_before="b",
                              protected_after="a", protection_equivalent=False)
    outcome = resolve_consensus(branch="b", verdicts=[
        ReviewVerdict(role=Role.SECURITY_REVIEWER, verdict=Verdict.PASS, reasoning="r",
                      model="m", family="f", test_changes=(lost,),
                      test_changes_lost=(lost.test_id,)),
        ReviewVerdict(role=Role.ARCHITECTURE_REVIEWER, verdict=Verdict.PASS, reasoning="r",
                      model="m", family="g", test_changes_missing=("tests/test_s.py::test_b",)),
    ])
    import tests.planning.test_synthesis_prompt as tsp
    monkeypatch.setattr(tsp, "_Outcome", lambda: outcome)
    prompt = _synthesis_prompt(monkeypatch, config, tmp_path,
                               _build("diff --git a/x b/x\n", ("x",)))
    assert "security_reviewer's pass cannot approve" in prompt
    assert "tests/test_s.py::test_a" in prompt
    assert "architecture_reviewer's pass cannot approve" in prompt
    assert "tests/test_s.py::test_b" in prompt


# --------------------------------------------------------------------------
# Small boundary slips
# --------------------------------------------------------------------------

# Checks that the UI server refuses (403) a POST whose Origin is another loopback
# port.
def test_a_write_from_another_loopback_port_is_refused(tmp_path):
    import threading
    import urllib.error
    import urllib.request

    srv = server.serve(config=_state(tmp_path).config, config_path=ROOT / "config/pipeline.yaml",
                       tickets_root=tmp_path / "t", port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    port = srv.server_address[1]
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{port}/api/target", method="POST",
                                     data=b"{}", headers={"Content-Type": "application/json",
                                                          "Origin": f"http://127.0.0.1:{port + 1}"})
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(req, timeout=10)
        assert exc.value.code == 403 and "port" in json.loads(exc.value.read())["error"]
    finally:
        srv.shutdown()
        srv.server_close()


# Checks that a spec turn running past SPEC_TURN_SECONDS is stopped with code 124 and
# an explanation.
def test_a_hung_spec_turn_is_stopped_and_explained(tmp_path, monkeypatch):
    state = _state(tmp_path)
    monkeypatch.setattr(server, "SPEC_TURN_SECONDS", 1)
    monkeypatch.setattr(state, "cli_argv", lambda *a, **k: ["sleep", "30"])
    code, err = state.run_spec_turn("s")
    assert code == 124 and "was stopped" in err


# Checks that retention.plan offers only finished runs for pruning and protects runs
# awaiting approval or ready for a pull request.
def test_prune_keeps_runs_that_await_approval_by_default(tmp_path):
    from harness.decide import retention

    for run_id, status in (("run-wait", "awaiting_approval"), ("run-ready", "ready_for_pr"),
                           ("run-done", "escalated_gate")):
        d = tmp_path / run_id
        d.mkdir()
        (d / "archive.json").write_text(json.dumps({"summary": {"status": status}}))
    plan = retention.plan(archive_root=tmp_path, older_than_days=-1)
    assert {c.run_id for c in plan.candidates} == {"run-done"}
    assert {name for name, _ in plan.protected} == {"run-wait", "run-ready"}




# Checks that a new spec session records the repository chosen in the UI, resolved.
def test_a_new_spec_session_records_the_repository_actually_chosen(tmp_path, monkeypatch,
                                                                  planner_ready):
    from harness.decide import spec_session

    state = _state(tmp_path)
    (tmp_path / "chosen").mkdir()
    state.target_override = tmp_path / "chosen"
    saved = {}
    monkeypatch.setattr(spec_session, "save", lambda s, root: saved.setdefault("s", s))
    monkeypatch.setattr(state, "_start_turn", lambda sid: None)
    state.open_conversation("fix it", "", "req-12345678")
    assert saved["s"].repo_path == str((tmp_path / "chosen").resolve())
