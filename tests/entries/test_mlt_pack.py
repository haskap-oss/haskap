# tests/entries/test_mlt_pack.py
# Purpose: Checks the MLT entry ("Edit my footage on a timeline"): a pack giving its host MLT
#   7.42.0's melt (LGPL-2.1) at its release tag, with the FFmpeg its build made, all running on
#   MLT's official image pinned by digest through Haskap's container engine (nothing else
#   installed: no Shotcut bundle); and, where it is installed with Codex, the real jail against
#   a stand-in model following the brief: two clips of footage in the working copy, an MLT XML
#   project joining them with a dissolve and a Qt title, rendered by melt in a container of the
#   pinned image (its command checked by Haskap first, no network), and the MP4 and its still
#   in the outputs, offline.
# Used by: pytest (scripts/run_tests.py collects it). Live: scripts/live_entry.py mlt
#   claude-code/<model> edit.

from __future__ import annotations

import shutil
import tempfile
from pathlib import Path

import pytest

from harness.entries import broker, install, manifest, packs, registry


def _entry() -> registry.Entry:
    e = registry.get("mlt")
    assert e is not None, "mlt is not listed in adapters/index.yaml"
    return e


def test_it_is_a_sound_pack_of_the_pinned_release_and_image():
    e = _entry()
    m = e.manifest
    assert m.upstream.commit == "11e84ecf42e1a7bc885953afa58ba35d228a76ad"
    assert m.upstream.tag == "v7.42.0"
    assert m.upstream.licence == "LGPL-2.1" and e.source_refusal() == ""
    assert packs.problems(e) == [] and list(m.pack.hosts) == ["claude-code", "codex"]
    assert (m.shelf, m.group) == ("content", "video")
    # Nothing installs but its image: the MLT project's own, by digest.
    assert m.install.method == "none" and m.sandbox.needs == ("container-engine",)
    img, = m.sandbox.engine_images
    assert (img.ref, img.tag) == ("docker.io/mltframework/melt", "v7.42.0")
    assert img.digest == ("sha256:37c16601f0870721d778fb3e0e24a507577fb15879097610bd8345ed7a"
                          "5dd55d")
    tools = packs.container_tools(e)
    assert set(tools) == {"melt", "ffmpeg", "ffprobe"}
    assert all(t["image"] == img.ref for t in tools.values())
    # melt as the image's own entrypoint runs it (catalog_upstream/mlt/Dockerfile).
    assert tools["melt"]["argv"] == ["/usr/bin/dumb-init", "--", "/usr/bin/xvfb-run", "-a",
                                     "/usr/local/bin/melt"]
    assert 'ENTRYPOINT ["/usr/bin/dumb-init", "--", "/usr/bin/xvfb-run", "-a", ' \
           '"/usr/local/bin/melt"]' in (e.source_dir / "Dockerfile").read_text()
    assert sorted(x.connection for x in m.exceptions) == sorted(manifest.CONNECTIONS)
    assert all(x.compute == ("machine",) for x in m.exceptions)


def test_its_brief_says_how_to_edit_in_its_container():
    e = _entry()
    text = packs.brief(e, Path("/out"))
    assert "no network" in text and "never change" in text and "movit" in text
    assert "melt -query filter=<name>" in text and "/out/edit.mp4" in text
    assert "/out/still.png" in text and f"{e.source_dir}/src/modules" in text


def _ready() -> bool:
    from harness.runtime import container, memory_limit, toolchains
    from tests.entries.test_run_entry import _bwrap_works

    e = registry.get("mlt")
    img = e.manifest.sandbox.engine_images[0]
    return (install.installed(e) is not None and toolchains.codex() is not None
            and _bwrap_works() and not container.problem() and not memory_limit.problem()
            and container.installed(container.pin_of(img)) is not None)


