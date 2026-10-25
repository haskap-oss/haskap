# tests/execution/test_resume.py
# Purpose: Checks that resuming a run replays the finished calls it paid for, from its own
#   lineage and without writing to it, and asks nothing else again.
# Used by: pytest (scripts/run_tests.py collects it).
# The SDK persists conversations and reloads them by id, but persistence alone is not
# resumption: a reloaded conversation sent its task again would get a second task appended
# and be paid for twice. Resumption is the decision not to send.

from __future__ import annotations

import asyncio
import json
import uuid
from pathlib import Path

import pytest
from pydantic import BaseModel

from harness.agents import roles as roles_mod
from harness.agents import sdk_stages
from harness.agents.roles import conversation_key, role_instructions
from harness.config import ModelSpec
from harness.models import Role
from harness.record.budget import Ledger
from tests.support import scripted_model


# Response schema of the calls made here.
class _Out(BaseModel):
    answer: str = "done"


# A second schema with the same fields, so that only the schema's name differs.
class _OtherOut(BaseModel):
    answer: str = "done"


# ------------------------------------------------------------------ identity

# The same role, model, schema, prompt identity and instructions give the same conversation key.
def test_the_same_call_has_the_same_conversation():
    a = conversation_key(Role.SYNTHESIZER, "m", _Out, "the prompt", instructions="told")
    b = conversation_key(Role.SYNTHESIZER, "m", _Out, "the prompt", instructions="told")
    assert a == b and isinstance(a, uuid.UUID)


# Changing the role, model, schema, prompt identity or instructions gives another conversation
# key. A shared key would replay the wrong answer: another round's synthesis, the answer of a
# model a substitute replaced, a blind re-review's own earlier verdict, or a call answered
# without the role's prompt.
@pytest.mark.parametrize("changed", ["role", "model", "schema", "identity", "instructions"])
def test_a_different_call_is_a_different_conversation(changed):
    base = (Role.SYNTHESIZER, "m", _Out, "the prompt", "told")
    other = {
        "role": (Role.SECURITY_REVIEWER, "m", _Out, "the prompt", "told"),
        "model": (Role.SYNTHESIZER, "m2", _Out, "the prompt", "told"),
        "schema": (Role.SYNTHESIZER, "m", _OtherOut, "the prompt", "told"),
        "identity": (Role.SYNTHESIZER, "m", _Out, "another prompt", "told"),
        "instructions": (Role.SYNTHESIZER, "m", _Out, "the prompt", ""),
    }[changed]

    # Computes the conversation key from one tuple of call fields.
    def key(role, model, schema, identity, told):
        return conversation_key(role, model, schema, identity, instructions=told)

    assert key(*base) != key(*other)


# -------------------------------------------------------------- the decision
#
# Against real conversations: a real agent, the SDK's own persistence, a
# conversation closed and then restored from disk by a new `Conversation`
# object. Only the model call is replaced, at litellm's import site. A stand-in
# conversation would skip the SDK's lazy agent initialisation, which a restored
# agent goes through when its finish tool is read.

ROOT = Path(__file__).resolve().parents[2]


# Scripts the SDK's model call at litellm's import site: each call pops the next reply, and an
# empty script fails the call, so a replay that reaches the model cannot pass quietly.
# Returns: the state dict (script, calls). Side effects: sets the AK key.
@pytest.fixture
def model(monkeypatch):
    import openhands.sdk.llm.llm as llm_mod

    state = {"script": [], "calls": 0}

    # Counts the call and returns the next scripted reply (a finish tool call or text).
    # Errors: AssertionError when the script is empty.
    def fake(**kw):
        state["calls"] += 1
        if not state["script"]:
            raise AssertionError("the model was called")
        kind, value = state["script"].pop(0)
        return (scripted_model.tool_call("finish", value, model=kw.get("model", "m"))
                if kind == "finish" else scripted_model.text(value))

    # Async form of fake.
    async def afake(**kw):
        return fake(**kw)

    monkeypatch.setattr(llm_mod, "litellm_completion", fake)
    monkeypatch.setattr(llm_mod, "litellm_acompletion", afake)
    monkeypatch.setenv("AK", "test-key")
    return state


