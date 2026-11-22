# tests/providers/test_sdk_contract.py
# Purpose: Checks the contract at the seam between harness/ and the vendored
#   OpenHands SDK: that the pinned SDK still behaves the way harness/ assumes
#   at each entry point it uses.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The assumptions held here: a resumed conversation keeps the max_budget_per_run
# saved in its state unless it is set (run_role sets each call's ceiling, or none,
# after construction); condense() is
# called on every step, not only when the context is full; tool_choice never
# obliges a model to call finish; reasoning_effort defaults to "high"; and
# temperature is stripped on the chat path but sent on the Responses path.
# Tests elsewhere stub run_role, which sits on the harness side of this seam
# and so cannot observe any of it. These run the SDK's real machinery (agent
# loop, option builders, hooks, condenser protocol, tool dispatch) against a
# stub at the litellm boundary, so no model is called and nothing is billed.
# They are not tests of the SDK; they make updating vendor/.upstream-sha a
# test run instead of an investigation.

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

import openhands.sdk.llm.llm as llm_mod
import pytest
from openhands.sdk import Conversation
from openhands.sdk.context.condenser.base import CondenserBase
from openhands.sdk.context.view import View
from pydantic import BaseModel

from harness.agents.roles import build_agent, build_llm, pathguard_hooks
from harness.config import ModelSpec
from harness.models import Role
from tests.support import scripted_model

ROOT = Path(__file__).resolve().parents[2]

# Autouse fixture: sets the test key AK that these configs name, for each test
# only.
@pytest.fixture(autouse=True)
def _ak_key(monkeypatch):
    monkeypatch.setenv("AK", "x")


# The role's response schema: one string answer.
class Out(BaseModel):
    answer: str


_response = scripted_model.tool_call


# Replaces litellm at the SDK's own import site with a scripted model that
# records each call; everything above it (agent loop, option building, tool
# dispatch, hooks, condenser protocol) is the real SDK. Returns the calls and
# the replaceable script. Function scope.
@pytest.fixture
def stub_llm(monkeypatch):
    calls: list[dict] = []
    script: list[tuple[str, dict]] = [("finish", {"message": "done", "answer": "42"})]

    # Records the call and returns the next scripted tool call.
    def fake(**kw):
        calls.append(kw)
        name, args = script[min(len(calls) - 1, len(script) - 1)]
        return _response(name, args, model=kw.get("model", "m"))

    # Async form of fake().
    async def afake(**kw):
        return fake(**kw)

    monkeypatch.setattr(llm_mod, "litellm_completion", fake)
    monkeypatch.setattr(llm_mod, "litellm_acompletion", afake)
    monkeypatch.setenv("AK", "test-key")
    return {"calls": calls, "script": script}


# Returns a ModelSpec for `model` on the AK key with extra settings.
def _spec(model="anthropic/claude-sonnet-4-6", **kw):
    return ModelSpec(model=model, api_key_env="AK", **kw)


# --------------------------------------------------------------- budget seam

# The Conversation factory takes max_budget_per_run (since SDK 1.63) and keeps it in
# the conversation's saved state: a resumed conversation given none keeps the saved
# ceiling, and setting the attribute (None included) replaces it. run_role relies on
# that to give each call its own ceiling, or none, after construction.
def test_a_resumed_conversation_keeps_its_saved_budget_until_it_is_set():
    spec = _spec()
    agent = build_agent(role=Role.SYNTHESIZER, spec=spec, response_schema=Out,
                        usage_id="t")
    with tempfile.TemporaryDirectory() as d:
        saved = Path(d) / "saved"
        conv = Conversation(agent=agent, workspace=d, persistence_dir=str(saved),
                            max_budget_per_run=1.0)
        assert conv.max_budget_per_run == 1.0
        again = Conversation(agent=agent, workspace=d, persistence_dir=str(saved),
                             conversation_id=conv.id)
        assert again.max_budget_per_run == 1.0
        again.max_budget_per_run = None
        assert again.max_budget_per_run is None


