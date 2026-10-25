# tests/providers/test_browser_transport.py
# Purpose: Checks what a browser role's screenshots look like when they leave
#   the machine, for every browser role and model setup offers.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Every combination setup offers (each browser role with each model offered
# for it) runs through the production path: run_role builds the agent, the SDK
# runs the conversation, litellm formats the request and the egress proxy
# forwards it. The provider is a local recorder (tests/support/model_recorder.py),
# and the browser session is a stand-in that returns a known screenshot, so the
# bytes that should arrive are known exactly. For each request it checks the
# image payloads (type, media type, the exact bytes), that a tool's text and
# image arrive together as the API documents a tool result, that the image is
# still in the history on the next turn, the tools offered, the role's
# instructions in the system position and the result schema on `finish`. This
# checks transport, not whether a model understands the image. Nothing leaves
# 127.0.0.1.

from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import json
from pathlib import Path

import pytest

from harness.agents import schemas
from harness.agents.prompts import system_prompt
from harness.models import Role
from tests.support.model_recorder import Recorder, Reply

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config" / "pipeline.yaml"
SLOT = {Role.BROWSER_ACCEPTANCE: "browser-acceptance", Role.VISUAL_INSPECTOR: "visual-inspector"}
API_ROUTES = ("anthropic", "openai")
SCHEMA = {Role.BROWSER_ACCEPTANCE: schemas.BrowserAcceptanceOut,
          Role.VISUAL_INSPECTOR: schemas.VisualInspectionOut}
ANSWER = {Role.BROWSER_ACCEPTANCE: {"checks": [{"criterion": "1", "assertions": ["A1"],
                                                "outcome": "checked"}]},
          Role.VISUAL_INSPECTOR: {"findings": [], "looked_at": ["S1", "S2"], "overall": "fine"}}


# Returns PNG bytes of a 1280x800 (or `size`) test image drawn from `seed`.
def _png(seed: int, size=(1280, 800)) -> bytes:
    from PIL import Image, ImageDraw

    img = Image.new("RGB", size, (250, 250, 250))
    d = ImageDraw.Draw(img)
    d.rectangle([40 + seed, 40, 400 + seed, 200], fill=(200, 20, 20))
    d.text((60, 300), f"screenshot {seed}", fill=(0, 0, 0))
    out = io.BytesIO()
    img.save(out, "PNG")
    return out.getvalue()


# Stand-in browser session the tool talks to, answering as the worker does:
# each screenshot writes a numbered PNG into the artifacts folder.
class FakeSession:
    # Keeps the artifacts folder (created) and the screenshot count.
    def __init__(self, art: Path):
        self.art, self.n = Path(art), 0
        self.art.mkdir(parents=True, exist_ok=True)

    # Answers a screenshot request with a new PNG and its record; any other action
    # with a fixed read result.
    def request(self, action: dict) -> dict:
        if action.get("op") == "screenshot":
            self.n += 1
            path = self.art / f"S{self.n}.png"
            path.write_bytes(_png(self.n))
            return {"ok": True, "op": "screenshot", "url": "http://127.0.0.1:8000/",
                    "title": "Counter", "screenshot": {"id": f"S{self.n}", "path": str(path),
                                                       "viewport": [1280, 800]}}
        return {"ok": True, "op": action.get("op"), "result": "Count: 0",
                "url": "http://127.0.0.1:8000/", "title": "Counter"}

    # Answers the session's close with no assertions or screenshots.
    def close(self) -> dict:
        return {"ok": True, "op": "close", "assertions": [], "screenshots": []}


# Returns the browser role whose system prompt the system text holds, or None.
def _role_of(system: str) -> Role | None:
    return next((r for r in SLOT if system_prompt(r) in system), None)


