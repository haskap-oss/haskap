# tests/ui/test_theme_maker.py
# Purpose: Checks "Describe a theme" (harness.ui.theme_maker) on the provider stand-in
#   (tests/support/provider_standin.py), never a live model: the request goes through Haskap's
#   model proxy (an egress proxy of its own, a grant for the one request) on the planner's
#   connection, with Haskap's rules as the system message and the description as the request;
#   a good answer becomes a theme record with a background of its own (a shader, kept as text) or a
#   ready-made one; a hard-to-read colour is fixed and said; an answer that is not JSON, or names a
#   colour, font or choice outside the lists (Bokeh and an animation made of layers among them), or
#   a shader that is not plain text with a main function, or that reads a texture, the mouse or a
#   directive, is refused; asked only for a background, the theme route takes a background alone
#   (the theme colours stay as they are); a follow-up sends the current
#   shader; the fix route sends the shader and its compile error and takes the fixed one; with no
#   model connected Haskap says so and points to Models.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.ui import theme_maker

MODEL = "anthropic/claude-sonnet-5"
# A background shader as a model writes one: its settings tagged, in the theme's colours.
SHADER = """// Falling leaves past a warm window.
// @color u_leaf "Leaf colour" #D07A3C
// @color u_glow "Glow colour" warm
// @range u_speed "Speed" 0.1 2.0 1.0
// @range u_count "How many" 4 40 22
uniform vec3 u_leaf; uniform vec3 u_glow; uniform float u_speed; uniform float u_count;
float h(float n){ return fract(sin(n) * 43758.5453); }
void main(){
  vec2 uv = gl_FragCoord.xy / u_res; float ar = u_res.x / u_res.y; vec2 p = vec2(uv.x * ar, uv.y);
  vec3 col = mix(u_bg, u_panel, uv.y) + u_glow * 0.4 * exp(-3.5 * length(p - vec2(ar * 0.78, 0.72)));
  for (float i = 0.0; i < 40.0; i++){ if (i >= u_count) break;
    float y = 1.15 - fract(u_time * u_speed * 0.05 * (1.0 + h(i)) + h(i * 3.1));
    float x = h(i * 7.3) * ar + 0.06 * snoise(vec3(i, u_time * u_speed * 0.2, 0.0));
    col = mix(col, u_leaf, smoothstep(0.02, 0.0, length(p - vec2(x, y))) * 0.9); }
  gl_FragColor = vec4(col, 1.0);
}"""
GOOD = {"name": "Autumn library",
        "light": {"background": "#F6F0E6", "ink": "#2A2119", "accent": "#8A3B12", "panel": "#FBF7F0",
                  "dim": "#5E5246", "border": "#DCCFBE"},
        "dark": {"background": "#1E1813", "ink": "#F1E8DC", "accent": "#E59A5C", "panel": "#2A221B",
                 "dim": "#C2B4A3", "border": "#4A3D31"},
        "material": "solid", "corners": "rounded", "borders": "subtle", "shadows": "soft",
        "density": "comfortable", "body_font": "sourceserif", "heading_font": "newsreader",
        "heading_weight": 600, "background": {"name": "Falling leaves", "shader": SHADER}}


# The planner's connection, as the UI server's state answers it.
class _State:
    def __init__(self, tmp, selected):
        self.host_runs_root = str(tmp / "host-runs")
        self._selected = selected

    def planner_options(self):
        return {"selected": self._selected}


# A stand-in provider whose every answer is `answers` in turn, the proxy's upstreams pointed at it
# and the Anthropic key saved as a person saves one.
@pytest.fixture
def world(tmp_path, monkeypatch):
    from harness.runtime import credentials, provider_keys
    from harness.runtime import proxy as proxy_mod
    from tests.support import provider_standin

    srv = provider_standin.start()
    for k, v in srv.upstream().items():
        monkeypatch.setitem(proxy_mod.UPSTREAM, k, v)
    provider_keys.save("anthropic", provider_standin.GOOD["anthropic"])
    # As the UI server does at its start: the saved keys into the proxy's store (a copy here).
    monkeypatch.setattr(credentials, "_SECRETS", dict(credentials._SECRETS))
    credentials.apply_saved_provider_keys()
    answers: list[str] = []
    srv.script = lambda provider, body, n: {"text": answers[min(n, len(answers) - 1)]}
    try:
        yield SimpleNamespace(srv=srv, answers=answers,
                              state=_State(tmp_path, {"route": "anthropic", "model": "claude-sonnet-5"}))
    finally:
        srv.shutdown()


