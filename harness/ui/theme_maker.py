# harness/ui/theme_maker.py
# Purpose: "Describe a theme": the person types what they want ("cozy autumn library") and
#   Haskap's own model (the model the planner uses, chosen in Agents & workflows)
#   turns it into a theme with a background of its own. One request, through Haskap's model
#   proxy (harness.runtime.proxy, the same path and grants as an explanation,
#   harness.checks.review.ask) on a spending limit of its own; never a direct call to a vendor.
#   The answer must be one strict JSON object: hex colors only, the material, corners, borders,
#   shadows and density from their fixed lists, fonts from the bundled catalogue
#   (harness/ui/page/00_font_catalog.js), and a background: one of the ready-made ones by name, or
#   one written for the description as a WebGL fragment shader (text) in the theme's colours,
#   its settings named in tagged comment lines. The shader is checked here as text only (its
#   characters, a main function, no texture, no mouse, no directive; never its length); it is
#   compiled and test-rendered by the page on the person's graphics card (page/theme_wizard.js),
#   which sends a compile error back here (/api/appearance/describe/fix) for the model to fix, up
#   to 3 times, and a shader that works but is unusually long or heavy back to be made lighter
#   (reason "long" or "heavy"), up to 2 times. Nothing is refused for its length: a request is
#   read up to MAX_REQUEST bytes, a bound for the server's own performance only.
#   A shader never runs anywhere but WebGL: no JavaScript from a model is ever evaluated.
#   Anything else is refused; a color pair that is hard to read is fixed (moved toward black or
#   white until it reads at 4.5 to 1) and said.
#   When the person asks only for a background ("just a new background, keep my colours"), the
#   model answers with a background alone ({name, shader}, as a fix does) and the person's theme
#   colours stay as they are. A follow-up sends the background's current shader, so it is
#   revised rather than made again.
# Used by: harness.ui.entries_routes.post (after the owner's session and the same-site rule
#   were checked); harness/ui/page/theme_wizard.js; tests/ui/test_theme_maker.py.
#
# POST /api/appearance/theme {mode, background, panel, ink, dim, border, accent}: the colours of the
#   theme in use, told by the page when they change (harness.record.theme) -> 200 {"theme"}
# POST /api/appearance/describe {description, shader?}
#   200 {"theme": {name, colors: {light, dark}, style, text, background}, "model", "fixed": [...]}
#       or, when only a background was asked for, {"background": {name, source}, "model"}
#   409 {"error", "models": true}   no model is connected for Haskap
#   422 {"error", "model"}          the model's answer was not a theme Haskap can use
#   502 {"error", "model"}          the request failed (the limit, the connection)
# POST /api/appearance/describe/fix {description, shader, error}
#   200 {"background": {name, source}, "model"}; 400, 409, 422 and 502 as above.
# POST /api/appearance/describe/fix {description, shader, reason: "heavy" | "long", ms?}
#   the optimize pass: the shader works but is too heavy (ms: its frame time) or too long; the
#   answer is a lighter, shorter shader with the same look, in the same object as a fix.

from __future__ import annotations

import re
from pathlib import Path

from harness.platform import native
from harness.ui.words import _WORDS, N_

