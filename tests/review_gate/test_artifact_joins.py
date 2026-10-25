# tests/review_gate/test_artifact_joins.py
# Purpose: Checks that every run artifact (hook lines, spans, proxy grants, spec
#   sessions, ledger charges) carries a clock and a run id, and that the ids join by
#   equality: conversation ids in the spelling of the SDK's directory names, grant ids,
#   ticket, candidate and round on spans, and spec sessions and their runs.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Real components are used where possible: the pathguard subprocess writing a hook
# line, the SDK's persistence path, the proxy's grant table and run_traced_role
# writing spans.

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

from harness.agents import sdk_stages
from harness.config import ModelSpec
from harness.models import Role
from harness.record.observability import TraceLog, Tracer
from harness.runtime.pathguard import conversation_id_of, hook_line
from harness.runtime.proxy import _extract_usage

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config" / "pipeline.yaml"


# --------------------------------------------------------------- the envelope

# Checks the exact field set of a hook line and that it carries ts, run id, role and
# the conversation id as uuid hex.
def test_a_hook_line_carries_a_clock_a_run_its_role_and_its_conversation():
    session = uuid.uuid4()
    line = hook_line({"tool_name": "terminal", "session_id": str(session),
                      "working_dir": "/w"}, "allow", "", run_id="run-x", role="builder")
    assert set(line) == {"ts", "run_id", "role", "conversation_id", "tool_name",
                         "working_dir", "attempted", "decision", "reason"}
    assert line["run_id"] == "run-x" and line["ts"] and line["role"] == "builder"
    assert line["conversation_id"] == session.hex


# Checks that the real pathguard subprocess, given the run id only through
# HARNESS_RUN_ID, writes a hook line with that run id, the conversation hex and a ts.
def test_the_guard_writes_the_envelope_when_it_actually_runs(tmp_path):
    log = tmp_path / "hooks.jsonl"
    conv = uuid.uuid4()
    env = dict(os.environ, HARNESS_CONFIG=str(CONFIG), HARNESS_HOOK_LOG=str(log),
               HARNESS_RUN_ID="run-hooked", OPENHANDS_SUPPRESS_BANNER="1")
    subprocess.run(
        [sys.executable, str(ROOT / "harness/runtime/pathguard.py")],
        input=json.dumps({"event_type": "PreToolUse", "tool_name": "terminal",
                          "tool_input": {"command": "ls"}, "working_dir": str(ROOT),
                          "session_id": str(conv)}),
        capture_output=True, text=True, cwd=ROOT, env=env, check=False)
    row = json.loads(log.read_text().splitlines()[0])
    assert row["run_id"] == "run-hooked"
    assert row["conversation_id"] == conv.hex
    assert row["ts"]


# Checks that the pre-tool-use hook command sets HARNESS_RUN_ID and HARNESS_ROLE.
def test_the_hook_command_hands_the_guard_its_run_id_and_role():
    from harness.agents.roles import pathguard_hooks

    cfg = pathguard_hooks(CONFIG, None, Path("/runs/run-x/hooks.jsonl"),
                          run_id="run-x", role="builder")
    command = cfg.pre_tool_use[0].hooks[0].command
    assert "HARNESS_RUN_ID=run-x " in command and "HARNESS_ROLE=builder " in command


# ------------------------------------------------------------ conversation id

# Checks that conversation_id_of(str(uuid)) equals the directory name the SDK's own
# get_persistence_dir gives, so a change in the SDK fails here.
def test_the_hook_spelling_of_a_conversation_is_its_directory_name(tmp_path):
    from openhands.sdk.conversation.base import BaseConversation

    conv = uuid.uuid4()
    directory = Path(BaseConversation.get_persistence_dir(tmp_path, conv)).name
    assert conversation_id_of(str(conv)) == directory