# Scripted model for the recorder: browser roles take a screenshot, read, then
# finish; the visual inspector asks for one closer view, then finishes (its
# screenshots are in its opening message).
class Script:
    # Returns the scripted reply for the request, by role and tool results so far.
    def __call__(self, req) -> Reply:
        role = _role_of(req.system)
        if role is None:
            return Reply(text="no role")
        if role is Role.VISUAL_INSPECTOR:
            if req.tool_results == 0:
                return Reply("haskap_closer_view", {"screenshot": "S1", "x": 20, "y": 20,
                                                     "width": 400, "height": 200})
            return Reply("finish", {"message": "done", **ANSWER[role]})
        browser = next(t for t in req.tools if "browser" in t)
        if req.tool_results == 0:
            return Reply(browser, {"op": "screenshot", "name": "home"})
        if req.tool_results == 1:
            return Reply(browser, {"op": "read", "selector": "#count"})
        return Reply("finish", {"message": "done", **ANSWER[role]})


# Returns every image in a request part as (media type, base64 data), for both
# the Anthropic and the Responses shapes, searched recursively.
def _images(value) -> list[tuple[str, str]]:
    out = []
    if isinstance(value, dict):
        if value.get("type") == "image" and isinstance(value.get("source"), dict):
            src = value["source"]
            out.append((src.get("media_type", ""), src.get("data", "")))
        elif value.get("type") == "input_image":
            url = value.get("image_url") or ""
            head, _, data = url.partition(",")
            out.append((head.removeprefix("data:").removesuffix(";base64"), data))
        else:
            for v in value.values():
                out += _images(v)
    elif isinstance(value, list):
        for v in value:
            out += _images(v)
    return out


# Returns the sha256 of base64-decoded data.
def _sha(b64: str) -> str:
    return hashlib.sha256(base64.b64decode(b64)).hexdigest()


# Runs every offered combination once through the recorder (stand-in browser
# session, pinned prices applied as a run does, litellm's table restored
# after); yields each combination's answer, requests, artifacts and
# screenshots. Module scope.
@pytest.fixture(scope="module")
def recorded(tmp_path_factory):
    from harness.agents import roles
    from harness.config import load_config
    from harness.runtime import credentials
    from harness.runtime import proxy as proxy_mod
    from harness.specialists import browser as browser_mod

    tmp = tmp_path_factory.mktemp("transport")
    config = load_config(CONFIG).model_copy(update={"runs_root": tmp / "runs"})
    choices = _choices()
    rec = Recorder(Script())
    mp = pytest.MonkeyPatch()
    mp.setitem(proxy_mod.UPSTREAM, "anthropic", rec.url)
    mp.setitem(proxy_mod.UPSTREAM, "openai", rec.url + "/v1")
    mp.setitem(credentials._SECRETS, "ANTHROPIC_API_KEY", "sk-recorder-not-a-key")
    mp.setitem(credentials._SECRETS, "OPENAI_API_KEY", "sk-recorder-not-a-key")
    mp.setattr(browser_mod, "session", lambda app_dir, art, app=None, **kw: FakeSession(art))
    # As a run does before its first call (cli / spec: ``roles.use_prices``):
    # the model client is given each model's pinned prices and, for a model
    # the catalogue records from the provider's documentation (GPT-6 Astra),
    # its documented capabilities and API. litellm's table is put back after.
    import copy

    import litellm

    from harness.record import prices

    table = copy.deepcopy(litellm.model_cost)
    roles.use_prices(prices.snapshot_for({m for ch in choices.values() for m in ch}))
    results = {}
    try:
        for role, slot in SLOT.items():
            for model, spec in sorted(choices[slot].items()):
                n = len(rec.requests)
                art = tmp / "art" / f"{role.value}-{model.replace('/', '_')}"
                shots, views = [], None
                if role is Role.VISUAL_INSPECTOR:
                    art.mkdir(parents=True)
                    for i in (1, 2):
                        (art / f"S{i}.png").write_bytes(_png(10 + i))
                        shots.append(art / f"S{i}.png")
                    # The tile's capture, at twice the size it is sent at.
                    (art / "S1.capture.png").write_bytes(_png(11, (2560, 1600)))
                    (art / "closer").mkdir()
                    views = {"tiles": [{"id": "S1", "capture": str(art / "S1.capture.png"),
                                        "size": [1280, 800], "scale": 2, "page_top": 0,
                                        "viewport": [1280, 800]}],
                             "artifacts": str(art / "closer"), "limit": 4}

                # Runs the role through roles.run_role inside the egress proxy for its run.
                async def go(role=role, spec=spec, art=art, shots=shots, views=views):
                    with proxy_mod.egress(runs_root=tmp / "runs", run_id=f"run-{role.value}"):
                        return await roles.run_role(
                            role=role, spec=spec, message="TASK: check the counter page.",
                            response_schema=SCHEMA[role], config=config, config_path=CONFIG,
                            images=shots, views=views,
                            browser=None if role is Role.VISUAL_INSPECTOR else {
                                "app_dir": str(tmp), "artifacts": str(art),
                                "app": {"command": "true", "port": 8000}, "seconds": 60,
                                "viewport": [1280, 800]})

                out, _conv = asyncio.run(go())
                results[(role, model)] = {"out": out, "requests": rec.requests[n:], "art": art,
                                          "shots": shots}
        yield results
    finally:
        litellm.model_cost.clear()
        litellm.model_cost.update(table)
        mp.undo()
        rec.close()