ANSWER = ("finish", {"message": "done", "answer": "from the model"})
ROLES = [Role.SYNTHESIZER,          # no tools, no guard
         Role.SECURITY_REVIEWER]    # tools, and the path guard on every call


# Runs run_role for the role on a scripted Sonnet spec in tmp_path/ws, persisting to `store`
# when given and replaying from `replay_from`.
# Returns: run_role's (answer, conversation).
def _call(tmp_path, config, role, *, store, replay_from=None, sink=None,
          message="do the thing", identity=None):
    workspace = tmp_path / "ws"
    workspace.mkdir(exist_ok=True)
    return asyncio.run(roles_mod.run_role(
        role=role, spec=ModelSpec(model="anthropic/claude-sonnet-4-6", api_key_env="AK"),
        message=message, identity=identity, response_schema=_Out, config=config,
        config_path=ROOT / "config/pipeline.yaml", workspace=workspace,
        hook_log=tmp_path / "hooks.jsonl",
        **({"resume_dir": store} if store is not None else {}),
        replay_from=replay_from, replayed_sink=sink,
    ))


# Counts the user MessageEvents in a conversation's state.
def _user_messages(conversation) -> int:
    from openhands.sdk.event import MessageEvent

    return sum(1 for e in conversation.state.events
               if isinstance(e, MessageEvent) and e.source == "user")


# Returns: every file under root mapped to its bytes and modification time (ns).
def _tree(root: Path) -> dict[str, tuple[bytes, int]]:
    return {str(p.relative_to(root)): (p.read_bytes(), p.stat().st_mtime_ns)
            for p in sorted(root.rglob("*")) if p.is_file()}


# Provides the origin run's and the resumed run's conversation store paths (not created).
@pytest.fixture
def stores(tmp_path):
    return tmp_path / "run-origin" / "conversations", tmp_path / "run-resumed" / "conversations"


# A finished call is replayed from the origin store: the model is not called, the task is not
# sent again, and the caller's sink is told.
@pytest.mark.parametrize("role", ROLES, ids=lambda r: r.value)
def test_a_finished_call_is_replayed_from_the_origin_store(model, tmp_path, config,
                                                            stores, role):
    origin, own = stores
    model["script"] = [ANSWER]
    first, _ = _call(tmp_path, config, role, store=origin)
    assert first.answer == "from the model" and model["calls"] == 1

    sink: list[bool] = []
    again, restored = _call(tmp_path, config, role, store=own, replay_from=origin,
                            sink=sink)
    assert again.answer == "from the model"
    assert sink == [True]
    assert model["calls"] == 1, "resume called the model again"
    assert _user_messages(restored) == 1, "resume sent the task again"


# Builds the conversation key as computed before the role's instructions were part of it (role,
# model, schema name and identity digest); calls recorded under it were not answered with them.
# Returns: the key's hex.
def _pre_fix_key(role, model, schema, identity) -> str:
    import hashlib

    digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()
    return uuid.uuid5(roles_mod._CONVERSATION_NS,
                      f"{role.value}|{model}|{schema.__name__}|{digest}").hex


# A conversation stored under the older key, which names no instructions, is not replayed: the
# call is made again under the instructions and the old record is kept unchanged.
@pytest.mark.parametrize("role", ROLES, ids=lambda r: r.value)
def test_a_call_recorded_without_the_role_s_instructions_is_made_again(
        model, tmp_path, config, stores, role):
    origin, own = stores
    model["script"] = [ANSWER]
    _call(tmp_path, config, role, store=origin)
    [made] = list(origin.iterdir())
    old = _pre_fix_key(role, "anthropic/claude-sonnet-4-6", _Out, "do the thing")
    assert made.name != old, "the key now names the instructions"
    made.rename(origin / old)             # the store as the old version wrote it

    model["script"] = [("finish", {"message": "done", "answer": "made again"})]
    sink: list[bool] = []
    again, _ = _call(tmp_path, config, role, store=own, replay_from=origin, sink=sink)
    assert again.answer == "made again" and model["calls"] == 2
    assert sink == [], "nothing was replayed"
    assert [d.name for d in origin.iterdir()] == [old], "the old record is kept as it was"


