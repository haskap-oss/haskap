# tests/entries/test_hyperframes_pack.py
# Purpose: Checks the HyperFrames entry ("Make a video from HTML"): a pack giving its host
#   HyperFrames 0.9.85 (Apache-2.0) at its release tag, installed by npm ci from its lockfile
#   (every package by its integrity hash), with the pinned Chrome Headless Shell, Node and FFmpeg
#   for each platform it runs on (Linux x86-64 and arm64, a Mac with Apple silicon, Windows
#   x64), no setting of Haskap's; its upstream copy pinned; its brief; and, where it is installed
#   and this computer's sandbox can start, the real jail rendering a small composition with the
#   brief's own commands (pointed at the pinned Chrome and FFmpeg through HyperFrames's
#   documented variables and with Chrome's own sandbox off by its own switch, as for Haskap's
#   browser relay), with no network, to an MP4.
# Used by: pytest (scripts/run_tests.py collects it). A jailed render is skipped where the
#   entry is not installed (`harness entries install hyperframes`) or no sandbox can start.

from __future__ import annotations

import json
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path

import pytest

from harness.entries import broker, install, registry, support
from harness.entries import run as entry_run
from harness.entries.manifest import CONNECTIONS
from harness.runtime import winsock_unix
from tests.entries.test_run_entry import _bwrap_works
from tests.platform.macos.test_mac_catalog import on_a_mac  # noqa: F401 (a fixture)
from tests.support.sources import assert_source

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
    assert m.upstream.licence == "Apache-2.0"
    assert_source(e)
    assert packs.problems(e) == [] and list(m.pack.hosts) == ["claude-code", "codex", "opencode"]
    assert m.install.method == "npm-ci" and m.compute.machine is True
    assert m.platforms == PLATFORMS and m.risk.tier == "R1"
    # Its pinned programs are tools of each platform's own (Windows' named .exe).
    assert set(m.pack.tools) == {"hyperframes"} and set(m.pack.platform_tools) == set(PLATFORMS)
    assert all(set(t) == {"node", "chromium", "ffmpeg", "ffprobe"}
               for t in m.pack.platform_tools.values())
    assert (m.shelf, m.group) == ("content", "video")
    assert [(o.kind, o.glob) for o in m.entry_points[0].outputs] == [
        ("video", "*.mp4"), ("image", "still.png")]
    # Its skills reach the public web (HeyGen's media, captures, its registry), HeyGen on the
    # person's key and Figma through its MCP server; its own reports and downloads are off.
    assert not m.network.hosts and m.network.web == "public"
    assert m.accounts == ("heygen", "figma", "heygen-mcp") == tuple(m.account_use)
    assert m.pack.remote_mcp["figma"].url == "https://mcp.figma.com/mcp"
    assert m.pack.env == {"HYPERFRAMES_NO_TELEMETRY": "1", "HYPERFRAMES_NO_UPDATE_CHECK": "1",
                          "HYPERFRAMES_NO_AUTO_INSTALL": "1",
                          "HYPERFRAMES_NO_OPTIONAL_INSTALL": "1",
                          "HYPERFRAMES_CHROME_SANDBOX": "0"}


# HeyGen's hosted HyperFrames, at the address upstream's own server.json names, is its host's only
# once the person signed in to it, and by that sign-in's token alone.
def test_heygens_hosted_server_comes_with_the_persons_sign_in(monkeypatch, tmp_path):
    from harness.entries import accounts, packs

    e = _entry()
    said = json.loads((e.source_dir / "server.json").read_text(encoding="utf-8"))["remotes"]
    hosted = e.manifest.pack.remote_mcp["hyperframes-hosted"]
    account = accounts.ACCOUNTS["heygen-mcp"]
    assert [r["url"] for r in said] == [hosted.url] == [account.oauth.resource]
    assert account.billed and not account.oauth.client_id_env
    store = tmp_path / "accounts.json"
    monkeypatch.setattr(accounts, "store_path", lambda: store)
    monkeypatch.setattr(accounts.mcp_oauth, "fresh", lambda _id: False)
    assert packs.remote_mcp_servers(e) == {}
    store.write_text(json.dumps({"accounts": {"heygen-mcp": {"HEYGEN_MCP_TOKEN": "stand-in"}}}),
                     encoding="utf-8")
    assert packs.remote_mcp_servers(e) == {"hyperframes-hosted": {
        "url": hosted.url, "host": "mcp.heygen.com", "header": "Authorization",
        "scheme": "Bearer", "token_env": "HEYGEN_MCP_TOKEN"}}