# Returns what setup's model picker offers each browser role on the recorded
# API connections (availability.options, less incompatible choices), each with
# its role settings (v4.spec_for).
def _choices() -> dict:
    from harness.providers import availability
    from harness.workflow import agents, v4

    rts = agents.static_routes()
    return {slot: {o["model"]: v4.spec_for(o["model"], role.value, CONFIG)
                   for o in availability.options(slot, rts) if o["route"] in API_ROUTES
                   and not o["incompatible"]}
            for role, slot in SLOT.items()}


# Returns every (role, model) combination offered.
def _combos():
    ch = _choices()
    return [(r, m) for r, slot in SLOT.items() for m in sorted(ch[slot])]


COMBOS = _combos()
ids = [f"{r.value}-{m}" for r, m in COMBOS]


# Each browser role is offered, on each API connection, exactly the models it
# serves whose recorded capabilities include image input and tool calls.
def test_every_browser_role_is_offered_exactly_the_api_models_that_take_images_and_tools():
    from harness.providers import availability
    from tests.support.probes import model_capabilities

    takes = {m for r in API_ROUTES for m in availability.route_models(r)
             if {"vision", "tool_calls"} <= model_capabilities(m)}
    assert {m.split("/")[0] for m in takes} == set(API_ROUTES)
    for role, slot in SLOT.items():
        assert {m for r, m in COMBOS if r is role} == takes, slot


# A model whose recorded capabilities lose images or tools is not offered to
# any browser role.
def test_a_model_without_recorded_images_or_tools_is_not_offered(monkeypatch):
    from tests.support.catalogue import without_caps

    assert all("openai/gpt-6-astra" in ch for ch in _choices().values())
    without_caps(monkeypatch, "openai/gpt-6-astra")
    assert all("openai/gpt-6-astra" not in ch for ch in _choices().values())


# Check: the role's answer came back in its result schema.
def _the_answer_comes_back_in_the_role_s_schema(recorded, role, model):
    got = recorded[(role, model)]
    assert got["out"] is not None, [r.path for r in got["requests"]]
    assert isinstance(got["out"], SCHEMA[role])


# Check: every request carries the role's instructions once in the system
# position, exactly the role's tools, and the result schema on `finish`.
def _each_request_carries_the_role_s_instructions_tools_and_schema(recorded, role, model):
    reqs = recorded[(role, model)]["requests"]
    assert reqs and all(r.provider == model.split("/")[0] for r in reqs)
    for r in reqs:
        assert r.system.count(system_prompt(role)) == 1, "the instructions, once, as system"
        want = ({"finish", "haskap_closer_view"} if role is Role.VISUAL_INSPECTOR
                else {"finish", "haskap_browser", "think"})
        assert set(r.tools) == want, set(r.tools)
        finish = r.tools["finish"].get("properties") or {}
        assert set(SCHEMA[role].model_fields) <= set(finish), "finish carries the result schema"


