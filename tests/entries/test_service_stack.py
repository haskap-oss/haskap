# tests/entries/test_service_stack.py
# Purpose: A skill pack's service stack (manifest sandbox.stack: Penpot's), its MCP gate and
#   the bridge its host runs:
#   * the manifest holds a stack to pinned images, its steps to their own places (never a
#     system folder), its settings to nothing of Haskap's or a path's, every address in them
#     to the stack's own loopback, a job's end and a service's readiness, the outputs folder to
#     its end jobs, and gives one only to a skill pack;
#   * the broker builds each step from the manifest alone: the adapter's folders read-only,
#     its shared volumes and the run's state folder new for the launch, the outputs folder only
#     when the launch may write it, one random secret for every "{secret}";
#   * the gate passes only POSTs to the server's endpoint, only the tools the manifest names,
#     shows every code call to Haskap's check first (a refused one never reaches the server),
#     and adds the token itself; the bridge carries the host's messages through it;
#   * jailed (a stand-in image of busybox): the steps share a network of loopback alone that
#     reaches nowhere, a job hands a service what it made through the state folder, Haskap
#     reaches a service only through a relay, a step sees only its own image and binds and none
#     of Haskap's environment, an end job writes the outputs, a failed step is named, and
#     everything is torn down after, its folder removed.
# Used by: pytest (scripts/run_tests.py collects it). The jailed part is skipped where
#   bubblewrap, a container overlay root or a memory limit is not available here.

from __future__ import annotations

import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tarfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from adapters._shared.injail import unix_client
from harness.entries import broker, manifest, packs, registry, stack_gate
from harness.runtime import container, memory_limit, service_stack, winsock_unix
from tests.entries.test_sandbox_needs import _digest, _FakeRegistry

BRIDGE = packs.STACK_BRIDGE


# ------------------------------------------------------------------ the manifest

def _doc() -> dict:
    return yaml.safe_load((registry.get("penpot").adapter_dir / "manifest.yaml").read_text(encoding="utf-8"))


def _step(d: dict, name: str) -> dict:
    st = d["sandbox"]["stack"]
    return next(s for s in (*st["steps"], *st.get("end", [])) if s["name"] == name)


def test_the_penpot_stack_holds():
    st = registry.get("penpot").manifest.sandbox.stack
    assert st is not None and st.mcp is not None and st.memory_mb == 5120


@pytest.mark.parametrize(("change", "why"), [
    # A stack exactly with its need, and only for a skill pack.
    (lambda d: d["sandbox"].update(needs=[]), "service stack"),
    (lambda d: (d.update(kind="host-agent"), d["controls"].update(search="blocked")),
     "skill pack"),
    # Pinned images only, each named once, and each step's among them.
    (lambda d: d["sandbox"]["stack"]["images"][0].update(digest="sha256:abc"), "digest"),
    (lambda d: _step(d, "mcp").update(image="docker.io/library/other"), "not one of"),
    # Every address it is told is the stack's own loopback.
    (lambda d: _step(d, "backend")["env"].update(PENPOT_PUBLIC_URI="https://design.penpot.app"),
     "loopback"),
    (lambda d: _step(d, "postgres").update(argv=["psql", "postgres://db.example.org/x"]),
     "loopback"),
    # Nothing of Haskap's, and never where programs or libraries are found.
    (lambda d: _step(d, "mcp")["env"].update(PATH="/x"), "may not set"),
    (lambda d: _step(d, "mcp")["env"].update(LD_PRELOAD="/x"), "may not set"),
    (lambda d: _step(d, "mcp")["env"].update(HASKAP_X="1"), "may not set"),
    # Its own places, never a system folder, and the adapter's folders from inside it.
    (lambda d: _step(d, "setup").update(mounts={"/usr/lib": "shim"}), "system place"),
    (lambda d: _step(d, "setup").update(mounts={"/opt/x": "../x"}), "inside"),
    (lambda d: _step(d, "setup").update(state="relative"), "absolute"),
    # A job ends; a service says when it is ready, on a port of its own above 1023.
    (lambda d: _step(d, "setup").update(port=9000), "job"),
    (lambda d: _step(d, "mcp").update(port=0), "ready"),
    (lambda d: _step(d, "mcp").update(port=80), "1024"),
    (lambda d: _step(d, "mcp").update(port=8080), "one port"),
    # The outputs folder only for a job at its end.
    (lambda d: _step(d, "setup").update(outputs="/out"), "end"),
    (lambda d: _step(d, "export").update(job=False, port=9999), "must be a job"),
    # Its MCP server is one of its services, and only its own tools are offered.
    (lambda d: d["sandbox"]["stack"]["mcp"].update(port=9999), "listens on"),
    (lambda d: d["sandbox"]["stack"]["mcp"].update(code_tools={"rm": "code"}), "not among"),
    (lambda d: d["sandbox"]["stack"]["mcp"].update(token_param=""), "together"),
    # Driving a server is never R0.
    (lambda d: d["risk"].update(tier="R0"), "R1"),
])
def test_a_stack_is_held_to_its_pinned_images_and_its_own_places(change, why):
    d = _doc()
    change(d)
    with pytest.raises(ValueError, match=why):
        manifest.EntryManifest.model_validate(d)