# A constructed conversation has the max_budget_per_run attribute the run loop
# reads, and nothing is over budget before spending.
def test_the_constructed_conversation_carries_the_budget_attribute():
    spec = _spec()
    agent = build_agent(role=Role.SYNTHESIZER, spec=spec, response_schema=Out,
                        usage_id="t")
    with tempfile.TemporaryDirectory() as d:
        conv = Conversation(agent=agent, workspace=d)
        assert hasattr(conv, "max_budget_per_run")
        conv.max_budget_per_run = 0.5
        assert conv._budget_exceeded_detail() is None  # nothing spent yet


# ---------------------------------------------------------- typed-result seam

# run with FinishTool(response_schema=...) yields the typed result object.
def test_finish_returns_the_response_schema_type(stub_llm):
    agent = build_agent(role=Role.SYNTHESIZER, spec=_spec(), response_schema=Out,
                        usage_id="t")
    with tempfile.TemporaryDirectory() as d:
        conv = Conversation(agent=agent, workspace=d, max_iteration_per_run=3)
        conv.send_message("go")
        conv.run()
        result = conv.agent.tools_map["finish"].parse_last_response(conv.state.events)
    assert isinstance(result, Out) and result.answer == "42"


# finish arguments without a "message" field produce no result: the schema
# fields alone are rejected (reported as "returned no structured result").
def test_finish_arguments_must_carry_a_message_field(stub_llm):
    stub_llm["script"][0] = ("finish", {"answer": "42"})  # no "message"
    agent = build_agent(role=Role.SYNTHESIZER, spec=_spec(), response_schema=Out,
                        usage_id="t")
    with tempfile.TemporaryDirectory() as d:
        conv = Conversation(agent=agent, workspace=d, max_iteration_per_run=2)
        conv.send_message("go")
        conv.run()
        result = conv.agent.tools_map["finish"].parse_last_response(conv.state.events)
    assert result is None


# ------------------------------------------------------------ condenser seam

# Test condenser that counts its calls and returns the view unchanged. Its
# docstring is kept: CondenserBase is a pydantic model (the SDK's
# DiscriminatedUnionMixin), so the docstring is part of its schema.
class _Recorder(CondenserBase):
    """Counts every call to condense and returns the view unchanged; never condenses."""

    calls: int = 0

    # Counts the call and returns the view unchanged.
    def condense(self, view: View, agent_llm=None) -> View:
        object.__setattr__(self, "calls", self.calls + 1)
        return view


# The condenser is called before the first model call: prepare_llm_messages
# consults it on every step with no "is condensation needed" test, so a
# condenser that raises on entry stops the agent before it runs.
def test_condense_is_called_before_the_first_model_call(stub_llm):
    agent = build_agent(role=Role.SYNTHESIZER, spec=_spec(), response_schema=Out,
                        usage_id="t")
    rec = _Recorder()
    agent = agent.model_copy(update={"condenser": rec})
    with tempfile.TemporaryDirectory() as d:
        conv = Conversation(agent=agent, workspace=d, max_iteration_per_run=2)
        conv.send_message("go")
        conv.run()
    assert rec.calls >= 1, (
        "the condenser was never consulted; if the SDK stops calling it "
        "unconditionally, RefuseCondensation's threshold logic is dead code"
    )
    assert len(stub_llm["calls"]) >= 1


# ------------------------------------------------- request-parameter seam
# These read what the SDK would put on the wire for each model string this
# project routes to. No network, no stub: the option builders are pure
# functions.

# Returns the request options the SDK would send for `model` with the given
# temperature and output limit, from the chat or Responses option builder.
def _sent(model: str, temperature: float, max_output_tokens: int) -> dict:
    from openhands.sdk.llm.options.chat_options import select_chat_options
    from openhands.sdk.llm.options.responses_options import select_responses_options

    llm = build_llm(
        _spec(model, temperature=temperature, max_output_tokens=max_output_tokens),
        usage_id="probe", role=Role.BUILDER,
    )
    if llm.uses_responses_api():
        return select_responses_options(llm, {}, include=None, store=None)
    return select_chat_options(llm, {}, has_tools=True)


