# tests/entries/test_marp_pack.py
# Purpose: Checks the Marp entry ("Make slides from Markdown"): a pack giving its host Marp CLI
#   (MIT) at its npm release 4.5.1, installed by npm ci from its lockfile (every package open
#   source, by its integrity hash), with the pinned Chrome and Node, Marp Core's emoji and
#   theme-font hosts as its only hosts, and no setting of Haskap's; and, where it is installed
#   with Codex, the real jail against a stand-in model: Codex writes a Marp deck and converts
#   it to a PDF, a PowerPoint deck, slide pictures and an HTML deck in the pinned Chrome, and to an
#   editable PowerPoint deck in the pinned LibreOffice.
# Used by: pytest (scripts/run_tests.py collects it). Live: scripts/live_entry.py marp
#   claude-code/<model> marp-slides.

from __future__ import annotations

import json
import re
import shutil
import tempfile
import zipfile
from pathlib import Path

import pytest

from harness.entries import broker, install, packs, registry
from tests.entries.test_pr_agent_adapter import OPEN
from tests.support.sources import assert_source


def _entry() -> registry.Entry:
    e = registry.get("marp")
    assert e is not None, "marp is not listed in adapters/index.yaml"
    return e


def test_it_is_a_sound_pack_of_the_pinned_cli():
    e = _entry()
    m = e.manifest
    assert m.upstream.commit == "7c07e0584ba8a92bf55c869cef4dabfbac00197c"
    assert m.upstream.tag == "v4.5.1"
    assert m.upstream.licence == "MIT"
    assert_source(e)
    assert packs.problems(e) == [] and list(m.pack.hosts) == ["claude-code", "codex", "opencode"]
    assert m.install.method == "npm-ci" and m.compute.machine is True
    assert set(m.pack.tools) == {"marp"}
    # Its pinned Node and Chrome Headless Shell are each platform's own (Windows' .exe files).
    assert set(m.pack.platform_tools) == set(m.platforms) and all(
        {"node", "chromium"} <= set(t) for t in m.pack.platform_tools.values())
    # Only Marp's own switches: Chrome without its own sandbox (the jail confines it), and where
    # LibreOffice is, for its editable PowerPoint: a Mac's inside its app, which a link would not find.
    assert m.pack.env == {"CHROME_NO_SANDBOX": "1",
                          "SOFFICE_PATH": "{install}/libreoffice/program/soffice"}
    assert {p for p, t in m.pack.platform_tools.items() if "soffice" in t} == {
        "linux-x64", "linux-arm64", "windows-x64"}
    assert {p: e["SOFFICE_PATH"] for p, e in m.pack.platform_env.items()} == dict.fromkeys(
        ("darwin-arm64", "darwin-x64"),
        "{install}/libreoffice/LibreOffice.app/Contents/MacOS/soffice")
    assert all(any(d.to == "libreoffice" for d in ds) for ds in m.install.extra.values())
    assert set(m.network.hosts) == {"cdn.jsdelivr.net", "fonts.bunny.net"}
    point = m.entry_points[0]
    assert {(o.kind, o.glob, o.required) for o in point.outputs} >= {
        ("deck", "*.pptx", True), ("pdf", "*.pdf", True), ("image", "*.png", False)}
    out = Path("/out")   # (on Windows \out)
    text = packs.brief(e, out)
    assert f"-o {out.as_posix()}/slides.pdf" in text and f"--pptx -o {out.as_posix()}/slides.pptx" in text
    assert "--pptx-editable" in text and "API key" in text and "{source}" not in text


def test_its_lockfile_pins_only_open_source_packages():
    lock = json.loads((_entry().adapter_dir / "package-lock.json").read_text(encoding="utf-8"))
    pkgs = {k: v for k, v in lock["packages"].items() if k}
    assert pkgs["node_modules/@marp-team/marp-cli"]["version"] == "4.5.1"
    assert all(v.get("integrity", "").startswith("sha512-") for v in pkgs.values())
    # argparse (the JavaScript port of Python's) is under the Python-2.0 licence (the PSF's,
    # OSI-approved), which its package names by that SPDX id.
    assert [k for k, v in pkgs.items() if not OPEN.search(v.get("license", ""))
            and not (k.endswith("/argparse") and v.get("license") == "Python-2.0")] == []