# ------------------------------------------------------------------ what the broker gives

def test_the_broker_builds_each_step_from_the_manifest_alone(tmp_path, monkeypatch):
    run = tmp_path / "run"
    out = run / "out"
    out.mkdir(parents=True)
    monkeypatch.setattr(container, "problem", lambda: "")
    monkeypatch.setattr(memory_limit, "problem", lambda: "")
    monkeypatch.setattr(container, "installed",
                        lambda pin: (tmp_path / "images" / pin.ref.rsplit("/", 1)[-1], {}))
    b = broker.Broker(tmp_path / "b.sock", private_tmp=tmp_path, writable=[run])
    e = registry.get("penpot")
    stack, gate = b._stack_for(e, "", {"outputs": str(out)}, [(out, out)])
    try:
        steps = {s.name: s for s in (*stack.steps, *stack.end)}
        assert list(steps) == ["postgres", "valkey", "backend", "exporter", "mcp", "frontend",
                               "setup", "workspace", "export"]
        shim = (e.adapter_dir / "shim").resolve()
        state = stack.state
        assert state.is_dir() and run in state.parents
        assert steps["setup"].binds == ((shim, "/opt/haskap", True), (state, "/haskap-state",
                                                                         False))
        # The outputs folder only for the job at its end.
        assert (out, "/haskap-out", False) in steps["export"].binds
        assert not any(b[0] == out for s in stack.steps for b in s.binds)
        # The backend and the frontend share one volume of the run's own.
        vol = [b for b in steps["backend"].binds if b[1] == "/opt/data/assets"]
        assert vol and vol == [b for b in steps["frontend"].binds if b[1] == "/opt/data/assets"]
        assert run in vol[0][0].parents
        # One random secret for the run, the same in each step that names it.
        secret = steps["backend"].env["PENPOT_SECRET_KEY"]
        assert secret == steps["exporter"].env["PENPOT_SECRET_KEY"] and len(secret) >= 40
        assert "{secret}" not in json.dumps([s.env for s in steps.values()])
        assert steps["postgres"].user == 999 and steps["backend"].user == 1001
        # The gate: Penpot's tools, its code tool checked, its token added by the gate.
        assert gate.tools == {"high_level_overview", "penpot_api_info", "execute_code",
                              "export_shape"}
        assert gate.code_tools == {"execute_code": "code"} and gate.token_param == "userToken"
        assert gate.upstream == stack.socket(4401)
        assert gate.token() == ""
        (state / "mcp-token").write_text("tok-1\n", encoding="utf-8")
        assert gate.token() == "tok-1"
        # A token file that is a link is never followed.
        (state / "mcp-token").unlink()
        (state / "mcp-token").symlink_to(tmp_path / "elsewhere")
        (tmp_path / "elsewhere").write_text("other", encoding="utf-8")
        assert gate.token() == ""
        # With no risk service the gate refuses every code call.
        assert gate.risk("x", "/") == (False, "no safety check is connected")
    finally:
        gate.close()
        stack.close()
    assert not stack.work.exists()


def test_the_broker_refuses_an_outputs_folder_it_may_not_write(tmp_path, monkeypatch):
    run = tmp_path / "run"
    run.mkdir()
    monkeypatch.setattr(container, "problem", lambda: "")
    monkeypatch.setattr(memory_limit, "problem", lambda: "")
    monkeypatch.setattr(container, "installed", lambda pin: (tmp_path, {}))
    b = broker.Broker(tmp_path / "b.sock", private_tmp=tmp_path, writable=[run])
    e = registry.get("penpot")
    other = tmp_path / "other"
    other.mkdir()
    with pytest.raises(broker.Refused, match="not one it may write"):
        b._stack_for(e, "", {"outputs": str(other)}, [(other, other)])
    with pytest.raises(broker.Refused, match="none was named"):
        b._stack_for(e, "", {}, [])
    # An image not pulled as pinned refuses it.
    monkeypatch.setattr(container, "installed", lambda pin: None)
    with pytest.raises(broker.Refused, match="not pulled"):
        b._stack_for(e, "", {"outputs": str(run)}, [(run, run)])


