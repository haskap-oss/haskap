# tests/entries/test_pack_containers.py
# Purpose: A skill pack's container tools (manifest pack.container_tools:
#   MLT's `melt`, `ffmpeg`, `ffprobe`): programs its host agent calls by name that run on the
#   pack's pinned images
#   through Haskap's container engine, not in the host's jail.
#   * the manifest holds them to the pack's own pinned engine_images, a program path in the
#     image, read-only mounts of its installation in a place of their own, and no setting of
#     Haskap's, a path, a proxy, a key or a token;
#   * the broker gives the engine only the host's writable places that are the run's own
#     (never its plan sign-in), its covers, and the pack's read-only folders, with no way out;
#   * through the real container tool (adapters/_shared/injail/container_tool.py), a container
#     sees the working copy at its own path and writes there, sees the host's hidden folders
#     empty and its read-only ones read-only, sees nothing else of this computer and nothing of
#     the supervisor's environment, has no network, has each command checked first (a refused
#     one never runs), passes the exit code back and is removed after.
# Used by: pytest (scripts/run_tests.py collects it). The jailed part is skipped where
#   bubblewrap, a container overlay root or a memory limit is not available here.

from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest
import yaml

from harness.entries import broker, manifest, packs, registry
from harness.runtime import container, container_engine, memory_limit
from tests.entries.test_needs_jailed import _bash_layer
from tests.entries.test_sandbox_needs import _digest, _FakeRegistry

# ------------------------------------------------------------------ the manifest

IMAGE = "docker.io/mltframework/melt"


def _mlt_doc() -> dict:
    return yaml.safe_load((registry.get("mlt").adapter_dir / "manifest.yaml").read_text(encoding="utf-8"))


def _tool(d: dict) -> dict:
    return d["pack"]["container_tools"]["melt"]


# On Windows MLT runs Shotcut's own melt.exe (pack.platform_tools), so its manifest there has
# no container tools: the container path these check is Linux's.
LINUX_CONTAINERS = pytest.mark.skipif(
    sys.platform == "win32", reason="on Windows MLT runs its own melt.exe, not a container tool")


@LINUX_CONTAINERS
def test_the_mlt_manifest_holds():
    e = registry.get("mlt")
    assert e.manifest.pack.container_tools and packs.problems(e) == []


@pytest.mark.parametrize(("change", "why"), [
    # Container tools need the engine, and the engine needs container tools.
    (lambda d: d["sandbox"].update(needs=[], engine_images=[]), "exactly when"),
    (lambda d: d["pack"].update(container_tools={}), "exactly when"),
    # Only the pack's own pinned images.
    (lambda d: _tool(d).update(image="docker.io/library/other"),
     "not one of its sandbox.engine_images"),
    # A program path in the image.
    (lambda d: _tool(d).update(argv=["melt"]), "absolute path"),
    # Never a setting of Haskap's, a path, a proxy or a key.
    (lambda d: _tool(d).update(env={"LD_PRELOAD": "x"}), "env"),
    (lambda d: _tool(d).update(env={"PATH": "/x"}), "env"),
    (lambda d: _tool(d).update(env={"HTTPS_PROXY": "x"}), "env"),
    (lambda d: _tool(d).update(env={"HASKAP_X": "x"}), "env"),
    # Its read-only folders go in a place of their own, never over a system place, and come
    # from its installation.
    (lambda d: _tool(d).update(mounts={"/usr/lib": "x"}), "system place"),
    (lambda d: _tool(d).update(mounts={"/opt/x": "../x"}), "inside"),
    # A name of its own.
    (lambda d: d["pack"]["container_tools"].update({"Bad Name": {
        "image": IMAGE, "argv": ["/x"]}}), "command name"),
])
def test_a_container_tool_is_held_to_the_packs_pinned_images(change, why, monkeypatch):
    # The rules a container tool is held to, read as on Linux, where MLT's manifest keeps them.
    monkeypatch.setattr(manifest, "_platform_key", lambda: "linux-x64")
    doc = _mlt_doc()
    change(doc)
    with pytest.raises(ValueError, match=why):
        manifest.EntryManifest.model_validate(doc)


# ------------------------------------------------------------------ what the broker gives

@LINUX_CONTAINERS
def test_the_broker_gives_only_the_runs_own_writable_places_and_no_way_out(tmp_path,
                                                                          monkeypatch):
    run = tmp_path / "run"
    ws, signin = run / "ws", tmp_path / "claude-config"
    for d in (ws, signin):
        d.mkdir(parents=True)
    monkeypatch.setattr(container, "problem", lambda: "")
    monkeypatch.setattr(memory_limit, "problem", lambda: "")
    monkeypatch.setattr(container, "installed", lambda pin: (tmp_path, {}))
    got = {}

    class _Engine:
        def __init__(self, images, work, **kw):
            got.update(images=images, work=work, **kw)

    monkeypatch.setattr(container_engine, "Engine", _Engine)
    b = broker.Broker(tmp_path / "b.sock", private_tmp=tmp_path, writable=[run])
    covers = [("--tmpfs", str(ws / ".agents")), ("--remount-ro", str(ws / ".agents"))]
    mlt = registry.get("mlt")
    b._pack_engine_for(mlt, "", [(ws, ws), (signin, signin)], covers)
    assert got["images"] == {IMAGE: mlt.manifest.sandbox.engine_images[0].digest}
    # The working copy (the run's own), never the plan's sign-in outside the run.
    assert got["binds"] == [(ws, str(ws), False)]
    assert got["covers"] == covers and got["way_out"] is None
    assert got["memory_mb"] == mlt.manifest.compute.memory_mb
    assert got["work"].parent == run / "container-engine" and got["work"].name.startswith("mlt-")
    # It mounts nothing of its installation into its containers.
    assert got["image_binds"] == {}


