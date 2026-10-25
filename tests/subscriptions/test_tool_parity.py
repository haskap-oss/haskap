# tests/subscriptions/test_tool_parity.py
# Purpose: Checks that every role is given the same Haskap tools on every subscription route (Claude Code, Codex on a ChatGPT plan, Kimi Code, the GLM Coding Plan) as on the API path, and that every argument the API path takes reaches the plan path.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The API path (roles.run_role) and the plan path (plan_role.run_role_on_plan, which serves
# the agent's tools to the runtime over MCP) are called with the same arguments, as
# sdk_stages hands both the same keyword arguments. Each case is a role as a run calls it: a
# built-in agent of a workflow step (its calling profile on the chain entry), the CAD
# Builder and the CAD Reviewer with its 3D viewer, the Task Planner with its project context
# and delegate tool, and its repository reader. The agent each path builds is captured where
# it is built (API) or where the tool server would serve it (plan, the real ToolServer's
# listing), so no runtime starts and nothing is sent. The one documented difference: on a
# route that grants the runtime's own web search, Haskap's web_search is not offered beside
# it (harness.research.tools.native_grant); web search is left out of these cases.

from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.agents import chain as chain_mod
from harness.agents import roles
from harness.models import Role
from harness.subscription import plan_role

ROOT = Path(__file__).resolve().parents[2]
# The plan runtimes by the session name sdk_stages gives run_role_on_plan
# (harness.providers Adapter.session).
ROUTES = ("claude-code", "openai", "kimi-code-signin", "glm-coding")
# What run_role takes that a plan route has no use for: the API proxy's grants and cost
# ceiling, a streamed reply (said not to stream) and the API conversation's own continuation.
API_ONLY = frozenset({"grant_sink", "max_budget_usd", "reply_stream", "continue_origin"})


class _Stop(Exception):
    pass


# Every argument the API path takes is a named argument of the plan path too (or one it has no
# use for): none is swallowed by its catch-all, as a CAD review's viewer once was.
def test_every_argument_of_the_api_path_reaches_the_plan_path():
    api = set(inspect.signature(roles.run_role).parameters)
    plan = set(inspect.signature(plan_role.run_role_on_plan).parameters)
    assert api - plan - API_ONLY == set(), sorted(api - plan - API_ONLY)


# A keyword the plan path does not name is rejected rather than dropped, so a misspelled
# or obsolete argument is caught instead of being silently lost.
def test_a_keyword_the_plan_path_does_not_name_is_rejected():
    with pytest.raises(TypeError):
        plan_role.run_role_on_plan(
            role=Role.BUILDER, spec=None, message="x", response_schema=None,
            config=None, config_path=Path("."), reply_streamm=None)


# The review parameters of a CAD review step over a recorded CAD check of one candidate.
def _cad_review(tmp_path: Path) -> dict:
    from harness.agents import cad_view_tool
    from harness.cad import check

    cand = {"id": "cand-1", "commit": "a" * 40, "tree": "b" * 40}
    rec = check.record_dir(tmp_path, cand["commit"])
    (rec / "exports").mkdir(parents=True)
    step = rec / "exports" / "assembly.step"
    step.write_text("ISO-10303-21;\n")
    sha = hashlib.sha256(step.read_bytes()).hexdigest()
    (rec / "validation.json").write_text(json.dumps({
        "format": check.FORMAT, "candidate": cand, "files": {"exports/assembly.step": sha},
        "exports": [{"path": "exports/assembly.step", "kind": "cad-model", "sha256": sha}]}))
    params = cad_view_tool.review_params(tmp_path, cand, tmp_path / "findings")
    assert params is not None
    return params


# The cases: (id, role, calling profile, permissions, extra arguments, the tools that must be
# there). The profile is the agent the chain entry runs (a workflow step's agent, the Task
# Planner "spec", the repository reader's system helper).
CASES = [
    ("builder", Role.BUILDER, "builder", None, {},
     {"terminal", "HaskapTestRunTool", "HaskapCodeSearchTool", "HaskapGitHistoryTool"}),
    ("cad-builder", Role.BUILDER, "cad-builder", None, {},
     {"terminal", "HaskapCadRunTool", "HaskapCadMeasureTool", "HaskapCadRenderTool",
      "HaskapCadExportTool", "HaskapCadReferenceTool"}),
    ("cad-reviewer", Role.EVALUATOR, "cad-reviewer", None, {"cad_review": "params"},
     {"HaskapCadViewTool"}),
    ("test-engineer", Role.TEST_ENGINEER, "test-engineer", None, {}, {"HaskapTestRunTool"}),
    ("security-reviewer", Role.SECURITY_REVIEWER, "reviewer-security", None, {},
     {"terminal"}),
    ("loop-role-with-records", Role.BUILDER, "builder", None, {"records": "rec-1"},
     {"HaskapRunRecordsTool"}),
    ("task-planner", Role.SPEC, "spec", None, {"context": "ctx-1", "delegation": "dlg-1"},
     {"HaskapCodeSearchTool", "HaskapGitHistoryTool", "HaskapProjectContextTool",
      "HaskapDelegateTool"}),
    ("repository-reader", Role.HELPER, "repository-reader", "reader", {"context": "ctx-1"},
     {"HaskapCodeSearchTool", "HaskapGitHistoryTool", "HaskapProjectContextTool"}),
]


