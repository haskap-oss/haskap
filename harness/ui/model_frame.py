# harness/ui/model_frame.py
# Purpose: The 3D viewer frame of a run's glTF results (.glb, .gltf): its fixed files, three.js
#   0.184.0 vendored beside it and pinned by sha256, and the policy it is served with.
# Used by: harness.ui.server (GET /model3d-frame/<file>), harness/ui/page/results.js (the
#   frame it embeds), tests/ui/test_model3d_viewer.py.
#
# The frame holds no data and no session: the run page fetches the result (digest checked,
# harness.ui.result_view) and posts its bytes to the frame. It is served sandboxed (POLICY:
# an opaque origin, scripts only from these files and the page's one inline import map by its
# hash, requests only to data: and blob: addresses, no forms, no navigation of the page),
# embeddable by this server's page only. A file is served only by its name in FILES and only
# while its bytes have the sha256 its pin records (three-0.184.0/PINS.json); a changed file
# is not served. Because an opaque origin loads module scripts as cross-origin requests, the
# files are served with Access-Control-Allow-Origin: * (they are public library code and the
# frame's own fixed page, nothing of the person's).

from __future__ import annotations

import base64
import hashlib
import json
import re
from functools import cache
from pathlib import Path

FRAME = Path(__file__).resolve().parent / "model3d_frame"
THREE = "three-0.184.0"
# The frame's own files, by name, and their content types.
OWN = {"index.html": "text/html; charset=utf-8", "viewer.js": "text/javascript"}


# Returns: {name: (path, content type, sha256 or "" for the frame's own files)} of every file
#   the frame may be served: its own and the pinned three.js files.
@cache
def files() -> dict[str, tuple[Path, str, str]]:
    out = {name: (FRAME / name, ctype, "") for name, ctype in OWN.items()}
    pins = json.loads((FRAME / THREE / "PINS.json").read_text(encoding="utf-8"))
    for rel, pin in pins["files"].items():
        ctype = "text/javascript" if rel.endswith(".js") else "text/plain; charset=utf-8"
        out[f"{THREE}/{rel}"] = (FRAME / THREE / rel, ctype, str(pin["sha256"]))
    return out


# Returns: The CSP hash source of the frame page's one inline script (its import map).
@cache
def importmap_hash() -> str:
    html = (FRAME / "index.html").read_text(encoding="utf-8")
    found = re.search(r'<script type="importmap">(.*?)</script>', html, re.DOTALL)
    body = found.group(1) if found else ""
    return "'sha256-" + base64.b64encode(hashlib.sha256(body.encode()).digest()).decode() + "'"


# Returns: The policy every frame file is served with.
def policy() -> str:
    return ("sandbox allow-scripts; default-src 'none'; "
            f"script-src 'self' {importmap_hash()}; style-src 'unsafe-inline'; "
            "img-src data: blob:; connect-src data: blob:; base-uri 'none'; "
            "form-action 'none'; frame-ancestors 'self'")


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


# Returns: The names of pinned files whose bytes are not the pinned ones ([] when all are).
def altered() -> list[str]:
    return [n for n, (p, _c, sha) in files().items()
            if sha and hashlib.sha256(p.read_bytes()).hexdigest() != sha]