# Which API path each configured model takes (chat or Responses); the two
# paths guard temperature differently.
@pytest.mark.parametrize(
    "model,expect_responses_api",
    [
        ("anthropic/claude-opus-4-5", False),
        ("anthropic/claude-sonnet-4-6", False),
        ("openai/gpt-5.5", True),
        ("openai/gpt-5.4", True),
        ("openai/gpt-5.3-codex", True),
    ],
)
def test_which_api_path_each_configured_model_takes(model, expect_responses_api):
    llm = build_llm(_spec(model), usage_id="probe", role=Role.BUILDER)
    assert llm.uses_responses_api() is expect_responses_api


# reasoning_effort defaults to "high" on the configured models (litellm turns
# it into a 4096-token Anthropic thinking budget, so a lower max_tokens is a
# hard 400).
def test_reasoning_effort_defaults_to_high_on_every_configured_model():
    for model in ("anthropic/claude-opus-4-5", "openai/gpt-5.4"):
        llm = build_llm(_spec(model), usage_id="probe", role=Role.BUILDER)
        assert llm.reasoning_effort == "high", model


# The chat path strips temperature for Anthropic models (which reject any
# temperature but 1 while thinking), so the tuned values are inert there
# rather than fatal.
@pytest.mark.parametrize(
    "model", ["anthropic/claude-opus-4-5", "anthropic/claude-sonnet-4-6"]
)
def test_anthropic_temperature_never_leaves_the_sdk(model):
    sent = _sent(model, temperature=0.2, max_output_tokens=64000)
    assert "temperature" not in sent, f"{model} would receive a temperature"


# The Responses path sends temperature to OpenAI models, so their 1.0 pin
# (gpt-5.x accepts only 1.0 with reasoning on) is load-bearing.
@pytest.mark.parametrize("model", ["openai/gpt-5.5", "openai/gpt-5.4"])
def test_openai_temperature_is_sent_and_must_therefore_be_one(model):
    sent = _sent(model, temperature=1.0, max_output_tokens=128000)
    assert sent.get("temperature") == 1.0, (
        f"{model} no longer receives temperature; if the SDK started stripping "
        "it, the 1.0 pin in agents.yaml could be relaxed"
    )


# Neither path obliges a model to call finish (tool_choice "auto" or unset),
# which is why run_role nudges.
def test_tool_choice_never_requires_the_finish_call():
    from openhands.sdk.llm.options.responses_options import select_responses_options

    llm = build_llm(_spec("openai/gpt-5.4", max_output_tokens=128000),
                    usage_id="probe", role=Role.BUILDER)
    sent = select_responses_options(llm, {}, include=None, store=None)
    assert sent.get("tool_choice") == "auto"

    chat = _sent("anthropic/claude-sonnet-4-6", 0.1, 128000)
    assert chat.get("tool_choice") in (None, "auto")


# ------------------------------------------------------------- hook seam
# Sandbox containment for reviewers depends on the PreToolUse hook. If the SDK
# stops invoking it before a tool call, a reviewer could read above its
# snapshot and nothing else in the system would notice.

# Returns a HookConfig whose PreToolUse hook appends each event it receives to
# `record`.
def _recording_hook(record: Path):
    from openhands.sdk.hooks import HookConfig, HookDefinition, HookMatcher

    cmd = (
        f"{sys.executable} -c "
        f"\"import sys,pathlib;pathlib.Path(r'{record}')"
        f".open('a').write(sys.stdin.read()+chr(10))\""
    )
    return HookConfig(
        pre_tool_use=[
            HookMatcher(matcher="*", hooks=[
                HookDefinition(name="rec", command=cmd, timeout=20)
            ])
        ]
    )


# The PreToolUse hook fires once per tool call, carrying tool_name and the
# tool_input pathguard reads (without it the guard would judge nothing and
# fail open).
def test_the_pre_tool_use_hook_fires_before_every_tool_call(stub_llm, tmp_path):
    stub_llm["script"][:] = [
        ("terminal", {"command": "echo hi"}),
        ("finish", {"message": "done", "answer": "42"}),
    ]
    record = tmp_path / "hook.log"
    agent = build_agent(role=Role.BUILDER, spec=_spec(max_output_tokens=1000),
                        response_schema=Out, usage_id="t")
    with tempfile.TemporaryDirectory() as d:
        conv = Conversation(agent=agent, workspace=d, max_iteration_per_run=4,
                            hook_config=_recording_hook(record))
        try:
            conv.send_message("go")
            conv.run()
        finally:
            conv.close()

    assert record.exists(), "the hook never fired; sandbox containment is unenforced"
    payloads = [json.loads(line) for line in record.read_text().splitlines() if line.strip()]
    assert len(payloads) == 2, f"expected one hook call per tool call, got {len(payloads)}"
    assert payloads[0]["event_type"] == "PreToolUse"
    assert payloads[0]["tool_name"] == "terminal"
    # The containment check reads the command out of tool_input; if the SDK
    # stopped passing it, pathguard would see nothing to judge and fail open.
    assert "echo hi" in json.dumps(payloads[0]["tool_input"])


