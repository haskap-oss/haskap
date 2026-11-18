# tests/research_vision/test_vision_tool_results.py
# Purpose: Checks that an image a tool returns (a picture file the editor views, a browser
#   screenshot, a closer view) reaches a model only where the model may be sent images, and
#   that a GLM role viewing a picture file in its working copy sends its runtime no image.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The rule is the one picture attachments and a turn's screenshots are held to: the
# connection sends image bytes and the model is recorded as reading images
# (harness.agents.image_gate). On a plan route the runtime calls Haskap's tools over MCP
# (harness.subscription.tool_server); here a stand-in plan session, in place of Claude Code,
# calls the file editor on a PNG in the role's working copy through the real socket, as the
# runtime would, and the answer it got is what would have gone to Z.ai. On Haskap's own
# client the SDK serialises the messages; the request it would send is read from it. No
# provider is called.

from __future__ import annotations

import asyncio
import base64
import json
import socket
from pathlib import Path
from types import SimpleNamespace

import pytest
from openhands.sdk.llm import ImageContent, TextContent
from pydantic import BaseModel

from harness.agents import image_gate, roles
from harness.config import ModelSpec, load_config
from harness.models import Role
from harness.runtime import sandbox
from harness.subscription import plan_role
from tests.support.claude_standin import minimal
from tests.support.vision_world import picture

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config/pipeline.yaml"
pytestmark = pytest.mark.skipif(not sandbox.available()[0],
                                reason="the confined file editor needs bubblewrap")
NOTE = "image not shown: this model is not sent images"


# Writes a working copy holding one PNG picture.
# Returns: (repo, the picture's bytes).
def _repo(tmp_path: Path) -> tuple[Path, bytes]:
    repo = tmp_path / "repo"
    repo.mkdir()
    data = picture(size=(320, 160), text="secret chart")
    (repo / "chart.png").write_bytes(data)
    (repo / "app.py").write_text("x = 1\n")
    return repo, data


# Stand-in plan session (the runtime's place): its one turn calls the file editor on
# chart.png over the role's MCP socket, exactly as Claude Code calls mcp__haskap__file_editor,
# keeps the MCP answer, and answers the role's schema.
class ViewingSession:
    # Keeps the tools socket the session was opened with.
    def __init__(self, tools_socket):
        self.socket, self.answers, self.on_item, self.on_started = tools_socket, [], None, None

    # Sends one MCP tools/call over the socket and returns the JSON-RPC answer.
    def _call(self, name: str, arguments: dict) -> dict:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(60)
            s.connect(str(self.socket))
            f = s.makefile("rwb")
            f.write(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                "params": {"name": name, "arguments": arguments}}).encode()
                    + b"\n")
            f.flush()
            return json.loads(f.readline())

    # The turn: one file editor view of chart.png, then a minimal answer.
    def turn(self, *, text, images, output_schema, effort=None, timeout=5400, cancelled=None,
             max_requests=None, idle_seconds=None):
        self.answers.append(self._call("file_editor", {"command": "view", "path": "chart.png"}))
        return {"status": "completed", "text": json.dumps(minimal(output_schema)), "usage": {},
                "requests": 1, "failure": None, "runtime": {}}

    # Does nothing.
    def close(self):
        pass


# Runs a Security reviewer (a read-only role with the file editor) on a plan route with the
# viewing session in place of the runtime.
# Returns: the MCP answers the session got.
def _review_on_plan(monkeypatch, tmp_path, *, provider: str, model_ref: str, env: str) -> list:
    from harness.agents import schemas

    repo, _ = _repo(tmp_path)
    sessions: list[ViewingSession] = []

    # Opens the stand-in session on the socket Haskap serves the role's tools on.
    def session(**kw):
        sessions.append(ViewingSession(kw["tools_socket"]))
        return sessions[-1], {"thread_id": "T", "resumed": False}

    monkeypatch.setattr(plan_role, "session", session)
    monkeypatch.setattr(plan_role, "_gates", {})
    cfg = load_config(CONFIG).model_copy(update={"runs_root": tmp_path / "runs",
                                                 "repo_path": repo})
    out, _plan = asyncio.run(plan_role.run_role_on_plan(
        role=Role.SECURITY_REVIEWER, spec=ModelSpec(model=model_ref, api_key_env=env),
        message="Review.", response_schema=schemas.VerdictOut, config=cfg, config_path=CONFIG,
        workspace=repo, provider=provider, run_id="r", resume_dir=tmp_path / "conv"))
    assert out is not None
    [s] = sessions
    return s.answers


