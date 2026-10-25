# tests/execution/test_interrupt.py
# Purpose: Checks that a cancel, signal or Ctrl+C stops a run or role promptly and still
#   leaves its record (spans, charges, run_interrupted, run_end, archive, postrun), and that
#   a stuck planner or failing builders still end the record.
# Used by: pytest (scripts/run_tests.py collects it).
# The SDK's arun() swallows a cancellation (by design, for conversation.interrupt()), so a
# role must not read the stopped loop as a prose answer and nudge the model again, and the
# role's wall-clock ceiling must still fire. The role tests use real SDK conversations with
# only litellm's call scripted; the run tests start the real `harness run` in a subprocess
# and read what it wrote.

from __future__ import annotations

import asyncio
import json
import os
import signal
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest
from pydantic import BaseModel

from harness.agents import roles as roles_mod
from harness.agents import sdk_stages
from harness.config import ModelSpec
from harness.decide import postrun
from harness.models import Role
from harness.record.budget import Ledger
from harness.record.observability import TraceLog, Tracer
from tests.support import scripted_model
from tests.support.standin import spending_approval

ROOT = Path(__file__).resolve().parents[2]


# Response schema for the scripted roles: a single answer field.
class _Out(BaseModel):
    answer: str = "done"


FINISH = ("finish", {"message": "done", "answer": "from the model"})


# Scripts litellm's async completion for the SDK and refuses the synchronous path.
# Each call pops a step from state["script"]: "hang" (also when the script is empty), "503",
# ("text", s) or ("finish", args); state["calls"] counts calls and state["hanging"] counts
# calls that reached their hang.
# Returns: the mutable state dict.
@pytest.fixture
def model(monkeypatch):
    import litellm
    import openhands.sdk.llm.llm as llm_mod

    state = {"script": [], "calls": 0, "hanging": 0}

    # Stand-in for litellm_acompletion: plays the next scripted step.
    async def afake(**kw):
        state["calls"] += 1
        step = state["script"].pop(0) if state["script"] else "hang"
        if step == "hang":
            state["hanging"] += 1
            await asyncio.sleep(3600)
        if step == "503":
            raise litellm.ServiceUnavailableError(
                message="503 high demand", llm_provider="anthropic", model="m")
        kind, value = step
        return (scripted_model.text(value) if kind == "text"
                else scripted_model.tool_call("finish", value))

    # Stand-in for litellm_completion: fails the test if the sync path is used.
    def refuse(**kw):
        raise AssertionError("the synchronous completion path was used")

    monkeypatch.setattr(llm_mod, "litellm_acompletion", afake)
    monkeypatch.setattr(llm_mod, "litellm_completion", refuse)
    monkeypatch.setenv("AK", "test-key")
    return state


# Builds run_role keyword arguments for a synthesizer on a scripted Anthropic model.
# Inputs: spec holds extra ModelSpec fields (retry settings).
# Side effects: creates tmp_path/ws.
def _role(tmp_path, config, **spec):
    workspace = tmp_path / "ws"
    workspace.mkdir(exist_ok=True)
    return {
        "role": Role.SYNTHESIZER,
        "spec": ModelSpec(model="anthropic/claude-sonnet-4-6", api_key_env="AK", **spec),
        "message": "do the thing", "response_schema": _Out, "config": config,
        "config_path": ROOT / "config/pipeline.yaml", "workspace": workspace,
        "hook_log": tmp_path / "hooks.jsonl",
    }


# Runs coro as a task and cancels it once ready() holds.
# Returns: seconds from the cancel to the task's end.
# Errors: AssertionError when the task ends first, ready() never holds within 30 s, or the
#   task does not end with CancelledError within 10 s.
async def _cancelled_when(coro, ready) -> float:
    task = asyncio.ensure_future(coro)
    deadline = time.monotonic() + 30
    while not ready():
        assert not task.done(), f"it ended before it could be cancelled: {task}"
        assert time.monotonic() < deadline, "the point to cancel at never came"
        await asyncio.sleep(0.01)
    started = time.monotonic()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, timeout=10)
    return time.monotonic() - started


