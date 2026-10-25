# tests/subscriptions/test_subscription_roles.py
# Purpose: Checks, for every role on a ChatGPT plan, what reaches the Responses API at
#   the request boundary through the production plan path.
# Used by: pytest (scripts/run_tests.py collects it);
#   tests/subscriptions/test_claude_roles.py imports its roles, schemas, FakeSession and
#   helpers.
# The path is the pinned Codex runtime, the broker's session, the MCP bridge and
# Haskap's tool server. Each request must carry the role's own instructions and nothing
# of Codex's, exactly the role's API-path tools (none for a tool-less role), and the
# role's answer schema as a strict structured output; roles that work from screenshots
# also get the image bytes in the opening message and in tool results. The API is a
# local stand-in; this checks transport, not what a model does with it.

from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import json
from pathlib import Path

import pytest

from harness.agents import schemas
from harness.config import ModelSpec, load_config
from harness.models import BROWSER_ROLES, READ_ONLY_ROLES, TOOL_LESS_ROLES, Role
from harness.runtime import confine
from harness.subscription import plan_role, schema
from tests.support import delegation_world as dw
from tests.support.plan_standin import needs_codex
from tests.support.standin_openai_auth import OpenAIAuth
from tests.support.standin_responses import Responses, call, text

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config/pipeline.yaml"
NS = "mcp__haskap"
pytestmark = [pytest.mark.toolchain,
              needs_codex(),
              pytest.mark.skipif(confine.abi() < 1, reason="no Landlock on this kernel")]
SPEC = ModelSpec(model="openai/gpt-5.6-terra", api_key_env="OPENAI_API_KEY")
SCHEMA = {Role.PLANNER: schemas.PlanOut, Role.RND_COMPARE: schemas.CompareOut,
          Role.BUILDER: schemas.BuilderOut, Role.DEPENDENCY_CHECK: schemas.DependencyOut,
          Role.SECURITY_REVIEWER: schemas.VerdictOut, Role.ARCHITECTURE_REVIEWER: schemas.VerdictOut,
          Role.SYNTHESIZER: schemas.SynthesisOut, Role.ESCALATION: schemas.EscalationOut,
          Role.TEST_ENGINEER: schemas.AcceptanceTestsOut,
          Role.BROWSER_ACCEPTANCE: schemas.BrowserAcceptanceOut,
          Role.VISUAL_INSPECTOR: schemas.VisualInspectionOut}
ROLES = list(SCHEMA)


# The developer tools a built-in profile lists, by the role it runs (its profile's tools,
# harness.agents.roles.builtin_dev_tools): the test runner only beside a terminal; and the
# Builder's document, data and chart tools (the document reader where the readers are
# installed: tests/support/delegation_world.builder_document_tools).
DEV_TOOLS = {Role.BUILDER: {"run_tests", "code_search", "git_history",
                            *dw.builder_document_tools()},
             Role.TEST_ENGINEER: {"run_tests"},
             Role.SECURITY_REVIEWER: {"code_search", "git_history"},
             Role.ARCHITECTURE_REVIEWER: {"code_search", "git_history"}}


# Returns the Haskap tool names a role has on the API path.
def expected_tools(role: Role) -> set[str]:
    if role in TOOL_LESS_ROLES:
        return set()
    if role in READ_ONLY_ROLES:
        return {"file_editor", "inspect_archive"}
    if role in BROWSER_ROLES:
        return {"haskap_browser"}
    if role is Role.VISUAL_INSPECTOR:
        return {"haskap_closer_view"}
    return {"terminal", "file_editor", "inspect_archive", "task_tracker"} | DEV_TOOLS.get(role, set())


# Returns a PNG of the given size with a red rectangle placed by seed.
def _png(seed: int, size=(640, 400)) -> bytes:
    from PIL import Image, ImageDraw

    img = Image.new("RGB", size, (250, 250, 250))
    ImageDraw.Draw(img).rectangle([20 + seed, 20, 200 + seed, 120], fill=(200, 20, 20))
    out = io.BytesIO()
    img.save(out, "PNG")
    return out.getvalue()