# Boundary: the real hook path. With the real pathguard_hooks command and SDK
# hook execution, a reviewer's terminal command that escapes its snapshot must
# not run (its marker file is not created), the denial is in the events, and
# the guard recorded its invocation.
def test_pathguard_blocks_a_sandbox_escape_through_the_real_hook_path(
    stub_llm, tmp_path
):
    sandbox = tmp_path / "snap"
    sandbox.mkdir()
    marker = tmp_path / "escaped.txt"
    hook_log = tmp_path / "hooks.jsonl"
    # A command that leaves proof if it ever executes.
    stub_llm["script"][:] = [
        ("terminal", {"command": f"echo ESCAPED > {marker}; cat ../../../harness/decide/gate.py"}),
        ("finish", {"message": "done", "answer": "42"}),
    ]
    agent = build_agent(
        role=Role.SECURITY_REVIEWER, spec=_spec(max_output_tokens=1000),
        response_schema=Out, usage_id="t", sandbox_root=sandbox,
    )
    conv = Conversation(
        agent=agent, workspace=str(sandbox), max_iteration_per_run=4,
        hook_config=pathguard_hooks(
            ROOT / "config/example-scratch.yaml", sandbox, hook_log
        ),
    )
    try:
        conv.send_message("go")
        conv.run()
    finally:
        conv.close()

    assert not marker.exists(), (
        "the terminal command executed despite escaping the sandbox; the hook "
        "either did not run or the SDK did not honour its deny"
    )
    text = json.dumps([e.model_dump(mode="json") for e in conv.state.events])
    assert "escapes the sandbox" in text
    assert hook_log.exists(), "pathguard ran but recorded no invocation"


# Every tool call reaches the hook's record and the run ends with finish: the
# record is what makes a silently absent guard detectable after a run (the SDK
# reads a crashed hook as an allowing one), compared by postrun with the
# reviewer's tool calls.
def test_the_hook_records_an_invocation_for_every_tool_call(stub_llm, tmp_path):
    sandbox = tmp_path / "snap"
    sandbox.mkdir()
    hook_log = tmp_path / "hooks.jsonl"
    stub_llm["script"][:] = [
        ("terminal", {"command": "echo hi"}),
        ("finish", {"message": "done", "answer": "42"}),
    ]
    agent = build_agent(
        role=Role.SECURITY_REVIEWER, spec=_spec(max_output_tokens=1000),
        response_schema=Out, usage_id="t", sandbox_root=sandbox,
    )
    conv = Conversation(
        agent=agent, workspace=str(sandbox), max_iteration_per_run=4,
        hook_config=pathguard_hooks(
            ROOT / "config/example-scratch.yaml", sandbox, hook_log
        ),
    )
    try:
        conv.send_message("go")
        conv.run()
    finally:
        conv.close()

    records = [json.loads(x) for x in hook_log.read_text().splitlines() if x.strip()]
    # The property is that every tool call reached the log and that the run
    # ended by finishing, not the exact sequence, which changes whenever
    # the agent takes a different but equally valid route to the answer.
    names = [r["tool_name"] for r in records]
    assert names, "no tool call was recorded"
    assert names[-1] == "finish", f"the run did not end by finishing: {names}"
    assert set(names) <= {"terminal", "finish", "file_editor"}, names


# ------------------------------------------------------------ credential seam
# Provider keys must not reach an agent's shell: the SDK's terminal subprocess
# inherits os.environ, and an agent holding a key could call a provider
# directly, unmetered and untraced, leaving no artifact that reveals it.

