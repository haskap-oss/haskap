# tests/entries/test_marketing_skills_pack.py
# Purpose: Checks the Marketing Skills entry ("Write marketing copy; fix my landing page"): every
#   skill offered (image through Haskap's image route, video in code);
#   its web research through its host's Haskap search and fetch; its one installed program,
#   the pinned Node.js, on its host's PATH; its brief naming its scripts by their real path;
#   and, where it is installed, the real jail running
#   reverse-engineer-marketing's own collector (teardown.mjs, unmodified) on a site's sitemap
#   through the public-web way out, the site standing in over TLS, each connection recorded.
# Used by: pytest (scripts/run_tests.py collects it). Live: scripts/live_entry.py
#   marketing-skills claude-code/<model> write.

from __future__ import annotations

import http.server
import shutil
import socket
import ssl
import subprocess
import tempfile
import threading
from pathlib import Path

import pytest

from harness.entries import broker, install, packs, registry
from tests.support.sources import assert_source

NODE = "https://nodejs.org/dist/v24.21.0/node-v24.21.0-linux-x64.tar.xz"
# Every skill is offered: image through Haskap's image route, video in code.


def _entry() -> registry.Entry:
    e = registry.get("marketing-skills")
    assert e is not None, "marketing-skills is not listed in adapters/index.yaml"
    return e


def test_every_skill_but_those_that_need_a_key_is_offered():
    e = _entry()
    m = e.manifest
    upstream = {p.name for p in (e.source_dir / "skills").iterdir() if (p / "SKILL.md").is_file()}
    offered = {s.name for s in m.pack.skills}
    assert offered == upstream
    assert {s.path for s in m.pack.skills} == {f"skills/{n}" for n in offered}
    assert packs.problems(e) == []
    # Its scripts' skills are R1, so the pack is.
    assert {s.name for s in m.pack.skills if s.risk == "R1"} == {
        "conversion-tracking", "reverse-engineer-marketing", "image", "video"}
    assert m.network.images is True
    assert m.risk.tier == "R1" == m.pack.tier


def test_its_node_is_haskaps_pin_and_its_web_is_the_public_way_out():
    m = _entry().manifest
    assert m.install.method == "release" and m.install.program == "node/bin/node"
    assert m.install.release["linux-x64"].url == NODE
    pinned = registry.get("excalidraw-cli").manifest.install.extra["linux-x64"]
    assert m.install.release["linux-x64"].sha256 == next(d.sha256 for d in pinned
                                                         if d.url == NODE)
    assert set(m.install.release) == {"linux-x64", "linux-arm64", "darwin-arm64",
                                      "darwin-x64", "windows-x64", "windows-arm64"}
    # Its one tool, node: node/node.exe in Windows' zips (of which only it and its licence).
    assert m.pack.tools == {}
    for plat in m.install.release:
        windows = plat.startswith("windows-")
        node = "node/node.exe" if windows else "node/bin/node"
        assert m.pack.platform_tools[plat] == {"node": node}
        assert m.install.programs.get(plat, m.install.program) == node
        if windows:
            d = m.install.release[plat]
            assert d.url == NODE.replace("linux-x64.tar.xz", plat.replace("windows", "win")
                                         + ".zip")
            assert set(d.only) == {f"node-v24.21.0-{plat.replace('windows', 'win')}/{f}"
                                   for f in ("node.exe", "LICENSE")}
    assert m.network.web == "public" and m.network.hosts == ()
    # Its web research is its host's: Haskap's search and fetch.
    for host in m.pack.hosts:
        assert registry.get(host).manifest.network.search == "haskap", host


def test_its_brief_names_its_scripts_by_their_real_path(tmp_path, monkeypatch):
    # Its collector runs only when started by its real path (it compares its own address with
    # the one it was started by), and a skill's folder as its host lists it is a link.
    e = _entry()
    monkeypatch.setattr(install, "installed", lambda entry: tmp_path)
    text = packs.brief(e, tmp_path / "out")
    script = e.source_dir / "skills/reverse-engineer-marketing/scripts/teardown.mjs"
    assert f"node {e.source_dir.as_posix()}/skills/reverse-engineer-marketing/scripts/teardown.mjs" in text
    assert "import.meta.url === pathToFileURL(process.argv[1]" in script.read_text(encoding="utf-8")


