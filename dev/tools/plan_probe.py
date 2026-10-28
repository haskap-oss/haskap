# dev/tools/plan_probe.py
# Purpose: Checks, on the ChatGPT plan (or local stand-ins), that the visual inspector fetches an image with Haskap's tool and reads it.
# Used by: run directly (`.venv/bin/python scripts/plan_probe.py --plan`); no Makefile target;
#   tests/subscriptions/test_plan_probe.py imports it and runs it as a subprocess.
#
# The module docstring below is kept: main() uses its first paragraph as the
# argparse description (--help).
"""A focused check of ChatGPT plan usage: does the model fetch an image with
Haskap's tool, and read what only that image holds?

    .venv/bin/python scripts/plan_probe.py --stand-in
        the whole path rehearsed against local stand-ins of OpenAI; no plan usage
    .venv/bin/python scripts/plan_probe.py --plan
        makes the fixture and prints the exact live plan; sends nothing to a model
    .venv/bin/python scripts/plan_probe.py --start [--fixture DIR]
        the live probe on your ChatGPT plan, once (a second needs --again)

The page is one picture: a code of six letters and digits, and one filled
shape in one colour. Neither answer is in any text the model is given: not
the prompt, the page's address or file names, any accessible text, the
tool's description or its result text (checked, before and after). The
opening message carries no image; the only way to see the page is
haskap_closer_view, which returns the screenshot Haskap took. The answer is
compared with the fixture mechanically.

Bounds: Subscription only, so no API key in this process, no proxy and no
fallback; at most --max-requests model requests (4), --seconds for the model
call (120), one attempt and no retry.

Recorded in ``plan-probes/<time>/`` under Haskap's state folder
(``harness.paths.state_dir``; a temporary one with --stand-in): the fixture (the
expected answers in private/, written before the run and read only to
compare), plan.json (what --plan showed), report.json with the four
questions answered separately, the trace, the tool's records and the
runtime's record of the call.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import json
import os
import re
import secrets
import shutil
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")

CONFIG = ROOT / "config" / "pipeline.yaml"
# The fixture's start command; launch.from_command makes the launch the browser session takes.
APP = {"command": "python3 -m http.server 8000", "port": 8000, "path": "/"}
TILE = (960, 400)
PANEL = (880, 320)
CLOSER_VIEWS = 2
FONT = Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf")
ALPHABET = "ACDEFHJKMNPRTUVWXY34679"     # no 0/O, 1/I/L, 2/Z, 5/S, 8/B
SHAPES = {"circle": ("circle", "disc", "disk", "round", "dot"), "square": ("square",),
          "triangle": ("triangle", "triangular")}
COLOURS = {"red": ((205, 30, 30), ("red",)), "green": ((30, 150, 60), ("green",)),
           "blue": ((30, 80, 210), ("blue",)), "orange": ((240, 140, 20), ("orange",)),
           "purple": ((130, 40, 170), ("purple", "violet"))}
NOT_SHOWN = ["that any other model, role or tool works",
             "that a plan limit, continuation or API fallback works (none is reached or used)"]


# Returns: Where live probes keep their records: plan-probes/ under Haskap's
#   state folder.
def state_dir() -> Path:
    from harness.paths import state_dir as haskap_state

    return haskap_state() / "plan-probes"


# ------------------------------------------------------------------ what the model is given

# Returns: The opening message: how to fetch tile tile_id and the one-line
#   answer format. It carries no image and no answer.
def message(tile_id: str, size: tuple[int, int]) -> str:
    w, h = size
    return (
        "This is a check of whether you can read an image you fetch yourself. It is not a "
        "layout review.\n\n"
        f"Haskap took one screenshot of a local page: tile {tile_id}, {w} by {h} pixels. It is "
        "not attached to this message. Fetch it with haskap_closer_view (screenshot "
        f"\"{tile_id}\", x 0, y 0, width {w}, height {h}); you may ask for one more closer view "
        "of part of it if you need to.\n\n"
        "The screenshot shows a short code of letters and digits, and one filled shape. Report, "
        "in \"overall\", exactly this line and nothing else:\n"
        "code=<the code, as shown>; shape=<the shape's name>; colour=<the shape's colour>\n"
        f"Leave \"findings\" empty and put \"{tile_id}\" in \"looked_at\". If you cannot see the "
        "image, write code=unseen; shape=unseen; colour=unseen.")


# Returns: The fixture page: one image (panel.png) and no text.
def page_html() -> str:
    return ("<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\"><title>Probe</title>"
            "<style>body{margin:0;background:#fff}img{display:block;margin:40px}</style></head>"
            f"<body><img src=\"panel.png\" alt=\"\" width=\"{PANEL[0]}\" height=\"{PANEL[1]}\">"
            "</body></html>\n")


# Returns: Every text Haskap gives the model or the page carries, before the
#   run: the role's instructions, the opening message, the tool's listing, the
#   answer schema, the page, its address and its file names.
def supplied_texts(tile_id: str = "S1", size: tuple[int, int] = TILE) -> dict[str, str]:
    from harness.agents.closer_view_tool import HaskapCloserViewTool
    from harness.agents.roles import role_instructions
    from harness.agents.schemas import VisualInspectionOut
    from harness.config import load_config
    from harness.models import Role
    from harness.subscription import schema

    cfg = load_config(CONFIG)
    tool = HaskapCloserViewTool.create(None, tiles=[{"id": tile_id}], artifacts=tempfile.gettempdir(),
                                       limit=CLOSER_VIEWS)[0].to_mcp_tool()
    listing = {k: tool[k] for k in ("name", "description", "inputSchema") if k in tool}
    return {"instructions": role_instructions(Role.VISUAL_INSPECTOR, cfg),
            "message": message(tile_id, size),
            "tool_listing": json.dumps(listing, default=str),
            "answer_schema": json.dumps(schema.strict(VisualInspectionOut)),
            "page": page_html(), "address": "http://127.0.0.1:8000/",
            "file_names": "index.html panel.png S1 tile"}


# Returns: The lowercase alphabetic words in text.
def _words(text: str) -> set[str]:
    return set(re.findall(r"[a-z]+", text.lower()))


# Returns: Where an answer appears in a supplied text: [] when nowhere.
def leaks(expected: dict, texts: dict[str, str]) -> list[str]:
    out = []
    for name, text in texts.items():
        if expected["code"].lower() in text.lower():
            out.append(f"the code is in {name}")
        words = _words(text)
        for key, table in (("shape", SHAPES), ("colour", {k: v[1] for k, v in COLOURS.items()})):
            hit = words & set(table[expected[key]])
            if hit:
                out.append(f"the {key} ({min(hit)}) is in {name}")
    return out


# ------------------------------------------------------------------ the fixture

# Makes the page and its picture in where/app and the answers in
# where/private/expected.json (mode 0600, with a random salt): a random code,
# and a shape and colour drawn from those no supplied text names.
# Returns: {"dir", "commitment" (the answers' salted digest), "panel_sha256",
#   "page_sha256", "leaks" (where a supplied text names an answer)}.
# Errors: Raises SystemExit when every shape or colour is named in a supplied
#   text.
def make_fixture(where: Path, rng=None) -> dict:
    from PIL import Image, ImageDraw, ImageFont

    rng = rng or secrets.SystemRandom()
    texts = supplied_texts()
    pool = " ".join(texts.values())
    shapes = [s for s, names in SHAPES.items() if not _words(pool) & set(names)]
    colours = [c for c, (_, names) in COLOURS.items() if not _words(pool) & set(names)]
    if not shapes or not colours:
        raise SystemExit("every shape or colour the probe could draw is named in a text the "
                         "model is given")
    while True:
        code = "".join(rng.choice(ALPHABET) for _ in range(6))
        if code.lower() not in pool.lower():
            break
    expected = {"code": code, "shape": rng.choice(shapes), "colour": rng.choice(colours)}
    img = Image.new("RGB", PANEL, (255, 255, 255))
    d = ImageDraw.Draw(img)
    # DejaVu Sans Bold where the system has it; else the scalable font that
    # comes with Pillow, so the probe needs no particular system font.
    face = ImageFont.truetype(str(FONT), 92) if FONT.exists() else ImageFont.load_default(size=92)
    d.text((24, PANEL[1] // 2), code, font=face, fill=(25, 25, 35),
           anchor="lm")
    rgb = COLOURS[expected["colour"]][0]
    cx, cy, r = PANEL[0] - 150, PANEL[1] // 2, 110
    if expected["shape"] == "circle":
        d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=rgb)
    elif expected["shape"] == "square":
        d.rectangle([cx - r, cy - r, cx + r, cy + r], fill=rgb)
    else:
        d.polygon([(cx, cy - r), (cx + r, cy + r), (cx - r, cy + r)], fill=rgb)
    app, private = where / "app", where / "private"
    app.mkdir(parents=True, exist_ok=True)
    private.mkdir(parents=True, exist_ok=True)
    os.chmod(private, 0o700)
    img.save(app / "panel.png", optimize=True)
    (app / "index.html").write_text(page_html())
    salt = secrets.token_hex(16)
    (private / "expected.json").write_text(json.dumps({**expected, "salt": salt}))
    os.chmod(private / "expected.json", 0o600)
    found = leaks(expected, texts)
    return {"dir": str(where), "commitment": commitment(expected, salt),
            "panel_sha256": hashlib.sha256((app / "panel.png").read_bytes()).hexdigest(),
            "page_sha256": hashlib.sha256((app / "index.html").read_bytes()).hexdigest(),
            "leaks": found}


# Returns: A salted digest of the answers, shown before the run and checked
#   after it.
def commitment(expected: dict, salt: str) -> str:
    body = json.dumps({k: expected[k] for k in ("code", "shape", "colour")}, sort_keys=True)
    return hashlib.sha256((salt + body).encode()).hexdigest()


# Returns: The fixture's private expected answers.
def expected_of(where: Path) -> dict:
    return json.loads((where / "private" / "expected.json").read_text())


# ------------------------------------------------------------------ the comparison

# Compares the model's answer line with the fixture, field by field; a field
# is right only when it names the expected value and nothing it could be
# confused with.
# Returns: {"reported", "code", "shape", "colour", "all"}.
def compare(expected: dict, overall: str) -> dict:
    text = overall or ""

    # Returns: The value of name=... in the answer line, or "".
    def field(name: str) -> str:
        m = re.search(rf"\b{name}\s*=\s*([^;\n]*)", text, re.IGNORECASE)
        return m.group(1).strip() if m else ""

    got = {"code": field("code"), "shape": field("shape"),
           "colour": field("colour") or field("color")}
    code_ok = re.sub(r"[^A-Za-z0-9]", "", got["code"]).upper() == expected["code"]

    # Returns: True when value names want and no other entry of table.
    def named(value: str, table: dict, want: str) -> bool:
        words = _words(value)
        hits = {k for k, names in table.items() if words & set(names)}
        return hits == {want}

    shape_ok = named(got["shape"], SHAPES, expected["shape"])
    colour_ok = named(got["colour"], {k: v[1] for k, v in COLOURS.items()}, expected["colour"])
    return {"reported": got, "code": code_ok, "shape": shape_ok, "colour": colour_ok,
            "all": code_ok and shape_ok and colour_ok}


# ------------------------------------------------------------------ the call

# Screenshots the fixture page in Haskap's browser sandbox, then runs the
# visual inspector once on model (ChatGPT plan only, no image in the opening
# message, the closer-view tool over that screenshot), with records under
# where/run. An exception from the role is returned as error, not raised.
# Returns: The raw results for report().
# Side effects: Sets HASKAP_PLAN_MAX_REQUESTS and HASKAP_PLAN_RETRIES in this
#   process.
async def run_probe(model: str, where: Path, *, max_requests: int, seconds: int) -> dict:
    from harness.agents import sdk_stages
    from harness.agents.schemas import VisualInspectionOut
    from harness.config import ModelSpec, load_config
    from harness.models import Role
    from harness.record.observability import TraceLog, Tracer
    from harness.specialists import browser, inspection, launch
    from harness.subscription import policy

    os.environ["HASKAP_PLAN_MAX_REQUESTS"] = str(max_requests)
    os.environ["HASKAP_PLAN_RETRIES"] = "0"
    run_root = where / "run"
    run_root.mkdir(parents=True, exist_ok=True)
    config = load_config(CONFIG).model_copy(update={
        "runs_root": run_root, "role_timeout_seconds": seconds, "max_iterations_per_agent": max_requests})
    spec = ModelSpec(model=f"openai/{model}", api_key_env="OPENAI_API_KEY")
    # The visual inspector's chain: the model on the ChatGPT plan, nothing behind it.
    policy.BILLING.set(policy.RunBilling.from_definition({"parameters": {"agents": {"visual-inspector": {
        "profile": "visual-inspector", "parent": None, "edited": False,
        "chain": [{"route": "chatgpt", "model": spec.model}]}}}}, run_root))
    art = run_root / "inspection"
    work = Path(tempfile.mkdtemp(prefix="haskap-plan-probe-"))
    shutil.copytree(where / "app", work / "app")
    t0 = time.time()
    try:
        s = browser.session(work / "app", art, launch.from_command(APP), seconds=seconds, scale=inspection.CAPTURE_SCALE)
        try:
            s.request({"op": "viewport", "width": TILE[0], "height": TILE[1]})
            s.request({"op": "goto", "path": "/"})
            shot = s.request({"op": "screenshot", "name": "tile", "scale": "device",
                              "clip": {"x": 0, "y": 0, "width": TILE[0], "height": TILE[1]}})["screenshot"]
        finally:
            s.close()
    finally:
        shutil.rmtree(work, ignore_errors=True)
    capture = Path(shot["path"])
    size = inspection.scaled_copy(capture, capture.with_name(capture.stem + ".sent.png"), TILE)
    tiles = [{"id": shot["id"], "capture": str(capture), "size": list(size),
              "scale": inspection.CAPTURE_SCALE, "page_top": 0, "viewport": list(TILE)}]
    closer_dir = art / "closer"
    closer_dir.mkdir(parents=True, exist_ok=True)
    text = message(shot["id"], tuple(size))
    tracer = Tracer(TraceLog(run_root, "probe"))
    spans: list[dict] = []
    out, conv, error = None, None, None
    t1 = time.time()
    try:
        out, conv = await asyncio.wait_for(sdk_stages.run_traced_role(
            tracer=tracer, ledger=None, stage="inspection", role=Role.VISUAL_INSPECTOR, spec=spec,
            message=text, response_schema=VisualInspectionOut, config=config, config_path=CONFIG,
            round=1, usage_id="plan-probe", images=[], resume_dir=run_root / "plan",
            views={"tiles": tiles, "artifacts": str(closer_dir), "limit": CLOSER_VIEWS},
            identity=text + "\nPROBE " + where.name, hook_log=run_root / "hooks.jsonl",
            tool_sink=spans), timeout=seconds)
    except BaseException as exc:  # noqa: BLE001 - one attempt: the error is the result
        error = exc
        conv = getattr(exc, "conversation", None)
    model_seconds = time.time() - t1
    record = next((json.loads(p.read_text()) for p in (run_root / "plan").glob("*/plan.json")), {})
    return {"out": out, "conv": conv, "error": error, "record": record, "spans": spans,
            "text": text, "tile": tiles[0], "closer_dir": closer_dir, "run_root": run_root,
            "seconds": {"capture": round(t1 - t0, 1), "model": round(model_seconds, 1)}}


# Returns: Digests of every image in a value (data URLs, MCP image blocks).
def _images_in(value) -> list[str]:
    out = []
    if isinstance(value, dict):
        url = value.get("image_url") or value.get("url") or ""
        if isinstance(url, str) and url.startswith("data:") and ";base64," in url:
            out.append(hashlib.sha256(base64.b64decode(url.split(",", 1)[1])).hexdigest())
        elif value.get("type") == "image" and isinstance(value.get("data"), str):
            out.append(hashlib.sha256(base64.b64decode(value["data"])).hexdigest())
        for v in value.values():
            out += _images_in(v)
    elif isinstance(value, list):
        for v in value:
            out += _images_in(v)
    return out


# Returns: The text in a value, without image data.
def _texts_in(value) -> list[str]:
    if isinstance(value, dict):
        return [t for k, v in value.items() if k not in ("data", "image_url", "url")
                for t in _texts_in(v)]
    if isinstance(value, list):
        return [t for v in value for t in _texts_in(v)]
    return [value] if isinstance(value, str) else []


# Returns: The probe's four answers, each from records: whether the model
#   asked for the tool, whether Haskap served it through the runtime's sandbox
#   and its own MCP server, whether the returned image reached a later
#   request, and whether the answer matches the fixture.
# Side effects: Checks every supplied text for the answers again and writes
#   them to where/supplied-texts.json.
def report(model: str, where: Path, ran: dict, *, max_requests: int, seconds: int) -> dict:
    from harness.subscription import classify

    rec, conv, err = ran["record"], ran["conv"], ran["error"]
    items = list(getattr(conv, "items", None) or rec.get("items") or [])
    usage = dict(getattr(conv, "usage", None) or rec.get("usage") or {})
    per_request = list(getattr(conv, "request_usage", None) or rec.get("request_usage") or [])
    runtime = dict(getattr(conv, "runtime", None) or rec.get("runtime") or {})
    served = list(getattr(conv, "tool_calls", None) or rec.get("tool_calls") or [])
    codex_calls = [i for i in items if i.get("type") == "mcpToolCall"]
    tool_spans = [s for s in ran["spans"] if s.get("tool_name") not in ("message", None)]
    try:
        closer = json.loads((ran["closer_dir"] / "closer_views.json").read_text())
    except (OSError, ValueError):
        closer = []
    hooks = (ran["run_root"] / "hooks.jsonl")
    hook_lines = hooks.read_text().splitlines() if hooks.exists() else []
    failure = getattr(err, "failure", None)

    # 1. Did the model ask for the tool?
    invoked = {"result": "yes" if codex_calls else "no",
               "calls": [{"server": c.get("server"), "tool": c.get("tool"), "status": c.get("status"),
                          "arguments": c.get("arguments"), "call_id": c.get("id")} for c in codex_calls]}
    # 2. Did Haskap run it, through the runtime's MCP server and its own tool server?
    served_ids = {c.get("call_id") for c in served}
    span_ids = {(s.get("attributes") or {}).get("harness.tool.call_id") for s in tool_spans}
    matched = [c.get("id") for c in codex_calls if c.get("id") in served_ids]
    through = bool(codex_calls) and runtime.get("sandbox") == "bwrap" \
        and set(runtime.get("mcp_servers") or {}) == {"haskap"} and bool(served) \
        and all(not c.get("blocked") and not c.get("error") for c in served) and len(closer) >= 1
    boundary = {
        "result": "yes" if through else "no" if not served else "partly",
        "runtime_sandbox": runtime.get("sandbox"), "runtime_writable": runtime.get("writable"),
        "mcp_servers_the_runtime_started": runtime.get("mcp_servers"),
        "mcp_command": runtime.get("mcp_command"),
        "haskap_tool_server_calls": [{k: c.get(k) for k in ("tool", "call_id", "blocked", "error")}
                                     for c in served],
        "runtime_call_ids_served_by_haskap": matched,
        "trace_tool_spans": [{"tool": s.get("tool_name"), "output": (s.get("tool_output") or "")[:200],
                              "call_id": (s.get("attributes") or {}).get("harness.tool.call_id")}
                             for s in tool_spans],
        "trace_spans_with_runtime_call_ids": sorted(i for i in span_ids if i in {c.get("id") for c in codex_calls}),
        "closer_views_made": [{k: c.get(k) for k in ("id", "of", "region", "size")} for c in closer],
        "path_guard_records": len(hook_lines),
    }
    # 3. Did the image Haskap returned go back to the model?
    returned = [r for c in served for r in (c.get("returned") or []) if r.get("type") == "image"]
    in_codex = [h for c in codex_calls for h in _images_in(c.get("result"))]
    after = 0
    if codex_calls:
        # Requests the runtime reported after the first tool call completed.
        after = max(0, int(usage.get("requests", 0)) - 1)
    ins = [int(r.get("inputTokens") or 0) for r in per_request]
    same = sorted(set(in_codex) & {r["sha256"] for r in returned})
    reached = {
        "result": ("yes" if returned and same and after
                   else "no tool image was returned" if not returned
                   else "no request followed the tool call" if not after
                   else "partly: a request followed, but the runtime's record holds no copy of the image"),
        "images_haskap_returned": [{k: r[k] for k in ("sha256", "bytes", "mime")} for r in returned],
        "same_image_in_the_runtime_record": same,
        "requests_after_the_tool_call": after,
        "input_tokens_by_request": ins,
        "input_token_change_after_the_tool_call": (ins[1] - ins[0]) if len(ins) >= 2 else None,
        "note": ("The runtime sends request bodies to OpenAI itself; they are not recorded. "
                 "Shown here: the runtime recorded the same image Haskap's tool returned, and a "
                 "request followed it. The input token counts are the service's own. Whether the "
                 "image was read is question 4."),
    }
    # 4. Did the model read what only the image holds?
    exp = expected_of(where)
    overall = getattr(ran["out"], "overall", "") if ran["out"] is not None else ""
    cmp = compare(exp, overall) if overall else {"reported": {}, "all": False}
    extracted = {"result": "correct" if cmp.get("all") else "no answer" if not overall else "incorrect",
                 "reported": overall, "fields": {k: cmp.get(k) for k in ("code", "shape", "colour")},
                 "expected": {k: exp[k] for k in ("code", "shape", "colour")},
                 "commitment_matches": commitment(exp, exp["salt"]) == json.loads(
                     (where / "plan.json").read_text())["fixture"]["commitment"]
                 if (where / "plan.json").exists() else None}
    texts = supplied_texts(ran["tile"]["id"], tuple(ran["tile"]["size"]))
    texts["message"] = ran["text"]
    for i, s in enumerate(tool_spans):
        texts[f"tool_result_{i + 1}"] = s.get("tool_output") or ""
    (where / "supplied-texts.json").write_text(json.dumps(texts, indent=1))
    return {
        "model": model, "seconds": ran["seconds"],
        "1_model_invoked_the_tool": invoked,
        "2_haskap_executed_it_through_the_intended_boundary": boundary,
        "3_the_image_reached_the_next_request": reached,
        "4_the_model_extracted_the_image_only_information": extracted,
        "leak_check": {"texts_checked": sorted(texts), "answers_found_in": leaks(exp, texts)},
        "plan_usage": {"requests": int(usage.get("requests", 0)), "request_bound": max_requests,
                       "seconds_bound": seconds, "input_tokens": int(usage.get("input", 0)),
                       "cached_tokens": int(usage.get("cached", 0)),
                       "output_tokens": int(usage.get("output", 0))},
        "limits_and_billing": {"limit_or_failure": getattr(failure, "kind", None) or (
            str(err)[:300] if err else None), "api_requests": 0, "api_keys_loaded": False,
            "billing_transitions": [], "limited": getattr(failure, "kind", "") in classify.PAUSES},
        "not_shown": NOT_SHOWN, "records": str(where),
    }


# ------------------------------------------------------------------ stand-in

# Replaces OpenAI with local stand-ins: a signed-in account and a model that
# fetches the tile, then answers. The stand-in cannot read pictures: its
# answer is the fixture's, handed to it out of band, so the rehearsal checks
# the transport and the comparison, not reading.
# Returns: The stand-ins and their temporary directory.
# Side effects: Isolates this process under that directory
#   (harness.runtime.isolation.isolate_process), then sets the environment to the
#   stand-ins and local-only mode; the stand-in authorization signs the account in.
def stand_in(where_holder: dict) -> dict:
    from tests.support.plan_standin import fill
    from tests.support.standin_openai_auth import OpenAIAuth
    from tests.support.standin_responses import Responses, call, text

    tmp = Path(tempfile.mkdtemp(prefix="haskap-plan-probe-standin-"))
    # Every Haskap place in tmp, a scratch root (not only the state folder).
    from harness.runtime.isolation import isolate_process

    isolate_process(tmp)
    auth = OpenAIAuth()

    # Returns: The stand-in model's next answer: a closer-view call first, then
    #   the fixture's answer line.
    def script(body, n):
        schema = ((body.get("text") or {}).get("format") or {}).get("schema") or {}
        done = any(it.get("type") == "function_call_output" for it in body.get("input", []))
        if not done:
            return call("haskap_closer_view", {"screenshot": "S1", "x": 0, "y": 0,
                                               "width": TILE[0], "height": TILE[1]},
                        namespace="mcp__haskap")
        exp = expected_of(where_holder["where"])
        line = f"code={exp['code']}; shape={exp['shape']}; colour={exp['colour']}"
        return text(json.dumps(fill({"findings": [], "looked_at": ["S1"], "overall": line}, schema)))

    api = Responses(script, models=("gpt-5.6-terra",))
    os.environ.update({"HASKAP_SUBSCRIPTIONS": str(tmp / "subs"), "XDG_STATE_HOME": str(tmp / "state"), "HASKAP_LAYOUT": "xdg",
                       "HASKAP_OPENAI_AUTH_BASE": auth.base, "HASKAP_OPENAI_API_BASE": api.base_url,
                       "HASKAP_LOCAL_ONLY": "1"})
    import urllib.request

    from harness.subscription import openai_signin

    a = openai_signin.Attempt()
    urllib.request.urlopen(a.authorize_url, timeout=10).read()
    return {"auth": auth, "api": api, "tmp": tmp}


# Returns: What only a stand-in can show: checks on the request bodies
#   themselves.
def rehearsal_checks(api, rep: dict, where: Path) -> dict:
    bodies = [r["body"] for r in api.requests if r["path"].rstrip("/").endswith("/responses")]
    exp = expected_of(where)
    first, rest = (bodies[0] if bodies else {}), bodies[1:]
    returned = {r["sha256"] for r in
                rep["3_the_image_reached_the_next_request"]["images_haskap_returned"]}
    outputs = [it for b in rest for it in b.get("input", []) if it.get("type") == "function_call_output"]
    sent = {h for o in outputs for h in _images_in(o)}
    text = "\n".join(t for b in bodies for t in _texts_in(b))
    return {"requests_to_the_stand_in": len(bodies),
            "images_in_the_first_request": len(_images_in(first)),
            "tool_result_images_in_later_requests": sorted(sent),
            "the_returned_image_is_in_the_next_request": bool(returned) and returned <= sent,
            "answers_in_any_request_text": leaks(exp, {"requests": text}),
            "note": "the stand-in's answer is the fixture's, given to it out of band"}


# ------------------------------------------------------------------ main

# Removes every variable whose name ends in _API_KEY from this process.
# Returns: Their names.
def _drop_api_keys() -> list[str]:
    gone = [n for n in os.environ if n.upper().endswith("_API_KEY")]
    for n in gone:
        del os.environ[n]
    return gone


# Returns: What the probe will send and its bounds, saved as plan.json; a live
#   --start refuses to run when its model or bounds differ.
def live_plan(model: str, why: list[str], fixture: dict, args) -> dict:
    from harness.runtime import toolchains
    from harness.subscription import store

    pub = store.public("openai")
    rt = toolchains.codex()
    texts = supplied_texts()
    tool = json.loads(texts["tool_listing"])
    return {
        "check": "one tool-fetched image read back, Subscription only",
        "account": {k: pub.get(k) for k in ("auth_state", "models", "limit")},
        "model": model or None, "model_problem": why or None,
        "runtime": f"Codex {rt['version']}" if rt else "not installed (./setup.sh install codex)",
        "role": "visual_inspector (its own instructions, tools and answer schema)",
        "bounds": {"model_requests_at_most": args.max_requests, "seconds_at_most": args.seconds,
                   "attempts": 1, "retries": 0, "closer_views_at_most": CLOSER_VIEWS},
        "api_keys": "not used: none loaded, no proxy, no fallback; Subscription only",
        "fixture": fixture,
        "page": {"address": "http://127.0.0.1:8000/", "tile": "S1", "tile_size": list(TILE),
                 "html": page_html()},
        "images_in_the_opening_message": 0,
        "opening_message": texts["message"],
        "instructions": {"role": "visual_inspector",
                         "sha256": hashlib.sha256(texts["instructions"].encode()).hexdigest(),
                         "chars": len(texts["instructions"])},
        "tools_offered": [{"name": tool["name"], "description": tool["description"]}],
        "answer": "VisualInspectionOut as a strict structured output; the line in overall",
        "expected_requests": "2: the fetch, then the answer; 3 or 4 if it asks for a closer view "
                             "or has to be asked for the answer in its form",
        "publication": "none: nothing is changed, committed or published",
    }


# Runs --plan or --stand-in (each makes a new fixture and its plan) or --start
# (on the fixture --plan made: --fixture, or the latest without a report). A
# live probe is refused when this process is local-only or an earlier one left
# its started.json marker (unless --again), and when the model or bounds
# differ from the plan.
# Returns: 0 when the answer matches the fixture (or, for --plan, when a model
#   can be used); 1 otherwise or when the plan differs; 2 when refused.
def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--plan", action="store_true")
    ap.add_argument("--stand-in", action="store_true")
    ap.add_argument("--start", action="store_true", help="the live probe, on your ChatGPT plan")
    ap.add_argument("--again", action="store_true", help="allow a second live probe")
    ap.add_argument("--fixture", default="", help="the directory --plan made (default: the latest)")
    ap.add_argument("--model", default="", help="a vision model OpenAI lists for the account")
    ap.add_argument("--max-requests", type=int, default=4)
    ap.add_argument("--seconds", type=int, default=120)
    args = ap.parse_args()
    if sum([args.plan, args.stand_in, args.start]) != 1:
        ap.error("choose one of --plan, --stand-in, --start")
    if not 2 <= args.max_requests <= 6 or not 30 <= args.seconds <= 300:
        ap.error("--max-requests 2-6, --seconds 30-300")
    gone = _drop_api_keys()
    holder: dict = {}
    standins = stand_in(holder) if args.stand_in else None
    if args.start and os.environ.get("HASKAP_LOCAL_ONLY") == "1":
        print("refusing: this process only reaches local stand-ins (HASKAP_LOCAL_ONLY=1)",
              file=sys.stderr)
        return 2
    from scripts.plan_check import choose_model

    model, why = choose_model(args.model)
    marker = state_dir() / "started.json"
    if args.start:
        prepared = sorted(p for p in state_dir().glob("*") if (p / "plan.json").exists()
                          and not (p / "report.json").exists())
        where = Path(args.fixture) if args.fixture else (prepared[-1] if prepared else None)
        if where is None or not (where / "plan.json").exists():
            print("not starting: no prepared fixture; run --plan first", file=sys.stderr)
            return 1
        if marker.exists() and not args.again:
            print(f"not starting: a live probe already ran ({marker}); pass --again for another",
                  file=sys.stderr)
            return 2
        shown = json.loads((where / "plan.json").read_text())
        if shown.get("model") != model or shown["bounds"]["model_requests_at_most"] != args.max_requests \
                or shown["bounds"]["seconds_at_most"] != args.seconds:
            print("not starting: the model or bounds differ from the plan shown", file=sys.stderr)
            return 1
    else:
        where = state_dir() / time.strftime("%Y%m%d-%H%M%S")
        holder["where"] = where
        fixture = make_fixture(where)
        p = live_plan(model, why, fixture, args)
        if gone:
            p["api_keys"] += f"; removed from this process: {', '.join(sorted(gone))}"
        (where / "plan.json").write_text(json.dumps(p, indent=1))
        print(json.dumps(p, indent=1))
        if fixture["leaks"]:
            print("not usable: " + "; ".join(fixture["leaks"]), file=sys.stderr)
            return 1
        if args.plan:
            return 0 if model else 1
    if not model:
        print("not starting: " + "; ".join(why), file=sys.stderr)
        return 1
    if args.start:
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(json.dumps({"at": time.time(), "records": str(where), "model": model}))
    ran = asyncio.run(run_probe(model, where, max_requests=args.max_requests, seconds=args.seconds))
    rep = report(model, where, ran, max_requests=args.max_requests, seconds=args.seconds)
    rep["mode"] = "stand-in (no OpenAI)" if args.stand_in else "live (your ChatGPT plan)"
    if standins is not None:
        rep["stand_in"] = rehearsal_checks(standins["api"], rep, where)
        standins["api"].close()
        standins["auth"].close()
    (where / "report.json").write_text(json.dumps(rep, indent=1, default=str))
    print(json.dumps(rep, indent=1, default=str))
    return 0 if rep["4_the_model_extracted_the_image_only_information"]["result"] == "correct" else 1


if __name__ == "__main__":
    raise SystemExit(main())