# The platforms it runs on.
PLATFORMS = ("linux-x64", "linux-arm64", "darwin-arm64", "windows-x64")


# Its Chrome runs without Chrome's own sandbox, by HyperFrames's own switch, as Haskap's browser
# relay runs its Chrome (--no-sandbox): that sandbox cannot be made in Haskap's jail (in
# Windows' AppContainer Chrome ends at once with 0xC000001D), which confines Chrome instead.
# Upstream keeps the sandbox on Windows and a Mac unless HYPERFRAMES_CHROME_SANDBOX is "0",
# and adds Chrome's --no-sandbox when it is off.
def test_its_chrome_runs_without_its_own_sandbox_by_hyperframes_own_switch():
    from harness.runtime import browser_relay

    assert _entry().manifest.pack.env["HYPERFRAMES_CHROME_SANDBOX"] == "0"
    assert "--no-sandbox" in browser_relay.CHROME_FLAGS
    source = _entry().source_dir / "packages" / "core" / "src" / "chromeSandbox.ts"
    if not source.is_file():
        pytest.skip("HyperFrames's pinned source is not fetched here")
    text = source.read_text(encoding="utf-8")
    assert 'const override = host.env.HYPERFRAMES_CHROME_SANDBOX;' in text
    assert 'if (override === "0" || override === "1") return override === "1";' in text
    assert 'NO_SANDBOX_ARGS = ["--no-sandbox", "--disable-setuid-sandbox", "--no-zygote"]' in text
    assert "return sandbox ? [] : NO_SANDBOX_ARGS;" in text


# Every SKILL.md of its pinned source is offered, but its own test fixture.
def test_it_offers_every_skill_it_has():
    e = _entry()
    found = {p.parent.relative_to(e.source_dir).as_posix()
             for p in e.source_dir.rglob("SKILL.md") if ".agents" not in p.parts}
    offered = {s.path for s in e.manifest.pack.skills}
    assert found - offered == {"scripts/fixtures/registry-pinned-command"}
    assert offered <= found and len(offered) == 22
    assert len({s.name for s in e.manifest.pack.skills}) == 22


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
    assert not m.data and set(m.extra) == set(PLATFORMS)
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
    for platform in PLATFORMS:
        # (npm names Windows win32; sharp's Windows build carries its libvips itself.)
        npm = platform.replace("windows", "win32")
        for name in (f"@esbuild/{npm}", f"@img/sharp-{npm}",
                     *((f"@img/sharp-libvips-{npm}",) if npm == platform else ())):
            pkg = pkgs[f"node_modules/{name}"]
            assert pkg["optional"] is True and pkg["os"] == [npm.split("-")[0]]
            assert pkg["cpu"] == [npm.split("-")[1]] and not pkg.get("hasInstallScript")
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
    "windows-x64": (
        ("win64/chrome-headless-shell-win64.zip",
         "5af4c82cf4b351ec4bad4c71dcf938af14fccea8a0eb0d5c2a7b49ccc922698c"),
        ("node-v24.21.0-win-x64.zip",
         "158f7685b44de51f6c0df1d153526cbcd3e1bc739a8dfc607721cef75de9e541"),
        ("portable_ffmpeg_full-0.5.0-py3-none-win_amd64.whl",
         "cfeb70fbde4582cef12b930ba5fa6cba10657c3bf23a1b36f0baeee089fc0c64")),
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
        # (Windows' Node is a zip with node.exe at its top; its programs are .exe files.)
        exe = ".exe" if platform.startswith("windows") else ""
        top = names[1].removesuffix(".zip" if exe else ".tar.xz")
        assert (node.unpack, node.strip, node.only) == (
            "zip" if exe else "tar.xz", 1,
            (f"{top}/node.exe" if exe else f"{top}/bin/node", f"{top}/LICENSE"))
        assert ffmpeg.url.startswith("https://files.pythonhosted.org/packages/")
        assert (ffmpeg.unpack, ffmpeg.member) == ("zip", "portable_ffmpeg_full/ffmpeg.tar.xz")
        assert ffmpeg.only == (f"ffmpeg{exe}", f"ffprobe{exe}", "FFmpeg-GPL-3.0.txt",
                               "SOURCE.txt")
        # Its tools are at the same paths on every platform.
        tools = _entry().manifest.pack.platform_tools[platform]
        assert tools == {"node": f"node/node{exe}" if exe else "node/bin/node",
                         "chromium": f"browser/chrome-headless-shell{exe}",
                         "ffmpeg": f"ffmpeg/bin/ffmpeg{exe}", "ffprobe": f"ffmpeg/bin/ffprobe{exe}"}
        # Every pin added for another platform also carries the size its publisher gives.
        assert platform == "linux-x64" or all(d.size for d in (browser, node, ffmpeg))
    # The same FFmpeg wheels Haskap pins for its own use, where it pins them.
    pinned = yaml.safe_load((ROOT / "config" / "toolchains.yaml").read_text(encoding="utf-8"))["ffmpeg"]
    x64, arm64 = extra["linux-x64"][2], extra["linux-arm64"][2]
    assert (x64.url, x64.sha256, x64.size) == (pinned["url"], pinned["sha256"], pinned["size"])
    assert (arm64.url, arm64.sha256, arm64.size) == (pinned["aarch64"]["url"],
                                                     pinned["aarch64"]["sha256"],
                                                     pinned["aarch64"]["size"])