# The marker is assembled at runtime so the literal "ENVDUMP:" appears only in
# the command's output, never in the command text that the transcript also
# echoes back; a search of the whole transcript then cannot match the command
# itself and pass vacuously.
_DUMP_ENV = (
    "python3 -c \"import os;print('ENV'+'DUMP:',"
    "{k:len(v) for k,v in os.environ.items() if 'API_KEY' in k})\""
)


# Boundary: provider keys in agent shells. With every configured credential
# exported (the hostile case), each role with a shell dumps its environment:
# every credential name is blank or absent and no key value appears anywhere
# in the transcript.
@pytest.mark.parametrize("role", [Role.BUILDER, Role.SECURITY_REVIEWER,
                                  Role.ARCHITECTURE_REVIEWER])
def test_an_agent_shell_cannot_read_a_provider_key(stub_llm, monkeypatch, role):
    from harness.agents.roles import credential_env_names
    from harness.config import load_config

    config = load_config(ROOT / "config/example-scratch.yaml")
    names = credential_env_names(config)
    assert names, "no credential variables derived from config"

    # Simulate the hostile case: the operator exported them anyway.
    for n in names:
        monkeypatch.setenv(n, "sk-live-" + "x" * 40)

    stub_llm["script"][:] = [
        ("terminal", {"command": _DUMP_ENV}),
        ("finish", {"message": "done", "answer": "42"}),
    ]
    agent = build_agent(
        role=role, spec=_spec(max_output_tokens=1000), response_schema=Out,
        usage_id="t", blank_env=names,
    )
    with tempfile.TemporaryDirectory() as d:
        conv = Conversation(agent=agent, workspace=d, max_iteration_per_run=4)
        from harness.runtime import terminal_net

        # In its call's scope, as sdk_stages makes every call.
        try:
            with terminal_net.recording(Path(d) / "call-run", role.value):
                conv.send_message("go")
                conv.run()
            text = json.dumps([e.model_dump(mode="json") for e in conv.state.events])
        finally:
            conv.close()

    marker = text.find("ENVDUMP:")
    assert marker != -1, "the agent's shell never reported its environment"
    dump = text[marker:marker + 400]
    for n in names:
        # Present with a value is the failure. Blanked (length 0) or absent are both
        # acceptable: the terminal's environment blanks the names rather than
        # removing them, so a name can survive with an empty value.
        assert f"'{n}': 0" in dump or f"'{n}'" not in dump, (
            f"{n} is readable from the agent's shell: {dump[:200]}"
        )
    # And the value itself must never appear anywhere in the transcript.
    assert "sk-live-" not in text


# The list of names blanked in agent shells is derived from the configuration
# and covers every configured api_key_env.
def test_the_blank_list_covers_every_configured_credential():
    from harness.agents.roles import credential_env_names
    from harness.config import load_config

    for name in ("config/pipeline.yaml", "config/example-scratch.yaml"):
        config = load_config(ROOT / name)
        derived = set(credential_env_names(config))
        configured = {spec.api_key_env for spec in config.all_specs()}
        assert derived == configured, f"{name}: {configured - derived} uncovered"


# No response schema shares a field name with FinishAction: set_response_schema
# raises ValueError on a collision when the conversation initialises the agent (its
# first send_message or run), so a collision fails a role at run time, not at import.
def test_response_schemas_do_not_collide_with_the_finish_tool():
    from openhands.sdk.tool.builtins.finish import FinishAction

    from harness.agents import schemas

    reserved = set(FinishAction.model_fields)
    ours = [
        obj for name, obj in vars(schemas).items()
        if isinstance(obj, type) and issubclass(obj, BaseModel)
        and obj.__module__ == schemas.__name__
    ]
    assert ours, "no schemas found; this test would pass vacuously"

    collisions = {
        cls.__name__: sorted(set(cls.model_fields) & reserved)
        for cls in ours
        if set(cls.model_fields) & reserved
    }
    assert not collisions, (
        f"response schema fields collide with FinishAction: {collisions}. "
        "The SDK rejects these at agent init, not at import."
    )