@LINUX_CONTAINERS
def test_the_broker_links_each_container_tool_to_the_container_tool():
    _pack, mounts = broker._pack_tool_mounts({"pack": "mlt"}, None)
    tool = str(packs.CONTAINER_TOOL)
    assert ("--ro-bind", tool, tool) in mounts
    links = {m[2] for m in mounts if m[0] == "--symlink" and m[1] == tool}
    assert links == {f"{packs.TOOLS_INSIDE}/melt", f"{packs.TOOLS_INSIDE}/ffmpeg",
                     f"{packs.TOOLS_INSIDE}/ffprobe"}
    assert os.access(packs.CONTAINER_TOOL, os.X_OK)


# ------------------------------------------------------------------ a container, jailed

class _Risk:
    def __init__(self) -> None:
        self.seen: list[str] = []

    def __call__(self, command: str, cwd: str):
        self.seen.append(command)
        ok = "forbidden" not in command
        return ok, "fine" if ok else "not this one"


@pytest.mark.skipif(bool(container.problem()) or bool(memory_limit.problem()),
                    reason="containers or a memory limit are not available here")
def test_a_container_tool_runs_in_a_sandbox_of_the_hosts_own_places(tmp_path, monkeypatch):
    layer = _bash_layer(tmp_path / "layer.tar.gz")
    if layer is None:
        pytest.skip("no bash and ldd to build a test image from")
    arch = container._ARCH.get(os.uname().machine, os.uname().machine)
    reg = _FakeRegistry(layer.read_bytes(), arch=arch)
    monkeypatch.setattr(container, "images_root", lambda: tmp_path / "images")
    ref = "docker.io/library/haskap-test"
    digest = _digest(reg.index)
    container.pull(container.Pin(ref=ref, digest=digest), fetch=reg)
    run = tmp_path / "run"
    ws, private = run / "ws", tmp_path / "private"
    for d in (ws / ".agents" / "skills", ws / "sealed", private):
        d.mkdir(parents=True)
    (ws / ".agents" / "skills" / "x.md").write_text("hidden\n", encoding="utf-8")
    (ws / "sealed" / "keep.txt").write_text("keep\n", encoding="utf-8")
    (private / "secret.txt").write_text("secret\n", encoding="utf-8")
    covers, _make = broker._covers([ws / ".agents"], [ws / "sealed"], [], [(ws, ws)])
    risk = _Risk()
    eng = container_engine.Engine({ref: digest}, run / "container-engine" / "t", risk=risk,
                                  memory_mb=256, binds=[(ws, str(ws), False)], covers=covers)
    link = tmp_path / "bin" / "bash"
    link.parent.mkdir()
    link.symlink_to(packs.CONTAINER_TOOL)
    monkeypatch.setenv("HASKAP_SUPERVISOR_ONLY", "leaked")
    env = {"PATH": "/usr/bin:/bin", broker.CONTAINER_SOCKET_ENV: str(eng.path),
           broker.CONTAINER_TOOLS_ENV: json.dumps(
               {"bash": {"image": ref, "argv": ["/usr/bin/bash", "-c"], "env": {"MINE": "1"}}})}

    # Run as the host runs it: by its command name, a link to the container tool.
    def tool(script: str) -> subprocess.CompletedProcess:
        return subprocess.run([str(link), script], cwd=ws, env=env, capture_output=True,
                              text=True, timeout=60, check=False)

    try:
        # The working copy at its own path, writable; its output and exit code come back.
        r = tool("echo made > made.txt; echo \"$PWD\"; exit 3")
        assert r.returncode == 3 and r.stdout.strip() == str(ws), r.stderr
        assert (ws / "made.txt").read_text(encoding="utf-8") == "made\n"
        # The host's hidden folder is empty, its read-only one read-only.
        r = tool("echo $(< .agents/skills/x.md); echo $(< sealed/keep.txt); "
                 "echo x > sealed/new.txt || echo refused")
        assert "hidden" not in r.stdout and "keep" in r.stdout and "refused" in r.stdout
        assert not (ws / "sealed" / "new.txt").exists()
        # Nothing else of this computer, nothing of the supervisor's environment, its own
        # settings only, and no network.
        r = tool(f"echo $(< {private}/secret.txt) ${{HASKAP_SUPERVISOR_ONLY:-clean}} $MINE; "
                 "exec 3<>/dev/tcp/1.1.1.1/80 && echo reached || echo blocked")
        assert "secret" not in r.stdout and "clean 1" in r.stdout
        assert "blocked" in r.stdout and "reached" not in r.stdout
        # Each command checked first; a refused one never runs.
        r = tool("echo forbidden > no.txt")
        assert r.returncode == 126 and "Haskap refused" in r.stderr
        assert not (ws / "no.txt").exists()
        assert any(c.startswith("/usr/bin/bash -c 'echo made") for c in risk.seen)
        # Each container is removed after its command.
        assert not list((run / "container-engine" / "t").glob("c-*"))
    finally:
        eng.close()
    # Without the engine, the tool says so.
    r = tool("true")
    assert r.returncode == 125 and "not reachable" in r.stderr
