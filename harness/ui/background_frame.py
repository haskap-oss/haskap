# harness/ui/background_frame.py
# Purpose: The files the page's background needs from this server: the sealed frame a background
#   of the person's own code runs in (background_frame/index.html), and the shared noise
#   functions every background shader is given (stegu/webgl-noise's noise3D.glsl, vendored
#   beside it and pinned by sha256, its source pinned unmodified in system_upstream/webgl-noise).
# Used by: harness.ui.server (GET /background-frame/<file>), harness/ui/page/ambient_background.js,
#   tests/ui/test_background_frame.py.
#
# The frame holds no data and no session: the page posts it the person's code. It is served
# sandboxed (POLICY: an opaque origin, scripts only, nothing fetched from anywhere: no network),
# embeddable by this server's page only. A pinned file is served only while its bytes have the
# sha256 its pin records (webgl-noise-22434e0/PINS.json); a changed file is not served.

from __future__ import annotations

import hashlib
import json
from functools import cache
from pathlib import Path

FRAME = Path(__file__).resolve().parent / "background_frame"
NOISE = "webgl-noise-22434e0"
OWN = {"index.html": "text/html; charset=utf-8"}
# The sealed frame's policy: no request leaves it (default-src 'none', nothing but data: and
# blob: addresses), its own inline code and the person's run inside an opaque origin.
POLICY = ("sandbox allow-scripts; default-src 'none'; "
          "script-src 'unsafe-inline' 'unsafe-eval' data: blob:; style-src 'unsafe-inline' data: blob:; "
          "img-src data: blob:; media-src data: blob:; font-src data:; worker-src blob:; "
          "base-uri 'none'; form-action 'none'; frame-ancestors 'self'")


# Returns: {name: (path, content type, sha256 or "" for the frame's own file)}.
@cache
def files() -> dict[str, tuple[Path, str, str]]:
    out = {name: (FRAME / name, ctype, "") for name, ctype in OWN.items()}
    pins = json.loads((FRAME / NOISE / "PINS.json").read_text(encoding="utf-8"))
    for rel, pin in pins["files"].items():
        out[f"{NOISE}/{rel}"] = (FRAME / NOISE / rel, "text/plain; charset=utf-8", str(pin["sha256"]))
    return out


_CHECKED: dict[str, bytes] = {}


# Returns: (bytes, content type) of file name, or None for a name not served or a pinned file
#   whose bytes are not the pinned ones.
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


# Returns: The names of pinned files whose bytes are not the pinned ones ([] when all are).
def altered() -> list[str]:
    return [n for n, (p, _c, sha) in files().items()
            if sha and hashlib.sha256(p.read_bytes()).hexdigest() != sha]