PROJECT = """<?xml version="1.0" encoding="utf-8"?>
<mlt LC_NUMERIC="C" version="7.42.0">
  <profile width="640" height="360" progressive="1" sample_aspect_num="1"
    sample_aspect_den="1" display_aspect_num="16" display_aspect_den="9" frame_rate_num="25"
    frame_rate_den="1" colorspace="709"/>
  <producer id="a"><property name="resource">a.mp4</property></producer>
  <producer id="b"><property name="resource">b.mp4</property></producer>
  <producer id="title" in="0" out="24">
    <property name="mlt_service">qtext</property>
    <property name="text">Haskap</property>
    <property name="fgcolour">#ffffffff</property>
    <property name="bgcolour">#00000000</property>
    <property name="size">64</property>
  </producer>
  <playlist id="v1"><entry producer="a" in="0" out="49"/></playlist>
  <playlist id="v2"><blank length="40"/><entry producer="b" in="0" out="49"/></playlist>
  <playlist id="v3"><entry producer="title" in="0" out="24"/></playlist>
  <tractor id="main">
    <multitrack><track producer="v1"/><track producer="v2"/><track producer="v3"/></multitrack>
    <transition in="40" out="49"><property name="mlt_service">luma</property>
      <property name="a_track">0</property><property name="b_track">1</property></transition>
    <transition><property name="mlt_service">qtblend</property>
      <property name="a_track">0</property><property name="b_track">2</property></transition>
  </tractor>
</mlt>
"""


@pytest.mark.skipif(not _ready(), reason="MLT's image, Codex, bubblewrap or a memory limit "
                                         "is missing")
def test_codex_edits_footage_in_its_container_as_the_brief_says(tmp_path):
    from harness.entries import run as entry_run
    from harness.runtime import proxy
    from harness.workflow import artifacts
    from tests.entries.test_codex_pack_mcp import Checker
    from tests.support.standin_responses import Responses, call, text

    ws = tmp_path / "ws"
    ws.mkdir()
    out = tmp_path / "out"
    clip = ("ffmpeg -loglevel error -y -f lavfi -i {src}=size=640x360:rate=25:duration=2 -f "
            "lavfi -i sine=frequency={hz}:duration=2 -c:v libx264 -pix_fmt yuv420p -c:a aac "
            "-shortest {name}\n")
    cmd = ("set -e\n" + clip.format(src="testsrc", hz=440, name="a.mp4")
           + clip.format(src="smptebars", hz=660, name="b.mp4")
           + "ffprobe -hide_banner a.mp4\n"
           + f"cat > edit.mlt <<'HASKAP_EOF'\n{PROJECT}HASKAP_EOF\n"
           + f"melt -quiet edit.mlt -consumer avformat:{out}/edit.mp4 vcodec=libx264 "
           "acodec=aac\n"
           + f"ffmpeg -loglevel error -y -ss 0.5 -i {out}/edit.mp4 -frames:v 1 "
           f"{out}/still.png\n"
           # Its container sees nothing of this computer outside the run's own places.
           + f"ffprobe {_entry().source_dir}/demo/watermark1.png || touch {out}/hidden.txt\n"
           + "echo ok")
    steps = [call("exec_command", {"cmd": cmd}), text("Done: two clips with a dissolve.")]
    stand = Responses(lambda body, n: steps[min(n, len(steps) - 1)])
    task = tmp_path / "task.md"
    task.write_text("Join the two clips with a dissolve and a title.\n")
    ptmp = Path(tempfile.mkdtemp(prefix="hxe-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    Checker.asked = []
    try:
        outcome = entry_run.run_entry(
            "mlt", "edit", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=stand.port, provider="openai", workspace=ws, outputs_dir=out,
            scratch=tmp_path / "scratch", inputs={"task": task}, connection="api_key",
            model="openai/gpt-5.4", checker=Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        stand.close()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert outcome.status == "completed", outcome.detail[-4000:]
    assert artifacts.check_file("video", out / "edit.mp4") == ""
    assert artifacts.check_file("image", out / "still.png") == ""
    assert (out / "edit.mp4").stat().st_size > 5_000
    assert (out / "hidden.txt").is_file()
    assert any(c.startswith("/usr/bin/dumb-init -- /usr/bin/xvfb-run -a /usr/local/bin/melt "
                            "-quiet edit.mlt") for c in Checker.asked)
    assert not any((tmp_path / "container-engine" / "mlt").glob("c-*"))
    assert _entry().source_refusal() == ""
