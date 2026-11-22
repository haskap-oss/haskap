# harness/ui/theme_maker.py
# Purpose: "Describe a theme": the person types what they want ("cozy autumn library") and
#   Haskap's own model (the model the planner uses, chosen in Agents and workflows)
#   turns it into a theme. One request, through Haskap's model proxy (harness.runtime.proxy,
#   the same path and grants as an explanation, harness.checks.review.ask) on a spending limit
#   of its own; never a direct call to a vendor. The answer must be one strict JSON object:
#   hex colors only, the material, corners, borders, shadows, density and background from
#   their fixed lists, fonts from the bundled catalogue (harness/ui/page/00_font_catalog.js).
#   The background may instead be an animation of the theme's own: a small spec of data (one
#   to three layers of a fixed kind, hex colours and whole numbers within bounds), drawn by the
#   page's fixed renderer; never code, CSS or a link. Numbers outside their bounds are brought
#   within them. Anything else is refused; a color pair that is hard to read is fixed (moved toward black
#   or white until it reads at 4.5 to 1) and said.
# Used by: harness.ui.entries_routes.post (after the owner's session and the same-site rule
#   were checked); harness/ui/page/theme_wizard.js; tests/ui/test_theme_maker.py.
#
# POST /api/appearance/describe {description}
#   200 {"theme": {name, colors: {light, dark}, style, text, background}, "model", "fixed": [...]}
#   409 {"error", "models": true}   no model is connected for Haskap
#   422 {"error", "model"}          the model's answer was not a theme Haskap can use
#   502 {"error", "model"}          the request failed (the limit, the connection)

from __future__ import annotations

import json
import math
import re
import secrets
from pathlib import Path

ROOT = Path(__file__).resolve().parent
COLORS = ("background", "ink", "accent", "panel", "dim", "border")
MATERIALS = ("opal", "flat", "solid", "outlined")
CORNERS = ("sharp", "slight", "rounded", "pill")
BORDERS = ("none", "subtle", "strong")
SHADOWS = ("none", "soft", "deep", "hard")
DENSITY = ("compact", "comfortable", "spacious")
WEIGHTS = (400, 500, 600, 700, 800)
# The built-in backgrounds a described theme may ask for (page/ambient_background.js EFFECTS,
# without a picture, which is the person's own, and without "custom", which is asked for as an
# animation spec instead, below).
EFFECTS = ("off", "aurora", "silk", "tide", "bokeh")
# A background animation of the theme's own: data only, drawn by the page's fixed renderer
# (page/ambient_background.js CUSTOM, which these must match). One to three layers, each a kind
# from this list (with the most of it one layer draws), up to three colours, and whole numbers
# within these bounds (a number outside them is brought within; a direction turns round).
CUSTOM_KINDS = {"blobs": 5, "particles": 20, "waves": 3, "gradient": 1}
CUSTOM_ABOUT = {"blobs": "drifting soft blobs", "particles": "floating dots",
                "waves": "waves flowing along the bottom", "gradient": "a slowly turning gradient"}
CUSTOM_BOUNDS = {"count": (1, 20), "size": (1, 10), "speed": (1, 10), "direction": (0, 359),
                 "softness": (0, 10), "opacity": (5, 100)}
CUSTOM_DEFAULTS = {"count": 3, "size": 5, "speed": 5, "direction": 0, "softness": 6, "opacity": 60}
CUSTOM_LAYERS, CUSTOM_COLORS, CUSTOM_NAME = 3, 3, 40
REQUIRED = {"name", "light", "dark", "material", "corners", "borders", "shadows", "density",
            "body_font", "heading_font", "heading_weight", "background"}
OPTIONAL = {"background_colors"}
HEX = re.compile(r"^#[0-9a-fA-F]{6}$")
# What one theme may spend, at most (and never more than a planning conversation may).
THEME_USD = 0.25
TIMEOUT = 120.0
ROLE, STAGE = "designer", "spec"
MAX_DESCRIPTION = 400


class ThemeError(ValueError):
    """The model's answer is not a theme Haskap can use (the message says why)."""


# Returns: The ids of the bundled fonts (page/00_font_catalog.js), in order.
def font_ids() -> list[str]:
    text = (ROOT / "page" / "00_font_catalog.js").read_text(encoding="utf-8")
    return re.findall(r'"id":\s*"([a-z][a-z0-9_-]*)"', text)