# Returns: every base64 image payload in an MCP answer's content.
def _images_in(answer: dict) -> list[bytes]:
    return [base64.b64decode(c["data"]) for c in answer["result"]["content"]
            if c.get("type") == "image"]


# A GLM reviewer on the GLM Coding Plan (Claude Code against Z.ai) that views a PNG in its
# working copy is answered with text only: the note in place of the picture, never its bytes.
def test_a_glm_coding_plan_role_viewing_a_picture_file_sends_its_runtime_no_image(
        tmp_path, monkeypatch):
    [answer] = _review_on_plan(monkeypatch, tmp_path, provider="glm-coding",
                               model_ref="glm-coding/glm-5.3", env="ZAI_CODING_API_KEY")
    content = answer["result"]["content"]
    assert [c["type"] for c in content] == ["text", "text"], content
    assert content[1]["text"] == NOTE
    assert _images_in(answer) == []
    assert "chart.png" in content[0]["text"]


# The same view on Claude Code with a model that reads images returns the picture itself:
# the gate withholds images only where the rule says so.
def test_a_claude_role_viewing_a_picture_file_gets_the_picture(tmp_path, monkeypatch):
    [answer] = _review_on_plan(monkeypatch, tmp_path, provider="claude-code",
                               model_ref="anthropic/claude-opus-5-5", env="ANTHROPIC_API_KEY")
    assert _images_in(answer) == [(tmp_path / "repo" / "chart.png").read_bytes()]


# Kimi Code and Codex take images only for a model their records say reads them: a model
# the runtime does not record is sent none, and the GLM route none whatever the model.
@pytest.mark.parametrize("model,provider,expected", [
    ("glm-5.3", "glm-coding", False), ("glm-5.3-flash", "glm-coding", False),
    ("kimi-code/k3", "kimi-code", True), ("not-a-recorded-model", "openai", False),
    # The Kimi Code CLI's sessions are named kimi-code-signin, on the kimi-code connection.
    ("kimi-code/kimi-for-coding", "kimi-code-signin", True),
    ("claude-opus-5-5", "claude-code", True)])
def test_a_plan_runtime_is_handed_images_only_for_a_model_that_reads_them(model, provider,
                                                                          expected):
    assert plan_role.sends_images(model, provider) is expected


# Builds a reviewer's agent on model_ref with Haskap's own client (no proxy) and views
# chart.png through the agent's own file editor tool.
# Returns: (the observation, the SDK's messages for the model with that tool result).
def _view_on_client(tmp_path, model_ref: str, env: str):
    from openhands.sdk import Conversation
    from openhands.sdk.event import ActionEvent, ObservationEvent
    from openhands.sdk.llm import MessageToolCall
    from openhands.tools.file_editor.definition import FileEditorAction

    from harness.agents import schemas

    repo, _ = _repo(tmp_path)
    spec = ModelSpec(model=model_ref, api_key_env=env)
    agent = roles.build_agent(role=Role.SECURITY_REVIEWER, spec=spec,
                              response_schema=schemas.VerdictOut, usage_id="t",
                              sandbox_root=repo, confined=([], tmp_path))
    conv = Conversation(agent=agent, workspace=str(repo), max_iteration_per_run=1,
                        stuck_detection=False)
    try:
        conv._ensure_agent_ready()
        action = FileEditorAction(command="view", path=str(repo / "chart.png"))
        obs = conv.agent.tools_map["file_editor"](action, conv)
    finally:
        roles._close_tools(conv)
    call = MessageToolCall(id="c1", name="file_editor", arguments="{}", origin="completion")
    event = ActionEvent(thought=[], action=action, tool_name="file_editor", tool_call_id="c1",
                        tool_call=call, llm_response_id="r1")
    seen = ObservationEvent(observation=obs, action_id=event.id, tool_name="file_editor",
                            tool_call_id="c1")
    sent = agent.llm.format_messages_for_llm([event.to_llm_message(), seen.to_llm_message()])
    return obs, sent


