# tests/entries/test_needs_jailed.py
# Purpose: Runs tiny catalog entries for real, each in its own bubblewrap jail through the
#   supervisor's broker and harness.entries.run, with a sandbox need: a container entry
#   runs on its pinned image (pulled from a registry in memory, every sha256 checked) as
#   root of its own user namespace, reaches the model only through the one way out, has
#   no other network, can write its image's places only in a layer that is gone after the
#   run, and still has the risk service bound; an entry with hosts of its own reaches an
#   allowed host and its model through the same way out, while a host not on its list is
#   refused and reported; the GPU's render node is in the jail only when asked for; a
#   virtual display is there for the run and gone after it.
# Used by: pytest (scripts/run_tests.py collects it). Skipped where bubblewrap cannot start
#   a sandbox here; each need's test is skipped where this computer cannot give it.

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest
import yaml

from harness.entries import broker, install, upstream, way_out
from harness.entries import run as entry_run
from harness.runtime import container, display, gpu, proxy
from tests.entries.test_manifest_and_registry import COMMIT, _m
from tests.entries.test_run_entry import HERE, _bwrap_works, _Checker, _Model
from tests.entries.test_sandbox_needs import _digest, _FakeRegistry

pytestmark = pytest.mark.skipif(not _bwrap_works(),
                                reason="bubblewrap cannot start a sandbox here")

RUNNER = r'''
from pathlib import Path
from adapters._shared import model_env
from harness.entries.contract import LaunchPlan, Outcome

class _Runner:
    def prepare(self, ctx):
        shared = Path(ctx.entry.adapter_dir).parent / "_shared" / "injail"
        env = {**model_env.for_manifest(ctx), "TASK": str(ctx.inputs["task"]),
               "OUT": str(ctx.outputs_dir), "HOME": str(ctx.scratch), "SHARED": str(shared)}
        sh = ctx.entry.source_dir / "agent.sh"
        argv = (("/bin/bash", str(sh)) if sh.exists()
                else ("/usr/bin/python3", str(ctx.entry.source_dir / "agent.py")))
        return LaunchPlan(argv=argv, env=env, chdir=ctx.workspace,
                          ro=(ctx.entry.source_dir, shared, ctx.inputs["task"].parent),
                          rw=(ctx.workspace, ctx.outputs_dir, ctx.scratch))

    def interpret(self, ctx, returncode, outputs, problems):
        if returncode == 0 and not problems:
            return Outcome(status="completed", outputs=outputs)
        return Outcome(status="failed", outputs=outputs, problems=problems,
                       detail=f"exit {returncode}")

RUNNER = _Runner()
'''


# Builds a checkout with one entry (``agent`` its script, ``name`` agent.sh or agent.py,
# its manifest changed by ``changes``), a broker for a run, and a model stand-in.
@pytest.fixture
def make_world(tmp_path, monkeypatch):
    made: list = []

    def make(name: str, agent: str, **changes):
        from harness.paths import harness_root

        co = tmp_path / "co"
        ad = co / "adapters" / "echo_agent_adapter"
        ad.mkdir(parents=True)
        shutil.copytree(harness_root() / "adapters" / "_shared", co / "adapters" / "_shared")
        (co / "adapters" / "index.yaml").write_text(yaml.safe_dump({"entries": ["echo-agent"]}), encoding="utf-8")
        # (It runs on this computer's platform, Windows too, which an entry names itself.)
        changes["compute"] = {**HERE["compute"], **changes.get("compute", {})}
        (ad / "manifest.yaml").write_text(yaml.safe_dump(_m(**changes)), encoding="utf-8")
        (ad / "runner.py").write_text(RUNNER, encoding="utf-8")
        src = co / "catalog_upstream" / "echo-agent"
        src.mkdir(parents=True)
        (src / name).write_text(agent, encoding="utf-8")
        upstream.write_record(src, repo="https://github.com/e/e", commit=COMMIT, tag="v1",
                              licence="MIT", imported="2026-11-14")
        inst = tmp_path / "inst"
        inst.mkdir()
        monkeypatch.setattr(install, "installed", lambda entry: inst)
        run_dir = tmp_path / "run"
        (run_dir / "ws").mkdir(parents=True)
        task = run_dir / "inputs" / "task.md"
        task.parent.mkdir()
        task.write_text("Say hello.", encoding="utf-8")
        ptmp = Path(tempfile.mkdtemp(prefix="hxn-", dir="/tmp"))
        b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[run_dir],
                          base=co).start()
        srv = ThreadingHTTPServer(("127.0.0.1", 0), _Model)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        _Model.seen = []
        w = {"co": co, "run": run_dir, "task": task, "ptmp": ptmp, "broker": b,
             "port": srv.server_address[1], "state": proxy.ProxyState({}, generations={})}
        made.append((b, srv, ptmp))
        return w

    yield make
    for b, srv, ptmp in made:
        b.stop()
        srv.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)