ROOT = Path(__file__).resolve().parent
COLORS = ("background", "ink", "accent", "panel", "dim", "border")
# The colours of graphs and running steps (page/appearance_studio.js GRAPH_COLORS): how a step is going, then
# what a step is part of. A theme that names none of a scheme's, or whose are too alike, has the page pick them.
GRAPH_COLORS = ("working", "done", "waiting", "failed", "split", "team", "loop", "step")
# How far apart two of them must look at least (their distance in OKLab): to anyone, to red-green colour blind people, and
# an ordinary step's from those of the other ways (it is drawn fainter too, so it may be a quiet grey).
APART = (0.07, 0.035, 0.05)
MATERIALS = ("opal", "flat", "solid", "outlined")
CORNERS = ("sharp", "slight", "rounded", "pill")
BORDERS = ("none", "subtle", "strong")
SHADOWS = ("none", "soft", "deep", "hard")
DENSITY = ("compact", "comfortable", "spacious")
WEIGHTS = (400, 500, 600, 700, 800)
# The ready-made backgrounds a described theme may name (page/ambient_background.js READY, with
# "off" for none); a background of its own is a shader instead (below).
EFFECTS = ("off", "aurora", "silk", "tide", "fog", "clouds", "northern")
# A shader has no length limit; the page asks for one over LONG_SHADER characters to be made shorter (the optimize pass),
# and keeps it either way.
LONG_SHADER = 30000
# The largest describe request the server reads (harness.ui.server reads it for these routes in
# place of its usual 64 KiB): a bound for the server's performance, never a refusal of a shader.
MAX_REQUEST = 1024 * 1024
# Why the page asks for a working shader to be made lighter (the optimize pass).
OPTIMIZE = ("heavy", "long")
# What one theme may spend, at most (and never more than a planning conversation may).
THEME_USD = 0.25
# The request length THEME_USD covers; a longer one (a long shader sent to be revised, fixed or
# made lighter) may spend more in proportion (_ask).
THEME_CHARS = 20000
TIMEOUT = 120.0
# The longest answer asked for: a theme and its shader.
ANSWER_TOKENS = 6000
ROLE, STAGE = "designer", "spec"
MAX_DESCRIPTION = 400
MAX_ERROR = 2000
# The uniforms the page gives every shader (page/ambient_background.js PROVIDED).
PROVIDED = ("u_res", "u_time", "u_bg", "u_ink", "u_accent", "u_panel")
# What is said of an answer that is no theme, and of a colour that was changed (harness/platform/shared/native/src/ui/theme.rs
# says which when).
SAID = {
    "not_json": N_("the answer was not JSON"),
    "not_one": N_("the answer was not one JSON object"),
    "left_out": N_("it left out {keys}"),
    "extra": N_("it added keys Haskap does not use: {keys}"),
    "name": N_("its name was not a short text"),
    "colours_keys": N_("its {scheme} colours were not exactly {keys}"),
    "colour_hex": N_("its {scheme} {key} was not a #RRGGBB colour"),
    "light_is_dark": N_("its light colours had a dark background"),
    "dark_is_light": N_("its dark colours had a light background"),
    "choice": N_("its {key} {value} is not one of {choices}"),
    "font": N_("its {key} {value} is not a bundled font"),
    "weight": N_("its heading weight was not 400, 500, 600, 700 or 800"),
    "background_extra": N_("its background added keys Haskap does not use: {keys}"),
    "background_no_shader": N_("its background left out shader"),
    "background_name": N_("its background name was not a short text"),
    "shader_no_text": N_("its background shader was not text"),
    "shader_control": N_("its background shader held control characters"),
    "shader_no_main": N_("its background shader had no main function"),
    "shader_directive": N_("its background shader used a #version, #extension or #include line"),
    "shader_texture": N_("its background shader read a texture, and a background has none"),
    "shader_mouse": N_("its background shader reacted to the mouse, and a background never does"),
    "shader_defines": N_("its background shader defined {name}, which Haskap already gives it"),
    "light": N_("Light{#colour scheme}"),
    "dark": N_("Dark{#colour scheme}"),
    "fixed_text": N_("{scheme} text {old} → {new}"),
    "fixed_dim": N_("{scheme} secondary text {old} → {new}"),
    "fixed_accent": N_("{scheme} accent {old} → {new}"),
    "fixed_step": N_("{scheme} ordinary step {old} → {new}"),
    "fixed_alike": N_("{scheme} graph colours were too alike: Haskap picked them"),
}
_native = native.part("theme_maker")
# Reads an answer: is_background(answer), background(answer), theme(answer, fonts), shader_text(text), told_apart(colours);
# each raises ThemeError, in the person's language, naming the first thing that is not allowed.
ANSWERS = _native.Themes(native.part("words").Sentences(SAID, _WORDS), {
    "colors": COLORS, "graph": GRAPH_COLORS, "weights": WEIGHTS, "apart": APART,
    "choices": (("material", MATERIALS), ("corners", CORNERS), ("borders", BORDERS), ("shadows", SHADOWS),
                ("density", DENSITY), ("background", EFFECTS))})
# contrast(a, b): the WCAG 2.x contrast ratio of two "#RRGGBB" colours; on_accent(accent): the text colour the page puts on it.
contrast, on_accent = _native.contrast, _native.on_accent
shader_text, told_apart = ANSWERS.shader_text, ANSWERS.told_apart


class ThemeError(ValueError):
    """The model's answer is not a theme Haskap can use (the message says why)."""


# Returns: The ids of the bundled fonts (page/00_font_catalog.js), in order.
def font_ids() -> list[str]:
    text = (ROOT / "page" / "00_font_catalog.js").read_text(encoding="utf-8")
    return re.findall(r'"id":\s*"([a-z][a-z0-9_-]*)"', text)


