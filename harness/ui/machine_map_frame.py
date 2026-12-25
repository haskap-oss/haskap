# harness/ui/machine_map_frame.py
# Purpose: The frame Haskap's map of the machines is drawn in: Homelab Diagram's own editor
#   (harness.machines.map_app), its files as they were published, and what Haskap puts beside it
#   (machine_map_frame/frame.js and frame.css) to give it the map, the person's theme and their
#   language, and to show the drawing alone.
# Used by: harness.ui.server (GET /map-frame/<file>), harness/ui/page/machine_map.js,
#   tests/ui/test_machine_map_frame.py, tests/ui/test_machine_map_chrome.py.
#
# The editor's files are never changed. Its page is served with what its README asks of a site
# under a sub-path (the base address), with its scripts asked for as cross-origin ones (the frame
# has an origin of its own) and with Haskap's two files first. The frame holds no data and no
# session: the page posts it the map, and it posts back what was pressed. It is served sandboxed
# (POLICY: an opaque origin, only this server's own fixed files), embeddable by this server's page
# only, and reaches nothing outside.

from __future__ import annotations

import functools
import importlib.util
import json
import re
from pathlib import Path

from harness.paths import harness_root

AT = "/map-frame/"
FRAME = Path(__file__).resolve().parent / "machine_map_frame"
OWN = {"haskap/frame.js": "text/javascript", "haskap/frame.css": "text/css"}
TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript", ".css": "text/css", ".wasm": "application/wasm",
         ".dat": "application/octet-stream", ".json": "application/json", ".woff2": "font/woff2", ".png": "image/png",
         ".svg": "image/svg+xml", ".txt": "text/plain; charset=utf-8"}
POLICY = ("sandbox allow-scripts; default-src 'none'; script-src 'self' 'unsafe-inline' 'wasm-unsafe-eval'; "
          "style-src 'self' 'unsafe-inline'; font-src 'self'; img-src 'self' data:; connect-src 'self'; "
          "base-uri 'self'; form-action 'none'; frame-ancestors 'self'")


# Returns: The colours of the project's drawing and what each is for in a Haskap theme, as the
#   catalog entry of the same project has them (adapters/homelab_diagram_adapter/shim/theme.py).
@functools.cache
def _theme():
    path = harness_root() / "adapters" / "homelab_diagram_adapter" / "shim" / "theme.py"
    spec = importlib.util.spec_from_file_location("haskap_homelab_diagram_theme", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# Returns: Haskap's script for the frame, after the colours it works with.
def _script() -> str:
    t = _theme()
    return (f"const COLOURS = {json.dumps({'roles': t.ROLES, 'bright': t.BRIGHT})};\n"
            + (FRAME / "frame.js").read_text(encoding="utf-8"))


# Returns: The editor's page as it is served: its base address, its scripts asked for as
#   cross-origin ones, Haskap's files first.
def _page(html: str) -> str:
    html = re.sub("<script src=", "<script crossorigin src=", html)
    html = re.sub('<base href="/" />',
                  f'<base href="{AT}" />\n    <script crossorigin src="haskap/frame.js"></script>', html, count=1)
    return re.sub("</head>", '    <link rel="stylesheet" href="haskap/frame.css" />\n</head>', html, count=1)


# Returns: (bytes, content type) of frame file ``name`` ("" for the editor's page), or None for one
#   that is not served or while the editor is not installed.
def frame_file(name: str) -> tuple[bytes, str] | None:
    from harness.machines import map_app

    if name == "haskap/frame.js":
        return _script().encode("utf-8"), OWN[name]
    if name in OWN:
        return (FRAME / name.split("/", 1)[1]).read_bytes(), OWN[name]
    home = map_app.find()
    if home is None:
        return None
    home = home.resolve()
    path = (home / (name or "index.html")).resolve()
    ctype = TYPES.get(path.suffix)
    if ctype is None or not path.is_relative_to(home) or not path.is_file():
        return None
    if path == home / "index.html":
        return _page(path.read_text(encoding="utf-8")).encode("utf-8"), ctype
    return path.read_bytes(), ctype


__all__ = ("AT", "POLICY", "frame_file")
