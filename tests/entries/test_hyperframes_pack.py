# tests/entries/test_hyperframes_pack.py
# Purpose: Checks the HyperFrames entry ("Make a video from HTML"): a pack giving its host
#   HyperFrames 0.9.85 (Apache-2.0) at its release tag, installed by npm ci from its lockfile
#   (every package by its integrity hash), with the pinned Chrome Headless Shell, Node and FFmpeg,
#   no setting of Haskap's; its upstream copy pinned; its brief; and, where it is installed and
#   bubblewrap can start a sandbox, the real jail rendering a small composition with the
#   brief's own commands (pointed at the pinned Chrome and FFmpeg through HyperFrames's
#   documented variables), with no network, to an MP4.
# Used by: pytest (scripts/run_tests.py collects it). A jailed render is skipped where the
#   entry is not installed (`harness entries install hyperframes`) or no sandbox can start.

from __future__ import annotations

import json
import re
import shutil
import socket
import tempfile
from pathlib import Path

import pytest

from harness.entries import broker, install, registry, support
from harness.entries import run as entry_run
from harness.entries.manifest import CONNECTIONS
from tests.entries.test_run_entry import _bwrap_works

ROOT = Path(__file__).resolve().parents[2]
COMMIT = "a4d96cdb312ee2c5647ad3ecc2bd7b6cdb49aeb5"


def _entry() -> registry.Entry:
    e = registry.get("hyperframes")
    assert e is not None, "hyperframes is not listed in adapters/index.yaml"
    return e


def test_it_is_a_sound_pack_of_the_pinned_release():
    from harness.entries import packs

    e = _entry()
    m = e.manifest
    assert m.upstream.commit == COMMIT and m.upstream.tag == "v0.9.85"
    assert m.upstream.licence == "Apache-2.0" and e.source_refusal() == ""
    assert packs.problems(e) == [] and list(m.pack.hosts) == ["claude-code", "codex"]
    assert m.install.method == "npm-ci" and m.compute.machine is True
    assert tuple(m.compute.platforms) == ("linux-x64",) and m.risk.tier == "R1"
    assert set(m.pack.tools) == {"node", "hyperframes", "chromium", "ffmpeg", "ffprobe"}
    assert (m.shelf, m.group) == ("content", "video")
    assert [(o.kind, o.glob) for o in m.entry_points[0].outputs] == [
        ("video", "*.mp4"), ("image", "still.png")]
    # It reaches no network, and its own reports and downloads are off.
    assert not m.network.hosts and m.network.web == "none"
    assert m.pack.env == {"HYPERFRAMES_NO_TELEMETRY": "1", "HYPERFRAMES_NO_UPDATE_CHECK": "1",
                          "HYPERFRAMES_NO_AUTO_INSTALL": "1",
                          "HYPERFRAMES_NO_OPTIONAL_INSTALL": "1"}


def test_its_upstream_record_is_pinned_and_its_licence_is_apache_2_0():
    record = json.loads((ROOT / "catalog_upstream" / "hyperframes"
                         / ".haskap-upstream.json").read_text())
    assert record["commit"] == COMMIT and record["tag"] == "v0.9.85"
    assert record["repo"] == "https://github.com/heygen-com/hyperframes"
    assert record["licence"] == "Apache-2.0" and re.fullmatch(r"[0-9a-f]{64}",
                                                              record["tree_sha256"])
    text = (_entry().source_dir / "LICENSE").read_text()
    assert "Apache License" in text and "Version 2.0, January 2004" in text


def test_an_entry_that_calls_no_model_works_on_every_connection():
    m = _entry().manifest
    assert {c: support.refusal(m, c) for c in CONNECTIONS}["claude_sub"] == ""


def test_its_downloads_are_pinned_by_hash_and_its_lockfile_by_integrity():
    e = _entry()
    for d in e.manifest.install.data:
        assert re.fullmatch(r"[0-9a-f]{64}", d.sha256)
    assert {d.to for d in e.manifest.install.data} == {"browser", "node", "ffmpeg/bin"}
    lock = json.loads((e.adapter_dir / "package-lock.json").read_text())
    pkgs = {k: v for k, v in lock["packages"].items() if k}
    assert pkgs["node_modules/hyperframes"]["version"] == "0.9.85"
    assert pkgs["node_modules/hyperframes"]["license"] == "Apache-2.0"
    assert all(v.get("integrity", "").startswith("sha512-") for v in pkgs.values())
    assert all(v["resolved"].startswith("https://registry.npmjs.org/") for v in pkgs.values())
    # esbuild's native build for this platform is named, so it is installed.
    assert not pkgs["node_modules/@esbuild/linux-x64"].get("optional")