# What every shader is told: what it is given, its rules, and a reference set of building
# blocks (Haskap's own, written for these instructions) so results look made, not random.
SHADER_GUIDE = r"""
A background is a GLSL ES 1.00 fragment shader for WebGL 1, drawn behind the whole page.
Haskap already declares these (never declare them again):
  precision; uniform vec2 u_res (the drawing size in pixels); uniform float u_time (seconds);
  uniform vec3 u_bg, u_ink, u_accent, u_panel (the theme's colours, 0 to 1);
  float snoise(vec3 p): simplex noise, about -1 to 1 (it comes with helpers named mod289,
  permute and taylorInvSqrt: never define functions with those names, or snoise).
Write main() and set gl_FragColor. Alpha 1.0 fills the page; a lower alpha lets the page's own
colour show through (for light that floats over the page).
Settings: put each one first, on its own comment line, then declare it as a uniform:
  // @color u_name "Label" #RRGGBB      (or a theme colour instead of the hex: accent, warm,
                                         cool, bg, ink or panel; warm and cool are the accent
                                         turned a little round the colour wheel)
  // @range u_name "Label" MIN MAX DEFAULT
Give 3 to 6 settings, always "Speed" (u_speed, multiplying time) and the main colours, labelled
in plain words. Start with one comment line saying what it is.
Rules: no textures or samplers; nothing reacts to the mouse, a touch or any input (there is no
mouse uniform); no #version, #extension or #include; loops only with constant bounds
(for (int i = 0; i < 5; i++)); calm and slow (a full cycle takes 10 seconds or more); soft
contrast without small busy detail, since text sits on top; light on the graphics card (at most
about 6 octaves of noise and about 40 loop steps in all); at most about 70 lines.
Building blocks to adapt:
  // Coordinates that keep their shape on any screen.
  vec2 uv = gl_FragCoord.xy / u_res;
  vec2 p = vec2(uv.x * u_res.x / u_res.y, uv.y);
  float t = u_time * u_speed * 0.05;
  // Layered noise: detail at several scales, each finer and fainter.
  float layered(vec3 q){ float v = 0.0, a = 0.5;
    for (int i = 0; i < 5; i++){ v += a * snoise(q); q = q * 2.02 + vec3(3.1, -1.7, 4.3); a *= 0.5; }
    return v; }
  // Flowing noise: travel through the third dimension with time.
  float flow = layered(vec3(p * 2.5, t));
  // Warping: noise moves the coordinates of more noise, for folding, smoky, liquid shapes.
  vec2 w = vec2(layered(vec3(p, t)), layered(vec3(p + vec2(5.2, 1.3), t)));
  float f = 0.5 + 0.5 * layered(vec3(p + 1.6 * w, t * 0.7));
  // Soft gradients: blend with smoothstep, never hard edges.
  vec3 col = mix(u_bg, u_accent, smoothstep(0.15, 0.85, f));
  // A palette from three colours along a value from 0 to 1.
  vec3 three(float x, vec3 a, vec3 b, vec3 c){ return x < 0.5 ? mix(a, b, x * 2.0) : mix(b, c, x * 2.0 - 1.0); }
  // A rolling colour cycle: each channel a cosine with its own phase.
  vec3 cycle(float x, vec3 mid, vec3 swing, vec3 phase){ return mid + swing * cos(6.28318 * (x + phase)); }
  // Light rays from a point: streaks by angle, fading with distance.
  vec2 d = p - vec2(0.9, 1.15); float ang = atan(d.y, d.x);
  float rays = pow(0.5 + 0.5 * snoise(vec3(ang * 7.0, 0.0, t)), 3.0) * exp(-length(d) * 1.4);
  // A soft glow round a point.
  float glow = exp(-dot(d, d) * 6.0);
  // Small sparkles: a hash of each cell, twinkling slowly.
  float h = fract(sin(dot(floor(p * 90.0), vec2(12.9898, 78.233))) * 43758.5453);
  float spark = step(0.995, h) * (0.5 + 0.5 * sin(u_time * 0.7 + h * 50.0));
  // Calm edges.
  col *= 1.0 - 0.2 * length(uv - 0.5);
""".strip("\n") + "\n"