def _run(w, **kw):
    args = {"proxy_state": w["state"], "proxy_port": w["port"], "provider": "openai",
            "workspace": w["run"] / "ws", "outputs_dir": w["run"] / "out",
            "scratch": w["run"] / "scratch", "inputs": {"task": w["task"]},
            "connection": "api_key", "model": "gpt-x", "checker": _Checker(),
            "broker_path": str(w["ptmp"] / broker.SOCKET_NAME), "tmp": w["ptmp"],
            "base": w["co"]}
    args.update(kw)
    return entry_run.run_entry("echo-agent", "run", **args)


def _report(w) -> dict[str, str]:
    lines = (w["run"] / "out" / "report.md").read_text(encoding="utf-8").splitlines()
    return dict(x.split(": ", 1) for x in lines if ": " in x)


# ---------------------------------------------------------------------------------------
# A container entry
# ---------------------------------------------------------------------------------------

BASH_AGENT = r'''
out="$OUT/report.md"
body='{"model":"m","messages":[{"role":"user","content":"hi"}]}'
hp="${OPENAI_BASE_URL#http://}"; hp="${hp%%/*}"
answer=no
if exec 3<>"/dev/tcp/${hp%:*}/${hp#*:}"; then
  printf 'POST /chat/completions HTTP/1.0\r\nHost: %s\r\nAuthorization: Bearer %s\r\nContent-Type: application/json\r\nContent-Length: %d\r\n\r\n%s' \
    "$hp" "$OPENAI_API_KEY" "${#body}" "$body" >&3
  resp=""
  while IFS= read -r line <&3 || [ -n "$line" ]; do resp+="$line"; done
  exec 3<&-
  case "$resp" in *"hello from model"*) answer=yes;; esac
fi
if (exec 4<>/dev/tcp/1.1.1.1/80) 2>/dev/null; then direct=reached; else direct=blocked; fi
[ -e /etc/haskap-image ] && image=yes || image=no
[ -e /usr/bin/python3 ] && hostpy=visible || hostpy=hidden
(echo scribble > /etc/scribble) 2>/dev/null && etc=writable || etc=readonly
[ -S /run/haskap-risk.sock ] && risk=bound || risk=missing
printf '# Container\n\nuid: %s\nanswer: %s\ndirect: %s\nimage: %s\nhost python: %s\netc: %s\nrisk: %s\n' \
  "$EUID" "$answer" "$direct" "$image" "$hostpy" "$etc" "$risk" > "$out"
'''


# Returns: A gzipped layer holding the host's bash and the libraries it loads, at the
#   paths a merged-/usr system has them, and a marker file; None when bash or ldd is not
#   here.
def _bash_layer(path: Path, tools: tuple[str, ...] = ()) -> Path | None:
    import io
    import tarfile

    bash, ldd = shutil.which("bash"), shutil.which("ldd")
    if not bash or not ldd:
        return None
    more = {t: shutil.which(t) for t in tools}
    if None in more.values():
        return None
    out = subprocess.run([ldd, bash, *more.values()], capture_output=True, text=True,
                         check=False).stdout
    libs = [tok for line in out.splitlines() for tok in line.split()
            if tok.startswith("/") and not tok.endswith(":")]
    files = {"usr/bin/bash": os.path.realpath(bash),
             **{f"usr/bin/{t}": os.path.realpath(p) for t, p in more.items()}}
    for lib in libs:
        inside = lib.lstrip("/")
        if inside.startswith(("lib/", "lib64/")):
            inside = "usr/" + inside
        files[inside] = os.path.realpath(lib)
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for link, target in (("bin", "usr/bin"), ("lib", "usr/lib"), ("lib64", "usr/lib64")):
            info = tarfile.TarInfo(link)
            info.type, info.linkname = tarfile.SYMTYPE, target
            tar.addfile(info)
        for inside, real in files.items():
            tar.add(real, arcname=inside)
        marker = tarfile.TarInfo("etc/haskap-image")
        tar.addfile(marker, io.BytesIO(b""))
    import gzip

    path.write_bytes(gzip.compress(buf.getvalue()))
    return path


