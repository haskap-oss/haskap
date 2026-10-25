# tests/research_vision/test_long_page_inspection.py
# Purpose: Checks that a long page is inspected so that a small defect near its bottom
#   is readable: tiles, an overview, a closer view, and a record of what was shown.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The page is taller than five screens, with a small red label near the bottom
# and nothing else red. It goes through the real visual inspection: a headless
# Chrome in its network-less sandbox captures it, run_traced_role runs the
# inspector through the SDK and the egress proxy, and a local recorder stands
# where the provider would be. The test reads the images that left the machine:
# the label is at full size in the tile that covers it, too small to read in the
# overview, and about twice as large in the closer view the inspector asked for.

from __future__ import annotations

import asyncio
import base64
import io
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.specialists import inspection, launch
from tests.support.model_recorder import Recorder, Reply

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config" / "pipeline.yaml"
DEFECT_TOP, DEFECT_LEFT = 3850, 1100

PAGE = """<!doctype html><html><head><meta charset="utf-8"><title>Orders</title>
<style>body{margin:0;font:16px sans-serif;background:#fff;color:#222}
#page{position:relative;height:%dpx;overflow:hidden}
section{box-sizing:border-box;height:700px;border-bottom:1px solid #ddd;padding:20px}
#total{position:absolute;top:%dpx;left:%dpx;font-size:11px;color:#d00000}</style></head>
<body><div id="page">%s<div id="total">Total: NaN</div></div></body></html>"""