# A role cancelled during a model call stops after that one call instead of reading the
# swallowed cancel as a prose answer and nudging the model into a second call.
def test_a_role_cancelled_mid_call_stops_instead_of_nudging(config, tmp_path, model):
    model["script"] = ["hang", FINISH]
    asyncio.run(_cancelled_when(roles_mod.run_role(**_role(tmp_path, config)),
                                lambda: model["hanging"] == 1))
    assert model["calls"] == 1


# A role cancelled while the retry decorator waits after a 503 (at least eight seconds
# here) stops within three seconds with no further call.
def test_a_role_cancelled_between_retries_stops_without_waiting_them_out(
        config, tmp_path, model):
    model["script"] = ["503", "503", FINISH, FINISH]
    took = asyncio.run(_cancelled_when(
        roles_mod.run_role(**_role(tmp_path, config, num_retries=5, retry_min_wait=8,
                                   retry_max_wait=64)),
        lambda: model["calls"] == 1))           # the first 503 is in: the retry waits
    assert took < 3
    assert model["calls"] == 1


# The role's wall-clock ceiling raises RoleTimeout on a hung call instead of letting the
# role answer from a second call.
def test_the_role_ceiling_stops_a_hung_role(config, tmp_path, model, monkeypatch):
    model["script"] = ["hang", FINISH]
    monkeypatch.setattr(sdk_stages, "_role_ceiling", lambda _config: 1.0)
    tracer = Tracer(TraceLog(tmp_path / "runs", "run-t"))
    with pytest.raises(sdk_stages.RoleTimeout):
        asyncio.run(sdk_stages.run_traced_role(
            stage="synthesize", tracer=tracer, ledger=None, **_role(tmp_path, config)))
    assert model["calls"] == 1


# A role cancelled after one answered call records a span with outcome interrupted (not
# failed) carrying that call's tokens, and the ledger charges them to the stage.
def test_an_interrupted_role_records_its_span_and_charges_what_it_spent(
        config, tmp_path, model):
    model["script"] = [("text", "thinking out loud"), "hang"]
    tracer = Tracer(TraceLog(tmp_path / "runs", "run-t"))
    ledger = Ledger(run_usd_ceiling=10.0)
    asyncio.run(_cancelled_when(sdk_stages.run_traced_role(
        stage="synthesize", tracer=tracer, ledger=ledger, **_role(tmp_path, config)),
        lambda: model["hanging"] == 1))
    [span] = [s for s in tracer.log.read() if not s.get("tool_name")]
    assert span["outcome"] == "interrupted"
    assert (span["tokens_in"], span["tokens_out"]) == (10, 5)
    assert ledger.tokens == 15
    assert ledger.usd_by_stage.get("synthesize", 0.0) == span["cost_usd"]


# ------------------------------------------------------------------ postrun

# Builds a builder span record for the postrun checks (interrupted, no cost by default).
def _span(stage="build", *, outcome="interrupted", grant="grant-a", tokens=0):
    return {"stage": stage, "role": "builder", "outcome": outcome, "grant_id": grant,
            "tokens_in": tokens, "tokens_out": 0, "cost_usd": 0.0}


# An interrupted call with no tokens expects no proxy row: the proxy writes a row only when
# the provider answers.
def test_a_call_interrupted_before_any_answer_needs_no_proxy_row():
    assert postrun.check_proxy_calls([_span()], []) == []


# An interrupted call that carries tokens was answered, so an empty proxy log is reported
# as proxy-log-missing.
def test_an_interrupted_call_that_was_answered_still_needs_its_rows():
    v = postrun.check_proxy_calls([_span(tokens=900)], [])
    assert {x.invariant for x in v} == {"proxy-log-missing"}


# An uncharged stage whose calls were interrupted is explained as interrupted before the
# provider answered, never as failed.
def test_an_interrupted_stage_is_reported_as_interrupted_not_failed():
    why = postrun.uncharged_stages([_span(), _span()], [])["build"]
    assert "2 interrupted before the provider answered" in why
    assert "failed" not in why


