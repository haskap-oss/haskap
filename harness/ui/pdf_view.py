# harness/ui/pdf_view.py
# Purpose: The PDF viewer frame of a run's PDF results: its fixed files, pdf.js 6.4.299 vendored
#   beside it (harness/ui/pdf_frame/pdfjs-6.4.299/) and pinned by sha256, and the policy it is
#   served with.
# Used by: harness.ui.server (GET /pdf-frame/<file>), harness/ui/page/results.js (the frame it
#   embeds), tests/ui/test_pdf_viewer.py.
#
# The frame holds no data and no session: the run page fetches the result (inside the run
# folder, digest checked: harness.ui.result_view.file_of) and posts its bytes to the frame, which
# draws its pages on canvases. It is served sandboxed (POLICY: an opaque origin, scripts only from
# these files, no worker, no request anywhere at all, no forms, no navigation of the page),
# embeddable by this server's page only. pdf.js's scripting sandbox is not vendored and no
# annotation layer is drawn, so a PDF's scripts never run and its links cannot be followed. The
# browser's own PDF viewer is not used: Chrome does not show a PDF in a sandboxed frame, and an
# unsandboxed one would be the app's own origin. A file is served only by its name in files() and
# only while its bytes have the sha256 its pin records (pdfjs-6.4.299/PINS.json); a changed file
# is not served. Because an opaque origin loads module scripts as cross-origin requests, the files
# are served with Access-Control-Allow-Origin: * (public library code and the frame's own fixed
# page, nothing of the person's).

from __future__ import annotations

import hashlib
import json
from functools import cache
from pathlib import Path

FRAME = Path(__file__).resolve().parent / "pdf_frame"
PDFJS = "pdfjs-6.4.299"
# The frame's own files, by name, and their content types.
OWN = {"index.html": "text/html; charset=utf-8", "viewer.js": "text/javascript"}
# The policy every frame file is served with: an opaque origin (sandbox without
# allow-same-origin), scripts from this server's frame files only, no worker (pdf.js parses on
# the frame's own thread), no request to anywhere (connect-src 'none': the PDF arrives as
# bytes), pictures only from data: and blob: addresses, no forms, no base, embeddable by this
# server's page only.
POLICY = ("sandbox allow-scripts; default-src 'none'; script-src 'self'; worker-src 'none'; "
          "style-src 'unsafe-inline'; img-src data: blob:; connect-src 'none'; "
          "base-uri 'none'; form-action 'none'; frame-ancestors 'self'")


# Returns: {name: (path, content type, sha256 or "" for the frame's own files)} of every file
#   the frame may be served: its own and the pinned pdf.js files.
@cache
def files() -> dict[str, tuple[Path, str, str]]:
    out = {name: (FRAME / name, ctype, "") for name, ctype in OWN.items()}
    pins = json.loads((FRAME / PDFJS / "PINS.json").read_text(encoding="utf-8"))
    for rel, pin in pins["files"].items():
        if not rel.endswith(".mjs"):
            # The licence is kept beside the code, not served.
            continue
        out[f"{PDFJS}/{rel}"] = (FRAME / PDFJS / rel, "text/javascript", str(pin["sha256"]))
    return out


# Bytes of pinned files already checked, by name.
_CHECKED: dict[str, bytes] = {}


# Returns: (bytes, content type) of frame file name, or None for a name not served or a pinned
#   file whose bytes are not the pinned ones.
def frame_file(name: str) -> tuple[bytes, str] | None:
    got = files().get(name)
    if got is None:
        return None
    path, ctype, sha = got
    if sha:
        if name not in _CHECKED:
            data = path.read_bytes()
            if hashlib.sha256(data).hexdigest() != sha:
                return None
            _CHECKED[name] = data
        return _CHECKED[name], ctype
    return path.read_bytes(), ctype


# Returns: The names of pinned files (the licence too) whose bytes are not the pinned ones ([]
#   when all are).
def altered() -> list[str]:
    pins = json.loads((FRAME / PDFJS / "PINS.json").read_text(encoding="utf-8"))
    return [rel for rel, pin in pins["files"].items()
            if hashlib.sha256((FRAME / PDFJS / rel).read_bytes()).hexdigest() != pin["sha256"]]


__all__ = ("FRAME", "PDFJS", "POLICY", "altered", "files", "frame_file")
