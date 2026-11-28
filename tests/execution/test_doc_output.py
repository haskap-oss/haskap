# tests/execution/test_doc_output.py
# Purpose: Checks the output limits of a Documentation call on an API route (per answer, per call,
#   and cut-off answers continued a bounded number of times) and how its file editor and terminal
#   shape tool results there.
# Used by: pytest (scripts/run_tests.py collects it).
# Calls go through the production path (sdk_stages.run_traced_role under the run's chain, the
# egress proxy, litellm) to the Kimi Platform stand-in (tests/support/kimi_standin.py). Each
# answer's limit is the smaller of the model's and documentation_output_per_request; the call's
# answers together are limited by documentation_output_per_call; an answer cut off with
# finish_reason "length" is never used and is continued at most
# documentation_output_continuations times, each a counted request. Answers are scripted, so
# nothing here says how a real model writes.
from __future__ import annotations

import contextlib
import json
from pathlib import Path

import pytest

from harness.agents import output_allowance
from harness.agents.schemas import DocumentationOut
from harness.models import Role
from harness.subscription import request_limit
from tests.support import chain_world as cw

# The model both stand-in agents use, the documentation answer they finish with, the README of
#   the workspace copy and a small edit to it.
MODEL = "kimi/kimi-k3"
ANSWER = {"files": [{"path": "README.md", "change": "updated", "reason": "the --tag option"}],
          "statements": [], "checks": [], "unchanged_because": None, "uncertainties": [],
          "outside_docs": []}
README = "# notes\n\nRun `python notes.py add <text>`.\n"
EDIT = {"command": "str_replace", "path": "README.md", "old_str": "add <text>`.",
        "new_str": "add <text> [--tag T]`."}


# Provides the Kimi Platform stand-in behind the egress proxy (cw.KimiApi), with XDG folders
#   under tmp_path and the stand-in's key saved; closed after the test.
@pytest.fixture
def kimi_api(monkeypatch, tmp_path):
    from harness.runtime import provider_keys
    from tests.support import kimi_standin

    for name in ("XDG_DATA_HOME", "XDG_CONFIG_HOME", "XDG_STATE_HOME"):
        monkeypatch.setenv(name, str(tmp_path / name.lower()))
    api = cw.KimiApi(monkeypatch)
    provider_keys.save("kimi", kimi_standin.PLATFORM_KEY)
    yield api
    api.close()


# Builds a ChainWorld with documentation and builder agents on MODEL (output allowance on),
#   with config fields updated from output and every model spec given model_limit as its output
#   limit and no retries.
# Returns: the ChainWorld.
def _world(tmp_path, config, monkeypatch, *, model_limit=64_000, **output):
    from harness import providers
    from harness.config import ModelSpec
    from harness.workflow import v4

    config = config.model_copy(update=output)
    w = cw.ChainWorld(tmp_path / "run", config, cw.definition(
        {"documentation": cw.agent("documentation", cw.entry("kimi", MODEL)),
         "builder": cw.agent("builder", cw.entry("kimi", MODEL))}, allowance=True), monkeypatch)

    # Replacement for v4.spec_for: the adapter's key variable, model_limit and no retries.
    def spec_for(model, role, config_path, *, chain=False):
        a = providers.adapter_of(model)
        return ModelSpec(model=model, api_key_env=a.env if a else "LLM_API_KEY",
                         temperature=1.0, max_output_tokens=model_limit, num_retries=0,
                         retry_min_wait=1, retry_max_wait=1)

    monkeypatch.setattr(v4, "spec_for", spec_for)
    return w


# Creates the workspace copy tmp_path/copy holding README.
# Returns: its path.
def _copy(tmp_path: Path) -> Path:
    d = tmp_path / "copy"
    d.mkdir()
    (d / "README.md").write_text(README)
    return d


# Runs one call of agent in workspace ws with the DocumentationOut schema.
# Returns: the parsed output, or the exception the call ended with.
def _call(w, ws, role=Role.DOCUMENTATION, agent="documentation"):
    try:
        out, _ = w.call(agent, role=role, schema=DocumentationOut, message="Document --tag.",
                        stage="document", workspace=ws)
        return out
    except Exception as exc:          # noqa: BLE001 - how the call ended is the subject
        return exc