def test_a_stack_is_given_on_a_machine_too(tmp_path):
    from harness.entries import install, support

    m = registry.get("penpot").manifest
    assert "service-stack" in support.AVAILABLE_NEEDS
    assert "service-stack" in support.REMOTE_NEEDS
    assert support._machine_gap(m, "claude_sub") == ""
    # The broker builds it for the machine from the manifest alone, as here: its steps, their
    # adapter folders, volumes and state, one secret; its gate's socket bound where the
    # machine's agent makes it; its egress gate here, closed when the launch ends.
    if install.installed(registry.get("codex")) is None:
        pytest.skip("the pinned Codex is not installed here")
    b = broker.Broker(tmp_path / "b.sock", private_tmp=tmp_path, writable=[tmp_path])
    out = tmp_path / "out"
    out.mkdir()
    got = b._launch({"entry": "codex", "pack": "penpot", "no_way_out": True,
                     "outputs": str(out),
                     "plan": {"argv": ["/usr/bin/true"], "chdir": str(tmp_path),
                              "ro": [], "rw": [str(tmp_path), str(out)]}}, remote=True)
    try:
        st = got.machine_stack
        assert got.stack is None and got.gate is None and st is not None
        steps = {s["name"]: s for s in (*st["steps"], *st["end"])}
        assert list(steps) == ["postgres", "valkey", "backend", "exporter", "mcp", "frontend",
                               "setup", "workspace", "export"]
        shim = (registry.get("penpot").adapter_dir / "shim").resolve()
        assert steps["setup"]["binds"] == [{"kind": "adapter", "src": str(shim),
                                            "inside": "/opt/haskap"},
                                           {"kind": "state", "inside": "/haskap-state"}]
        assert {"kind": "outputs", "src": str(out.resolve()), "inside": "/haskap-out"} in \
            steps["export"]["binds"]
        secret = steps["backend"]["env"]["PENPOT_SECRET_KEY"]
        assert secret == steps["exporter"]["env"]["PENPOT_SECRET_KEY"] and len(secret) >= 40
        assert set(st["images"]) == {i.ref for i in m.sandbox.stack.images}
        assert st["mcp"]["port"] == 4401 and st["mcp"]["token_param"] == "userToken"
        assert ("--bind", st["gate"], packs.STACK_MCP_INSIDE) in got.layout.mounts
        egress = Path(st["egress"])
        assert egress.exists()
    finally:
        got.unmake()
    assert not egress.exists()


def test_the_host_is_given_the_bridge_and_never_the_token():
    got = packs.mcp_servers(registry.get("penpot"))
    assert list(got) == ["penpot"]
    s = got["penpot"]
    assert s["command"] == "/usr/bin/python3" and s["args"] == ["-I", str(BRIDGE)]
    assert s["env"] == {"HASKAP_STACK_MCP_SOCKET": packs.STACK_MCP_INSIDE,
                        "HASKAP_STACK_MCP_PATH": "/mcp"}
    # Its code tool is checked by the gate, outside the host's jail.
    assert s["code_tools"] == {}
    assert os.access(BRIDGE, os.X_OK)


# ------------------------------------------------------------------ the gate and the bridge

# A stand-in MCP server on a Unix socket: answers each request as an event stream with the
# method it was asked and the path, and keeps what it was sent.
class _Upstream:

    def __init__(self, path: Path) -> None:
        self.path, self.seen = path, []
        self.srv = winsock_unix.unix_listen(str(path), 8)
        threading.Thread(target=self._loop, daemon=True).start()

    # Answers each connection until its socket is closed (an accept failing before that, as
    # the gate's may, loses only that connection).
    def _loop(self) -> None:
        while True:
            try:
                c, _ = self.srv.accept()
            except OSError:
                if self.srv.fileno() == -1:
                    return
                time.sleep(0.05)
                continue
            with c:
                method, target, headers, body = stack_gate._read_request(c)
                msg = json.loads(body)
                self.seen.append((method, target, headers, msg))
                if "id" not in msg:
                    c.sendall(b"HTTP/1.1 202 Accepted\r\nContent-Length: 0\r\n\r\n")
                    continue
                answer = {"jsonrpc": "2.0", "id": msg["id"],
                          "result": {"method": msg.get("method"), "target": target,
                                     **({"protocolVersion": "2025-06-18"}
                                        if msg.get("method") == "initialize" else {})}}
                data = f"event: message\ndata: {json.dumps(answer)}\n\n".encode()
                c.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n"
                          b"mcp-session-id: s-1\r\n\r\n" + data)

    def close(self) -> None:
        self.srv.close()


