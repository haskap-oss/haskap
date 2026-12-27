# tests/entries/test_anthropic_skills_pack.py
# Purpose: Checks Anthropic Skills' installation where it is installed, in the real jail its host
#   runs in (as any pack run's, offline): its Node finds the packages its skills say are
#   preinstalled, a Word file a docx script writes with them is turned into a PDF by the pinned
#   LibreOffice through the skill's own soffice.py and into a picture by pdftoppm, pandoc and
#   qpdf read the results, xlsx's own recalc.py computes a formula with LibreOffice, Tesseract
#   reads a word back, and webapp-testing's Playwright starts its pinned headless Chrome; the
#   same commands on Linux and Windows.
#   Its manifest's skills and pins are checked by tests/entries/test_new_skill_packs.py.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import subprocess
import sys

import pytest

from harness.entries import broker, install, registry
from harness.runtime import winsock_unix
from tests.support.sources import assert_source

DOCX_JS = """
const fs = require('fs');
const { Document, Packer, Paragraph, TextRun } = require('docx');
require('pptxgenjs'); require('sharp'); require('pdf-lib'); require('jszip');
const doc = new Document({ sections: [{ children: [
  new Paragraph({ children: [new TextRun({ text: 'HASKAP BERRIES', size: 96, bold: true })] })]}]});
Packer.toBuffer(doc).then(b => { fs.writeFileSync('berry.docx', b); console.log('docx-ok'); });
"""
XLSX_PY = """
import openpyxl
wb = openpyxl.Workbook(); ws = wb.active
ws['A1'] = 2; ws['A2'] = 3; ws['A3'] = '=A1*A2'
wb.save('sum.xlsx')
"""
BROWSER_PY = """
from playwright.sync_api import sync_playwright
with sync_playwright() as p:
    b = p.chromium.launch(headless=True)
    page = b.new_page()
    page.set_content('<h1 id="t">jailed</h1>')
    print('browser', page.inner_text('#t'))
    b.close()
"""


def _ready() -> bool:
    from tests.entries.test_run_entry import _bwrap_works

    e = registry.get("anthropic-skills")
    return e is not None and install.installed(e) is not None and _bwrap_works() \
        and install.platform_key() in ("linux-x64", "windows-x64")


# Returns: The shell a pack's command runs in: /bin/sh, or on Windows the pinned BusyBox's sh
#   (a copy in ``into``, which the jail may read).
def _shell(into) -> list[str]:
    import shutil

    if sys.platform != "win32":
        return ["/bin/sh", "-c"]
    from harness.runtime import toolchains

    busybox = toolchains.busybox()
    if busybox is None:
        pytest.skip("BusyBox, the shell of commands on Windows, is not installed")
    return [str(shutil.copy2(busybox, into / busybox.name)), "sh", "-c"]


@pytest.mark.skipif(not _ready(), reason="Anthropic Skills is not installed here (64-bit Linux "
                                         "or Windows), or no sandbox")
def test_its_programs_and_packages_do_the_skills_work_in_the_jail(tmp_path):
    from harness.runtime.run_env import subprocess_env

    e = registry.get("anthropic-skills")
    skills = e.source_dir / "skills"
    run, ptmp = tmp_path / "run", tmp_path / "ptmp"
    ws = run / "ws"
    ws.mkdir(parents=True)
    ptmp.mkdir()
    (ws / "make.js").write_text(DOCX_JS, encoding="utf-8")
    (ws / "make_xlsx.py").write_text(XLSX_PY, encoding="utf-8")
    (ws / "browser.py").write_text(BROWSER_PY, encoding="utf-8")
    windows = sys.platform == "win32"
    # (On Windows each path as BusyBox's sh reads it, and Python by the name its skills give it
    # there: python, the pack's own, never another program beside a tool.)
    office = (skills / "docx" / "scripts" / "office" / "soffice.py").as_posix()
    recalc_py = (skills / "xlsx" / "scripts" / "recalc.py").as_posix()
    py = "python" if windows else "python3"
    cmd = "; ".join([
        "node make.js",
        f"{py} {office} --headless --convert-to pdf berry.docx > lo.log 2>&1; echo lo=$?",
        "pdftoppm -png -r 60 berry.pdf page; echo ppm=$?",
        "pandoc -t plain berry.docx",
        "qpdf --check berry.pdf > /dev/null; echo qpdf=$?",
        "pdftoppm -png -r 200 -singlefile berry.pdf big && tesseract big.png - 2>/dev/null",
        # Tesseract's own output settings: a PDF one can search, and words with their places.
        ("tesseract big.png found pdf tsv 2>/dev/null; pdftotext found.pdf - | tr a-z A-Z; "
         "grep -c . found.tsv"),
        f"{py} make_xlsx.py && {py} {recalc_py} sum.xlsx",
        f"{py} browser.py 2>&1; echo browser=$?"])
    relay = winsock_unix.unix_bind(str(ptmp / "relay.sock"))
    b = broker.Broker(ptmp / "b.sock", private_tmp=ptmp, writable=[run])
    req = {"entry": "codex", "pack": "anthropic-skills", "proxy_socket": "/tmp/relay.sock",
           "plan": {"argv": [*_shell(ws), cmd], "env": {"HOME": str(ws), "TMPDIR": str(ws)},
                    "chdir": str(ws), "ro": [str(skills / "docx"), str(skills / "xlsx")],
                    "rw": [str(ws)]}}
    argv, env, tok = b.command(req)
    try:
        proc = subprocess.run(argv, env={**subprocess_env(env, harness_tools=False), **tok},
                              capture_output=True, text=True, timeout=600, check=False)
    finally:
        relay.close()
    out = proc.stdout
    why = (out, proc.stderr[-3000:], (ws / "lo.log").read_text(encoding="utf-8") if (ws / "lo.log").exists()
           else "")
    assert "docx-ok" in out and "lo=0" in out and "ppm=0" in out, why
    assert (ws / "berry.pdf").read_bytes()[:5] == b"%PDF-" and list(ws.glob("page*.png")), why
    assert "HASKAP BERRIES" in out and "qpdf=0" in out, why
    assert "HASKAP" in out.split("qpdf=0", 1)[1], why             # Tesseract read it back
    assert (ws / "found.pdf").stat().st_size and (ws / "found.tsv").stat().st_size, why
    assert out.split("qpdf=0", 1)[1].count("HASKAP") >= 2, why    # and in the PDF it made
    recalc, _end = json.JSONDecoder().raw_decode(out, out.index("{"))
    assert recalc.get("status") == "success", (recalc, why)
    assert "browser jailed" in out, why
    # Its skills' scripts ran from the read-only source and left it as pinned.
    assert_source(e)


