# tests/entries/test_strudel_pack.py
# Purpose: Checks the Strudel entry ("Make music with code"): a pack giving its host Strudel
#   (AGPL-3.0-or-later) at its 1.3.0 npm packages, installed by npm ci from its lockfile (every
#   package open source, by its integrity hash), with the pinned Chrome and Node, its source
#   from Codeberg as its working copy with Haskap's renderer beside the installed packages,
#   Strudel's sample and soundfont hosts as its only hosts, and no setting of Haskap's; the
#   renderer's choices (its options, its import map); and, where it is installed with Codex, the
#   real jail against a stand-in model: Codex writes a pattern and the renderer renders it to a
#   WAV file through Strudel's own renderPatternAudio in the pinned Chrome, every command
#   checked.
# Used by: pytest (scripts/run_tests.py collects it). Live: scripts/live_entry.py strudel
#   claude-code/<model> compose.

from __future__ import annotations

import json
import os
import shutil
import struct
import subprocess
import tempfile
from pathlib import Path

import pytest

from harness.entries import broker, install, packs, registry
from tests.entries.test_pr_agent_adapter import OPEN
from tests.support.sources import assert_source


def _entry() -> registry.Entry:
    e = registry.get("strudel")
    assert e is not None, "strudel is not listed in adapters/index.yaml"
    return e


def test_it_is_a_sound_pack_of_the_pinned_packages():
    e = _entry()
    m = e.manifest
    assert m.upstream.repo == "https://codeberg.org/uzu/strudel.git"
    assert m.upstream.commit == "f610965f4332837febe45743105da170e8b331ed"
    assert m.upstream.licence == "AGPL-3.0-or-later"
    assert_source(e)
    assert (e.source_dir / "LICENSE").read_text(encoding="utf-8").lstrip().startswith(
        "GNU AFFERO GENERAL PUBLIC LICENSE")
    assert packs.problems(e) == [] and list(m.pack.hosts) == ["claude-code", "codex", "opencode"]
    assert m.install.method == "npm-ci" and m.compute.machine is True
    assert not m.pack.tools and m.pack.env == {}
    # Its pinned Node and Chrome Headless Shell are each platform's own (Windows' .exe files).
    assert set(m.pack.platform_tools) == set(m.platforms) and all(
        set(t) == {"node", "chromium"} for t in m.pack.platform_tools.values())
    assert m.pack.workdir.links == {"node_modules": "node_modules"}
    assert m.pack.workdir.files == {"haskap-render.mjs": "render.mjs"}
    assert set(m.network.hosts) == {"raw.githubusercontent.com", "felixroos.github.io",
                                    "shabda.ndre.gr"}
    assert m.network.web == "public"   # (the samples a pattern names at any other address)
    point = m.entry_points[0]
    assert {(o.kind, o.glob, o.required) for o in point.outputs} >= {("audio", "*.wav", True)}
    out, work = Path("/out"), Path("/w/strudel")   # (on Windows \out and \w\strudel)
    text = packs.brief(e, out, work)
    assert f"node {work.as_posix()}/haskap-render.mjs pattern.js --out {out.as_posix()}/music.wav" in text
    # (Its places in forward slashes, as the brief writes them on every system.)
    assert f"{work.as_posix()}/website/src/pages" in text and "API key" in text


def test_its_lockfile_pins_only_open_source_packages():
    lock = json.loads((_entry().adapter_dir / "package-lock.json").read_text(encoding="utf-8"))
    pkgs = {k: v for k, v in lock["packages"].items() if k}
    for name, version in (("@strudel/web", "1.3.0"), ("@strudel/repl", "1.3.0"),
                          ("@strudel/core", "1.2.6"), ("@strudel/webaudio", "1.3.0"),
                          ("playwright-core", "1.63.0")):
        assert pkgs[f"node_modules/{name}"]["version"] == version
    # One Strudel core, so every module shares its patterns.
    assert [k for k in pkgs if k.endswith("node_modules/@strudel/core")] == [
        "node_modules/@strudel/core"]
    assert all(v.get("integrity", "").startswith("sha512-") for v in pkgs.values())
    # Strudel's own packages and Hydra are AGPL (the OPEN pattern's GPL needs a word boundary);
    # minimatch and its matcher are BlueOak-1.0.0: each open.
    unnamed = {k: v.get("license") for k, v in pkgs.items()
               if not OPEN.search(v.get("license") or "")}
    assert unnamed and all(lic in ("AGPL-3.0-or-later", "AGPL", "BlueOak-1.0.0")
                           for lic in unnamed.values()), unnamed