# How long a test waits for an answer on a Unix socket before it fails: a server that never
# answers fails the test instead of holding the run.
ANSWER_S = 60


def _post(path: Path, body: bytes, *, method: str = "POST", target: str = "/mcp") -> bytes:
    with unix_client.connect(str(path), timeout=ANSWER_S) as s:
        s.sendall(f"{method} {target} HTTP/1.1\r\nContent-Length: {len(body)}\r\n\r\n".encode()
                  + body)
        data = b""
        while chunk := s.recv(65536):
            data += chunk
    return data


@pytest.fixture
def gate(tmp_path):
    up = _Upstream(tmp_path / "up.sock")
    asked = []

    def risk(command, cwd):
        asked.append(command)
        return "forbidden" not in command, "not this one"

    g = stack_gate.Gate(up.path, path="/mcp", tools=("execute_code", "export_shape"),
                        code_tools={"execute_code": "code"}, language="javascript",
                        token=lambda: "a b/c", token_param="userToken", risk=risk,
                        socket_dir=tmp_path)
    g.asked, g.up = asked, up
    yield g
    g.close()
    up.close()


def _call(name: str, args: dict, mid: int = 1) -> bytes:
    return json.dumps({"jsonrpc": "2.0", "id": mid, "method": "tools/call",
                       "params": {"name": name, "arguments": args}}).encode()


def test_the_gate_checks_code_first_and_adds_the_token(gate):
    got = _post(gate.path, _call("execute_code", {"code": "return 1;"}))
    assert b'"method": "tools/call"' in got
    method, target, _headers, msg = gate.up.seen[-1]
    assert (method, target) == ("POST", "/mcp?userToken=a%20b%2Fc")
    assert msg["params"]["arguments"]["code"] == "return 1;"
    # Shown to the check as the JavaScript it is.
    assert gate.asked == ["node --input-type=module <<'JS'\nreturn 1;\nJS"]
    # A refused piece of code never reaches the server; the model is told why.
    n = len(gate.up.seen)
    got = _post(gate.path, _call("execute_code", {"code": "forbidden()"}, 2))
    assert len(gate.up.seen) == n
    answer = json.loads(got.split(b"\r\n\r\n", 1)[1])
    assert answer["id"] == 2 and answer["result"]["isError"] is True
    assert "did not allow this code: not this one" in answer["result"]["content"][0]["text"]
    # A tool that is not offered is refused, whatever its name.
    got = _post(gate.path, _call("import_image", {"filePath": "/etc/passwd"}, 3))
    assert len(gate.up.seen) == n and b"does not offer the tool" in got
    # Other tools pass without a check.
    _post(gate.path, _call("export_shape", {"shapeId": "page"}, 4))
    assert len(gate.up.seen) == n + 1 and len(gate.asked) == 2


def test_the_gate_takes_only_posts_of_one_message_to_its_endpoint(gate):
    assert b" 405 " in _post(gate.path, b"", method="GET")
    assert b" 405 " in _post(gate.path, b"", method="DELETE")
    assert b" 404 " in _post(gate.path, b"{}", target="/other")
    batch = b"[" + _call("execute_code", {"code": "forbidden()"}) + b"]"
    assert b" 400 " in _post(gate.path, batch)
    assert b" 400 " in _post(gate.path, b"not json")
    assert gate.up.seen == [] and gate.asked == []


# An accept that fails while the gate is open (a connection reset before it was taken, which
# Winsock's AF_UNIX reports to the accept) loses only that connection: the next is still
# answered, never left waiting in the socket's queue.
def test_the_gate_answers_on_after_an_accept_fails(gate):
    real = gate._srv

    # Its listening socket, whose next accept fails once as a reset connection's does.
    class Flaky:
        failed = False

        def accept(self):
            if not Flaky.failed:
                Flaky.failed = True
                raise ConnectionResetError(10054, "a connection was reset before it was taken")
            return real.accept()

        def fileno(self):
            return real.fileno()

        def close(self):
            real.close()

    gate._srv = Flaky()
    # (The accept already waiting takes this one; the next accept is the one that fails.)
    assert b" 405 " in _post(gate.path, b"", method="GET")
    with unix_client.connect(str(gate.path), timeout=15) as s:
        s.sendall(b"GET /mcp HTTP/1.1\r\nContent-Length: 0\r\n\r\n")
        data = b""
        while chunk := s.recv(65536):
            data += chunk
    assert Flaky.failed and b" 405 " in data