# A span with tokens counts as answered, so its stage is not listed as uncharged.
def test_tokens_on_a_span_are_an_answer_whatever_the_proxy_log_holds():
    assert postrun.uncharged_stages([_span(tokens=15)], []) == {}


# A run interrupted before it had a ticket excuses every phase as interrupted, with reasons
# different from those of a planner that exited with no ticket.
def test_a_run_interrupted_before_it_had_a_ticket_says_so():
    audit = [{"event": "run_start"}, {"event": "run_interrupted"}, {"event": "run_end"}]
    reasons = postrun.not_applicable(audit)
    assert reasons and all("interrupted" in r for r in reasons.values())
    # Said as itself, not as the planner's empty-handed exit it is told from.
    plain = postrun.not_applicable([e for e in audit if e["event"] != "run_interrupted"])
    assert plain.keys() == reasons.keys()
    assert all(reasons[k] != plain[k] for k in reasons)


# ---------------------------------------------------------- the whole run

# Program for the run subprocess: `harness run` with litellm scripted (the spec agent asks a
# question, approaches are answered, each other model answers once and then hangs) and the
# proxy's upstream refused. Formatted with root, hence the doubled braces.
_SCRIPTED_RUN = textwrap.dedent('''
    """`harness run` with litellm scripted and the proxy's upstream refused."""
    import asyncio, json, sys
    sys.path.insert(0, {root!r})
    import openhands.sdk.llm.llm as llm_mod
    from harness.runtime import proxy as proxy_mod
    from tests.support import scripted_model, speedups

    speedups.install()

    answered = set()

    def finish_properties(kw):
        for tool in kw.get("tools") or []:
            fn = tool.get("function", {{}}) if isinstance(tool, dict) else {{}}
            if fn.get("name") == "finish":
                return set((fn.get("parameters") or {{}}).get("properties") or {{}})
        return set()

    async def acompletion(**kw):
        if "ready" in finish_properties(kw):
            # The spec agent, asking the human something.
            return scripted_model.tool_call("finish", {{
                "message": "done", "ready": False, "reply": "Which file is it in?"}})
        if "approaches" in finish_properties(kw):
            return scripted_model.tool_call("finish", {{"message": "done", "approaches": [
                {{"id": f"A{{i}}", "overview": f"approach {{i}}", "tradeoffs": "t"}}
                for i in (1, 2, 3)]}})
        if kw.get("model") not in answered:
            answered.add(kw.get("model"))
            return scripted_model.tool_call("think", {{"thought": "looking"}})
        print("E2E in flight", kw.get("model"), flush=True)
        await asyncio.sleep(3600)

    async def aresponses(**kw):
        print("E2E in flight", kw.get("model"), flush=True)
        await asyncio.sleep(3600)

    def refuse(*a, **kw):
        raise AssertionError("E2E: a call tried to leave the machine")

    llm_mod.litellm_acompletion = acompletion
    llm_mod.litellm_aresponses = aresponses
    llm_mod.litellm_completion = refuse
    llm_mod.litellm_responses = refuse
    proxy_mod._Handler._forward = refuse

    from harness import cli
    raise SystemExit(cli.main(sys.argv[1:]))
''')


# Writes a scratch config: config/agents.yaml with rnd_compare moved to the Anthropic
# chat-completions model, and config/pipeline.yaml with runs, copies and archive under
# tmp_path and a test command that always passes.
# Returns: the scratch pipeline.yaml path.
def _scratch_config(tmp_path: Path) -> Path:
    cfg = tmp_path / "cfg"
    cfg.mkdir()
    agents = (ROOT / "config/agents.yaml").read_text()
    # Compare on the chat-completions path, which the script answers.
    compare = agents.index("  rnd_compare:")
    head, rest = agents[:compare], agents[compare:]
    rest = rest.replace("<<: *openai", "<<: *anthropic", 1).replace(
        '"openai/gpt-5.6-terra"', '"anthropic/claude-sonnet-4-6"', 1)
    (cfg / "agents.yaml").write_text(head + rest)
    pipeline = (ROOT / "config/pipeline.yaml").read_text()
    lines = []
    for line in pipeline.splitlines():
        key = line.split(":", 1)[0]
        if key == "runs_root":
            line = f'runs_root: "{tmp_path / "runs"}"'
        elif key == "test_command":
            line = 'test_command: "true"'
        lines.append(line)
    lines += [f'copy_root: "{tmp_path / "copies"}"',
              f'archive_root: "{tmp_path / "archive"}"',
              'snapshot_root: "haskap-interrupt-test"']
    (cfg / "pipeline.yaml").write_text("\n".join(lines) + "\n")
    return cfg / "pipeline.yaml"


