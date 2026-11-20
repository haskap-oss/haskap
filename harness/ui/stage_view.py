# harness/ui/stage_view.py
# Purpose: The voice call's stage frames: Haskap's ink layer (Excalidraw) and its slide decks (reveal.js), their fixed files and the policy they are served with, and the pinned tools' files from where harness.voice.stage installed them.
# Used by: harness.ui.server (GET /stage-frame/<file>), harness/ui/page/voice_call.js (the
#   frames it embeds), harness/ui/page/new_planner.js (a deck presented again from the chat),
#   tests/voice/.
#
# The frames hold no data and no session: the page posts them what to draw (the scene of an ink
# layer, the Markdown of a deck, the theme's colours) and they post back what changed. Each is
# served sandboxed (POLICY: an opaque origin, scripts only from these files, nothing loaded but
# this server's own files, no forms, no navigation of the page), embeddable by this server's page
# only. A tool's file is served only from the folder harness.voice.stage installed (each tarball
# checked by its pinned sha256), by its path inside the package, under lib/<package>/; nothing
# else of the disk. Because an opaque origin loads fonts and scripts as cross-origin requests,
# they are served with Access-Control-Allow-Origin: * (public library code and the frames' own
# fixed pages, nothing of the person's). The frames make no request of their own (connect-src
# 'none'): what a slide shows of the chat (a card's picture, the plan's graph) is posted to them
# by the page and shown from the frame's own blob: addresses.

from __future__ import annotations

import re
from pathlib import Path

FRAME = Path(__file__).resolve().parent / "stage_frame"
OWN = {"ink.html": "text/html; charset=utf-8", "ink.js": "text/javascript",
       "ink-pre.js": "text/javascript", "deck.html": "text/html; charset=utf-8",
       "deck.js": "text/javascript"}
TYPES = {".js": "text/javascript", ".css": "text/css", ".woff2": "font/woff2",
         ".woff": "font/woff", ".ttf": "font/ttf", ".json": "application/json",
         ".png": "image/png", ".svg": "image/svg+xml"}
POLICY = ("sandbox allow-scripts; default-src 'none'; script-src 'self'; "
          "style-src 'self' 'unsafe-inline'; font-src 'self'; img-src 'self' data: blob:; "
          "connect-src 'none'; worker-src 'none'; base-uri 'none'; form-action 'none'; "
          "frame-ancestors 'self'")
_LIB = re.compile(r"^lib/(excalidraw|react|react-dom|reveal)/([\w./-]{1,200})$")


# Returns: (bytes, content type) of frame file name, or None for a name not served (a tool's
#   file only while the tools are installed).
def frame_file(name: str) -> tuple[bytes, str] | None:
    if name in OWN:
        return (FRAME / name).read_bytes(), OWN[name]
    m = _LIB.match(name or "")
    if not m or ".." in m.group(2).split("/"):
        return None
    from harness.voice import stage

    home = stage.find()
    if home is None:
        return None
    base = (home / m.group(1)).resolve()
    path = (base / m.group(2)).resolve()
    ctype = TYPES.get(path.suffix)
    if ctype is None or not path.is_relative_to(base) or not path.is_file() \
            or path.is_symlink():
        return None
    return path.read_bytes(), ctype


__all__ = ("FRAME", "POLICY", "frame_file")
