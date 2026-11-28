# tests/ui/test_native_open_ui.py
# Purpose: Checks that the page opens new tabs with the browser's own window.open (kept as
#   window.nativeOpen), never through the page's router: index.html declares a global
#   open(kind, id, tab, opts), which takes the name window.open, so a call of window.open there
#   switches the view to a junk hash instead of opening a tab (an account's sign-in, a pull
#   request's "Show me", a live preview).
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
UI_DIR = ROOT / "harness" / "ui"


def _sources():
    yield UI_DIR / "index.html"
    yield from sorted((UI_DIR / "page").glob("*.js"))


def test_no_page_script_calls_window_open():
    bad = []
    for f in _sources():
        for n, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
            if re.search(r"\bwindow\.open\s*\(", line):
                bad.append(f"{f.relative_to(ROOT)}:{n}: {line.strip()}")
    assert not bad, "use window.nativeOpen (window.open is the page's router):\n" + "\n".join(bad)


# The browser's own window.open is kept, bound (same arguments, same returned window), in a
# script of its own before the one that declares the router (a function declaration is hoisted
# to the start of its script, so kept in the same script it would already be the router).
def test_the_native_open_is_kept_before_the_router_is_declared():
    html = (UI_DIR / "index.html").read_text(encoding="utf-8")
    keep = html.index("window.nativeOpen = window.open.bind(window);")
    router = html.index("function open(kind, id, tab, opts)")
    assert keep < router
    assert "</script>" in html[keep:router]
