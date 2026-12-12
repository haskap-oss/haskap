# tests/entries/test_pdf_math_translate_mcp_adapter.py
# Purpose: Checks the PDFMathTranslate MCP entry ("Translate a PDF with my coding agent"): a
#   skill pack that gives its host agent (Claude Code, Codex or OpenCode) PDFMathTranslate
#   v1.9.11's own MCP server (`pdf2zh --mcp`, stdio). Its manifest (the pdf-math-translate
#   entry's commit, environment, layout model and fonts; its own part of the commit's source,
#   byte for byte the entry's; Google's translator its one host); its server named with exactly
#   the tool upstream registers; its shim (pdf2zh's own command line with --mcp and the pinned
#   layout model, the pinned fonts in babeldoc's cache); its brief; Claude Code, Codex and
#   OpenCode given the server with only that tool; and, where it is installed, the real broker
#   and jail: the MCP handshake, its tool listed, and a PDF translated by translate_pdf with
#   Google's translator standing in over TLS through the host's one way out, its translated
#   and bilingual copies written beside it.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import importlib.util
import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.entries import broker, install, packs, registry

HERE = Path(__file__).resolve().parents[2]
TOOLS = ("translate_pdf",)
TRANSLATED = "Die Haskap-Beere ist winterhart."


def _entry() -> registry.Entry:
    e = registry.get("pdf-math-translate-mcp")
    assert e is not None, "pdf-math-translate-mcp is not listed in adapters/index.yaml"
    return e


def _own() -> registry.Entry:
    e = registry.get("pdf-math-translate")
    assert e is not None, "pdf-math-translate is not listed in adapters/index.yaml"
    return e


# ------------------------------------------------------------------ manifest

def test_it_is_a_sound_pack_on_its_three_hosts():
    e = _entry()
    m = e.manifest
    assert m.kind == "skill-pack" and m.models is None
    assert m.outcome == "Translate a PDF with my coding agent" and m.shelf == "docs"
    assert m.pack.hosts == ("claude-code", "codex", "opencode")
    assert packs.problems(e) == []
    assert m.pack.skills == () and m.pack.tools == {} and m.pack.brief == "brief.md"
    (p,) = m.entry_points
    assert p.id == "translate" and p.uses == "change"
    assert [(o.name, o.kind, o.glob) for o in p.outputs] == [
        ("translated", "pdf", "*-mono.pdf"), ("bilingual", "pdf", "*-dual.pdf"),
        ("change", "files", "")]
    assert m.risk.tier == "R1" and m.controls["risky_commands"] == "hooks"
    assert any("translate.google.com" in r for r in m.risk.reasons)


def test_it_is_the_pdf_math_translate_entrys_pin_environment_and_files():
    e, own = _entry(), _own()
    m, o = e.manifest, own.manifest
    assert (m.upstream.repo, m.upstream.commit, m.upstream.tag, m.upstream.licence) == (
        o.upstream.repo, o.upstream.commit, o.upstream.tag, o.upstream.licence)
    assert m.upstream.licence == "AGPL-3.0-only"
    assert (e.adapter_dir / "requirements.lock").read_bytes() == (
        own.adapter_dir / "requirements.lock").read_bytes()
    assert "\nmcp==1.30.0 \\" in (e.adapter_dir / "requirements.lock").read_text(encoding="utf-8")
    # Its layout model and fonts: the entry's pins, by the same sha256.
    mine = {d.to: (d.url, d.sha256) for d in m.install.data}
    theirs = {d.to: (d.url, d.sha256) for d in o.install.data}
    assert mine and all(theirs[k] == v for k, v in mine.items())
    assert set(mine) == {"assets/doclayout_yolo_docstructbench_imgsz1024.onnx",
                         "assets/GoNotoKurrent-Regular.ttf",
                         *(f"assets/SourceHanSerif{r}-Regular.ttf"
                           for r in ("CN", "TW", "JP", "KR"))}
    assert m.network.hosts == ("translate.google.com",)
    assert m.network.web == "none" and m.network.search == "none"