# Returns: What the model is told for a theme: the rules and the exact shape of its answer.
def instructions() -> str:
    fonts = ", ".join(font_ids())
    return (
        "You design colour themes for Haskap, a web app for working with AI agents, each with a "
        "background of its own. Answer with ONE JSON object and nothing else: no prose, no code "
        "fence.\n"
        "Keys (all required):\n"
        '  "name": a short name, at most 40 characters;\n'
        '  "light" and "dark": each an object with exactly the keys background, ink (text), '
        "accent (buttons and links), panel (sidebar, cards, composer), dim (secondary text), "
        f'border, {", ".join(GRAPH_COLORS)}; every value a colour as "#RRGGBB". The light palette must have a light '
        "background and the dark palette a dark one; text must read at 4.5 to 1 or more. Each also "
        "has the colours of its graphs and running steps, which are used for a step's box, the lines to "
        "it, marks and small text: working, done, waiting (it needs the person), failed, split (steps at the same time), "
        "team (an agent that leads others), loop (steps that repeat), step (an ordinary step, one after "
        "another: quiet, so the others stand out). They fit the theme, read at 4.5 "
        "to 1 or more on background and panel, are clearly different from each other, also for "
        "red-green colour blind people (vary how light they are, not the hue alone), and keep what "
        "people expect: done greenish, waiting amber or yellow, failed reddish;\n"
        f'  "material": one of {", ".join(MATERIALS)};\n'
        f'  "corners": one of {", ".join(CORNERS)};\n'
        f'  "borders": one of {", ".join(BORDERS)};\n'
        f'  "shadows": one of {", ".join(SHADOWS)};\n'
        f'  "density": one of {", ".join(DENSITY)};\n'
        f'  "body_font" and "heading_font": each one of {fonts};\n'
        f'  "heading_weight": one of {", ".join(str(w) for w in WEIGHTS)};\n'
        '  "background": an object {"name": a short name for it, at most 40 characters, '
        '"shader": the background\'s fragment shader as one JSON string}, written for this '
        f"description in the theme's colours; or, only when one fits better, one of "
        f'{", ".join(EFFECTS)} ("off" for none).\n'
        "A background alone: when the request asks only for a background or an animation (for "
        'example "just a new background", "keep my colours", "only change the animation"), answer '
        'instead with ONE JSON object with exactly the keys "name" (a short name for the '
        'background, at most 40 characters) and "shader" (its fragment shader as one JSON string), '
        "and nothing else: the person's theme colours stay as they are, and the shader draws in "
        "them through u_bg, u_ink, u_accent and u_panel. Otherwise answer with a whole theme.\n"
        + SHADER_GUIDE +
        "Do not name or imitate any company or product. Choose what fits the description.")


# Returns: What the model is told for a background alone (every fix and optimize pass).
def background_instructions() -> str:
    return (
        "You write animated backgrounds for Haskap, a web app for working with AI agents. Answer "
        "with ONE JSON object and nothing else: no prose, no code fence. Keys (both required): "
        '"name", a short name, at most 40 characters; "shader", the background\'s fragment '
        "shader as one JSON string.\n"
        + SHADER_GUIDE +
        "Do not name or imitate any company or product.")


# Returns: The connection Haskap's planner uses (harness.ui.one_request.connection).
def connection(state) -> tuple[str, str]:
    from harness.ui import one_request

    return one_request.connection(state)


# Asks Haskap's model once: ``system`` and ``user`` through the proxy, on the planner's connection
# (harness.ui.one_request).
# Returns: (status, body) of a failure as the endpoint answers it, or (0, {"answer", "model",
#   "request_id"}).
def _ask(state, user: str, system: str, *, post=None) -> tuple[int, dict]:
    from harness.ui import one_request
    from harness.ui.words import tr

    # A request carrying a long shader may spend more, in proportion to its length (a shader is
    # never refused for it), but never more than a planning conversation may.
    ceiling = max(THEME_USD, THEME_USD * len(user) / THEME_CHARS)
    ref, why = connection(state)
    if not ref:
        return 409, {"error": tr("{why} Connect a model in Settings, Models, and Haskap can make "
                                 "themes for you.", why=why), "models": True}
    try:
        return 0, one_request.ask(state, user=user, system=system, name="theme-maker",
                                  usd=ceiling, role=ROLE, stage=STAGE, use="theme",
                                  timeout=TIMEOUT, max_tokens=ANSWER_TOKENS, ref=ref, post=post)
    except one_request.RequestFailed as exc:
        return 502, {"error": str(exc), "model": exc.model}


def _words(text, limit: int) -> str:
    return " ".join(str(text or "").split())[:limit]


# Returns: ``source`` (the background's code now) quoted for the model, or "".
def _current(source) -> str:
    src = source.strip() if isinstance(source, str) else ""
    return f"\n\nIts background's current shader (revise it; keep what was not asked to change):\n```glsl\n{src}\n```" if src else ""