# Checks through the real run_traced_role that the role span and its tool span carry
# the conversation hex, ticket, builder, candidate and round, and the role span the
# grant id.
def test_a_span_records_the_conversation_its_tool_calls_ran_in(monkeypatch, tmp_path,
                                                               config):
    from tests.review_gate.test_tool_trace import _action, _observation

    conv_id = uuid.uuid4()

    # Stand-in conversation with a fixed id and no agent.
    class _Conversation:
        agent = None
        id = conv_id

    # Stand-in run_role: registers the conversation and a grant, then emits
    # one tool action and its observation.
    async def fake(*, on_event=None, conversation_sink=None, grant_sink=None, **kw):
        conversation_sink.append(_Conversation())
        grant_sink.append("grant-abc")
        on_event(_action("c1", "ls"))
        on_event(_observation("c1", "a.py"))
        return None, _Conversation()

    monkeypatch.setattr(sdk_stages, "run_role", fake)
    monkeypatch.setattr(sdk_stages, "usage_of", lambda c: (0.0, 0, 0))
    monkeypatch.setattr(sdk_stages, "stuck_detected", lambda c: False)

    tracer = Tracer(TraceLog(tmp_path, "run-1"))
    asyncio.run(sdk_stages.run_traced_role(
        stage="build", tracer=tracer, ledger=None, builder_id="builder-x",
        ticket_id="T-7", candidate_id="candidate-b", round=2, role=Role.BUILDER,
        spec=ModelSpec(model="anthropic/claude-sonnet-4-6"), message="m",
        response_schema=None, config=config, config_path=tmp_path / "c.yaml"))

    spans = tracer.log.read()
    assert len(spans) == 2
    for s in spans:
        assert s["conversation_id"] == conv_id.hex
        assert (s["ticket_id"], s["builder_id"], s["candidate_id"], s["round"]) == (
            "T-7", "builder-x", "candidate-b", 2)
    role_span = next(s for s in spans if not s["tool_name"])
    assert role_span["grant_id"] == "grant-abc"


# ------------------------------------------------------------------ grant id

# Checks that the LLM client gets an hx- token, the grant sink gets the grant id, and
# the proxy maps the token to that grant with the builder's role and id.
def test_the_client_is_handed_a_token_and_the_span_its_grant_id(tmp_path):
    from harness.agents import roles

    sink: list[str] = []
    with roles.egress(runs_root=tmp_path, run_id="run-g") as proxy:
        llm = roles.build_llm(ModelSpec(model="anthropic/claude-sonnet-4-6"),
                              usage_id="u", role=Role.BUILDER,
                              builder_id="builder-x", grant_sink=sink)
    token = llm.api_key.get_secret_value()
    assert token.startswith("hx-")
    assert sink and sink[0].startswith("grant-"), sink
    grant = proxy.state.grant_for(token)
    assert grant.grant_id == sink[0]
    assert (grant.role, grant.builder_id) == ("builder", "builder-x")


# --------------------------------------------------------------- token counts

# Checks that Anthropic usage adds cache reads and cache writes to input and output
# tokens.
def test_cached_prompt_tokens_count_for_anthropic():
    body = json.dumps({"usage": {"input_tokens": 12, "output_tokens": 300,
                                 "cache_read_input_tokens": 70_000,
                                 "cache_creation_input_tokens": 5_000}}).encode()
    assert _extract_usage(body) == 75_312


# Checks that an OpenAI total_tokens (Responses or Chat Completions) is used as given.
@pytest.mark.parametrize("usage", [
    {"total_tokens": 9_000, "input_tokens": 1, "output_tokens": 1},           # Responses
    {"total_tokens": 9_000, "prompt_tokens": 1, "completion_tokens": 1},      # Chat Completions
], ids=["openai-responses", "openai-chat"])
def test_a_provider_total_is_taken_as_given(usage):
    assert _extract_usage(json.dumps({"usage": usage}).encode()) == 9_000


# ---------------------------------------------------------------- spec session

# Checks that a spec session's run ids survive save and load.
def test_a_session_remembers_every_run_that_was_a_turn_of_it(tmp_path):
    from harness.decide import spec_session

    s = spec_session.Session(session_id="spec-abc", objective="o")
    spec_session.append(s, "human", "o")
    s.run_ids.extend(["run-1", "run-2"])
    spec_session.save(s, tmp_path)
    assert spec_session.load(tmp_path, "spec-abc").run_ids == ["run-1", "run-2"]


# Checks through the real spec.metered_run that the session lists the run and the
# run's first event, spec_start, names the session, even when the turn fails.
def test_a_spec_run_joins_itself_to_its_session_both_ways(monkeypatch, tmp_path,
                                                          config):
    from harness.agents import spec
    from harness.decide import spec_session
    from harness.record.audit import AuditLog

    cfg = config.model_copy(update={"runs_root": tmp_path / "runs"})
    session = spec_session.Session(session_id="spec-join", objective="o")
    spec_session.append(session, "human", "o")

    # Stand-in spec turn that fails at once.
    async def drive(tracer, ledger):
        raise RuntimeError("provider down")

    with pytest.raises(RuntimeError):
        asyncio.run(spec.metered_run(
            session=session, run_id="run-join", config=cfg,
            config_path=tmp_path / "c.yaml", tickets_root=tmp_path, drive=drive))
    assert spec_session.load(tmp_path, "spec-join").run_ids == ["run-join"]
    entries = AuditLog(tmp_path / "runs", "run-join").entries()
    assert entries[0]["event"] == "spec_start"
    assert entries[0]["session_id"] == "spec-join"