# A call the resumed run never reached but the run before it finished is replayed from that run
# (the lineage, nearest first) into the run's own store, without calling the model or writing
# to the older run.
@pytest.mark.parametrize("role", ROLES, ids=lambda r: r.value)
def test_a_call_finished_two_runs_back_is_replayed_when_the_middle_run_never_reached_it(
        model, tmp_path, config, stores, role):
    origin, own = stores
    model["script"] = [ANSWER]
    _call(tmp_path, config, role, store=origin)
    middle = tmp_path / "run-middle"
    middle.mkdir()
    (middle / "audit.jsonl").write_text(json.dumps(
        {"event": "run_start", "run_id": "run-middle", "resumed_from": "run-origin"}) + "\n")
    before = _tree(origin)
    sink: list[bool] = []
    again, _ = _call(tmp_path, config, role, store=own, replay_from=middle / "conversations",
                     sink=sink)
    assert again.answer == "from the model" and sink == [True]
    assert model["calls"] == 1, "the call finished two runs back was asked again"
    assert [d.name for d in own.iterdir()] == [d.name for d in origin.iterdir()]
    assert _tree(origin) == before, "the older run is only read"


# Replaying leaves the origin's store, the record of the earlier run, exactly as it was, and puts
# the replayed conversation in the resumed run's own store.
@pytest.mark.parametrize("role", ROLES, ids=lambda r: r.value)
def test_replay_leaves_the_origin_store_exactly_as_it_was(model, tmp_path, config,
                                                          stores, role):
    origin, own = stores
    model["script"] = [ANSWER]
    _call(tmp_path, config, role, store=origin)
    before = _tree(origin)

    _call(tmp_path, config, role, store=own, replay_from=origin, sink=[])
    assert _tree(origin) == before, "replaying wrote to the origin's store"
    [key] = [p.name for p in origin.iterdir()]
    assert (own / key / "base_state.json").exists(), (
        "the replayed conversation is not in the resumed run's own store")


# A call that never finished (it ended in prose twice, nudge included) is not continued: it is
# made fresh in the run's own store and the origin is not written.
@pytest.mark.parametrize("role", ROLES, ids=lambda r: r.value)
def test_a_call_that_never_finished_is_made_fresh_in_the_run_s_own_store(
        model, tmp_path, config, stores, role):
    origin, own = stores
    model["script"] = [("text", "I think the answer is 42."), ("text", "42.")]
    first, _ = _call(tmp_path, config, role, store=origin)
    assert first is None
    before = _tree(origin)

    model["script"] = [ANSWER]
    sink: list[bool] = []
    out, made = _call(tmp_path, config, role, store=own, replay_from=origin, sink=sink)
    assert out.answer == "from the model"
    assert sink == [] and model["calls"] == 3
    assert _user_messages(made) == 1, "the origin's unfinished conversation was continued"
    assert _tree(origin) == before


# Without replay_from a run writes its own store and replays nothing.
def test_without_an_origin_a_run_never_replays(model, tmp_path, config, stores):
    origin, own = stores
    model["script"] = [ANSWER, ("finish", {"message": "done", "answer": "fresh"})]
    _call(tmp_path, config, Role.SYNTHESIZER, store=origin)
    sink: list[bool] = []
    out, _ = _call(tmp_path, config, Role.SYNTHESIZER, store=own, sink=sink)
    assert out.answer == "fresh" and sink == [] and model["calls"] == 2


