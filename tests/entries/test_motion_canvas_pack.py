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

import json
import re
import shutil
import tempfile
from pathlib import Path

import pytest

from harness.entries import broker, install, packs, registry
from tests.entries.test_pr_agent_adapter import OPEN


def _entry() -> registry.Entry:
    e = registry.get("motion-canvas")
    assert e is not None, "motion-canvas is not listed in adapters/index.yaml"
    return e


def test_it_is_a_sound_pack_of_the_pinned_release():
    e = _entry()
    m = e.manifest
    assert m.upstream.commit == "e735a995aa738ca682feb4204a39ee7db7b5d279"
    assert m.upstream.tag == "v3.17.2"
    assert m.upstream.licence == "MIT" and e.source_refusal() == ""
    assert packs.problems(e) == [] and list(m.pack.hosts) == ["claude-code", "codex", "opencode"]
    assert m.install.method == "npm-ci" and m.compute.machine is True
    assert set(m.pack.tools) == {"node", "vite", "tsc", "chromium"}
    # Its FFmpeg is its platform's build (@ffmpeg-installer, one package per platform).
    assert {p: dict(t) for p, t in m.pack.platform_tools.items()} == {
        p: {"ffmpeg": f"node_modules/@ffmpeg-installer/{p}/ffmpeg"}
        for p in ("linux-x64", "darwin-x64", "darwin-arm64")}
    assert m.pack.env == {}
    assert (m.shelf, m.group) == ("content", "video")
    assert [(o.kind, o.glob) for o in m.entry_points[0].outputs] == [
        ("video", "*.mp4"), ("image", "still.png")]


def test_its_brief_says_how_to_render_offline():
    text = packs.brief(_entry(), Path("/out")) if install.installed(_entry()) else \
        (_entry().adapter_dir / "brief.md").read_text(encoding="utf-8")
    assert "API key" in text and "Google Fonts" in text and "npm or npx" in text
    assert "?render" in text and "@motion-canvas/ffmpeg" in text
    if install.installed(_entry()):
        assert "motionCanvas({output: '/out'})" in text
        assert "/out/project.mp4" in text and "/out/still.png" in text
        assert f"{install.installed(_entry())}/node_modules" in text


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
    # The native builds npm would leave out as optional are named, so they are installed.
    assert not pkgs["node_modules/@esbuild/linux-x64"].get("optional")
    assert not pkgs["node_modules/@ffmpeg-installer/linux-x64"].get("optional")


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


@pytest.mark.skipif(not _ready(), reason="Motion Canvas, Codex or bubblewrap is missing")
def test_codex_renders_a_video_in_the_jail_as_the_brief_says(tmp_path):
    from harness.entries import kinds as artifacts
    from harness.entries import run as entry_run
    from harness.runtime import proxy
    from tests.entries.test_codex_pack_mcp import Checker
    from tests.support.standin_responses import Responses, call, text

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
    write = "".join(f"cat > {p} <<'HASKAP_EOF'\n{body}\nHASKAP_EOF\n" for p, body in
                    files.items())
    modules = install.installed(_entry()) / "node_modules"
    cmd = (f"set -e\nmkdir -p motion/src/scenes\nln -s {modules} motion/node_modules\n{write}"
           f"cd motion && node render.mjs && ffmpeg -loglevel error -y -ss 1 -i "
           f"{out}/project.mp4 -frames:v 1 {out}/still.png && echo ok")
    steps = [call("exec_command", {"cmd": cmd}), text("Done: a two-second berry title.")]
    stand = Responses(lambda body, n: steps[min(n, len(steps) - 1)])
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
    assert _entry().source_refusal() == ""
