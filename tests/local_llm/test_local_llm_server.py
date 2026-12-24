# tests/local_llm/test_local_llm_server.py
# Purpose: The model server Haskap runs, on a stand-in server program: started on demand when a request needs the picked model (never before), reused while it runs, its state said in words (Not running, Starting, Ready, Stopped after being idle), stopped by the idle watcher, replaced when another model is picked; a request through Haskap's real proxy goes to it with no key, recorded with the pinned model's family and priced at $0; the family of a Haskap-run model is its pin's, never "local"; and the command a real server is given (its address, alias and context) and how it is wrapped (loopback-only confinement, its folders readable, a memory-limited scope).
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.local_llm import catalogue, install, server, settings
from harness.providers import local_models
from harness.review.families import model_family
from harness.runtime import confine, proxy
from tests.local_llm.world import standin_argv, world  # noqa: F401


@pytest.fixture
def running(world, monkeypatch, tmp_path):  # noqa: F811
    # llama.cpp and its small model installed and picked; the server is the stand-in program,
    # started without the confinement and scope (wrap is checked on its own below).
    r = catalogue.runtime("llama_cpp")
    install.install_runtime(r)
    install.install_model(r, r.model("small"))
    settings.save(way="haskap", runtime="llama_cpp", model="small")
    seen = tmp_path / "seen.jsonl"
    starts = []

    def command(rt, m, port, scratch, rt_home=None, m_home=None):
        starts.append(m.id)
        return standin_argv(port, m.served, seen), "/health", "/v1"

    monkeypatch.setattr(server, "command", command)
    monkeypatch.setattr(server, "wrap", lambda argv, **kw: argv)
    # An earlier test's watcher (same process) is not this one's.
    server._WATCHING.clear()
    yield {"r": r, "seen": seen, "starts": starts}
    server.stop()
    server._WATCHING.clear()


def test_nothing_runs_until_a_request_needs_it(running):
    assert server.state()["state"] == "not_running" and server.state()["words"] == "Not running"
    # Reading the connection (Settings, the model list) starts nothing.
    setup = local_models.load()
    assert setup.managed == "small" and setup.models == ("small",) and setup.address == ""
    assert local_models.base_url() == "" and not running["starts"]


def test_prepare_starts_it_once_and_it_is_reused(running):
    assert local_models.prepare() == ""
    base = local_models.base_url()
    assert base.startswith("http://127.0.0.1:") and base.endswith("/v1")
    st = server.state()
    assert st["state"] == "ready" and st["words"] == "Ready" and st["model"] == "small"
    assert local_models.prepare() == "" and local_models.base_url() == base
    assert running["starts"] == ["small"]


def test_the_idle_watcher_stops_it_and_says_so(running, monkeypatch):
    monkeypatch.setattr(server, "WATCH_SECONDS", 0.05)
    monkeypatch.setattr(catalogue, "idle_minutes", lambda decl=None: 0.001)
    server.ensure()
    end = time.monotonic() + 10
    while time.monotonic() < end and server.state()["state"] != "idle":
        time.sleep(0.05)
    st = server.state()
    assert (st["state"], st["words"]) == ("idle", "Stopped after being idle")
    # The next request starts it again.
    assert local_models.prepare() == "" and running["starts"] == ["small", "small"]


def test_picking_another_model_stops_the_running_one(running):
    from harness.local_llm import route

    catalogue.declared()["runtimes"]["llama_cpp"]["models"]["huge"]["memory_mb"] = 1024
    r = catalogue.runtime("llama_cpp")
    install.install_model(r, r.model("huge"))
    server.ensure()
    first = server.read_state()["pid"]
    assert route.answer({"op": "pick", "model": "huge"})[0] == 200
    assert server.state()["state"] == "ended" and not server._alive(first)
    server.ensure()
    assert running["starts"][-1] == "huge"