# Writes the run's ticket (T-1, a total_pages fix) to tmp_path/tickets. It is written here
# because the repository's own tickets/ is gitignored and absent from a fresh clone.
# Returns: the ticket path.
def _ticket(tmp_path: Path) -> Path:
    tickets = tmp_path / "tickets"
    tickets.mkdir(exist_ok=True)
    path = tickets / "0001-T-1.md"
    path.write_text(
        "# T-1: total_pages drops the final partial page.\n\n"
        "<!-- haskap-ticket v2 -->\n"
        "<!-- written 2026-01-01 00:00:00Z by spec -->\n\n"
        "## Problem\n\n"
        "src/paginate.py:total_pages computes len(items) // per_page, which "
        "floors, so the final partial page is dropped: total_pages([1,2,3], 2) "
        "returns 1 where it must return 2. Use ceiling division and add a "
        "regression test for the non-exact-multiple case.\n\n"
        "## Expected files\n\n"
        "- src/paginate.py\n- test_paginate.py\n\n"
        "## Definition of done\n\n"
        "1. total_pages([1,2,3], 2) == 2. 2. total_pages([1,2], 2) == 1 still. "
        "3. per_page <= 0 still raises ValueError. 4. test_paginate.py covers "
        "the non-exact-multiple case. 5. The suite passes.\n\n"
        "## Notes\n\n(none)\n")
    return path


# Creates the target git repository with the floor-division total_pages and one commit.
# Returns: the repository path.
def _target(tmp_path: Path) -> Path:
    repo = tmp_path / "target"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "paginate.py").write_text(
        "def total_pages(items, per_page):\n    return len(items) // per_page\n")
    (repo / "test_paginate.py").write_text("def test_nothing():\n    pass\n")
    git = ["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t"]
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-qm", "base"], check=True)
    return repo


_KEYS = {"ANTHROPIC_API_KEY": "sk-test", "OPENAI_API_KEY": "sk-test",
         "GEMINI_API_KEY": "sk-test"}


# Starts the scripted `harness run` (_SCRIPTED_RUN) in a subprocess with test API keys and
# the given CLI arguments, output going to tmp_path/run.log.
# Returns: the process and the log path.
def _launch(tmp_path: Path, *argv: str) -> tuple[subprocess.Popen, Path]:
    config = _scratch_config(tmp_path)
    repo = _target(tmp_path)
    script = tmp_path / "scripted_run.py"
    script.write_text(_SCRIPTED_RUN.format(root=str(ROOT)))
    log = tmp_path / "run.log"
    env = {**os.environ, "OPENHANDS_SUPPRESS_BANNER": "1", "PYTHONUNBUFFERED": "1",
           **_KEYS}
    with log.open("w") as out:
        proc = subprocess.Popen(
            [sys.executable, str(script), "--config", str(config),
             "--tickets-root", str(tmp_path / "tickets"), "--repo", str(repo), *argv,
             *(spending_approval(config) if argv[:1] == ("run",) else [])],
            cwd=tmp_path, env=env, stdout=out, stderr=subprocess.STDOUT,
            stdin=subprocess.PIPE)
    return proc, log