def test_its_node_packages_are_locked_and_found_from_anywhere():
    e = registry.get("anthropic-skills")
    m = e.manifest
    lock = json.loads((e.adapter_dir / m.install.node_packages).read_text(encoding="utf-8"))
    named = {k.removeprefix("node_modules/") for k in lock["packages"] if k}
    assert {"docx", "pptxgenjs", "react", "react-dom", "react-icons", "sharp", "pdf-lib",
            "pdfjs-dist", "jszip"} <= named
    assert all(v.get("integrity", "").startswith("sha512-")
               for k, v in lock["packages"].items() if k and not v.get("link"))
    found = install.installed(e)
    if found is not None and (found / install.PINNED_NODE).is_file() and sys.platform == "win32":
        # Windows makes no link: a copy of them in Node's global folder there.
        assert (found / install.NODE_GLOBAL / "docx" / "package.json").is_file()
    elif found is not None and (found / "node" / "bin" / "node").is_file():
        # Node's own global folder ($PREFIX/lib/node) leads to them, inside the installation.
        link = found / install.NODE_GLOBAL
        assert link.is_symlink() and found.resolve() in link.resolve().parents
        assert (link / "docx" / "package.json").is_file()


# Windows x64: each program's own Windows build (named .exe there), the same names as on Linux
# (LibreOffice's Windows Installer package unpacked, never installed); Tesseract taken out of its project's installer, never
# run, with the same pinned language data; and skill-creator not offered (its nested claude is
# no command a Windows jail can name).
def test_its_windows_builds_and_what_windows_leaves_out():
    m = registry.get("anthropic-skills").manifest
    assert "windows-x64" in m.compute.platforms
    lin, win = m.pack.platform_tools["linux-x64"], m.pack.platform_tools["windows-x64"]
    assert set(lin) == set(win) and win["soffice"] == "libreoffice/program/soffice.exe"
    assert all(v.endswith(".exe") for k, v in win.items() if k not in ("npm", "npx"))
    urls = [d.url for d in m.install.extra["windows-x64"]]
    assert any("win-x64.zip" in u for u in urls) and any("mingw64.zip" in u for u in urls)
    assert any("chrome-headless-shell-win64.zip" in u for u in urls)
    tess = next(d for d in m.install.extra["windows-x64"] if "tesseract-ocr-w64" in d.url)
    assert tess.unpack == "nsis" and "tessdata/*.traineddata" in tess.skip
    assert win["tesseract"] == f"{tess.to}/tesseract.exe"
    # Its language data the same pinned files as Linux's, where TESSDATA_PREFIX names them.
    data = [d for d in m.install.extra["windows-x64"] if d.url.endswith(".traineddata")]
    assert [d.sha256 for d in data] == [
        d.sha256 for d in m.install.extra["linux-x64"] if d.url.endswith(".traineddata")]
    assert m.pack.env_on("windows-x64")["TESSDATA_PREFIX"] == f"{{install}}/{tess.to}/tessdata"
    assert all(d.to.startswith(f"{tess.to}/tessdata/") for d in data)
    creator = next(s for s in m.pack.skills if s.name == "skill-creator")
    assert "windows-x64" not in creator.platforms
    assert all(not s.platforms for s in m.pack.skills if s.name != "skill-creator")


