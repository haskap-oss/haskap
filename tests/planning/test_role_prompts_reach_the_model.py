# tests/planning/test_role_prompts_reach_the_model.py
# Purpose: Checks that each role's instructions reach the system message the SDK builds, and that
#   every SDK model the harness builds goes through `roles.sdk`, which refuses unknown fields.
# Used by: pytest (scripts/run_tests.py collects it).
# The SDK's pydantic models ignore fields they do not have, so a misnamed field (such as
# `system_prompt_suffix` on Agent) would silently drop a role's instructions. These tests build
# each role's agent from config/pipeline.yaml with dummy keys (no model is called), check the
# factory's refusal, and scan harness/ for SDK models built around the factory. What the
# provider actually receives is checked in tests/providers/test_model_requests.py.

from __future__ import annotations

import ast
from pathlib import Path

import pytest
from openhands.sdk import LLM, Agent, AgentContext
from pydantic import BaseModel

from harness.agents import roles
from harness.agents.prompts import _ROLE_PROMPTS, system_prompt
from harness.config import load_config
from harness.models import Role

ROOT = Path(__file__).resolve().parents[2]


# Minimal response schema for building a role agent.
class _Out(BaseModel):
    answer: str = ""


# Each role's system prompt and the TRUST BOUNDARY rule are in the agent's static system message
# or dynamic context, for an agent built from the role's spec in config/pipeline.yaml.
@pytest.mark.parametrize("role", sorted(_ROLE_PROMPTS, key=lambda r: r.value), ids=lambda r: r.value)
def test_the_role_s_instructions_are_in_the_system_message(role, monkeypatch):
    # Building an agent needs a key to hold; nothing is called.
    for name in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.setenv(name, "dummy-not-a-key")
    config = load_config(ROOT / "config/pipeline.yaml")
    # A helper runs on the model of the role that asked; a builder's here.
    spec = (config.builders[0].llm if role in (Role.BUILDER, Role.HELPER)
            else config.security_reviewers[0] if role is Role.SECURITY_REVIEWER
            else config.architecture_reviewers[0] if role is Role.ARCHITECTURE_REVIEWER
            else config.roles[role])
    agent = roles.build_agent(role=role, spec=spec, response_schema=_Out, usage_id="t")
    sent = (agent.static_system_message or "") + "\n" + (agent.dynamic_context or "")
    assert system_prompt(role) in sent, f"{role.value}'s instructions are not in its system message"
    assert "TRUST BOUNDARY" in sent


# The SDK's models this harness builds. All are pydantic with extra="ignore".
SDK_MODELS = {"LLM", "Agent", "AgentContext", "Tool", "HookConfig", "HookMatcher",
              "HookDefinition", "ObservationMaskingCondenser", "RefuseCondensation"}


# `roles.sdk` raises TypeError for a keyword the SDK model has no field (or alias) for.
@pytest.mark.parametrize(("cls", "kwargs"), [
    (Agent, {"system_prompt_suffix": "the field the instructions were lost in"}),
    (AgentContext, {"system_message_suffix": "x", "misspelt": 1}),
    (LLM, {"model": "m", "temprature": 0.2}),
])
def test_the_factory_refuses_an_argument_the_sdk_would_ignore(cls, kwargs):
    with pytest.raises(TypeError, match="ignore it silently"):
        roles.sdk(cls, **kwargs)


# Returns: The names in SDK_MODELS that the module ``tree`` binds to something else than the
#   SDK's: a class of its own, or a name imported only from outside the openhands packages.
def _other_classes(tree) -> set[str]:
    own, sdk = set(), set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            own.add(node.name)
        elif isinstance(node, ast.ImportFrom):
            from_sdk = (node.module or "").split(".")[0] == "openhands"
            for a in node.names:
                (sdk if from_sdk else own).add(a.asname or a.name)
    return (own - sdk) & SDK_MODELS


# No module under harness/ calls an SDK model class in SDK_MODELS directly by name; each is built
# through `roles.sdk`, which checks the fields as the model is built. A class of the same name
# that is not the SDK's (a module's own Tool, Agent Spec's Agent) is not one.
def test_every_sdk_model_the_harness_builds_goes_through_the_factory():
    direct = []
    for path in sorted((ROOT / "harness").rglob("*.py")):
        tree = ast.parse(path.read_text())
        other = _other_classes(tree)
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                    and node.func.id in SDK_MODELS and node.func.id not in other):
                direct.append(f"{path.relative_to(ROOT)}:{node.lineno} {node.func.id}(...)")
    assert not direct, "built without the factory's field check: " + "; ".join(direct)