# Check: the tool's screenshot arrives as the documented tool result (text
# then image, one output per call) with the exact bytes, and stays in the
# history on the next turn.
def _a_screenshot_from_the_tool_arrives_with_its_text_and_stays_for_the_next_turn(recorded, role, model):
    got = recorded[(role, model)]
    reqs = got["requests"]
    assert len(reqs) == 3, [r.tool_results for r in reqs]
    shot = got["art"] / "S1.png"
    want = hashlib.sha256(shot.read_bytes()).hexdigest()
    first_turn, after_shot, after_read = reqs
    assert _images(first_turn.body.get("messages") or first_turn.body.get("input")) == []
    for r in (after_shot, after_read):
        if r.provider == "anthropic":
            results = [b for m in r.body["messages"] if isinstance(m.get("content"), list)
                       for b in m["content"] if b.get("type") == "tool_result"]
            shot_result = results[0]
            parts = shot_result["content"]
            assert [p["type"] for p in parts] == ["text", "image"], parts
            assert "screenshot S1" in parts[0]["text"]
            [(media, data)] = _images(parts)
        else:
            outputs = [i for i in r.body["input"] if i.get("type") == "function_call_output"]
            call_ids = [o["call_id"] for o in outputs]
            assert len(call_ids) == len(set(call_ids)), "one output per call, as documented"
            shot_out = outputs[0]
            parts = shot_out["output"]
            assert isinstance(parts, list) and [p["type"] for p in parts] == ["input_text", "input_image"]
            assert "screenshot S1" in parts[0]["text"]
            [(media, data)] = _images(parts)
        assert media == "image/png" and _sha(data) == want, "the exact screenshot bytes"


# Check: the visual inspector's two screenshots arrive in its opening user
# message, in order, byte for byte, with the task.
def _the_inspector_s_screenshots_arrive_in_its_opening_message(recorded, role, model):
    got = recorded[(role, model)]
    req, _after = got["requests"]
    want = [hashlib.sha256(p.read_bytes()).hexdigest() for p in got["shots"]]
    sent = req.body.get("messages") or req.body.get("input")
    user = [m for m in sent if m.get("role") == "user"]
    images = _images(user)
    assert [m for m, _ in images] == ["image/png", "image/png"]
    assert [_sha(d) for _, d in images] == want, "both screenshots, in order, byte for byte"
    assert any("TASK: check the counter page." in t for t in req.user)


# The proxy recorded every request before forwarding it, with its images
# counted in the input estimate at the sizes sent (the screenshots and the
# closer view).
def test_the_proxy_measured_each_request_with_its_images(recorded):
    base = next(iter(recorded.values()))["art"].parents[1] / "runs"
    rows = [json.loads(x) for d in base.iterdir() for x in (d / "requests.jsonl").read_text().splitlines()]
    with_images = [r for r in rows if r["images"]]
    assert with_images and all(r["image_tokens"] > 0 for r in with_images)
    sizes = {tuple(i) for r in with_images for i in r["images"]}
    assert sizes == {(1280, 800), (800, 400)}, "the screenshots and the closer view, as sent"


# Setup refuses a browser role whose only model has neither image input nor tool calls,
# naming the role and what none of its models can do.
def test_a_model_that_cannot_take_screenshots_is_refused_with_the_reason(monkeypatch):
    from harness.config import load_config
    from harness.providers import availability
    from harness.runtime import agent_profiles as ap
    from harness.workflow import agents, v4
    from harness.workflow import definition as wf
    from tests.support.catalogue import without_caps

    without_caps(monkeypatch, "openai/gpt-6-astra")

    cfg = load_config(CONFIG, mode="trial")
    p = wf.default_definition(cfg, CONFIG, ["prepare", "implement", "browser-validation",
                                            "independent-review"])["parameters"]
    sel = {"route": "openai", "model": "openai/gpt-6-astra"}
    p["agents"]["browser-acceptance"]["chain"] = [sel]
    with pytest.raises(wf.WorkflowError) as err:
        v4.resolve_parameters(p, cfg, CONFIG)
    [prob] = [x for x in err.value.problems
              if x.path == "parameters.agents.browser-acceptance.chain"]
    prof = ap.BY_ID["browser-acceptance"]
    assert availability.of(sel, prof.needs, profile=prof.id, rts=agents.static_routes())[
        "kind"] == "capability"
    assert prob.message.startswith(agents.no_model_sentence(prof.name, prof.needs)), prob
    assert "reads images and calls tools" in prob.message


