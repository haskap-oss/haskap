# tests/entries/test_manim_pack.py
# Purpose: Checks the Manim entry ("Animate a math explainer video"): a pack giving its host
#   Manim Community v0.22.1 (MIT) at its release tag, whose `manim` runs on Manim's official
#   image pinned by digest through Haskap's container engine, with the TeX packages the image
#   lacks (ctex and what it needs) pinned from TeX Live 2025's frozen archive; and, where it is
#   installed with Codex, the real jail against a stand-in model following the brief: Codex
#   writes a scene with LaTeX and Chinese text, `manim` renders it in a container of the pinned
#   image (its command checked by Haskap first, no network), and the MP4 and still land in the
#   outputs, offline.
# Used by: pytest (scripts/run_tests.py collects it). Live: scripts/live_entry.py manim
#   claude-code/<model> animate.

from __future__ import annotations

import shutil
import tempfile
from pathlib import Path

import pytest

from harness.entries import broker, install, packs, registry


def _entry() -> registry.Entry:
    e = registry.get("manim")
    assert e is not None, "manim is not listed in adapters/index.yaml"
    return e


def test_it_is_a_sound_pack_of_the_pinned_release_and_image():
    e = _entry()
    m = e.manifest
    assert m.upstream.commit == "16ea443e2a5f1d79db0a721161411ce916d6e733"
    assert m.upstream.tag == "v0.22.1"
    assert m.upstream.licence == "MIT" and e.source_refusal() == ""
    assert packs.problems(e) == [] and list(m.pack.hosts) == ["claude-code", "codex"]
    assert (m.shelf, m.group) == ("content", "video")
    assert m.sandbox.needs == ("container-engine",)
    img, = m.sandbox.engine_images
    assert (img.ref, img.tag) == ("docker.io/manimcommunity/manim", "v0.22.1")
    assert img.digest == ("sha256:af29da8765a26ab1f9f1d61d401e95d50520753634ed8e343fd5c05283"
                          "a459e7")
    # Its only program is Manim's own command, on that image, with its TeX tree.
    assert packs.container_tools(e) == {"manim": {
        "image": img.ref, "argv": ["/opt/venv/bin/manim"],
        "env": {"TEXMFHOME": "/opt/haskap-texmf"}}}
    assert m.pack.tools == {} and m.pack.env == {}
    # Every TeX package from TeX Live 2025's frozen final archive, by sha256.
    downloads = [m.install.release["linux-x64"], *m.install.extra["linux-x64"]]
    assert [d.url.rsplit("/", 1)[1] for d in downloads] == [
        "ctex.tar.xz", "xecjk.tar.xz", "zhnumber.tar.xz", "fandol.tar.xz", "tools.tar.xz"]
    assert all("/texlive/2025/tlnet-final/archive/" in d.url and d.to == "texmf"
               for d in downloads)
    # Its saved-machine runs are the deliberate exceptions (the engine is local only).
    from harness.entries import manifest

    assert sorted(x.connection for x in m.exceptions) == sorted(manifest.CONNECTIONS)
    assert all(x.compute == ("machine",) for x in m.exceptions)


def test_the_image_lacks_only_the_ctex_packages_manims_guide_lists():
    # Manim's installation guide lists the LaTeX packages it needs; its image's own list is
    # that one but ctex, which this entry adds.
    src = _entry().source_dir
    guide = (src / "docs/source/installation/uv.md").read_text()
    listed = set(guide.split("amsmath babel-english", 1)[1].split("```", 1)[0].split()) \
        | {"amsmath", "babel-english"}
    image = {w for line in (src / "docker/texlive-packages.txt").read_text().splitlines()
             if line and not line.startswith("#") for w in line.split()}
    assert listed - image == {"ctex"}


def test_its_brief_says_how_to_render_in_its_container():
    e = _entry()
    text = packs.brief(e, Path("/out"))
    assert "no network" in text and "pip" in text and "`-p`" in text
    assert "TexTemplateLibrary.ctex" in text and "--renderer=opengl" in text
    assert "/out/still.png" in text and f"{e.source_dir}/docs/source" in text


def _ready() -> bool:
    from harness.runtime import container, memory_limit, toolchains
    from tests.entries.test_run_entry import _bwrap_works

    e = registry.get("manim")
    img = e.manifest.sandbox.engine_images[0]
    return (install.installed(e) is not None and toolchains.codex() is not None
            and _bwrap_works() and not container.problem() and not memory_limit.problem()
            and container.installed(container.pin_of(img)) is not None)


SCENE = r"""from manim import *


class Berry(Scene):
    def construct(self):
        title = Text("Haskap")
        hardy = MathTex(r"-46^{\circ}\mathrm{C}")
        zh = Tex(r"蓝靛果", tex_template=TexTemplateLibrary.ctex)
        self.play(Write(VGroup(title, hardy, zh).arrange(DOWN)), run_time=1)
"""


@pytest.mark.skipif(not _ready(), reason="Manim, its image, Codex, bubblewrap or a memory "
                                         "limit is missing")
def test_codex_renders_a_scene_in_its_container_as_the_brief_says(tmp_path):
    from harness.entries import run as entry_run
    from harness.runtime import proxy
    from harness.workflow import artifacts
    from tests.entries.test_codex_pack_mcp import Checker
    from tests.support.standin_responses import Responses, call, text

    ws = tmp_path / "ws"
    ws.mkdir()
    out = tmp_path / "out"
    cmd = (f"set -e\ncat > scene.py <<'HASKAP_EOF'\n{SCENE}\nHASKAP_EOF\n"
           "manim render -ql scene.py Berry\n"
           f"cp media/videos/scene/480p15/Berry.mp4 {out}/Berry.mp4\n"
           "manim render -ql -s scene.py Berry\n"
           f"cp media/images/scene/Berry_ManimCE_v0.22.1.png {out}/still.png\n"
           # Its container sees nothing of this computer outside the run's own places:
           # Haskap's checkout (where Manim's examples are) is not one.
           f"manim render -ql {_entry().source_dir}/example_scenes/basic.py SquareToCircle "
           f"|| touch {out}/hidden.txt\n"
           "echo ok")
    steps = [call("exec_command", {"cmd": cmd}), text("Done: a one-second berry title.")]
    stand = Responses(lambda body, n: steps[min(n, len(steps) - 1)])
    task = tmp_path / "task.md"
    task.write_text("Animate a one-second title about the haskap berry.\n")
    ptmp = Path(tempfile.mkdtemp(prefix="hxe-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    Checker.asked = []
    try:
        outcome = entry_run.run_entry(
            "manim", "animate", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=stand.port, provider="openai", workspace=ws, outputs_dir=out,
            scratch=tmp_path / "scratch", inputs={"task": task}, connection="api_key",
            model="openai/gpt-5.4", checker=Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        stand.close()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert outcome.status == "completed", outcome.detail[-4000:]
    assert artifacts.check_file("video", out / "Berry.mp4") == ""
    assert artifacts.check_file("image", out / "still.png") == ""
    assert (out / "Berry.mp4").stat().st_size > 5_000
    assert (out / "hidden.txt").is_file()
    # Each command in the container was checked by Haskap first, as the host's own were.
    assert any(c.startswith("/opt/venv/bin/manim render -ql scene.py Berry") for c in
               Checker.asked)
    assert any("manim render -ql scene.py Berry" in c and not c.startswith("/opt")
               for c in Checker.asked)
    # Its containers were removed with their overlays.
    assert not any((tmp_path / "container-engine" / "manim").glob("c-*"))
    assert _entry().source_refusal() == ""
