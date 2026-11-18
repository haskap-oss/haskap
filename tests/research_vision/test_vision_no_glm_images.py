# tests/research_vision/test_vision_no_glm_images.py
# Purpose: Checks that no model that cannot read images is ever sent one on any GLM
#   route, and that nothing outside Haskap's accounting reads one either.
# Used by: pytest (scripts/run_tests.py collects it); tests/support/prelive.py indexes
#   its tests for make test-prelive.
#
# The catalogue records no image input for GLM models (the GLM Coding Plan's,
# and the GLM API's, still declared for older records although Haskap no longer
# supports that route). The model side runs as local stand-ins on 127.0.0.1
# (Z.ai's API: tests/support/zai_standin.py; Z.ai's coding endpoint behind the
# pinned Claude Code: tests/support/zai_coding_world.py; a minimal Anthropic
# Messages recorder: tests/support/model_recorder.py). Checked: a GLM role handed
# a picture is refused before any request, on Haskap's own client and on the
# Coding Plan route, and costs nothing; the tools Haskap serves a GLM role hold no
# image or vision tool; Claude Code on the Coding Plan gets Haskap's one MCP server
# and none of Z.ai's. (A GLM model is never the Task Planner, which sees pictures
# itself: tests/research_vision/test_planner_sees_attachments.py.)

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from pydantic import BaseModel

from harness.agents import roles, sdk_stages
from harness.config import ModelSpec
from harness.models import Role
from harness.record import prices as prices_mod
from harness.record.audit import AuditLog
from harness.record.budget import Ledger
from harness.record.observability import TraceLog, Tracer
from harness.runtime import proxy as proxy_mod
from harness.runtime import sandbox
from tests.support import testroot
from tests.support.vision_world import (
    picture,
    routes,
)

ROOT = Path(__file__).resolve().parents[2]
CONFIG_PATH = ROOT / "config/pipeline.yaml"
pytestmark = pytest.mark.skipif(not sandbox.available()[0],
                                reason="the SDK's tool boundary needs bubblewrap")
GLM_API = "glm/glm-5.3"
GLM_PLAN = "glm-coding/glm-5.3"


# Returns: A ModelSpec for model with the GLM Coding Plan's or the GLM API's key
#   variable.
def _glm_spec(model: str = GLM_API) -> ModelSpec:
    env = "ZAI_CODING_API_KEY" if model.startswith("glm-coding/") else "ZAI_API_KEY"
    return ModelSpec(model=model, api_key_env=env, temperature=1.0, max_output_tokens=4000,
                     num_retries=0)


# Writes a small PNG picture under tmp_path.
# Returns: Its path.
def _png(tmp_path: Path) -> Path:
    p = tmp_path / "shot.png"
    p.write_bytes(picture(size=(400, 200), text="dark mode"))
    return p


# What a role asked to describe a picture answers.
class _Reading(BaseModel):
    description: str


# ------------------------------------------------------------ refused up front

# A GLM API visual inspector handed a picture raises before any request reaches Z.ai,
# spends nothing, and its role ends with an error.
def test_a_glm_api_role_handed_a_picture_is_refused_before_any_request(
        glm_api, tmp_path, config):
    shot = _png(tmp_path)
    runs = tmp_path / "runs"
    ledger = Ledger(run_usd_ceiling=2.0, envelope_usd=2.0,
                    stage_usd_ceilings={"spec": 2.0},
                    prices=prices_mod.snapshot_for([GLM_API]))
    audit = AuditLog(runs, "r")

    # Runs the traced visual inspector with the picture inside the egress proxy.
    # Returns: The result of run_traced_role (the test expects RuntimeError instead).
    async def go():
        with proxy_mod.egress(runs_root=runs, run_id="r", ledger=ledger):
            return await sdk_stages.run_traced_role(
                stage="spec", tracer=Tracer(TraceLog(runs, "r")), ledger=ledger, run_id="r",
                audit=audit, role=Role.VISUAL_INSPECTOR, spec=_glm_spec(), message="Read it.",
                response_schema=_Reading, config=config,
                config_path=CONFIG_PATH, images=[shot])

    with pytest.raises(RuntimeError, match="is not recorded as accepting images"):
        asyncio.run(go())
    assert glm_api.posts == [] and glm_api.requests == [], "nothing reached Z.ai"
    assert ledger.usd == 0.0
    ended = [json.loads(ln) for ln in (runs / "r" / "audit.jsonl").read_text().splitlines()
             if '"role_ended"' in ln]
    assert [e["outcome"] for e in ended] == ["error"]


# On the GLM Coding Plan route plan_role's own check refuses the picture for every
# glm-coding model, and no Claude Code turn is sent.
@pytest.mark.parametrize("provider,model", [("glm-coding", "glm-5.3"),
                                            ("glm-coding", "glm-5.3-flash")])
