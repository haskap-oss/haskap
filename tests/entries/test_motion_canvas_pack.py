# tests/entries/test_motion_canvas_pack.py
# Purpose: Checks the Motion Canvas entry ("Animate a video in code"): a pack giving its host
#   Motion Canvas 3.17.2 (MIT) at its release tag, installed by npm ci from its lockfile
#   (every package open source, by its integrity hash), with the pinned Chrome and Node, and
#   no setting of Haskap's; and, where it is installed with Codex, the real jail against a
#   stand-in model following the brief to the letter: Codex writes a project with the
#   brief's own Vite config, render settings and render script, Motion Canvas's editor renders
#   it in the pinned Chrome over the jail's loopback, and its FFmpeg exporter writes an MP4,
#   offline.
# Used by: pytest (scripts/run_tests.py collects it). Live: scripts/live_entry.py
#   motion-canvas claude-code/<model> animate.

from __future__ import annotations

import base64
import json
import re
import shutil
import sys
import tempfile
from pathlib import Path

import pytest

from harness.entries import broker, install, packs, registry
from tests.entries.test_pr_agent_adapter import OPEN
from tests.support.sources import assert_source


def _entry() -> registry.Entry:
    e = registry.get("motion-canvas")
    assert e is not None, "motion-canvas is not listed in adapters/index.yaml"
    return e


def test_it_is_a_sound_pack_of_the_pinned_release():
    e = _entry()
    m = e.manifest
    assert m.upstream.commit == "e735a995aa738ca682feb4204a39ee7db7b5d279"
    assert m.upstream.tag == "v3.17.2"
    assert m.upstream.licence == "MIT"
    assert_source(e)
    assert packs.problems(e) == [] and list(m.pack.hosts) == ["claude-code", "codex", "opencode"]
    assert m.install.method == "npm-ci" and m.compute.machine is True
    assert set(m.pack.tools) == {"vite", "tsc"}
    # Its Node, Chrome and FFmpeg are its platform's builds (@ffmpeg-installer, one package per
    # platform; Windows' named as Windows runs them).
    exe = {"windows-x64": ".exe"}
    assert {p: dict(t) for p, t in m.pack.platform_tools.items()} == {
        p: {"ffmpeg": f"node_modules/@ffmpeg-installer/{p.replace('windows', 'win32')}/ffmpeg"
                      + exe.get(p, ""),
            "node": "node/node.exe" if p in exe else "node/bin/node",
            "chromium": "browser/chrome-headless-shell" + exe.get(p, "")}
        for p in ("linux-x64", "linux-arm64", "darwin-x64", "darwin-arm64", "windows-x64")}
    assert set(m.platforms) == set(m.pack.platform_tools) and m.install.optional_packages
    assert m.pack.env == {}
    # (Vite's esbuild lists every folder above the project, on Windows too: WinJail.lists_above.)
    assert m.sandbox.windows_lists_above
    assert (m.shelf, m.group) == ("content", "video")
    assert [(o.kind, o.glob) for o in m.entry_points[0].outputs] == [
        ("video", "*.mp4"), ("image", "still.png")]


def test_its_brief_says_how_to_render_offline():
    text = packs.brief(_entry(), Path("/out")) if install.installed(_entry()) else \
        (_entry().adapter_dir / "brief.md").read_text(encoding="utf-8")
    assert "API key" in text and "Google Fonts" in text and "npm or npx" in text
    assert "?render" in text and "@motion-canvas/ffmpeg" in text
    if install.installed(_entry()):
        out = Path("/out").as_posix()
        assert f"motionCanvas({{output: '{Path('/out').as_posix()}'}})" in text
        assert f"{out}/project.mp4" in text and f"{out}/still.png" in text
        assert f"{install.installed(_entry()).resolve().as_posix()}/node_modules" in text
        # Its render script names the pinned Chrome and Vite by their paths, written with /.
        posix = install.installed(_entry()).resolve().as_posix()
        exe = ".exe" if sys.platform == "win32" else ""
        assert f"'{posix}/browser/chrome-headless-shell{exe}'" in text
        assert f"'{posix}/node_modules/vite/bin/vite.js'" in text


def test_its_lockfile_pins_only_open_source_packages():
    lock = json.loads((_entry().adapter_dir / "package-lock.json").read_text(encoding="utf-8"))
    pkgs = {k: v for k, v in lock["packages"].items() if k}
    for name in ("core", "2d", "ui", "vite-plugin", "ffmpeg"):
        assert pkgs[f"node_modules/@motion-canvas/{name}"]["version"] == "3.17.2"
    assert pkgs["node_modules/vite"]["version"] == "4.5.14"
    assert all(v.get("integrity", "").startswith("sha512-") for v in pkgs.values())
    # Every package installed (other platforms' optional builds never are). async 0.2.10
    # (fluent-ffmpeg's) names its MIT licence in the old "licenses" list, which the lock does
    # not carry.
    unnamed = [k for k, v in pkgs.items()
               if not v.get("optional") and not OPEN.search(v.get("license", ""))]
    assert unnamed == ["node_modules/async"]
    assert pkgs["node_modules/async"]["version"] == "0.2.10"
    # The native builds are optional packages npm ci takes for the computer it installs on
    # (install.optional_packages), Linux x86-64's and Windows x64's among them. (Linux's FFmpeg
    # packages have an install script, which npm ci never runs here: their program is
    # executable as packed. Windows' have none.)
    for name in ("@esbuild/{}", "@ffmpeg-installer/{}", "@ffprobe-installer/{}"):
        for plat in ("linux-x64", "linux-arm64", "win32-x64"):
            assert pkgs[f"node_modules/{name.format(plat)}"]["optional"] is True
        assert not pkgs[f"node_modules/{name.format('win32-x64')}"].get("hasInstallScript")
    assert not any("-x64" in d for d in lock["packages"][""]["dependencies"])


