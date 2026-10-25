# tests/support/graph_fit.py
# Purpose: How Fit works in the graph view (harness/ui/page/graph.js), for the browser tests that measure it.
# Used by: tests/ui/test_graph_view.py, tests/ui/test_graph_browser.py, tests/ui/test_graph_readable.py,
#   tests/ui/test_graph_overview.py, tests/ui/test_graph_language.py and 3 other test modules.
# Fit shows the whole graph when its smallest words are readable whole, else a readable part (its
# current workflow) with the overview (beside the drawing, or on a phone the line above it and its
# list of stages), whose "Whole graph" button shows the whole of it, small.

from __future__ import annotations

# The smallest size a graph's words have on screen after Fit (px): a desktop,
# and a phone-width view.
READ_PX = {"desktop": 9, "phone": 11}

# JS: the graph in `HOST` (an expression: its .g-host or what holds it)
# shown whole: Fit, and when Fit shows a readable part, the overview's
# "Whole graph" button (pressed even where it is not shown: a graph only a
# little larger than a readable view has no overview).
WHOLE = """
  { const fitIn = HOST, fitHost = fitIn.matches('.g-host') ? fitIn : fitIn.querySelector('.g-host');
    fitHost.querySelector('[id$=graph-fit]').click();
    if (fitHost.dataset.fit === 'readable') fitHost.querySelector('[id$=graph-whole]').click(); }
"""


# The JS that shows the graph in `host` (a JS expression) whole.
def whole(host: str) -> str:
    return WHOLE.replace("HOST", host)
