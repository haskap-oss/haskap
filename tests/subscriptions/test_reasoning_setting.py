# tests/subscriptions/test_reasoning_setting.py
# Purpose: Checks that each role's reasoning setting (harness.runtime.role_setup)
#   reaches the provider's request through the pinned runtimes and is recorded on the
#   call.
# Used by: pytest (scripts/run_tests.py collects it).
# Runs the production plan path (plan_role.run_role_on_plan, the broker's session, the
# pinned runtime) against local stand-ins of the providers: the real Claude Code 2.1.296
# is launched with --effort and its Messages request carries that effort; the real Codex
# 0.160.0 is given the effort in turn/start and its Responses request carries it. A deep
# role and a light role get different settings, and the call record names the one sent.
# Nothing reaches a provider.

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from harness.agents import schemas
from harness.config import ModelSpec, load_config
from harness.models import Role
from harness.runtime import confine
from harness.subscription import plan_role
from tests.support.claude_standin import answer_schema, minimal, needs_claude_code
from tests.support.plan_standin import needs_codex

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config/pipeline.yaml"


# Returns every plan call record (plan_role.RECORD) under store.
def _records(store: Path) -> list[dict]:
    return [json.loads(p.read_text()) for p in store.rglob(plan_role.RECORD)]


# Function-scoped fixture: a stand-in Anthropic (ClaudeWorld) signed in through Claude
# Code, with scratch state folders and local-only mode; cancels the sign-in and closes
# the world afterwards.
@pytest.fixture
def claude(tmp_path, monkeypatch):
    from harness.subscription import claude_signin
    from tests.support.claude_fixture import sign_in
    from tests.support.claude_standin import ClaudeWorld

    w = ClaudeWorld(tmp_path / "world")
    for k, v in w.env().items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("HASKAP_CLAUDE_CODE_HOME", str(tmp_path / "claude-code"))
    monkeypatch.setenv("HASKAP_LOCAL_ONLY", "1")
    sign_in(w)
    yield w
    claude_signin.cancel()
    w.close()


# Returns the effort a Messages request body carries, or None.
def _effort(body: dict):
    return (body.get("output_config") or {}).get("effort")


# Checks that a role's effort on Claude Code reaches the main model's requests and the
# call record.
@needs_claude_code()
@pytest.mark.parametrize("role,schema,model,want", [
    (Role.SECURITY_REVIEWER, schemas.VerdictOut, "anthropic/claude-opus-5-5", "high"),
    # Haiku 5.5's own default is medium too: the record still names it, and
    # the Opus case shows the flag reaches the request.
    (Role.ESCALATION, schemas.EscalationOut, "anthropic/claude-haiku-5-5", "medium"),
])
def test_claude_code_sends_the_role_s_effort(claude, tmp_path, role, schema, model, want):
    claude.reply = lambda body, n: {"structured": minimal(answer_schema(body))}
    ws = tmp_path / "ws"
    ws.mkdir()
    config = load_config(CONFIG).model_copy(update={"runs_root": tmp_path / "runs",
                                                    "repo_path": tmp_path})
    spec = ModelSpec(model=model, api_key_env="ANTHROPIC_API_KEY")
    asyncio.run(plan_role.run_role_on_plan(
        role=role, spec=spec, message="Judge the change.", response_schema=schema,
        config=config, config_path=CONFIG, workspace=ws, hook_log=tmp_path / "hooks.jsonl",
        provider="claude-code", resume_dir=tmp_path / "store"))
    bodies = [m["body"] for m in claude.messages if m["body"].get("model", "").startswith("claude-")
              and m["body"].get("messages")]
    assert bodies, "the role reached the stand-in"
    main = [b for b in bodies if b.get("model") == model.split("/", 1)[1]]
    assert main and {_effort(b) for b in main} == {want}, [_effort(b) for b in bodies]
    [rec] = _records(tmp_path / "store")
    assert rec["effort"] == want


# Function-scoped fixture: stand-in OpenAI sign-in and Responses API with a completed
# ChatGPT sign-in and local-only mode.
# Returns: The stand-in Responses API (yielded); both stand-ins are closed afterwards.
@pytest.fixture
def chatgpt(tmp_path, monkeypatch):
    from harness.subscription import openai_signin
    from tests.support.standin_openai_auth import OpenAIAuth
    from tests.support.standin_responses import Responses, text

    auth, api = OpenAIAuth(), Responses(lambda body, n: text("{}"))
    monkeypatch.setenv("HASKAP_SUBSCRIPTIONS", str(tmp_path / "subs"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("HASKAP_OPENAI_AUTH_BASE", auth.base)
    monkeypatch.setenv("HASKAP_OPENAI_API_BASE", api.base_url)
    monkeypatch.setenv("HASKAP_LOCAL_ONLY", "1")
    import urllib.request
    a = openai_signin.Attempt()
    urllib.request.urlopen(a.authorize_url, timeout=10).read()
    yield api
    api.close()
    auth.close()


# Checks that a role's effort on Codex reaches every Responses request and the call
# record.
@needs_codex()
@pytest.mark.skipif(confine.abi() < 1, reason="no Landlock on this kernel")
@pytest.mark.parametrize("role,schema,model,want", [
    # Each differs from the model's own default (codex debug models --bundled:
    # gpt-6.1-sol low, gpt-6-luna medium), so only the role's setting gives it.
    (Role.ARCHITECTURE_REVIEWER, schemas.VerdictOut, "openai/gpt-6.1-sol", "medium"),
    (Role.DEPENDENCY_CHECK, schemas.DependencyOut, "openai/gpt-6-luna", "low"),
])
def test_codex_sends_the_role_s_effort(chatgpt, tmp_path, role, schema, model, want):
    work = tmp_path / "work"
    work.mkdir()
    config = load_config(CONFIG).model_copy(update={"runs_root": tmp_path / "runs",
                                                    "repo_path": tmp_path})
    spec = ModelSpec(model=model, api_key_env="OPENAI_API_KEY")
    asyncio.run(plan_role.run_role_on_plan(
        role=role, spec=spec, message="TASK: the counter page.", response_schema=schema,
        config=config, config_path=CONFIG, workspace=work, hook_log=tmp_path / "hooks.jsonl",
        resume_dir=tmp_path / "store"))
    reqs = chatgpt.responses()
    assert reqs, "the role reached the stand-in"
    assert {(r["body"].get("reasoning") or {}).get("effort") for r in reqs} == {want}
    [rec] = _records(tmp_path / "store")
    assert rec["effort"] == want