# A side that goes quiet ends its request with a message, never holding it: a host that sends
# only part of its request is answered 408, and a stack's server that takes a request and
# never answers, 504.
def test_the_gate_ends_a_request_a_side_never_finishes(tmp_path, monkeypatch):
    monkeypatch.setattr(stack_gate, "REQUEST_S", 1)
    monkeypatch.setattr(stack_gate, "UPSTREAM_S", 1)
    silent = winsock_unix.unix_listen(str(tmp_path / "silent.sock"), 4)
    held = []

    # The silent server: takes each connection and never answers it.
    def take():
        while True:
            try:
                held.append(silent.accept()[0])
            except OSError:
                return

    threading.Thread(target=take, daemon=True).start()
    g = stack_gate.Gate(tmp_path / "silent.sock", path="/mcp", tools=("export_shape",),
                        code_tools={}, language="javascript", socket_dir=tmp_path)
    try:
        with unix_client.connect(str(g.path), timeout=ANSWER_S) as s:
            s.sendall(b"POST /mcp HTTP/1.1\r\nContent-Length: 10\r\n\r\n{")
            data = b""
            while chunk := s.recv(65536):
                data += chunk
        assert b" 408 " in data and b"no whole request" in data
        got = _post(g.path, _call("export_shape", {"shapeId": "page"}))
        assert b" 504 " in got and b"did not answer" in got
    finally:
        g.close()
        silent.close()
        for c in held:
            c.close()


@pytest.mark.skipif(sys.platform == "win32",
                    reason="the bridge runs in the jail of a pack with a service stack (Penpot), "
                           "on Linux only: Windows refuses the service-stack need")
def test_the_bridge_carries_the_hosts_messages_through_the_gate(gate):
    env = {"HASKAP_STACK_MCP_SOCKET": str(gate.path), "HASKAP_STACK_MCP_PATH": "/mcp"}
    msgs = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            json.loads(_call("execute_code", {"code": "forbidden()"}, 3))]
    r = subprocess.run(["/usr/bin/python3", "-I", str(BRIDGE)], env=env, text=True,
                       input="".join(json.dumps(m) + "\n" for m in msgs),
                       capture_output=True, timeout=30, check=True)
    got = {m["id"]: m for m in map(json.loads, r.stdout.splitlines())}
    assert set(got) == {1, 2, 3}
    assert got[1]["result"]["method"] == "initialize"
    assert got[2]["result"]["method"] == "tools/list"
    assert got[3]["result"]["isError"] is True
    # The session's headers, from initialize's answer, on every later request.
    later = [h for _m, _t, h, msg in gate.up.seen if msg.get("method") != "initialize"]
    assert later and all(h.get("mcp-session-id") == "s-1" and
                         h.get("mcp-protocol-version") == "2025-06-18" for h in later)
    # Without its gate the bridge says so, and answers each request with an error.
    r = subprocess.run(["/usr/bin/python3", "-I", str(BRIDGE)],
                       env={**env, "HASKAP_STACK_MCP_SOCKET": str(gate.path) + ".gone"},
                       input=json.dumps(msgs[2]) + "\n", capture_output=True, text=True,
                       timeout=30, check=True)
    assert "not reachable" in json.loads(r.stdout)["error"]["message"]


# ------------------------------------------------------------------ a stack, jailed

def _busybox_layer(path: Path) -> Path | None:
    bb = shutil.which("busybox")
    if not bb or b"statically linked" not in subprocess.run(
            ["file", "-L", bb], capture_output=True, check=False).stdout:
        return None
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for link, target in (("bin", "usr/bin"),):
            info = tarfile.TarInfo(link)
            info.type, info.linkname = tarfile.SYMTYPE, target
            tar.addfile(info)
        tar.add(os.path.realpath(bb), arcname="usr/bin/busybox")
        for d in ("www", "tmp", "etc", "data"):
            info = tarfile.TarInfo(d)
            info.type, info.mode = tarfile.DIRTYPE, 0o777
            tar.addfile(info)
    path.write_bytes(buf.getvalue())
    return path


def _ready() -> bool:
    return not container.problem() and not memory_limit.problem() and bool(
        shutil.which("busybox"))