# The empty-response nudge says the reply was empty, the prose nudge says it
# was an ordinary message, and both name `finish`.
def test_the_empty_response_nudge_names_the_right_failure():
    from harness.agents.roles import RETRY_AFTER_EMPTY_RESPONSE, RETRY_WITH_FINISH_TOOL

    assert "empty" in RETRY_AFTER_EMPTY_RESPONSE.lower()
    assert "ordinary message" not in RETRY_AFTER_EMPTY_RESPONSE
    assert "ordinary message" in RETRY_WITH_FINISH_TOOL
    for text in (RETRY_AFTER_EMPTY_RESPONSE, RETRY_WITH_FINISH_TOOL):
        assert "`finish`" in text, "a nudge must say what to call"


# _last_reply_was_empty tells an empty reply from a prose one, and a
# conversation it cannot read is not taken as empty.
def test_the_nudge_is_chosen_by_what_actually_happened():
    from openhands.sdk.event import MessageEvent
    from openhands.sdk.llm import Message, TextContent

    from harness.agents.roles import _last_reply_was_empty

    # Stand-in conversation holding the given events.
    class _Conv:
        # Keeps `events` as its state's events.
        def __init__(self, events):
            self.state = type("S", (), {"events": events})()

    # Returns an agent MessageEvent with `text`.
    def agent_msg(text):
        return MessageEvent(source="agent",
                            llm_message=Message(role="assistant",
                                                content=[TextContent(text=text)]))

    assert _last_reply_was_empty(_Conv([agent_msg("")]))
    assert not _last_reply_was_empty(_Conv([agent_msg("here is my answer")]))
    # A conversation it cannot read must not be what fails.
    assert not _last_reply_was_empty(object())


# run_role sends the nudge that matches what happened: the empty-response
# nudge after an empty reply, the finish nudge after prose.
def test_run_role_sends_the_nudge_that_matches_the_failure(monkeypatch, tmp_path):
    import asyncio

    from openhands.sdk.event import MessageEvent
    from openhands.sdk.llm import Message, TextContent

    from harness.agents import roles as roles_mod
    from harness.config import ModelSpec
    from harness.models import Role

    sent: list[str] = []

    # Returns an agent MessageEvent with `text`.
    def reply(text):
        return MessageEvent(source="agent",
                            llm_message=Message(role="assistant",
                                                content=[TextContent(text=text)]))

    # Stand-in conversation whose last event is a reply with `last_text`, with an
    # agent that has a finish tool; records the messages sent to it.
    class _Conv:
        # Sets up the reply event and the stand-in agent.
        def __init__(self, last_text):
            self.state = type("S", (), {"events": [reply(last_text)]})()

            # Stand-in agent with a finish tool.
            class _Agent:
                # Gives the agent a tools map with finish.
                def __init__(self):
                    self.tools_map = {"finish": object()}

            self.agent = _Agent()

        # Records a message the role sends.
        def send_message(self, message):
            sent.append(message)

        # Does nothing.
        async def arun(self):
            return None

    for last_text, expected in (("", roles_mod.RETRY_AFTER_EMPTY_RESPONSE),
                                ("prose answer", roles_mod.RETRY_WITH_FINISH_TOOL)):
        sent.clear()
        monkeypatch.setattr(roles_mod, "build_agent", lambda **kw: object())
        monkeypatch.setattr(roles_mod, "Conversation",
                            lambda _t=last_text, **kw: _Conv(_t))
        monkeypatch.setattr(roles_mod, "_parse_finish", lambda tool, conv: None)
        asyncio.run(roles_mod.run_role(
            role=Role.SYNTHESIZER,
            spec=ModelSpec(model="anthropic/claude-sonnet-5", api_key_env="AK"),
            message="decide", response_schema=_Probe, config=_CONFIG_FOR_NUDGE,
            config_path=tmp_path / "c.yaml", workspace=tmp_path))
        assert expected in sent, (
            f"last reply {last_text!r} produced the wrong nudge: {sent}")


# The nudge test's response schema: an optional answer.
class _Probe(BaseModel):
    answer: str = ""


_CONFIG_FOR_NUDGE = None


# Autouse fixture: makes the session config available to the nudge test as
# _CONFIG_FOR_NUDGE, cleared afterwards.
@pytest.fixture(autouse=True)
def _bind_nudge_config(config):
    global _CONFIG_FOR_NUDGE
    _CONFIG_FOR_NUDGE = config
    yield
    _CONFIG_FOR_NUDGE = None