# Builds the role's agent on the API path and on each plan route with the same arguments.
# Returns: {"api": tool names, <route>: tool names, <route>+":served": MCP names listed}.
def _tools(tmp_path, monkeypatch, role, profile, permissions, extra) -> dict[str, list[str]]:
    from harness.cad import reference, runtime
    from harness.config import ModelSpec, load_config
    from harness.delegation import HELPER_NODE
    from harness.loop.schemas import StepOut
    from harness.subscription import tool_server

    # The CAD tools as installed (their runtime and reference found): offered, not run.
    monkeypatch.setattr(runtime, "find", lambda *a, **k: SimpleNamespace(versions={}))
    monkeypatch.setattr(reference, "find", lambda *a, **k: tmp_path / "reference.db")
    got: dict[str, list[str]] = {}
    real_build = roles.build_agent

    # Where the API path builds the agent: its tools kept (with a placeholder model client,
    # so no proxy grant is minted), then stopped.
    def api_build(**kw):
        kw["llm"] = plan_role._placeholder_llm(True)
        got["api"] = sorted(t.name for t in real_build(**kw).tools)
        raise _Stop

    real_server = tool_server.ToolServer

    # Where the plan path serves the agent's tools to the runtime: the real server's
    # listing, then stopped.
    def serve(conversation, **kw):
        names = sorted(t.name for t in conversation.agent.tools)
        s = real_server(conversation, **{**kw, "socket_path": tmp_path / "t.sock"})
        try:
            got[f"{route}:served"] = sorted(x["name"] for x in s.listing())
        finally:
            s.close()
        got[route] = names
        raise _Stop

    monkeypatch.setattr(tool_server, "ToolServer", serve)
    ws = tmp_path / "ws"
    ws.mkdir(exist_ok=True)
    config = load_config(ROOT / "config/pipeline.yaml").model_copy(
        update={"runs_root": tmp_path / "runs", "repo_path": tmp_path})
    spec = ModelSpec(model="anthropic/claude-sonnet-5-5", api_key_env="ANTHROPIC_API_KEY")
    args = dict(role=role, spec=spec, message="Do the step.", response_schema=StepOut,
                config=config, config_path=ROOT / "config/pipeline.yaml", workspace=ws,
                permissions=permissions,
                **{k: (_cad_review(tmp_path) if v == "params" else v) for k, v in extra.items()})
    active = chain_mod.ACTIVE.set(chain_mod.Active(
        profile, 0, chain_mod.Entry("anthropic", spec.model), profile))
    node = HELPER_NODE.set((None, SimpleNamespace(profile=profile, serves="", role="helper",
                                                  billing_role="helper"))
                           if role is Role.HELPER else None)
    try:
        monkeypatch.setattr(roles, "build_agent", api_build)
        with pytest.raises(_Stop):
            asyncio.run(roles.run_role(**args))
        monkeypatch.setattr(roles, "build_agent", real_build)
        for route in ROUTES:
            with pytest.raises(_Stop):
                asyncio.run(plan_role.run_role_on_plan(provider=route, **args))
    finally:
        HELPER_NODE.reset(node)
        chain_mod.ACTIVE.reset(active)
    return got


# Every role is given the same Haskap tools on every subscription route as on the API path,
# the tools its agent must have among them, and the runtime is served every one of them (all
# but the answer, which is the runtime's final message).
@pytest.mark.parametrize("case", CASES, ids=[c[0] for c in CASES])
def test_each_role_has_the_same_tools_on_every_route(tmp_path, monkeypatch, case):
    _id, role, profile, permissions, extra, must = case
    got = _tools(tmp_path, monkeypatch, role, profile, permissions, extra)
    assert must <= set(got["api"]), (must - set(got["api"]), got["api"])
    for route in ROUTES:
        assert got[route] == got["api"], (route, set(got[route]) ^ set(got["api"]))
        assert "finish" not in got[f"{route}:served"]
        assert len(got[f"{route}:served"]) >= len([t for t in got[route] if t != "FinishTool"]), \
            (route, got[f"{route}:served"], got[route])


# What an agent is told of a listed tool this computer leaves out (the Builder's document
# reader without the document readers installed) reaches the runtime's instructions on every
# route, as it reaches the API path's system message.
def test_a_left_out_tool_is_said_on_every_route(tmp_path, monkeypatch):
    from harness.config import ModelSpec, load_config
    from harness.loop.schemas import StepOut

    monkeypatch.setattr(roles, "builtin_document_tools",
                        lambda *a, **k: (frozenset({"query_data"}), roles.NO_DOCUMENT_READER))
    told: list[str] = []

    # Where the plan path opens the runtime's session: its instructions kept, then stopped.
    def session(**kw):
        told.append(kw["instructions"])
        raise _Stop

    monkeypatch.setattr(plan_role, "session", session)
    ws = tmp_path / "ws"
    ws.mkdir()
    config = load_config(ROOT / "config/pipeline.yaml").model_copy(
        update={"runs_root": tmp_path / "runs", "repo_path": tmp_path})
    spec = ModelSpec(model="anthropic/claude-sonnet-5-5", api_key_env="ANTHROPIC_API_KEY")
    for route in ROUTES:
        with pytest.raises(_Stop):
            asyncio.run(plan_role.run_role_on_plan(
                role=Role.BUILDER, spec=spec, message="Do the step.", response_schema=StepOut,
                config=config, config_path=ROOT / "config/pipeline.yaml", workspace=ws,
                provider=route))
    assert len(told) == len(ROUTES) and all(roles.NO_DOCUMENT_READER in t for t in told)
