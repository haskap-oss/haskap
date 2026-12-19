# tests/subscriptions/test_claude_watchdog.py
# Purpose: Checks that Claude Code's own stream watchdog is kept on for every Claude
#   Code Haskap runs, and what happens when it fires.
# Used by: pytest (scripts/run_tests.py collects it).
# Haskap's idle bound (harness.subscription.idle_bound) does not watch Claude Code,
# which prints nothing while the model thinks; Claude Code's byte-level stream watchdog
# does that instead (180 seconds without a byte from Anthropic, whose stream sends
# pings). In the pinned 2.1.296 it is on unless CLAUDE_ENABLE_BYTE_WATCHDOG or, when
# that is unset, a remote flag (tengu_stream_watchdog_default_on) turns it off; Haskap
# sets the variable for the Claude subscription and the GLM Coding Plan alike.
# On the real pinned binary against the stand-in Anthropic, with the bound lowered to
# Claude Code's minimum (10 s, through CLAUDE_BYTE_STREAM_IDLE_TIMEOUT_MS): a stream
# that goes silent mid-answer is not retried and the turn ends with its API-error notice
# ("Stream idle timeout - no chunks received"), which Haskap treats as a connection
# fault (claude_no_response) to ask again in the agent's session. A stream that goes
# silent after the answer's content is continued by Claude Code with its cut notice, and
# Haskap never takes that answer (claude_incomplete_response,
# tests/subscriptions/test_claude_cut_answer.py). With the variable set to 0 the
# watchdog does not fire, so the variable decides.

from __future__ import annotations

import sys
import time
from pathlib import Path

from harness.subscription import classify
from harness.subscription import claude_runtime as cr
from tests.subscriptions.test_claude_runtime import world  # noqa: F401
from tests.support.claude_fixture import needs_claude
from tests.support.claude_standin import acted
from tests.support.policy_lift import lift_claude_relay  # noqa: F401

REAL = needs_claude()
SCHEMA = {"type": "object", "properties": {"what": {"type": "string"}}, "required": ["what"],
          "additionalProperties": False}


# Checks that NO_FALLBACK sets the watchdog variable to 1. That it actually reaches the
# launched Claude Code process is proved behaviorally below, by reading the turn's
# /proc/<pid>/environ (test_a_silent_stream_mid_answer_is_a_connection_fault, line ~97).
def test_every_claude_code_haskap_starts_has_the_watchdog_on():
    assert cr.NO_FALLBACK[cr.WATCHDOG_ENV] == "1"


# Reads the environment the turn's Claude Code process was started with from /proc (Linux).
def _launched_with(rt) -> dict:
    raw = Path(f"/proc/{rt.proc.pid}/environ").read_bytes().split(b"\0")
    return dict(x.decode(errors="replace").split("=", 1) for x in raw if b"=" in x)


# Runs one Claude Code turn against a stand-in whose first response stalls with fault,
# with the watchdog bound at 10 s and the watchdog variable optionally overridden.
# Returns: The turn result, the seconds it took and the launched process's environment.
def _stalled_turn(world, monkeypatch, fault: str, *, schema=None, watchdog: str | None = None,  # noqa: F811
                  timeout: float = 120):
    # The bound at Claude Code's own minimum, so the test takes seconds.
    env = {**cr.NO_FALLBACK, "CLAUDE_BYTE_STREAM_IDLE_TIMEOUT_MS": "10000"}
    if watchdog is not None:
        env[cr.WATCHDOG_ENV] = watchdog
    monkeypatch.setattr(cr, "NO_FALLBACK", env)

    # Stand-in reply: the first response carries the fault; later ones answer GOOD.
    def reply(body, n):
        if not acted(body) and n == 0:
            return ({"structured": {"what": "BROKEN"}} if schema else
                    {"text": "half an answer"}) | {"fault": fault}
        return {"structured": {"what": "GOOD"}} if schema else {"text": "GOOD"}

    world.reply = reply
    rt = cr.ClaudeRuntime(instructions="ROLE: the builder.")
    rt.start()
    sid = rt.start_thread(model="claude-sonnet-5", instructions="ROLE: the builder.")["id"]
    seen: dict = {}
    orig = cr.ClaudeRuntime._event

    # Wraps ClaudeRuntime._event to capture the launched process's environment once.
    def spy(self, ev, st, out):
        if "env" not in seen and self.proc is not None and sys.platform != "win32":
            seen["env"] = _launched_with(self)
        return orig(self, ev, st, out)

    monkeypatch.setattr(cr.ClaudeRuntime, "_event", spy)
    if sys.platform == "win32":
        # Windows has no /proc, and the process is the jail's launcher, which hands Claude Code
        # the environment it is given (harness.runtime.windows_jail): that one is read.
        orig_command = cr.ClaudeRuntime._command

        def command(self, argv):
            jailed, given = orig_command(self, argv)
            seen.setdefault("env", dict(given))
            return jailed, given

        monkeypatch.setattr(cr.ClaudeRuntime, "_command", command)
    start = time.monotonic()
    out = rt.run_turn(sid, [{"type": "text", "text": "Do the task."}], output_schema=schema,
                      timeout=timeout)
    return out, time.monotonic() - start, seen.get("env") or {}


# Checks that a stream stalled mid-answer is dropped by the watchdog at its bound, not
# asked again, and fails as a transient claude_no_response connection fault.
@REAL
def test_a_stream_gone_silent_mid_answer_ends_as_a_connection_fault(world, monkeypatch):  # noqa: F811
    out, took, env = _stalled_turn(world, monkeypatch, "stall")
    assert env.get(cr.WATCHDOG_ENV) == "1", "the watchdog's variable reached Claude Code"
    # Claude Code's watchdog dropped the silent stream at its bound, and asked no more.
    assert world.stalls and 9 <= world.stalls[0] < 30 and took < 60, (world.stalls, took)
    assert len(world.messages) == 1
    assert out.status == "failed" and "GOOD" not in out.text
    f = cr.failure_of(out)
    assert (f.kind, f.code) == (classify.AMBIGUOUS, "claude_no_response"), f
    assert f.transient and f.kind in classify.PAUSES
    assert cr.failure_of(out, "glm-coding").kind == classify.AMBIGUOUS


# Checks that a stream stalled after the answer's content never yields the cut answer:
# the turn fails as claude_incomplete_response or completes with a whole later answer.
@REAL
def test_a_stream_gone_silent_after_the_answer_is_never_taken(world, monkeypatch):  # noqa: F811
    out, _took, _env = _stalled_turn(world, monkeypatch, "stall_last", schema=SCHEMA)
    assert world.stalls and world.stalls[0] < 30, world.stalls
    assert "BROKEN" not in out.text
    if out.status != "completed":
        assert out.error["code"] == "claude_incomplete_response", out.error
        assert cr.failure_of(out).kind == classify.AMBIGUOUS
    else:                                     # it asked again and got a whole answer
        assert out.text == '{"what": "GOOD"}'


# Checks that with the variable set to 0 a silent stream waits until the turn's own time
# limit, so setting it to 1 keeps the watchdog on whatever the remote flag says.
@REAL
def test_the_variable_decides_whether_the_watchdog_fires(world, monkeypatch):  # noqa: F811
    out, took, env = _stalled_turn(world, monkeypatch, "stall", watchdog="0", timeout=30)
    assert env.get(cr.WATCHDOG_ENV) == "0"
    assert out.error.get("code") == "haskapTimeout" and took >= 29, (out.error, took)
