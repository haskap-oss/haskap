# tests/local_llm/world.py
# Purpose: The stand-in world the local model tests share: pins of the three runtimes and their models whose downloads are local files (file:// URLs; on Windows the registry over local HTTP, so the installer's size and sha256 checks are real and nothing leaves this computer), a toolchains folder of the test's own, this computer's hardware as the test says, and a stand-in OpenAI-compatible model server program.
# Used by: tests/local_llm/test_local_llm_install.py, test_local_llm_server.py,
#   test_local_llm_route.py, test_local_models_ui.py.

from __future__ import annotations

import hashlib
import io
import json
import sys
import tarfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from harness.local_llm import catalogue, hardware, install, server

# A stand-in OpenAI-compatible model server: GET /health, /api/version and /v1/models; POST
# /v1/chat/completions answers "ready" (and records each request's model and Authorization in
# the file named by its last argument); it serves on 127.0.0.1:<port> from "--port <port>" or
# OLLAMA_HOST, and names its model from "--alias", "--served-model-name" or the first model.
STANDIN = r'''
import json, os, sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
args = sys.argv[1:]
def opt(name, default=""):
    return args[args.index(name) + 1] if name in args else default
port = int(opt("--port") or (os.environ.get("OLLAMA_HOST", ":0").rsplit(":", 1)[1]))
model = opt("--alias") or opt("--served-model-name") or "standin"
seen = args[-1] if args and args[-1].endswith(".jsonl") else ""
class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def send(self, doc, code=200):
        out = json.dumps(doc).encode()
        self.send_response(code); self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out))); self.end_headers(); self.wfile.write(out)
    def do_GET(self):
        if self.path in ("/health", "/api/version"): return self.send({"status": "ok"})
        if self.path == "/v1/models": return self.send({"data": [{"id": model}]})
        self.send({"error": "not found"}, 404)
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        if seen:
            with open(seen, "a") as fh:
                fh.write(json.dumps({"path": self.path, "model": body.get("model"),
                                     "auth": self.headers.get("Authorization")}) + "\n")
        if self.path == "/api/generate": return self.send({"done": True})
        self.send({"id": "x", "object": "chat.completion", "model": body.get("model"),
                   "choices": [{"index": 0, "message": {"role": "assistant", "content": "ready"},
                                "finish_reason": "stop"}],
                   "usage": {"prompt_tokens": 7, "completion_tokens": 1, "total_tokens": 8}})
ThreadingHTTPServer(("127.0.0.1", port), H).serve_forever()
'''


# Returns: (size, sha256) of bytes.
def digest(data: bytes) -> tuple[int, str]:
    return len(data), hashlib.sha256(data).hexdigest()