# Waits until the log holds count occurrences of after (and then after the last of them),
# sends sig and waits for the exit; kills the process if it is still running.
# Returns: exit code, seconds from the signal to exit, and the log text.
# Errors: AssertionError when the process exits first or the text is not seen in 120 s.
def _stop_once(proc, log: Path, *, after: str, count: int, sig,
               then: str = "") -> tuple[int, float, str]:
    # True once the log text shows the awaited lines.
    def seen(text: str) -> bool:
        return text.count(after) >= count and then in text[text.rfind(after):]

    try:
        deadline = time.monotonic() + 120
        while not seen(log.read_text(errors="replace")):
            assert proc.poll() is None, log.read_text(errors="replace")[-3000:]
            assert time.monotonic() < deadline, f"never saw {count} x {after!r} then {then!r}"
            time.sleep(0.05)
        started = time.monotonic()
        proc.send_signal(sig)
        code = proc.wait(timeout=60)
    finally:
        if proc.poll() is None:
            proc.kill()
    return code, time.monotonic() - started, log.read_text(errors="replace")


# Finds the run id printed in the log text and reads that run's audit log.
# Returns: the run directory and its audit events.
def _audit(tmp_path: Path, text: str) -> tuple[Path, list[dict]]:
    run_id = next(line.split()[2] for line in text.splitlines()
                  if line.startswith("run id:"))
    run = tmp_path / "runs" / run_id
    return run, [json.loads(line) for line in (run / "audit.jsonl").read_text().splitlines()]


# SIGINT or SIGTERM with every builder in flight exits within 20 s with 128 + signal and
# leaves an interrupted outcome, run_interrupted before run_end, interrupted build spans,
# charged tokens, the postrun report and the archive.
@pytest.mark.slow
@pytest.mark.parametrize("sig", [signal.SIGINT, signal.SIGTERM], ids=["SIGINT", "SIGTERM"])
def test_a_signal_stops_a_run_with_builders_in_flight_and_writes_its_record(
        tmp_path, sig):
    ticket = _ticket(tmp_path)
    proc, log = _launch(tmp_path, "run", "--ticket", str(ticket), "--human-approved")
    # One line per builder in flight: as many as the command line's default team has
    # (harness.workflow.definition.default_definition), not a hard-coded count, so a change
    # to the default team cannot turn into an unexplained timeout.
    from harness.config import load_config
    from harness.workflow import definition as wf

    cfg = ROOT / "config/example-scratch.yaml"
    builders = wf.default_definition(load_config(cfg), cfg)["parameters"]["builders"]
    code, took, text = _stop_once(proc, log, after="E2E in flight",
                                  count=builders, sig=sig)

    assert code == 128 + sig, text[-3000:]
    assert took < 20, f"{took:.1f}s from the signal to exit"

    run, audit = _audit(tmp_path, text)
    names = [e["event"] for e in audit]
    assert {"ticket_outcome", "run_interrupted", "run_end", "archived"} <= set(names)
    [outcome] = [e for e in audit if e["event"] == "ticket_outcome"]
    assert (outcome["status"], outcome["rounds_used"]) == ("interrupted", 1)
    assert names.index("run_interrupted") < names.index("run_end")

    builds = [s for s in (json.loads(line) for line in
                          (run / "spans.jsonl").read_text().splitlines())
              if s["stage"] == "build" and not s.get("tool_name")]
    assert len(builds) == builders and (
        {s["outcome"] for s in builds} == {"interrupted"})
    # The builders that answered once before hanging were charged for it.
    [end] = [e for e in audit if e["event"] == "run_end"]
    assert end["spend"]["tokens"] == sum(s["tokens_in"] + s["tokens_out"]
                                         for s in builds) + 15
    assert end["spend"]["usd_by_stage"].get("build", 0) > 0
    # The post-run report was printed (its header, whatever its verdict).
    header = postrun.format_report([], {}).splitlines()[-1].rsplit(" ", 1)[0]
    assert header in text
    assert (tmp_path / "archive" / run.name).is_dir()


