# tests/ui/test_background_frame.py
# Purpose: Checks the files the page's background is served from (harness.ui.background_frame):
#   the sealed frame a background of the person's own code runs in is sandboxed with scripts alone
#   (no same origin) and a policy with no network; the noise functions every shader is given are
#   stegu/webgl-noise's, vendored unchanged at the commit system_upstream/webgl-noise pins, and a
#   file whose bytes are not the pinned ones is not served; the server answers /background-frame/
#   with that policy and nothing else.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import hashlib
import json
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from harness.ui import background_frame

ROOT = Path(__file__).resolve().parents[2]


def test_the_frame_is_sealed_and_has_no_network():
    policy = background_frame.POLICY
    assert policy.startswith("sandbox allow-scripts;") and "allow-same-origin" not in policy
    assert "default-src 'none'" in policy and "connect-src" not in policy and "http" not in policy
    assert "frame-ancestors 'self'" in policy
    page, ctype = background_frame.frame_file("index.html")
    assert ctype.startswith("text/html")
    html = page.decode()
    # It runs what the page posts it, once, from its parent only, and can hold its frames still.
    assert "e.source !== parent" in html and "started" in html and "'pause'" in html
    assert "default-src 'none'" in html and "fetch(" not in html


def test_the_noise_is_the_pinned_upstream_file():
    pins = json.loads((background_frame.FRAME / background_frame.NOISE / "PINS.json").read_text(encoding="utf-8"))
    record = json.loads((ROOT / "system_upstream/webgl-noise/.haskap-upstream.json").read_text(encoding="utf-8"))
    assert pins["commit"] == record["commit"] and pins["licence"] == record["licence"] == "MIT"
    assert record["repo"] == pins["repo"] == "https://github.com/stegu/webgl-noise"
    for rel, pin in pins["files"].items():
        data, _ = background_frame.frame_file(f"{background_frame.NOISE}/{rel}")
        assert hashlib.sha256(data).hexdigest() == pin["sha256"], rel
        upstream = ROOT / "system_upstream/webgl-noise" / pin["from"]
        if upstream.is_file():          # restored from its pin (scripts/upstream_restore.py)
            assert upstream.read_bytes() == data, rel
    assert b"float snoise(vec3 v)" in background_frame.frame_file(f"{background_frame.NOISE}/noise3D.glsl")[0]
    assert background_frame.altered() == []
    assert background_frame.frame_file("../theme_maker.py") is None and background_frame.frame_file("nope.js") is None


def test_a_changed_file_is_not_served(tmp_path, monkeypatch):
    name = f"{background_frame.NOISE}/noise3D.glsl"
    path, ctype, sha = background_frame.files()[name]
    changed = tmp_path / "noise3D.glsl"
    changed.write_bytes(path.read_bytes() + b"\n// changed\n")
    monkeypatch.setitem(background_frame.files(), name, (changed, ctype, sha))
    monkeypatch.setattr(background_frame, "_CHECKED", {})
    assert background_frame.frame_file(name) is None and name in background_frame.altered()


@pytest.fixture
def served(tmp_path):
    from harness.config import load_config
    from harness.ui import server

    data = tmp_path / "bg-ui"
    config = load_config(ROOT / "config/pipeline.yaml").model_copy(update={"runs_root": data / "runs"})
    srv = server.serve(config=config, config_path=ROOT / "config/pipeline.yaml",
                       tickets_root=data / "tickets", port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{srv.server_address[1]}"
    finally:
        srv.shutdown()


def test_the_server_answers_the_frame_with_its_policy(served):
    for name in ("index.html", f"{background_frame.NOISE}/noise3D.glsl"):
        with urllib.request.urlopen(f"{served}/background-frame/{name}", timeout=10) as r:
            assert r.status == 200
            assert r.headers["Content-Security-Policy"] == background_frame.POLICY
            assert r.headers["X-Frame-Options"] == "SAMEORIGIN" and r.headers["X-Content-Type-Options"] == "nosniff"
    with pytest.raises(urllib.error.HTTPError) as err:
        urllib.request.urlopen(f"{served}/background-frame/server.py", timeout=10)
    assert err.value.code == 404
