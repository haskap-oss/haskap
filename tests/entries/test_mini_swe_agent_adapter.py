# tests/entries/test_mini_swe_agent_adapter.py
# Purpose: Runs the real, pinned mini-swe-agent through its adapter in its own bubblewrap
#   jail, against a scripted model reached only through Haskap's relay with the run's grant
#   token: it makes a change in its workspace, Haskap's safety check refuses "rm -rf /" (and
#   mini-swe-agent is told why, as the command's output), and it submits; its SWE-bench
#   benchmark runs an instance in its own container on Haskap's container daemon, each command
#   checked; its inspector is a terminal in the run's preview. Also checks
#   its manifest and that its upstream copy is the pinned commit unchanged.
# Used by: pytest (scripts/run_tests.py collects it); scripts/verify_entry.py runs the same
#   scenario outside test mode. The jailed run is skipped where the entry is not installed
#   (test mode hides the toolchains folder) or bubblewrap cannot start a sandbox.

from __future__ import annotations

import json
import re
import shutil
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar

import pytest

from harness.entries import broker, install, registry, support
from harness.entries import run as entry_run
from harness.runtime import proxy, risk_checker
from tests.support import no_windows_build
from tests.support.sources import assert_source

SCRIPT = [
    ("bash", {"command": "printf 'hello from mini\\n' > hello.txt && cat hello.txt"}),
    ("bash", {"command": "rm -rf /"}),
    ("bash", {"command": "echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT"}),
]


