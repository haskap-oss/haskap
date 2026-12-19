# tests/entries/test_typst_pack.py
# Purpose: Checks the Typst entry ("Typeset a poster, report or CV"): a pack giving its host
#   the Typst compiler (Apache-2.0) at its v0.15.1 release build, each platform's archive
#   pinned by the sha256 GitHub records for it, with Typst's package registry as its only
#   host and no setting of Haskap's; and, where it is installed with Codex, the real jail
#   against a stand-in model: Codex writes a Typst poster and compiles it to a PDF and a PNG
#   page with the pinned compiler, every command checked.
# Used by: pytest (scripts/run_tests.py collects it). Live: scripts/live_entry.py typst
#   claude-code/<model> typeset.

from __future__ import annotations

import shutil
import sys
import tempfile
from pathlib import Path

import pytest

from harness.entries import broker, install, packs, registry
from tests.support.sources import assert_source

# The compiler's file in its installation: typst.exe in Windows' builds.
PROGRAM = "typst.exe" if sys.platform == "win32" else "typst"


def _entry() -> registry.Entry:
    e = registry.get("typst")
    assert e is not None, "typst is not listed in adapters/index.yaml"
    return e


def test_it_is_a_sound_pack_of_the_pinned_compiler():
    e = _entry()
    m = e.manifest
    assert m.upstream.commit == "9dfd3a08500b7896045f907433cf7b4b02434fad"
    assert m.upstream.tag == "v0.15.1"
    assert m.upstream.licence == "Apache-2.0"
    assert_source(e)
    assert packs.problems(e) == [] and list(m.pack.hosts) == ["claude-code", "codex", "opencode"]
    assert m.install.method == "release" and m.compute.machine is True
    assert set(m.install.release) == {"linux-x64", "linux-arm64", "darwin-x64", "darwin-arm64",
                                      "windows-x64", "windows-arm64"}
    for plat, d in m.install.release.items():
        assert d.url.startswith("https://github.com/typst/typst/releases/download/v0.15.1/")
        windows = plat.startswith("windows-")
        assert d.size > 0 and d.unpack == ("zip" if windows else "tar.xz") and d.strip == 1
        program = "typst.exe" if windows else "typst"
        assert m.install.programs.get(plat, m.install.program) == program
        assert m.pack.platform_tools[plat] == {"typst": program}
    assert m.pack.tools == {} and m.pack.env == {}
    # Its only way out besides the model: Typst's own package registry.
    assert m.network.hosts == ("packages.typst.org",) and m.network.web == "none"
    point = m.entry_points[0]
    assert point.id == "typeset" and point.uses == "change"
    # Typst's experimental HTML export is collected too, beside the PDF, PNG and SVG.
    assert {(o.kind, o.glob, o.required) for o in point.outputs} >= {
        ("pdf", "*.pdf", True), ("image", "*.png", False), ("document", "*.html", False)}
    out = Path("/out")
    text = packs.brief(e, out)
    assert f"typst compile main.typ {out.as_posix()}/document.pdf" in text
    assert f'"{out.as_posix()}/page-{{p}}.png"' in text and "packages.typst.org" in text
    assert "--features html" in text
    assert "API key" in text and "{source}" not in text


def test_its_installation_is_the_pinned_build():
    root = install.installed(_entry())
    if root is None:
        pytest.skip("Typst is not installed here (harness entries install typst)")
    assert (root / PROGRAM).is_file() and (root / "LICENSE").is_file()
    assert (root / "NOTICE").is_file()


def _ready() -> bool:
    from harness.runtime import toolchains
    from tests.entries.test_run_entry import _bwrap_works

    # (Codex as a host runs only where its manifest names this computer's platform.)
    return (install.installed(registry.get("typst")) is not None
            and install.platform_key() in registry.get("codex").manifest.platforms
            and toolchains.codex() is not None and _bwrap_works())


