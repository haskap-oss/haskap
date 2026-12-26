# tests/entries/test_tool_routes.py
# Purpose: Checks how an entry's own tools reach model providers through Haskap's proxy
#   (harness.entries.manifest's header): ``tool_routes`` (a tool that honours a base-URL
#   variable is given the run's proxy and a grant token of the run on that provider) and
#   ``intercept`` (a tool that hard-codes a provider's address: in its jail the name resolves
#   to the in-jail forwarder, which ends TLS with a certificate from the run's own authority
#   and hands the request to the proxy on the run's grant). Manifest checks; the authority (its
#   key never written, each host's certificate signed by it); the forwarder's resolver answer,
#   request rewriting and launch; the broker (transparent network, trust variables, only
#   declared hosts); and, through the real proxy against a local OpenRouter stand-in, a tool
#   with a hard-coded https://openrouter.ai address in a real jail, and a tool that honours
#   OPENROUTER_BASE_URL, each metered on the run's grant and recorded, a request with no grant
#   refused.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Nothing is called or billed: the provider is a stand-in on loopback.

from __future__ import annotations

import importlib.util
import json
import os
import socket
import ssl
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from harness.entries import broker, install, intercept, manifest
from harness.runtime import jail, winsock_unix

KEY = "sk-or-v1-standin-key-never-real-0001"
MODEL = "anthropic/claude-sonnet-5.5"


def _forwarder():
    from harness.platform.linux import netjail_forward

    spec = importlib.util.spec_from_file_location("nf_test", netjail_forward.__file__)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ------------------------------------------------------------------ manifest

@pytest.mark.parametrize("route, why", [
    ({"provider": "somewhere", "base_url_env": "A_URL", "key_env": "A_KEY"}, "provider"),
    ({"provider": "openrouter", "base_url_env": "PATH", "key_env": "A_KEY"}, "variable"),
    ({"provider": "openrouter", "base_url_env": "lower", "key_env": "A_KEY"}, "variable"),
    ({"provider": "openrouter", "base_url_env": "SAME", "key_env": "SAME"}, "two variables"),
])
def test_a_tool_route_is_checked(route, why):
    manifest.ToolRoute(provider="openrouter", base_url_env="OPENROUTER_BASE_URL",
                       key_env="OPENROUTER_API_KEY")
    with pytest.raises(ValueError, match=why):
        manifest.ToolRoute(**route)


def test_intercepted_hosts_are_model_providers_haskap_stands_in_for():
    good = manifest.ToolRoute(provider="openrouter", base_url_env="A_URL", key_env="A_KEY")
    manifest._model_tools((good,), ("openrouter.ai", "api.openai.com"))
    for hosts in (("example.org",), ("api.mistral.ai",), ("openrouter.ai", "openrouter.ai")):
        with pytest.raises(ValueError):
            manifest._model_tools((), hosts)
    with pytest.raises(ValueError, match="twice"):
        manifest._model_tools((good, good), ())
    assert set(manifest.INTERCEPT_HOSTS) <= manifest.MODEL_HOSTS


# ------------------------------------------------------------------ the run's authority