def test_its_source_is_its_part_of_the_commit_unchanged():
    e, own = _entry(), _own()
    assert e.source_refusal() == ""
    from harness.entries import upstream

    record = upstream.read_record(e.source_dir)
    assert record["commit"] == e.manifest.upstream.commit
    assert record["paths"] == ["LICENSE", "README.md", "pdf2zh", "pyproject.toml"]
    if own.source_refusal():
        pytest.skip("the pdf-math-translate entry's source is not restored here")
    for f in sorted(p for p in e.source_dir.rglob("*") if p.is_file()):
        rel = f.relative_to(e.source_dir)
        if rel.name == upstream.RECORD:
            continue
        assert f.read_bytes() == (own.source_dir / rel).read_bytes(), rel


def test_its_tool_is_exactly_the_one_upstream_registers():
    e = _entry()
    srv = e.manifest.pack.mcp["pdf2zh"]
    assert srv.command == "venv/bin/python"
    assert srv.args == ("-I", "{adapter}/shim/haskap_pdf2zh_mcp.py", "{source}", "{install}")
    assert srv.tools == TOOLS and srv.code_tools == {}
    code = (e.source_dir / "pdf2zh" / "mcp_server.py").read_text(encoding="utf-8")
    assert tuple(re.findall(r"@mcp\.tool\(\)\s+async def (\w+)\(", code)) == TOOLS
    # Its one translator.
    assert 'service="google"' in code
    shim = (e.adapter_dir / "shim" / "haskap_pdf2zh_mcp.py").read_text(encoding="utf-8")
    assert '["pdf2zh", "--mcp", "--onnx"' in shim


# ------------------------------------------------------------------ server, brief, hosts

def _installed(tmp_path: Path, monkeypatch) -> Path:
    inst = tmp_path / "inst"
    (inst / "venv" / "bin").mkdir(parents=True)
    (inst / "venv" / "bin" / "python").write_bytes(b"#!/bin/sh\n")
    monkeypatch.setattr(install, "installed", lambda entry: inst)
    return inst


def test_its_server_is_the_shim_on_its_source_and_installation(tmp_path, monkeypatch):
    inst = _installed(tmp_path, monkeypatch)
    e = _entry()
    assert packs.mcp_servers(e) == {"pdf2zh": {
        "command": str(inst / "venv" / "bin" / "python"),
        "args": ["-I", f"{e.adapter_dir}/shim/haskap_pdf2zh_mcp.py", str(e.source_dir),
                 str(inst)],
        "env": {"HF_HUB_OFFLINE": "1", "HF_HUB_DISABLE_TELEMETRY": "1", "DO_NOT_TRACK": "1"},
        "tools": list(TOOLS), "code_tools": {}}}


def test_its_brief_says_how_to_translate_and_where_the_copies_go(tmp_path):
    text = packs.brief(_entry(), tmp_path / "out")
    assert "<!--" not in text and "{outputs}" not in text
    for said in (*TOOLS, "absolute", f"{tmp_path}/out/", "-mono.pdf", "-dual.pdf",
                 "Google"):
        assert said in text, said
    assert text.rstrip().endswith("## The task")


