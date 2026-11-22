# tests/ui/test_theme_maker.py
# Purpose: Checks "Describe a theme" (harness.ui.theme_maker) on the provider stand-in
#   (tests/support/provider_standin.py), never a live model: the request goes through Haskap's
#   model proxy (an egress proxy of its own, a grant for the one request) on the planner's
#   connection, with Haskap's rules as the system message and the description as the request;
#   a good answer becomes a theme record; a hard-to-read colour is fixed and said; an answer
#   that is not JSON, or names a colour, font or choice outside the lists, is refused; with no
#   model connected Haskap says so and points to Models.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from harness.ui import theme_maker

MODEL = "anthropic/claude-sonnet-5"
GOOD = {"name": "Autumn library",
        "light": {"background": "#F6F0E6", "ink": "#2A2119", "accent": "#8A3B12", "panel": "#FBF7F0",
                  "dim": "#5E5246", "border": "#DCCFBE"},
        "dark": {"background": "#1E1813", "ink": "#F1E8DC", "accent": "#E59A5C", "panel": "#2A221B",
                 "dim": "#C2B4A3", "border": "#4A3D31"},
        "material": "solid", "corners": "rounded", "borders": "subtle", "shadows": "soft",
        "density": "comfortable", "body_font": "sourceserif", "heading_font": "newsreader",
        "heading_weight": 600, "background": "bokeh", "background_colors": ["#C07A3A", "#8A5A2B", "#E0B070"]}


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


def test_a_description_becomes_a_theme_through_the_proxy(world):
    world.answers.append("Here it is:\n```json\n" + json.dumps(GOOD) + "\n```")
    status, got = theme_maker.make(world.state, "  cozy   autumn library ")
    assert status == 200, got
    assert got["model"] == MODEL and got["fixed"] == []
    t = got["theme"]
    assert t["name"] == "Autumn library" and t["colors"]["light"]["accent"] == "#8A3B12"
    assert t["style"] == {"material": "solid", "corners": "rounded", "borders": "subtle", "shadows": "soft"}
    assert t["text"] == {"bodyFont": "sourceserif", "displayFont": "newsreader", "displayWeight": 600,
                         "density": "comfortable"}
    assert t["background"] == {"effect": "bokeh", "colors": ["#C07A3A", "#8A5A2B", "#E0B070"]}
    # One request, to the provider through the proxy (the stand-in answers only the saved key,
    # which only the proxy holds),
    # with Haskap's rules as the system message and the description as the request.
    posts = world.srv.posts
    assert len(posts) == 1 and posts[0]["path"] == "/v1/messages", posts
    body = posts[0]["body"]
    assert body["model"] == "claude-sonnet-5" and body["system"] == theme_maker.instructions()
    assert body["messages"][0]["content"][0]["text"] == "Make a theme for: cozy autumn library"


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
    # The animations no longer offered are refused like any other name.
    (lambda d: {**d, "background": "grid"}, "background 'grid' is not one of"),
    (lambda d: {**d, "background": "fireflies"}, "background 'fireflies' is not one of"),
    (lambda d: {**d, "background": "mesh"}, "background 'mesh' is not one of"),
    (lambda d: {**d, "background": "constellation"}, "background 'constellation' is not one of"),
    (lambda d: {**d, "background": "rain"}, "background 'rain' is not one of"),
    (lambda d: {**d, "background": "contours"}, "background 'contours' is not one of"),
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


def test_no_model_connected_is_said_with_models(tmp_path):
    status, got = theme_maker.make(_State(tmp_path, None), "anything")
    assert status == 409 and got["models"] is True and "Settings, Models" in got["error"]
    assert theme_maker.make(_State(tmp_path, None), "   ")[0] == 400


# The backgrounds a described theme may ask for are the page's own (page/ambient_background.js),
# without a picture; the fonts are the bundled catalogue's.
def test_the_lists_match_the_page():
    import re
    from pathlib import Path

    page = (Path(theme_maker.__file__).parent / "page" / "ambient_background.js").read_text()
    effects = json.loads(re.search(r"const EFFECTS=(\[[^\]]*\])", page).group(1).replace("'", '"'))
    assert [e for e in effects if e != "image"] == list(theme_maker.EFFECTS)
    assert {"geist", "serif", "inter", "newsreader", "jetbrainsmono"} <= set(theme_maker.font_ids())