def test_a_request_through_the_proxy_goes_to_it_free_and_recorded(running, monkeypatch):
    from harness.runtime import dispatch_gate

    monkeypatch.setattr(dispatch_gate, "decide", lambda *a, **k: SimpleNamespace(
        ok=True, billing="api", state="on", reason="", code=""))
    with proxy.Proxy({local_models.KEY_ENV: "sk-not-for-haskaps-model-0123456789"},
                     generations={}) as p:
        token, _ = p.state.mint(role="entry:e", entry_id="e", ttl=60, adapter="local")
        req = urllib.request.Request(p.base_url + "/chat/completions", data=json.dumps({
            "model": "small", "max_tokens": 20,
            "messages": [{"role": "user", "content": "hi"}]}).encode(),
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as resp:
            doc = json.loads(resp.read())
        call = p.state.calls[-1]
    assert doc["choices"][0]["message"]["content"] == "ready"
    sent = [json.loads(x) for x in running["seen"].read_text(encoding="utf-8").splitlines()]
    # Started on demand by this request; the saved key of "your own server" is never sent here.
    assert running["starts"] == ["small"]
    assert [s["path"] for s in sent] == ["/v1/chat/completions"] and sent[0]["auth"] is None
    assert (call.provider, call.model, call.status) == ("local", "local/small", 200)
    assert call.family == "alibaba" and call.calculated_usd == 0.0


def test_a_request_is_refused_unsent_when_no_model_is_picked(world, monkeypatch):  # noqa: F811
    from harness.runtime import dispatch_gate

    settings.save(way="haskap")
    monkeypatch.setattr(dispatch_gate, "decide", lambda *a, **k: SimpleNamespace(
        ok=True, billing="api", state="on", reason="", code=""))
    with proxy.Proxy({}, generations={}) as p:
        token, _ = p.state.mint(role="entry:e", entry_id="e", ttl=60, adapter="local")
        req = urllib.request.Request(p.base_url + "/chat/completions", data=b'{"model":"x"}',
                                     headers={"Authorization": f"Bearer {token}",
                                              "Content-Type": "application/json"})
        with pytest.raises(urllib.error.HTTPError) as got:
            urllib.request.urlopen(req, timeout=30)
    assert got.value.code == 502 and "not set up" in got.value.read().decode()


def test_a_server_that_does_not_start_says_why(running, monkeypatch):
    import sys

    monkeypatch.setattr(server, "command", lambda *a, **k: (
        [sys.executable, "-I", "-c", "import sys; print('no such model file'); sys.exit(3)"],
        "/health", "/v1"))
    assert "ended while starting (exit 3)" in local_models.prepare()
    st = server.state()
    assert st["state"] == "failed" and "no such model file" in st["words"]


def test_the_family_is_the_pinned_models_never_local(world):  # noqa: F811
    assert local_models.family("small") == "alibaba"
    assert local_models.family("local/tiny:1b") == "ibm"
    assert model_family("local/small") == "alibaba"
    # The real pins too.
    from harness.runtime import toolchains

    real = toolchains.declared()["local_models"]
    for rid, r in real["runtimes"].items():
        for mid, m in r["models"].items():
            name = m.get("name") or mid
            assert m["family"] in ("alibaba", "ibm", "openai"), (rid, mid)
            assert local_models.family(name) != "local"


def test_the_real_commands_name_the_model_its_address_and_context(world, tmp_path):  # noqa: F811
    from harness.local_llm import hardware
    from harness.local_llm.catalogue import Model, Runtime

    m = Model(id="qwen3.5-0.8b", runtime="llama_cpp", label="Q", family="alibaba",
              licence="Apache-2.0", files=({"path": "q.gguf", "size": 1, "sha256": "0"},),
              context=32768)
    r = Runtime(id="llama_cpp", label="llama.cpp", licence="MIT", version="1",
                binary="llama-b1/llama-server")
    argv, health, base = server.command(r, m, 4567, tmp_path, tmp_path / "rt", tmp_path / "m")
    assert argv[0] == str(tmp_path / "rt" / "llama-b1" / "llama-server")
    assert argv[argv.index("--host") + 1] == "127.0.0.1" and argv[argv.index("--port") + 1] == "4567"
    assert argv[argv.index("--alias") + 1] == "qwen3.5-0.8b"
    assert argv[argv.index("--ctx-size") + 1] == "32768" and (health, base) == ("/health", "/v1")
    # The conversations it keeps for agents that take turns stay within what the computer can spare.
    assert argv[argv.index("--cache-ram") + 1] == str(hardware.kept_mb(m))
    small, big = (hardware.Machine(memory_mb=mb, nvidia=False, gpu_name="", gpu_mb=0) for mb in (4096, 65536))
    assert (hardware.kept_mb(m, small), hardware.kept_mb(m, big)) == (256, 4096)
    o = Model(id="tiny", runtime="ollama", label="T", family="ibm", licence="MIT", name="tiny:1b",
              context=4096)
    argv, health, _ = server.command(Runtime(id="ollama", label="Ollama", licence="MIT",
                                             version="1", binary="bin/ollama"), o, 4567, tmp_path,
                                     tmp_path / "rt", tmp_path / "m")
    assert argv[0] == "/usr/bin/env" and "OLLAMA_HOST=127.0.0.1:4567" in argv
    # Its models folder is in its scratch: the model's blobs and manifests linked (the model's
    # own folder stays read-only), and the metadata cache Ollama writes on a first load its own.
    assert f"OLLAMA_MODELS={tmp_path / 'models'}" in argv and argv[-1] == "serve"
    for part in ("blobs", "manifests"):
        assert (tmp_path / "models" / part).readlink() == tmp_path / "m" / "models" / part
    assert (tmp_path / "models" / "metadata").is_dir()
    v = Model(id="qwen3.5-4b", runtime="vllm", label="Q", family="alibaba", licence="Apache-2.0",
              files=({"path": "x", "size": 1, "sha256": "0"},), context=32768,
              tool_parser="qwen3_coder", reasoning_parser="qwen3")
    vargv, _vhealth, vbase = server.command(Runtime(id="vllm", label="vLLM", licence="Apache-2.0",
                                                version="1", binary="bin/python"), v, 4567,
                                        tmp_path, tmp_path / "rt", tmp_path / "m")
    # Its tool calls parsed as tool calls and its reasoning kept apart (its pin's parsers).
    assert "--enable-auto-tool-choice" in vargv
    assert vargv[vargv.index("--tool-call-parser") + 1] == "qwen3_coder"
    assert vargv[vargv.index("--reasoning-parser") + 1] == "qwen3"
    assert vargv[vargv.index("--served-model-name") + 1] == "qwen3.5-4b" and vbase == "/v1"
    assert health == "/api/version"


@pytest.mark.skipif(sys.platform == "win32", reason="a systemd scope and Linux's "
                    "confinement; Windows has neither (no local model runtime is pinned for it)")
def test_wrap_confines_it_to_loopback_its_folders_and_a_memory_limit(world, monkeypatch, tmp_path):  # noqa: F811
    from harness.runtime import confine_check, memory_limit

    monkeypatch.setattr(memory_limit, "problem", lambda: "")
    monkeypatch.setattr(memory_limit, "current_slice", lambda cgroup_text=None: "app.slice")
    monkeypatch.setattr(confine_check, "require_confined", lambda site: None)
    rt, mh = tmp_path / "rt", tmp_path / "m"
    rt.mkdir()
    mh.mkdir()
    argv = server.wrap(["prog", "--port", "1"], memory_mb=2048, unit="haskap-entry-x-0123456789ab",
                       scratch=tmp_path, readable=[rt, mh])
    assert "MemoryMax=2048M" in argv and "MemorySwapMax=0" in argv
    assert "--loopback" in argv and "--no-network" not in argv and "--open" not in argv
    reads = [argv[i + 1] for i, a in enumerate(argv) if a == "--read"]
    assert str(rt) in reads and str(mh) in reads
    writes = [argv[i + 1] for i, a in enumerate(argv) if a == "--write"]
    assert writes == [str(tmp_path)]
    assert argv[-3:] == ["prog", "--port", "1"]


def test_without_a_memory_limit_it_does_not_start(world, monkeypatch, tmp_path):  # noqa: F811
    from harness.runtime import memory_limit

    monkeypatch.setattr(memory_limit, "problem", lambda: "no systemd here")
    with pytest.raises(server.ServerError, match="memory limit here, so it does not start"):
        server.wrap(["prog"], memory_mb=1, unit="u", scratch=tmp_path, readable=[])


@pytest.mark.skipif(sys.platform == "win32", reason="Linux's seccomp network supervisor "
                    "(confine_net)")
def test_the_loopback_network_reaches_only_its_own_trees_listeners():
    import ipaddress
    import socket

    from harness.runtime import confine_net

    def addr(ip, port):
        return confine_net._sockaddr(ipaddress.ip_address(ip), port)

    pol = confine_net.Policy(None, [], True, loopback=True)
    # An internet address, a LAN address and cloud metadata: refused at once.
    for ip, port in (("93.184.216.34", 443), ("192.168.1.9", 80), ("169.254.169.254", 80)):
        assert pol.inet(addr(ip, port)) == 13, ip
    # A loopback port where nothing listens: refused as such; one held by another process
    # (this test's own listener, outside the confined tree): refused.
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen()
        port = s.getsockname()[1]
        assert pol.inet(addr("127.0.0.1", port)) == 13
    # Without the loopback mode, no network at all reaches loopback either.
    assert confine_net.Policy(None, [], True).inet(addr("127.0.0.1", 9)) == 13
    assert "--loopback" in confine.command(["x"], [], net=confine.LOOPBACK)


def test_the_status_and_words_say_starting_while_it_starts(running, monkeypatch):
    seen = []
    real = server._healthy

    def slow(base, path, timeout=3.0):
        seen.append(server.state()["words"])
        return real(base, path, timeout)

    monkeypatch.setattr(server, "_healthy", slow)
    server.ensure()
    assert "Starting" in seen and server.state()["words"] == "Ready"


def test_model_path_is_its_file_or_its_store(world):  # noqa: F811
    small = catalogue.model("llama_cpp", "small")
    assert catalogue.model_path(small).name == "small.gguf"
    assert catalogue.model_path(catalogue.model("ollama", "tiny")).name == "models"
    assert Path(catalogue.model_path(catalogue.model("vllm", "q"))).name == "model"


# A stand-in model server that, before it serves, tries to reach another service on this
# computer (a loopback port it did not open) and a public address, and tries to read a file in the
# home folder; GET /probe says what happened.
PROBE_SERVER = r'''
import json, socket, sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
port, other, secret = int(sys.argv[1]), int(sys.argv[2]), sys.argv[3]
seen = {}
for name, addr in (("other_service", ("127.0.0.1", other)), ("internet", ("93.184.216.34", 443))):
    try:
        socket.create_connection(addr, timeout=3).close(); seen[name] = "connected"
    except OSError as e:
        seen[name] = type(e).__name__
try:
    open(secret).read(); seen["home_file"] = "read"
except OSError as e:
    seen["home_file"] = type(e).__name__
class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_GET(self):
        out = json.dumps(seen if self.path == "/probe" else {"ok": True}).encode()
        self.send_response(200); self.send_header("Content-Length", str(len(out))); self.end_headers()
        self.wfile.write(out)
ThreadingHTTPServer(("127.0.0.1", port), H).serve_forever()
'''


# The real wrap, with a stand-in server: it serves on its loopback port and the proxy side reaches
# it, while it reaches no other service of this computer, no internet address, and no file of the
# home folder; it runs in a memory-limited scope that stopping removes.
def test_the_real_confinement_lets_it_serve_and_reach_nothing_else(world, monkeypatch, tmp_path):  # noqa: F811
    import socket
    import sys

    from harness.runtime import memory_limit

    if memory_limit.problem() or confine.abi() < 6:
        pytest.skip("no memory limit or Landlock ABI 6 here")
    secret = __import__("pathlib").Path.home() / ".haskap-local-llm-test-secret"
    secret_made = not secret.exists()
    if secret_made:
        secret.write_text("not for the model server", encoding="utf-8")
    other = socket.socket()
    other.bind(("127.0.0.1", 0))
    other.listen()
    try:
        r = catalogue.runtime("llama_cpp")
        install.install_runtime(r)
        install.install_model(r, r.model("small"))
        settings.save(way="haskap", runtime="llama_cpp", model="small")
        monkeypatch.setattr(server, "command", lambda rt, m, port, scratch, rt_home=None, m_home=None: (
            [sys.executable, "-I", "-c", PROBE_SERVER, str(port), str(other.getsockname()[1]),
             str(secret)], "/health", "/v1"))
        server._WATCHING.clear()
        base = server.ensure()
        st = server.read_state()
        assert st["unit"] and server._alive(st["pid"], st["unit"])
        with urllib.request.urlopen(base.removesuffix("/v1") + "/probe", timeout=10) as resp:
            probe = json.loads(resp.read())
        assert probe["other_service"] != "connected" and probe["internet"] != "connected", probe
        assert probe["home_file"] != "read", probe
        server.stop()
        assert not server._alive(st["pid"], st["unit"])
    finally:
        other.close()
        server.stop()
        server._WATCHING.clear()
        if secret_made:
            secret.unlink(missing_ok=True)