def test_a_description_becomes_a_theme_and_its_background_through_the_proxy(world):
    world.answers.append("Here it is:\n```json\n" + json.dumps(GOOD) + "\n```")
    status, got = theme_maker.make(world.state, "  cozy   autumn library ")
    assert status == 200, got
    assert got["model"] == MODEL and got["fixed"] == []
    t = got["theme"]
    assert t["name"] == "Autumn library" and t["colors"]["light"]["accent"] == "#8A3B12"
    assert t["style"] == {"material": "solid", "corners": "rounded", "borders": "subtle", "shadows": "soft"}
    assert t["text"] == {"bodyFont": "sourceserif", "displayFont": "newsreader", "displayWeight": 600,
                         "density": "comfortable"}
    # The shader comes back as text, for the page to compile on the graphics card.
    assert t["background"] == {"effect": "shader", "name": "Falling leaves", "source": SHADER}
    # One request, to the provider through the proxy (the stand-in answers only the saved key,
    # which only the proxy holds), with Haskap's rules as the system message, the description as
    # the request, and room for a shader in the answer.
    posts = world.srv.posts
    assert len(posts) == 1 and posts[0]["path"] == "/v1/messages", posts
    body = posts[0]["body"]
    assert body["model"] == "claude-sonnet-5" and body["system"] == theme_maker.instructions()
    assert body["messages"][0]["content"][0]["text"] == "Make a theme for: cozy autumn library"
    assert body["max_tokens"] == theme_maker.ANSWER_TOKENS


# A ready-made background may be named instead; an unnamed shader takes the theme's name.
def test_a_ready_made_background_or_an_unnamed_shader(world):
    world.answers.append(json.dumps({**GOOD, "background": "fog"}))
    status, got = theme_maker.make(world.state, "misty morning")
    assert status == 200 and got["theme"]["background"] == {"effect": "fog"}, got
    world.answers.append(json.dumps({**GOOD, "background": {"shader": SHADER}}))
    status, got = theme_maker.make(world.state, "misty morning")
    assert status == 200 and got["theme"]["background"]["name"] == "Autumn library", got


# A theme's graph colours (GRAPH_COLORS): kept when they read and are told apart, made to read when they do not, left out and
# said when they are too alike (the page then picks them), and all or none of them.
def test_a_theme_has_its_own_graph_colours(world):
    mine = {"light": ["#1265C9", "#056549", "#8E6013", "#A2180E", "#12718C", "#7C4DC0", "#A2266D", "#5E6168"],
            "dark": ["#73ACFD", "#4BD57E", "#E79A0E", "#FD7267", "#1BC9E9", "#B488FF", "#FA76B1", "#A9AFB8"]}
    good = json.loads(json.dumps(GOOD))
    for scheme, colours in mine.items():
        good[scheme].update(zip(theme_maker.GRAPH_COLORS, colours, strict=True))
    world.answers.append(json.dumps(good))
    status, got = theme_maker.make(world.state, "autumn")
    assert status == 200 and got["fixed"] == [], got
    for scheme, colours in mine.items():
        assert [got["theme"]["colors"][scheme][k] for k in theme_maker.GRAPH_COLORS] == colours
    # One too faint is made to read; a set too alike is left out and said, the other scheme's stays.
    good["light"]["waiting"] = "#C99A2E"
    good["dark"].update(done="#73ACFD")
    world.answers.append(json.dumps(good))
    status, got = theme_maker.make(world.state, "autumn")
    light, dark = got["theme"]["colors"]["light"], got["theme"]["colors"]["dark"]
    assert status == 200 and min(theme_maker.contrast(light["waiting"], light[g]) for g in ("background", "panel")) >= 4.5, got
    assert set(dark) == set(theme_maker.COLORS)
    assert "Dark graph colours were too alike: Haskap picked them" in got["fixed"], got["fixed"]
    # Only an ordinary step too like another: the rest is kept, and it gets the theme's quiet colour.
    good = json.loads(json.dumps(GOOD))
    for scheme, colours in mine.items():
        good[scheme].update(zip(theme_maker.GRAPH_COLORS, colours, strict=True))
    good["light"]["step"] = good["light"]["split"]
    world.answers.append(json.dumps(good))
    status, got = theme_maker.make(world.state, "autumn")
    light = got["theme"]["colors"]["light"]
    assert status == 200 and [light[k] for k in theme_maker.GRAPH_COLORS[:7]] == mine["light"][:7] and light["step"] != light["split"], got
    assert got["fixed"] == [f"Light ordinary step {light['split']} → {light['step']}"]
    # Some of them only is not a palette.
    del good["light"]["loop"]
    world.answers.append(json.dumps(good))
    status, got = theme_maker.make(world.state, "autumn")
    assert status != 200, got