# Returns the output limit (max_completion_tokens or max_tokens) each request was sent with.
def _limits(api) -> list[int]:
    return [int(p["body"].get("max_completion_tokens") or p["body"].get("max_tokens") or 0)
            for p in api.posts]


# Returns a usage block with out completion tokens.
def _usage(out: int) -> dict:
    return {"prompt_tokens": 1200, "completion_tokens": out, "total_tokens": 1200 + out}


# Configures the run's request limit (50) with its ledger in tmp_path/limit-run, and resets it
#   after the test.
@pytest.fixture
def limited(tmp_path):
    run = tmp_path / "limit-run"
    run.mkdir()
    request_limit.configure(limit=50, run_dir=run)
    yield
    request_limit.reset()


# A documentation request carries documentation_output_per_request as its limit, while a
#   builder on the same model gets the model's limit or HASKAP_MAX_OUTPUT_TOKENS below it.
def test_each_answer_is_limited_to_the_documentation_setting_and_other_roles_keep_theirs(
        tmp_path, config, monkeypatch, kimi_api):
    w = _world(tmp_path, config, monkeypatch, documentation_output_per_request=16_000)
    kimi_api.replies = [{"tool_call": ("finish", {"message": "documented", **ANSWER})}]
    assert isinstance(_call(w, _copy(tmp_path)), DocumentationOut)
    assert _limits(kimi_api) == [16_000]
    # A builder on the same model: the model's own limit (no global
    # output setting), or HASKAP_MAX_OUTPUT_TOKENS when that is lower.
    from harness.agents.schemas import BuilderOut

    monkeypatch.delenv("HASKAP_MAX_OUTPUT_TOKENS", raising=False)
    for owner, want in ((None, 64_000), (20_000, 20_000)):
        if owner:
            monkeypatch.setenv("HASKAP_MAX_OUTPUT_TOKENS", str(owner))
        kimi_api.replies = [{"tool_call": ("finish", {"message": "done", "implemented": True,
                                                      "what_changed": "x"})}]
        with contextlib.suppress(Exception):   # only the request is read
            w.call("builder", role=Role.BUILDER, schema=BuilderOut, message="Build.",
                   stage="build", workspace=tmp_path / "copy")
        assert _limits(kimi_api)[-1] == want
    # The default covers a long README section and the reasoning before it.
    assert output_allowance.PER_REQUEST >= 32_000 and config.documentation_output_per_request \
        == output_allowance.PER_REQUEST


# Each request asks for at most what is left of the per-call allowance, and the call fails,
#   naming documentation_output_per_call, once less than one answer's worth is left.
def test_the_call_stops_at_its_output_allowance_and_says_what_to_change(
        tmp_path, config, monkeypatch, kimi_api, limited):
    w = _world(tmp_path, config, monkeypatch, documentation_output_per_request=16_000,
               documentation_output_per_call=20_000)
    view = {"tool_call": ("file_editor", {"command": "view", "path": "README.md"})}
    kimi_api.replies = [{**view, "usage": _usage(5_000)}, {**view, "usage": _usage(9_000)},
                        {"tool_call": ("finish", {"message": "documented", **ANSWER})}]
    out = _call(w, _copy(tmp_path))
    assert isinstance(out, output_allowance.OutputLimitReached), out
    assert "14000 of 20000" in str(out) and "documentation_output_per_call" in str(out)
    # The second request was sent with what was left (15,000), not 16,000;
    # with 6,000 left (under one answer's worth) no third was sent.
    assert _limits(kimi_api) == [16_000, 15_000]
    assert request_limit.used() == 2