def test_the_runs_authority_signs_each_host_and_its_key_is_never_written(tmp_path):
    where = intercept.prepare(tmp_path / "ic", ["openrouter.ai", "api.openai.com"],
                              {"openrouter": "hx-a", "openai": "hx-b"})
    routes = json.loads((where / intercept.ROUTES).read_text(encoding="utf-8"))
    assert routes == {"openrouter.ai": {"provider": "openrouter", "strip": "/api/v1",
                                        "token": "hx-a"},
                      "api.openai.com": {"provider": "openai", "strip": "/v1", "token": "hx-b"}}
    # Only the hosts' keys are written, one in each host's file; the authority's never is.
    keys = [p.name for p in where.iterdir() if b"PRIVATE KEY" in p.read_bytes()]
    assert sorted(keys) == ["host-api.openai.com.pem", "host-openrouter.ai.pem"]
    assert b"PRIVATE KEY" not in (where / intercept.CA_FILE).read_bytes()
    assert (where / intercept.BUNDLE).read_bytes().endswith((where / intercept.CA_FILE)
                                                            .read_bytes())
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert oct(where.stat().st_mode & 0o777) == "0o700"
    # Each host's certificate is trusted through the run's authority, for that host.
    srv = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    srv.load_cert_chain(where / "host-openrouter.ai.pem")
    cli = ssl.create_default_context(cafile=str(where / intercept.CA_FILE))
    a, b = socket.socketpair()
    out = {}

    def serve():
        with srv.wrap_socket(a, server_side=True) as s:
            out["got"] = s.recv(5)

    t = threading.Thread(target=serve)
    t.start()
    with cli.wrap_socket(b, server_hostname="openrouter.ai") as c:
        c.sendall(b"hello")
        # (Closed once it is read: Windows resets a connection closed with the server's session
        # tickets unread, and the reset drops what the server had not read yet.)
        t.join(10)
    assert out["got"] == b"hello"
    env = intercept.ca_env(Path("/run/x"))
    assert env["SSL_CERT_FILE"] == env["REQUESTS_CA_BUNDLE"] == str(Path("/run/x/bundle.pem"))
    assert env["NODE_EXTRA_CA_CERTS"] == str(Path("/run/x/ca.pem"))
    with pytest.raises(ValueError):
        intercept.prepare(tmp_path / "x", ["openrouter.ai"], {})


# ------------------------------------------------------------------ the forwarder

def test_the_forwarder_answers_and_rewrites_an_intercepted_host(tmp_path):
    nf = _forwarder()
    where = intercept.prepare(tmp_path / "ic", ["openrouter.ai"], {"openrouter": "hx-grant"})
    nf.load_intercept(str(where))
    # The resolver answers an intercepted name with its own address, asking nothing.
    query = (b"\x12\x34\x01\x00\x00\x01\x00\x00\x00\x00\x00\x00"
             b"\x0aopenrouter\x02ai\x00\x00\x01\x00\x01")
    answer = nf._answer("/nonexistent.sock", query)
    assert answer.endswith(socket.inet_aton(nf.INTERCEPT_ADDRESS))
    # The request: its path in the proxy's form, every key replaced by the grant's.
    lines = ["POST https://openrouter.ai/api/v1/chat/completions?key=leak&x=1 HTTP/1.1",
             "Host: openrouter.ai", "Authorization: Bearer sk-or-hardcoded",
             "x-api-key: leak", "Content-Type: application/json", "Content-Length: 2"]
    out = nf._to_proxy(lines, b"{}", nf.INTERCEPT["routes"]["openrouter.ai"]).decode()
    head, _, body = out.partition("\r\n\r\n")
    assert head.splitlines()[0] == "POST /chat/completions?x=1 HTTP/1.1"
    assert "Authorization: Bearer hx-grant" in head and "Host: 127.0.0.1" in head
    assert "leak" not in out and "sk-or-hardcoded" not in out and body == "{}"
    # Its launch names the folder, read-only in the jail.
    fwd = jail.Forward(socket=tmp_path / "s", forwarder=Path("/f.py"), port=1, python="py",
                       transparent=True, intercept=where)
    argv = fwd.wrap(["tool"])
    assert argv[argv.index("--intercept") + 1] == jail.Forward.intercept_inside
    if sys.platform == "win32":
        return      # (no bind mounts: harness.platform.windows.windows_jail names it there instead)
    m = fwd.mounts()
    assert m[m.index(str(where)) + 1] == jail.Forward.intercept_inside


# ------------------------------------------------------------------ the broker

def _req(tmp_path, monkeypatch, hosts):
    from tests.entries.test_impeccable_pack import _standin_install

    inst, ws, ptmp = tmp_path / "inst", tmp_path / "run" / "ws", tmp_path / "ptmp"
    for d in (ws, ptmp):
        d.mkdir(parents=True)
    engine = _standin_install(inst)
    if sys.platform == "win32":
        # (The engine's name there: the manifest's Windows tool is bin/impeccable.exe.)
        engine.with_name("impeccable.exe").write_bytes(b"MZ")
    (ptmp / "relay.sock").touch()
    monkeypatch.setattr(install, "installed", lambda e: inst)
    monkeypatch.setattr(install, "interpreter_root", lambda p: None)
    intercept.prepare(ptmp / "ic", hosts, {"openrouter": "hx-a", "openai": "hx-b"})
    b = broker.Broker(ptmp / "b.sock", private_tmp=ptmp, writable=[tmp_path / "run"])
    return b, {"op": "launch", "entry": "claude-code", "pack": "impeccable",
               "proxy_socket": "/tmp/relay.sock", "intercept_dir": "/tmp/ic",
               "plan": {"argv": [str(ws / "tool.exe") if sys.platform == "win32"
                                 else "/bin/true"],
                        "env": {}, "chdir": str(ws), "ro": [],
                        "rw": [str(ws)]}}