def _node() -> Path | None:
    root = install.installed(_entry())
    return root / _entry().manifest.pack.platform_tools[install.platform_key()]["node"] \
        if root is not None else None


def _run_render(tmp: Path, *argv: str) -> subprocess.CompletedProcess:
    # The renderer as its working copy holds it: beside the installation's node_modules.
    work = tmp / "strudel"
    work.mkdir(exist_ok=True)
    shutil.copyfile(_entry().adapter_dir / "render.mjs", work / "haskap-render.mjs")
    link = work / "node_modules"
    if not link.exists():
        if os.name == "nt":
            # (Windows makes a folder link without Developer Mode only as a junction.)
            import _winapi

            _winapi.CreateJunction(str(install.installed(_entry()) / "node_modules"), str(link))
        else:
            link.symlink_to(install.installed(_entry()) / "node_modules")
    return subprocess.run([str(_node()), str(work / "haskap-render.mjs"), *argv], cwd=tmp,
                          capture_output=True, text=True, timeout=120, check=False)


@pytest.mark.skipif(_node() is None, reason="Strudel is not installed here")
def test_the_renderer_refuses_unclear_requests(tmp_path):
    (tmp_path / "p.js").write_text('note("c3").s("sine")\n', encoding="utf-8")
    for argv, why in ((("p.js",), "give one pattern file and --out"),
                      (("p.js", "--out", "x.mp3"), "--out names a .wav file"),
                      (("p.js", "--out", "x.wav", "--begin", "4", "--end", "2"),
                       "the end cycle must come after"),
                      (("p.js", "--out", "x.wav", "--loud"), "unknown option --loud")):
        got = _run_render(tmp_path, *argv)
        assert got.returncode == 2 and why in got.stderr, (argv, got.stderr)


def test_its_import_map_shares_one_strudel_build():
    text = (_entry().adapter_dir / "render.mjs").read_text(encoding="utf-8")
    for name in ("@strudel/web", "@strudel/core", "@strudel/webaudio", "@strudel/transpiler",
                 "superdough"):
        assert f'"{name}": WEB' in text or f"{name}: WEB" in text
    # The REPL's own default sounds, and its export function, unchanged.
    assert '"@strudel/repl/prebake.mjs"' in text and "renderPatternAudio" in text


# The renderer serves a pattern's own samples from the working copy (samples('./my-samples')),
# only when the path stays inside it, so the person's own sounds can be used.
def test_the_renderer_serves_the_working_copys_own_samples():
    text = (_entry().adapter_dir / "render.mjs").read_text(encoding="utf-8")
    assert "--workdir" in text and 'resolve(workRoot, "." + path)' in text
    # It never serves a path that leaves the working copy, nor one outside the packages.
    assert "local.startsWith(workRoot)" in text and "mod.startsWith(modulesRoot)" in text
    # The brief tells the host the person's own samples work.
    brief = (_entry().adapter_dir / "brief.md").read_text(encoding="utf-8")
    assert "samples('./my-samples')" in brief


@pytest.mark.skipif(_node() is None, reason="Strudel is not installed here")
def test_the_renderer_accepts_a_workdir_for_samples(tmp_path):
    # --workdir is a known option (a missing pattern then fails for another reason, not for it).
    got = _run_render(tmp_path, "nope.js", "--out", "x.wav", "--workdir", str(tmp_path))
    assert "unknown option" not in got.stderr, got.stderr


# Returns: Whether Codex, the host its real run is driven by, runs on this computer (not on
#   Windows yet: its manifest names no Windows build).
def _codex_runs_here() -> bool:
    from harness.entries import support

    return support.refusal(registry.get("codex").manifest, "api_key") == ""


def _ready() -> bool:
    from harness.runtime import toolchains
    from tests.entries.test_run_entry import _bwrap_works

    return (install.installed(registry.get("strudel")) is not None
            and toolchains.codex() is not None and _codex_runs_here() and _bwrap_works())


# Strudel's own synths only: nothing to fetch for the sound itself.
PATTERN = ("setcpm(120/4)\\n"
           "stack(note(\\\"c3 eb3 g3 bb3\\\").s('sawtooth').lpf(900).room(0.2),"
           " note(\\\"<c2 g1>\\\").s('square').gain(0.5))\\n")