def test_a_container_entry_runs_on_its_image_with_the_same_way_out(make_world, tmp_path,
                                                                   monkeypatch):
    why = container.problem()
    if why:
        pytest.skip(why)
    layer = _bash_layer(tmp_path / "layer.tar.gz")
    if layer is None:
        pytest.skip("no bash and ldd to build a test image from")
    arch = container._ARCH.get(os.uname().machine, os.uname().machine)
    reg = _FakeRegistry(layer.read_bytes(), arch=arch)
    monkeypatch.setattr(container, "images_root", lambda: tmp_path / "images")
    image = {"ref": "docker.io/library/haskap-test", "digest": _digest(reg.index)}
    w = make_world("agent.sh", BASH_AGENT,
                   sandbox={"needs": ["container"], "image": image})
    # Not pulled yet: refused before anything starts.
    outcome = _run(w)
    assert outcome.status == "failed" and "not pulled as pinned" in outcome.detail
    container.pull(container.Pin(**image), fetch=reg)
    events: list[dict] = []
    outcome = _run(w, on_event=events.append)
    assert outcome.status == "completed", outcome
    report = _report(w)
    assert report == {"uid": "0", "answer": "yes", "direct": "blocked", "image": "yes",
                      "host python": "hidden", "etc": "writable", "risk": "bound"}
    assert len(_Model.seen) == 1 and _Model.seen[0]["auth"].startswith("Bearer hx-")
    # What it wrote to the image's places was in a layer gone with the run.
    rootfs, _config = container.installed(container.Pin(**image))
    assert not (rootfs / "etc" / "scribble").exists()
    assert events[-1]["event"] == "adapter_finished"
    # Its memory limit (the manifest's default compute.memory_mb) is recorded, and it kept
    # under it.
    limits = [e for e in events if e.get("control") == "memory_limit"]
    used = [e for e in events if e.get("control") == "memory_used"]
    assert [e["limit_mb"] for e in limits] == [2048] and limits[0]["unit"]
    assert len(used) == 1 and not used[0]["exceeded"] and used[0]["peak_mb"] < 2048


# Doubles a string until it is far over 128 MB: ended by the kernel at its limit.
GREEDY_AGENT = r'''
s=x
for i in $(eval echo {1..30}); do s=$s$s; done
printf '# Greedy\n\nsurvived: %s\n' "${#s}" > "$OUT/report.md"
'''


def test_a_container_entry_over_its_memory_limit_is_ended_with_a_clear_reason(
        make_world, tmp_path, monkeypatch):
    from harness.runtime import memory_limit

    why = container.problem() or memory_limit.problem()
    if why:
        pytest.skip(why)
    layer = _bash_layer(tmp_path / "layer.tar.gz")
    if layer is None:
        pytest.skip("no bash and ldd to build a test image from")
    arch = container._ARCH.get(os.uname().machine, os.uname().machine)
    reg = _FakeRegistry(layer.read_bytes(), arch=arch)
    monkeypatch.setattr(container, "images_root", lambda: tmp_path / "images")
    image = {"ref": "docker.io/library/haskap-test", "digest": _digest(reg.index)}
    w = make_world("agent.sh", GREEDY_AGENT,
                   sandbox={"needs": ["container"], "image": image},
                   compute={"memory_mb": 128})
    container.pull(container.Pin(**image), fetch=reg)
    events: list[dict] = []
    outcome = _run(w, on_event=events.append)
    assert outcome.status == "failed", outcome
    assert "more than its memory limit of 128 MB and was ended" in outcome.detail
    used = [e for e in events if e.get("control") == "memory_used"]
    assert len(used) == 1 and used[0]["exceeded"] and used[0]["limit_mb"] == 128
    assert not (w["run"] / "out" / "report.md").exists()
    # No failed scope is left behind.
    unit = next(e["unit"] for e in events if e.get("control") == "memory_limit")
    shown = subprocess.run(["systemctl", "--user", "show", f"{unit}.scope", "-p",
                            "LoadState", "--value"], capture_output=True, text=True,
                           check=False)
    assert shown.stdout.strip() == "not-found"


