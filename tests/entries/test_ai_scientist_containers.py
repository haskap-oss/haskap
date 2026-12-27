# tests/entries/test_ai_scientist_containers.py
# Purpose: AI-Scientist-v3's container mode on Haskap's container daemon: Haskap's `docker`
#   (adapters/ai_scientist_v3_adapter/shim/haskap_docker.py) leaves every command alone except a
#   run or create of the run's agent image on a network, which it gives what its agents have in
#   the jail; its Containerfile is pinned. And, on the real daemon (rootless Podman), a session
#   container started exactly as its scripts start one (`docker run -d --rm --init --user
#   "$(id -u):$(id -g)" --network bridge|host ... sleep infinity`, then `docker exec ...
#   /usr/local/bin/headless claude ...`): the agent there is Haskap's program, with the run's
#   grant from the environment, its model reached at 127.0.0.1:<the jail's port> (through
#   Haskap's relay on bridge, the daemon's own namespace on host), and its call's skills sent
#   from the container's /workspace, checked and offered by Haskap read-only.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import base64
import importlib.util
import json
import os
import socket
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from harness.entries import broker, rendered_skills
from harness.runtime import podman_engine, toolchains, winsock_unix

linux_only = pytest.mark.skipif(sys.platform == "win32", reason=(
    "AI-Scientist-v3 runs only on Linux, its containers on Haskap's container daemon "
    "there"))

ROOT = Path(__file__).resolve().parents[2]
ADAPTER = ROOT / "adapters" / "ai_scientist_v3_adapter"
INJAIL = ROOT / "adapters" / "_shared" / "injail"
GOOD = "---\nname: edit-program\ndescription: Edit the program.\n---\nEdit program.py.\n"
# Its Containerfile's base (python:3.12-slim on bookworm, by its index's digest).
BASE = ("docker.io/library/python@sha256:"
        "44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64")


