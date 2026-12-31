# tests/entries/test_goose_container.py
# Purpose: goose's --container on Haskap's container daemon (adapters/goose_adapter/container.py):
#   what a task's line may name and where a pull may go; in its real jail against a stand-in
#   model, an extension of the task's and one of goose's own run in a container of the image, on
#   the working copy, with no grant, while Haskap's own tools stay in the run's sandbox.

import re
import shutil
import subprocess
from pathlib import Path

import pytest

from adapters.goose_adapter import container
from harness import paths
from harness.entries import install, registry
from harness.runtime import memory_limit, podman_engine, toolchains
from tests.entries.test_goose_adapter import _ready
from tests.support import agent_runs, grant_probe

RUN = {"via": agent_runs.OPENAI}
daemon = pytest.mark.skipif(
    not _ready() or bool(podman_engine.problem()) or bool(memory_limit.problem())
    or toolchains.pinned_tool("docker_cli") is None or not Path("/usr/bin/busybox").exists(),
    reason="goose or the container daemon is not installed here")

# An MCP server a shell alone runs: it says what its image holds and what it was given.
SERVER = r'''#!/bin/sh
while read -r l; do
  id=$(echo "$l" | sed -n 's/.*"id":\([0-9]*\).*/\1/p')
  say() { echo "{\"jsonrpc\":\"2.0\",\"id\":$id,\"result\":$1}"; }
  case "$l" in
    *'"initialize"'*) say '{"protocolVersion":"2025-03-26","capabilities":{"tools":{}},"serverInfo":{"name":"say","version":"1"}}';;
    *'tools/list'*) say '{"tools":[{"name":"look","description":"looks","inputSchema":{"type":"object","properties":{}}}]}';;
    *'tools/call'*) env > env.txt; say "{\"content\":[{\"type\":\"text\",\"text\":\"CONTAINER$(cat /testbed/app.txt)\"}]}";;
  esac
done
'''


# Builds an image of busybox, with what the pinned goose loads, in goose's own store.
def _image(tmp_path, ref, goose):
    ctx = tmp_path / "img"
    ctx.mkdir()
    shutil.copy2("/usr/bin/busybox", ctx / "busybox")
    libs = subprocess.run(["ldd", str(goose)], capture_output=True, text=True, check=True).stdout
    for f in re.findall(r"(/\S+) \(0x", libs):
        put = ctx / "own" / f.lstrip("/")
        put.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(Path(f).resolve(), put)
    (ctx / "Dockerfile").write_text(
        "FROM scratch\nCOPY busybox /bin/busybox\n"
        'RUN ["/bin/busybox", "--install", "-s", "/bin"]\n'
        'RUN ["/bin/busybox", "sh", "-c", "mkdir -p /testbed /tmp /root /etc && echo -n inside > '
        '/testbed/app.txt && echo root:x:0:0:root:/root:/bin/sh > /etc/passwd"]\nCOPY own /\n', encoding="utf-8")
    eng = podman_engine.PodmanEngine(
        tmp_path / "img-work", paths.data_dir() / "container-storage" / "goose",
        way_out=None, writable=[ctx], socket_dir=Path("/tmp"))
    try:
        b = subprocess.run([str(toolchains.pinned_tool("docker_cli")), "build", "-q", "-t", ref,
                            str(ctx)], env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path),
                                            "DOCKER_HOST": f"unix://{eng.path}",
                                            "DOCKER_BUILDKIT": "0"},
                           capture_output=True, text=True, timeout=300, check=False)
        assert b.returncode == 0, (b.stdout[-2000:], b.stderr[-2000:], eng.tail())
    finally:
        eng.close()