# Ctrl+C at the spec agent's blocking prompt exits 130 within 20 s and records
# run_interrupted then run_end, not spec_no_ticket, and prints `harness spec --session-id`.
# asyncio's Ctrl+C handler only cancels the task, which a blocking read never sees.
@pytest.mark.slow
def test_ctrl_c_at_the_spec_prompt_stops_the_session_and_records_it(tmp_path):
    (tmp_path / "tickets").mkdir()
    proc, log = _launch(tmp_path, "spec", "fix total_pages")
    # "you > " is written by the blocking read itself: the prompt is up.
    code, took, text = _stop_once(proc, log, after="Which file is it in?", count=1,
                                  sig=signal.SIGINT, then="you > ")

    assert code == 130, text[-3000:]
    assert took < 20
    _, audit = _audit(tmp_path, text)
    names = [e["event"] for e in audit]
    assert names[-2:] == ["run_interrupted", "run_end"], names
    assert "spec_no_ticket" not in names
    assert "harness spec --session-id" in text


# A cancelled metered spec run is shown as spec_interrupted, and its second-to-last audit
# event is run_interrupted.
def test_a_stopped_spec_run_reads_as_interrupted(tmp_path, config):
    from harness.agents import spec
    from harness.decide import spec_session
    from harness.record import events
    from harness.ui import reader

    cfg = config.model_copy(update={"runs_root": tmp_path / "runs"})
    session = spec_session.Session(session_id="spec-stop", objective="o")
    spec_session.append(session, "human", "o")

    driving = []

    # Stand-in spec driver: marks that it started, then hangs until cancelled.
    async def drive(tracer, ledger):
        driving.append(True)
        await asyncio.sleep(3600)

    asyncio.run(_cancelled_when(spec.metered_run(
        session=session, run_id="run-stop", config=cfg,
        config_path=tmp_path / "c.yaml", tickets_root=tmp_path, drive=drive),
        lambda: driving))
    view = reader.build_view(tmp_path / "runs" / "run-stop")
    assert view.decision.status == "spec_interrupted"
    assert isinstance(events.parse_all(
        [json.loads(line) for line in
         (tmp_path / "runs" / "run-stop" / "audit.jsonl").read_text().splitlines()]
    )[-2], events.RunInterrupted)


# --------------------------------------------------------------------------
# A planner that returns nothing still ends the run's record
# --------------------------------------------------------------------------

# Program for the run subprocess where every model answers with empty text, so the SDK's
# stuck detector stops the planner.
_PLANNER_STUCK_RUN = textwrap.dedent('''
    """`harness run` where the planner answers with empty messages until the
    SDK's stuck detector stops it -- what claude-fable-5-1 did in the planner
    slot of a high-mode self-audit."""
    import sys
    sys.path.insert(0, {root!r})
    import openhands.sdk.llm.llm as llm_mod
    from harness.runtime import proxy as proxy_mod
    from tests.support import scripted_model, speedups

    speedups.install()

    async def acompletion(**kw):
        return scripted_model.text("")          # empty, every time

    async def aresponses(**kw):
        return scripted_model.text("")

    def refuse(*a, **kw):
        raise AssertionError("E2E: a call tried to leave the machine")

    llm_mod.litellm_acompletion = acompletion
    llm_mod.litellm_aresponses = aresponses
    llm_mod.litellm_completion = refuse
    llm_mod.litellm_responses = refuse
    proxy_mod._Handler._forward = refuse

    from harness import cli
    raise SystemExit(cli.main(sys.argv[1:]))
''')


