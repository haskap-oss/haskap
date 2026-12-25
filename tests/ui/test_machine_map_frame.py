# tests/ui/test_machine_map_frame.py
# Purpose: What the frame of the machines' map is served (harness.ui.machine_map_frame, GET
#   /map-frame/...): Homelab Diagram's files as they are, its page with Haskap's files beside it and
#   nothing of its own changed on disk; a policy that seals it and reaches no address outside; nothing
#   outside its folder; and the map itself, which a sandboxed process can neither read nor install.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import types

import pytest

from harness.machines import map_app
from harness.ui import machine_map_frame, server
from tests.ui import test_catalog_and_results as results
from tests.ui import test_frame_assets_compressed as frames

_get, live, ui = frames._get, frames.live, results.ui

PAGE = ('<!DOCTYPE html><html><head><base href="/" /><link rel="stylesheet" href="css/app.css" /></head>'
        '<body><script src="_framework/blazor.webassembly.js"></script></body></html>')


# A stand-in for the installed editor.
@pytest.fixture
def program(tmp_path, monkeypatch):
    home = tmp_path / "toolchains" / "machine-map-1"
    (home / "_framework").mkdir(parents=True)
    (home / "index.html").write_text(PAGE, encoding="utf-8")
    (home / "_framework" / "app.wasm").write_bytes(b"\0asm")
    (home / "notes.exe").write_bytes(b"x")
    (tmp_path / "toolchains" / "secret.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(map_app, "find", lambda: home)
    return home


def test_the_editors_page_is_served_with_haskaps_files_beside_it(live, program):
    status, headers, body = _get(live, "/map-frame/")
    page = body.decode()
    assert status == 200 and '<base href="/map-frame/" />' in page
    # Haskap's script is before the editor's, its style sheet after the editor's.
    assert page.index("haskap/frame.js") < page.index("_framework/blazor")
    assert page.index("css/app.css") < page.index("haskap/frame.css")
    assert page.count("<script crossorigin src=") == page.count("<script") == 2
    assert (program / "index.html").read_text(encoding="utf-8") == PAGE, "its files stay as they are"
    policy = headers["Content-Security-Policy"]
    assert policy == machine_map_frame.POLICY
    assert "sandbox allow-scripts" in policy and "allow-same-origin" not in policy and "http" not in policy
    assert headers["X-Frame-Options"] == "SAMEORIGIN"
    status, _headers, body = _get(live, "/map-frame/haskap/frame.js")
    assert status == 200 and body.startswith(b"const COLOURS = {") and b"haskapMap" in body
    assert _get(live, "/map-frame/haskap/frame.css")[0] == 200
    status, headers, body = _get(live, "/map-frame/_framework/app.wasm")
    assert (status, headers["Content-Type"], body) == (200, "application/wasm", b"\0asm")


def test_nothing_but_the_editors_files_is_served(live, program, monkeypatch):
    for name in ("notes.exe", "missing.js", "../secret.json", "%2e%2e/secret.json", "_framework"):
        assert _get(live, "/map-frame/" + name)[0] == 404, name
    assert machine_map_frame.frame_file("../secret.json") is None
    monkeypatch.setattr(map_app, "find", lambda: None)
    assert _get(live, "/map-frame/")[0] == 404


def test_a_sandboxed_process_has_no_map(ui, program, monkeypatch):
    monkeypatch.setattr(server.Handler, "_caller", lambda self: types.SimpleNamespace(sandboxed=True))
    status, _headers, body = results.raw(ui, "GET", "/api/machines/map")
    assert status == 403 and b"machines" not in body
    asked = []
    monkeypatch.setattr(map_app, "start_install", lambda: asked.append(1))
    assert results.raw(ui, "POST", "/api/machines/map/install", {})[0] == 403 and not asked
