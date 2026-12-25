# tests/entries/test_homelab_diagram_pack.py
# Purpose: Checks the Homelab Diagram skill pack: its server and its browser pinned for each
#   computer it runs on, each download by its sha256; its brief naming the file tools, the
#   questions and what is delivered; its wrapper (shim/serve.py) adding its file tools to the
#   project's own list and saying why when the editor cannot start, on a stand-in; and, where it
#   is installed, the real jail drawing a network through the project's own tools: opened, saved,
#   exported redacted and not, in the person's theme and in the editor's own, a list imported,
#   and only the logos' addresses reached.
# Used by: pytest (scripts/run_tests.py collects it). The jailed check runs where the pack is
#   installed (`harness entries install homelab-diagram`) and a sandbox can start.

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import zlib
from pathlib import Path

import pytest

from harness.entries import broker, install, manifest, packs, registry
from harness.entries.upstream import tree_sha256

PACK = "homelab-diagram"
FILE_TOOLS = ("open_file", "save_file", "export_image", "export_list", "import_device_list")


def _pack() -> registry.Entry:
    e = registry.get(PACK)
    assert e is not None, f"{PACK} is not listed in adapters/index.yaml"
    return e


def test_its_server_and_browser_are_pinned_for_every_computer():
    m = _pack().manifest
    assert set(m.install.release) == set(m.install.extra) == {
        *manifest.DEFAULT_PLATFORMS, "windows-x64"} == set(m.platforms)
    for plat in m.platforms:
        server, [chrome] = m.install.release[plat], m.install.extra[plat]
        assert "/v0.6.1/homelab-diagram-v0.6.1-" in server.url
        assert "chrome-headless-shell" in chrome.url
        assert all(len(d.sha256) == 64 and d.size for d in (server, chrome))
    assert "websockets==" in (_pack().adapter_dir / "requirements.lock").read_text("utf-8")
    assert set(m.network.hosts) == {"cdn.jsdelivr.net", "raw.githubusercontent.com"}
    assert m.accounts == () and m.network.web != "public"


def test_its_brief_names_its_files_and_how_it_asks():
    brief = (_pack().adapter_dir / "brief.md").read_text(encoding="utf-8")
    for said in (*FILE_TOOLS, "ask_person", "{source}/CLAUDE.md", "Never invent a device",
                 *(o.glob for o in _pack().manifest.entry_points[0].outputs)):
        assert said in brief, said


# A stand-in for the project's server: its bridge (--mcp-stdio) answers with one tool and says
# what it was called with; its server ends at once, so the editor cannot start.
SERVER = r'''#!{python}
import json, sys
if "--mcp-stdio" not in sys.argv:
    sys.exit(1)
for line in sys.stdin:
    m = json.loads(line)
    if "id" in m:
        result = {{"tools": [{{"name": "find"}}]}} if m["method"] == "tools/list" else {{}}
        print(json.dumps({{"jsonrpc": "2.0", "id": m["id"], "result": result}}), flush=True)
'''