# --------------------------------------------------------------- persistence

# Checks that the plan and compare stages pass the run's conversations directory as
# resume_dir, no replay origin, and the run id.
@pytest.mark.parametrize("stage_fn", ["plan", "compare"])
def test_plan_and_compare_persist_their_conversations(monkeypatch, tmp_path, config,
                                                      ticket, stage_fn):
    seen = {}

    # Stand-in run_traced_role: records its arguments and returns no result.
    async def fake(**kwargs):
        seen.update(kwargs)
        return None, None

    monkeypatch.setattr(sdk_stages, "run_traced_role", fake)
    cfg = config.model_copy(update={"runs_root": tmp_path})
    kwargs = {"objective": "o"} if stage_fn == "plan" else {"ticket": ticket}
    with pytest.raises(RuntimeError):
        asyncio.run(getattr(sdk_stages, stage_fn)(
            config=cfg, config_path=tmp_path / "c.yaml", run_id="run-p", **kwargs))
    assert seen["resume_dir"] == tmp_path / "run-p" / "conversations"
    assert seen["replay_from"] is None
    assert seen["run_id"] == "run-p"




# Checks through the real run_traced_role that a builder's spend is charged once with
# stage, role, builder id, the table-priced cost and the token total.
def test_a_builder_s_spend_is_charged_to_its_role_and_its_id(monkeypatch, tmp_path,
                                                             config):
    # Stand-in conversation with a random id and no agent.
    class _Conversation:
        agent = None
        id = uuid.uuid4()

    # Stand-in run_role: registers the conversation and returns no result.
    async def fake(*, conversation_sink=None, **kw):
        conversation_sink.append(_Conversation())
        return None, _Conversation()

    charges = []

    from harness.record.budget import Ledger

    # Real Ledger that also records each charge's arguments.
    class _Ledger(Ledger):
        # Creates the ledger with a $100 run ceiling.
        def __init__(self):
            super().__init__(run_usd_ceiling=100.0)

        # Records the charge, then charges the real ledger.
        def charge(self, **kw):
            charges.append(kw)
            super().charge(**kw)

    monkeypatch.setattr(sdk_stages, "run_role", fake)
    monkeypatch.setattr(sdk_stages, "usage_of", lambda c: (0.25, 100, 10))
    monkeypatch.setattr(sdk_stages, "stuck_detected", lambda c: False)
    asyncio.run(sdk_stages.run_traced_role(
        stage="build", tracer=Tracer(TraceLog(tmp_path, "r")), ledger=_Ledger(),
        builder_id="builder-x", candidate_id="candidate-a", round=1,
        role=Role.BUILDER, spec=ModelSpec(model="anthropic/claude-sonnet-4-6"),
        message="m", response_schema=None, config=config,
        config_path=tmp_path / "c.yaml"))
    # The calculated cost of its tokens at the table's prices, not the cost
    # the SDK reported: one table prices every call in a run.
    from harness.record import prices

    want = prices.price_of("anthropic/claude-sonnet-4-6").cost(prices.Usage(prompt=100, output=10))
    assert charges == [{"stage": "build", "role": "builder", "builder_id": "builder-x",
                        "cost_usd": pytest.approx(want), "tokens": 110}]