# A tool call cut off at the output limit is not run; the agent is told and its next, smaller
#   edit is applied.
def test_a_cut_off_edit_is_not_run_and_the_call_goes_on_in_smaller_steps(
        tmp_path, config, monkeypatch, kimi_api, limited):
    w = _world(tmp_path, config, monkeypatch, documentation_output_per_request=8_192)
    whole = json.dumps({"command": "create", "path": "README.md",
                        "file_text": "# notes\n\n" + "A long section. " * 2000})
    kimi_api.replies = [
        {"tool_call": ("file_editor", {}), "raw_args": whole[:3000], "finish": "length",
         "usage": _usage(8_192)},
        {"tool_call": ("file_editor", EDIT)},
        {"tool_call": ("finish", {"message": "documented", **ANSWER})}]
    ws = _copy(tmp_path)
    out = _call(w, ws)
    assert isinstance(out, DocumentationOut), out
    # The cut create never ran (it would have replaced the file with part of
    # one); the smaller edit did.
    assert (ws / "README.md").read_text() == README.replace("add <text>`.",
                                                            "add <text> [--tag T]`.")
    sent = [json.dumps(p["body"].get("messages")) for p in kimi_api.posts]
    assert len(sent) == 3 and "cut off at the output limit of 8192" in sent[1]
    assert "cut off at the output limit" not in sent[0]
    assert request_limit.used() == 3


# Answers cut off every time end the call after the configured continuations, each counted as
#   a request, with nothing written.
def test_a_reply_cut_off_again_and_again_ends_the_call_after_its_continuations(
        tmp_path, config, monkeypatch, kimi_api, limited):
    w = _world(tmp_path, config, monkeypatch, documentation_output_per_request=8_192,
               documentation_output_continuations=2)
    cut = {"tool_call": ("file_editor", {}), "raw_args": '{"command": "create", "path": "READ',
           "finish": "length", "usage": _usage(8_192)}
    kimi_api.replies = [dict(cut) for _ in range(10)]
    ws = _copy(tmp_path)
    out = _call(w, ws)
    assert isinstance(out, output_allowance.OutputLimitReached), out
    assert "cut off at its output limit of 8192 tokens 3 times" in str(out)
    assert "documentation_output_per_request" in str(out)
    # The first request and two continuations, each counted; nothing written.
    assert len(kimi_api.posts) == 3 and request_limit.used() == 3
    assert (ws / "README.md").read_text() == README


# A text reply cut off at its limit, which would end the SDK's loop as if finished, is answered
#   with a cut-off notice rather than taken as the agent choosing to stop.
def test_a_text_reply_cut_off_is_continued_not_taken(tmp_path, config, monkeypatch, kimi_api):
    w = _world(tmp_path, config, monkeypatch, documentation_output_per_request=8_192)
    kimi_api.replies = [{"content": "I will now write the section: ...", "finish": "length",
                         "usage": _usage(8_192)},
                        {"tool_call": ("finish", {"message": "documented", **ANSWER})}]
    out = _call(w, _copy(tmp_path))
    assert isinstance(out, DocumentationOut), out
    assert len(kimi_api.posts) == 2
    assert "cut off at the output limit" in json.dumps(kimi_api.posts[1]["body"]["messages"][-1])


# ------------------------------------------------------------------ its tools on an API route

# Returns the text of every tool result in the last request's messages.
def _tool_results(api) -> list[str]:
    last = api.posts[-1]["body"]["messages"]
    return [m["content"] if isinstance(m["content"], str)
            else "".join(c.get("text") or "" for c in m["content"])
            for m in last if m["role"] == "tool"]


# With documentation tools active on the API route, a second whole read of an unchanged file is
#   refused while a ranged view is served, and terminal output loses ANSI codes, is cut to its
#   head and tail, names the working directory once and the exit code once.
def test_on_an_api_route_a_second_whole_read_is_refused_and_terminal_output_is_capped(
        tmp_path, config, monkeypatch, kimi_api):
    w = _world(tmp_path, config, monkeypatch)
    view = ("file_editor", {"command": "view", "path": "README.md"})
    noisy = "printf '\\033[1mbold\\033[0m\\n'; seq 1 3000"
    kimi_api.replies = [{"tool_call": view}, {"tool_call": view},
                        {"tool_call": ("file_editor", {**view[1], "view_range": [1, 3]})},
                        {"tool_call": ("terminal", {"command": noisy})},
                        {"tool_call": ("terminal", {"command": "echo again"})},
                        {"tool_call": ("finish", {"message": "documented", **ANSWER})}]
    from harness.specialists import doc_tools

    tok = doc_tools.ACTIVE.set(True)
    try:
        out = _call(w, _copy(tmp_path))
    finally:
        doc_tools.ACTIVE.reset(tok)
    assert isinstance(out, DocumentationOut), out
    first, second, ranged, long_out, again = _tool_results(kimi_api)
    assert "Run `python notes.py add" in first
    assert "has not changed since you read it whole" in second and "notes.py" not in second
    assert "notes.py" in ranged
    assert "\x1b[" not in long_out and "bold" in long_out
    assert "characters of this output not shown" in long_out and len(long_out) < 4400
    assert "1\n2\n3" in long_out and "2999\n3000" in long_out
    # The working directory is named once; the exit code once per result.
    assert "Current working directory" in long_out and "Current working directory" not in again
    assert again.count("exit code 0") == 1, again


