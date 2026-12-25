# adapters/homelab_diagram_adapter/shim/theme.py
# Purpose: Homelab Diagram's exported drawing in the colours of the person's Haskap theme. The
#   project draws in one dark theme (its Themes/dark.json, and a few colours written in its
#   renderer); this rewrites the colours of the SVG its own editor exported, and nothing else:
#   not a line, a word or a logo. Each colour is given twice: as the plain colour of the theme
#   at the time, which any program shows, and as a rule on the theme's six colours, so that
#   Haskap's page shows the same file in the theme the person uses then (page/results.js
#   themedSvg): it sets the drawing's data-haskap-theme (light or dark) and its six
#   --haskap-<part> colours, and the rules here do the rest.
# Used by: shim/serve.py (export_image); tests/entries/test_homelab_diagram_theme.py.

from __future__ import annotations

import colorsys
import json
import re

# The project's own background: a drawing without it has colours the person chose in the
# editor (its Theme colours), which are theirs and stay.
BACKGROUND = "#0b0f15"
# Haskap's own look (harness/ui/index.html :root), for a run that was told no theme.
DEFAULT = {"mode": "light", "background": "#F3F4F3", "panel": "#FBFCFB", "ink": "#222A29",
           "dim": "#58615F", "border": "#D6DCD9", "accent": "#354B43"}
PARTS = ("background", "panel", "ink", "dim", "border", "accent")
# How light a network's own colour may be (HSL, percent): as it is on a dark page, darker on a
# light one, where the project's light colours could not be read. Its hue stays.
BRIGHT = {"dark": 100, "light": 32}
# What a logo drawn all in white (or all in black) goes through on a light (a dark) page: light
# and dark swapped, its hues kept.
SWAP = "invert(1) hue-rotate(180deg)"
SWAPPED = ('<filter id="haskap-swap" color-interpolation-filters="sRGB"><feColorMatrix values="'
           ".574 -1.43 -.144 0 1 -.426 -.43 -.144 0 1 -.426 -1.43 .856 0 1 0 0 0 1 0"
           '"/></filter>')
# Each of the project's greys and blues, by what it is for: (part, how much of it in percent,
# the part it is mixed with). Its other colours (networks, power, flows, hardware) keep their hue.
ROLES = {
    "#0b0f15": ("background", 100, "ink"),    # background, a jack's hole
    "#151c26": ("border", 55, "background"),  # the dot grid
    "#111821": ("panel", 100, "ink"),         # a card
    "#161f2b": ("panel", 95, "ink"),
    "#19222e": ("panel", 92, "ink"),          # a chip in a card
    "#0f151e": ("panel", 97, "ink"),          # a server's card
    "#141b25": ("panel", 97, "ink"),          # a switch's card
    "#151d29": ("panel", 95, "ink"),          # a piece of hardware
    "#1a2433": ("panel", 94, "ink"),          # the internet's cloud
    "#1b222c": ("panel", 90, "ink"),          # a free jack
    "#1d2734": ("panel", 90, "ink"),          # a disk
    "#2a3443": ("panel", 82, "ink"),          # a trunk's jack
    "#253042": ("border", 100, "ink"),
    "#2e3a4c": ("border", 100, "ink"),
    "#3a475a": ("dim", 80, "background"),     # a trunk's edge, a local name
    "#3a4a60": ("dim", 60, "background"),     # the cloud's edge
    "#5a6b82": ("dim", 85, "background"),
    "#5d6a7c": ("dim", 95, "background"),     # faint words
    "#6b7a90": ("dim", 100, "ink"),           # a cable of no network
    "#8d9aab": ("dim", 100, "ink"),
    "#c3cdd9": ("ink", 85, "background"),
    "#d5dde6": ("ink", 90, "background"),     # a trunk
    "#e6edf3": ("ink", 100, "background"),
    "#79c0ff": ("accent", 100, "ink"),        # an address
    "#ff5722": ("accent", 100, "ink"),
}
_HEX = re.compile(r"#[0-9a-fA-F]{6}")
_LOGO = re.compile(r'(?<=<image )[^>]*?\bhref="(data:[^"]+)"')
_COLOUR = re.compile(r'\b(fill|stroke)="(#[0-9a-fA-F]{6})([0-9a-fA-F]{2})?"')