def test_the_broker_stands_in_only_for_hosts_the_manifest_names(tmp_path, monkeypatch):
    from harness.entries import registry

    if sys.platform == "darwin":
        # macOS has no network namespace to send a tool's connections to Haskap: on a Mac an
        # entry that has Haskap stand in for hosts runs in this Mac's Linux VM, whose broker
        # is this one, and the Mac's own interception is refused before anything is made
        # (its broker's refusal: tests/platform/macos/test_macos_broker.py).
        with pytest.raises(ValueError, match="needs a Linux network namespace"):
            intercept.prepare(tmp_path / "ic", ["openrouter.ai"], {"openrouter": "hx-a"})
        assert not (tmp_path / "ic").exists()
        return
    real = registry.get("impeccable")
    pack = real.manifest.pack.model_copy(update={"intercept": ("openrouter.ai",)})
    m = real.manifest.model_copy(update={"pack": pack})
    fake = registry.Entry(manifest=m, adapter_dir=real.adapter_dir, source_dir=real.source_dir)
    get = registry.get
    monkeypatch.setattr(registry, "get",
                        lambda i, base=None: fake if i == "impeccable" else get(i, base))
    b, req = _req(tmp_path, monkeypatch, ["openrouter.ai"])
    cmd, env, _tok = b.command(req)
    if sys.platform == "win32":
        # An AppContainer has no network of its own: a client CONNECTs through its proxy, and
        # its forwarder stands in for the host (the folder read only, its program told where
        # it is); the host is not left out of the proxy.
        where = str((tmp_path / "ptmp" / "ic").resolve())
        assert env["SSL_CERT_FILE"] == str(Path(where) / "bundle.pem")
        plan = json.loads(Path(cmd[-1]).read_text(encoding="utf-8"))
        assert plan["forward"]["intercept"] == where
        assert env["HTTPS_PROXY"] == f"http://127.0.0.1:{plan['forward']['port']}"
        assert "openrouter.ai" not in env["NO_PROXY"]
    else:
        assert env["SSL_CERT_FILE"] == f"{jail.Forward.intercept_inside}/bundle.pem"
        assert "--intercept" in cmd and str((tmp_path / "ptmp" / "ic").resolve()) in cmd
    # A host the manifest does not name is refused.
    b2, req2 = _req(tmp_path / "two", monkeypatch, ["openrouter.ai", "api.openai.com"])
    with pytest.raises(broker.Refused, match="may not stand in"):
        b2.command(req2)


# On the run's own plan sign-in, the agent's own client reaches its plan's real host: only the
# commands it runs are sent to Haskap's stand-in for it (Scientific Skills on the Claude plan).
def test_a_plans_own_client_is_never_sent_to_haskaps_stand_in_for_its_host(monkeypatch):
    from adapters._shared.injail import tool_shell

    env = {"NO_PROXY": "127.0.0.1,localhost", "PATH": "/usr/bin"}
    hosts = ("openrouter.ai", "api.anthropic.com")
    got = broker.stood_in_directly(env, hosts, signin=True)
    assert got == {"NO_PROXY": "127.0.0.1,localhost,openrouter.ai",
                   "HASKAP_TOOL__NO_PROXY": "127.0.0.1,localhost,api.anthropic.com,openrouter.ai"}
    for k in list(os.environ):
        if k.upper() == "NO_PROXY" or k.startswith("HASKAP_TOOL__"):
            monkeypatch.delenv(k)
    for k, v in got.items():
        monkeypatch.setenv(k, v)
    assert tool_shell.command_env()["NO_PROXY"] == got["HASKAP_TOOL__NO_PROXY"]
    # On any other connection, and for hosts that are no plan's, one list for both.
    assert broker.stood_in_directly(env, hosts, signin=False) == {
        "NO_PROXY": "127.0.0.1,localhost,api.anthropic.com,openrouter.ai"}
    assert broker.stood_in_directly(env, ("openrouter.ai",), signin=True) == {
        "NO_PROXY": "127.0.0.1,localhost,openrouter.ai"}


