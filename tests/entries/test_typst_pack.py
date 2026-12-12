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
import tempfile
from pathlib import Path

import pytest

from harness.entries import broker, install, packs, registry


def _entry() -> registry.Entry:
    e = registry.get("typst")
    assert e is not None, "typst is not listed in adapters/index.yaml"
    return e


def test_it_is_a_sound_pack_of_the_pinned_compiler():
    e = _entry()
    m = e.manifest
    assert m.upstream.commit == "9dfd3a08500b7896045f907433cf7b4b02434fad"
    assert m.upstream.tag == "v0.15.1"
    assert m.upstream.licence == "Apache-2.0" and e.source_refusal() == ""
    assert packs.problems(e) == [] and list(m.pack.hosts) == ["claude-code", "codex", "opencode"]
    assert m.install.method == "release" and m.compute.machine is True
    assert set(m.install.release) == {"linux-x64", "linux-arm64", "darwin-x64", "darwin-arm64"}
    for d in m.install.release.values():
        assert d.url.startswith("https://github.com/typst/typst/releases/download/v0.15.1/")
        assert d.size > 0 and d.unpack == "tar.xz" and d.strip == 1
    assert m.pack.tools == {"typst": "typst"} and m.pack.env == {}
    # Its only way out besides the model: Typst's own package registry.
    assert m.network.hosts == ("packages.typst.org",) and m.network.web == "none"
    point = m.entry_points[0]
    assert point.id == "typeset" and point.uses == "change"
    assert {(o.kind, o.glob, o.required) for o in point.outputs} >= {
        ("pdf", "*.pdf", True), ("image", "*.png", False)}
    text = packs.brief(e, Path("/out"))
    assert "typst compile main.typ /out/document.pdf" in text
    assert '"/out/page-{p}.png"' in text and "packages.typst.org" in text
    assert "API key" in text and "{source}" not in text


def test_its_installation_is_the_pinned_build():
    root = install.installed(_entry())
    if root is None:
        pytest.skip("Typst is not installed here (harness entries install typst)")
    assert (root / "typst").is_file() and (root / "LICENSE").is_file()
    assert (root / "NOTICE").is_file()


def _ready() -> bool:
    from harness.runtime import toolchains
    from tests.entries.test_run_entry import _bwrap_works

    return (install.installed(registry.get("typst")) is not None
            and toolchains.codex() is not None and _bwrap_works())


POSTER = ('#set page(width: 30cm, height: 42cm, margin: 2cm, fill: rgb("#f4efe6"))\\n'
          '#set text(font: "Libertinus Serif", size: 28pt)\\n'
          '#align(center)[#text(size: 72pt, weight: "bold")[Haskap Berry Fair]]\\n'
          '#v(1cm)\\nSurvives winters down to about −46 °C; ripens before strawberries.\\n'
          '$ sum_(i=1)^n i = n(n+1)/2 $\\n')


@pytest.mark.skipif(not _ready(), reason="Typst, Codex or bubblewrap is missing")
def test_codex_typesets_a_poster_in_the_jail(tmp_path):
    from harness.entries import kinds as artifacts
    from harness.entries import run as entry_run
    from harness.runtime import proxy
    from tests.entries.test_codex_pack_mcp import Checker
    from tests.support.standin_responses import Responses, call, text

    ws = tmp_path / "ws"
    ws.mkdir()
    out = tmp_path / "out"
    cmd = (f"printf '{POSTER}' > main.typ && typst compile main.typ {out}/document.pdf && "
           f"typst compile main.typ '{out}/page-{{p}}.png' --ppi 36 && echo ok")
    steps = [call("exec_command", {"cmd": cmd}), text("Done: a one-page fair poster.")]
    stand = Responses(lambda body, n: steps[min(n, len(steps) - 1)])
    task = tmp_path / "task.md"
    task.write_text("Make an A3 poster for the haskap berry fair.\n", encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxe-", dir="/tmp"))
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
    assert _entry().source_refusal() == ""