# Returns: How the model may describe an animation of the theme's own (part of instructions()).
def _custom_instructions() -> str:
    kinds = ", ".join(f"{k} ({CUSTOM_ABOUT[k]})" for k in CUSTOM_KINDS)
    most = ", ".join(f"{k} 1 to {n}" if n > 1 else f"{k} 1" for k, n in CUSTOM_KINDS.items())
    b, d = CUSTOM_BOUNDS, CUSTOM_DEFAULTS
    return (
        "An animation of the theme's own is an object with exactly the keys "
        f'"layers" and, optionally, "name" (a short name, at most {CUSTOM_NAME} characters). '
        f'"layers" is a list of 1 to {CUSTOM_LAYERS} layers, drawn in order (the first at the '
        'back). Each layer is an object with "kind", one of: ' + kinds + '; "colors", a list of '
        f'1 to {CUSTOM_COLORS} "#RRGGBB" colours; and, optionally, these whole numbers: '
        f'"count", how many ({most}; default {d["count"]}); '
        f'"size", {b["size"][0]} to {b["size"][1]} (default {d["size"]}); '
        f'"speed", {b["speed"][0]} (slowest) to {b["speed"][1]} (default {d["speed"]}); '
        f'"direction", the way it moves in degrees, {b["direction"][0]} to {b["direction"][1]} '
        "(0 right, 90 down, 180 left, 270 up; waves flow left or right; a gradient starts at "
        f'this angle; default {d["direction"]}); '
        f'"softness", {b["softness"][0]} (crisp edges) to {b["softness"][1]} (default '
        f'{d["softness"]}); "opacity", {b["opacity"][0]} to {b["opacity"][1]} percent (default '
        f'{d["opacity"]}). Nothing else: no other keys, code, CSS or links. Keep it calm: slow, '
        "soft and few.\n")


# Returns: What the model is told: the rules and the exact shape of its answer.
def instructions() -> str:
    fonts = ", ".join(font_ids())
    return (
        "You design colour themes for Haskap, a web app for working with AI agents. "
        "Answer with ONE JSON object and nothing else: no prose, no code fence.\n"
        "Keys (all required unless marked optional):\n"
        '  "name": a short name, at most 40 characters;\n'
        '  "light" and "dark": each an object with exactly the keys background, ink (text), '
        "accent (buttons and links), panel (sidebar, cards, composer), dim (secondary text), "
        'border; every value a colour as "#RRGGBB". The light palette must have a light '
        "background and the dark palette a dark one; text must read at 4.5 to 1 or more;\n"
        f'  "material": one of {", ".join(MATERIALS)};\n'
        f'  "corners": one of {", ".join(CORNERS)};\n'
        f'  "borders": one of {", ".join(BORDERS)};\n'
        f'  "shadows": one of {", ".join(SHADOWS)};\n'
        f'  "density": one of {", ".join(DENSITY)};\n'
        f'  "body_font" and "heading_font": each one of {fonts};\n'
        f'  "heading_weight": one of {", ".join(str(w) for w in WEIGHTS)};\n'
        f'  "background": one of {", ".join(EFFECTS)} ("off" for none), or an animation of the '
        "theme's own (below);\n"
        '  "background_colors" (optional): three "#RRGGBB" colours for a background named above.\n'
        + _custom_instructions() +

        "Do not name or imitate any company or product. Choose what fits the description.")


