# tests/subscriptions/test_claude_stopped_builder_resume.py
# Purpose: Checks that a builder on the Claude subscription stopped by the person (Stop:
#   SIGTERM to the run) keeps its edits and record, and that the dry run and the resume
#   make the same decision about it.
# Used by: pytest (scripts/run_tests.py collects it).
# Runs harness run, harness resume-preview and harness resume on the pinned Claude Code
# against a stand-in account. A stop keeps the builder's edits (an interrupted
# checkpoint commit kept with the run) and records what the stopped turn did (its
# requests, usage and where it ran), so the stop does not read as an unverified call.
# The dry run and the resume decide alike (runtime_records.decide): when the answer was
# accepted before the stop and the edits were kept, the answer is taken up from Claude
# Code's transcript and the checkpoint adopted with no request (recover); when stopped
# mid-way, the same Claude Code session continues on the kept edits without remaking
# finished tool calls (continue); when stopped mid-way and the edits were not kept, the
# same session continues, told the edits must be made again, never a new session that
# repeats the work silently.

from __future__ import annotations

import json
import signal
import subprocess
import threading
import time
from pathlib import Path

import pytest

from tests.subscriptions.test_claude_run import (  # noqa: F401
    FIRST,
    _audit,
    lift_claude_relay,
    pytestmark,
    run_setup,
)
from tests.support.claude_standin import acted, answer_schema, minimal

ROOT = Path(__file__).resolve().parents[2]
WRAPPER = '''\
"""`harness` with the model provider replaced by a local recorder; with
HASKAP_TEST_HOLD_ANSWER set (a file), a builder answer Claude Code accepted is
held until the run is stopped, as Stop won that race in live journey 3."""
import os, sys, time
sys.path.insert(0, {root!r})
from harness.runtime import proxy as proxy_mod
from tests.support import speedups
speedups.install()
url = os.environ["HASKAP_TEST_PROVIDER"]
proxy_mod.UPSTREAM.update({{"anthropic": url, "openai": url + "/v1"}})
hold = os.environ.get("HASKAP_TEST_HOLD_ANSWER")
if hold:
    from harness.subscription import claude_runtime
    real = claude_runtime.ClaudeRuntime.run_turn

    def run_turn(self, thread_id, inputs, *, cancelled=lambda: False, **kw):
        out = real(self, thread_id, inputs, cancelled=cancelled, **kw)
        if out.status == "completed" and '"implemented"' in (out.text or ""):
            open(hold, "w").write("held")
            while not cancelled():
                time.sleep(0.05)
            out.status, out.text = "interrupted", ""
        return out

    claude_runtime.ClaudeRuntime.run_turn = run_turn
from harness import cli
raise SystemExit(cli.main(sys.argv[1:]))
'''
FIX_MARK = "ceiling division"


# Stand-in Claude builder: one tool call that makes the change, then its report. With
# gate set, the request after the tool call waits until released (the run is stopped
# meanwhile) and then fails with HTTP 529. Counts its tool calls.
class Builder:
    # Creates the optional gate, the waiting signal and the tool-call count.
    def __init__(self, gate: bool):
        self.gate = threading.Event() if gate else None
        self.waiting = threading.Event()
        self.tool_calls = 0

    # Answers one request: a minimal answer for non-builder schemas, the fix command,
    # the gated wait, or the builder's report.
    def __call__(self, body: dict, n: int):
        from tests.support.model_recorder import FIX

        schema = answer_schema(body)
        if "implemented" not in set(schema.get("properties") or {}):
            return {"structured": minimal(schema)}
        if not acted(body):
            self.tool_calls += 1
            return {"tool": "mcp__haskap__terminal", "input": {"command": FIX}}
        if self.gate is not None and not self.gate.is_set():
            self.waiting.set()
            self.gate.wait(120)
            return {"status": 529, "body": {"type": "error", "error": {
                "type": "overloaded_error", "message": "stopped"}}}
        return {"structured": minimal(schema, value={
            "implemented": True, "what_changed": FIX_MARK,
            "test_added": "test_a_partial_last_page_counts"})}


# Starts the harness under WRAPPER (provider replaced by the recorder, and the optional
# answer hold) with output to a new log file.
# Returns: The process and the log path.
def _launch(s, argv: list[str], **env) -> subprocess.Popen:
    script = s["work"] / "stopping_harness.py"
    script.write_text(WRAPPER.format(root=str(ROOT)))
    argv = [argv[0], str(script), *argv[2:]]
    log = (s["work"] / f"run-{time.time_ns()}.log").open("w")
    return subprocess.Popen(argv, cwd=s["work"], env={**s["env"], **env}, stdout=log,
                            stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL), Path(log.name)


# Polls until ready() is true, then sends SIGTERM and waits for the run to exit.
# Returns: The run's log text.
# Errors: AssertionError when the process exits first or 300 seconds pass.
def _stop_when(proc, log: Path, ready, what: str) -> str:
    deadline = time.monotonic() + 300
    while not ready():
        assert proc.poll() is None, log.read_text()[-3000:]
        assert time.monotonic() < deadline, f"never {what}: " + log.read_text()[-3000:]
        time.sleep(0.05)
    proc.send_signal(signal.SIGTERM)
    proc.wait(timeout=120)
    return log.read_text()


# Returns the run id from the "run id:" line of the harness output.
# Errors: StopIteration when there is no such line.
def _run_id(text: str) -> str:
    return next(line.split()[2] for line in text.splitlines() if line.startswith("run id:"))