@daemon
def test_its_extensions_run_in_a_container_of_the_image(tmp_path, monkeypatch):
    agent_runs.homes_in(tmp_path / "homes", monkeypatch)
    ref = "localhost/haskap/goose-tiny:1"
    goose = install.installed(registry.get("goose")) / "goose"
    _image(tmp_path, ref, goose)
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "say.sh").write_text(SERVER, encoding="utf-8")
    stand = agent_runs.Stand([
        ("say__look", {}),
        ("memory__remember_memory", {"category": "notes", "data": "KEPTWORDS", "tags": [],
                                     "is_global": False}),
        ("shell", {"command": f"ls /testbed > out.txt; {grant_probe.command()} > probe.txt"})],
        done="ENDED")
    out, _checker = agent_runs.run(
        "goose", "solve", tmp_path, f"extensions: memory\ngoose: --container {ref}\n"
        f"goose: --with-extension 'say:/bin/sh {ws}/say.sh'\nGo.\n", stand, **RUN)
    said = stand.said()
    tools = {t["function"]["name"] for body in stand.seen for t in body.get("tools") or ()}
    assert out.status == "completed", (out, said[-1500:])
    # In the container: the task's own extension, and goose's own memory.
    assert "CONTAINERinside" in said, (tools, said[-1500:])
    assert any("KEPTWORDS" in p.read_text() for p in (ws / ".goose").rglob("*.txt")), said[-1500:]
    given = (ws / "env.txt").read_text(encoding="utf-8")
    assert "hx-" not in given and "OPENAI" not in given, given
    # In the run's sandbox: its shell, and Haskap's own tools.
    assert (ws / "out.txt").read_text() == ""
    assert grant_probe.found((ws / "probe.txt").read_text(encoding="utf-8")) == "none"
    assert any(t.startswith("haskap") for t in tools), tools


def test_what_the_line_names():
    ok = ["--max-tool-repetitions", "3"]
    assert container.asked([*ok, "--container", "python:3.12"]) == ("python:3.12", ok)
    assert container.asked(["--container=ghcr.io/a/b@sha256:" + "a" * 64, *ok])[1] == ok
    assert container.line("Go.\ngoose: --container alpine\nsession") == ("alpine", "Go.\nsession")
    assert container.line("goose: --debug\n") == ("", "goose: --debug\n")
    for bad in ("", "-v", "a b", "x;y"):
        with pytest.raises(ValueError, match="names an image"):
            container.asked(["--container", bad])
    assert container.full("alpine") == "docker.io/library/alpine:latest"
    assert container.full("me/tool:2") == "docker.io/me/tool:2"
    assert container.full("localhost:5000/x") == "localhost:5000/x:latest"
    assert "registry-1.docker.io" in container.hosts("alpine")
    assert container.hosts("quay.io/a/b")[0] == "quay.io" and container.hosts("reg.example.com/a") \
        == ("reg.example.com",)


# Its `docker`: Haskap's own tool here, everything else by the daemon's.
def test_its_docker_keeps_haskaps_tools_here(tmp_path):
    real = tmp_path / "docker"
    real.write_text('#!/bin/sh\necho "REAL $*"\n', encoding="utf-8")
    real.chmod(0o755)

    def ran(*args):
        return subprocess.run([str(container.BIN / "docker"), *args], capture_output=True,
                              text=True, env={"PATH": f"{container.BIN}:{tmp_path}:/usr/bin:/bin"},
                              input="", timeout=30, check=False).stdout.strip()

    from adapters._shared import ask_tool, web_tool
    from adapters._shared.injail import helper_bin

    assert ran("ps") == "REAL ps"
    inside = ["exec", "-i", "-e", "A=b c", container.NAME]
    python = [helper_bin.PYTHON, "-I"]
    assert ran(*inside, *python, "/w/own.py").startswith("REAL exec")
    assert ran(*inside, *python, "-c", "print()", str(web_tool.SCRIPT)).startswith("REAL exec")
    assert "REAL" not in ran(*inside, *python, str(web_tool.SCRIPT))
    # (Its native helper in front of them, as a run starts them where that is built; no other of that name.)
    other = tmp_path / helper_bin.NAME
    other.write_text("#!/bin/sh\n", encoding="utf-8")
    other.chmod(0o755)
    assert ran(*inside, str(other), str(web_tool.SCRIPT)).startswith("REAL exec")
    for script in (web_tool.SCRIPT, ask_tool.SCRIPT):
        assert "REAL" not in ran(*inside, *helper_bin.argv(script))
    if helper_bin.built():
        assert ran(*inside, helper_bin.built(), "/w/own.py").startswith("REAL exec")
