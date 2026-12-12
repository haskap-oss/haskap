# tests/entries/test_hyperframes_pack.py
# Purpose: Checks the HyperFrames entry ("Make a video from HTML"): a pack giving its host
#   HyperFrames 0.9.85 (Apache-2.0) at its release tag, installed by npm ci from its lockfile
#   (every package by its integrity hash), with the pinned Chrome Headless Shell, Node and FFmpeg
#   for each platform it runs on (Linux x86-64 and arm64, a Mac with Apple silicon), no setting
#   of Haskap's; its upstream copy pinned; its brief; and, where it is installed and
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
from tests.entries.test_mac_catalog import on_a_mac  # noqa: F401 (a fixture)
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
    assert packs.problems(e) == [] and list(m.pack.hosts) == ["claude-code", "codex", "opencode"]
    assert m.install.method == "npm-ci" and m.compute.machine is True
    assert m.platforms == ("linux-x64", "linux-arm64", "darwin-arm64") and m.risk.tier == "R1"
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
                         / ".haskap-upstream.json").read_text(encoding="utf-8"))
    assert record["commit"] == COMMIT and record["tag"] == "v0.9.85"
    assert record["repo"] == "https://github.com/heygen-com/hyperframes"
    assert record["licence"] == "Apache-2.0" and re.fullmatch(r"[0-9a-f]{64}",
                                                              record["tree_sha256"])
    text = (_entry().source_dir / "LICENSE").read_text(encoding="utf-8")
    assert "Apache License" in text and "Version 2.0, January 2004" in text


def test_an_entry_that_calls_no_model_works_on_every_connection():
    m = _entry().manifest
    assert {c: support.refusal(m, c) for c in CONNECTIONS}["claude_sub"] == ""


def test_its_downloads_are_pinned_by_hash_and_its_lockfile_by_integrity():
    e = _entry()
    m = e.manifest.install
    assert not m.data and set(m.extra) == {"linux-x64", "linux-arm64", "darwin-arm64"}
    for downloads in m.extra.values():
        assert [d.to for d in downloads] == ["browser", "node", "ffmpeg/bin"]
        for d in downloads:
            assert re.fullmatch(r"[0-9a-f]{64}", d.sha256)
    lock = json.loads((e.adapter_dir / "package-lock.json").read_text(encoding="utf-8"))
    pkgs = {k: v for k, v in lock["packages"].items() if k}
    assert pkgs["node_modules/hyperframes"]["version"] == "0.9.85"
    assert pkgs["node_modules/hyperframes"]["license"] == "Apache-2.0"
    assert all(v.get("integrity", "").startswith("sha512-") for v in pkgs.values())
    assert all(v["resolved"].startswith("https://registry.npmjs.org/") for v in pkgs.values())
    # esbuild's and sharp's native builds are optional packages, one per platform, which npm ci
    # takes for the computer it installs on (install.optional_packages); none runs a script.
    assert m.optional_packages is True
    assert set(lock["packages"][""]["dependencies"]) == {"hyperframes"}
    for platform in ("linux-x64", "linux-arm64", "darwin-arm64"):
        for name in (f"@esbuild/{platform}", f"@img/sharp-{platform}",
                     f"@img/sharp-libvips-{platform}"):
            pkg = pkgs[f"node_modules/{name}"]
            assert pkg["optional"] is True and pkg["os"] == [platform.split("-")[0]]
            assert pkg["cpu"] == [platform.split("-")[1]] and not pkg.get("hasInstallScript")
    assert pkgs["node_modules/@esbuild/linux-x64"]["version"] == "0.28.2"
    assert pkgs["node_modules/sharp"]["version"] == "0.35.5"