@pytest.mark.skipif(not _ready(), reason="containers, a memory limit or busybox are missing")
def test_a_stack_runs_on_a_private_loopback_and_is_torn_down(tmp_path, monkeypatch):
    layer = _busybox_layer(tmp_path / "layer.tar.gz")
    if layer is None:
        pytest.skip("no static busybox to build a test image from")
    arch = container._ARCH.get(os.uname().machine, os.uname().machine)
    reg = _FakeRegistry(layer.read_bytes(), arch=arch)
    monkeypatch.setattr(container, "images_root", lambda: tmp_path / "images")
    pin = container.Pin(ref="docker.io/library/haskap-stack-test", digest=_digest(reg.index))
    container.pull(pin, fetch=reg)
    rootfs, cfg = container.installed(pin)
    run, private, out = tmp_path / "run", tmp_path / "private", tmp_path / "run" / "out"
    for d in (run, private, out):
        d.mkdir(parents=True, exist_ok=True)
    (private / "secret.txt").write_text("secret\n", encoding="utf-8")
    monkeypatch.setenv("HASKAP_SUPERVISOR_ONLY", "leaked")
    work = run / "stack"
    state = work / "state"
    www = work / "volumes" / "www"
    www.mkdir(parents=True)
    bb = "/usr/bin/busybox"

    def step(name, argv, **kw) -> service_stack.Step:
        return service_stack.Step(name=name, rootfs=rootfs, image_env=cfg,
                                  argv=(bb, *argv), **kw)

    sh = "sh", "-c"
    # A job that writes into the shared volume what a service then serves, and tries to reach
    # outside and to read this computer.
    probe = (f"echo made > /www/index.html; echo $(id -u) > /state/uid; "
             f"cat {private}/secret.txt > /state/seen 2>/dev/null; "
             "echo ${HASKAP_SUPERVISOR_ONLY:-clean} > /state/env; "
             "wget -q -T 3 -O - http://1.1.1.1/ >/dev/null 2>&1 && echo reached > /state/net "
             "|| echo blocked > /state/net; cat /etc/hosts > /state/hosts")
    steps = [
        step("job", [*sh, probe], user=1234, job=True, binds=(
            (www, "/www", False), (state, "/state", False))),
        step("web", ["httpd", "-f", "-p", "127.0.0.1:18080", "-h", "/www"], port=18080,
             binds=((www, "/www", False),)),
        # A service that waits for the web service on the stack's loopback, then says ready.
        step("ready", [*sh, ("until wget -q -O /state/fetched http://localhost:18080/; do "
                             "sleep 0.2; done; touch /state/up; exec sleep 600")],
             ready_file="up", binds=((state, "/state", False),)),
    ]
    end = [step("export", [*sh, "cp /state/fetched /out/exported.txt"], job=True,
                binds=((state, "/state", False), (out, "/out", False)))]
    stack = service_stack.Stack(steps, end, work=work, memory_mb=256, relays=(18080,),
                                socket_dir=tmp_path)
    try:
        stack.start()
        assert (state / "uid").read_text(encoding="utf-8").strip() == "1234"
        assert not (state / "seen").read_text(encoding="utf-8").strip()
        assert (state / "env").read_text(encoding="utf-8").strip() == "clean"
        assert (state / "net").read_text(encoding="utf-8").strip() == "blocked"
        assert "127.0.0.1\tlocalhost" in (state / "hosts").read_text(encoding="utf-8")
        assert (state / "fetched").read_text(encoding="utf-8") == "made\n"
        # Haskap's side reaches the service through its relay alone.
        got = _post_http(stack.socket(18080), "GET / HTTP/1.0\r\n\r\n")
        assert b"made" in got
        controls = [r.get("control") for r in stack.records]
        assert "stack_started" in controls
        assert stack.finish() == []
    finally:
        stack.close()
    assert (out / "exported.txt").read_text(encoding="utf-8") == "made\n"
    assert not work.exists() and not stack.socket(18080).exists()
    stopped = [r for r in stack.records if r.get("control") == "stack_stopped"]
    assert stopped and stopped[0]["limit_mb"] == 256 and not stopped[0]["exceeded"]
    assert not _running(rootfs)


