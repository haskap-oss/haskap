# tests/entries/test_start_check.py
# Purpose: An upgraded entry is ready only once its new release was seen to start on this computer
#   (harness.entries.local_pins, harness.entries.start_check), and gstack's and Godot AI's own
#   checks on their real installations in the real jail.
# Used by: pytest.

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from adapters.godot_ai_adapter import upgrade as godot
from adapters.gstack_adapter import upgrade as gstack
from harness.entries import install, local_pins, registry, start_check, upstream
from tests.entries.test_gstack_upgrade import NEW, _release

# A stand-in MCP server: argv[1] is "ok", "deaf" (ends at once) or "fails" (its tool fails).
SERVER = r'''
import json, sys
if sys.argv[1] == "deaf":
    sys.exit("port 8000 is taken")
for line in sys.stdin:
    m = json.loads(line)
    if "id" not in m:
        continue
    r = {}
    if m["method"] == "tools/list":
        r = {"tools": [{"name": "one"}], "nextCursor": "2"}
        if m["params"].get("cursor"):
            r = {"tools": [{"name": "two"}]}
    elif m["method"] == "tools/call":
        r = {"isError": sys.argv[1] == "fails", "content": [{"type": "text", "text": "said"}]}
    print(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": r}), flush=True)
'''


# While its new release is started, this process alone has it; a release that does not start is a
# failed upgrade with why, and the shipped pin stays.
def test_an_upgrade_is_ready_only_once_it_was_seen_to_start(monkeypatch):
    monkeypatch.setattr(gstack, "playwright_browsers", lambda v, i: {
        "chromium": ("1255", "159.0.8154.6"), "chromium-headless-shell": ("1255", "159.0.8154.6")})
    monkeypatch.setattr(gstack, "first_fetch", lambda url: ("e" * 64, 1234))
    monkeypatch.setattr(upstream, "fetch", lambda *a, **k: _release(Path(a[2])) and "upstream")
    monkeypatch.setattr(install, "install", lambda entry, **kw: "ok")
    shipped = registry.get("gstack").manifest.upstream.commit
    seen = []

    def refuses(entry):
        seen.append((registry.get("gstack").manifest.upstream.commit,
                     registry.entries()["gstack"].manifest.upstream.commit,
                     local_pins.read("gstack")["state"]))
        raise ValueError("its browser did not open a page")

    monkeypatch.setattr(gstack, "starts", refuses)
    try:
        local_pins.approve(registry.get("gstack"), NEW)
        rec = local_pins.install_upgrade("gstack")
        assert seen == [(NEW["commit"], NEW["commit"], "installing")]
        assert rec["state"] == "failed" and "did not open a page" in rec["error"]
        assert registry.get("gstack").manifest.upstream.commit == shipped
        assert registry.entries()["gstack"].manifest.upstream.commit == shipped
        # Tried again and started, it is the one runs use.
        monkeypatch.setattr(gstack, "starts", lambda entry: None)
        assert local_pins.install_upgrade("gstack")["state"] == "ready"
        assert registry.get("gstack").manifest.upstream.commit == NEW["commit"]
    finally:
        local_pins.forget("gstack")


# The MCP check: a server that ends, one whose tool fails and one without a tool its manifest
# offers are each refused with its own words.
def test_an_mcp_server_is_started_and_asked(tmp_path, monkeypatch):
    (tmp_path / "server.py").write_text(SERVER, encoding="utf-8")
    how, offered = ["ok"], ["one", "two"]
    from harness.entries import packs

    monkeypatch.setattr(packs, "mcp_servers", lambda entry: {"s": {
        "command": sys.executable, "args": [str(tmp_path / "server.py"), *how], "env": {},
        "tools": list(offered)}})

    def outside(entry, argv, *, env=None, files=None):
        for name, text in files.items():
            (tmp_path / name).write_text(text, encoding="utf-8")
        argv = [sys.executable, *(a.replace("{files}", str(tmp_path)) for a in argv[1:])]
        got = subprocess.run(argv, capture_output=True, text=True, timeout=60, check=False)
        return got.returncode, got.stdout, got.stderr

    monkeypatch.setattr(start_check, "jailed", outside)
    assert start_check.mcp(None, "s", "one") == ["one", "two"]
    offered.append("three")
    with pytest.raises(ValueError, match="without its tools three"):
        start_check.mcp(None, "s")
    how[0] = "fails"
    with pytest.raises(ValueError, match="its one failed: said"):
        start_check.mcp(None, "s", "one")
    how[0] = "deaf"
    with pytest.raises(ValueError, match="port 8000 is taken"):
        start_check.mcp(None, "s", "one")


# Returns: Entry ``i`` when it, Claude Code and the sandbox are here, else the test is skipped.
def _live(i: str):
    from tests.entries.test_run_entry import _bwrap_works

    e = registry.get(i)
    if not _bwrap_works() or any(install.installed(registry.get(x)) is None
                                 for x in (i, "claude-code")):
        pytest.skip(f"{i} or Claude Code is not installed here, or no sandbox")
    return e


# gstack as installed starts: its browser reads a page and its MCP server answers. One whose browser
# cannot start is said to be so.
def test_live_gstack_is_seen_to_start(monkeypatch):
    e = _live("gstack")
    gstack.starts(e)
    with pytest.raises(ValueError, match="not there"):
        code, out, said = start_check.jailed(e, ["/bin/sh", "-c", "echo not there >&2; exit 3"])
        assert code == 3 and not out
        raise ValueError(said)


# Godot AI as installed starts: its server, the editor and its bridge.
def test_live_godot_ai_is_seen_to_start():
    godot.starts(_live("godot-ai"))