# Each platform's own builds: Chrome Headless Shell 156.0.8078.4 from Playwright's CDN, Node
# 24.21.0 by nodejs.org's SHASUMS256.txt, and the portable-ffmpeg-full 0.5.0 wheel for it (by
# PyPI's sha256 and size), checked against the publishers when they were pinned.
PINS = {
    "linux-x64": (
        ("linux64/chrome-headless-shell-linux64.zip",
         "c3e50596aef52c58f8fda3c6b3411c33d34c88b177b3ed1c2243359fd3b8ba20"),
        ("node-v24.21.0-linux-x64.tar.xz",
         "fd8e59d5a511510f6a298afb548f18c7d2b1be404d8b4a27d94fbe49f56cb2d6"),
        ("portable_ffmpeg_full-0.5.0-py3-none-manylinux_2_28_x86_64.whl",
         "8c5372652d49153687dd3276d8750527cf10dc5088c17122ab755db96c1c728a")),
    "linux-arm64": (
        ("linux-arm64/chrome-headless-shell-linux-arm64.zip",
         "81ab9d4d3c301dc5fdfb6c541b9e6632b16fc819a6a854460f40a76fe2b2c476"),
        ("node-v24.21.0-linux-arm64.tar.xz",
         "6ad1325edbdb5649c379b75a237147a666c95d4f9ae8d340fef2d1575d289ad2"),
        ("portable_ffmpeg_full-0.5.0-py3-none-manylinux_2_28_aarch64.whl",
         "52b3eb145eb259a9a5115860c478a8149cd889dd92e659cb4f0def673c53e7dd")),
    "darwin-arm64": (
        ("mac-arm64/chrome-headless-shell-mac-arm64.zip",
         "94e4337b70cbc5638f0935fbc46b9f242bc7416f657e3fbe924baf348404b53d"),
        ("node-v24.21.0-darwin-arm64.tar.xz",
         "6239d4cf92d864487ec8cd3615038f7b67e7f58b77b21cd2f09ea9fbd68065fe"),
        ("portable_ffmpeg_full-0.5.0-py3-none-macosx_12_0_arm64.whl",
         "c146f8c37e25f964c1333a65e27c42068e2b33b727a0ad67df8b7f523329e3b6")),
}


def test_each_platform_has_its_own_browser_node_and_ffmpeg_laid_out_the_same():
    import yaml

    extra = _entry().manifest.install.extra
    assert set(extra) == set(PINS)
    for platform, pins in PINS.items():
        browser, node, ffmpeg = extra[platform]
        names = ["/".join(browser.url.split("/")[-2:]), node.url.rsplit("/", 1)[-1],
                 ffmpeg.url.rsplit("/", 1)[-1]]
        assert list(zip(names, (browser.sha256, node.sha256, ffmpeg.sha256))) == list(pins)
        assert browser.url.startswith("https://cdn.playwright.dev/builds/cft/156.0.8078.4/")
        assert (browser.unpack, browser.strip) == ("zip", 1)
        assert node.url.startswith("https://nodejs.org/dist/v24.21.0/")
        top = names[1].removesuffix(".tar.xz")
        assert (node.unpack, node.strip, node.only) == ("tar.xz", 1, (f"{top}/bin/node",
                                                                       f"{top}/LICENSE"))
        assert ffmpeg.url.startswith("https://files.pythonhosted.org/packages/")
        assert (ffmpeg.unpack, ffmpeg.member) == ("zip", "portable_ffmpeg_full/ffmpeg.tar.xz")
        assert ffmpeg.only == ("ffmpeg", "ffprobe", "FFmpeg-GPL-3.0.txt", "SOURCE.txt")
        # Every pin added for another platform also carries the size its publisher gives.
        assert platform == "linux-x64" or all(d.size for d in (browser, node, ffmpeg))
    # The same FFmpeg wheels Haskap pins for its own use, where it pins them.
    pinned = yaml.safe_load((ROOT / "config" / "toolchains.yaml").read_text(encoding="utf-8"))["ffmpeg"]
    x64, arm64 = extra["linux-x64"][2], extra["linux-arm64"][2]
    assert (x64.url, x64.sha256, x64.size) == (pinned["url"], pinned["sha256"], pinned["size"])
    assert (arm64.url, arm64.sha256, arm64.size) == (pinned["aarch64"]["url"],
                                                     pinned["aarch64"]["sha256"],
                                                     pinned["aarch64"]["size"])
    # Its tools are at the same paths on every platform.
    assert _entry().manifest.pack.tools["chromium"] == "browser/chrome-headless-shell"


def test_its_brief_points_hyperframes_at_the_pinned_programs_and_forbids_the_network():
    from harness.entries import packs

    e = _entry()
    text = packs.brief(e, Path("/out")) if install.installed(e) else \
        (e.adapter_dir / "brief.md").read_text(encoding="utf-8")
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
    (ws / "video" / "index.html").write_text(COMPOSITION, encoding="utf-8")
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
    from harness.entries import kinds as artifacts

    assert artifacts.check_file("video", out / "video.mp4") == ""
    assert artifacts.check_file("image", out / "still.png") == ""
    assert (out / "video.mp4").stat().st_size > 2_000


# On a Mac with its sandbox ready (stood in: tests/entries/test_mac_catalog.py's on_a_mac), it
# runs there as on Linux: none of its needs is one macOS cannot give.
def test_it_runs_on_a_mac_with_its_sandbox_ready(on_a_mac):  # noqa: F811
    m = _entry().manifest
    conns = [c for c in CONNECTIONS if not support.adapter_refusal(m, c, "local")]
    assert conns and all(support.here_refusal(m, c, "local") == "" for c in conns)
