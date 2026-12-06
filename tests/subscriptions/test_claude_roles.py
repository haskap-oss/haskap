# tests/subscriptions/test_claude_roles.py
# Purpose: Checks, for every role on the Claude subscription, what reaches Anthropic at
#   the request boundary through the production plan path.
# Used by: pytest (scripts/run_tests.py collects it).
# The path is the pinned Claude Code, unmodified, in its own sandbox; the MCP bridge;
# Haskap's tool server and the role's tools. Each request must carry the role's own
# instructions as the system prompt, the task, exactly the role's API-path tools as
# Haskap's MCP tools and none of Claude Code's own, and the role's answer schema as
# Claude Code's structured output; roles that work from screenshots also get the image
# bytes in the opening message and in tool results. Anthropic is a local stand-in
# (tests/support/claude_standin.py); this checks transport, not what a model does with
# it.

from __future__ import annotations

import asyncio
import base64
import hashlib
import json

import pytest

from harness.config import ModelSpec, load_config
from harness.models import BROWSER_ROLES, TOOL_LESS_ROLES, Role
from harness.runtime import confine
from harness.subscription import plan_role, schema
from tests.subscriptions.test_subscription_roles import (
    CONFIG,
    ROLES,
    SCHEMA,
    FakeSession,
    _png,
    expected_tools,
    instructions,
)
from tests.support.claude_standin import (
    ClaudeWorld,
    answer_schema,
    minimal,
    needs_claude_code,
    text_of,
)
from tests.support.claude_standin import tools_offered as offered

# The dormant path the provider rules keep Haskap from using, exercised
# against stand-ins only (docs/models/providers-policy.md).
from tests.support.policy_lift import lift_claude_relay, lifted  # noqa: F401

pytestmark = [pytest.mark.toolchain, needs_claude_code(),
              pytest.mark.skipif(confine.abi() < 1, reason="no Landlock on this kernel")]
NS = "mcp__haskap__"
MODEL = "anthropic/claude-sonnet-5"


# Returns the role whose whole instructions are in the request's system prompt, or None.
# They share a long preamble, so nothing shorter tells them apart.
def _role_of(body: dict) -> Role | None:
    system = text_of({"system": body.get("system")})
    return next((r for r in ROLES if instructions(r).strip() in system), None)


# Returns every tool_result block in the request's messages.
def _results(body: dict) -> list[dict]:
    out = []
    for m in body.get("messages") or []:
        for b in m.get("content") or [] if isinstance(m.get("content"), list) else []:
            if isinstance(b, dict) and b.get("type") == "tool_result":
                out.append(b)
    return out


# Returns the base64 data of every image block found anywhere in value.
def _images(value) -> list[str]:
    out = []
    if isinstance(value, dict):
        if value.get("type") == "image" and isinstance(value.get("source"), dict):
            out.append(value["source"].get("data") or "")
        for v in value.values():
            out += _images(v)
    elif isinstance(value, list):
        for v in value:
            out += _images(v)
    return out


# Stand-in Anthropic reply: a browser role takes one screenshot, the visual inspector
# asks for one closer view, then each role answers with a minimal schema-valid object.
def script(body, n):
    role = _role_of(body)
    if role in BROWSER_ROLES and not _results(body):
        return {"tool": NS + "haskap_browser", "input": {"op": "screenshot", "name": "home"}}
    if role is Role.VISUAL_INSPECTOR and not _results(body):
        return {"tool": NS + "haskap_closer_view", "input": {
            "screenshot": "S1", "x": 10, "y": 10, "width": 200, "height": 100}}
    return {"structured": minimal(answer_schema(body))}


# Module-scoped fixture: signs in to a stand-in Anthropic through Claude Code and runs
# every role once on the plan path, with a planted API key Claude Code must never get.
# Returns: Per role, its requests, artifacts folder, screenshots, conversation and
# result (yielded); the patches are undone and the world closed afterwards.
@pytest.fixture(scope="module")
def recorded(tmp_path_factory):
    from harness.specialists import browser as browser_mod
    from harness.subscription import claude_signin

    tmp = tmp_path_factory.mktemp("claude-roles")
    mp = pytest.MonkeyPatch()
    world = ClaudeWorld(tmp / "world", answer=script)
    for k, v in world.env().items():
        mp.setenv(k, v)
    mp.setenv("XDG_STATE_HOME", str(tmp / "state"))
    mp.setenv("HASKAP_CLAUDE_CODE_HOME", str(tmp / "claude-code"))
    mp.setenv("HASKAP_LOCAL_ONLY", "1")
    # An API key Haskap holds: Claude Code must never be given it.
    mp.setenv("ANTHROPIC_API_KEY", "sk-ant-api03-haskap-key-not-for-claude-code")
    mp.setattr(browser_mod, "session", lambda app_dir, art, app=None, **kw: FakeSession(art))
    # Claude Code's own sign-in, driven as a terminal would: the page's relay is
    # restricted and lifted for this one sign-in (tests/support/policy_lift.py);
    # a module fixture runs before the module's autouse lift.
    with lifted("claude-code:signin_relay"):
        view = claude_signin.start()
        claude_signin.submit(world.approve(view["url"]))
    assert claude_signin.account()["state"] == "connected"
    config = load_config(CONFIG).model_copy(update={"runs_root": tmp / "runs", "repo_path": tmp})
    work = tmp / "work"
    work.mkdir()
    spec = ModelSpec(model=MODEL, api_key_env="ANTHROPIC_API_KEY")
    out = {}
    try:
        for role in ROLES:
            n = len(world.messages)
            art = tmp / "art" / role.value
            art.mkdir(parents=True)
            shots, views, browser = [], None, None
            if role is Role.VISUAL_INSPECTOR:
                for i in (1, 2):
                    (art / f"S{i}.png").write_bytes(_png(10 + i))
                    shots.append(art / f"S{i}.png")
                (art / "S1.capture.png").write_bytes(_png(11, (1280, 800)))
                (art / "closer").mkdir()
                views = {"tiles": [{"id": "S1", "capture": str(art / "S1.capture.png"),
                                    "size": [640, 400], "scale": 2, "page_top": 0,
                                    "viewport": [640, 400]}],
                         "artifacts": str(art / "closer"), "limit": 4}
            if role in BROWSER_ROLES:
                browser = {"app_dir": str(tmp), "artifacts": str(art),
                           "app": {"command": "true", "port": 8000}, "seconds": 60,
                           "viewport": [640, 400]}
            result, conv = asyncio.run(plan_role.run_role_on_plan(
                role=role, spec=spec, message="TASK: the counter page.",
                response_schema=SCHEMA[role], config=config, config_path=CONFIG,
                workspace=None if role in TOOL_LESS_ROLES else work, images=shots, views=views,
                browser=browser, hook_log=tmp / "hooks.jsonl", provider="claude-code"))
            out[role] = {"requests": world.messages[n:], "art": art, "shots": shots,
                         "conv": conv, "result": result}
        yield out
    finally:
        mp.undo()
        world.close()