def _wrapper():
    spec = importlib.util.spec_from_file_location("haskap_docker",
                                                  ADAPTER / "shim" / "haskap_docker.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_its_containerfile_is_pinned():
    text = (ADAPTER / "container" / "Containerfile").read_text(encoding="utf-8")
    assert f"FROM {BASE}" in text
    assert "snapshot.debian.org/archive/debian/$SNAPSHOT" in text and "ARG SNAPSHOT=2026" in text
    assert "sha256sum -c" in text and "--require-hashes" in text
    lock = (ADAPTER / "container" / "image-requirements.lock").read_text(encoding="utf-8")
    assert "scholarly==" in lock and "--hash=sha256:" in lock
    # Named by its content: a change to what it is built from is a new image.
    from adapters.ai_scientist_v3_adapter import runner

    assert runner.image_tag().startswith(runner.IMAGE_REPO + ":")


def test_it_parses_run_options_as_the_docker_cli_does():
    w = _wrapper()
    args = ["-d", "--rm", "--init", "--name", "s", "--user", "1:1", "--network", "host",
            "-e", "HOME=/h", "-v", "/a:/workspace", "-it", "-w/workspace", "--env-file=x",
            "img", "sleep", "infinity"]
    at, seen = w.parse(args)
    assert args[at] == "img"
    assert seen["--network"][-1][1] == "host" and seen["-w"][-1][1] == "/workspace"
    assert w.parse(["--rm", "--", "img"])[0] == 2


# Every other command, image and network, unchanged; the agent image on a network given the
# agents' places, sockets, environment and the relay.
@linux_only
def test_only_the_agent_image_on_a_network_is_changed(tmp_path, monkeypatch):
    w = _wrapper()
    ids = {"agent:1": "sha256:aa", "sha256:aa": "sha256:aa", "other:1": "sha256:bb"}
    monkeypatch.setattr(w, "inspect", lambda real, ref: {
        "Id": ids[ref], "Env": ["PATH=/usr/local/bin:/usr/bin"], "Entrypoint": None,
        "Cmd": ["bash"]} if ref in ids else None)
    ro, rw = tmp_path / "bin", tmp_path / "home"
    ro.mkdir()
    rw.mkdir()
    (rw / "sealed").mkdir()
    (rw / "hidden").mkdir()
    sock = tmp_path / "s.sock"
    sock.touch()
    cfg = {"image": "agent:1", "ro": [str(ro)], "rw": [str(rw)], "sealed": [str(rw / "sealed")],
           "hidden": [str(rw / "hidden"), "/elsewhere"], "sockets": [str(sock), "/nope.sock"],
           "headless": str(ro / "headless"), "path": [str(ro)], "env": {"A": "1"},
           "pass": ["HASKAP_HOST_GRANT"], "python": "/usr/local/bin/python3",
           "relay": "/r.py", "port": 18080, "way_out": ["169.254.1.3", 3128]}
    monkeypatch.setenv("HASKAP_HOST_GRANT", "tok")
    base = ["-d", "--network", "none", "--user", "1:1", "sha256:aa", "sleep", "infinity"]
    assert w.rewrite("docker", cfg, base) == base
    # Without --user, as the daemon's root (its image's agent user is no id there).
    assert w.rewrite("docker", cfg, ["--network=none", "agent:1", "python", "-V"]) == [
        "--user", "0:0", "--network=none", "agent:1", "python", "-V"]
    # Its evaluator's runner is started through Haskap's step, bound read-only; a command that
    # only names that file is not.
    ran = ["/usr/local/bin/python3", "-I", "-S", "/h/src/variants_pipeline/sandbox_runner.py",
           "--evaluator", "/e.py"]
    here = ADAPTER / "shim" / "haskap_evaluator.py"
    assert w.rewrite("docker", cfg, ["--network", "none", "--user", "0:0", "agent:1", *ran]) == [
        "--network", "none", "--user", "0:0", "--mount",
        f"type=bind,src={here},dst={w.EVALUATOR},readonly", "agent:1", *ran[:3], w.EVALUATOR,
        *ran[3:]]
    cat = ["--network", "none", "--user", "0:0", "agent:1", "cat", "x", ran[3]]
    assert w.rewrite("docker", cfg, cat) == cat
    other = ["-d", "other:1", "sleep", "infinity"]
    assert w.rewrite("docker", cfg, other) == other
    got = w.rewrite("docker", cfg, ["-d", "--network", "bridge", "sha256:aa", "sleep",
                                    "infinity"])
    at = got.index("sha256:aa")
    opts, cmd = got[:at], got[at + 1:]
    assert f"type=bind,src={ro},dst={ro},readonly" in opts
    assert f"type=bind,src={rw},dst={rw}" in opts
    assert f"type=bind,src={rw / 'sealed'},dst={rw / 'sealed'},readonly" in opts
    assert any(o.startswith(f"type=tmpfs,dst={rw / 'hidden'}") for o in opts)
    assert not any("/elsewhere" in o or "/nope.sock" in o for o in opts)
    assert f"type=bind,src={sock},dst={sock}" in opts
    assert f"type=bind,src={ro / 'headless'},dst=/usr/local/bin/headless,readonly" in opts
    assert f"PATH={ro}:/usr/local/bin:/usr/bin" in opts and "A=1" in opts
    # The grant by name only: never its value on the command line.
    assert "HASKAP_HOST_GRANT" in opts and not any("tok" in o for o in got)
    assert opts[opts.index("--entrypoint") + 1] == "/usr/local/bin/python3"
    assert cmd == ["-I", "/r.py", "18080", "169.254.1.3", "3128", "--", "sleep", "infinity"]
    # Its own entrypoint behind the relay; with no command, the image's.
    got = w.rewrite("docker", cfg, ["--entrypoint", "python", "agent:1", "-c", "1"])
    assert got.count("--entrypoint") == 1 and got[-4:] == ["--", "python", "-c", "1"]
    assert w.rewrite("docker", cfg, ["agent:1"])[-2:] == ["--", "bash"]
    # On --network host the daemon's namespace serves the port: no relay.
    host = w.rewrite("docker", cfg, ["--network=host", "agent:1", "sleep", "1"])
    assert "--entrypoint" not in host and host[-2:] == ["sleep", "1"]
    # The relay's native form where the runner gave one that is here (helper_bin), started
    # as the entrypoint with the relay's script; one that is not here: the Python, as before.
    native = tmp_path / "haskap-helper"
    native.touch()
    got = w.rewrite("docker", {**cfg, "relay_native": str(native)},
                    ["--network", "bridge", "agent:1", "sleep", "1"])
    at = got.index("agent:1")
    assert got[got.index("--entrypoint") + 1] == str(native)
    assert got[at + 1:] == ["/r.py", "18080", "169.254.1.3", "3128", "--", "sleep", "1"]
    got = w.rewrite("docker", {**cfg, "relay_native": str(tmp_path / "gone")},
                    ["--network", "bridge", "agent:1", "sleep", "1"])
    assert got[got.index("--entrypoint") + 1] == "/usr/local/bin/python3"


def test_skills_are_sent_from_a_container_and_checked_the_same(tmp_path):
    svc = rendered_skills.SkillService(tmp_path / "s.sock", roots=(tmp_path / "work",),
                                       offered=tmp_path / "offered",
                                       record=tmp_path / rendered_skills.RECORD)
    sent = {"edit-program": {"SKILL.md": base64.b64encode(GOOD.encode()).decode()}}
    got = svc.decide(json.dumps({"cwd": "/workspace", "folder": ".claude/skills",
                                 "skills": sent}).encode())
    assert (Path(got["plugin"]) / "skills" / "edit-program" / "SKILL.md").read_text(encoding="utf-8") == GOOD
    bad = {"x": {"SKILL.md": base64.b64encode(b"---\nname: x\nhooks: {}\n---\n").decode()}}
    assert "hooks" in svc.decide(json.dumps({"cwd": "/workspace", "skills": bad}).encode())[
        "refused"]


# A stand-in of the run's way out: every plain HTTP request answered (the proxy's model
# answer), a CONNECT joined to its host (the daemon's pull of the base image), each recorded.
class _Model:
    def __init__(self, path: Path):
        self.asked: list[str] = []
        self.srv = winsock_unix.unix_listen(str(path), 32)
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while True:
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            threading.Thread(target=self._one, args=(c,), daemon=True).start()

    def _one(self, c):
        head = b""
        while b"\r\n\r\n" not in head:
            got = c.recv(4096)
            if not got:
                return
            head += got
        line = head.split(b"\r\n", 1)[0].decode()
        self.asked.append(line)
        if line.startswith("CONNECT "):
            host, port = line.split()[1].rsplit(":", 1)
            try:
                up = socket.create_connection((host, int(port)), timeout=60)
            except OSError:
                c.sendall(b"HTTP/1.1 502 Not reached\r\n\r\n")
                c.close()
                return
            c.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
            threading.Thread(target=_pipe, args=(c, up), daemon=True).start()
            _pipe(up, c)
            return
        body = b'{"answer": "from the model"}'
        c.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: "
                  + str(len(body)).encode() + b"\r\nConnection: close\r\n\r\n" + body)
        c.close()

    def close(self):
        self.srv.close()


