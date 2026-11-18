# tests/entries/test_ocrmypdf_adapter.py
# Purpose: Checks the OCRmyPDF entry ("Make a scanned PDF searchable"): its manifest and pins
#   (MPL-2.0; Tesseract and its libraries as Ubuntu's own packages by their archive's sha256;
#   English, orientation and 16 more languages' data at a pinned tessdata_fast commit; no
#   model, no command of its own), only installed languages accepted, every installed Python package open source;
#   and, where it is installed, the real broker and jail: a scanned page (a picture of words,
#   no text) made searchable, offline, its words read back; and made PDF/A-2b on request by its
#   internal backend, with no Ghostscript (the file declares and passes PDF/A).
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import importlib.util
import re
import shutil
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.entries import broker, install, registry, support
from tests.entries.test_pr_agent_adapter import OPEN


def _entry() -> registry.Entry:
    e = registry.get("ocrmypdf")
    assert e is not None, "ocrmypdf is not listed in adapters/index.yaml"
    return e


def _runner():
    spec = importlib.util.spec_from_file_location("haskap_test_ocrmypdf",
                                                  _entry().adapter_dir / "runner.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_its_manifest_and_pins():
    e = _entry()
    m = e.manifest
    assert m.upstream.commit == "3343116ba204c99c9fee762d538dc1b668711bfb"
    assert m.upstream.licence == "MPL-2.0" and e.source_refusal() == ""
    assert m.models.protocol == "none" and m.controls["risky_commands"] == "no-commands"
    assert m.install.release["linux-x64"].url.endswith("tesseract-ocr_5.5.0-1build1_amd64.deb")
    assert {Path(d.to).name for d in m.install.data} == {
        f"{lang}.traineddata" for lang in (
            "eng", "osd", "deu", "fra", "spa", "ita", "por", "nld", "pol", "rus", "ukr", "tur",
            "jpn", "chi_sim", "chi_tra", "kor", "ara", "hin")}
    assert support.refusal(m, "api_key") == "" and m.compute.machine is True


def test_only_an_installed_language_is_taken(tmp_path):
    r = _runner()
    data = r.tessdata(tmp_path)
    data.mkdir(parents=True)
    (data / "eng.traineddata").write_bytes(b"x")
    (data / "osd.traineddata").write_bytes(b"x")
    task = tmp_path / "task.md"

    def ctx(text):
        task.write_text(text)
        return SimpleNamespace(inputs={"task": task}, install_dir=tmp_path)

    assert r.language(ctx("")) == "eng"
    assert r.language(ctx("language: eng\n")) == "eng"
    with pytest.raises(ValueError, match="no language data for 'deu'"):
        r.language(ctx("language: deu\n"))
    (data / "deu.traineddata").write_bytes(b"x")
    assert r.language(ctx("language: deu+eng\n")) == "deu+eng"


def test_pdfa_is_asked_for_by_the_task_and_never_through_ghostscript(tmp_path, monkeypatch):
    r = _runner()
    task = tmp_path / "task.md"

    def kind(text):
        task.write_text(text)
        return r.output_type(SimpleNamespace(inputs={"task": task}))

    assert kind("") == "pdf" and kind("output: pdfa-2\n") == "pdfa-2"
    with pytest.raises(ValueError, match="no output type 'docx'"):
        kind("output: docx\n")
    monkeypatch.setattr(r, "pdf", lambda ctx: tmp_path / "scan.pdf")
    monkeypatch.setattr(r, "language", lambda ctx: "eng")
    monkeypatch.setattr(install, "interpreter_root", lambda p: None)
    task.write_text("output: pdfa\n")
    ctx = SimpleNamespace(inputs={"task": task}, install_dir=tmp_path, outputs_dir=tmp_path,
                          scratch=tmp_path, workspace=tmp_path, entry=_entry())
    argv = r.RUNNER.prepare(ctx).argv
    i = argv.index("--output-type")
    assert argv[i:i + 4] == ("--output-type", "pdfa", "--pdfa-backend", "internal")
    assert not any("ghostscript" in a for a in argv)


@pytest.mark.skipif(install.installed(registry.get("ocrmypdf")) is None,
                    reason="OCRmyPDF is not installed here")
def test_every_installed_package_is_open_source():
    site = next((install.installed(_entry()) / "venv" / "lib").glob("python3*/site-packages"))
    closed = [info.name for info in site.glob("*.dist-info")
              if not OPEN.search(" ".join(re.findall(
                  r"^(?:License-Expression|License|Classifier: License ::.*?)[: ]+(.*)$",
                  (info / "METADATA").read_text(errors="replace"), re.MULTILINE)))]
    assert closed == []


class _Checker:
    async def check(self, action, **kw):
        raise AssertionError("OCRmyPDF runs no command to check")


def _scan(path: Path) -> Path:
    from PIL import Image, ImageDraw, ImageFont

    page = Image.new("L", (1700, 2200), 255)
    draw = ImageDraw.Draw(page)
    font = ImageFont.load_default(size=90)
    draw.text((150, 300), "HASKAP BERRIES", fill=0, font=font)
    draw.text((150, 500), "ripen in early summer", fill=0, font=font)
    page.save(path, "PDF", resolution=200.0)
    return path


def _ready() -> bool:
    from tests.entries.test_run_entry import _bwrap_works

    return install.installed(registry.get("ocrmypdf")) is not None and _bwrap_works()


@pytest.mark.skipif(not _ready(), reason="OCRmyPDF or bubblewrap is missing")
def test_the_jail_makes_a_scanned_page_searchable(tmp_path):
    from harness.entries import run as entry_run
    from harness.runtime import proxy
    from harness.workflow import artifacts

    ws = tmp_path / "ws"
    ws.mkdir()
    scan = _scan(ws / "scan.pdf")
    out = tmp_path / "out"
    ptmp = Path(tempfile.mkdtemp(prefix="hxo-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    try:
        outcome = entry_run.run_entry(
            "ocrmypdf", "ocr", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=0, provider="", workspace=ws, outputs_dir=out,
            scratch=tmp_path / "scratch", inputs={}, connection="api_key", model="",
            checker=_Checker(), broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert outcome.status == "completed", outcome
    assert artifacts.check_file("pdf", out / "searchable.pdf") == ""
    text = (out / "text.txt").read_text().upper()
    assert "HASKAP" in text and "BERRIES" in text and "SUMMER" in text
    from pypdf import PdfReader

    assert "HASKAP" in PdfReader(str(out / "searchable.pdf")).pages[0].extract_text().upper()
    assert scan.stat().st_size > 0 and _entry().source_refusal() == ""


@pytest.mark.skipif(not _ready(), reason="OCRmyPDF or bubblewrap is missing")
def test_the_jail_reads_another_installed_language(tmp_path):
    from PIL import Image, ImageDraw, ImageFont

    from harness.entries import run as entry_run
    from harness.runtime import proxy

    ws = tmp_path / "ws"
    ws.mkdir()
    # A font with the German letters (Pillow's built-in one draws them as boxes).
    font = Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")
    if not font.is_file():
        pytest.skip("no DejaVu Sans to draw German letters with")
    page = Image.new("L", (1700, 2200), 255)
    ImageDraw.Draw(page).text((150, 300), "Größe und Qualität", fill=0,
                              font=ImageFont.truetype(str(font), 90))
    page.save(ws / "scan.pdf", "PDF", resolution=200.0)
    task = tmp_path / "task.md"
    task.write_text("language: deu\n")
    ptmp = Path(tempfile.mkdtemp(prefix="hxo-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    try:
        outcome = entry_run.run_entry(
            "ocrmypdf", "ocr", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=0, provider="", workspace=ws, outputs_dir=tmp_path / "out",
            scratch=tmp_path / "scratch", inputs={"task": task}, connection="api_key",
            model="", checker=_Checker(), broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert outcome.status == "completed", outcome
    text = (tmp_path / "out" / "text.txt").read_text()
    assert "Größe" in text and "Qualität" in text, text


@pytest.mark.skipif(not _ready(), reason="OCRmyPDF or bubblewrap is missing")
def test_the_jail_makes_a_searchable_pdfa_without_ghostscript(tmp_path):
    from harness.entries import run as entry_run
    from harness.runtime import proxy

    ws = tmp_path / "ws"
    ws.mkdir()
    _scan(ws / "scan.pdf")
    task = tmp_path / "task.md"
    task.write_text("output: pdfa-2\n")
    out = tmp_path / "out"
    ptmp = Path(tempfile.mkdtemp(prefix="hxo-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    try:
        outcome = entry_run.run_entry(
            "ocrmypdf", "ocr", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=0, provider="", workspace=ws, outputs_dir=out,
            scratch=tmp_path / "scratch", inputs={"task": task}, connection="api_key",
            model="", checker=_Checker(), broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert outcome.status == "completed", outcome
    from pypdf import PdfReader

    root = PdfReader(str(out / "searchable.pdf")).trailer["/Root"]
    xmp = root["/Metadata"].get_object().get_data().decode("utf-8", "replace")
    assert re.search(r"pdfaid:part(>|=\")2", xmp) and re.search(r"pdfaid:conformance(>|=\")B",
                                                                 xmp), xmp[:2000]
    assert "/OutputIntents" in root
    assert "HASKAP" in (out / "text.txt").read_text().upper()