# A planner the SDK stops as stuck (empty answers every time) records run_failed (stage
# plan, outcome stuck) before run_end, prints the recorded failure, exits nonzero, and the
# reader shows agent_failed as a terminal status rather than a damaged log.
@pytest.mark.slow
def test_a_stuck_planner_ends_the_run_with_a_record_and_a_loud_exit(tmp_path):
    config = _scratch_config(tmp_path)
    repo = _target(tmp_path)
    script = tmp_path / "stuck_run.py"
    script.write_text(_PLANNER_STUCK_RUN.format(root=str(ROOT)))
    log = tmp_path / "run.log"
    env = {**os.environ, "OPENHANDS_SUPPRESS_BANNER": "1", "PYTHONUNBUFFERED": "1", **_KEYS}
    with log.open("w") as out:
        proc = subprocess.run(
            [sys.executable, str(script), "--config", str(config),
             "--tickets-root", str(tmp_path / "tickets"), "--repo", str(repo),
             "run", "make the thing work", *spending_approval(config)],
            cwd=tmp_path, env=env, stdout=out, stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL, timeout=300, check=False)
    text = log.read_text(errors="replace")
    assert proc.returncode != 0, "a failed run exited 0"

    runs = [d for d in (tmp_path / "runs").iterdir() if d.name.startswith("run-")]
    assert len(runs) == 1
    audit = [json.loads(line) for line in (runs[0] / "audit.jsonl").read_text().splitlines()]
    names = [e["event"] for e in audit]
    assert "run_failed" in names, names
    assert "run_end" in names, "the record was left without an end"
    assert names.index("run_failed") < names.index("run_end")
    [failed] = [e for e in audit if e["event"] == "run_failed"]
    assert failed["stage"] == "plan" and failed["outcome"] == "stuck", failed
    # Loud: the failure it recorded is the one it printed.
    assert failed["detail"] and failed["detail"].splitlines()[0] in text, text[-1500:]

    # The reader sees an outcome, not a damaged log.
    from harness.ui import reader
    view = reader.build_view(runs[0])
    # A planner the SDK found stuck is the agent's outcome, not a harness
    # fault: shown as an agent that could not finish.
    assert view.decision.status == "agent_failed"
    assert "plan" in view.decision.reason
    assert view.decision.status in reader.TERMINAL_STATUSES


# The stuck-planner program with approaches answered and every other call raising, so every
# builder fails.
_EVERY_BUILDER_FAILS_RUN = _PLANNER_STUCK_RUN.replace(
    '''async def acompletion(**kw):
    return scripted_model.text("")          # empty, every time''',
    '''def finish_properties(kw):
    for tool in kw.get("tools") or []:
        fn = tool.get("function", {{}}) if isinstance(tool, dict) else {{}}
        if fn.get("name") == "finish":
            return set((fn.get("parameters") or {{}}).get("properties") or {{}})
    return set()

async def acompletion(**kw):
    if "approaches" in finish_properties(kw):
        return scripted_model.tool_call("finish", {{"message": "done", "approaches": [
            {{"id": f"A{{i}}", "overview": f"approach {{i}}", "tradeoffs": "t"}}
            for i in (1, 2)]}})
    raise RuntimeError("E2E: the provider is down")    # every builder fails''')
assert _EVERY_BUILDER_FAILS_RUN != _PLANNER_STUCK_RUN


# A run whose every builder fails (an ExceptionGroup) still records run_failed with stage
# build and run_end, and exits nonzero.
@pytest.mark.slow
def test_a_run_whose_every_builder_failed_still_writes_its_record(tmp_path):
    config = _scratch_config(tmp_path)
    repo = _target(tmp_path)
    ticket = _ticket(tmp_path)
    script = tmp_path / "builders_fail.py"
    script.write_text(_EVERY_BUILDER_FAILS_RUN.format(root=str(ROOT)))
    env = {**os.environ, "OPENHANDS_SUPPRESS_BANNER": "1", "PYTHONUNBUFFERED": "1", **_KEYS}
    proc = subprocess.run(
        [sys.executable, str(script), "--config", str(config),
         "--tickets-root", str(tmp_path / "tickets"), "--repo", str(repo),
         "run", "--ticket", str(ticket), *spending_approval(config)],
        cwd=tmp_path, env=env, capture_output=True, text=True, stdin=subprocess.DEVNULL,
        timeout=300, check=False)
    text = proc.stdout + proc.stderr
    assert proc.returncode != 0
    runs = [d for d in (tmp_path / "runs").iterdir() if d.name.startswith("run-")]
    assert len(runs) == 1, text[-2000:]
    names = [json.loads(x)["event"] for x in (runs[0] / "audit.jsonl").read_text().splitlines()]
    assert "run_failed" in names and "run_end" in names, (names[-8:], text[-2500:])
    [failed] = [json.loads(x) for x in (runs[0] / "audit.jsonl").read_text().splitlines()
                if json.loads(x)["event"] == "run_failed"]
    assert failed["stage"] == "build", (failed, text[-3000:])