# Asks Haskap's model for a theme for ``description``, or a background alone when that is all it
# asks for (the model decides; is_background tells the answers apart); ``shader`` is the
# background's current code, for a follow-up that revises it.
# Inputs: post, a stand-in for the proxy's HTTP request (tests).
# Returns: (status, body) as the endpoint answers (the module's header).
def make(state, description, *, shader: str = "", post=None) -> tuple[int, dict]:
    from harness.ui.words import tr

    words = _words(description, MAX_DESCRIPTION)
    if not words:
        return 400, {"error": tr("Describe the theme you want first.")}
    status, got = _ask(state, f"Make a theme for: {words}" + _current(shader), instructions(), post=post)
    if status:
        return status, got
    try:
        alone = ANSWERS.is_background(got["answer"])
    except ThemeError:
        alone = False
    if alone:
        try:
            background = ANSWERS.background(got["answer"])
        except ThemeError as exc:
            return 422, {"error": tr("The answer was not a background Haskap can use: {error}. "
                                     "Try again, perhaps with a different description.",
                                     error=exc), "model": got["model"]}
        return 200, {"background": background, "model": got["model"], "request_id": got["request_id"]}
    try:
        theme, fixed = ANSWERS.theme(got["answer"], font_ids())
    except ThemeError as exc:
        return 422, {"error": tr("The answer was not a theme Haskap can use: {error}. Try "
                                 "again, perhaps with a different description.", error=exc),
                     "model": got["model"]}
    return 200, {"theme": theme, "model": got["model"], "fixed": fixed,
                 "request_id": got["request_id"]}


# Asks Haskap's model to fix ``shader`` (written for ``description``), which the person's
# graphics card refused with ``error`` (or whose test frames showed a problem). With ``reason``
# "heavy" or "long" it is the optimize pass instead: the shader works but takes ``ms``
# milliseconds a frame on this page, or is long, and the model rewrites it lighter and shorter
# with the same look. A shader's length is never refused.
# Returns: (status, body) as the endpoint answers (the module's header).
def fix(state, description, shader, error, *, reason: str = "", ms=0, post=None) -> tuple[int, dict]:
    from harness.ui.words import tr

    words = _words(description, MAX_DESCRIPTION)
    src = shader.strip() if isinstance(shader, str) else ""
    why = str(error or "").strip()[:MAX_ERROR]
    reason = reason if reason in OPTIMIZE else ""
    if not src or not (why or reason):
        return 400, {"error": tr("A fix needs the shader and what went wrong with it.")}
    if reason:
        ms = float(ms) if isinstance(ms, (int, float)) and not isinstance(ms, bool) and 0 < ms < 1e5 else 0.0
        cost = f"{len(src)} characters" + (f", {ms:g} ms per frame" if ms else "")
        user = (f"This background shader, written for: {words or 'a background'}, works but is too "
                f"{reason} ({cost}). Rewrite it lighter and shorter, keeping the same look: fewer "
                "noise layers and loop steps, nothing computed that does not change the picture, "
                f"the same settings.\n\nThe shader:\n```glsl\n{src}\n```\n"
                "Answer with the whole shader, in the same JSON object.")
    else:
        user = (f"This background shader, written for: {words or 'a background'}, does not work on "
                f"the graphics card. What went wrong:\n{why}\n\nThe shader:\n```glsl\n{src}\n```\n"
                "Answer with the whole shader fixed, in the same JSON object.")
    status, got = _ask(state, user, background_instructions(), post=post)
    if status:
        return status, got
    try:
        background = ANSWERS.background(got["answer"])
    except ThemeError as exc:
        return 422, {"error": tr("The answer was not a background Haskap can use: {error}.",
                                 error=exc), "model": got["model"]}
    return 200, {"background": background, "model": got["model"], "request_id": got["request_id"]}


# Answers the POSTs this module owns. Returns: True when it answered.
def post(handler, path: str, body) -> bool:
    from harness.ui.words import tr

    if path == "/api/appearance/theme":
        from harness.record import theme

        kept = theme.keep(body)
        handler._json(*((200, {"theme": kept}) if kept else
                        (400, {"error": tr("The request could not be read.")})))
        return True
    if path not in ("/api/appearance/describe", "/api/appearance/describe/fix"):
        return False
    if not isinstance(body, dict):
        handler._json(400, {"error": tr("The request could not be read.")})
        return True
    shader = body.get("shader") if isinstance(body.get("shader"), str) else ""
    if path.endswith("/fix"):
        handler._json(*fix(handler.state, body.get("description"), shader, body.get("error"),
                           reason=str(body.get("reason") or ""), ms=body.get("ms") or 0))
    else:
        handler._json(*make(handler.state, body.get("description"), shader=shader))
    return True