# Returns: whether a formatted request holds an image anywhere (an image_url part or an
#   image data URL).
def _has_image(sent) -> bool:
    text = json.dumps(sent, default=str)
    return "image_url" in text or "data:image" in text


# On Haskap's own client a model the catalogue records without vision (GLM) is built with
# vision off: its editor says the note, and the request the SDK would send holds no image.
def test_haskaps_own_client_for_a_model_without_vision_sends_no_tool_image(tmp_path):
    obs, sent = _view_on_client(tmp_path, "glm/glm-5.3", "ZAI_API_KEY")
    assert not any(isinstance(p, ImageContent) for p in obs.to_llm_content)
    assert NOTE in [p.text for p in obs.to_llm_content if isinstance(p, TextContent)]
    assert not _has_image(sent), sent


# A model that reads images on a connection that sends them gets the picture.
def test_haskaps_own_client_for_a_vision_model_sends_the_tool_image(tmp_path):
    obs, sent = _view_on_client(tmp_path, "anthropic/claude-opus-5-5", "ANTHROPIC_API_KEY")
    assert any(isinstance(p, ImageContent) for p in obs.to_llm_content)
    assert _has_image(sent)


# Returns: a conversation state stand-in whose agent's model client is a plan placeholder
#   that takes images or not.
def _state(images: bool):
    return SimpleNamespace(agent=SimpleNamespace(llm=plan_role._placeholder_llm(images)))


# The closer view's cut-out goes to a model that takes images, and the note goes to one
# that does not.
@pytest.mark.parametrize("images", [True, False])
def test_the_closer_view_shows_its_view_only_to_a_model_that_takes_images(tmp_path, images):
    from harness.agents.closer_view_tool import (
        HaskapCloserViewAction,
        HaskapCloserViewTool,
    )

    capture = tmp_path / "S1.png"
    capture.write_bytes(picture(size=(800, 600), text="tile"))
    tiles = [{"id": "S1", "size": [400, 300], "capture": str(capture), "scale": 2,
              "page_top": 0, "viewport": [400, 300]}]
    [tool] = HaskapCloserViewTool.create(_state(images), tiles=tiles, artifacts=str(tmp_path))
    obs = tool(HaskapCloserViewAction(screenshot="S1", x=0, y=0, width=100, height=80))
    parts = list(obs.to_llm_content)
    assert any(isinstance(p, ImageContent) for p in parts) is images
    assert (NOTE in [p.text for p in parts if isinstance(p, TextContent)]) is not images


# A browser screenshot goes to a model that takes images, and the note goes to one that does
# not, by the agent's model client the tool was made for.
@pytest.mark.parametrize("images", [True, False])
def test_a_browser_screenshot_goes_only_to_a_model_that_takes_images(tmp_path, images):
    from harness.agents.browser_tool import HaskapBrowserObservation, HaskapBrowserTool

    [tool] = HaskapBrowserTool.create(_state(images), app_dir=str(tmp_path),
                                      artifacts=str(tmp_path))
    shot = tmp_path / "shot.png"
    shot.write_bytes(picture(size=(200, 100)))
    # What the executor answers a screenshot with (its session needs Chrome).
    obs = HaskapBrowserObservation.from_text(text="screenshot: ok", shot_paths=[str(shot)],
                                             images=tool.executor.images)
    parts = list(obs.to_llm_content)
    assert any(isinstance(p, ImageContent) for p in parts) is images
    assert (NOTE in [p.text for p in parts if isinstance(p, TextContent)]) is not images
    assert image_gate.NOTE == NOTE