# Linux: qpdf, Poppler and Tesseract are conda-forge's on x86-64 and on arm64, as on a Mac, with
# every library they load beside them, so any Linux can run them; the other programs from the
# same releases built for each (LibreOffice's own, pandoc's, Node's and Playwright's Chrome).
def test_any_linux_has_every_program_with_its_libraries():
    m = registry.get("anthropic-skills").manifest
    arm, x64 = (m.install.extra[p] for p in ("linux-arm64", "linux-x64"))
    tools, theirs = (m.pack.platform_tools[p] for p in ("linux-arm64", "linux-x64"))
    assert tools == theirs
    own = {n for n, p in tools.items() if p.startswith("tools/bin/")}
    assert own == {"qpdf", "pdftoppm", "pdfimages", "pdftotext", "pdfinfo", "tesseract"}
    places = []
    for extra, conda in ((x64, "linux-64"), (arm, "linux-aarch64")):
        packages = [d for d in extra if d.to == "tools"]
        assert all(f"/conda-forge/{conda}/" in d.url and d.member for d in packages)
        placed = [f"tools/{o}" for d in packages for o in d.only]
        assert len(placed) == len(set(placed)) and {tools[n] for n in own} <= set(placed)
        # Tesseract's own output settings (pdf, hocr, tsv) beside its language data.
        assert "tools/share/tessdata/configs" in placed
        places.append([(d.to, d.unpack) for d in extra if d not in packages])
    assert places[0] == places[1]
    for plat in ("linux-x64", "linux-arm64"):
        env = m.pack.env_on(plat)
        assert env["FONTCONFIG_FILE"] == "/etc/fonts/fonts.conf"
        assert env["TESSDATA_PREFIX"] == "{install}/tools/share/tessdata"
    shared = [d.sha256 for d in x64 if d.url.endswith(".traineddata")]
    assert [d.sha256 for d in arm if d in x64] == shared
    assert all("arm64" in d.url or "aarch64" in d.url for d in arm if d.sha256 not in shared)


# The Macs: every program too, each for the Mac's own processor: LibreOffice's Mac build out of
# its disk image, started by its real path through this pack's own shim, and qpdf, Poppler and
# Tesseract from conda-forge, unpacked together so each finds its libraries beside it.
@pytest.mark.parametrize("plat,cpu,conda", [("darwin-arm64", "arm64", "osx-arm64"),
                                            ("darwin-x64", "x64", "osx-64")])
def test_a_mac_has_every_program_too(plat, cpu, conda):
    m = registry.get("anthropic-skills").manifest
    assert plat in m.compute.platforms
    tools, extra = m.pack.platform_tools[plat], m.install.extra[plat]
    assert set(tools) | {"soffice"} == set(m.pack.platform_tools["linux-x64"])
    assert m.pack.platform_adapter_tools[plat] == {"soffice": "shim/soffice"}
    office = next(d for d in extra if d.unpack == "dmg")
    assert (office.to, office.only) == ("libreoffice", ("LibreOffice.app",))
    env = m.pack.env_on(plat)
    assert env["LIBREOFFICE_APP"] == "{install}/libreoffice/LibreOffice.app"
    packages = [d for d in extra if d.member]
    assert packages and all(f"/conda-forge/{conda}/" in d.url and d.to == "tools"
                            and d.member == f"pkg-{d.url.rsplit('/', 1)[1][:-6]}.tar.zst"
                            for d in packages)
    placed = [f"tools/{o}" for d in packages for o in d.only]
    assert {p for p in tools.values() if p.startswith("tools/")} <= set(placed)
    assert "tools/etc/fonts" in placed                    # FONTCONFIG_FILE's folder
    assert "tools/share/tessdata/configs" in placed       # Tesseract's output settings
    assert any(f"mac-{cpu}.zip" in d.url for d in extra)  # Playwright's Chrome


# On a Mac `soffice` is a script that starts LibreOffice by its real path in the installation, for
# started through a link it looks for its files beside the link.
@pytest.mark.skipif(sys.platform == "win32", reason="the Mac's shim is a shell script")
def test_the_macs_soffice_starts_the_app_by_its_real_path(tmp_path):
    shim = registry.get("anthropic-skills").adapter_dir / "shim" / "soffice"
    app = tmp_path / "an install" / "LibreOffice.app"
    program = app / "Contents" / "MacOS" / "soffice"
    program.parent.mkdir(parents=True)
    program.write_text('#!/bin/sh\necho "$0 $*"\n', encoding="utf-8")
    program.chmod(0o755)
    link = tmp_path / "soffice"
    link.symlink_to(shim)
    out = subprocess.run([link, "--headless", "a b.docx"], capture_output=True, text=True,
                         env={"PATH": "/usr/bin:/bin", "LIBREOFFICE_APP": str(app)}, check=True)
    assert out.stdout.strip() == f"{program} --headless a b.docx"