# Returns: The theme in ``text`` (HASKAP_THEME: a JSON object of the six PARTS as #rrggbb and
#   "mode", light or dark), or DEFAULT when it is not one.
def read(text: str) -> dict:
    try:
        t = json.loads(text)
        if t["mode"] in BRIGHT and all(_HEX.fullmatch(t[p]) for p in PARTS):
            return {"mode": t["mode"], **{p: t[p] for p in PARTS}}
    except (ValueError, KeyError, TypeError):
        pass
    return dict(DEFAULT)


# Returns: ``percent`` of colour ``a`` with the rest of ``b``, as CSS color-mix(in srgb) has it.
def mix(a: str, b: str, percent: float) -> str:
    x, y = (bytes.fromhex(c[1:]) for c in (a, b))
    return "#" + "".join(f"{round(p * percent / 100 + q * (100 - percent) / 100):02x}"
                         for p, q in zip(x, y))


# Returns: What the project's colour ``c`` is in ``theme``: (the plain colour, its CSS rule).
def _colour(c: str, theme: dict) -> tuple[str, str]:
    var = "var(--haskap-{})".format
    if c in ROLES:
        part, percent, other = ROLES[c]
        rule = var(part) if percent == 100 else \
            f"color-mix(in srgb,{var(part)} {percent}%,{var(other)})"
        return mix(theme[part], theme[other], percent), rule
    h, light, sat = colorsys.rgb_to_hls(*(x / 255 for x in bytes.fromhex(c[1:])))
    rgb = colorsys.hls_to_rgb(h, min(light, BRIGHT[theme["mode"]] / 100), sat)
    return ("#" + "".join(f"{round(x * 255):02x}" for x in rgb),
            f"hsl(from {c} h s min(l,{var('bright')}))")


# Returns: The logos of ``svg``, each once, as the data: addresses it holds them by.
def logos(svg: str) -> list[str]:
    return list(dict.fromkeys(_LOGO.findall(svg)))


# Returns: ``svg``, a drawing the project's editor exported, in ``theme``; as it is when its
#   colours are not the project's own. ``shades`` says which of its logos are drawn all in
#   white or all in black ({data: address: "light" or "dark"}).
def apply(svg: str, theme: dict, shades: dict[str, str] | None = None) -> str:
    if f'height="100%" fill="{BACKGROUND}"' not in svg:
        return svg
    rules: dict[tuple[str, str], str] = {}

    def colour(m: re.Match) -> str:
        what, c, alpha = m[1], m[2].lower(), (m[3] or "").lower()
        plain, rule = _colour(c, theme)
        if alpha:
            rule = f"color-mix(in srgb,{rule} {int(alpha, 16) / 2.55:.4g}%,transparent)"
        rules[what, c[1:] + alpha] = rule
        return f'{what}="{plain}{alpha}" data-{what}="{c[1:]}{alpha}"'

    def logo(m: re.Match) -> str:
        shade = (shades or {}).get(m[1])
        if not shade:
            return m[0]
        lost = ' filter="url(#haskap-swap)"' if shade == theme["mode"] else ""
        return f'{m[0]} data-logo="{shade}"{lost}'

    body = _LOGO.sub(logo, _COLOUR.sub(colour, svg))
    # (A program that does not know these rules skips them and shows the plain colours.)
    css = (":root{" + ";".join(f"--haskap-{p}:{theme[p].lower()}" for p in PARTS) + "}"
           + "@supports (color:hsl(from red h s min(l,50))){"
           + "".join(f":root[data-haskap-theme={m}]{{--haskap-bright:{b}}}"
                     f"[data-logo={m}]{{filter:none}}"
                     f"[data-haskap-theme={m}] [data-logo={m}]{{filter:{SWAP}}}"
                     for m, b in BRIGHT.items())
           + "".join(f'[data-{w}="{c}"]{{{w}:{r}}}' for (w, c), r in sorted(rules.items())) + "}")
    return body.replace("<defs>", f"<defs><style>{css}</style>{SWAPPED}", 1).replace(
        "<svg ", f'<svg data-haskap-theme="{theme["mode"]}" ', 1)