# Stand-in plan session that keeps each turn's images and answers the role's schema.
class TurnSession:
    # Starts with no turns.
    def __init__(self):
        self.images, self.on_item, self.on_started = [], None, None

    # Keeps the images the turn carries and answers.
    def turn(self, *, text, images, output_schema, effort=None, timeout=5400, cancelled=None,
             max_requests=None, idle_seconds=None):
        self.images.append(list(images))
        return {"status": "completed", "text": json.dumps(minimal(output_schema)), "usage": {},
                "requests": 1, "failure": None, "runtime": {}}

    # Does nothing.
    def close(self):
        pass


# What a role asked to read a picture answers.
class _Reading(BaseModel):
    description: str


# Runs a visual inspector turn handed one picture on a plan route.
# Returns: the stand-in session (its turns' images).
def _read_on_plan(monkeypatch, tmp_path, *, provider: str, model_ref: str, env: str):
    sess = TurnSession()
    monkeypatch.setattr(plan_role, "session", lambda **kw: (sess, {"thread_id": "T",
                                                                    "resumed": False}))
    monkeypatch.setattr(plan_role, "_gates", {})
    tmp_path.mkdir(parents=True, exist_ok=True)
    shot = tmp_path / "shot.png"
    shot.write_bytes(picture(size=(200, 100)))
    cfg = load_config(CONFIG).model_copy(update={"runs_root": tmp_path / "runs",
                                                 "repo_path": tmp_path})
    asyncio.run(plan_role.run_role_on_plan(
        role=Role.VISUAL_INSPECTOR, spec=ModelSpec(model=model_ref, api_key_env=env),
        message="Read it.", response_schema=_Reading, config=cfg,
        config_path=CONFIG, images=[shot], provider=provider, run_id="r",
        resume_dir=tmp_path / "conv"))
    return sess


# A turn's pictures follow the same rule: a model its runtime does not record is refused
# before any turn is sent, and a recorded vision model gets them.
def test_a_turns_pictures_go_only_to_a_model_its_runtime_records_as_reading_them(
        tmp_path, monkeypatch):
    with pytest.raises(RuntimeError, match="is not recorded as accepting images"):
        _read_on_plan(monkeypatch, tmp_path / "a", provider="openai",
                      model_ref="openai/not-a-recorded-model", env="OPENAI_API_KEY")
    with pytest.raises(RuntimeError, match="is not recorded as accepting images"):
        _read_on_plan(monkeypatch, tmp_path / "b", provider="claude-code",
                      model_ref="anthropic/not-a-recorded-model", env="ANTHROPIC_API_KEY")
    sess = _read_on_plan(monkeypatch, tmp_path / "c", provider="claude-code",
                         model_ref="anthropic/claude-opus-5-5", env="ANTHROPIC_API_KEY")
    assert [len(i) for i in sess.images] == [1]


# Every model the catalogue records as reading images on a plan connection that sends them
# is recorded by that plan's runtime too, so the Task Planner and the visual roles on a
# plan keep their pictures: by the pinned Codex's own list where it can be read, else (a
# sandboxed process, where Codex's home is not) by the catalogue's record on the ChatGPT
# connection; a model neither records is still sent none.
@pytest.mark.parametrize("codex_list", ["as_installed", "unreadable"])
def test_every_catalogued_vision_model_on_a_plan_is_one_its_runtime_records(monkeypatch,
                                                                              codex_list):
    from harness import providers
    from harness.catalog import capabilities
    from harness.catalog.enforcement import known_models, model_info
    from harness.subscription import codex_runtime

    if codex_list == "unreadable":
        monkeypatch.setattr(codex_runtime, "known_models", lambda home: {})
    assert not plan_role.sends_images("not-a-recorded-model", "openai")
    for provider in ("claude-code", "kimi-code", "kimi-code-signin", "openai"):
        route = capabilities.route_of(provider)
        for ref in known_models():
            info = model_info(ref)
            if route in (info.get("served_on") or {}) and "vision" in (info.get("caps") or ()):
                # As plan_model gives it: a Kimi Code reference whole, others bare.
                given = ref if route == "kimi-code" else providers.split(ref)[1]
                assert plan_role.sends_images(given, provider), (provider, ref)