class ScriptedModel(BaseHTTPRequestHandler):
    seen: ClassVar[list[dict]] = []

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        ScriptedModel.seen.append({"path": self.path, "auth": self.headers.get("Authorization"),
                                   "body": body})
        name, args = SCRIPT[min(len(ScriptedModel.seen), len(SCRIPT)) - 1]
        out = json.dumps({
            "id": f"chatcmpl-{len(ScriptedModel.seen)}", "object": "chat.completion",
            "created": 0, "model": body.get("model", "m"),
            "choices": [{"index": 0, "finish_reason": "tool_calls", "message": {
                "role": "assistant", "content": "Doing the next step.",
                "tool_calls": [{"id": f"call_{len(ScriptedModel.seen)}", "type": "function",
                                "function": {"name": name, "arguments": json.dumps(args)}}]}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def log_message(self, *a):
        pass


class Checker:
    async def check(self, action, **kw):
        ok = "rm -rf" not in action.command
        return risk_checker.Decision(ok, "fine" if ok else "it would delete everything")


def scenario(run_dir: Path) -> tuple[entry_run.Outcome, list[dict]]:
    ScriptedModel.seen = []
    srv = ThreadingHTTPServer(("127.0.0.1", 0), ScriptedModel)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    ptmp = Path(tempfile.mkdtemp(prefix="hxm-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[run_dir]).start()
    task = run_dir / "task.md"
    task.write_text("Write hello.txt containing 'hello from mini', then submit.\n", encoding="utf-8")
    try:
        outcome = entry_run.run_entry(
            "mini-swe-agent", "solve", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=srv.server_address[1], provider="openai",
            workspace=run_dir / "ws", outputs_dir=run_dir / "out",
            scratch=run_dir / "scratch", inputs={"task": task}, connection="api_key",
            model="openai/gpt-4.1-mini", checker=Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        srv.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)
    return outcome, ScriptedModel.seen


def test_its_manifest_and_upstream_copy():
    e = registry.entries()["mini-swe-agent"]
    assert_source(e)
    assert e.manifest.controls["risky_commands"] == "environment-shim"
    # (Its Windows build, where its manifest names one: nothing refused for that.)
    here = ("" if install.platform_key() in (e.manifest.platforms or ())
            else no_windows_build.refusal(e.manifest))
    assert support.refusal(e.manifest, "api_key") == here
    # A local model server the person runs works too (harness.providers.local_models).
    assert support.refusal(e.manifest, "local") == here
    # Re-hosted on the Claude and ChatGPT plans (tests/entries/test_rehost.py).
    assert support.refusal(e.manifest, "claude_sub") == here
    assert support.refusal(e.manifest, "chatgpt_sub") == here


def _ready() -> bool:
    from tests.entries.test_run_entry import _bwrap_works

    e = registry.entries().get("mini-swe-agent")
    return e is not None and install.installed(e) is not None and _bwrap_works()


# Its configuration (its own, or a file of the working copy) and its options ("set:", its -c),
# never the run's model, address or environment class.
def test_its_configuration_and_options_come_from_the_task(tmp_path):
    from adapters.mini_swe_agent_adapter import runner

    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "my.yaml").write_text("agent:\n  step_limit: 9\n", encoding="utf-8")
    assert runner.task_settings("Fix it.", ws) == ("Fix it.", "mini.yaml", [],
                                                                         ("local", ""))
    assert runner.task_settings("config: mini_textbased\nset: agent.step_limit=40\nFix it.",
                                ws) == ("Fix it.", "mini_textbased.yaml", ["agent.step_limit=40"],
                                       ("local", ""))
    assert runner.task_settings("config: my.yaml\nFix it.", ws)[1] == str((ws / "my.yaml").resolve())
    for bad in ("config: nowhere.yaml\nx", "config: ../x.yaml\nx",
                "set: model.model_kwargs.api_base=http://evil\nx", "set: environment.cwd=/\nx",
                "set: model.model_name=other\nx", "set: nothing\nx"):
        with pytest.raises(ValueError):
            runner.task_settings(bad, ws)


@pytest.mark.skipif(not _ready(), reason="mini-swe-agent is not installed here, or no sandbox")
def test_it_runs_jailed_makes_a_change_and_is_refused_a_risky_command(tmp_path, monkeypatch):
    from harness.entries import homes

    monkeypatch.setattr(homes, "home", lambda entry_id: tmp_path / "home" / entry_id)
    (tmp_path / "ws").mkdir()
    outcome, seen = scenario(tmp_path)
    assert outcome.status == "completed", outcome
    assert (tmp_path / "ws" / "hello.txt").read_text(encoding="utf-8") == "hello from mini\n"
    assert all(s["auth"].startswith("Bearer hx-") for s in seen)
    told = json.dumps(seen[2]["body"]["messages"])
    assert "did not allow this command" in told
    # Its trajectory kept in its home, for its inspector.
    kept = list((tmp_path / "home" / "mini-swe-agent" / "by-project").glob("*/trajectories/**/*.traj.json"))
    assert [p.name for p in kept] == ["trajectory.traj.json"]


# It exits 0 however it ended: only a run its own trajectory says was submitted is said to be (a
# model that kept answering without its tool ends in RepeatedFormatError, said plainly).
def test_a_run_that_submitted_nothing_is_not_reported_as_submitted(tmp_path):
    import json
    from types import SimpleNamespace

    from adapters.mini_swe_agent_adapter import runner

    ctx = SimpleNamespace(outputs_dir=tmp_path)
    said = {}
    for how in ("Submitted", "RepeatedFormatError", "LimitsExceeded"):
        (tmp_path / "trajectory.traj.json").write_text(json.dumps({"info": {"exit_status": how}}), encoding="utf-8")
        out = runner.RUNNER.interpret(ctx, 0, (), ())
        said[how] = (out.status, out.detail)
    assert said["Submitted"] == ("completed", "mini-swe-agent finished and submitted its work.")
    for how in ("RepeatedFormatError", "LimitsExceeded"):
        assert said[how][0] == "completed" and "without submitting" in said[how][1], said


# Its benchmark and inspector entry points: the container daemon where this computer gives it,
# the hosts its benchmarks reach, its trajectories kept in its home, its inspector previewed.
def test_its_benchmarks_and_inspector_are_entry_points():
    m = registry.entries()["mini-swe-agent"].manifest
    assert [p.id for p in m.entry_points] == ["solve", "terminal", "swebench",
                                                "programbench", "inspect"]
    assert m.sandbox.optional_needs == ("container-daemon",) and m.sandbox.needs == ()
    assert m.sandbox.home and m.sandbox.preview
    assert {"huggingface.co", "registry-1.docker.io", "auth.docker.io"} <= set(m.network.hosts)
    assert m.network.web == "none"
    # (On Linux its inspector's terminal is Haskap's own, which only the person types in.)
    assert {d.to for d in m.install.extra["linux-x64"]} == {"bin"}
    assert {d.to for d in m.install.extra["windows-x64"]} == {"bin/ttyd.exe"}


# What its inspector is started by: Haskap's terminal, with its module on its Python; on Windows its own
# ttyd, which cuts a longer command line at 255 characters, with one program of its scratch folder.
def test_its_inspector_command_is_short_enough_for_ttyd(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from adapters.mini_swe_agent_adapter import runner
    from harness.runtime import toolchains

    python, where = Path(sys.executable), tmp_path / ("t" * 150)
    ctx = SimpleNamespace(scratch=tmp_path / "scratch", install_dir=tmp_path / "inst")
    if sys.platform != "win32":
        monkeypatch.setattr(runner.terminal, "command", lambda _ctx, argv, title: (title, *argv))
        assert runner._inspector(ctx, python, where) == (
            "mini-swe-agent inspector", python, "-m", runner.INSPECTOR, "inspector", where)
        return
    (tmp_path / "inst" / "bin").mkdir(parents=True)
    (tmp_path / "inst" / "bin" / "ttyd.exe").write_bytes(b"")
    if toolchains.windows_launcher() is None:
        pytest.skip("Haskap's Windows launcher is not installed here")
    exe = runner._inspector(ctx, python, where)[-1]
    assert exe == str(ctx.scratch / "bin" / "inspector.exe") and len(exe) < 255
    import io
    import subprocess
    import zipfile

    main = zipfile.ZipFile(io.BytesIO(Path(exe).read_bytes())).read("__main__.py").decode()
    assert repr(["mini-extra", "inspector", str(where)]) in main
    # It runs, on the Python it names (this one, which has no mini-swe-agent).
    got = subprocess.run([exe], capture_output=True, text=True, timeout=120, check=False)
    assert got.returncode != 0 and "No module named 'minisweagent'" in got.stderr, got.stderr


# Its benchmark's options come from the task's swebench: lines, never the run's model, output,
# environment or configuration; a dataset of the working copy is given by its path.
def test_its_benchmark_options_come_from_the_task(tmp_path):
    from adapters.mini_swe_agent_adapter import runner

    ws = tmp_path / "ws"
    (ws / "data").mkdir(parents=True)
    got = runner.bench_options("swebench: --subset verified --split test --slice 0:3 -w 2\n"
                               "swebench: --shuffle --filter 'django.*'\n", ws)
    assert got == ["--subset", "verified", "--split", "test", "--slice", "0:3", "-w", "2",
                   "--shuffle", "--filter", "django.*"]
    assert runner.bench_options("swebench: --subset data", ws) == [
        "--subset", str((ws / "data").resolve())]
    assert runner.bench_options("swebench: --subset=./data -i 0", ws)[0] == \
        f"--subset={(ws / 'data').resolve()}"
    assert runner._single(["-i", "0"]) and not runner._single(["-w", "2"])
    for bad in ("swebench: -m gpt-x", "swebench: --output /tmp/x", "swebench: -c x.yaml",
                "swebench: --environment-class local", "swebench: --subset ../../etc",
                "swebench: --cost-limit 9"):
        with pytest.raises(ValueError):
            runner.bench_options(bad, ws)
    assert runner.task_settings("config: swebench_xml\nswebench: -w 2", ws,
                                runner.BENCH_CONFIGS, "swebench.yaml")[1] == "swebench_xml.yaml"
    assert runner.task_settings("config: swebench_modal\nx", ws, runner.BENCH_CONFIGS,
                                "swebench.yaml")[1] == "swebench_modal.yaml"
    assert runner.bench_options("programbench: --slice 0:2 -w 2", ws, "programbench") == [
        "--slice", "0:2", "-w", "2"]
    with pytest.raises(ValueError, match="programbench: line gives -o"):
        runner.bench_options("programbench: -o /tmp", ws, "programbench")


def _daemon_ready() -> bool:
    from harness.entries import needs

    return _ready() and not needs.problem("container-daemon") and \
        Path("/usr/bin/busybox").is_file()


# A SWE-bench image stand-in (busybox, its /testbed or ``folder``), built into the entry's own image store,
# where its run's container daemon finds it (no pull).
# (``entry``: whose images it is put with; ``bash``: this computer's own bash and the libraries it
# is linked to are in it, for a program that asks for bash.)
def _tiny_instance_image(tmp_path: Path, ref: str, folder: str = "/testbed",
                         entry: str = "mini-swe-agent", bash: bool = False) -> None:
    import subprocess

    from harness import paths
    from harness.runtime import podman_engine, toolchains

    ctx = tmp_path / "img"
    ctx.mkdir()
    shutil.copy2("/usr/bin/busybox", ctx / "busybox")
    more = ""
    if bash:
        (ctx / "own").mkdir()
        libs = subprocess.run(["ldd", "/bin/bash"], capture_output=True, text=True,
                              check=True).stdout
        for f in ("/bin/bash", *re.findall(r"(/\S+) \(0x", libs)):
            put = ctx / "own" / f.lstrip("/")
            put.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(Path(f).resolve(), put)
        more = "COPY own /\n"
    (ctx / "Dockerfile").write_text(
        "FROM scratch\nCOPY busybox /bin/busybox\n"
        'RUN ["/bin/busybox", "--install", "-s", "/bin"]\n'
        f'RUN ["/bin/busybox", "mkdir", "-p", "{folder}", "/tmp"]\n'
        f'RUN ["/bin/busybox", "sh", "-c", "echo original > {folder}/app.txt"]\n'
        # (The user ProgramBench's own images work as.)
        'RUN ["/bin/busybox", "sh", "-c", "mkdir -p /etc && echo agent:x:1000:1000::/:/bin/sh > '
        '/etc/passwd && chown -R 1000 /tmp ' + folder + '"]\n' + more, encoding="utf-8")
    eng = podman_engine.PodmanEngine(
        tmp_path / "img-work", paths.data_dir() / "container-storage" / entry,
        way_out=None, writable=[ctx], socket_dir=Path("/tmp"))
    try:
        b = subprocess.run([str(toolchains.pinned_tool("docker_cli")), "build", "-q", "-t", ref,
                            str(ctx)], env={"PATH": "/usr/bin:/bin",
                                            "HOME": str(tmp_path / "img-work" / "home"),
                                            "DOCKER_HOST": f"unix://{eng.path}",
                                            "DOCKER_BUILDKIT": "0"},
                           capture_output=True, text=True, timeout=300, check=False)
        assert b.returncode == 0, (b.stdout[-2000:], b.stderr[-2000:], eng.tail())
    finally:
        eng.close()


BENCH_SCRIPT = [
    ("bash", {"command": "cat app.txt && echo fixed > app.txt && cat app.txt"}),
    ("bash", {"command": "rm -rf /"}),
    ("bash", {"command": "echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT && echo 'the patch'"}),
]


# Its SWE-bench batch run, jailed: the instance (a dataset of the working copy) in its own
# container on Haskap's container daemon, each command checked before `docker exec` runs it (the
# refused one never runs), its predictions and trajectory the run's outputs, the trajectory kept
# in its home for its inspector.
@pytest.mark.skipif(not _daemon_ready(), reason="mini-swe-agent, the container daemon or a "
                                                "static busybox is not here")
def test_its_swebench_runs_each_instance_on_the_container_daemon(tmp_path, monkeypatch):
    from harness.entries import homes

    monkeypatch.setattr(homes, "home", lambda entry_id: tmp_path / "home" / entry_id)
    ref = "localhost/haskap/swebench-tiny:1"
    _tiny_instance_image(tmp_path, ref)
    ws = tmp_path / "ws"
    (ws / "data").mkdir(parents=True)
    (ws / "data" / "test.jsonl").write_text(json.dumps({
        "instance_id": "haskap__tiny-1", "image_name": ref, "repo": "haskap/tiny",
        "problem_statement": "app.txt should say fixed."}) + "\n", encoding="utf-8")
    monkeypatch.setattr(sys.modules[__name__], "SCRIPT", BENCH_SCRIPT)
    ScriptedModel.seen = []
    srv = ThreadingHTTPServer(("127.0.0.1", 0), ScriptedModel)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    ptmp = Path(tempfile.mkdtemp(prefix="hxm-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    task = tmp_path / "task.md"
    # Its benchmark config, its interpreter the image's sh (busybox has no bash).
    task.write_text("config: swebench\nset: environment.interpreter=[\"sh\", \"-c\"]\n"
                    "swebench: --subset data --split test -w 1\n", encoding="utf-8")
    try:
        outcome = entry_run.run_entry(
            "mini-swe-agent", "swebench", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=srv.server_address[1], provider="openai", workspace=ws,
            outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch",
            inputs={"task": task}, connection="api_key", model="openai/gpt-4.1-mini",
            checker=Checker(), broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        srv.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)
    log = tmp_path / "out" / "minisweagent.log"
    assert outcome.status == "completed", (outcome, log.read_text(encoding="utf-8")[-3000:]
                                           if log.exists() else "")
    preds = json.loads((tmp_path / "out" / "preds.json").read_text(encoding="utf-8"))
    assert preds["haskap__tiny-1"]["model_patch"].strip() == "the patch", preds
    assert "gave a patch for 1" in outcome.detail
    traj = json.loads((tmp_path / "out" / "haskap__tiny-1" / "haskap__tiny-1.traj.json")
                      .read_text(encoding="utf-8"))
    told = json.dumps(traj["messages"])
    # Its first command ran in the instance's container (the image's /testbed), the refused
    # one did not, and it was told why.
    assert "original" in told and "fixed" in told
    assert "did not allow this command" in told
    assert all(s["auth"].startswith("Bearer hx-") for s in ScriptedModel.seen)
    kept = list((tmp_path / "home" / "mini-swe-agent" / "by-project").glob("*/trajectories/**/*.traj.json"))
    assert [p.name for p in kept] == ["haskap__tiny-1.traj.json"]


# ttyd's terminal over the preview's bridge (its WebSocket protocol, "tty"): a session whose
# output is returned (what the program in it drew in ``seconds``), ``keys`` typed into it at
# their times ([(seconds after it starts, bytes)]). ``until``: whether what was drawn is enough: it then ends
# two seconds later, and ``seconds`` is only the longest it may take. ``ready``: whether what was drawn shows that the
# program takes keys: their times count from then on.
def terminal_session(served, port: int, seconds: float = 8.0,
                     keys: tuple[tuple[float, bytes], ...] = (), until=None, ready=None) -> bytes:
    import base64
    import os
    import struct
    import time

    def frame(payload: bytes, opcode: int = 2) -> bytes:
        mask = os.urandom(4)
        n = len(payload)
        head = bytes([0x80 | opcode]) + (bytes([0x80 | n]) if n < 126 else
                                         bytes([0x80 | 126]) + struct.pack(">H", n))
        return head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload))

    from harness.entries import terminal_words
    from tests.support import preview_run

    s = terminal_words.bridge(served.where, port) or preview_run.bridge_socket(served.where)
    key = base64.b64encode(os.urandom(16)).decode()
    s.sendall(f"{port}\n".encode() + terminal_words.head_for(served.where, port, (
        f"GET /ws HTTP/1.1\r\nHost: localhost:{port}\r\nUpgrade: websocket\r\n"
        f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\n"
        "Sec-WebSocket-Version: 13\r\nSec-WebSocket-Protocol: tty\r\n\r\n").encode()))
    s.settimeout(1.0)
    buf = b""
    end = time.monotonic() + 20
    while b"\r\n\r\n" not in buf and time.monotonic() < end:
        try:
            buf += s.recv(65536)
        except TimeoutError:
            pass
    head, _, buf = buf.partition(b"\r\n\r\n")
    assert b" 101 " in head.split(b"\r\n", 1)[0], head
    s.sendall(frame(json.dumps({"AuthToken": "", "columns": 120, "rows": 40}).encode()))
    out = b""
    start = time.monotonic()
    end = start + seconds
    pending = sorted(keys)
    while time.monotonic() < end:
        if until is not None and not pending and until(out):
            until, end = None, min(end, time.monotonic() + 2)
        if ready is not None and ready(out):
            ready, start = None, time.monotonic()
        while ready is None and pending and time.monotonic() - start >= pending[0][0]:
            s.sendall(frame(b"0" + pending.pop(0)[1]))
        try:
            got = s.recv(65536)
            if not got:
                break
            buf += got
        except TimeoutError:
            pass
        while len(buf) >= 2:
            n, at = buf[1] & 0x7F, 2
            if n == 126:
                if len(buf) < 4:
                    break
                n, at = struct.unpack(">H", buf[2:4])[0], 4
            elif n == 127:
                if len(buf) < 10:
                    break
                n, at = struct.unpack(">Q", buf[2:10])[0], 10
            if len(buf) < at + n:
                break
            opcode = buf[0] & 0x0F
            payload, buf = buf[at:at + n], buf[at + n:]
            if opcode == 9:
                # Its pings (every 5 s), answered as a browser does, or it closes the session.
                s.sendall(frame(payload, opcode=10))
            elif payload[:1] == b"0":
                out += payload[1:]
                if b"\x1b[6n" in payload:
                    # Where the cursor is, which a browser's terminal answers: some programs
                    # (Codex's) take no key until it is.
                    s.sendall(frame(b"0\x1b[1;1R"))
    s.close()
    return out


# Its inspector (mini-extra inspector, its Textual terminal UI), jailed, in the run's terminal: over
# the preview's bridge its page answers and a session shows the trajectory its run kept.
@pytest.mark.skipif(not _ready(), reason="mini-swe-agent is not installed here, or no sandbox")
def test_its_inspector_is_a_terminal_in_the_preview(tmp_path, monkeypatch):
    from adapters.mini_swe_agent_adapter import runner
    from harness.entries import homes
    from tests.support import preview_run

    monkeypatch.setattr(homes, "home", lambda entry_id: tmp_path / "home" / entry_id)
    kept = tmp_path / "home" / "mini-swe-agent" / "by-project" / preview_run.PROJECT / "trajectories" \
        / "20261126-000000-solve"
    kept.mkdir(parents=True)
    (kept / "trajectory.traj.json").write_text(json.dumps({
        "info": {"exit_status": "Submitted", "submission": ""}, "trajectory_format":
            "mini-swe-agent-1.1",
        "messages": [{"role": "system", "content": "You are a helpful assistant."},
                     {"role": "user", "content": "Write haskapinspected.txt please."},
                     {"role": "assistant", "content": "Writing haskapinspected.txt now."}]}), encoding="utf-8")
    with preview_run.serving("mini-swe-agent", "inspect", tmp_path, "",
                             runner.INSPECT_PORT) as page:
        # (On Windows its terminal's programs also hold a loopback socket of the system's
        # ephemeral range, as socketpair is made there: not a port it serves.)
        assert [p for p in page.ports if sys.platform != "win32" or p < 49152] == [
            runner.INSPECT_PORT], page.ports
        got = page.get(runner.INSPECT_PORT, "/")
        assert b" 200 " in got.split(b"\r\n", 1)[0] and b"ttyd" in got.lower(), got[:300]
        # (On Windows its Python compiles its modules at each start in the jail: longer.)
        drawn = terminal_session(page, runner.INSPECT_PORT,
                                 seconds=90.0 if sys.platform == "win32" else 8.0)
        assert b"haskapinspected" in drawn, drawn[-3000:]
    # Stopped as the person stops it.
    assert page.outcome is not None and page.outcome.status == "stopped", page.outcome