# A specialist that works from images is not offered a model without image
# input, with the reason the Agent profiles page gives, while a model with it
# stays available.
def test_setup_names_each_model_it_does_not_offer_and_why(monkeypatch):
    from harness.providers import availability
    from harness.runtime import agent_profiles as ap
    from harness.workflow import agents
    from tests.support.catalogue import without_caps

    without_caps(monkeypatch, "openai/gpt-6-astra")

    rts = agents.static_routes()
    for pid in ("browser-acceptance", "visual-inspector"):
        a = availability.of({"route": "openai", "model": "openai/gpt-6-astra"},
                            ap.BY_ID[pid].needs, profile=pid, rts=rts)
        assert not a["available"] and "image input" in a["reason"], a
        assert availability.of({"route": "openai", "model": "openai/gpt-5.6-terra"},
                               ap.BY_ID[pid].needs, profile=pid, rts=rts)["available"]


# Check: the inspector's closer view comes back as a tool result with its text,
# at twice the detail (the 400 by 200 region as 800 by 400), byte for byte.
def _the_inspector_s_closer_view_comes_back_with_its_text_at_twice_the_detail(recorded, role, model):
    from PIL import Image

    got = recorded[(role, model)]
    _first, after = got["requests"]
    view = got["art"] / "closer" / "C1-S1.png"
    assert Image.open(view).size == (800, 400), "the 400 by 200 region at twice the detail"
    want = hashlib.sha256(view.read_bytes()).hexdigest()
    if after.provider == "anthropic":
        [result] = [b for m in after.body["messages"] if isinstance(m.get("content"), list)
                    for b in m["content"] if b.get("type") == "tool_result"]
        parts = result["content"]
        assert [p["type"] for p in parts] == ["text", "image"]
    else:
        [output] = [i for i in after.body["input"] if i.get("type") == "function_call_output"]
        parts = output["output"]
        assert [p["type"] for p in parts] == ["input_text", "input_image"]
    assert "closer view C1 of S1" in (parts[0].get("text") or "")
    [(media, data)] = _images(parts)
    assert media == "image/png" and _sha(data) == want


# Each property over every combination the recording made; one failure names
# every combination it fails for.

# Runs `check` over every combination and fails once, naming every
# combination it failed for.
def _every(recorded, combos, check):
    failed = {}
    for role, model in combos:
        try:
            check(recorded, role, model)
        except AssertionError as e:
            failed[f"{role.value}-{model}"] = str(e)[:400]
    assert combos and not failed, failed


# Every combination's answer comes back in the role's schema.
def test_the_answer_comes_back_in_the_role_s_schema(recorded):
    _every(recorded, COMBOS, _the_answer_comes_back_in_the_role_s_schema)


# Every combination's requests carry the role's instructions, tools and schema.
def test_each_request_carries_the_role_s_instructions_tools_and_schema(recorded):
    _every(recorded, COMBOS, _each_request_carries_the_role_s_instructions_tools_and_schema)


# For the browser roles, the screenshot arrives with its text and stays for
# the next turn.
def test_a_screenshot_from_the_tool_arrives_with_its_text_and_stays_for_the_next_turn(recorded):
    _every(recorded, [c for c in COMBOS if c[0] is not Role.VISUAL_INSPECTOR], _a_screenshot_from_the_tool_arrives_with_its_text_and_stays_for_the_next_turn)


# For the visual inspector, its screenshots arrive in its opening message.
def test_the_inspector_s_screenshots_arrive_in_its_opening_message(recorded):
    _every(recorded, [c for c in COMBOS if c[0] is Role.VISUAL_INSPECTOR], _the_inspector_s_screenshots_arrive_in_its_opening_message)


# For the visual inspector, its closer view comes back at twice the detail.
def test_the_inspector_s_closer_view_comes_back_with_its_text_at_twice_the_detail(recorded):
    _every(recorded, [c for c in COMBOS if c[0] is Role.VISUAL_INSPECTOR], _the_inspector_s_closer_view_comes_back_with_its_text_at_twice_the_detail)