def test_its_brief_points_hyperframes_at_the_pinned_programs_and_its_accounts():
    from harness.entries import packs

    e = _entry()
    out = Path("/out")   # (on Windows \out)
    text = packs.brief(e, out) if install.installed(e) else \
        (e.adapter_dir / "brief.md").read_text(encoding="utf-8")
    for name in ("HYPERFRAMES_BROWSER_PATH", "HYPERFRAMES_FFMPEG_PATH",
                 "HYPERFRAMES_FFPROBE_PATH"):
        assert name in text
    assert "HEYGEN_API_KEY" in text and "npm or npx" in text and "auth login" in text
    assert "hyperframes lint" in text and "hyperframes snapshot" in text
    if install.installed(e):
        assert f"{out.as_posix()}/video.mp4" in text and f"{out.as_posix()}/still.png" in text
        assert f"{e.source_dir.as_posix()}/skills/hyperframes/SKILL.md" in text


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
    # Its pinned programs, this platform's builds of them (on Windows run from BusyBox's sh, a
    # copy the jail may read).
    tool = {k: (inst / v).as_posix()
            for k, v in e.manifest.pack.platform_tools[install.platform_key()].items()}
    shell = ["/bin/sh"]
    if sys.platform == "win32":
        from harness.runtime import toolchains

        busybox = toolchains.busybox()
        if busybox is None:
            pytest.skip("BusyBox, the shell of commands on Windows, is not installed")
        shell = [str(shutil.copy2(busybox, scratch / busybox.name)), "sh"]
    env = {"HOME": str(scratch / "home"), "TMPDIR": str(scratch), "LANG": "C.UTF-8",
           "PATH": os.pathsep.join([str(Path(tool["node"]).parent), "/usr/bin", "/bin"]),
           **e.manifest.pack.env,
           "HYPERFRAMES_BROWSER_PATH": tool["chromium"],
           "HYPERFRAMES_FFMPEG_PATH": tool["ffmpeg"],
           "HYPERFRAMES_FFPROBE_PATH": tool["ffprobe"]}
    hyperframes = f"{inst.as_posix()}/node_modules/hyperframes/bin/hyperframes.mjs"
    script = (f"set -e\nnode {hyperframes} lint\n"
              f"node {hyperframes} render --quality draft -o {out.as_posix()}/video.mp4\n"
              f"{tool['ffmpeg']} -loglevel error -y -ss 1 -i {out.as_posix()}/video.mp4 "
              f"-frames:v 1 {out.as_posix()}/still.png\n")
    ptmp = Path(tempfile.mkdtemp(prefix="hxh-", dir="/tmp"))
    # No gate: the jail's one way out is a socket nothing answers, so it reaches nothing.
    dead = winsock_unix.unix_bind(str(ptmp / "relay.sock"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()

    class _NoGrant:
        def extend(self, *_a, **_k) -> None:
            pass

    try:
        request = {"op": "launch", "entry": e.id,
                   "plan": {"argv": [*shell, "-c", script], "env": env, "chdir": str(ws / "video"),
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


# On a Mac with its sandbox ready (stood in: tests/platform/macos/test_mac_catalog.py's on_a_mac), its
# one need macOS cannot hold natively is the public web its skills read, which runs in the Mac's
# Linux VM (harness.machines.local_vm), as for every entry that reads it: until that VM is set
# up, it says so.
def test_on_a_mac_its_public_web_runs_in_the_linux_vm(on_a_mac):  # noqa: F811
    m = _entry().manifest
    conns = [c for c in CONNECTIONS if not support.adapter_refusal(m, c, "local")]
    whys = [support.here_refusal(m, c, "local") for c in conns]
    assert conns and all("public web pages itself through Haskap's checks, which on a Mac runs"
                         in w for w in whys), whys