@pytest.mark.skipif(not _ready(), reason="containers, a memory limit or busybox are missing")
def test_a_failed_step_is_named_and_the_stack_torn_down(tmp_path, monkeypatch):
    layer = _busybox_layer(tmp_path / "layer.tar.gz")
    if layer is None:
        pytest.skip("no static busybox to build a test image from")
    arch = container._ARCH.get(os.uname().machine, os.uname().machine)
    reg = _FakeRegistry(layer.read_bytes(), arch=arch)
    monkeypatch.setattr(container, "images_root", lambda: tmp_path / "images")
    pin = container.Pin(ref="docker.io/library/haskap-stack-test", digest=_digest(reg.index))
    container.pull(pin, fetch=reg)
    rootfs, cfg = container.installed(pin)
    work = tmp_path / "run" / "stack"
    steps = [service_stack.Step(name="web", rootfs=rootfs, image_env=cfg,
                                argv=("/usr/bin/busybox", "httpd", "-f", "-p",
                                      "127.0.0.1:18081", "-h", "/www"), port=18081),
             service_stack.Step(name="setup", rootfs=rootfs, image_env=cfg, job=True,
                                argv=("/usr/bin/busybox", "sh", "-c", "echo broke; exit 4"))]
    stack = service_stack.Stack(steps, [], work=work, memory_mb=128, socket_dir=tmp_path)
    started = time.monotonic()
    with pytest.raises(service_stack.StackError, match="setup failed: it ended with exit code "
                                                       "4: broke"):
        stack.start()
    assert time.monotonic() - started < 60
    assert not work.exists() and not _running(rootfs)


def _post_http(path: Path, request: str) -> bytes:
    with unix_client.connect(str(path), timeout=ANSWER_S) as s:
        s.sendall(request.encode())
        data = b""
        while chunk := s.recv(65536):
            data += chunk
    return data


# Returns: Whether any process still runs a program of the stand-in image.
def _running(rootfs: Path) -> bool:
    for pid in filter(str.isdigit, os.listdir("/proc")):
        try:
            if str(rootfs) in Path(f"/proc/{pid}/cmdline").read_bytes().decode(
                    "utf-8", "replace"):
                return True
        except OSError:
            continue
    return False


# Closed while its start is made ready, a stack does not start, and leaves no folder behind.
def test_a_stack_closed_before_it_starts_is_not_started(tmp_path, monkeypatch):
    monkeypatch.setattr(container, "problem", lambda: "")
    work = tmp_path / "stack"
    stack = service_stack.Stack([], [], work=work, memory_mb=0, socket_dir=tmp_path)
    ready = stack._spec
    monkeypatch.setattr(stack, "_spec", lambda: (stack.close(), ready())[1])
    monkeypatch.setattr(service_stack, "subprocess", SimpleNamespace(Popen=lambda *a, **k: pytest.fail("started")))
    with pytest.raises(service_stack.StackError, match="stopped before it started"):
        stack.start()
    assert not work.exists()


# Haskap killed while the stack starts, or at work: the holder ends with it, and every step, at whatever moment of
# its start. (Each step here runs a program of this computer: no image is needed to see it.)
@pytest.mark.skipif(not sys.platform.startswith("linux") or not shutil.which("bwrap"), reason="it runs bubblewrap")
def test_a_stack_ends_with_haskap_whenever_that_is_killed(tmp_path):
    mark = f"31{os.getpid()}"
    bwrap = [shutil.which("bwrap"), "--unshare-user", "--unshare-pid", "--die-with-parent", "--ro-bind", "/", "/",
             "--proc", "/proc", "--dev", "/dev", *(x for n in range(100) for x in ("--tmpfs", "/tmp", "--dir", f"/tmp/{n}")),
             "--"]

    spec = {"state": str(tmp_path), "steps": [
        {"name": "job", "argv": [*bwrap, "/bin/sleep", mark], "job": True, "timeout_s": 60, "log": str(tmp_path / "log")}]}
    path = tmp_path / "stack.json"
    path.write_text(json.dumps(spec))
    # (Haskap: what starts the holder, and is killed.)
    haskap = ("import subprocess, sys, time\n"
              "subprocess.Popen(['/usr/bin/python3', '-I', *sys.argv[1:]], stdin=subprocess.PIPE, start_new_session=True,\n"
              "                 stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)\n"
              "print(flush=True); time.sleep(60)")

    def left() -> list[str]:
        found = []
        for pid in filter(str.isdigit, os.listdir("/proc")):
            try:
                line = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
            except OSError:
                continue
            if mark.encode() in line or str(path).encode() in line:
                found.append(pid)
        return found

    for n in range(24):
        p = subprocess.Popen([sys.executable, "-c", haskap, str(service_stack.HOLDER), str(path)], stdout=subprocess.PIPE)
        p.stdout.readline()
        time.sleep(0.03 + n * 0.004 if n < 20 else 0.5)
        p.kill()
        p.wait()
        p.stdout.close()
        until = time.monotonic() + 8
        while (now := left()) and time.monotonic() < until:
            time.sleep(0.05)
        assert not now, n