@pytest.mark.skipif(sys.platform == "win32", reason="a script stands in for the server")
def test_its_wrapper_adds_its_tools_and_says_why_it_did_not_start(tmp_path):
    pytest.importorskip("websockets")
    server = tmp_path / "server"
    server.write_text(SERVER.format(python=sys.executable), encoding="utf-8")
    server.chmod(0o755)
    asked = [{"id": 1, "method": "initialize"}, {"method": "notifications/initialized"},
             {"id": 2, "method": "tools/list"},
             {"id": 3, "method": "tools/call", "params": {"name": "find", "arguments": {}}},
             {"id": 4, "method": "tools/call", "params": {"name": "save_file", "arguments": {
                 "path": "x.homelab.json"}}}]
    proc = subprocess.Popen(
        [sys.executable, str(_pack().adapter_dir / "shim" / "serve.py"), str(server), "no-chrome"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, cwd=tmp_path,
        env={"TMPDIR": str(tmp_path), "PATH": "/usr/bin:/bin"})
    try:
        for m in asked:
            proc.stdin.write(json.dumps({"jsonrpc": "2.0", **m}) + "\n")
        proc.stdin.flush()
        got = {m["id"]: m["result"] for m in (json.loads(proc.stdout.readline())
                                              for _ in range(4))}
    finally:
        proc.stdin.close()
        proc.wait(30)
    assert [t["name"] for t in got[2]["tools"]] == ["find", *FILE_TOOLS]
    for n in (3, 4):
        assert got[n]["isError"] and "did not start" in got[n]["content"][0]["text"], n


# Returns: The first of the pack's hosts installed here ("" when none, or the pack or a sandbox
#   is missing).
def _host() -> str:
    from tests.entries.test_run_entry import _bwrap_works

    if not (install.platform_key().startswith("linux") and _bwrap_works()
            and install.installed(_pack()) is not None):
        return ""
    return next((h for h in _pack().manifest.pack.hosts
                 if install.installed(registry.get(h)) is not None), "")


# Calls the MCP server its arguments name as an agent would, and prints each answer's text.
CLIENT = r'''
import json, subprocess, sys
p = subprocess.Popen(sys.argv[2:], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
n = 0
def rpc(method, params):
    global n
    n += 1
    p.stdin.write(json.dumps({"jsonrpc": "2.0", "id": n, "method": method,
                              "params": params}) + "\n")
    p.stdin.flush()
    while True:
        m = json.loads(p.stdout.readline())
        if m.get("id") == n:
            return m["result"]
rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                   "clientInfo": {"name": "test", "version": "0"}})
p.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
print(json.dumps([t["name"] for t in rpc("tools/list", {})["tools"]]))
for name, args in json.load(open(sys.argv[1])):
    r = rpc("tools/call", {"name": name, "arguments": args})
    print(json.dumps([name, bool(r.get("isError")), r["content"][0].get("text", "")]))
p.stdin.close()
print(p.wait(30))
'''


# The colours the page told Haskap (harness.record.theme).
THEME = {"mode": "light", "background": "#fdf6e3", "panel": "#fffaf0", "ink": "#33302a",
         "dim": "#6b6455", "border": "#ded5bd", "accent": "#7a4a1d"}


# Returns: The first pixel (its red, green and blue) of the PNG at ``path``, 8 bits a channel.
#   A first row's first pixel is itself under every PNG filter.
def _corner(path: Path) -> bytes:
    data, at, packed = path.read_bytes(), 8, b""
    while at < len(data):
        size = int.from_bytes(data[at:at + 4], "big")
        if data[at + 4:at + 8] == b"IDAT":
            packed += data[at + 8:at + 8 + size]
        at += size + 12
    return zlib.decompress(packed)[1:4]


# The real broker, jail and allow-list: the project's server and editor started by the wrapper,
# a diagram made and changed with the project's tools, and its files written by the editor.
@pytest.mark.skipif(not _host(), reason="homelab-diagram, a host for it or bubblewrap is not "
                                        "installed")
def test_the_jail_draws_saves_and_exports_a_network(tmp_path, monkeypatch):
    from harness.entries import run as entry_run
    from harness.entries import way_out
    from harness.record import theme
    from harness.runtime.run_env import subprocess_env

    run, ptmp = tmp_path / "run", Path(tempfile.mkdtemp(prefix="hxh-", dir="/tmp"))
    ws = run / "ws"
    ws.mkdir(parents=True)
    source = _pack().source_dir
    before = tree_sha256(source)
    (ws / "client.py").write_text(CLIENT, encoding="utf-8")
    (ws / "more.csv").write_text("name,ip,kind\nhall-printer,192.168.178.90,printer\n",
                                 encoding="utf-8")
    calls = [
        ("add_device", {"name": "internet", "template": "internet"}),
        ("open_file", {"path": str(source / "examples" / "small-lab.homelab.json")}),
        ("open_file", {"path": str(source / "examples" / "small-lab.homelab.json"),
                       "discard": True}),
        ("add_device", {"name": "nas02", "ip": "192.168.178.77", "props": {
            "icons": ["truenas-scale"]}}),
        ("import_device_list", {"path": "more.csv"}),
        ("get_problems", {}),
        ("save_file", {"path": "out/network.homelab.json"}),
        ("export_image", {"path": "out/network.png"}),
        ("export_image", {"path": "out/network.svg"}),
        ("export_image", {"path": "out/private.svg", "redacted": False}),
        ("export_image", {"path": "out/editor.svg", "colours": "editor"}),
        ("export_list", {"path": "out/network.csv"}),
        ("save_file", {"path": "out/network.txt"}),
    ]
    (ws / "calls.json").write_text(json.dumps(calls), encoding="utf-8")
    real_gate = way_out.HostsGate
    # (Nothing of the test leaves this computer: every address is one nobody listens on.)
    monkeypatch.setattr(way_out, "HostsGate", lambda *a, **kw: real_gate(
        *a, **kw, resolve=lambda host, port: ("127.0.0.1", 9)))
    theme.keep(THEME)
    [server] = packs.mcp_servers(_pack()).values()
    b = broker.Broker(ptmp / "b.sock", private_tmp=ptmp, writable=[run])
    try:
        with entry_run._way_out(registry.get(_host()).manifest, "api_key", False, ptmp,
                                lambda e: None, "g", None, record=run / way_out.RECORD,
                                extra_hosts=_pack().manifest.network.hosts) as relay:
            req = {"entry": _host(), "pack": PACK,
                   "proxy_socket": entry_run._as_tmp(relay, ptmp),
                   "plan": {"argv": ["/usr/bin/python3", "-I", str(ws / "client.py"),
                                     "calls.json", server["command"], *server["args"]],
                            "env": {"HOME": str(ws), "TMPDIR": str(ws), **server["env"]},
                            "chdir": str(ws), "ro": [], "rw": [str(ws)]}}
            cmd, env, tok = b.command(req)
            proc = subprocess.run(cmd, env={**subprocess_env(env, harness_tools=False), **tok},
                                  capture_output=True, text=True, timeout=240, check=False)
    finally:
        b.stop()
        __import__("shutil").rmtree(ptmp, ignore_errors=True)
    assert proc.returncode == 0, proc.stderr[-2000:]
    tools, *answers, ended = [json.loads(x) for x in proc.stdout.splitlines()]
    assert sorted(tools) == sorted(server["tools"]) and ended == 0
    # Only opening over unsaved work, and a name the project file cannot have, are refused.
    assert [bad for _n, bad, _t in answers] == [i in (1, 12) for i in range(len(calls))], answers
    assert "discard: true" in answers[1][2] and "hall-printer" in answers[4][2]
    out = ws / "out"
    names = {n.get("name") for n in json.loads((out / "network.homelab.json").read_text(
        encoding="utf-8"))["nodes"]}
    assert {"nas02", "hall-printer", "fritz.box"} <= names
    assert (out / "network.png").read_bytes().startswith(b"\x89PNG")
    # The example's own domain is only in the picture that hides nothing.
    shown, private = ((out / f).read_text(encoding="utf-8") for f in ("network.svg",
                                                                      "private.svg"))
    assert "example.org" in private and "example.org" not in shown and "redacted" in shown
    # Both are in the person's theme, and the editor's own colours are there when asked for.
    editor = (out / "editor.svg").read_text(encoding="utf-8")
    for svg in (shown, private):
        assert 'data-haskap-theme="light"' in svg and f'fill="{THEME["background"]}"' in svg
    assert 'fill="#0b0f15"' in editor and "haskap" not in editor
    # (Within a little: the grid's first dot touches the corner.)
    assert all(abs(got - want) < 4 for got, want in zip(
        _corner(out / "network.png"), bytes.fromhex(THEME["background"][1:])))
    assert "nas02" in (out / "network.csv").read_text(encoding="utf-8")
    # It asked for the logo where the editor looks for it, and for nothing else.
    asked = {r["target"] for r in way_out.rows(run)}
    assert asked == {f"{h}:443" for h in _pack().manifest.network.hosts}, asked
    assert tree_sha256(source) == before
