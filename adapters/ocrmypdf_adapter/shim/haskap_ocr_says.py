# adapters/ocrmypdf_adapter/shim/haskap_ocr_says.py
# Purpose: A plugin of OCRmyPDF's own (its --plugin) that prints one line as each part of its work
#   begins or is done, for the steps of its graph (its manifest's signals): it reads the PDF, turns
#   and straightens a page, reads its words, lays them on the page, finishes the file, checks it.
#   It changes nothing: each hook returns None, so OCRmyPDF goes on with its own, and the two of
#   its classes that have no hook are called as they are.
# Used by: adapters/ocrmypdf_adapter/runner.py (each run). Runs in the jail, in OCRmyPDF.

from __future__ import annotations

import functools
import sys
import threading

from ocrmypdf import hookimpl
from ocrmypdf._graft import OcrGrafter
from ocrmypdf._metadata import PikepdfProgress

# A run sends Haskap at most 2000 of its lines: past these many, a page is no longer named, so
# the steps after the last page are always said.
PAGE_LINES = 1500
_said = {"n": 0}
_lock = threading.Lock()


# Effect: One line of what it is at.
def _say(words: str) -> None:
    print(f"Haskap: {words}", file=sys.stderr, flush=True)


# Effect: One line of what it is at with a page, up to PAGE_LINES of them.
def _say_page(words: str) -> None:
    with _lock:
        _said["n"] += 1
        if _said["n"] > PAGE_LINES:
            return
    _say(words)


# Its first look at the task, just before it opens the PDF.
@hookimpl
def check_options(options) -> None:
    _say("reading the PDF")


# The page as its OCR engine sees it: turned and straightened by then, when it was asked to.
@hookimpl
def filter_ocr_image(page, image) -> None:
    n = page.pageno + 1
    if page.options.rotate_pages:
        _say_page(f"page {n} is the right way up")
    if page.options.deskew:
        _say_page(f"page {n} is straightened")
    _say_page(f"reading the words of page {n}")


# Effect: ``cls``'s method ``name`` says a line (``words``: from its arguments, or "") as it begins,
#   or, with ``after``, once it is done; once a process, however often OCRmyPDF loads this file.
def _says(cls, name: str, words, say=_say, after: bool = False) -> None:
    real = getattr(cls, name)
    if getattr(real, "says", False):
        return

    @functools.wraps(real)
    def saying(self, *args, **kwargs):
        line = words(*args, **kwargs)
        if line and not after:
            say(line)
        got = real(self, *args, **kwargs)
        if line and after:
            say(line)
        return got

    saying.says = True
    setattr(cls, name, saying)


_says(OcrGrafter, "graft_page", lambda **k: f"laying the words on page {k['pageno'] + 1}",
      say=_say_page)
_says(OcrGrafter, "finalize", lambda: "finishing the file", after=True)
_says(PikepdfProgress, "__init__", lambda *a, desc="", **k: (
    "checking the new PDF" if desc == "Checking output" else ""))