@pytest.mark.skipif(not _ready(), reason="Strudel, Codex (here) or the sandbox is missing")
def test_codex_renders_a_pattern_in_the_jail(tmp_path):
    from harness.entries import kinds as artifacts
    from harness.entries import run as entry_run
    from harness.runtime import proxy
    from tests.entries.test_codex_pack_mcp import Checker
    from tests.support.standin_responses import Responses, call, text

    ws = tmp_path / "ws"
    ws.mkdir()
    out = tmp_path / "out"
    scratch = tmp_path / "scratch"
    cmd = (f'printf "{PATTERN}" > pattern.js && node {scratch}/strudel/haskap-render.mjs '
           f"pattern.js --out {out}/music.wav --cycles 2")
    steps = [call("exec_command", {"cmd": cmd, "yield_time_ms": 300000}),
             text("Done: two cycles of a minor-seventh riff.")]
    stand = Responses(lambda body, n: steps[min(n, len(steps) - 1)])
    task = tmp_path / "task.md"
    task.write_text("Make a short riff.\n", encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxe-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    Checker.asked = []
    try:
        outcome = entry_run.run_entry(
            "strudel", "compose", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=stand.port, provider="openai", workspace=ws, outputs_dir=out,
            scratch=scratch, inputs={"task": task}, connection="api_key",
            model="openai/gpt-5.4", checker=Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        stand.close()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert outcome.status == "completed", outcome
    wav = out / "music.wav"
    assert artifacts.check_file("audio", wav) == ""
    head = wav.read_bytes()[:44]
    channels, rate = struct.unpack("<HI", head[22:28])
    frames = struct.unpack("<I", head[40:44])[0] // (2 * channels)
    # Two cycles at 30 cycles a minute: four seconds, in stereo at 48 kHz.
    assert (channels, rate, frames) == (2, 48000, 4 * 48000)
    samples = struct.unpack(f"<{min(frames, 48000) * 2}h", wav.read_bytes()[44:44 + 4 * 48000])
    assert max(abs(s) for s in samples) > 1000, "the render is silent"
    assert (ws / "pattern.js").is_file()
    assert any("haskap-render.mjs" in c for c in Checker.asked)
    assert_source(_entry())


# Returns: A request handler that is Shabda and one more sample host: a map naming one sound, and
#   that sound (a second of a loud square wave); ``asked`` keeps the (host, path) it was asked for.
def _samples(asked: list) -> type:
    from http.server import BaseHTTPRequestHandler

    frames = struct.pack("<44100h", *([20000] * 50 + [-20000] * 50) * 441)
    wav = (b"RIFF" + struct.pack("<I", 36 + len(frames)) + b"WAVEfmt "
           + struct.pack("<IHHIIHH", 16, 1, 1, 44100, 88200, 2, 16) + b"data"
           + struct.pack("<I", len(frames)) + frames)

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            host = self.headers.get("Host", "")
            asked.append((host, self.path))
            body = wav if self.path.endswith(".wav") else json.dumps(
                {"_base": f"http://{host}/", "blip": ["sounds/blip.wav"]}).encode()
            self.send_response(200)
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    return Handler


# A pattern's samples at an address of its own are fetched through the run's one way out and
# heard in the render.
@pytest.mark.skipif(not _ready(), reason="Strudel, Codex (here) or the sandbox is missing")
def test_a_pattern_plays_samples_from_another_address(tmp_path, monkeypatch):
    from tests.support import https_stand_in, pack_run

    asked: list = []
    out = tmp_path / "out"
    # (http_proxy names the stand-in's host to the way out: the run's DNS knows only real ones.)
    with https_stand_in.serving(monkeypatch, tmp_path / "web", ("sounds.example",),
                                _samples(asked), tls=False):
        said, _ws, outcome, _checker = pack_run.commands(
            tmp_path, monkeypatch, "strudel", "compose",
            [(f"http_proxy=$HTTPS_PROXY node {tmp_path}/scratch/strudel/haskap-render.mjs pattern.js "
             f"--out {out}/music.wav --cycles 1")],
            files={"pattern.js": "await samples('http://sounds.example/strudel.json')\n"
                                 'setcpm(60)\ns("blip*2")\n'})
    assert outcome.status == "completed", (outcome, said)
    assert ("sounds.example", "/strudel.json") in asked, (asked, said)
    assert ("sounds.example", "/sounds/blip.wav") in asked, (asked, said)
    data = (out / "music.wav").read_bytes()[44:]
    assert max(abs(s) for s in struct.unpack(f"<{len(data) // 2}h", data)) > 1000, "silent"