# Red and green alike in lightness are one colour to a red-green colour blind person.
def test_told_apart_is_for_everyone():
    lines = ["#12718C", "#7C4DC0", "#A2266D"]
    assert theme_maker.told_apart(["#1265C9", "#056549", "#8E6013", "#A2180E", *lines])
    assert not theme_maker.told_apart(["#1265C9", "#4E7A2E", "#8A6A20", "#8E6A2C", *lines])
    assert not theme_maker.told_apart(["#1265C9", "#056549", "#8E6013", "#A2180E", "#12718C", "#12718C", "#A2266D"])


def test_hard_to_read_colours_are_fixed_and_said(world):
    low = json.loads(json.dumps(GOOD))
    low["light"]["ink"] = "#C8C0B8"        # pale text on a pale page
    low["dark"]["accent"] = "#3A2A20"      # dark accent on a dark page
    world.answers.append(json.dumps(low))
    status, got = theme_maker.make(world.state, "faded")
    assert status == 200, got
    light, dark = got["theme"]["colors"]["light"], got["theme"]["colors"]["dark"]
    assert theme_maker.contrast(light["ink"], light["background"]) >= 4.5
    assert theme_maker.contrast(light["ink"], light["panel"]) >= 4.5
    assert theme_maker.contrast(dark["accent"], dark["background"]) >= 4.5
    assert theme_maker.contrast(theme_maker.on_accent(dark["accent"]), dark["accent"]) >= 4.5
    assert any(f.startswith("Light text #C8C0B8 → ") for f in got["fixed"]), got["fixed"]
    assert any(f.startswith("Dark accent #3A2A20 → ") for f in got["fixed"]), got["fixed"]


@pytest.mark.parametrize("change,why", [
    (lambda d: "not json at all", "not JSON"),
    (lambda d: {**d, "light": {**d["light"], "ink": "red"}}, "light ink was not a #RRGGBB colour"),
    (lambda d: {**d, "corners": "blob"}, "corners 'blob' is not one of"),
    (lambda d: {**d, "body_font": "Comic Sans"}, "is not a bundled font"),
    (lambda d: {**d, "background": "image"}, "background 'image' is not one of"),
    # The backgrounds no longer offered are refused like any other name.
    (lambda d: {**d, "background": "bokeh"}, "background 'bokeh' is not one of"),
    (lambda d: {**d, "background": "custom"}, "background 'custom' is not one of"),
    (lambda d: {**d, "background": "grid"}, "background 'grid' is not one of"),
    (lambda d: {**d, "background": "rain"}, "background 'rain' is not one of"),
    (lambda d: {**d, "background": ["aurora"]}, "background ['aurora'] is not one of"),
    # An animation made of layers is no longer a background.
    (lambda d: {**d, "background": {"name": "Embers", "layers": [{"kind": "blobs", "colors": ["#FF8800"]}]}},
     "background added keys Haskap does not use: layers"),
    (lambda d: {**d, "background_colors": ["#000000", "#111111", "#222222"]}, "added keys Haskap does not use: background_colors"),
    (lambda d: {**d, "script": "alert(1)"}, "added keys Haskap does not use: script"),
    (lambda d: {k: v for k, v in d.items() if k != "dark"}, "left out dark"),
    (lambda d: {**d, "light": d["dark"]}, "light colours had a dark background"),
    (lambda d: {**d, "heading_weight": "bold"}, "heading weight"),
])
def test_anything_outside_the_lists_is_refused(world, change, why):
    bad = change(json.loads(json.dumps(GOOD)))
    world.answers.append(bad if isinstance(bad, str) else json.dumps(bad))
    status, got = theme_maker.make(world.state, "anything")
    assert status == 422 and why in got["error"] and got["model"] == MODEL, got


