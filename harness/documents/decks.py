# harness/documents/decks.py
# Purpose: Slide previews of a deck (a "deck" result, .pptx): each slide drawn as a picture
#   with its text, by Haskap's light preview (deck_preview.py) run confined and bounded.
# Used by: harness.ui.result_view (the run page's slide viewer), harness.checks.review (the
#   other-family reviewer is shown the slides), tests/documents/test_deck_preview.py.
#
# No pinned program among Haskap's toolchains draws a PowerPoint deck (LibreOffice is not one
# of them), so the preview is Haskap's own, with the standard library only: it shows each
# slide's layout, colours, shapes, PNG pictures and words, not PowerPoint's exact rendering
# (deck_preview.py says what it leaves out). A deck is untrusted: it is read by one new
# process tree as the documents driver is (harness.documents.confined: Landlock, writing only
# the folder the pictures go to; no network; its own CPU, memory and file limits; a wall
# time), never in Haskap's own process.

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
RESULT_MARK = "HASKAP_DECK_RESULT "
# What the preview of one deck may use.
WIDTH = 960
MAX_SLIDES = 60
# The answer saved beside a deck's pictures, so a preview is made once per deck version.
ANSWER = "slides.json"


def _limits():
    from harness.runtime.confined_driver import Limits

    return Limits(cpu_seconds=240, memory_mb=1536, wall_seconds=300.0, output_bytes=400_000,
                  file_mb=32)


# Returns: The preview driver (deck_preview.py with the chart module's raster and stroke font
#   beside it) on Haskap's own interpreter, with no site packages.
def driver():
    from harness.runtime import confined_driver as confined

    return confined.Driver(files=((HERE / "deck_preview.py", "haskap_deck_preview.py"),
                                  (HERE / "charts.py", "haskap_doc_charts.py")),
                           python=Path(sys.executable), flags=("-I", "-S", "-B"), shown=(),
                           mark=RESULT_MARK, name="deck")


# Returns: The sha256 of a file.
def digest(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


# Draws each slide of the deck at ``pptx`` into ``out`` (slide-NN.png), confined.
# Returns: {"ok": True, "slides": [{"n", "file", "text"}], "count", "width", "height",
#   "sha256"} (count is every slide the deck has; slides the ones drawn), saved as
#   out/slides.json; or {"ok": False, "error"}. A preview already made for this deck version
#   (the same sha256) is read back, not made again.
def preview(pptx: Path, out: Path, *, max_slides: int = MAX_SLIDES) -> dict:
    from harness.runtime import confined_driver as confined

    pptx, out = Path(pptx).resolve(), Path(out)
    sha = digest(pptx)
    saved = out / ANSWER
    if saved.is_file():
        try:
            got = json.loads(saved.read_text(encoding="utf-8"))
            if got.get("sha256") == sha and all((out / s["file"]).is_file()
                                                for s in got.get("slides") or []):
                return got
        except (OSError, ValueError, KeyError, TypeError):
            pass
    out.mkdir(parents=True, exist_ok=True)
    try:
        got = confined.request({"path": str(pptx), "out": str(out.resolve()), "width": WIDTH,
                                "max_slides": max_slides},
                               cwd=out, writable=[out], readable=[pptx.parent],
                               limits=_limits(), driver=driver())
    except confined.Unavailable as exc:
        return {"ok": False, "error": f"Slide pictures cannot be drawn here: {exc}"}
    if not got.get("ok"):
        return {"ok": False, "error": str(got.get("error") or "It could not be drawn.")}
    slides = [s for s in got.get("slides") or []
              if isinstance(s, dict) and isinstance(s.get("file"), str)
              and s["file"].startswith("slide-") and s["file"].endswith(".png")
              and "/" not in s["file"] and (out / s["file"]).is_file()]
    answer = {"ok": True, "slides": slides, "count": int(got.get("count") or len(slides)),
              "width": got.get("width"), "height": got.get("height"), "sha256": sha}
    saved.write_text(json.dumps(answer), encoding="utf-8")
    return answer