# Checks that the span's token and cache-read/cache-write counts are read from the
# SDK conversation's combined metrics.
def test_a_span_says_how_much_of_its_prompt_came_from_cache(monkeypatch, tmp_path,
                                                            config):
    from types import SimpleNamespace

    usage = SimpleNamespace(prompt_tokens=73_891, completion_tokens=1_745,
                            cache_read_tokens=57_920, cache_write_tokens=15_961)
    metrics = SimpleNamespace(accumulated_cost=0.068957,
                              accumulated_token_usage=usage)

    # Stand-in conversation whose stats report fixed token and cache usage.
    class _Conversation:
        agent = None
        id = uuid.uuid4()
        conversation_stats = SimpleNamespace(get_combined_metrics=lambda: metrics)

    # Stand-in run_role: registers the conversation and returns no result.
    async def fake(*, conversation_sink=None, **kw):
        conversation_sink.append(_Conversation())
        return None, _Conversation()

    monkeypatch.setattr(sdk_stages, "run_role", fake)
    monkeypatch.setattr(sdk_stages, "stuck_detected", lambda c: False)
    tracer = Tracer(TraceLog(tmp_path, "r"))
    asyncio.run(sdk_stages.run_traced_role(
        stage="build", tracer=tracer, ledger=None, builder_id="builder-anthropic",
        role=Role.BUILDER, spec=ModelSpec(model="anthropic/claude-sonnet-5"),
        message="m", response_schema=None, config=config,
        config_path=tmp_path / "c.yaml"))
    span = tracer.log.read()[0]
    assert (span["tokens_in"], span["tokens_out"]) == (73_891, 1_745)
    assert (span["tokens_cache_read"], span["tokens_cache_write"]) == (57_920, 15_961)


# Checks that the plan stage passes the run's absolute hooks.jsonl path as hook_log.
def test_the_planner_writes_to_the_run_s_hook_log(monkeypatch, tmp_path, config):
    seen = {}

    # Stand-in run_traced_role: records its arguments and returns no result.
    async def fake(**kwargs):
        seen.update(kwargs)
        return None, None

    monkeypatch.setattr(sdk_stages, "run_traced_role", fake)
    cfg = config.model_copy(update={"runs_root": tmp_path})
    with pytest.raises(RuntimeError):
        asyncio.run(sdk_stages.plan(objective="o", config=cfg,
                                    config_path=tmp_path / "c.yaml", run_id="run-p"))
    assert seen["hook_log"] == tmp_path.resolve() / "run-p" / "hooks.jsonl"


# Checks that the dependency check stage passes the run id, ticket id and the run's
# conversations directory to run_traced_role.
def test_the_dependency_check_carries_the_run_s_identity(monkeypatch, tmp_path, config):
    from harness.models import Approach, Diff
    from harness.record.audit import AuditLog

    seen = {}

    # Stand-in run_traced_role: records its arguments and returns no result.
    async def fake(**kwargs):
        seen.update(kwargs)
        return None, None

    monkeypatch.setattr(sdk_stages, "run_traced_role", fake)
    cfg = config.model_copy(update={"runs_root": tmp_path})
    stages = sdk_stages.make_stages(
        config=cfg, config_path=tmp_path / "c.yaml", run_id="run-d",
        audit=AuditLog(tmp_path, "run-d"),
        approaches=[Approach(id="A0", summary="s", tradeoffs="t")], ticket_id="T-4")
    patch = ("diff --git a/requirements.txt b/requirements.txt\n"
             "--- a/requirements.txt\n+++ b/requirements.txt\n@@ -1 +1,2 @@\n"
             " requests==2.31.0\n+leftpad==1.0.0\n")
    asyncio.run(stages.dependency_check(
        Diff(patch=patch, files=("requirements.txt",), lines_changed=1)))
    assert (seen["run_id"], seen["ticket_id"]) == ("run-d", "T-4")
    assert seen["resume_dir"] == tmp_path / "run-d" / "conversations"


# Checks that `harness weekly` exits 2 and names the run whose log is from another
# schema, not the readable one.
def test_weekly_refuses_runs_from_another_schema_rather_than_aggregating_around(
        monkeypatch, tmp_path, config, capsys):
    import argparse
    import json as _json

    from harness import cli
    from tests.support import audit_fixture as F

    runs = tmp_path / "runs"
    F.finished(runs / "run-new")
    (runs / "run-old").mkdir(parents=True)
    (runs / "run-old" / "audit.jsonl").write_text(
        _json.dumps({"event": "run_start", "objective": "x"}) + "\n")
    monkeypatch.setattr(cli, "_config_for",
                        lambda args: config.model_copy(update={"runs_root": runs}))

    code = cli.cmd_weekly(argparse.Namespace(config="c", sample=5))
    assert code == 2
    err = capsys.readouterr().err
    assert "run-old" in err and "run-new" not in err