MAIN = "void main(){ gl_FragColor = vec4(u_accent, 1.0); }"


# The shader is checked as text: plain characters, a main function, no directive, texture or
# mouse, nothing Haskap already gives it, within its size; its name a short text.
@pytest.mark.parametrize("background,why", [
    ({"name": "x"}, "background left out shader"),
    ({"name": "x", "shader": MAIN, "css": "body{}"}, "background added keys Haskap does not use: css"),
    ({"name": "x" * 41, "shader": MAIN}, "background name was not a short text"),
    ({"name": 7, "shader": MAIN}, "background name was not a short text"),
    ({"name": "x", "shader": 12}, "background shader was not text"),
    ({"name": "x", "shader": "   "}, "background shader was not text"),
    ({"name": "x", "shader": "float f(){ return 1.0; }"}, "background shader had no main function"),
    ({"name": "x", "shader": "// void main(){}\nfloat f(){ return 1.0; }"}, "background shader had no main function"),
    ({"name": "x", "shader": "#extension GL_OES_standard_derivatives : enable\n" + MAIN}, "#version, #extension or #include"),
    ({"name": "x", "shader": "#version 300 es\n" + MAIN}, "#version, #extension or #include"),
    ({"name": "x", "shader": "uniform sampler2D u_pic;\n" + MAIN}, "read a texture"),
    ({"name": "x", "shader": "void main(){ gl_FragColor = texture2D(u_pic, vec2(0.0)); }"}, "read a texture"),
    ({"name": "x", "shader": "uniform vec2 u_mouse;\n" + MAIN}, "reacted to the mouse"),
    ({"name": "x", "shader": "void main(){ gl_FragColor = vec4(iMouse.x); }"}, "reacted to the mouse"),
    ({"name": "x", "shader": "float snoise(vec3 p){ return 0.0; }\n" + MAIN}, "defined snoise"),
    ({"name": "x", "shader": MAIN + "\u0007"}, "control characters"),
])
def test_a_shader_that_is_not_plain_text_is_refused(world, background, why):
    world.answers.append(json.dumps({**GOOD, "background": background}))
    status, got = theme_maker.make(world.state, "anything")
    assert status == 422 and why in got["error"] and got["model"] == MODEL, got


# Asked only for a background, the theme route accepts a background alone (the shape a fix
# answers with): no theme, so the person's theme colours stay as they are. The model is told
# when to answer that way, with the theme rules; a follow-up sends the current shader.
def test_the_theme_route_accepts_a_background_alone(world):
    world.answers.append(json.dumps({"name": "Ink in water", "shader": SHADER}))
    status, got = theme_maker.make(world.state, "just a new background, keep my colours: ink in water")
    assert status == 200 and got["background"] == {"name": "Ink in water", "source": SHADER}, got
    assert "theme" not in got and "fixed" not in got and got["model"] == MODEL, got
    body = world.srv.posts[-1]["body"]
    assert body["system"] == theme_maker.instructions()
    assert body["messages"][0]["content"][0]["text"] == "Make a theme for: just a new background, keep my colours: ink in water"
    assert "A background alone" in body["system"] and '"just a new background"' in body["system"]
    # Through the POST route as the page sends it (there is no "only" any more: the model decides).
    world.answers.append(json.dumps({"shader": SHADER, "name": "Ink, slower"}))

    class Handler:
        state = world.state
        sent = None

        def _json(self, status, body):
            self.sent = (status, body)

    h = Handler()
    theme_maker.post(h, "/api/appearance/describe", {"description": "only change the animation: slower", "shader": SHADER})
    status, got = h.sent
    assert status == 200 and got["background"]["name"] == "Ink, slower" and "theme" not in got, got
    text = world.srv.posts[-1]["body"]["messages"][0]["content"][0]["text"]
    assert text.startswith("Make a theme for: only change the animation: slower") and "current shader" in text and SHADER in text, text
    # A theme's follow-up sends its background's code too.
    world.answers.append(json.dumps(GOOD))
    status, got = theme_maker.make(world.state, "cozy. Then: warmer glow", shader=SHADER)
    assert status == 200 and got["theme"]["name"] == "Autumn library", got
    text = world.srv.posts[-1]["body"]["messages"][0]["content"][0]["text"]
    assert text.startswith("Make a theme for: cozy. Then: warmer glow") and SHADER in text, text
    # A background alone is checked as one: a shader without main is refused as a background.
    world.answers.append(json.dumps({"name": "Ink", "shader": "float f(){return 1.0;}"}))
    status, got = theme_maker.make(world.state, "just a new background")
    assert status == 422 and "not a background Haskap can use" in got["error"] and "background shader had no main function" in got["error"], got
    # A shader beside a theme's keys is neither: refused as a theme.
    world.answers.append(json.dumps({"name": "Ink", "shader": SHADER, "light": GOOD["light"]}))
    status, got = theme_maker.make(world.state, "anything")
    assert status == 422 and "not a theme Haskap can use" in got["error"], got
    assert theme_maker.is_background({"shader": "x"}) and not theme_maker.is_background({"name": "x"})
    assert not theme_maker.is_background(GOOD)