# Stand-in browser session: each screenshot writes a new PNG into the artifacts folder;
# every other action answers with fixed page text.
class FakeSession:
    # Creates the artifacts folder and the screenshot count.
    def __init__(self, art: Path):
        self.art, self.n = Path(art), 0
        self.art.mkdir(parents=True, exist_ok=True)

    # Answers one browser action; a screenshot writes S<n>.png and returns its details.
    def request(self, action: dict) -> dict:
        if action.get("op") == "screenshot":
            self.n += 1
            p = self.art / f"S{self.n}.png"
            p.write_bytes(_png(self.n))
            return {"ok": True, "op": "screenshot", "url": "http://127.0.0.1:8000/", "title": "Counter",
                    "screenshot": {"id": f"S{self.n}", "path": str(p), "viewport": [640, 400]}}
        return {"ok": True, "op": action.get("op"), "result": "Count: 0",
                "url": "http://127.0.0.1:8000/", "title": "Counter"}

    # Returns an empty closing report.
    def close(self) -> dict:
        return {"ok": True, "op": "close", "assertions": [], "screenshots": []}


CFG = load_config(CONFIG)


# Returns what the API path puts in the role's system message: its prompt with the
# configuration's chaining setting.
def instructions(role: Role) -> str:
    from harness.agents.roles import role_instructions

    return role_instructions(role, CFG)


# Returns the role whose instructions are in the request's developer message, or None.
def _role_of(body: dict) -> Role | None:
    dev = json.dumps([it for it in body.get("input", []) if it.get("role") == "developer"])
    return next((r for r in ROLES if json.dumps(instructions(r))[1:-1] in dev), None)


# Returns how many function call outputs the request carries.
def _results(body: dict) -> int:
    return sum(1 for it in body.get("input", []) if it.get("type") == "function_call_output")


# Stand-in Responses reply: a browser role takes one screenshot, the visual inspector
# asks for one closer view, then each role answers "{}".
def script(body, n):
    role = _role_of(body)
    if role in BROWSER_ROLES and _results(body) == 0:
        return call("haskap_browser", {"op": "screenshot", "name": "home"}, namespace=NS)
    if role is Role.VISUAL_INSPECTOR and _results(body) == 0:
        return call("haskap_closer_view", {"screenshot": "S1", "x": 10, "y": 10, "width": 200,
                                           "height": 100}, namespace=NS)
    return text("{}")


# Returns the tool names offered in Haskap's namespace in the request.
def _offered(body: dict) -> set[str]:
    names = set()
    for it in body.get("input", []):
        if it.get("type") == "additional_tools":
            for ns in it["tools"]:
                if ns.get("type") == "namespace" and ns.get("name") == NS:
                    names |= {t["name"] for t in ns.get("tools", [])}
    return names


# Returns the base64 data of every input_image found anywhere in value.
def _images(value) -> list[str]:
    out = []
    if isinstance(value, dict):
        if value.get("type") == "input_image":
            out.append((value.get("image_url") or "").partition(",")[2])
        for v in value.values():
            out += _images(v)
    elif isinstance(value, list):
        for v in value:
            out += _images(v)
    return out