# Without documentation tools active, a second whole read returns the file again.
def test_outside_a_documentation_call_the_api_routes_tools_are_unchanged(
        tmp_path, config, monkeypatch, kimi_api):
    w = _world(tmp_path, config, monkeypatch)
    view = ("file_editor", {"command": "view", "path": "README.md"})
    kimi_api.replies = [{"tool_call": view}, {"tool_call": view},
                        {"tool_call": ("finish", {"message": "documented", **ANSWER})}]
    assert isinstance(_call(w, _copy(tmp_path)), DocumentationOut)
    first, second = _tool_results(kimi_api)
    assert "notes.py" in first and "notes.py" in second


# A final answer that brings the call's output to the allowance is still accepted.
def test_an_answer_that_uses_the_allowance_up_is_still_taken(
        tmp_path, config, monkeypatch, kimi_api):
    w = _world(tmp_path, config, monkeypatch, documentation_output_per_request=16_000,
               documentation_output_per_call=20_000)
    kimi_api.replies = [
        {"tool_call": ("file_editor", {"command": "view", "path": "README.md"}),
         "usage": _usage(5_000)},
        {"tool_call": ("finish", {"message": "documented", **ANSWER}), "usage": _usage(12_000)}]
    out = _call(w, _copy(tmp_path))
    assert isinstance(out, DocumentationOut), out
    assert len(kimi_api.posts) == 2


# roles.build_llm itself applies the active documentation allowance, so the limit is in the
#   request the client builds and not only in what the egress proxy forwards; other roles keep
#   the model's limit.
def test_the_client_is_built_with_the_answers_limit(monkeypatch, config):
    from harness.agents import roles
    from harness.config import ModelSpec
    from harness.runtime import credentials

    monkeypatch.setitem(credentials._SECRETS, "KIMI_API_KEY", "sk-test")
    spec = ModelSpec(model=MODEL, api_key_env="KIMI_API_KEY", max_output_tokens=64_000)
    allowance = output_allowance.for_role(Role.DOCUMENTATION, config.model_copy(
        update={"documentation_output_per_request": 12_000}))
    tok = output_allowance.ACTIVE.set(allowance)
    try:
        llm = roles.build_llm(spec, usage_id="d", role=Role.DOCUMENTATION)
    finally:
        output_allowance.ACTIVE.reset(tok)
    assert llm.max_output_tokens == 12_000
    # Another role: the model's own limit (no global output setting).
    monkeypatch.delenv("HASKAP_MAX_OUTPUT_TOKENS", raising=False)
    assert roles.build_llm(spec, usage_id="b", role=Role.BUILDER).max_output_tokens == 64_000
    assert output_allowance.for_role(Role.BUILDER, config) is None


# A cut-off answer that also used the call's allowance up ends the call ("spent"): no
# continuation is sent that could not be written.
def test_a_cut_answer_that_spent_the_allowance_ends_the_call():
    import asyncio

    a = output_allowance.Allowance(role="documentation", per_request=4000, per_call=128000,
                                   continuations=3)
    a.answered(127500, cut=True)
    assert a.pending() == "spent"
    sent = []
    conv = type("C", (), {"send_message": lambda self, m: sent.append(m),
                          "arun": lambda self: asyncio.sleep(0)})()
    with pytest.raises(output_allowance.OutputLimitReached):
        asyncio.run(output_allowance.go_on(conv, a, finished=lambda: False, steps=10,
                                           cancelled=lambda: None))
    assert sent == [] and a.asked == 0
    # Cut with room left: continued.
    b = output_allowance.Allowance(role="documentation", per_request=4000, per_call=128000,
                                   continuations=3)
    b.answered(4000, cut=True)
    assert b.pending() == "cut"