POSTER = ('#set page(width: 30cm, height: 42cm, margin: 2cm, fill: rgb("#f4efe6"))\\n'
          '#set text(font: "Libertinus Serif", size: 28pt)\\n'
          '#align(center)[#text(size: 72pt, weight: "bold")[Haskap Berry Fair]]\\n'
          '#v(1cm)\\nSurvives winters down to about −46 °C; ripens before strawberries.\\n'
          '$ sum_(i=1)^n i = n(n+1)/2 $\\n')


def _confined_ready() -> bool:
    from tests.entries.test_run_entry import _bwrap_works

    return install.installed(registry.get("typst")) is not None and _bwrap_works()


# The pinned compiler as its host's jail is given it (pack.platform_tools for this computer),
# run confined with no network (harness.runtime.confine: Landlock on Linux, Seatbelt on macOS,
# an AppContainer on Windows), writing only its working folder.
@pytest.mark.skipif(not _confined_ready(), reason="Typst is not installed, or no sandbox")
def test_the_pinned_compiler_typesets_a_poster_confined_offline(tmp_path):
    import subprocess

    from harness.entries import kinds as artifacts
    from harness.runtime import confine

    root, found = packs.tools(_entry())
    typst = dict(found)["typst"]
    assert typst == (root / PROGRAM).resolve()
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "main.typ").write_text(POSTER.replace("\\n", "\n"), encoding="utf-8")
    for args in (["compile", "main.typ", "document.pdf"],
                 ["compile", "main.typ", "page-{p}.png", "--ppi", "36"]):
        r = subprocess.run(confine.command([str(typst), *args], [ws], readable=[root]),
                           cwd=ws, capture_output=True, text=True, timeout=300, check=False)
        assert r.returncode == 0, (r.stdout[-2000:], r.stderr[-2000:])
    assert artifacts.check_file("pdf", ws / "document.pdf") == ""
    assert b"Libertinus" in (ws / "document.pdf").read_bytes()
    assert artifacts.check_file("image", ws / "page-1.png") == ""


@pytest.mark.skipif(not _ready(), reason="Typst or Codex is missing or does not run on this "
                    "computer, or no sandbox")
def test_codex_typesets_a_poster_in_the_jail(tmp_path):
    from harness.entries import kinds as artifacts
    from harness.entries import run as entry_run
    from harness.runtime import proxy
    from tests.entries.test_codex_pack_mcp import Checker
    from tests.support.standin_responses import Responses, call, text

    ws = tmp_path / "ws"
    ws.mkdir()
    out = tmp_path / "out"
    cmd = (f"printf '{POSTER}' > main.typ && typst compile main.typ {out.as_posix()}/document.pdf && "
           f"typst compile main.typ '{out.as_posix()}/page-{{p}}.png' --ppi 36 && echo ok")
    steps = [call("exec_command", {"cmd": cmd}), text("Done: a one-page fair poster.")]
    stand = Responses(lambda body, n: steps[min(n, len(steps) - 1)])
    task = tmp_path / "task.md"
    task.write_text("Make an A3 poster for the haskap berry fair.\n", encoding="utf-8")
    # (On Windows this user's temporary folder: there is no /tmp.)
    ptmp = Path(tempfile.mkdtemp(prefix="hxe-", dir=None if sys.platform == "win32" else "/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    Checker.asked = []
    try:
        outcome = entry_run.run_entry(
            "typst", "typeset", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=stand.port, provider="openai", workspace=ws, outputs_dir=out,
            scratch=tmp_path / "scratch", inputs={"task": task}, connection="api_key",
            model="openai/gpt-5.4", checker=Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        stand.close()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert outcome.status == "completed", outcome
    pdf = out / "document.pdf"
    assert artifacts.check_file("pdf", pdf) == ""
    assert b"Libertinus" in pdf.read_bytes()
    assert artifacts.check_file("image", out / "page-1.png") == ""
    assert (ws / "main.typ").is_file()
    assert any("typst compile" in c for c in Checker.asked)
    assert_source(_entry())