# Two prompts differing only in run-specific text, under the same declared identity, are the
# same call and replay.
def test_the_identity_decides_not_the_prompt_text(model, tmp_path, config, stores):
    origin, own = stores
    model["script"] = [ANSWER]
    _call(tmp_path, config, Role.SYNTHESIZER, store=origin,
          message="work in /runs/a/wt", identity="work in <worktree>")
    sink: list[bool] = []
    out, _ = _call(tmp_path, config, Role.SYNTHESIZER, store=own, replay_from=origin,
                   sink=sink, message="work in /runs/b/wt", identity="work in <worktree>")
    assert sink == [True] and out.answer == "from the model" and model["calls"] == 1


# A persisted conversation's directory is named by its conversation key's hex.
def test_a_persisted_conversation_lives_under_its_key(model, tmp_path, config, stores):
    origin, _ = stores
    model["script"] = [ANSWER]
    _call(tmp_path, config, Role.SYNTHESIZER, store=origin)
    key = conversation_key(Role.SYNTHESIZER, "anthropic/claude-sonnet-4-6", _Out,
                           "do the thing", instructions=role_instructions(Role.SYNTHESIZER, config))
    assert [d.name for d in origin.iterdir()] == [key.hex]


# With no store directory nothing is persisted.
def test_persistence_is_off_when_no_directory_is_given(model, tmp_path, config):
    model["script"] = [ANSWER]
    _call(tmp_path, config, Role.SYNTHESIZER, store=None)
    assert not list(tmp_path.rglob("conversations"))


# roles.py never reads the agent's tools_map, which the SDK initialises lazily; the finish tool
# is built from the response schema.
def test_reading_an_answer_never_touches_the_agent():
    import ast

    tree = ast.parse(Path(roles_mod.__file__).read_text(encoding="utf-8"))
    uses = [n.lineno for n in ast.walk(tree)
            if isinstance(n, ast.Attribute) and n.attr == "tools_map"]
    assert not uses, f"roles.py reads tools_map at lines {uses}"


# ------------------------------------------------------------- the artifacts

# The run's ledger, keeping every charge for the test to read.
class _Ledger(Ledger):
    # Creates a ledger with a $100 run ceiling and an empty charge list.
    def __init__(self):
        super().__init__(run_usd_ceiling=100.0)
        self.charges = []

    # Records the charge's arguments, then charges as the ledger does.
    def charge(self, **kw):
        self.charges.append(kw)
        super().charge(**kw)


# A replayed call's span has outcome replayed, zero cost and tokens and no grant, and nothing is
# charged: usage_of would report the origin's tokens, which were charged then.
def test_a_replayed_call_costs_nothing_and_says_so(monkeypatch, tmp_path, config):
    from harness.record.observability import TraceLog, Tracer

    # Stand-in conversation with no agent.
    class _Conv:
        agent = None

    # Stand-in run_role: reports a replay to the sink and returns an empty answer.
    async def fake(*, replayed_sink=None, grant_sink=None,
                   conversation_sink=None, on_event=None, **kw):
        if replayed_sink is not None:
            replayed_sink.append(True)
        return _Out(), _Conv()

    monkeypatch.setattr(sdk_stages, "run_role", fake)
    monkeypatch.setattr(sdk_stages, "usage_of", lambda c: (9.99, 70000, 4000))
    monkeypatch.setattr(sdk_stages, "stuck_detected", lambda c: False)

    ledger = _Ledger()
    tracer = Tracer(TraceLog(tmp_path, "run-r"))
    asyncio.run(sdk_stages.run_traced_role(
        stage="synthesize", tracer=tracer, ledger=ledger,
        role=Role.SYNTHESIZER, spec=ModelSpec(model="anthropic/claude-sonnet-4-6"),
        message="m", response_schema=_Out, config=config,
        config_path=tmp_path / "c.yaml"))

    span = json.loads((tmp_path / "run-r" / "spans.jsonl").read_text().splitlines()[0])
    assert span["outcome"] == "replayed"
    assert span["cost_usd"] == 0.0 and span["tokens_in"] == 0
    assert span["grant_id"] is None
    assert not ledger.charges, "a replayed call was charged a second time"
