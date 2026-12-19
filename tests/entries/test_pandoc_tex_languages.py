# tests/entries/test_pandoc_tex_languages.py
# Purpose: Pandoc's LaTeX PDFs in other languages, as a full TeX Live makes them: every
#   language's hyphenation patterns (TeX Live 2025's hyphen-* packages, configured and built
#   into TinyTeX's formats at install by TeX Live's own TLUtils, updmap-sys and fmtutil-sys:
#   install.builds), Greek with pdflatex (cbfonts' Type 1 fonts, greek-inputenc's lgrenc.dfu)
#   and Cyrillic in Type 1 fonts (cm-super, its maps enabled). Checks the manifest's pins and
#   build, then, through Haskap's entry broker in a bubblewrap jail with no network, the real
#   pandoc and TinyTeX: a German word broken at German hyphenation points with pdflatex,
#   xelatex and lualatex; Greek with pdflatex; Russian with pdflatex and fontenc T2A, its text
#   extractable from outline fonts.
# Used by: pytest (scripts/run_tests.py collects it). A jailed run is skipped where pandoc is
#   not installed (`harness entries install pandoc`) or bubblewrap cannot start a sandbox, and
#   off Linux, where TinyTeX's formats are used as it ships them (no install.builds).

from __future__ import annotations

import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tests.entries.test_sbom_config_doc_entries import (
    SHA256,
    _entry,
    _ready,
    _task,
    pandoc_run,
)

ARCHIVE = "https://ftp.math.utah.edu/pub/tex/historic/systems/texlive/2025/tlnet-final/archive/"
# Every hyphen-* package of TeX Live 2025 but those TinyTeX has (English, French, its base).
HYPHEN = {"afrikaans", "albanian", "ancientgreek", "arabic", "armenian", "basque",
          "belarusian", "bulgarian", "catalan", "chinese", "churchslavonic", "coptic",
          "croatian", "czech", "danish", "dutch", "esperanto", "estonian", "ethiopic", "farsi",
          "finnish", "friulan", "galician", "georgian", "german", "greek", "hebrew",
          "hungarian", "icelandic", "indic", "indonesian", "interlingua", "irish", "italian",
          "kurmanji", "latin", "latvian", "lithuanian", "macedonian", "mongolian", "norwegian",
          "occitan", "piedmontese", "polish", "portuguese", "romanian", "romansh", "russian",
          "sanskrit", "serbian", "slovak", "slovenian", "spanish", "swedish", "thai",
          "turkish", "turkmen", "ukrainian", "uppersorbian", "vietnamese", "welsh"}
FONTS = {"ruhyphen", "ukrhyph", "cbfonts", "cbfonts-fd", "greek-inputenc", "cm-super"}


def _added(platform: str) -> dict[str, object]:
    m = _entry("pandoc").manifest
    return {d.url.rsplit("/", 1)[-1].removesuffix(".tar.xz"): d
            for d in m.install.extra[platform] if d.to == "texmf-extra"}


def test_every_languages_patterns_and_the_type1_fonts_are_pinned_from_tex_live_2025():
    if _entry("pandoc") is None:
        pytest.skip("pandoc is not listed in this checkout")
    for platform in ("linux-x64", "linux-arm64"):
        added = _added(platform)
        wanted = {f"hyphen-{n}" for n in HYPHEN} | FONTS
        assert wanted <= set(added), wanted - set(added)
        assert not {"hyphen-english", "hyphen-french", "hyphen-base"} & set(added)
        for name in wanted:
            d = added[name]
            assert d.url == f"{ARCHIVE}{name}.tar.xz" and SHA256.match(d.sha256) and d.size > 0
    # cbfonts and cm-super are the large ones (their Type 1 fonts).
    assert _added("linux-x64")["cbfonts"].size > 60_000_000
    assert _added("linux-x64")["cm-super"].size > 60_000_000


def test_its_build_configures_them_with_tex_lives_own_tools_offline():
    if _entry("pandoc") is None:
        pytest.skip("pandoc is not listed in this checkout")
    m = _entry("pandoc").manifest
    assert set(m.install.builds) == {"linux-x64", "linux-arm64"}
    for platform, arch in (("linux-x64", "x86_64-linux"), ("linux-arm64", "aarch64-linux")):
        (b,) = m.install.builds[platform]
        assert b.source == "tex" and b.path == (f"tex/bin/{arch}",) and not b.toolchains
        assert b.env == {"TEXMFHOME": "{install}/texmf-extra"}
        programs = [s[0] for s in b.steps]
        assert programs == ["perl", "updmap-sys", "sh", "fmtutil-sys"]
        script = b.steps[0][2]
        for call in ("create_language_dat", "create_language_def", "create_language_lua",
                     "create_updmap"):
            assert f"TeXLive::TLUtils::{call}" in script
        assert b.steps[-1] == ("fmtutil-sys", "--all")
        assert {"tex/texmf-var/web2c/pdftex/pdflatex.fmt", "tex/texmf-var/web2c/xetex/xelatex.fmt",
                "tex/texmf-var/web2c/luahbtex/lualatex.fmt"} <= set(b.makes)