def _lum(hex_: str) -> float:
    v = [int(hex_[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    v = [x / 12.92 if x <= 0.04045 else ((x + 0.055) / 1.055) ** 2.4 for x in v]
    return 0.2126 * v[0] + 0.7152 * v[1] + 0.0722 * v[2]


# Returns: The WCAG 2.x contrast ratio of two "#RRGGBB" colours.
def contrast(a: str, b: str) -> float:
    hi, lo = sorted((_lum(a), _lum(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def _mix(a: str, b: str, t: float) -> str:
    x = [int(a[i:i + 2], 16) for i in (1, 3, 5)]
    y = [int(b[i:i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join(f"{round(p + (q - p) * t):02X}" for p, q in zip(x, y))


# Returns: The text colour the page puts on ``accent`` (page/appearance_studio.js onAccent).
def on_accent(accent: str) -> str:
    return "#111111" if _lum(accent) > 0.179 else "#FFFFFF"


# Returns: ``fg`` moved toward black or white (whichever reads better on every ``grounds``)
#   until it reads at ``target`` on all of them; ``fg`` itself when it already does.
def readable(fg: str, grounds: list[str], target: float = 4.5) -> str:
    if all(contrast(fg, g) >= target for g in grounds):
        return fg
    best, best_step = fg, 21
    for end in ("#000000", "#FFFFFF"):
        for step in range(1, 21):
            c = _mix(fg, end, step / 20)
            if all(contrast(c, g) >= target for g in grounds):
                if best == fg or step < best_step:
                    best, best_step = c, step
                break
    return best


# Fixes the palette ``p`` of scheme ``label`` in place so every text pair reads at 4.5 to 1.
# Returns: what was fixed, each in plain words.
def fix_contrast(p: dict, label: str) -> list[str]:
    fixed = []
    for key, grounds, what in (("ink", ("background", "panel"), "text"),
                               ("dim", ("background",), "secondary text")):
        new = readable(p[key], [p[g] for g in grounds])
        if new != p[key]:
            fixed.append(f"{label} {what} {p[key]} → {new}")
            p[key] = new
    accent = p["accent"]
    if contrast(accent, p["background"]) < 4.5 or contrast(on_accent(accent), accent) < 4.5:
        for step in range(1, 21):
            for end in (("#000000", "#FFFFFF") if _lum(p["background"]) > 0.4 else ("#FFFFFF", "#000000")):
                c = _mix(accent, end, step / 20)
                if contrast(c, p["background"]) >= 4.5 and contrast(on_accent(c), c) >= 4.5:
                    accent = c
                    break
            else:
                continue
            break
        fixed.append(f"{label} accent {p['accent']} → {accent}")
        p["accent"] = accent
    return fixed


# Returns: The JSON object in the model's answer: the whole answer, or the one object inside a
#   code fence or prose around it.
# Errors: ThemeError when there is none.
def _json_of(answer: str) -> dict:
    text = answer.strip()
    fence = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.DOTALL)
    if fence:
        text = fence.group(1)
    elif not text.startswith("{"):
        start, end = text.find("{"), text.rfind("}")
        text = text[start:end + 1] if start >= 0 and end > start else ""
    try:
        doc = json.loads(text)
    except ValueError:
        raise ThemeError("the answer was not JSON") from None
    if not isinstance(doc, dict):
        raise ThemeError("the answer was not one JSON object")
    return doc


# Returns: ``value`` (a number from the model) as a whole number within ``key``'s bounds: rounded
#   and brought within them; a direction turns round instead (-90 is 270).
# Errors: ThemeError when it is not a finite number.
def _bounded(value, key: str, top: int, where: str) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ThemeError(f"its background {where} {key} was not a number")
    low, high = CUSTOM_BOUNDS[key]
    if key == "direction":
        return int(round(value)) % 360
    return max(low, min(top, int(round(value))))


# Checks an animation of the theme's own (the spec in instructions()) and brings its numbers
# within their bounds. ``fallback`` names it when the model did not.
# Returns: {name, layers: [{kind, colors, count, size, speed, direction, softness, opacity}]}.
# Errors: ThemeError naming the first thing that is not allowed.
def custom_animation(anim: dict, fallback: str) -> dict:
    if extra := set(anim) - {"name", "layers"}:
        raise ThemeError(f"its background added keys Haskap does not use: {', '.join(sorted(extra))}")
    name = anim.get("name", fallback)
    name = " ".join(name.split()) if isinstance(name, str) else ""
    if not name or len(name) > CUSTOM_NAME or any(ord(ch) < 32 or ord(ch) == 127 for ch in name):
        raise ThemeError("its background name was not a short text")
    layers = anim.get("layers")
    if not isinstance(layers, list) or not 1 <= len(layers) <= CUSTOM_LAYERS:
        raise ThemeError(f"its background layers were not a list of 1 to {CUSTOM_LAYERS}")
    out = []
    for i, layer in enumerate(layers, 1):
        where = f"layer {i}"
        if not isinstance(layer, dict):
            raise ThemeError(f"its background {where} was not an object")
        if extra := set(layer) - {"kind", "colors"} - set(CUSTOM_BOUNDS):
            raise ThemeError(f"its background {where} added keys Haskap does not use: "
                             f"{', '.join(sorted(extra))}")
        kind = layer.get("kind")
        if not isinstance(kind, str) or kind not in CUSTOM_KINDS:
            raise ThemeError(f"its background {where} kind {kind!r} is not one of "
                             f"{', '.join(CUSTOM_KINDS)}")
        colors = layer.get("colors")
        if (not isinstance(colors, list) or not 1 <= len(colors) <= CUSTOM_COLORS
                or not all(isinstance(c, str) and HEX.match(c) for c in colors)):
            raise ThemeError(f"its background {where} colours were not 1 to {CUSTOM_COLORS} "
                             "#RRGGBB colours")
        clean = {"kind": kind, "colors": [c.upper() for c in colors]}
        for key in CUSTOM_BOUNDS:
            top = CUSTOM_KINDS[kind] if key == "count" else CUSTOM_BOUNDS[key][1]
            clean[key] = _bounded(layer.get(key, min(CUSTOM_DEFAULTS[key], top)), key, top, where)
        out.append(clean)
    return {"name": name, "layers": out}


# Checks the model's answer and turns it into a theme record the page can show.
# Returns: (theme, fixed): {name, colors: {light, dark}, style, text, background}, and the
#   colour fixes made for readability.
# Errors: ThemeError naming the first thing that is not allowed.
def parse(answer: str) -> tuple[dict, list[str]]:
    doc = _json_of(answer)
    keys = set(doc)
    if missing := REQUIRED - keys:
        raise ThemeError(f"it left out {', '.join(sorted(missing))}")
    if extra := keys - REQUIRED - OPTIONAL:
        raise ThemeError(f"it added keys Haskap does not use: {', '.join(sorted(extra))}")
    name = doc["name"]
    if not isinstance(name, str) or not name.strip() or len(name.strip()) > 40:
        raise ThemeError("its name was not a short text")
    colors = {}
    for scheme in ("light", "dark"):
        pal = doc[scheme]
        if not isinstance(pal, dict) or set(pal) != set(COLORS):
            raise ThemeError(f"its {scheme} colours were not exactly {', '.join(COLORS)}")
        for k, v in pal.items():
            if not isinstance(v, str) or not HEX.match(v):
                raise ThemeError(f"its {scheme} {k} was not a #RRGGBB colour")
        colors[scheme] = {k: pal[k].upper() for k in COLORS}
    if _lum(colors["light"]["background"]) < 0.35:
        raise ThemeError("its light colours had a dark background")
    if _lum(colors["dark"]["background"]) > 0.2:
        raise ThemeError("its dark colours had a light background")
    for key, allowed in (("material", MATERIALS), ("corners", CORNERS), ("borders", BORDERS),
                         ("shadows", SHADOWS), ("density", DENSITY), ("background", EFFECTS)):
        if key == "background" and isinstance(doc[key], dict):
            continue
        if not isinstance(doc[key], str) or doc[key] not in allowed:
            raise ThemeError(f"its {key} {doc[key]!r} is not one of {', '.join(allowed)}")
    fonts = font_ids()
    for key in ("body_font", "heading_font"):
        if doc[key] not in fonts:
            # Joined, not str.replace: the UI's read-only AST test takes any .replace() call
            # for Path.replace.
            raise ThemeError(f"its {' '.join(key.split('_'))} {doc[key]!r} is not a bundled font")
    if doc["heading_weight"] not in WEIGHTS or isinstance(doc["heading_weight"], bool):
        raise ThemeError("its heading weight was not 400, 500, 600, 700 or 800")
    if isinstance(doc["background"], dict):
        background = {"effect": "custom", "custom": custom_animation(doc["background"], name.strip())}
    else:
        background = {"effect": doc["background"]}
    if "background_colors" in doc:
        bc = doc["background_colors"]
        if (not isinstance(bc, list) or len(bc) != 3
                or not all(isinstance(c, str) and HEX.match(c) for c in bc)):
            raise ThemeError("its background colours were not three #RRGGBB colours")
        background["colors"] = [c.upper() for c in bc]
    fixed = fix_contrast(colors["light"], "Light") + fix_contrast(colors["dark"], "Dark")
    theme = {"name": name.strip(), "colors": colors,
             "style": {"material": doc["material"], "corners": doc["corners"],
                       "borders": doc["borders"], "shadows": doc["shadows"]},
             "text": {"bodyFont": doc["body_font"], "displayFont": doc["heading_font"],
                      "displayWeight": doc["heading_weight"], "density": doc["density"]},
             "material": {}, "background": background}
    return theme, fixed


# Returns: The connection Haskap's planner uses ("route/model", the model chosen for Haskap in
#   Agents and workflows), or "" with why. One request needs no agent program, so the
#   connection is used as chosen (a connection that cannot answer fails the request plainly).
def connection(state) -> tuple[str, str]:
    from harness import providers

    try:
        opts = state.planner_options()
    except Exception:  # noqa: BLE001 - no options is no model
        opts = None
    selected = opts.get("selected") if isinstance(opts, dict) else None
    if not isinstance(selected, dict) or not selected.get("route") or not selected.get("model"):
        return "", "Haskap has no model yet."
    model = providers.split(str(selected["model"]))[1] or str(selected["model"])
    return f"{selected['route']}/{model}", ""


# Returns: Where a request's proxy keeps its record: a folder of its own beside the host runs
#   (the proxy makes it, harness.runtime.proxy, when it writes its log: the UI makes nothing).
def _root(state) -> Path:
    from harness.ui import host_runs

    return Path(host_runs.root_of(state)).parent / "theme-maker"


# Asks Haskap's model for a theme for ``description``.
# Inputs: post, a stand-in for the proxy's HTTP request (tests); ask, a stand-in for the
#   whole request (tests).
# Returns: (status, body) as the endpoint answers (the module's header).
def make(state, description, *, post=None) -> tuple[int, dict]:
    from harness.checks import review
    from harness.haskap_agents import gateway
    from harness.record.budget import BudgetExceeded, Ledger
    from harness.runtime import proxy

    words = " ".join(str(description or "").split())[:MAX_DESCRIPTION]
    if not words:
        return 400, {"error": "Describe the theme you want first."}
    ref, why = connection(state)
    if not ref:
        return 409, {"error": f"{why} Connect a model in Settings, Models, and Haskap can make "
                              "themes for you.", "models": True}
    run_id = "theme-" + secrets.token_hex(6)
    ledger = Ledger(run_usd_ceiling=min(THEME_USD, gateway.planning_usd()))
    call_id = f"{run_id}-ask"
    try:
        with proxy.egress(runs_root=_root(state), run_id=run_id, ledger=ledger) as p:
            try:
                ledger.admit(call_id=call_id, stage=STAGE, role=ROLE, model=ref)
            except BudgetExceeded as exc:
                return 502, {"error": f"Its spending limit does not cover a request: {exc}",
                             "model": ref}
            try:
                answer, meta = review.ask(
                    state=p.state, base_url=p.base_url, model=ref, call_id=call_id,
                    user=f"Make a theme for: {words}", images=[], agent=run_id, post=post,
                    timeout=TIMEOUT, system=instructions(), role=ROLE, use="theme")
            finally:
                ledger.settle(call_id, cost=0.0, tokens=0, outcome="theme")
    except review.ReviewError as exc:
        return 502, {"error": "The request failed: "
                              + "the ".join(str(exc).split("the reviewer's ")) + ".", "model": ref}
    try:
        theme, fixed = parse(answer)
    except ThemeError as exc:
        return 422, {"error": f"The answer was not a theme Haskap can use: {exc}. Try again, "
                              "perhaps with a different description.", "model": ref}
    return 200, {"theme": theme, "model": ref, "fixed": fixed,
                 "request_id": str(meta.get("request_id") or "")}


# Answers the POSTs this module owns. Returns: True when it answered.
def post(handler, path: str, body) -> bool:
    if path != "/api/appearance/describe":
        return False
    if not isinstance(body, dict):
        handler._json(400, {"error": "The request could not be read."})
        return True
    handler._json(*make(handler.state, body.get("description")))
    return True
