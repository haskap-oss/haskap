# tests/entries/test_homelab_diagram_theme.py
# Purpose: Checks that Homelab Diagram's exported drawing takes the colours of the person's Haskap
#   theme (adapters/homelab_diagram_adapter/shim/theme.py): the theme's own colours for the page,
#   its cards and its words, each network's hue kept and readable on a light and on a dark page in
#   every built-in look, logos that would be lost swapped, nothing but colours changed, and a
#   drawing whose colours the person chose left as it is; and that a pack's MCP server is given
#   the theme.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import colorsys
import importlib.util
import json
import re
from pathlib import Path

import pytest

from harness.entries import install, packs, registry
from harness.record import theme as record

REPO_ROOT = Path(__file__).resolve().parents[2]
SHIM = REPO_ROOT / "adapters" / "homelab_diagram_adapter" / "shim" / "theme.py"
_spec = importlib.util.spec_from_file_location("homelab_theme", SHIM)
theme = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(theme)

DARK = {"mode": "dark", "background": "#101014", "panel": "#1a1a20", "ink": "#f0f0f0",
        "dim": "#a0a0a8", "border": "#33333c", "accent": "#ffb000"}
# The hues the project gives its networks (its NETWORK_COLORS and VLAN colours).
NETWORKS = ("#58a6ff", "#f0883e", "#bc8cff", "#3fb950", "#e3b341", "#39c5cf", "#f85149",
            "#f778ba", "#a5d6ff", "#c08a5c", "#f2cc60", "#a8b8ff")
WHITE, BLACK = "data:image/svg+xml;base64,V0hJVEU=", "data:image/svg+xml;base64,QkxBQ0s="
# A drawing as the editor exports one: its background, a card, a cable, words and two logos.
DRAWING = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 50"><defs></defs>'
           '<rect width="100%" height="100%" fill="#0b0f15"/>'
           '<rect x="5" y="5" width="40" height="20" fill="#111821" stroke="#58a6ff"/>'
           '<path d="M 45 15 H 80" fill="none" stroke="#3FB95080"/>'
           '<text x="8" y="12" fill="#e6edf3">#0b0f15 nas</text>'
           f'<image x="1" href="{WHITE}"/><image x="2" href="{BLACK}"/></svg>')
SHADES = {WHITE: "light", BLACK: "dark"}


# Returns: The contrast of two #rrggbb colours (WCAG).
def _contrast(a: str, b: str) -> float:
    def lum(h: str) -> float:
        c = [x / 255 for x in bytes.fromhex(h[1:])]
        c = [x / 12.92 if x <= 0.04045 else ((x + 0.055) / 1.055) ** 2.4 for x in c]
        return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]

    hi, lo = sorted((lum(a), lum(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


# Returns: Haskap's built-in looks, as {(name, mode): theme}, read from the page's module.
def _looks() -> dict:
    src = (REPO_ROOT / "harness/ui/page/appearance_studio.js").read_text(encoding="utf-8")
    out = {}
    for m in re.finditer(r"\{id:'(\w+)'.*?colors:pal\(\[(.*?)\],\[(.*?)\]\)", src):
        for mode, colours in (("light", m[2]), ("dark", m[3])):
            back, ink, accent, panel, dim, border = re.findall(r"#[0-9A-Fa-f]{6}", colours)
            out[m[1], mode] = {"mode": mode, "background": back, "panel": panel, "ink": ink,
                               "dim": dim, "border": border, "accent": accent}
    return out


@pytest.mark.parametrize("used", [theme.DEFAULT, DARK], ids=["light", "dark"])
def test_a_drawing_takes_the_theme_and_changes_nothing_else(used):
    got = theme.apply(DRAWING, used, SHADES)
    assert f'data-haskap-theme="{used["mode"]}"' in got
    plain = {k: used[k].lower() for k in theme.PARTS}
    assert f'height="100%" fill="{plain["background"]}"' in got.lower()
    assert f'fill="{plain["panel"]}"' in got.lower() and f'fill="{plain["ink"]}"' in got.lower()
    # A word that reads like a colour is not one, and the half-clear cable stays half clear.
    assert ">#0b0f15 nas</text>" in got and re.search(r'stroke="#[0-9a-f]{6}80"', got)
    # The logo that would be lost on this page is swapped, and only that one.
    lost = WHITE if used["mode"] == "light" else BLACK
    swapped = re.findall(r'href="([^"]+)" data-logo="\w+" filter="url\(#haskap-swap\)"', got)
    assert swapped == [lost]
    # Without what was added, and with every colour blanked, it is the same drawing.
    added = (r'<style>.*?</style>|<filter.*?</filter>| filter="[^"]*"'
             r'| data-(?:haskap-theme|logo|fill|stroke)="[^"]*"')

    def blank(svg: str) -> str:
        return re.sub(r'(fill|stroke)="#[0-9a-fA-F]+"', r"\1", svg)

    assert blank(re.sub(added, "", got)) == blank(DRAWING)


def test_every_network_is_readable_in_its_own_hue_in_every_look():
    looks = _looks()
    assert len(looks) >= 18
    for name, used in looks.items():
        card = theme._colour("#111821", used)[0]
        for c in NETWORKS:
            got = theme._colour(c, used)[0]
            assert _contrast(got, card) >= 3, (name, c, got)
            was, now = (colorsys.rgb_to_hls(*(x / 255 for x in bytes.fromhex(x[1:])))[0]
                        for x in (c, got))
            assert min(abs(was - now), 1 - abs(was - now)) < 0.02, (name, c, got)
        assert _contrast(theme._colour("#e6edf3", used)[0], card) >= 4.5, name


def test_colours_the_person_chose_in_the_editor_stay():
    own = DRAWING.replace('height="100%" fill="#0b0f15"', 'height="100%" fill="#ffffff"')
    assert theme.apply(own, DARK, SHADES) == own


def test_what_it_is_told_is_a_theme_or_the_default():
    assert theme.read(json.dumps(DARK)) == DARK
    bad = {**DARK, "ink": '#fff"><script>'}
    for text in ("", "{}", "[]", "null", "5", json.dumps(bad), json.dumps({**DARK, "mode": "x"})):
        assert theme.read(text) == theme.DEFAULT, text


def test_the_packs_server_is_given_the_theme_in_use(tmp_path, monkeypatch):
    e = registry.get("homelab-diagram")
    for server in e.manifest.pack.mcp.values():
        for command in (server.command, *server.platform_commands.values()):
            (tmp_path / command).parent.mkdir(parents=True, exist_ok=True)
            (tmp_path / command).touch()
    monkeypatch.setattr(install, "installed", lambda entry: tmp_path)

    def told() -> dict:
        [server] = packs.mcp_servers(e).values()
        return json.loads(server["env"]["HASKAP_THEME"])

    assert told() == {}
    record.keep(DARK)
    assert told() == DARK