def test_a_container_entry_that_cannot_be_limited_is_refused_not_started(
        make_world, tmp_path, monkeypatch):
    from harness.runtime import memory_limit

    why = container.problem()
    if why:
        pytest.skip(why)
    layer = _bash_layer(tmp_path / "layer.tar.gz")
    if layer is None:
        pytest.skip("no bash and ldd to build a test image from")
    arch = container._ARCH.get(os.uname().machine, os.uname().machine)
    reg = _FakeRegistry(layer.read_bytes(), arch=arch)
    monkeypatch.setattr(container, "images_root", lambda: tmp_path / "images")
    image = {"ref": "docker.io/library/haskap-test", "digest": _digest(reg.index)}
    w = make_world("agent.sh", BASH_AGENT, sandbox={"needs": ["container"], "image": image})
    container.pull(container.Pin(**image), fetch=reg)
    monkeypatch.setattr(memory_limit, "problem", lambda: "no systemd here")
    outcome = _run(w)
    assert outcome.status == "failed"
    assert "runs on its image with a memory limit, and no systemd here" in outcome.detail
    assert not (w["run"] / "out" / "report.md").exists()


# ---------------------------------------------------------------------------------------
# Hosts of its own, through the same way out
# ---------------------------------------------------------------------------------------

HOSTS_AGENT = r'''
import json, os, socket, urllib.request
port = int(os.environ["HTTPS_PROXY"].rsplit(":", 1)[1])
def connect(target):
    s = socket.create_connection(("127.0.0.1", port), timeout=10)
    s.sendall(f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n\r\n".encode())
    head = s.recv(4096)
    if head.startswith(b"HTTP/1.1 200"):
        s.sendall(b"ping")
        got = s.recv(10).decode()
    else:
        got = head.split(b"\r\n")[0].decode()
    s.close()
    return got
allowed = connect("api.osv.dev:443")
refused = connect("evil.example:443")
req = urllib.request.Request(os.environ["OPENAI_BASE_URL"] + "/chat/completions",
    data=json.dumps({"model": "m", "messages": [{"role": "user", "content": "hi"}]}).encode(),
    headers={"Authorization": "Bearer " + os.environ["OPENAI_API_KEY"],
             "Content-Type": "application/json"})
answer = json.load(urllib.request.urlopen(req, timeout=20))["choices"][0]["message"]["content"]
open(os.path.join(os.environ["OUT"], "report.md"), "w").write(
    f"# Hosts\n\nallowed: {allowed}\nrefused: {refused}\nanswer: {answer}\n")
'''


def test_an_entry_reaches_exactly_its_hosts_and_its_model_through_one_way_out(
        make_world, monkeypatch):
    import socket

    upstream_srv = socket.socket()
    upstream_srv.bind(("127.0.0.1", 0))
    upstream_srv.listen(4)

    def pong():
        c, _ = upstream_srv.accept()
        with c:
            if c.recv(10) == b"ping":
                c.sendall(b"pong")

    threading.Thread(target=pong, daemon=True).start()
    real = way_out.HostsGate.__init__

    def resolved(self, *a, **k):
        k["resolve"] = lambda h, p: ("127.0.0.1", upstream_srv.getsockname()[1])
        real(self, *a, **k)

    monkeypatch.setattr(way_out.HostsGate, "__init__", resolved)
    w = make_world("agent.py", HOSTS_AGENT, network={"hosts": ["api.osv.dev"]})
    events: list[dict] = []
    try:
        outcome = _run(w, on_event=events.append)
    finally:
        upstream_srv.close()
    assert outcome.status == "completed", outcome
    assert _report(w) == {"allowed": "pong", "refused": "HTTP/1.1 403 Forbidden",
                          "answer": "hello from model"}
    refusals = [e for e in events if e.get("control") == "gate_refused"]
    assert [e["reason"] for e in refusals] == ["evil.example:443: not on the allow-list"]
    assert len(_Model.seen) == 1


# ---------------------------------------------------------------------------------------
# The GPU
# ---------------------------------------------------------------------------------------

