# tests/entries/test_anthropic_skills_pack.py
# Purpose: Checks Anthropic Skills' installation where it is installed, in the real jail its host
#   runs in (as any pack run's, offline): its Node finds the packages its skills say are
#   preinstalled, a Word file a docx script writes with them is turned into a PDF by the pinned
#   LibreOffice through the skill's own soffice.py and into a picture by pdftoppm, pandoc and
#   qpdf read the results, xlsx's own recalc.py computes a formula with LibreOffice, Tesseract
#   reads a word back, and webapp-testing's Playwright starts its pinned headless Chrome.
#   Its manifest's skills and pins are checked by tests/entries/test_new_skill_packs.py.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import subprocess

import pytest

from harness.entries import broker, install, registry
from harness.runtime import winsock_unix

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
        and install.platform_key() == "linux-x64"


@pytest.mark.skipif(not _ready(), reason="Anthropic Skills is not installed here (64-bit Linux), "
                                         "or no sandbox")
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
    office = skills / "docx" / "scripts" / "office" / "soffice.py"
    cmd = "; ".join([
        "node make.js",
        f"python3 {office} --headless --convert-to pdf berry.docx > lo.log 2>&1; echo lo=$?",
        "pdftoppm -png -r 60 berry.pdf page; echo ppm=$?",
        "pandoc -t plain berry.docx",
        "qpdf --check berry.pdf > /dev/null; echo qpdf=$?",
        "pdftoppm -png -r 200 -singlefile berry.pdf big && tesseract big.png - 2>/dev/null",
        f"python3 make_xlsx.py && python3 {skills / 'xlsx' / 'scripts' / 'recalc.py'} sum.xlsx",
        "python3 browser.py"])
    relay = winsock_unix.unix_bind(str(ptmp / "relay.sock"))
    b = broker.Broker(ptmp / "b.sock", private_tmp=ptmp, writable=[run])
    req = {"entry": "codex", "pack": "anthropic-skills", "proxy_socket": "/tmp/relay.sock",
           "plan": {"argv": ["/bin/sh", "-c", cmd], "env": {"HOME": str(ws), "TMPDIR": str(ws)},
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
    recalc, _end = json.JSONDecoder().raw_decode(out, out.index("{"))
    assert recalc.get("status") == "success", (recalc, why)
    assert "browser jailed" in out, why
    # Its skills' scripts ran from the read-only source and left it as pinned.
    assert e.source_refusal() == ""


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
    if found is not None and (found / "node" / "bin" / "node").is_file():
        # Node's own global folder ($PREFIX/lib/node) leads to them, inside the installation.
        link = found / install.NODE_GLOBAL
        assert link.is_symlink() and found.resolve() in link.resolve().parents
        assert (link / "docx" / "package.json").is_file()