def _pipe(a, b):
    try:
        while (d := a.recv(65536)):
            b.sendall(d)
    except OSError:
        pass
    finally:
        for x in (a, b):
            try:
                x.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


# The agent Haskap's wrapper would start, in the container: its skills checked through the
# client (sent), its grant, and a request to its model at the jail's port.
AGENT = r'''#!/usr/local/bin/python3 -I
import json, os, subprocess, sys, urllib.request
plugin = subprocess.run(["/usr/local/bin/python3", "-I", os.environ["HASKAP_INJAIL"]
                         + "/skills_client.py", ".claude/skills"],
                        capture_output=True, text=True)
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
answer = opener.open("http://127.0.0.1:18080/v1/messages", timeout=30).read().decode()
p = plugin.stdout.strip()
try:
    open(os.path.join(p, "skills", "added.md"), "w").write("x")
    writable = True
except OSError:
    writable = False
json.dump({"args": sys.argv[1:], "grant": os.environ.get("HASKAP_HOST_GRANT", ""),
           "plugin": p, "skill": open(os.path.join(p, "skills", "edit-program", "SKILL.md")).read()
           if p else "", "writable": writable, "answer": answer, "err": plugin.stderr,
           "cwd": os.getcwd(), "uid": os.getuid()}, open("agent.json", "w"))
'''


def _ready() -> bool:
    return (not podman_engine.problem() and toolchains.pinned_tool("docker_cli") is not None
            and _online())


# Online only when the run allows Docker Hub (HASKAP_NETWORK_ALLOW, as
# tests/entries/test_podman_engine.py's pull).
def _online() -> bool:
    if "registry-1.docker.io" not in os.environ.get("HASKAP_NETWORK_ALLOW", ""):
        return False
    try:
        socket.create_connection(("registry-1.docker.io", 443), timeout=5).close()
        return True
    except OSError:
        return False


@pytest.mark.skipif(not _ready(), reason="the pinned Podman or Docker CLI is not here, or no "
                                         "network for its base image")