# ------------------------------------------------------------------ jailed real runs

# Whether this computer's pandoc has every language's patterns and the Type 1 fonts configured
# (its install.builds: Linux only).
CONFIGURED = sys.platform.startswith("linux")


# Returns: The text of the PDF at ``path`` (Poppler's pdftotext); with ``raw``, in the order it
#   is drawn, each line as set (its default joins a word hyphenated across lines).
def _pdf_text(path: Path, raw: bool = False) -> str:
    if not shutil.which("pdftotext"):
        pytest.skip("pdftotext (Poppler) is not installed here")
    return subprocess.run(["pdftotext", *(("-raw",) if raw else ()), str(path), "-"],
                          capture_output=True, text=True, check=True).stdout


def _pdf_fonts(path: Path) -> str:
    if not shutil.which("pdffonts"):
        pytest.skip("pdffonts (Poppler) is not installed here")
    return subprocess.run(["pdffonts", str(path)], capture_output=True, text=True,
                          check=True).stdout


# A box with no width breaks a word at every hyphenation point its language's patterns give.
GERMAN = r"""---
lang: de-DE
---

\parbox{0pt}{\hspace{0pt}Schifffahrtsgesellschaftskapitän}
"""
# German patterns' points (English's, which TinyTeX's formats alone hold, give "ge-sellschaft-
# skapitän").
GERMAN_SYLLABLES = ["Schiff-", "fahrts-", "ge-", "sell-", "schafts-", "ka-", "pi-", "tän"]


@pytest.mark.skipif(not _ready("pandoc"), reason="pandoc is not installed here, or no sandbox")
@pytest.mark.skipif(not CONFIGURED, reason="its languages are configured by a build, on Linux only")
@pytest.mark.parametrize("engine", ["pdflatex", "xelatex", "lualatex"])
def test_german_is_hyphenated_by_german_patterns_with_each_latex_engine(tmp_path, engine):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "de.md").write_text(GERMAN, encoding="utf-8")
    outcome, out, _asked = pandoc_run(ws, tmp_path, point_id="convert", inputs=_task(
        tmp_path, f"file: de.md\nto: pdf\npandoc: --pdf-engine={engine}\n"))
    assert outcome.status == "completed", outcome.detail
    lines = [line.strip() for line in _pdf_text(out / "converted" / "de.pdf", raw=True).splitlines()
             if line.strip() and not line.strip().isdigit()]
    assert lines == GERMAN_SYLLABLES, lines


@pytest.mark.skipif(not _ready("pandoc"), reason="pandoc is not installed here, or no sandbox")
@pytest.mark.skipif(not CONFIGURED, reason="its languages are configured by a build, on Linux only")
def test_greek_with_pdflatex_is_set_in_cbfonts_type1_fonts(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "el.md").write_text("---\nlang: el-GR\n---\n\nΚαλημέρα κόσμε, η γρήγορη αλεπού.\n", encoding="utf-8")
    outcome, out, _asked = pandoc_run(ws, tmp_path, point_id="convert", inputs=_task(
        tmp_path, "file: el.md\nto: pdf\n"))
    assert outcome.status == "completed", outcome.detail
    pdf = out / "converted" / "el.pdf"
    assert "Καλημέρα κόσμε, η γρήγορη αλεπού." in _pdf_text(pdf)
    fonts = _pdf_fonts(pdf)
    assert re.search(r"\+grmn1000\s+Type 1\s", fonts), fonts


@pytest.mark.skipif(not _ready("pandoc"), reason="pandoc is not installed here, or no sandbox")
@pytest.mark.skipif(not CONFIGURED, reason="its languages are configured by a build, on Linux only")
def test_russian_with_pdflatex_is_set_in_cm_super_and_its_text_extracts(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "ru.md").write_text("---\nlang: ru-RU\nfontenc: T2A\n---\n\n"
                              "Съешь же ещё этих мягких французских булок, да выпей чаю.\n", encoding="utf-8")
    outcome, out, _asked = pandoc_run(ws, tmp_path, point_id="convert", inputs=_task(
        tmp_path, "file: ru.md\nto: pdf\n"))
    assert outcome.status == "completed", outcome.detail
    pdf = out / "converted" / "ru.pdf"
    assert "Съешь же ещё этих мягких французских булок, да выпей чаю." in _pdf_text(pdf)
    fonts = _pdf_fonts(pdf)
    # cm-super's outline font, not one lh's METAFONT sources drew as a bitmap (Type 3).
    assert re.search(r"\+SFRM1000\s+Type 1\s", fonts) and "Type 3" not in fonts, fonts