# ------------------------------------------------------------------ through the proxy

class _OpenRouter:
    def __init__(self):
        seen = self.seen = []

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                seen.append((self.path, self.headers.get("Authorization"), body))
                out = json.dumps({"id": "x", "object": "chat.completion", "model": body["model"],
                                  "choices": [{"index": 0, "finish_reason": "stop",
                                               "message": {"role": "assistant",
                                                           "content": "from-openrouter"}}],
                                  "usage": {"prompt_tokens": 10, "completion_tokens": 2,
                                            "total_tokens": 12}}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def _proxy(tmp_path, monkeypatch, up):
    from harness.record.budget import Ledger
    from harness.runtime import proxy as proxy_mod

    monkeypatch.setitem(proxy_mod.UPSTREAM, "openrouter", up.url + "/api/v1")
    led = Ledger(run_usd_ceiling=5.0, stage_usd_ceilings={}, envelope_usd=5.5)
    led.admit(call_id="call-t", stage="build", role="entry", model=f"openrouter/{MODEL}")
    p = proxy_mod.Proxy({"OPENROUTER_API_KEY": KEY}, log_path=tmp_path / "proxy.jsonl",
                        run_id="run-t", ledger=led).start()
    token, _ = p.state.mint(role="entry:demo", entry_id="demo", call_id="call-t",
                            adapter="openrouter")
    return p, led, token


# A Unix socket that joins each connection to the proxy's port: the run's way out, as the
# jail's forwarder sees it.
def _relay(path: Path, port: int):
    srv = winsock_unix.unix_listen(str(path), 16)

    def pipe(a, b):
        try:
            while data := a.recv(65536):
                b.sendall(data)
        except OSError:
            pass
        finally:
            for s in (a, b):
                try:
                    s.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

    def run():
        while True:
            try:
                c, _ = srv.accept()
            except OSError:
                return
            up = socket.create_connection(("127.0.0.1", port))
            threading.Thread(target=pipe, args=(c, up), daemon=True).start()
            threading.Thread(target=pipe, args=(up, c), daemon=True).start()

    threading.Thread(target=run, daemon=True).start()
    return srv


def _records(tmp_path):
    return [json.loads(x) for x in (tmp_path / "proxy.jsonl").read_text(encoding="utf-8").splitlines()]


TOOL = """
import json, os, sys, urllib.request, urllib.error
base = os.environ.get("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1")
key = os.environ.get("OPENROUTER_API_KEY", "sk-or-hardcoded-in-the-tool")
req = urllib.request.Request(base.rstrip("/") + "/chat/completions", method="POST",
    data=json.dumps({"model": sys.argv[1], "max_tokens": 32,
                     "messages": [{"role": "user", "content": "hi"}]}).encode(),
    headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"})
try:
    with urllib.request.urlopen(req, timeout=60) as r:
        print(json.loads(r.read())["choices"][0]["message"]["content"])
except urllib.error.HTTPError as e:
    print("refused", e.code)
"""


def _netjail_ready() -> bool:
    from tests.entries.test_web_way_out import _netjail_ready as ready

    return ready()


def _jail_ready() -> bool:
    if sys.platform == "win32":
        from harness.platform.windows import windows_jail

        return not windows_jail.problem()
    return _netjail_ready()


@pytest.mark.skipif(not _jail_ready(), reason="no sandbox, or ip and nft are missing")
def test_a_tool_with_a_hard_coded_openrouter_address_reaches_the_proxy_in_its_jail(
        tmp_path, monkeypatch):
    from pathlib import PurePosixPath

    from harness.platform.linux import netjail_forward

    up = _OpenRouter()
    p, led, token = _proxy(tmp_path, monkeypatch, up)
    sock = _relay(tmp_path / "way.sock", int(p.base_url.rsplit(":", 1)[1]))
    where = intercept.prepare(tmp_path / "ic", ["openrouter.ai"], {"openrouter": token})
    tool = tmp_path / "tool.py"
    tool.write_text(TOOL, encoding="utf-8")
    env = {"PATH": "/usr/bin:/bin",
           **intercept.ca_env(PurePosixPath(jail.Forward.intercept_inside))}
    if sys.platform == "win32":
        # An AppContainer has no network of its own: the tool's client CONNECTs through its
        # proxy (its forwarder, the jail's one way out), which stands in for the host.
        python = sys.executable
        transparent = False
        env.update({"SYSTEMROOT": os.environ["SYSTEMROOT"],
                    "HTTPS_PROXY": "http://127.0.0.1:18080"})
    else:
        python, transparent = "/usr/bin/python3", True
    fwd = jail.Forward(socket=tmp_path / "way.sock", forwarder=Path(netjail_forward.__file__),
                       port=18080, python=python, transparent=transparent, intercept=where)
    # (A Windows jail starts only in a folder it is given.)
    mounts = (jail.ro(tmp_path),) if sys.platform == "win32" else (jail.ro(tool),)
    spec = jail.JailSpec(chdir=tmp_path, mounts=mounts, forward=fwd)
    argv = jail.argv(spec, [python, "-I", str(tool), MODEL], missing=RuntimeError())
    try:
        got = subprocess.run(argv, capture_output=True, text=True, timeout=120, check=False,
                             env=env)
    finally:
        p.stop()
        up.close()
        sock.close()
    assert got.stdout.strip() == "from-openrouter", got.stdout + got.stderr[-2000:]
    path, auth, body = up.seen[0]
    assert path == "/api/v1/chat/completions" and auth == f"Bearer {KEY}"
    assert body["model"] == MODEL
    rec = _records(tmp_path)[0]
    assert rec["provider"] == "openrouter" and rec["calculated_usd"] > 0
    assert led.outstanding["call-t"] == pytest.approx(rec["calculated_usd"])


def test_a_tool_that_honours_its_base_url_variable_is_metered_on_the_runs_grant(
        tmp_path, monkeypatch):
    from harness.entries import run as entry_run

    up = _OpenRouter()
    p, led, token = _proxy(tmp_path, monkeypatch, up)
    route = manifest.ToolRoute(provider="openrouter", base_url_env="OPENROUTER_BASE_URL",
                               key_env="OPENROUTER_API_KEY")
    given = entry_run.route_env((route,), {"openrouter": token})
    assert given == {"OPENROUTER_BASE_URL": f"http://127.0.0.1:{broker.PROXY_PORT}",
                     "OPENROUTER_API_KEY": token}
    assert entry_run.route_env((route,), {}) == {}
    tool = tmp_path / "tool.py"
    tool.write_text(TOOL, encoding="utf-8")
    try:
        # Here the run's proxy is on its own port (in a jail, PROXY_PORT reaches it).
        env = {**given, "OPENROUTER_BASE_URL": p.base_url, "PATH": "/usr/bin:/bin"}
        if sys.platform == "win32":
            # (Windows starts no socket in a program without its system folder.)
            env["SYSTEMROOT"] = os.environ["SYSTEMROOT"]
        got = subprocess.run([sys.executable, "-I", str(tool), MODEL], capture_output=True,
                             text=True, timeout=60, check=False, env=env)
        # Without a grant of the run, the proxy refuses it.
        bad = subprocess.run([sys.executable, "-I", str(tool), MODEL], capture_output=True,
                             text=True, timeout=60, check=False,
                             env={**env, "OPENROUTER_API_KEY": "sk-or-hardcoded"})
    finally:
        p.stop()
        up.close()
    assert got.stdout.strip() == "from-openrouter", got.stderr[-2000:]
    assert bad.stdout.strip() == "refused 403" and len(up.seen) == 1
    assert up.seen[0][1] == f"Bearer {KEY}"
    rec = _records(tmp_path)[0]
    assert rec["provider"] == "openrouter" and rec["calculated_usd"] > 0
    assert led.outstanding["call-t"] == pytest.approx(rec["calculated_usd"])
    assert os.environ.get("OPENROUTER_API_KEY") != token