@pytest.mark.parametrize("network", ["bridge", "host"])
def test_an_agent_session_container_runs_haskaps_agent_with_its_controls(tmp_path, network):
    model = _Model(tmp_path / "way.sock")
    bin_dir, offered, home, call = (tmp_path / n for n in ("bin", "offered", "home", "call"))
    for d in (bin_dir, offered, home, call):
        d.mkdir()
    (call / ".claude" / "skills" / "edit-program").mkdir(parents=True)
    (call / ".claude" / "skills" / "edit-program" / "SKILL.md").write_text(GOOD, encoding="utf-8")
    (bin_dir / "claude").write_text(AGENT, encoding="utf-8")
    (bin_dir / "headless").write_text('#!/bin/sh\nshift_agent=$1; shift\nexec "$CLAUDE_CODE_BIN" "$@"\n', encoding="utf-8")
    for f in ("claude", "headless"):
        (bin_dir / f).chmod(0o755)
    skills_sock = tmp_path / "skills.sock"
    svc = rendered_skills.SkillService(skills_sock, roots=(), offered=offered,
                                       record=tmp_path / rendered_skills.RECORD).start()
    eng = podman_engine.PodmanEngine(tmp_path / "work", tmp_path / "store",
                                     way_out=tmp_path / "way.sock", writable=[tmp_path],
                                     readable=[INJAIL], sockets=[(skills_sock, str(skills_sock))],
                                     also_ports=(broker.PROXY_PORT,), socket_dir=Path("/tmp"))
    cli = str(toolchains.pinned_tool("docker_cli"))
    env = {"PATH": "/usr/bin:/bin", "HOME": str(eng.work / "home"),
           "DOCKER_HOST": f"unix://{eng.path}", "DOCKER_BUILDKIT": "0",
           "HASKAP_DOCKER_CLI": cli, "HASKAP_HOST_GRANT": "the-grant",
           "HASKAP_AGSCI_CONTAINERS": str(tmp_path / "containers.json")}
    tag = "localhost/haskap/ai-scientist-v3-agent:test"
    (tmp_path / "containers.json").write_text(json.dumps({
        "docker": str(broker.DOCKER_SHIM), "image": tag,
        "ro": [str(bin_dir), str(offered), str(INJAIL)], "rw": [str(home)],
        "hidden": [], "sealed": [], "sockets": [str(skills_sock)],
        "headless": str(bin_dir / "headless"), "path": [str(bin_dir)],
        "env": {"HASKAP_INJAIL": str(INJAIL), "HASKAP_SKILLS_SEND": "1",
                "CLAUDE_CODE_BIN": str(bin_dir / "claude"),
                rendered_skills.SOCKET_ENV: str(skills_sock)},
        "pass": ["HASKAP_HOST_GRANT"], "grants": ["HASKAP_HOST_GRANT"],
        "python": "/usr/local/bin/python3", "relay": str(INJAIL / "way_out_relay.py"),
        "port": broker.PROXY_PORT, "way_out": [podman_engine.WAY_OUT_ADDRESS,
                                                podman_engine.PROXY_PORT]}), encoding="utf-8")
    docker = [str(Path(os.sys.executable)), "-I", str(ADAPTER / "shim" / "haskap_docker.py")]

    def run(*args, timeout=600):
        return subprocess.run([*docker, *args], env=env, capture_output=True, text=True,
                              timeout=timeout, check=False)

    try:
        model_asked = len(model.asked)
        p = subprocess.run([cli, "pull", BASE], env=env, capture_output=True, text=True,
                           timeout=900, check=False)
        if p.returncode != 0:
            pytest.skip(f"its base image could not be pulled: {p.stderr[-300:]}")
        assert subprocess.run([cli, "tag", BASE, tag], env=env, check=False).returncode == 0
        # As src/scripts/lib/container_agent.sh starts a session, then an agent in it.
        r = run("run", "-d", "--rm", "--init", "--name", "s1", "--user",
                f"{os.getuid()}:{os.getgid()}", "--network", network, "-e", "HOME=/home/agent-home",
                "-e", "USER=agent", "-v", f"{call}:/workspace", "-v", f"{home}:/home/agent-home",
                "-w", "/workspace", tag, "sleep", "infinity")
        assert r.returncode == 0, (r.stderr, eng.tail())
        e = run("exec", "-w", "/workspace", "s1", "env", "HEADLESS_MODELS_DEV_CACHE=",
                "/usr/local/bin/headless", "claude", "--model", "m", "--prompt", "hi",
                timeout=300)
        assert e.returncode == 0, (e.stdout, e.stderr, eng.tail())
        got = json.loads((call / "agent.json").read_text(encoding="utf-8"))
        assert got["grant"] == "the-grant" and got["args"] == ["--model", "m", "--prompt", "hi"]
        assert got["answer"] == '{"answer": "from the model"}', got
        assert len(model.asked) > model_asked and "/v1/messages" in model.asked[-1]
        assert got["skill"] == GOOD and got["plugin"].startswith(str(offered)), got
        assert got["writable"] is False and got["cwd"] == "/workspace"
        # Its files are this account's, as on a Docker host.
        assert (call / "agent.json").stat().st_uid == os.getuid()
        rows = rendered_skills.rows(tmp_path)
        assert any(r.get("cwd") == "/workspace" and r.get("skill") == "edit-program"
                   for r in rows)
    finally:
        subprocess.run([cli, "rm", "-f", "s1"], env=env, capture_output=True, check=False)
        eng.close()
        svc.close()
        model.close()