GPU_AGENT = r'''
import glob, os
nodes = sorted(glob.glob("/dev/dri/renderD*"))
opened = "no"
if nodes:
    try:
        os.close(os.open(nodes[0], os.O_RDWR))
        opened = "yes"
    except OSError as exc:
        opened = str(exc)
open(os.path.join(os.environ["OUT"], "report.md"), "w").write(
    f"# GPU\n\nnodes: {len(nodes)}\nopened: {opened}\n")
'''


@pytest.mark.parametrize("asked", ["optional", "none"])
def test_the_gpu_is_in_the_jail_only_when_asked_for(make_world, asked):
    if not any(n.name == "dri" for n in gpu.devices().nodes) or \
            not list(Path("/dev/dri").glob("renderD*")):
        pytest.skip("no GPU render node this user may use here")
    w = make_world("agent.py", GPU_AGENT, compute={"gpu": asked})
    outcome = _run(w)
    assert outcome.status == "completed", outcome
    report = _report(w)
    if asked == "optional":
        assert report["opened"] == "yes" and int(report["nodes"]) >= 1
    else:
        assert report == {"nodes": "0", "opened": "no"}


# ---------------------------------------------------------------------------------------
# A virtual display
# ---------------------------------------------------------------------------------------

DISPLAY_AGENT = r'''
import os, subprocess
r = subprocess.run(["/usr/bin/xdpyinfo"], capture_output=True, text=True)
dims = [l.split(":", 1)[1].strip() for l in r.stdout.splitlines() if "dimensions" in l]
open(os.path.join(os.environ["OUT"], "report.md"), "w").write(
    f"# Display\n\ndisplay: {os.environ.get('DISPLAY')}\ndimensions: {dims[0] if dims else r.stderr.strip()[:200]}\n")
'''


def test_a_virtual_display_is_there_for_the_run_and_gone_after(make_world):
    if display.server() is None:
        pytest.skip("no Xvfb here (system or pinned)")
    if not os.access("/usr/bin/xdpyinfo", os.X_OK):
        pytest.skip("no xdpyinfo to look at the display with")
    w = make_world("agent.py", DISPLAY_AGENT, sandbox={"needs": ["display"]})
    before = set(Path("/tmp").glob("haskap-x11-*"))
    outcome = _run(w)
    assert outcome.status == "completed", outcome
    report = _report(w)
    assert report["display"] == ":99"
    assert report["dimensions"].startswith(display.SCREEN.rsplit("x", 1)[0])
    assert set(Path("/tmp").glob("haskap-x11-*")) == before
    assert not w["broker"]._displays


# ---------------------------------------------------------------------------------------
# An entry that calls no model
# ---------------------------------------------------------------------------------------

OFFLINE_AGENT = r'''
import os, socket
try:
    socket.create_connection(("127.0.0.1", 18080), timeout=3).close()
    proxy = "reached"
except OSError:
    proxy = "none"
open(os.path.join(os.environ["OUT"], "report.md"), "w").write(f"# Offline\n\nproxy: {proxy}\n")
'''


class _NoGrants:
    # A proxy state that fails the test if a grant is asked for.
    def mint(self, **_k):
        raise AssertionError("an entry that calls no model was given a grant")

    extend = revoke = mint


def test_an_entry_that_calls_no_model_runs_with_no_grant_and_no_network(make_world):
    from harness.entries.manifest import CONNECTIONS

    w = make_world("agent.py", OFFLINE_AGENT, models={
        "protocol": "none", "connections": dict.fromkeys(CONNECTIONS, "unsupported")})
    outcome = _run(w, proxy_state=_NoGrants(), connection="local")
    assert outcome.status == "completed", outcome
    assert _report(w) == {"proxy": "none"}
    assert _Model.seen == []


# ---------------------------------------------------------------------------------------
# An entry that starts containers of its own, through Haskap's Docker-compatible socket
# ---------------------------------------------------------------------------------------

