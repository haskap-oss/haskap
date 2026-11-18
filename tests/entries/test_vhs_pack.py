# tests/entries/test_vhs_pack.py
# Purpose: Checks the VHS entry ("Record a terminal demo"): a pack giving its host VHS 0.12.1
#   (MIT) from its release build at its tag, with its pinned ttyd, Chrome Headless Shell and
#   FFmpeg (each by its sha256, each executable), no setting of Haskap's, and VHS finding the
#   pinned Chrome before any of the computer's; and, where it is installed with Codex, the
#   real jail against a stand-in model following the brief to the letter: Codex writes the
#   brief's own tape, VHS plays it in ttyd in the pinned Chrome over the jail's loopback, and
#   FFmpeg writes the GIF and the MP4, offline.
# Used by: pytest (scripts/run_tests.py collects it). Live: scripts/live_entry.py vhs
#   claude-code/<model> record-demo.

from __future__ import annotations

import json
import re
import shutil
import tempfile
from pathlib import Path

import pytest

from harness.entries import broker, install, packs, registry


def _entry() -> registry.Entry:
    e = registry.get("vhs")
    assert e is not None, "vhs is not listed in adapters/index.yaml"
    return e


def test_it_is_a_sound_pack_of_the_pinned_release():
    e = _entry()
    m = e.manifest
    assert m.upstream.commit == "24fa2254a9806091e6ee6a980e9f3bcfe0a9ba53"
    assert m.upstream.tag == "v0.12.1"
    assert m.upstream.licence == "MIT" and e.source_refusal() == ""
    assert packs.problems(e) == [] and list(m.pack.hosts) == ["claude-code", "codex"]
    assert m.install.method == "release" and list(m.install.release) == ["linux-x64"]
    assert m.compute.platforms == ("linux-x64",) and m.compute.remote is True
    assert set(m.pack.tools) == {"vhs", "ttyd", "chrome", "ffmpeg"}
    # Only VHS's own switch for Chrome without its own sandbox (the jail confines it).
    assert m.pack.env == {"VHS_NO_SANDBOX": "true"}
    assert (m.shelf, m.group) == ("content", "video")
    assert [(o.kind, o.glob, o.required) for o in m.entry_points[0].outputs] == [
        ("image", "*.gif", True), ("video", "*.mp4", True), ("image", "*.png", False)]
    # No host of its own: `vhs publish` has no way out.
    assert m.network.hosts == () and m.network.search == "none"
    hashes = {Path(d.url).name: d.sha256 for d in m.install.extra["linux-x64"]}
    assert hashes["ttyd.x86_64"] == \
        "8a217c968aba172e0dbf3f34447218dc015bc4d5e59bf51db2f2cd12b7be4f55"
    # The FFmpeg tarball Motion Canvas's lockfile pins by its integrity hash.
    lock = json.loads((registry.get("motion-canvas").adapter_dir
                       / "package-lock.json").read_text())
    ffmpeg = lock["packages"]["node_modules/@ffmpeg-installer/linux-x64"]
    assert Path(ffmpeg["resolved"]).name == "linux-x64-4.1.0.tgz" in hashes


def test_go_rod_looks_for_chrome_first():
    # VHS finds its browser with go-rod's launcher.LookPath, whose Linux list starts with
    # `chrome`: the pack's tool, first on the host's PATH, so a computer's own Chrome
    # (/usr/bin/google-chrome, next in the list) is never the one recording.
    vhs = (_entry().source_dir / "vhs.go").read_text()
    assert "launcher.LookPath()" in vhs and 'os.Getenv("VHS_NO_SANDBOX")' in vhs
    assert "chrome" in _entry().manifest.pack.tools


def test_its_brief_says_how_to_record_offline():
    e = _entry()
    text = packs.brief(e, Path("/out")) if install.installed(e) else \
        (e.adapter_dir / "brief.md").read_text()
    assert "API key" in text and "vhs publish" in text and "no network" in text
    assert "vhs validate" in text and "Screenshot" in text
    if install.installed(e):
        assert 'Output "/out/demo.gif"' in text and 'Output "/out/demo.mp4"' in text
        assert f"{e.source_dir}/README.md" in text


@pytest.mark.skipif(install.installed(registry.get("vhs")) is None,
                    reason="VHS is not installed")
def test_its_helpers_are_executable_and_its_data_is_not():
    root = install.installed(_entry())
    for rel in _entry().manifest.pack.tools.values():
        assert (root / rel).stat().st_mode & 0o111, rel
    assert not (root / "ffmpeg" / "package.json").stat().st_mode & 0o111


# Returns: The brief's fenced blocks of ``lang``, in order.
def _blocks(text: str, lang: str) -> list[str]:
    return [re.sub(r"(?m)^   ", "", b) for b in
            re.findall(rf"```{lang}\n(.*?)\n\s*```", text, re.DOTALL)]


def _ready() -> bool:
    from harness.runtime import toolchains
    from tests.entries.test_run_entry import _bwrap_works

    return (install.installed(registry.get("vhs")) is not None
            and toolchains.codex() is not None and _bwrap_works())


@pytest.mark.skipif(not _ready(), reason="VHS, Codex or bubblewrap is missing")
def test_codex_records_a_demo_in_the_jail_as_the_brief_says(tmp_path):
    from harness.entries import run as entry_run
    from harness.runtime import proxy
    from harness.workflow import artifacts
    from tests.entries.test_codex_pack_mcp import Checker
    from tests.support.standin_responses import Responses, call, text

    ws = tmp_path / "ws"
    (ws / "demo-files").mkdir(parents=True)
    out = tmp_path / "out"
    tape, = _blocks(packs.brief(_entry(), out), "elixir")
    tape = (tape.replace("Set Width 1200", "Set Width 640")
            .replace("Set Height 600", "Set Height 360"))
    cmd = (f"set -e\ncat > demo.tape <<'HASKAP_EOF'\n{tape}\nHASKAP_EOF\n"
           "vhs validate demo.tape && vhs demo.tape && echo ok")
    steps = [call("exec_command", {"cmd": cmd}), text("Done: a short hello demo.")]
    stand = Responses(lambda body, n: steps[min(n, len(steps) - 1)])
    task = tmp_path / "task.md"
    task.write_text("Record a short terminal demo that says hello.\n")
    ptmp = Path(tempfile.mkdtemp(prefix="hxe-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    Checker.asked = []
    try:
        outcome = entry_run.run_entry(
            "vhs", "record-demo", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=stand.port, provider="openai", workspace=ws, outputs_dir=out,
            scratch=tmp_path / "scratch", inputs={"task": task}, connection="api_key",
            model="openai/gpt-5.4", checker=Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        stand.close()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert outcome.status == "completed", outcome.detail[-4000:]
    assert (out / "demo.gif").read_bytes()[:6] in (b"GIF89a", b"GIF87a")
    assert artifacts.check_file("image", out / "demo.gif") == ""
    assert artifacts.check_file("video", out / "demo.mp4") == ""
    assert artifacts.check_file("image", out / "hello.png") == ""
    assert (out / "demo.mp4").stat().st_size > 5_000
    assert any("vhs demo.tape" in c for c in Checker.asked)
    assert (ws / "demo.tape").is_file() and _entry().source_refusal() == ""