# Returns: Whether Codex, the host its real run is driven by, runs on this computer (not on
#   Windows yet: its manifest names no Windows build).
def _codex_runs_here() -> bool:
    from harness.entries import support

    return support.refusal(registry.get("codex").manifest, "api_key") == ""


def _ready() -> bool:
    from harness.runtime import toolchains
    from tests.entries.test_run_entry import _bwrap_works

    return (install.installed(registry.get("marp")) is not None
            and toolchains.codex() is not None and _codex_runs_here() and _bwrap_works())


# Returns: The text in the slides of PowerPoint file ``deck``, a line for each paragraph.
def _words(deck: Path) -> str:
    with zipfile.ZipFile(deck) as z:
        pages = [z.read(n).decode("utf-8") for n in sorted(z.namelist())
                 if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)]
    return "\n".join("".join(re.findall(r"<a:t>([^<]*)</a:t>", part))
                     for page in pages for part in page.split("</a:p>"))


DECK = ("---\\nmarp: true\\ntheme: default\\npaginate: true\\nmath: mathjax\\n---\\n\\n"
        "# Haskap Berries\\n\\nA blue honeysuckle\\n\\n---\\n\\n## Hardy\\n\\n"
        "Survives winters down to about -46 C\\n\\n$$ E = mc^2 $$\\n\\n"
        "<!-- Speaker note: mention the cold. -->\\n")


@pytest.mark.skipif(not _ready(), reason="Marp, Codex (here) or the sandbox is missing")
def test_codex_converts_a_deck_in_the_jail(tmp_path):
    from harness.documents import decks
    from harness.entries import kinds as artifacts
    from harness.entries import run as entry_run
    from harness.runtime import proxy
    from tests.entries.test_codex_pack_mcp import Checker
    from tests.support.standin_responses import Responses, call, text

    ws = tmp_path / "ws"
    ws.mkdir()
    out = tmp_path / "out"
    cmd = (f"printf -- '{DECK}' > slides.md && "
           f"marp slides.md --allow-local-files -o {out.as_posix()}/slides.pdf && "
           f"marp slides.md --allow-local-files --pptx -o {out.as_posix()}/slides.pptx && "
           f"marp slides.md --allow-local-files --images png -o {out.as_posix()}/slides.png && "
           "marp slides.md --allow-local-files --pptx-editable"
           f" -o {out.as_posix()}/slides-editable.pptx && "
           "marp slides.md -o slides.html && echo ok")
    steps = [call("exec_command", {"cmd": cmd, "yield_time_ms": 240_000}), text("Done: a two-slide deck.")]
    stand = Responses(lambda body, n: steps[min(n, len(steps) - 1)])
    task = tmp_path / "task.md"
    task.write_text("Make two slides about the haskap berry.\n", encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxe-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    Checker.asked = []
    try:
        outcome = entry_run.run_entry(
            "marp", "marp-slides", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=stand.port, provider="openai", workspace=ws, outputs_dir=out,
            scratch=tmp_path / "scratch", inputs={"task": task}, connection="api_key",
            model="openai/gpt-5.4", checker=Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        stand.close()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert outcome.status == "completed", outcome
    assert artifacts.check_file("pdf", out / "slides.pdf") == ""
    assert artifacts.check_file("deck", out / "slides.pptx") == ""
    drawn = decks.preview(out / "slides.pptx", tmp_path / "previews")
    assert drawn.get("count") == 2, drawn
    # Its editable deck holds the slides' own words, where the other holds pictures of them.
    assert artifacts.check_file("deck", out / "slides-editable.pptx") == ""
    assert "Haskap Berries" in _words(out / "slides-editable.pptx")
    assert "Haskap Berries" not in _words(out / "slides.pptx")
    pictures = sorted(out.glob("slides.*.png"))
    assert len(pictures) == 2 and all(artifacts.check_file("image", p) == "" for p in pictures)
    html = (ws / "slides.html").read_text(encoding="utf-8")
    assert "Haskap Berries" in html and "<svg" in html
    assert any("marp slides.md" in c for c in Checker.asked)
    assert_source(_entry())