# A stack with egress (sandbox.stack.egress): its services look up and reach the hosts its
# manifest names on port 443, through the run's gate, and nothing else; every connection is
# recorded with the stack's events. A stand-in host answers for fonts.test.
@pytest.mark.skipif(not _ready() or not (os.access("/usr/sbin/nft", os.X_OK)
                                         and os.access("/usr/sbin/ip", os.X_OK)),
                    reason="containers, a memory limit, busybox, ip or nft are missing")
def test_a_stack_with_egress_reaches_its_hosts_alone(tmp_path, monkeypatch):
    import ssl

    from harness.runtime import browser_gate

    # The stand-in host: what reaches it is answered; the client's first bytes are a real TLS
    # ClientHello naming fonts.test (its server name is what the relay asks the gate for).
    asked: list[bytes] = []
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(4)

    def answer():
        while True:
            try:
                c, _ = srv.accept()
            except OSError:
                return
            asked.append(c.recv(65536))
            c.sendall(b"font-host-here")
            c.close()

    threading.Thread(target=answer, daemon=True).start()
    out, inc = ssl.MemoryBIO(), ssl.MemoryBIO()
    tls = ssl.create_default_context().wrap_bio(inc, out, server_hostname="fonts.test")
    with pytest.raises(ssl.SSLWantReadError):
        tls.do_handshake()
    hello = out.read()
    layer = _busybox_layer(tmp_path / "layer.tar.gz")
    if layer is None:
        srv.close()
        pytest.skip("no static busybox to build a test image from")
    arch = container._ARCH.get(os.uname().machine, os.uname().machine)
    reg = _FakeRegistry(layer.read_bytes(), arch=arch)
    monkeypatch.setattr(container, "images_root", lambda: tmp_path / "images")
    pin = container.Pin(ref="docker.io/library/haskap-stack-test", digest=_digest(reg.index))
    container.pull(pin, fetch=reg)
    rootfs, cfg = container.installed(pin)
    public = "203.0.113.5"       # TEST-NET-3: the stand-in host's public address
    monkeypatch.setattr(browser_gate, "vetted", lambda name, port, local=False: (
        ([(socket.AF_INET, (public, port))], "") if name in ("fonts.test", "other.test")
        else ([], "not a public address")))
    gate = broker._StackEgress(("fonts.test",), parent=tmp_path, entry_id="demo",
                               resolve=lambda h, p: (("127.0.0.1", srv.getsockname()[1])
                                                     if h == public else (h, p)),
                               record=tmp_path / "hosts.jsonl")
    work = tmp_path / "run" / "stack"
    state = work / "state"
    state.mkdir(parents=True)
    (state / "hello").write_bytes(hello)
    probe = ("(cat /state/hello; sleep 2) | nc fonts.test 443 > /state/font; "
             "(cat /state/hello; sleep 1) | nc other.test 443 > /state/other 2>&1 "
             "|| echo refused > /state/other;"
             " wget -q -T 5 -O /state/ip http://1.1.1.1/ || echo blocked > /state/ip")
    steps = [service_stack.Step(name="job", rootfs=rootfs, image_env=cfg,
                                argv=("/usr/bin/busybox", "sh", "-c", probe), user=1234,
                                job=True, binds=((state, "/state", False),))]
    stack = service_stack.Stack(steps, [], work=work, memory_mb=256, socket_dir=tmp_path,
                                egress=gate.path)
    gate.emit = stack.records.append
    stack.closers.append(gate.close)
    try:
        stack.start()
        font = (state / "font").read_text(encoding="utf-8")
        other = (state / "other").read_text(encoding="utf-8").strip()
        ip = (state / "ip").read_text(encoding="utf-8").strip()
    finally:
        stack.close()
        srv.close()
    assert font == "font-host-here" and asked == [hello]
    assert "font-host-here" not in other and ip == "blocked"
    seen = [(r["target"], r["allowed"]) for r in stack.records
            if r.get("control") == "stack_egress"]
    assert ("fonts.test:443", True) in seen, seen
    assert not any(a for t, a in seen if not t.startswith("fonts.test")), seen
    rows = [json.loads(x) for x in (tmp_path / "hosts.jsonl").read_text(encoding="utf-8").splitlines()]
    assert any(r["target"] == "fonts.test:443" and r["allowed"] for r in rows)