# The fix route: the page sends the shader and the graphics card's error; the model answers with
# the fixed one, checked the same way.
def test_the_fix_route_sends_the_error_and_takes_the_fixed_shader(world):
    broken = SHADER.replace("vec3 col", "vec3 colr", 1)
    world.answers.append(json.dumps({"name": "Falling leaves", "shader": SHADER}))

    class Handler:
        state = world.state
        sent = None

        def _json(self, status, body):
            self.sent = (status, body)

    h = Handler()
    assert theme_maker.post(h, "/api/appearance/describe/fix", {
        "description": "cozy autumn library", "shader": broken,
        "error": "Line 10: “col” is used but never declared."}) is True
    status, got = h.sent
    assert status == 200 and got["background"] == {"name": "Falling leaves", "source": SHADER}, got
    body = world.srv.posts[-1]["body"]
    assert body["system"] == theme_maker.background_instructions()
    text = body["messages"][0]["content"][0]["text"]
    assert "cozy autumn library" in text and "Line 10: “col” is used but never declared." in text and broken in text, text
    # Without the shader or the error there is nothing to fix; a fix that is still not a shader is refused.
    theme_maker.post(h, "/api/appearance/describe/fix", {"description": "x", "shader": "", "error": "e"})
    assert h.sent[0] == 400
    theme_maker.post(h, "/api/appearance/describe/fix", {"description": "x", "shader": broken})
    assert h.sent[0] == 400
    world.answers.append(json.dumps({"name": "Leaves", "shader": "uniform vec2 u_mouse;\n" + MAIN}))
    status, got = theme_maker.fix(world.state, "x", broken, "an error")
    assert status == 422 and "reacted to the mouse" in got["error"], got
    # Other paths are not this module's; a body that is not an object is refused.
    assert theme_maker.post(h, "/api/appearance/other", {}) is False
    theme_maker.post(h, "/api/appearance/describe", ["x"])
    assert h.sent[0] == 400


# Nothing is refused for its length: a shader of 100,000 characters is a background, in a theme,
# as a background alone and in a fix, and a follow-up sends the whole current shader.
def test_a_long_shader_is_never_refused(world):
    long = SHADER + "\n// " + "x" * 100_000
    world.answers.append(json.dumps({**GOOD, "background": {"name": "Leaves", "shader": long}}))
    status, got = theme_maker.make(world.state, "anything")
    assert status == 200 and got["theme"]["background"]["source"] == long.strip(), (status, got)
    world.answers.append(json.dumps({"name": "Leaves", "shader": long}))
    status, got = theme_maker.make(world.state, "slower", shader=long)
    assert status == 200 and got["background"]["source"] == long.strip(), (status, got)
    assert long.strip() in world.srv.posts[-1]["body"]["messages"][0]["content"][0]["text"]
    status, got = theme_maker.fix(world.state, "x", long, "Line 3: an error")
    assert status == 200, got
    assert theme_maker.MAX_REQUEST >= 1_000_000 and not hasattr(theme_maker, "MAX_SHADER")