# Returns: The brief's fenced blocks of ``lang``, in order.
def _blocks(text: str, lang: str) -> list[str]:
    return [re.sub(r"(?m)^   ", "", b) for b in
            re.findall(rf"```{lang}\n(.*?)\n\s*```", text, re.DOTALL)]


def _ready() -> bool:
    from harness.runtime import toolchains
    from tests.entries.test_run_entry import _bwrap_works

    return (install.installed(registry.get("motion-canvas")) is not None
            and toolchains.codex() is not None and _bwrap_works())


SCENE = """import {Circle, Latex, Txt, makeScene2D} from '@motion-canvas/2d';
import {createRef} from '@motion-canvas/core';
export default makeScene2D(function* (view) {
  const dot = createRef<Circle>();
  view.add(<Circle ref={dot} size={240} fill={'#4b3b8f'} />);
  view.add(<Txt y={-260} fill={'white'} fontSize={72}>Haskap</Txt>);
  view.add(<Latex y={260} tex="{\\color{white} -46^{\\circ}C}" height={90} />);
  yield* dot().scale(1.6, 1).to(1, 1);
});
"""


@pytest.mark.skipif(not _ready(), reason="Motion Canvas, Codex or the sandbox is missing")
def test_codex_renders_a_video_in_the_jail_as_the_brief_says(tmp_path):
    from harness.entries import kinds as artifacts
    from harness.entries import run as entry_run
    from harness.runtime import proxy
    from tests.entries.test_codex_pack_mcp import Checker
    from tests.support.standin_responses import Responses, call, text, waiting

    ws = tmp_path / "ws"
    ws.mkdir()
    out = tmp_path / "out"
    brief = packs.brief(_entry(), out)
    config, = _blocks(brief, "ts")
    meta, = _blocks(brief, "json")
    script, = _blocks(brief, "js")
    meta = meta.replace('"x": 1920, "y": 1080', '"x": 640, "y": 360')
    files = {"motion/vite.config.ts": config, "motion/src/project.meta": meta,
             "motion/render.mjs": script, "motion/src/scenes/berry.tsx": SCENE,
             "motion/src/project.ts": ("import {makeProject} from '@motion-canvas/core';\n"
                                       "import berry from './scenes/berry?scene';\n"
                                       "export default makeProject({scenes: [berry]});\n")}
    modules = install.installed(_entry()) / "node_modules"
    if sys.platform == "win32":
        # Codex's shell is PowerShell on Windows, each file written from base64 (its text as it
        # is). The link is a junction made here: Windows' sandbox lets no program in it make
        # one (a link it made could lead anywhere).
        import _winapi

        (ws / "motion").mkdir()
        _winapi.CreateJunction(str(modules), str(ws / "motion" / "node_modules"))
        write = "".join(
            f"[IO.File]::WriteAllBytes(\"$PWD\\{p}\", [Convert]::FromBase64String("
            f"'{base64.b64encode((body + chr(10)).encode()).decode()}')); "
            for p, body in files.items())
        cmd = ("$ErrorActionPreference = 'Stop'; "
               "New-Item -ItemType Directory -Force motion\\src\\scenes | Out-Null; "
               f"{write}Set-Location motion; node render.mjs; "
               "if ($LASTEXITCODE) { exit $LASTEXITCODE }; "
               f"ffmpeg -loglevel error -y -ss 1 -i '{out}\\project.mp4' -frames:v 1 "
               f"'{out}\\still.png'; if ($LASTEXITCODE) {{ exit $LASTEXITCODE }}; 'ok'")
    else:
        write = "".join(f"cat > {p} <<'HASKAP_EOF'\n{body}\nHASKAP_EOF\n" for p, body in
                        files.items())
        cmd = (f"set -e\nmkdir -p motion/src/scenes\nln -s {modules} motion/node_modules\n"
               f"{write}cd motion && node render.mjs && ffmpeg -loglevel error -y -ss 1 -i "
               f"{out}/project.mp4 -frames:v 1 {out}/still.png && echo ok")
    steps = [call("exec_command", {"cmd": cmd}), text("Done: a two-second berry title.")]
    # (Its render can outlast the first answer Codex gives a command, on a slow computer.)
    stand = Responses(waiting(steps))
    task = tmp_path / "task.md"
    task.write_text("Animate a two-second title about the haskap berry.\n", encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxe-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    Checker.asked = []
    try:
        outcome = entry_run.run_entry(
            "motion-canvas", "animate", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=stand.port, provider="openai", workspace=ws, outputs_dir=out,
            scratch=tmp_path / "scratch", inputs={"task": task}, connection="api_key",
            model="openai/gpt-5.4", checker=Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        stand.close()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert outcome.status == "completed", outcome.detail[-4000:]
    assert artifacts.check_file("video", out / "project.mp4") == ""
    assert artifacts.check_file("image", out / "still.png") == ""
    assert (out / "project.mp4").stat().st_size > 10_000
    assert any("node render.mjs" in c for c in Checker.asked)
    assert_source(_entry())