def test_the_coding_plan_route_hands_claude_code_no_picture_and_starts_no_turn(
        tmp_path, config, monkeypatch, provider, model):
    from harness.subscription import plan_role

    turns: list = []

    # Stand-in plan session that fails if a turn is sent.
    class Session:
        # Errors: AssertionError, as no turn may be sent.
        def turn(self, **kw):
            turns.append(kw)
            raise AssertionError("a turn was sent")

        # Does nothing.
        def close(self):
            pass

    # Returns: A stand-in Session for the glm-coding provider.
    def session(**kw):
        assert kw["provider"] == "glm-coding"
        return Session(), {"thread_id": "t-1"}

    monkeypatch.setattr(plan_role, "session", session)
    info = plan_role._known(model, provider)
    assert info["input_modalities"] == ["text"], info
    shot = _png(tmp_path)
    with pytest.raises(RuntimeError, match="is not recorded as accepting images"):
        asyncio.run(plan_role.run_role_on_plan(
            role=Role.VISUAL_INSPECTOR, spec=_glm_spec(f"glm-coding/{model}"), message="Read it.",
            response_schema=_Reading, config=config,
            config_path=CONFIG_PATH, images=[shot], provider=provider,
            resume_dir=tmp_path / "conv", run_id="r"))
    assert turns == []


# An unknown GLM Coding Plan model is still recorded as text only, so the check cannot
# be skipped.
def test_a_plan_route_that_cannot_confirm_a_model_reads_images_is_not_the_glm_check():
    from harness.subscription import plan_role

    assert plan_role._known("glm-9-future", "glm-coding") == {"input_modalities": ["text"]}


# --------------------------------------------------- Claude Code on the Coding Plan

# Claude Code on the GLM Coding Plan is started with strict MCP configuration and only
# Haskap's server, every built-in tool off, no user settings, and no Z.ai tool or
# variable.
def test_claude_code_on_the_coding_plan_is_given_haskaps_one_server_and_no_z_ai_tools(tmp_path):
    from harness.subscription import claude_code, claude_runtime

    rt = claude_runtime.ClaudeRuntime(
        instructions="ROLE", tools_socket=Path("/tmp/haskap-tools-x.sock"),
        profile=claude_code.GLM_CODING, credential="zai-key")
    rt._bridge = tmp_path / "mcp_bridge.py"        # where ``start`` puts Haskap's bridge
    mcp = rt._mcp()
    assert set(mcp) == {"haskap"}
    argv = claude_runtime.flags(model="glm-5.3", instructions="ROLE", mcp=mcp, session="s",
                                resume=False, output_schema=None, max_requests=None)
    assert "--strict-mcp-config" in argv
    assert json.loads(argv[argv.index("--mcp-config") + 1]) == {"mcpServers": mcp}
    assert argv[argv.index("--tools") + 1] == "", "every built-in tool is off"
    assert argv[argv.index("--allowedTools") + 1] == "mcp__haskap__*"
    assert argv[argv.index("--setting-sources") + 1] == "", "no project or user settings"
    assert "--disable-slash-commands" in argv
    said = json.dumps(argv).lower()
    for z in ("zai-mcp", "z_ai", "vision", "web-search", "web_search", "web-reader", "zread",
              "@z_ai"):
        assert z not in said, z
    env = claude_runtime.cc.env(claude_code.GLM_CODING, **claude_runtime.glm_env("glm-5.3"))
    assert not {k for k in env if k.upper().startswith(("Z_AI", "ZAI", "ZHIPU"))}, env.keys()
    assert "ANTHROPIC_AUTH_TOKEN" not in env, "the key is granted to the process alone"


# The tool listing Haskap serves a GLM builder's runtime holds no vision or image tool.
def test_the_tools_haskap_serves_claude_code_for_a_glm_role_never_include_an_image_tool(
        tmp_path):
    from openhands.sdk import Conversation
    from pydantic import BaseModel

    from harness.subscription.plan_role import _placeholder_llm
    from harness.subscription.tool_server import ToolServer

    # Minimal answer schema for building the agent.
    class Out(BaseModel):
        answer: str

    repo = tmp_path / "repo"
    repo.mkdir()
    # The call's scratch directory exists, as run_python.call_scratch makes
    # it in a run: confine.py refuses to start a shell over a missing one.
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    agent = roles.build_agent(
        role=Role.BUILDER, spec=_glm_spec(GLM_PLAN), response_schema=Out, usage_id="t",
        llm=_placeholder_llm(), sandbox_root=None, confined=([repo], scratch))
    conv = Conversation(agent=agent, workspace=str(repo), max_iteration_per_run=1,
                        stuck_detection=False)
    server = ToolServer(conv, socket_path=testroot.tools_socket())
    try:
        listed = {t["name"] for t in server.listing()}
    finally:
        server.close()
        roles._close_tools(conv)           # its confined terminal, as plan_role closes it
    assert listed and not any("vision" in n or "image" in n for n in listed), listed


# ------------------------------------------------- a GLM model is never chosen for image input

# A GLM Coding Plan model is unavailable for a role that needs vision, with one reason,
# and available for tool calls only.
@pytest.mark.parametrize("route", ["glm-coding"])
def test_a_glm_model_is_unavailable_for_a_role_that_reads_images_with_one_reason(route):
    from harness.providers import availability

    rts = routes("glm-coding")
    ref = f"{route}/glm-5.3"
    a = availability.of({"route": route, "model": ref}, ("tool_calls", "vision"), rts=rts)
    assert (a["available"], a["kind"], a["reason"]) == (
        False, "capability", "This role needs image input; this model does not offer it.")
    # The same connection serves it for a role that needs only tool calls.
    assert availability.of({"route": route, "model": ref}, ("tool_calls",), rts=rts)["available"]