# Writes a version 1 spec session file (which has no run ids) under `root`.
def _v1_session(root, session_id="spec-old", ticket_path="tickets/x.md"):
    (root / "sessions").mkdir(parents=True, exist_ok=True)
    (root / "sessions" / f"{session_id}.jsonl").write_text(json.dumps(
        {"v": 1, "session_id": session_id, "objective": "o", "status": "ready",
         "ticket_path": ticket_path, "repo_path": "", "refusals": [], "problems": [],
         "spend_usd": 0.0, "created": "", "updated": ""}) + "\n")


# Checks that loading a v1 session raises SessionError naming v1.
def test_a_session_from_another_format_is_refused_not_defaulted(tmp_path):
    from harness.decide import spec_session

    _v1_session(tmp_path)
    with pytest.raises(spec_session.SessionError, match="v1"):
        spec_session.load(tmp_path, "spec-old")


# Checks that a session header without run_ids raises SessionError naming the field.
def test_a_session_header_missing_a_field_is_refused(tmp_path):
    from harness.decide import spec_session

    s = spec_session.Session(session_id="spec-new", objective="o")
    path = spec_session.save(s, tmp_path)
    head = json.loads(path.read_text().splitlines()[0])
    del head["run_ids"]
    path.write_text(json.dumps(head) + "\n")
    with pytest.raises(spec_session.SessionError, match="run_ids"):
        spec_session.load(tmp_path, "spec-new")


# Checks that find_for_ticket raises SessionError naming an unreadable session
# instead of skipping it.
def test_finding_a_ticket_s_session_says_so_when_a_session_cannot_be_read(tmp_path):
    from harness.decide import spec_session

    _damaged_session(tmp_path)
    with pytest.raises(spec_session.SessionError, match="spec-bad"):
        spec_session.find_for_ticket(tmp_path, tmp_path / "x.md")
    # A session an unsupported development version made is never used, and does not stop
    # the search.
    _v1_session(tmp_path, ticket_path=str(tmp_path / "y.md"))
    (tmp_path / "sessions" / "spec-bad.jsonl").unlink()
    assert spec_session.find_for_ticket(tmp_path, tmp_path / "y.md") is None


# Writes a current-format session file whose header lacks run_ids under `root`.
def _damaged_session(root, session_id="spec-bad"):
    (root / "sessions").mkdir(parents=True, exist_ok=True)
    (root / "sessions" / f"{session_id}.jsonl").write_text(json.dumps(
        {"v": 4, "session_id": session_id, "objective": "o", "status": "ready",
         "ticket_path": "", "repo_path": "", "refusals": [], "problems": [],
         "spend_usd": 0.0, "created": "", "updated": ""}) + "\n")


# Checks that the session listing marks a damaged session as unreadable with the reason, and
# does not list a v1 session (kept on disk).
def test_the_session_list_labels_an_unreadable_session(tmp_path):
    from harness.decide import spec_session

    _damaged_session(tmp_path)
    _v1_session(tmp_path)
    rows = spec_session.listing(tmp_path)
    assert [(r["session_id"], r["status"]) for r in rows] == [("spec-bad", "unreadable")]
    assert "run_ids" in rows[0]["reason"]
    assert (tmp_path / "sessions" / "spec-old.jsonl").is_file()


# Checks that pathguard_hooks refuses a relative hook log path with ValueError.
def test_a_relative_hook_log_is_refused_where_the_hook_is_built():
    from harness.agents.roles import pathguard_hooks

    with pytest.raises(ValueError, match="relative"):
        pathguard_hooks(CONFIG, None, Path("runs/run-x/hooks.jsonl"), run_id="run-x")


# Checks that the hook command run as a shell string from the agent's workspace writes
# its record to the run's hook log and nothing into the workspace.
def test_the_guard_writes_where_it_was_told_whatever_its_working_directory(tmp_path):
    from harness.agents.roles import pathguard_hooks

    workspace = tmp_path / "operator-repo"
    workspace.mkdir()
    log = tmp_path / "runs" / "run-w" / "hooks.jsonl"
    command = pathguard_hooks(CONFIG, None, log, run_id="run-w").pre_tool_use[0].hooks[0].command
    subprocess.run(command, shell=True, cwd=workspace, text=True, capture_output=True,
                   input=json.dumps({"event_type": "PreToolUse", "tool_name": "finish",
                                     "tool_input": {}, "working_dir": str(workspace)}),
                   env=dict(os.environ, OPENHANDS_SUPPRESS_BANNER="1"), check=False)
    assert log.exists(), "the record did not reach the run directory"
    assert not list(workspace.rglob("hooks.jsonl")), "the guard wrote into the workspace"