# Module-scoped fixture: signs in to stand-in ChatGPT and runs every role once on the
# plan path.
# Returns: Per role, its requests, artifacts folder, screenshots and conversation
# (yielded); patches are undone and the stand-ins closed afterwards.
@pytest.fixture(scope="module")
def recorded(tmp_path_factory):
    from harness.specialists import browser as browser_mod
    from harness.subscription import openai_signin

    tmp = tmp_path_factory.mktemp("plan-roles")
    mp = pytest.MonkeyPatch()
    auth, api = OpenAIAuth(), Responses(script)
    mp.setenv("HASKAP_SUBSCRIPTIONS", str(tmp / "subs"))
    mp.setenv("XDG_STATE_HOME", str(tmp / "state"))
    mp.setenv("HASKAP_OPENAI_AUTH_BASE", auth.base)
    mp.setenv("HASKAP_OPENAI_API_BASE", api.base_url)
    mp.setenv("HASKAP_LOCAL_ONLY", "1")
    mp.setattr(browser_mod, "session", lambda app_dir, art, app=None, **kw: FakeSession(art))
    import urllib.request
    a = openai_signin.Attempt()
    urllib.request.urlopen(a.authorize_url, timeout=10).read()
    config = load_config(CONFIG).model_copy(update={"runs_root": tmp / "runs", "repo_path": tmp})
    work = tmp / "work"
    work.mkdir()
    out = {}
    try:
        for role in ROLES:
            n = len(api.responses())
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
            _result, conv = asyncio.run(plan_role.run_role_on_plan(
                role=role, spec=SPEC, message="TASK: the counter page.",
                response_schema=SCHEMA[role], config=config, config_path=CONFIG,
                workspace=None if role in TOOL_LESS_ROLES else work, images=shots, views=views,
                browser=browser, hook_log=tmp / "hooks.jsonl"))
            out[role] = {"requests": api.responses()[n:], "art": art, "shots": shots,
                         "conv": conv}
        yield out
    finally:
        mp.undo()
        api.close()
        auth.close()


# Checks for each role that every request has one developer message with the role's
# instructions, nothing of Codex's, the exact tool set, the strict schema and no
# top-level tools, and is authorized.
@pytest.mark.parametrize("role", ROLES, ids=[r.value for r in ROLES])
def test_each_request_carries_the_role_s_instructions_tools_and_schema(recorded, role):
    reqs = recorded[role]["requests"]
    assert reqs, "the role reached the runtime"
    want_schema = schema.strict(SCHEMA[role])
    for body in (r["body"] for r in reqs):
        dev = [it for it in body["input"] if it.get("type") == "message" and it.get("role") == "developer"]
        assert len(dev) == 1, "one developer message: the role's instructions, nothing of Codex's"
        assert json.dumps(instructions(role))[1:-1] in json.dumps(dev)
        assert "You are Codex" not in json.dumps(body["input"])
        assert _offered(body) == expected_tools(role), (role, _offered(body))
        fmt = body["text"]["format"]
        assert fmt["type"] == "json_schema" and fmt["strict"] is True and fmt["schema"] == want_schema
        assert not body.get("tools"), "no top-level tools of the runtime's own"
    assert all(r["authorized"] for r in reqs)


# Checks that both screenshots arrive byte for byte in the opening message and the
# closer view returns as an image.
def test_the_visual_inspector_s_screenshots_and_closer_views_arrive_as_images(recorded):
    got = recorded[Role.VISUAL_INSPECTOR]
    first, after = got["requests"][0]["body"], got["requests"][1]["body"]
    sent = [hashlib.sha256(base64.b64decode(d)).hexdigest() for d in _images(first["input"])]
    want = [hashlib.sha256(p.read_bytes()).hexdigest() for p in got["shots"]]
    assert sent == want, "both screenshots, byte for byte, in the opening message"
    outputs = [it for it in after["input"] if it.get("type") == "function_call_output"]
    assert outputs and _images(outputs), "the closer view comes back as an image"


# Checks that each browser role's screenshot returns byte for byte as the tool result's
# image.
@pytest.mark.parametrize("role", sorted(BROWSER_ROLES, key=lambda r: r.value),
                         ids=lambda r: r.value)
def test_a_browser_role_s_screenshot_comes_back_as_an_image_in_the_tool_result(recorded, role):
    got = recorded[role]
    after = got["requests"][1]["body"]
    outputs = [it for it in after["input"] if it.get("type") == "function_call_output"]
    [image] = _images(outputs)
    assert hashlib.sha256(base64.b64decode(image)).hexdigest() == hashlib.sha256(
        (got["art"] / "S1.png").read_bytes()).hexdigest()