# Writes a tar.gz holding each {name: bytes} (programs made runnable) at path; returns its bytes.
def targz(path: Path, members: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(data), 0o755
            tar.addfile(info, io.BytesIO(data))
    path.write_bytes(buf.getvalue())
    return buf.getvalue()


# Writes a stand-in Hugging Face file at <root>/resolve/<rev>/<name>; returns its pin.
def hf_file(root: Path, rev: str, name: str, data: bytes) -> dict:
    p = root / "resolve" / rev / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    size, sha = digest(data)
    return {"path": name, "size": size, "sha256": sha}


# The stand-in pins: llama_cpp (an archive whose program prints its version), ollama (a manifest
# and two layers on a stand-in registry folder) and vllm (needs an NVIDIA card), each with two or
# three models, every download a local file. ``registry``: where the registry folder is served
# from, or None for its file URL.
def make_pins(root: Path, registry: str | None = None) -> dict:
    root.mkdir(parents=True, exist_ok=True)
    program = b"#!/bin/sh\necho 'version: 1.0.0-dev (build 12359)'\n"
    data = targz(root / "llama.tar.gz", {"llama-b1/llama-server": program,
                                         "llama-b1/LICENSE": b"MIT License\n"})
    size, sha = digest(data)
    hf = root / "hf"
    small = hf_file(hf / "small", "rev1", "small.gguf", b"GGUF" + b"\0" * 4000)
    big = hf_file(hf / "big", "rev2", "big.gguf", b"GGUF" + b"\1" * 9000)
    # Ollama: two layers by digest, and the manifest that names them.
    reg = root / "registry"
    layers = []
    for kind, body in (("model", b"GGUF" + b"\2" * 3000), ("license", b"Apache License\n")):
        s, h = digest(body)
        blob = reg / "v2" / "library" / "tiny" / "blobs" / BLOB.format(h)
        blob.parent.mkdir(parents=True, exist_ok=True)
        blob.write_bytes(body)
        layers.append({"mediaType": f"application/vnd.ollama.image.{kind}", "digest": f"sha256:{h}",
                       "size": s})
    cfg = b'{"model_format":"gguf"}'
    cs, ch = digest(cfg)
    (reg / "v2" / "library" / "tiny" / "blobs" / BLOB.format(ch)).write_bytes(cfg)
    manifest = json.dumps({"schemaVersion": 2, "config": {"digest": f"sha256:{ch}", "size": cs,
                                                           "mediaType": "x"},
                           "layers": layers}).encode()
    (root / "tiny.json").write_bytes(manifest)
    ms, mh = digest(manifest)
    model_words = {"summary": "A stand-in.", "good_at": "Tests", "licence": "Apache-2.0",
                   "context": 4096, "native_context": 32768}
    return {
        "licence_policy": "config/licences.yaml", "idle_minutes": 15,
        "runtimes": {
            "llama_cpp": {
                "label": "llama.cpp", "summary": "Light.", "best_at": "Small", "version": "1.0.0 (b12359)",
                "licence": "MIT", "source": "https://example.invalid/llama",
                "url": (root / "llama.tar.gz").as_uri(), "size": size, "sha256": sha,
                "unpack": "tar.gz", "binary": "llama-b1/llama-server",
                "binary_sha256": hashlib.sha256(program).hexdigest(),
                "models": {
                    "small": {"label": "Small model", "family": "alibaba", "memory_mb": 1024,
                              "source": (hf / "small").as_uri(), "revision": "rev1",
                              "files": [small], **model_words},
                    "huge": {"label": "Huge model", "family": "openai", "memory_mb": 10_000_000,
                             "source": (hf / "big").as_uri(), "revision": "rev2",
                             "files": [big], **model_words},
                    "gemma": {"label": "Gemma", "family": "google", "memory_mb": 1024,
                              "source": (hf / "big").as_uri(), "revision": "rev2",
                              "files": [big], **model_words, "licence": "Gemma"},
                }},
            "ollama": {
                "label": "Ollama", "summary": "Popular.", "best_at": "Library", "version": "0.40.17",
                "licence": "MIT", "url": (root / "llama.tar.gz").as_uri(), "size": size,
                "sha256": sha, "unpack": "tar.gz", "binary": "llama-b1/llama-server",
                "registry": registry or reg.as_uri(),
                "models": {"tiny": {"label": "Tiny", "name": "tiny:1b", "family": "ibm",
                                    "memory_mb": 1024, "size": sum(x["size"] for x in layers) + cs,
                                    "manifest": {"path": str(root / "tiny.json"), "size": ms,
                                                 "sha256": mh}, **model_words}}},
            "vllm": {
                "label": "vLLM", "summary": "Fast on NVIDIA.", "best_at": "Speed", "version": "0.33.0",
                "licence": "Apache-2.0", "area": "contrib", "needs": "nvidia",
                "requirements": "config/local_models/vllm-x86_64.txt", "download_size": 4_000_000_000,
                "models": {"q": {"label": "Q", "family": "alibaba", "memory_mb": 2048, "gpu_mb": 4096,
                                 "source": (hf / "small").as_uri(), "revision": "rev1",
                                 "files": [small], **model_words}}},
        }}


# A stand-in registry blob's file name, by its digest: sha256:<digest> as its URL names it; on
# Windows, where ':' in a file name names a stream and a file URL may not hold one, sha256-<digest>
# (served under its URL's name: _serve_registry).
BLOB = "sha256-{}" if sys.platform == "win32" else "sha256:{}"


# Returns: A server of the registry folder ``reg`` over HTTP on 127.0.0.1, each blob by its URL's
#   name (BLOB), and its URL. The caller shuts it down.
def _serve_registry(reg: Path) -> tuple[ThreadingHTTPServer, str]:
    class Files(BaseHTTPRequestHandler):
        # Answers a GET with the file at its path, or 404.
        def do_GET(self):
            rel = self.path.lstrip("/").replace("sha256:", "sha256-")
            f = reg / rel
            if ".." in rel.split("/") or not f.is_file():
                self.send_error(404)
                return
            data = f.read_bytes()
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        # Says nothing on stderr.
        def log_message(self, *args):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Files)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


@pytest.fixture
def world(tmp_path, monkeypatch):
    # (On Windows the registry over HTTP, its blobs' names holding no ':': BLOB.)
    srv, url = _serve_registry(tmp_path / "pins" / "registry") if sys.platform == "win32" \
        else (None, None)
    pins = make_pins(tmp_path / "pins", url)
    monkeypatch.setenv("HASKAP_TOOLCHAINS", str(tmp_path / "toolchains"))
    monkeypatch.setattr(catalogue, "declared", lambda: pins)
    machine = {"m": hardware.Machine(memory_mb=16384)}
    monkeypatch.setattr(hardware, "probe", lambda: machine["m"])
    # The runtime's self-check prints the version without running anything here.
    said = "version: 1.0.0-dev (build 12359)\nollama version is 0.40.17"
    monkeypatch.setattr(install, "run_confined", lambda argv, readable, timeout=60: (0, said))
    trials = []
    monkeypatch.setattr(server, "trial", lambda r, m, rt_home=None, m_home=None: (
        trials.append((r.id, m.id, str(m_home))) or {"answer": "ready", "seconds": 0.1}))
    install._JOB.clear()
    yield {"pins": pins, "machine": machine, "trials": trials, "tmp": tmp_path}
    install._CANCEL.set()
    install._JOB.clear()
    if srv is not None:
        srv.shutdown()
        srv.server_close()


# Returns: The stand-in server program's argv for port (recording requests in seen).
def standin_argv(port: int, alias: str, seen: Path) -> list[str]:
    return [sys.executable, "-I", "-c", STANDIN, "--port", str(port), "--alias", alias, str(seen)]