def _jail_ready() -> bool:
    from tests.entries.test_run_entry import _bwrap_works

    return install.installed(_entry()) is not None and _bwrap_works()


SITEMAP = ("<?xml version='1.0'?><urlset xmlns='http://www.sitemaps.org/schemas/sitemap/0.9'>"
           + "".join(f"<url><loc>https://{{name}}/{p}</loc></url>"
                     for p in ("pricing", "blog/one", "blog/two", "vs/rival"))
           + "</urlset>")


# The real broker, jail and public-web way out: the pack's own Node.js runs
# reverse-engineer-marketing's collector from its skill folder, read-only as its host is given
# it; it reads the stand-in
# site's robots.txt and sitemap over TLS (a public-looking name pointed at it), and writes the
# page families; every connection is recorded.
@pytest.mark.skipif(not _jail_ready(), reason="Marketing Skills or bubblewrap is not installed")
def test_the_jail_runs_its_collector_through_the_public_web_way_out(tmp_path, monkeypatch):
    from harness.entries import way_out
    from harness.runtime import browser_gate
    from harness.runtime.run_env import subprocess_env
    from tests.entries.test_anthropic_skills_pack import _shell
    from tests.entries.test_blender_mcp_adapter import _stand_in_certs

    name, addr = "farm.haskap-stand-in.org", "93.184.215.14"
    ca, leaf, key = _stand_in_certs(name)
    run = tmp_path / "run"
    ws, certs = run / "ws", run / "ws" / "certs"
    certs.mkdir(parents=True)
    for f, b in (("ca.pem", ca), ("leaf.pem", leaf), ("leaf.key", key)):
        (certs / f).write_bytes(b)
    asked: list[str] = []

    class Site(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            asked.append(self.path)
            body = {"/robots.txt": f"Sitemap: https://{name}/sitemap.xml\n",
                    "/sitemap.xml": SITEMAP.format(name=name)}.get(self.path)
            self.send_response(200 if body else 404)
            data = (body or "").encode()
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *_a):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Site)
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(str(certs / "leaf.pem"), str(certs / "leaf.key"))
    server.socket = tls.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    real = browser_gate.vetted

    def vetted(host, port, *, local):
        if host == name:
            return ((socket.AF_INET, (addr, port)),), ""
        if host == addr:
            return ((socket.AF_INET, ("127.0.0.1", server.server_address[1])),), ""
        return real(host, port, local=False)

    monkeypatch.setattr(browser_gate, "vetted", vetted)
    ptmp = Path(tempfile.mkdtemp(prefix="hxm-", dir="/tmp"))
    script = _entry().source_dir / "skills/reverse-engineer-marketing/scripts/teardown.mjs"
    gate = way_out.HostsGate((), parent=ptmp, record=run / way_out.RECORD,
                             entry_id="claude-code", web=True, web_limit=10, local=False)
    b = broker.Broker(ptmp / "b.sock", private_tmp=ptmp, writable=[run])
    req = {"entry": "claude-code", "pack": "marketing-skills",
           "proxy_socket": "/tmp/" + gate.path.relative_to(ptmp).as_posix(),
           "plan": {"argv": [*_shell(ws), f"node '{script.as_posix()}' site {name} --out urls.csv"],
                    # The stand-in's authority, for Node's TLS.
                    "env": {"HOME": str(ws), "NODE_EXTRA_CA_CERTS": str(certs / "ca.pem")},
                    "chdir": str(ws), "ro": [str(script.parent.parent)], "rw": [str(ws)]}}
    try:
        cmd, env, tok = b.command(req)
        proc = subprocess.run(cmd, env={**subprocess_env(env, harness_tools=False), **tok},
                              capture_output=True, text=True, timeout=180, check=False)
    finally:
        gate.close()
        server.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert proc.returncode == 0, (proc.stdout[-2000:], proc.stderr[-2000:])
    assert asked[:2] == ["/robots.txt", "/sitemap.xml"], asked
    rows = (ws / "urls.csv").read_text(encoding="utf-8")
    for page in ("pricing", "blog/one", "vs/rival"):
        assert f"https://{name}/{page}" in rows, rows
    recorded = way_out.rows(run)
    assert recorded and all(r["allowed"] and r.get("web") for r in recorded), recorded
    assert {r["target"] for r in recorded} == {f"{name} ({addr}):443"}
    assert_source(_entry())