# Inside the jail: talks to $DOCKER_HOST (Haskap's engine) to pull-check, create, start and
# exec a container of a pinned image, running a refused command and an allowed one, and an
# unpinned image. Writes what it saw.
ENGINE_AGENT = r'''
import json, os, socket, struct, sys
sock = os.environ["DOCKER_HOST"].replace("unix://", "")
def call(method, route, obj=None):
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM); s.connect(sock)
    b = json.dumps(obj).encode() if obj is not None else b""
    h = f"{method} /v1.44{route} HTTP/1.1\r\nHost: d\r\n"
    if b: h += f"Content-Length: {len(b)}\r\n"
    h += "\r\n"; s.sendall(h.encode() + b)
    rf = s.makefile("rb"); st = int(rf.readline().split()[1]); L = 0
    while True:
        x = rf.readline()
        if x in (b"\r\n", b"\n", b""): break
        n, _, v = x.decode().partition(":")
        if n.lower() == "content-length": L = int(v.strip())
    data = rf.read(L) if L else b""
    try: return st, json.loads(data) if data else None
    except ValueError: return st, data
def execrun(cid, cmd):
    st, out = call("POST", f"/containers/{cid}/exec", {"Cmd": cmd, "AttachStdout": True,
                   "AttachStderr": True})
    eid = out["Id"]
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM); s.connect(sock)
    b = json.dumps({"Detach": False}).encode()
    s.sendall((f"POST /v1.44/exec/{eid}/start HTTP/1.1\r\nHost: d\r\nContent-Length: {len(b)}\r\n\r\n").encode() + b)
    rf = s.makefile("rb"); rf.readline()
    while True:
        x = rf.readline()
        if x in (b"\r\n", b"\n", b""): break
    out1 = b""; err = b""
    while True:
        hdr = rf.read(8)
        if len(hdr) < 8: break
        stream, n = hdr[0], struct.unpack(">L", hdr[4:])[0]
        d = rf.read(n)
        if stream == 2: err += d
        else: out1 += d
    _, info = call("GET", f"/exec/{eid}/json")
    return info["ExitCode"], out1.decode(), err.decode()
ref = open(os.environ["TASK"]).read().strip()
_, ver = call("GET", "/version")
_, created = call("POST", "/containers/create", {"Image": ref, "Cmd": ["tail"]})
cid = created["Id"]
call("POST", f"/containers/{cid}/start")
euid = execrun(cid, ["/usr/bin/bash", "-c", "echo $EUID"])
rm = execrun(cid, ["/usr/bin/bash", "-c", "rm -rf /"])
net = execrun(cid, ["/usr/bin/bash", "-c", "exec 3<>/dev/tcp/1.1.1.1/80 && echo reached || echo blocked"])
unpinned = call("POST", "/containers/create", {"Image": "docker.io/library/other"})
open(os.path.join(os.environ["OUT"], "report.md"), "w").write("# Engine\n\n" + json.dumps(
    {"api": ver["ApiVersion"], "euid": euid[1].strip(), "rm_code": rm[0], "rm_err": rm[2][:40],
     "net": (net[1] + net[2]), "unpinned": unpinned[0]}) + "\n")
'''


def test_an_entry_starts_only_haskaps_container_sandboxes_through_the_socket(
        make_world, tmp_path, monkeypatch):
    from harness.runtime import container, memory_limit

    why = container.problem() or memory_limit.problem()
    if why:
        pytest.skip(why)
    layer = _bash_layer(tmp_path / "layer.tar.gz")
    if layer is None:
        pytest.skip("no bash and ldd to build a test image from")
    arch = container._ARCH.get(os.uname().machine, os.uname().machine)
    reg = _FakeRegistry(layer.read_bytes(), arch=arch)
    monkeypatch.setattr(container, "images_root", lambda: tmp_path / "images")
    ref = "docker.io/library/haskap-test"
    digest = _digest(reg.index)
    container.pull(container.Pin(ref=ref, digest=digest), fetch=reg)
    w = make_world("agent.py", ENGINE_AGENT,
                   sandbox={"needs": ["container-engine"],
                            "engine_images": [{"ref": ref, "digest": digest}]})
    # The agent reads the image ref from its task file.
    w["task"].write_text(ref, encoding="utf-8")
    events: list[dict] = []
    outcome = _run(w, on_event=events.append, model="gpt-x")
    assert outcome.status == "completed", outcome
    seen = json.loads((w["run"] / "out" / "report.md").read_text(encoding="utf-8").split("\n\n", 1)[1])
    assert seen["api"] and seen["euid"] == "0"
    # A refused command never runs in the container; an unpinned image is refused.
    assert seen["rm_code"] == 126 and "Haskap refused" in seen["rm_err"]
    assert "blocked" in seen["net"] or "unreachable" in seen["net"]
    assert seen["unpinned"] == 404
    # The engine's containers were torn down with the run.
    assert not list((w["run"]).glob("container-engine/*/c-*"))