# The optimize pass: the page sends a working shader that is too heavy (with its frame time) or
# too long; the model is asked to rewrite it lighter and shorter with the same look, and answers
# in the same object, checked the same way. A reason it does not know is no reason.
def test_the_fix_route_makes_a_heavy_or_long_shader_lighter(world):
    lighter = SHADER.replace("i < 40.0", "i < 20.0")
    world.answers.append(json.dumps({"name": "Falling leaves", "shader": lighter}))

    class Handler:
        state = world.state
        sent = None

        def _json(self, status, body):
            self.sent = (status, body)

    h = Handler()
    theme_maker.post(h, "/api/appearance/describe/fix", {"description": "cozy autumn library", "shader": SHADER, "reason": "heavy", "ms": 23.4})
    status, got = h.sent
    assert status == 200 and got["background"] == {"name": "Falling leaves", "source": lighter}, got
    body = world.srv.posts[-1]["body"]
    assert body["system"] == theme_maker.background_instructions()
    text = body["messages"][0]["content"][0]["text"]
    assert text.startswith(f"This background shader, written for: cozy autumn library, works but is too heavy ({len(SHADER)} characters, 23.4 ms per frame). "
                           "Rewrite it lighter and shorter, keeping the same look"), text
    assert SHADER in text and "Answer with the whole shader, in the same JSON object." in text
    theme_maker.post(h, "/api/appearance/describe/fix", {"description": "x", "shader": SHADER, "reason": "long"})
    text = world.srv.posts[-1]["body"]["messages"][0]["content"][0]["text"]
    assert f"works but is too long ({len(SHADER)} characters)." in text, text
    # A frame time that is not a sensible number is left out; an unknown reason with no error is nothing to do.
    theme_maker.post(h, "/api/appearance/describe/fix", {"description": "x", "shader": SHADER, "reason": "heavy", "ms": "slow"})
    assert f"too heavy ({len(SHADER)} characters)." in world.srv.posts[-1]["body"]["messages"][0]["content"][0]["text"]
    n = len(world.srv.posts)
    theme_maker.post(h, "/api/appearance/describe/fix", {"description": "x", "shader": SHADER, "reason": "prettier"})
    assert h.sent[0] == 400 and len(world.srv.posts) == n


# The instructions give the model what a shader is given, its rules and a reference set of
# building blocks, all Haskap's own writing.
def test_the_instructions_describe_the_shader_and_its_building_blocks():
    for text in (theme_maker.instructions(), theme_maker.background_instructions()):
        for word in ("snoise(vec3 p)", "u_res", "u_time", "u_accent", "// @color u_name", "// @range u_name",
                     "Layered noise", "Flowing noise", "Warping", "Soft gradients", "palette", "Light rays",
                     "no textures", "mouse", "constant bounds"):
            assert word in text, word
        for borrowed in ("shadertoy", "iquilezles", "book of shaders", "thebookofshaders"):
            assert borrowed not in text.lower(), borrowed
    text = theme_maker.instructions()
    assert "fog" in text and "northern" in text and "bokeh" not in text and "layers" not in text


def test_no_model_connected_is_said_with_models(tmp_path):
    status, got = theme_maker.make(_State(tmp_path, None), "anything")
    assert status == 409 and got["models"] is True and "Settings, Models" in got["error"]
    assert theme_maker.make(_State(tmp_path, None), "   ")[0] == 400
    assert theme_maker.fix(_State(tmp_path, None), "x", MAIN, "an error")[0] == 409


# The ready-made backgrounds a theme may name are the page's own (page/ambient_background.js
# READY), and so are the uniforms it gives a shader; each ready-made shader passes the same
# check a model's does; the fonts are the bundled catalogue's.
def test_the_lists_match_the_page():
    studio = (Path(theme_maker.__file__).parent / "page" / "appearance_studio.js").read_text(encoding="utf-8")
    assert re.findall(r"'(\w+)'", re.search(r"GRAPH_COLORS = \[([^\]]*)\]", studio).group(1)) == list(theme_maker.GRAPH_COLORS)
    page = (Path(theme_maker.__file__).parent / "page" / "ambient_background.js").read_text(encoding="utf-8")
    ready = re.findall(r"^    (\w+): \{name: '", page, re.MULTILINE)
    assert ["off", *ready] == list(theme_maker.EFFECTS)
    provided = json.loads(re.search(r"const PROVIDED = (\[[^\]]*\])", page).group(1).replace("'", '"'))
    assert tuple(provided) == theme_maker.PROVIDED
    for source in re.findall(r"source: `(.*?)`\}", page, re.DOTALL):
        assert theme_maker.shader_text(source) == source.strip("\n\r ")
    assert len(re.findall(r"source: `", page)) == 6
    assert {"geist", "serif", "inter", "newsreader", "jetbrainsmono"} <= set(theme_maker.font_ids())