def test_its_brief_points_hyperframes_at_the_pinned_programs_and_forbids_the_network():
    from harness.entries import packs

    e = _entry()
    text = packs.brief(e, Path("/out")) if install.installed(e) else \
        (e.adapter_dir / "brief.md").read_text()
    for name in ("HYPERFRAMES_BROWSER_PATH", "HYPERFRAMES_FFMPEG_PATH",
                 "HYPERFRAMES_FFPROBE_PATH"):
        assert name in text
    assert "API key" in text and "npm or npx" in text
    assert "hyperframes lint" in text and "hyperframes snapshot" in text
    if install.installed(e):
        assert "/out/video.mp4" in text and "/out/still.png" in text
        assert f"{e.source_dir}/skills/hyperframes/SKILL.md" in text


# A composition of one two-second title, as HyperFrames's own starter has it.
COMPOSITION = """<!doctype html>
<html lang="en"><head><meta charset="UTF-8">
<script src="https://cdn.jsdelivr.net/npm/gsap@3.15.0/dist/gsap.min.js"></script>
<style>html,body{margin:0;width:640px;height:360px;overflow:hidden;background:#101820}
#t{color:#fff;font:600 56px sans-serif;position:absolute;left:60px;top:140px}</style></head>
<body><div id="root" data-composition-id="main" data-start="0" data-duration="2"
 data-width="640" data-height="360">
<h1 id="t" class="clip" data-start="0" data-duration="2" data-track-index="0">Haskap</h1></div>
<script>window.__timelines = window.__timelines || {};
const tl = gsap.timeline({ paused: true });
tl.fromTo("#t", { opacity: 0 }, { opacity: 1, duration: 0.5 }, 0.2);
window.__timelines["main"] = tl;</script></body></html>
"""


def _ready() -> bool:
    e = registry.get("hyperframes")
    return e is not None and install.installed(e) is not None and _bwrap_works()


@pytest.mark.skipif(not _ready(), reason="HyperFrames is not installed here, or no sandbox")
def test_the_jail_renders_a_composition_to_an_mp4_with_no_network(tmp_path):
    e = _entry()
    inst = install.installed(e)
    ws, out, scratch = tmp_path / "ws", tmp_path / "out", tmp_path / "scratch"
    for d in (ws / "video", out, scratch / "home"):
        d.mkdir(parents=True)
    (ws / "video" / "index.html").write_text(COMPOSITION)
    env = {"HOME": str(scratch / "home"), "TMPDIR": str(scratch), "LANG": "C.UTF-8",
           "PATH": f"{inst}/node/bin:/usr/bin:/bin",
           **e.manifest.pack.env,
           "HYPERFRAMES_BROWSER_PATH": f"{inst}/browser/chrome-headless-shell",
           "HYPERFRAMES_FFMPEG_PATH": f"{inst}/ffmpeg/bin/ffmpeg",
           "HYPERFRAMES_FFPROBE_PATH": f"{inst}/ffmpeg/bin/ffprobe"}
    hyperframes = f"{inst}/node_modules/hyperframes/bin/hyperframes.mjs"
    script = (f"set -e\nnode {hyperframes} lint\n"
              f"node {hyperframes} render --quality draft -o {out}/video.mp4\n"
              f"{inst}/ffmpeg/bin/ffmpeg -loglevel error -y -ss 1 -i {out}/video.mp4 "
              f"-frames:v 1 {out}/still.png\n")
    ptmp = Path(tempfile.mkdtemp(prefix="hxh-", dir="/tmp"))
    # No gate: the jail's one way out is a socket nothing answers, so it reaches nothing.
    dead = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    dead.bind(str(ptmp / "relay.sock"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()

    class _NoGrant:
        def extend(self, *_a, **_k) -> None:
            pass

    try:
        request = {"op": "launch", "entry": e.id,
                   "plan": {"argv": ["/bin/sh", "-c", script], "env": env, "chdir": str(ws / "video"),
                            "ro": [str(inst), str(ws)], "rw": [str(ws / "video"), str(out),
                                                               str(scratch)]},
                   "proxy_socket": "/tmp/relay.sock", "signin": False, "risk_socket": ""}
        exited = entry_run._launch_and_wait(request, str(ptmp / broker.SOCKET_NAME), _NoGrant(),
                                            "", entry_run.Controls(), 600, lambda _e: None)
    finally:
        b.stop()
        dead.close()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert exited.get("event") == "exited" and exited["returncode"] == 0, exited
    from harness.workflow import artifacts

    assert artifacts.check_file("video", out / "video.mp4") == ""
    assert artifacts.check_file("image", out / "still.png") == ""
    assert (out / "video.mp4").stat().st_size > 2_000