# Returns: The HTML of a page height pixels tall with the red label at DEFECT_TOP,
#   DEFECT_LEFT.
def _page(height: int) -> str:
    rows = "".join(f"<section><h2>Section {i}</h2><p>Ordinary text, dark on white.</p></section>"
                   for i in range(height // 700))
    return PAGE % (height, DEFECT_TOP, DEFECT_LEFT, rows)


# ------------------------------------------------------------------ the plan

# A 4000-pixel page is planned as six overlapping tiles plus an overview, and a
# one-screen page needs no overview.
def test_tiles_overlap_and_cover_the_page_within_the_limits():
    [vp] = inspection.plan([(1280, 800, 4000)])
    assert [(t.top, t.bottom) for t in vp.tiles] == [(0, 800), (720, 1520), (1440, 2240),
                                                      (2160, 2960), (2880, 3680), (3600, 4000)]
    assert vp.overlap == 80 and vp.overview and vp.not_inspected == []
    assert inspection.plan([(1280, 800, 800)])[0].overview is False, "one screen needs no overview"


# Pages past the image limit stay within it and record the part from the last tile's
# bottom to the end as not inspected.
def test_a_page_past_the_limits_records_what_was_not_inspected():
    plans = inspection.plan([(1280, 800, 30000), (390, 844, 30000), (768, 1024, 30000)])
    assert sum(len(p.tiles) for p in plans) + sum(p.overview for p in plans) <= inspection.MAX_IMAGES
    for p in plans:
        assert p.not_inspected and p.not_inspected[0][1] == 30000
        assert p.not_inspected[0][0] == p.tiles[-1].bottom


# A closer-view region is clamped to its tile, and one too small or outside the tile is
# refused with the reason.
def test_a_closer_view_region_is_clamped_to_its_tile():
    assert inspection.region(1200, 760, 200, 100, (1280, 800)) == (1200, 760, 80, 40)
    assert "at least" in inspection.region(10, 10, 8, 8, (1280, 800))
    assert "outside" in inspection.region(1270, 10, 200, 200, (1280, 800))


# ------------------------------------------------------------------ the journey

# Returns: The bounding box of a PNG's red pixels, or None when it has none.
def _red_box(png: bytes) -> tuple[int, int, int, int] | None:
    from PIL import Image

    im = Image.open(io.BytesIO(png)).convert("RGB")
    w, h = im.size
    px = im.load()
    xs, ys = [], []
    for y in range(h):
        for x in range(w):
            r, g, b = px[x, y]
            if r > 150 and g < 90 and b < 90:
                xs.append(x)
                ys.append(y)
    return (min(xs), min(ys), max(xs) + 1, max(ys) + 1) if xs else None


# Returns: The decoded bytes of every Anthropic image block or OpenAI input_image in
#   value.
def _images(value) -> list[bytes]:
    out = []
    if isinstance(value, dict):
        if value.get("type") == "image" and isinstance(value.get("source"), dict):
            out.append(base64.b64decode(value["source"]["data"]))
        elif value.get("type") == "input_image":
            out.append(base64.b64decode(value["image_url"].split(",", 1)[1]))
        else:
            for v in value.values():
                out += _images(v)
    elif isinstance(value, list):
        for v in value:
            out += _images(v)
    return out


# Scripted inspector: asks for one closer view of the tile covering the label, then
#   answers with one finding on that view.
class Inspector:
    # Returns: The recorder's reply for one request: no-role text, the closer-view call,
    #   or the finish answer.
    def __call__(self, req) -> Reply:
        if "You are the visual inspector" not in req.system:
            return Reply(text="no role")
        text = "\n".join(req.user)
        if req.tool_results == 0:
            tiles = re.findall(r"- (S\d+): tile at 1280x800, page y (\d+)-(\d+)", text)
            sid, top = next((s, int(a)) for s, a, b in tiles if int(a) <= DEFECT_TOP < int(b) - 30)
            return Reply("haskap_closer_view", {"screenshot": sid, "x": DEFECT_LEFT - 20,
                                                 "y": DEFECT_TOP - top - 15, "width": 160,
                                                 "height": 60})
        return Reply("finish", {"message": "done", "findings": [
            {"screenshot": "C1", "severity": "major", "finding": "The total reads NaN."}],
            "looked_at": [], "overall": "One defect."})


# Module-scoped fixture: the real visual inspection of the long page for an Anthropic
# and an OpenAI model against the recorder.
# Returns: For each model, the inspection result and the requests the recorder received.
# Errors: Skips when the browser roles cannot run here (through _need_browser).
@pytest.fixture(scope="module")
def inspected(tmp_path_factory):
    from tests.planning.test_specialists import _need_browser

    _need_browser()
    from harness.agents.sdk_stages import run_traced_role
    from harness.config import load_config
    from harness.runtime import credentials
    from harness.runtime import proxy as proxy_mod
    from harness.specialists import runners
    from harness.workflow import v4

    tmp = tmp_path_factory.mktemp("longpage")
    app = tmp / "app"
    app.mkdir()
    (app / "index.html").write_text(_page(4000))
    config = load_config(CONFIG).model_copy(update={"runs_root": tmp / "runs"})
    rec = Recorder(Inspector())
    mp = pytest.MonkeyPatch()
    mp.setitem(proxy_mod.UPSTREAM, "anthropic", rec.url)
    mp.setitem(proxy_mod.UPSTREAM, "openai", rec.url + "/v1")
    mp.setitem(credentials._SECRETS, "ANTHROPIC_API_KEY", "sk-recorder-not-a-key")
    mp.setitem(credentials._SECRETS, "OPENAI_API_KEY", "sk-recorder-not-a-key")
    results = {}
    try:
        for model in ("anthropic/claude-sonnet-5", "openai/gpt-5.6-terra"):
            n = len(rec.requests)
            run_dir = tmp / "runs" / model.replace("/", "_")
            specialist = SimpleNamespace(profile=SimpleNamespace(ref="visual-inspector@1"),
                                         model=v4.spec_for(model, "visual_inspector", CONFIG),
                                         timeout_seconds=600)

            # Runs a traced role with no tracer or ledger.
            # Returns: The result of run_traced_role.
            async def traced(**kw):
                return await run_traced_role(tracer=None, ledger=None, **kw)

            # Runs the visual inspection for one model inside the egress proxy.
            # Returns: The inspection result.
            async def go(run_dir=run_dir, specialist=specialist):
                with proxy_mod.egress(runs_root=run_dir.parent, run_id=run_dir.name):
                    return await runners.visual_inspection(
                        traced=traced, ticket=SimpleNamespace(
                            id="T-1", problem="Show the order total.", definition_of_done="1. It shows.",
                            expected_files=[], new_files=[], new_symbols=[], external_names=[]),
                        candidate_id=None, revision="0" * 40, app_dir=app, run_dir=run_dir,
                        specialist=specialist, app=launch.resolve(app, None, base=True),
                        viewports=[(1280, 800)], config=config, config_path=CONFIG, round_no=1)

            results[model] = {"result": asyncio.run(go()), "requests": rec.requests[n:]}
        yield results
    finally:
        mp.undo()
        rec.close()


MODELS = ["anthropic/claude-sonnet-5", "openai/gpt-5.6-terra"]


# The tile covering the label is sent at one pixel per page pixel with the label
# readable at its place, while in the overview it is too small to read.
@pytest.mark.browser
@pytest.mark.parametrize("model", MODELS)
def test_the_defect_is_readable_in_the_tile_that_covers_it(inspected, model):
    got = inspected[model]
    first = got["requests"][0]
    images = _images(first.body.get("messages") or first.body.get("input"))
    shots = got["result"].screenshots
    assert len(images) == len(shots) <= inspection.MAX_IMAGES
    tile = next(s for s in shots if s["kind"] == "tile" and s["page"][0] <= DEFECT_TOP < s["page"][1] - 30)
    sent = images[shots.index(tile)]
    from PIL import Image

    assert Image.open(io.BytesIO(sent)).size == (1280, tile["page"][1] - tile["page"][0]), \
        "one image pixel per page pixel"
    box = _red_box(sent)
    assert box is not None, "the label is in the tile"
    x0, y0, _x1, y1 = box
    assert abs(x0 - DEFECT_LEFT) <= 4 and abs(y0 - (DEFECT_TOP - tile["page"][0])) <= 6
    assert y1 - y0 >= 7, f"the label is {y1 - y0} pixels tall in the tile: readable"
    # The overview shows the whole page, scaled to fit, where it is not.
    overview = next(s for s in shots if s["kind"] == "overview")
    small = _red_box(images[shots.index(overview)])
    assert small is None or small[3] - small[1] <= 4, "in the overview it is too small to read"


# The closer view the inspector asked for shows the label at 1.6 to 2.4 times its size
# in the tile, and the record names the tile it came from.
@pytest.mark.browser
@pytest.mark.parametrize("model", MODELS)
def test_a_closer_view_shows_it_at_twice_the_detail(inspected, model):
    got = inspected[model]
    assert len(got["requests"]) == 2
    first, second = got["requests"]
    before = len(_images(first.body.get("messages") or first.body.get("input")))
    after = _images(second.body.get("messages") or second.body.get("input"))
    view = after[before]
    box = _red_box(view)
    shots = got["result"].screenshots
    tile = next(s for s in shots if s["kind"] == "tile" and s["page"][0] <= DEFECT_TOP < s["page"][1] - 30)
    tbox = _red_box(_images(first.body.get("messages") or first.body.get("input"))[shots.index(tile)])
    assert box is not None and tbox is not None
    ratio = (box[3] - box[1]) / (tbox[3] - tbox[1])
    assert 1.6 <= ratio <= 2.4, f"closer view at {ratio:.2f} times the tile's size"
    [c] = got["result"].inspected["closer_views"]
    assert c["of"] == tile["id"] and c["page"][1] <= DEFECT_TOP <= c["page"][1] + c["page"][3]


# The record holds the page size, six tiles, the overview, the whole page inspected, the
# limits in force, and the finding on the closer view; the inspector was told every part
# is in a tile.
@pytest.mark.browser
@pytest.mark.parametrize("model", MODELS)
def test_what_was_inspected_is_on_the_record(inspected, model):
    r = inspected[model]["result"]
    [vp] = r.inspected["viewports"]
    assert vp["page"] == [1280, 4000] and vp["tiles"] == 6 and vp["overview"]
    assert vp["inspected"] == [[0, 4000]] and vp["not_inspected"] == []
    assert r.inspected["limits"] == {"max_images": 16, "max_tiles": 6, "max_closer_views": 4,
                                     "image_edge": 1568, "capture_scale": 2}
    assert [f["screenshot"] for f in r.findings] == ["C1"], "a finding may name its closer view"
    text = "\n".join(inspected[model]["requests"][0].user)
    assert "Every part of each page is in a tile." in text
    assert "haskap_closer_view" in text