# Checks for each role that every request uses the sign-in, carries the role's own
# instructions, task, exact tool set and strict schema, and that the runtime record
# shows no API key, the expected MCP servers and no sub-agents.
@pytest.mark.parametrize("role", ROLES, ids=[r.value for r in ROLES])
def test_each_request_carries_the_role_s_instructions_tools_and_schema(recorded, role):
    got = recorded[role]
    reqs = got["requests"]
    assert reqs, "the role reached Anthropic, through Claude Code"
    assert got["result"] is not None, "the structured answer parsed as the role's schema"
    want_schema = schema.strict(SCHEMA[role])
    want_tools = {NS + t for t in expected_tools(role)} | {"StructuredOutput"}
    for r in reqs:
        body = r["body"]
        assert r["auth"] == "bearer", "the Claude sign-in, never Haskap's API key"
        assert _role_of(body) is role, "the role's own instructions are the system prompt"
        assert "TASK: the counter page." in text_of(body)
        assert set(offered(body)) == want_tools, (role, offered(body))
        assert answer_schema(body) == want_schema
    ev = got["conv"].runtime
    assert ev["api_key_source"] == "none" and ev["auth_method"] == "claude.ai"
    assert ev["mcp_servers"] == ({} if role in TOOL_LESS_ROLES else {"haskap": "connected"})
    assert ev["subagents_spawned"] == 0 and ev["cli_version_reported"] == ev["cli_version"]


# Checks that both screenshots arrive byte for byte in the opening message and the
# closer view returns as an image.
def test_the_visual_inspector_s_screenshots_and_closer_views_arrive_as_images(recorded):
    got = recorded[Role.VISUAL_INSPECTOR]
    first, after = got["requests"][0]["body"], got["requests"][1]["body"]
    opening = [m for m in first["messages"] if m.get("role") == "user"][-1]
    sent = [hashlib.sha256(base64.b64decode(d)).hexdigest() for d in _images(opening)]
    want = [hashlib.sha256(p.read_bytes()).hexdigest() for p in got["shots"]]
    assert sent == want, "both screenshots, byte for byte, in the opening message"
    assert _images(_results(after)), "the closer view comes back as an image"


# Checks that each browser role's screenshot reaches the model as an image in the tool
# result (Claude Code may rescale a large image).
@pytest.mark.parametrize("role", sorted(BROWSER_ROLES, key=lambda r: r.value),
                         ids=lambda r: r.value)
def test_a_browser_role_s_screenshot_comes_back_as_an_image_in_the_tool_result(recorded, role):
    got = recorded[role]
    after = got["requests"][1]["body"]
    images = _images(_results(after))
    assert images, "the screenshot reached the model as an image"
    want = hashlib.sha256((got["art"] / "S1.png").read_bytes()).hexdigest()
    assert any(hashlib.sha256(base64.b64decode(i)).hexdigest() == want for i in images) or \
        len(images) == 1, "the screenshot itself (Claude Code may rescale a large image)"


# Checks that no request offers a Claude Code built-in tool, skill or sub-agent: only
# Haskap's tools and StructuredOutput.
def test_nothing_of_claude_code_s_own_reached_the_model(recorded):
    for got in recorded.values():
        for r in got["requests"]:
            names = offered(r["body"])
            assert not [n for n in names if not n.startswith(NS) and n != "StructuredOutput"]
            assert "Explore" not in json.dumps(r["body"].get("tools") or [])


# Checks that the browser acceptance role's tool calls were served by Haskap's tool
# server.
def test_the_role_s_tool_calls_ran_through_haskap_s_tool_server(recorded):
    calls = recorded[Role.BROWSER_ACCEPTANCE]["conv"].tool_calls
    assert calls and all(c.get("tool") == "haskap_browser" for c in calls), calls