# Runs another harness subcommand with the same base arguments as the run.
# Returns: The completed process.
def _cli(s, argv: list[str], *args: str) -> subprocess.CompletedProcess:
    base = argv[:argv.index("run")]
    return subprocess.run([*base, *args], cwd=s["work"], env=s["env"], capture_output=True,
                          text=True, timeout=900, check=False, stdin=subprocess.DEVNULL)


# Returns the round-1 builder's plan_call event.
def _builder_call(audit: list[dict]) -> dict:
    return next(e for e in audit if e["event"] == "plan_call" and e["role"] == "builder"
                and e.get("round") in (1, None))


# Runs the first run with the stand-in builder and stops it as case says (answer held
# after acceptance, or mid-build).
# Returns: The argv, the builder, the run folder, its audit events and its log text.
def _stopped_run(s, case: str):
    world = s["world"]
    builder = Builder(gate=case != "answered")
    world.reply = builder
    argv = s["argv"](FIRST)
    if case == "answered":
        held = s["work"] / "held"
        proc, log = _launch(s, argv, HASKAP_TEST_HOLD_ANSWER=str(held))
        text = _stop_when(proc, log, held.exists, "held the accepted answer")
    else:
        proc, log = _launch(s, argv)
        text = _stop_when(proc, log, builder.waiting.is_set, "reached the builder's 2nd request")
        builder.gate.set()
    run_id = _run_id(text)
    run = s["work"] / "runs" / run_id
    audit = _audit(run)
    return argv, builder, run, audit, text


# Checks, per case, the stopped run's record and checkpoint, the dry run's decision with
# no request, and that the resume takes the same path: recovered with no builder
# request, or continued in the same session with the right note.
@pytest.mark.parametrize("case", ["answered", "mid_build", "mid_build_edits_lost"])
def test_a_stopped_builder_resumes_as_the_dry_run_says(run_setup, case):  # noqa: F811
    s = run_setup
    argv, builder, run, audit, text = _stopped_run(s, case)
    [outcome] = [e for e in audit if e["event"] == "ticket_outcome"]
    assert outcome["status"] == "interrupted", text[-3000:]
    call = _builder_call(audit)
    assert call["outcome"] == "interrupted"
    # What the stopped turn did is on the record: its requests and where it ran.
    assert call["requests"] >= 1 and call["runtime"].get("session") == call["thread_id"], call
    unverified = [v for e in audit if e["event"] == "postrun_result"
                  for v in (e.get("failed") or []) + (e.get("missing") or [])
                  if "subscription-call" in str(v.get("invariant"))]
    assert unverified == [], unverified
    # Its edits are kept: a checkpoint commit of the worktree, with the run.
    index = [json.loads(x) for x in (run / "working-state" / "index.jsonl").read_text().splitlines()]
    [kept] = [r for r in index if r.get("kind") == "candidate"]
    assert kept["snapshot"] == "interrupted" and kept["commit"] and kept["parent"]
    if case == "mid_build_edits_lost":
        # Remove the checkpoint, so the run looks like one whose edits were not kept.
        (run / "working-state" / "index.jsonl").write_text(
            "".join(json.dumps(r) + "\n" for r in index if r.get("kind") != "candidate"))

    # ---- the dry run
    sent = len(s["world"].messages)
    dry = _cli(s, argv, "resume-preview", "--json", run.name)
    assert dry.returncode == 0, dry.stdout[-2000:] + dry.stderr[-2000:]
    report = json.loads(dry.stdout[dry.stdout.index("{"):])
    [row] = [r for r in report["calls"] if r["conversation_id"] == call["conversation_id"]]
    want = {"answered": "recover", "mid_build": "continue", "mid_build_edits_lost": "continue"}[case]
    assert row["action"] == want, row
    assert len(s["world"].messages) == sent, "the dry run asks nothing"

    # ---- the resume
    new_id = f"run-resumed-{case.replace('_', '-')}"
    done = _cli(s, argv, "resume", "--new-run-id", new_id, run.name)
    resumed = s["work"] / "runs" / new_id
    assert (resumed / "audit.jsonl").exists(), done.stdout[-3000:] + done.stderr[-3000:]
    a2 = _audit(resumed)
    [took] = [e for e in a2 if e["event"] == "resume_take_up" and e.get("agent_role") == "builder"]
    kind = {"recover": "recovered_from_runtime_record", "continue": "continued_in_session"}[want]
    assert took["kind"] == kind, took
    again = _builder_call(a2)
    builds = [e for e in a2 if e["event"] == "build"]
    assert builds, done.stdout[-3000:] + done.stderr[-3000:]
    if case == "answered":
        assert (again["outcome"], again["requests"]) == ("replayed", 0)
        assert builder.tool_calls == 1
        assert not [m for m in s["world"].messages[sent:]
                    if "implemented" in json.dumps(m["body"].get("tools"))], "no builder request"
    else:
        # The same Claude Code session goes on: not a new one.
        assert again["thread_id"] == call["thread_id"] and again["resumed"] is True, again
        told = json.dumps([m["body"] for m in s["world"].messages[sent:]])
        if case == "mid_build":
            assert builder.tool_calls == 1, "the finished tool call is not made again"
            assert "stopped while you worked and has now been resumed" in told
        else:
            assert "were not kept" in told
    if case != "mid_build_edits_lost":
        # The candidate holds the change, adopted from the kept checkpoint
        # (the stand-in model does not make lost edits again: not checked).
        assert "paginate" in json.dumps(builds[0]), builds[0]
        [end] = [e for e in a2 if e["event"] == "ticket_outcome"]
        assert end["status"] == "awaiting_approval", done.stdout[-3000:] + done.stderr[-3000:]