def _runner(name: str):
    path = HERE / "adapters" / f"{name}_adapter" / "runner.py"
    spec = importlib.util.spec_from_file_location(f"haskap_test_pmt_{name}_runner", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_its_hosts_are_given_the_server_and_only_its_tool(tmp_path, monkeypatch):
    _installed(tmp_path, monkeypatch)
    claude = _runner("claude_code")
    settings = {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": []}]}}
    args, code = claude._pack_mcp(SimpleNamespace(pack="pdf-math-translate-mcp",
                                                  scratch=tmp_path), settings, "HOOK")
    assert args[2:] == ["mcp__pdf2zh__translate_pdf"] and code == {}
    ctx = SimpleNamespace(pack="pdf-math-translate-mcp", workspace=tmp_path, web_grant="",
                          ask_grant="")
    over, _hooks, _code = _runner("codex")._mcp(ctx, "HOOK")
    assert 'mcp_servers.pdf2zh.enabled_tools=["translate_pdf"]' in over
    opencode = _runner("opencode")
    got = opencode._mcp(ctx)
    allowed = {r["action"] for r in got["permissions"] if r["effect"] == "allow"}
    assert allowed == {opencode.mcp_tool_id("pdf2zh", "translate_pdf")}


# ------------------------------------------------------------------ the real jail

def _jail_ready() -> bool:
    from tests.entries.test_run_entry import _bwrap_works

    e = registry.get("pdf-math-translate-mcp")
    return e is not None and install.installed(e) is not None and _bwrap_works()


# An MCP client, run in the host's jail as its host runs the server: the handshake, its tools,
# and translate_pdf on the working copy's notes.pdf into German; each answer a line of JSON
# (any other line on its stdout skipped, and counted).
CLIENT = r'''
import json, os, subprocess, sys
p = subprocess.Popen(sys.argv[1:], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
stray = []
def rpc(i, method, params):
    p.stdin.write(json.dumps({"jsonrpc": "2.0", "id": i, "method": method,
                              "params": params}) + "\n")
    p.stdin.flush()
    while True:
        line = p.stdout.readline()
        if not line:
            raise SystemExit("the server ended")
        try:
            m = json.loads(line)
        except ValueError:
            stray.append(line)
            continue
        if m.get("id") == i:
            return m
def out(m):
    print(json.dumps(m), flush=True)
out(rpc(1, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                          "clientInfo": {"name": "test", "version": "0"}}))
p.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
p.stdin.flush()
out(rpc(2, "tools/list", {}))
out(rpc(3, "tools/call", {"name": "translate_pdf", "arguments": {
    "file": os.path.join(os.getcwd(), "notes.pdf"), "lang_in": "en", "lang_out": "de"}}))
p.stdin.close()
p.wait(60)
out({"stray": stray})
'''


# A stand-in for Google's web translator (pdf2zh's GoogleTranslator: GET /m?tl=&sl=&q=, its
# answer's result-container read), over TLS with a certificate for translate.google.com;
# every query it was asked kept.
class _GoogleStandIn:

    def __init__(self, cert: Path, key: Path) -> None:
        import http.server
        import ssl
        import threading
        from urllib.parse import parse_qs, urlsplit

        self.asked: list[dict] = []
        stand_in = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_a) -> None:
                pass

            def do_GET(self) -> None:
                u = urlsplit(self.path)
                stand_in.asked.append({"path": u.path, **{k: v[0] for k, v in
                                                          parse_qs(u.query).items()}})
                body = (f'<html><div class="result-container">{TRANSLATED}</div>'
                        "</html>").encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(cert, key)
        self.server.socket = ctx.wrap_socket(self.server.socket, server_side=True)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()


# The real broker and jail, the server as its host starts it: pdf2zh's handshake and exactly its
# one tool; translate_pdf on a one-page PDF of the working copy, its layout model the pinned
# one (offline) and its text sent to Google's translator (standing in over TLS, its certificate
# trusted by requests' REQUESTS_CA_BUNDLE) through the host's one way out; its translated and
# bilingual copies written beside the PDF; nothing else on its stdout; only
# translate.google.com reached.
@pytest.mark.skipif(not _jail_ready(), reason="PDFMathTranslate MCP or bubblewrap is not "
                    "installed")
def test_the_jail_translates_a_pdf_with_its_tool_through_the_way_out(tmp_path, monkeypatch):
    from harness.entries import run as entry_run
    from harness.entries import way_out
    from harness.runtime.run_env import subprocess_env
    from tests.entries.test_pdf_math_translate_adapter import tiny_pdf
    from tests.entries.test_scanner_entries import _stand_in_certs

    certs = tmp_path / "certs"
    certs.mkdir()
    ca, leaf, key = _stand_in_certs("translate.google.com")
    (certs / "leaf.pem").write_bytes(leaf)
    (certs / "leaf.key").write_bytes(key)
    google = _GoogleStandIn(certs / "leaf.pem", certs / "leaf.key")
    run = tmp_path / "run"
    ws = run / "ws"
    ws.mkdir(parents=True)
    (ws / "notes.pdf").write_bytes(tiny_pdf())
    (ws / "ca.pem").write_bytes(ca)
    (ws / "client.py").write_text(CLIENT, encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxm-", dir="/tmp"))
    gates = []
    real_gate = way_out.HostsGate

    def resolve(host: str, port: int):
        if host != "translate.google.com":
            raise OSError(f"{host} is not reachable in this test")
        return ("127.0.0.1", google.port)

    def gate(*a, **kw):
        g = real_gate(*a, **kw, resolve=resolve)
        gates.append(g)
        return g

    monkeypatch.setattr(way_out, "HostsGate", gate)
    (srv,) = packs.mcp_servers(_entry()).values()
    host_m = registry.get("claude-code").manifest
    b = broker.Broker(ptmp / "b.sock", private_tmp=ptmp, writable=[run])
    try:
        with entry_run._way_out(host_m, "api_key", False, ptmp, lambda _e: None, "g", None,
                                record=run / way_out.RECORD,
                                extra_hosts=_entry().manifest.network.hosts) as relay:
            req = {"entry": "claude-code", "pack": "pdf-math-translate-mcp",
                   "proxy_socket": entry_run._as_tmp(relay, ptmp),
                   "plan": {"argv": ["/usr/bin/python3", "-I", str(ws / "client.py"),
                                     srv["command"], *srv["args"]],
                            "env": {"HOME": str(ws), "TMPDIR": str(ws), **srv["env"],
                                    "REQUESTS_CA_BUNDLE": str(ws / "ca.pem")},
                            "chdir": str(ws), "ro": [], "rw": [str(ws)]}}
            cmd, jail_env, tok = b.command(req)
            proc = subprocess.run(cmd, env={**subprocess_env(jail_env, harness_tools=False),
                                            **tok},
                                  capture_output=True, text=True, timeout=900, check=False)
    finally:
        google.close()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert proc.returncode == 0, proc.stderr[-3000:]
    hello, listed, called, stray = (json.loads(line) for line in proc.stdout.splitlines()
                                    if line.startswith("{"))
    assert hello["result"]["serverInfo"]["name"] == "pdf2zh"
    assert {t["name"]: set(t["inputSchema"]["properties"]) for t in listed["result"]["tools"]} \
        == {"translate_pdf": {"file", "lang_in", "lang_out"}}
    said = "\n".join(c.get("text", "") for c in called["result"]["content"])
    assert not called["result"].get("isError"), said
    assert "translate complete" in said and "notes-mono.pdf" in said, said
    for name in ("notes-mono.pdf", "notes-dual.pdf"):
        assert (ws / name).read_bytes()[:5] == b"%PDF-", name
    assert (ws / "notes-dual.pdf").stat().st_size > (ws / "notes-mono.pdf").stat().st_size
    # Its text went to Google's translator, from English into German.
    assert google.asked and all(a["path"] == "/m" and (a["sl"], a["tl"]) == ("en", "de")
                                for a in google.asked)
    assert any("haskap" in a["q"].lower() for a in google.asked)
    assert stray == {"stray": []}, stray
    (g,) = gates
    assert set(g.reached()) == {"translate.google.com:443"}
    assert _entry().source_refusal() == "", "the jail wrote into the pinned source"
