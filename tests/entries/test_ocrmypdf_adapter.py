# tests/entries/test_ocrmypdf_adapter.py
# Purpose: Checks the OCRmyPDF entry ("Make a scanned PDF searchable"): its manifest and pins
#   (MPL-2.0; Tesseract and its libraries, and its helper programs unpaper, jbig2enc, pngquant
#   and Ghostscript, as Ubuntu's own packages by their archive's sha256; English, orientation
#   and 16 more languages' data at a pinned tessdata_fast commit, every other one of that
#   commit an optional data set, as are RapidOCR's other models; no model service, no command
#   of its own), only languages it has data for accepted (each other one's data linked in
#   beside the installed), RapidOCR given a model folder of its bundled and fetched models,
#   PDF/A through its internal backend unless the task names Ghostscript's options, every
#   installed Python package open source; and, where it is installed, the real broker and
#   jail: a scanned page (a picture of words, no text) made searchable, offline, its words read
#   back; made PDF/A-2b on request by its internal backend, and by Ghostscript when asked;
#   images cleaned by unpaper and optimised by jbig2 and pngquant; pages drawn by Ghostscript;
#   and, where the data is here or its host reachable, a language fetched on request and the
#   RapidOCR engine.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import importlib.util
import os
import re
import shutil
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.entries import broker, install, registry, support
from harness.entries.contract import RunContext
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
    # Its helper programs: Ubuntu 26.04's own packages, into tools/, at permanent addresses
    # (Launchpad's librarian or the snapshot service: the archive drops superseded versions).
    tools = {Path(d.url).name.split("_")[0]: d for d in m.install.extra["linux-x64"]
             if d.to == "tools"}
    assert {"unpaper", "jbig2", "pngquant", "ghostscript", "libgs10", "libgs10-common",
            "fonts-urw-base35"} <= set(tools)
    hosts = ("https://launchpadlibrarian.net/", "https://snapshot.ubuntu.com/ubuntu/")
    assert all(d.url.startswith(hosts) and len(d.sha256) == 64
               and d.unpack == "deb" and d.size and d.only for d in tools.values())
    assert "10.06.0~dfsg-3ubuntu1.2" in tools["ghostscript"].url
    # No Resource/CMap: Ubuntu's is a link out of the package, to /var/lib/ghostscript.
    assert not any("CMap" in o for o in tools["libgs10-common"].only)
    # Every other tessdata_fast language and script, at the same commit, on request.
    sets = m.install.optional_data
    tess = {n: d for n, d in sets.items() if n.startswith("tessdata-")}
    assert len(tess) == 145
    assert {"tessdata-afr", "tessdata-ell", "tessdata-script-Latin"} <= set(tess)
    commit = "87416418657359cb625c412a48b6e1d6d41c29bd"
    assert all(len(d.files) == 1 and f"/tessdata_fast/raw/{commit}/" in d.files[0].url
               and d.files[0].to.endswith(".traineddata") for d in tess.values())
    assert not {f"tessdata-{c}" for c in ("eng", "osd", "deu", "hin")} & set(tess)
    # RapidOCR's orientation model (as OCRmyPDF pins it) and its other recognition models.
    assert sets["rapidocr-orientation"].files[0].sha256 == (
        "af9a0a4f317ff0709ce752067807f819cb15d883f8ecad89f28df1c6ee2d9c92")
    r = _runner()
    assert {f"rapidocr-{k}" for k in r.RAPIDOCR_MODELS.values()} <= set(sets)


def test_only_an_installed_language_is_taken(tmp_path):
    r = _runner()
    data = r.tessdata(tmp_path)
    data.mkdir(parents=True)
    (data / "eng.traineddata").write_bytes(b"x")
    (data / "osd.traineddata").write_bytes(b"x")
    task = tmp_path / "task.md"

    def ctx(text):
        task.write_text(text, encoding="utf-8")
        return SimpleNamespace(inputs={"task": task}, install_dir=tmp_path)

    assert r.language(ctx("")) == "eng"
    assert r.language(ctx("language: eng\n")) == "eng"
    with pytest.raises(ValueError, match="no language data for 'deu'"):
        r.language(ctx("language: deu\n"))
    (data / "deu.traineddata").write_bytes(b"x")
    assert r.language(ctx("language: deu+eng\n")) == "deu+eng"
    # With the entry: its optional sets too (fetched when the run starts), nothing else.
    task.write_text("language: afr+script/Latin+eng\n", encoding="utf-8")
    full = SimpleNamespace(inputs={"task": task}, install_dir=tmp_path, entry=_entry())
    assert r.language(full) == "afr+script/Latin+eng"
    task.write_text("language: xyz\n", encoding="utf-8")
    with pytest.raises(ValueError, match="no language data for 'xyz'.*145 more"):
        r.language(full)
    # RapidOCR checks its own languages.
    assert r.language(full, "rapidocr") == "xyz"


# A language not installed: a tessdata folder in the run's scratch, of links to the installed
# data and configs and to the fetched set's file; the installed folder when nothing is missing.
def test_another_language_is_linked_in_beside_the_installed(tmp_path, monkeypatch):
    r = _runner()
    data = r.tessdata(tmp_path / "inst")
    (data / "configs").mkdir(parents=True)
    (data / "eng.traineddata").write_bytes(b"e")
    store = tmp_path / "store"
    (store / "script").mkdir(parents=True)
    (store / "afr.traineddata").write_bytes(b"a")
    (store / "script" / "Latin.traineddata").write_bytes(b"l")
    asked = []
    monkeypatch.setattr(install, "optional_ready",
                        lambda entry, name: asked.append(name) or store)
    ctx = SimpleNamespace(install_dir=tmp_path / "inst", scratch=tmp_path / "s", entry=_entry())
    assert r.language_data(ctx, "eng") == (data, [])
    farm, folders = r.language_data(ctx, "afr+script/Latin+eng")
    assert farm == tmp_path / "s" / "tessdata" and folders == [store, store]
    assert asked == ["tessdata-afr", "tessdata-script-Latin"]
    assert (farm / "afr.traineddata").read_bytes() == b"a"
    assert (farm / "script" / "Latin.traineddata").read_bytes() == b"l"
    assert (farm / "eng.traineddata").resolve() == (data / "eng.traineddata").resolve()
    assert (farm / "configs").is_symlink()


# RapidOCR: its bundled models, the orientation model, and the recognition model a language
# needs (Cyrillic over East Slavic when both are named, as its plugin picks), in one folder
# it is given as --rapidocr-model-dir; Tesseract's language data is not fetched for it.
def test_rapidocr_gets_a_model_folder_of_its_pinned_models(tmp_path, monkeypatch):
    r = _runner()
    bundled = tmp_path / "inst" / "venv" / "lib" / "python3.12" / "site-packages" / "rapidocr"
    (bundled / "models").mkdir(parents=True)
    (bundled / "models" / "PP-OCRv6_rec_small.onnx").write_bytes(b"b")
    sets = {}

    def ready(entry, name):
        folder = tmp_path / "store" / name
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{name}.onnx").write_bytes(name.encode())
        sets[name] = folder
        return folder

    monkeypatch.setattr(install, "optional_ready", ready)
    ctx = SimpleNamespace(install_dir=tmp_path / "inst", scratch=tmp_path / "s", entry=_entry())
    farm, folders = r.rapidocr_models(ctx, "rus+bul+eng")
    assert list(sets) == ["rapidocr-orientation", "rapidocr-cyrillic"]
    assert sorted(p.name for p in farm.iterdir()) == [
        "PP-OCRv6_rec_small.onnx", "rapidocr-cyrillic.onnx", "rapidocr-orientation.onnx"]
    assert folders == list(sets.values())
    monkeypatch.setattr(install, "interpreter_root", lambda p: None)
    monkeypatch.setattr(r, "pdfs", lambda ctx: [(tmp_path / "scan.pdf", "scan.pdf")])
    task = tmp_path / "task.md"
    task.write_text("engine: rapidocr\nlanguage: kor\n", encoding="utf-8")
    run = SimpleNamespace(inputs={"task": task}, install_dir=tmp_path / "inst",
                          outputs_dir=tmp_path, scratch=tmp_path / "s", workspace=tmp_path,
                          entry=_entry())
    plan = r.RUNNER.prepare(run)
    argv = list(plan.argv)
    assert argv[argv.index("--ocr-engine") + 1] == "rapidocr"
    assert argv[argv.index("--rapidocr-model-dir") + 1] == str(tmp_path / "s" / "rapidocr-models")
    assert argv[argv.index("--language") + 1] == "kor" and "rapidocr-korean" in sets
    assert sets["rapidocr-korean"] in plan.ro
    task.write_text("engine: paddle\n", encoding="utf-8")
    with pytest.raises(ValueError, match="no OCR engine 'paddle'"):
        r.RUNNER.prepare(run)
    task.write_text("ocrmypdf: --rapidocr-model-dir /elsewhere\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Haskap sets"):
        r.RUNNER.prepare(run)


# PDF/A by its internal backend by default; by its own choice (auto: Ghostscript when needed)
# when the task names --pdfa-backend or a Ghostscript-only option.
def test_pdfa_is_internal_unless_the_task_names_ghostscript(tmp_path, monkeypatch):
    r = _runner()
    task = tmp_path / "task.md"

    def kind(text):
        task.write_text(text, encoding="utf-8")
        return r.output_type(SimpleNamespace(inputs={"task": task}))

    assert kind("") == "pdf" and kind("output: pdfa-2\n") == "pdfa-2"
    assert kind("output: auto\n") == "auto" and kind("output: none\n") == "none"
    with pytest.raises(ValueError, match="no output type 'docx'"):
        kind("output: docx\n")
    monkeypatch.setattr(r, "pdfs", lambda ctx: [(tmp_path / "scan.pdf", "scan.pdf")])
    monkeypatch.setattr(r, "language", lambda ctx, engine="tesseract": "eng")
    monkeypatch.setattr(r, "language_data", lambda ctx, lang: (tmp_path, []))
    monkeypatch.setattr(install, "interpreter_root", lambda p: None)
    task.write_text("output: pdfa\n", encoding="utf-8")
    ctx = SimpleNamespace(inputs={"task": task}, install_dir=tmp_path, outputs_dir=tmp_path,
                          scratch=tmp_path, workspace=tmp_path, entry=_entry())
    argv = r.RUNNER.prepare(ctx).argv
    i = argv.index("--output-type")
    assert argv[i:i + 4] == ("--output-type", "pdfa", "--pdfa-backend", "internal")
    assert not any("ghostscript" in a for a in argv)
    for line in ("ocrmypdf: --pdfa-backend ghostscript", "ocrmypdf: --pdfa-image-compression=jpeg",
                 "ocrmypdf: --color-conversion-strategy Gray"):
        task.write_text(f"output: pdfa\n{line}\n", encoding="utf-8")
        argv = r.RUNNER.prepare(ctx).argv
        assert argv.count("--pdfa-backend") == ("--pdfa-backend" in line), argv
        assert "internal" not in argv
    # No PDF: the text alone, its output the null device.
    task.write_text("output: none\n", encoding="utf-8")
    argv = r.RUNNER.prepare(ctx).argv
    assert argv[-1] == os.devnull and "--pdfa-backend" not in argv


@pytest.mark.skipif(install.installed(registry.get("ocrmypdf")) is None,
                    reason="OCRmyPDF is not installed here")
def test_every_installed_package_is_open_source():
    site = next((install.installed(_entry()) / "venv" / "lib").glob("python3*/site-packages"))
    closed = [info.name for info in site.glob("*.dist-info")
              if not OPEN.search(" ".join(re.findall(
                  r"^(?:License-Expression|License|Classifier: License ::.*?)[: ]+(.*)$",
                  (info / "METADATA").read_text(errors="replace", encoding="utf-8"), re.MULTILINE)))]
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
    from harness.entries import kinds as artifacts
    from harness.entries import run as entry_run
    from harness.runtime import proxy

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
    text = (out / "text.txt").read_text(encoding="utf-8").upper()
    assert "HASKAP" in text and "BERRIES" in text and "SUMMER" in text
    from pypdf import PdfReader

    assert "HASKAP" in PdfReader(str(out / "searchable.pdf")).pages[0].extract_text().upper()
    assert scan.stat().st_size > 0 and _entry().source_refusal() == ""


# Several PDFs: its command line once for each, every one made searchable with its text, and
# what each became in ocr.json.
@pytest.mark.skipif(not _ready(), reason="OCRmyPDF or bubblewrap is missing")
def test_the_jail_makes_several_pdfs_searchable(tmp_path):
    import json

    from harness.entries import run as entry_run
    from harness.runtime import proxy

    ws = tmp_path / "ws"
    (ws / "more").mkdir(parents=True)
    _scan(ws / "one.pdf")
    _scan(ws / "more" / "two.pdf")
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
    assert "2 of 2" in outcome.detail
    for rel in ("one", "more/two"):
        assert (out / "searchable" / f"{rel}.pdf").read_bytes().startswith(b"%PDF")
        assert "HASKAP" in (out / "text" / f"{rel}.txt").read_text(encoding="utf-8").upper()
    rows = json.loads((out / "ocr.json").read_text(encoding="utf-8"))["files"]
    assert [r["status"] for r in rows] == ["done", "done"]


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
    task.write_text("language: deu\n", encoding="utf-8")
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
    text = (tmp_path / "out" / "text.txt").read_text(encoding="utf-8")
    assert "Größe" in text and "Qualität" in text, text


@pytest.mark.skipif(not _ready(), reason="OCRmyPDF or bubblewrap is missing")
def test_the_jail_makes_a_searchable_pdfa_without_ghostscript(tmp_path):
    from harness.entries import run as entry_run
    from harness.runtime import proxy

    ws = tmp_path / "ws"
    ws.mkdir()
    _scan(ws / "scan.pdf")
    task = tmp_path / "task.md"
    task.write_text("output: pdfa-2\n", encoding="utf-8")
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
    assert "HASKAP" in (out / "text.txt").read_text(encoding="utf-8").upper()


def test_its_mode_and_its_own_options_come_from_the_task_and_an_image_is_taken(tmp_path):
    from adapters.ocrmypdf_adapter import runner

    e = _entry()
    inst = install.installed(e)
    if inst is None:
        pytest.skip("OCRmyPDF is not installed here")
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "page.png").write_bytes(b"\x89PNG")
    task = tmp_path / "task.md"
    task.write_text("mode: skip\nocrmypdf: --pages 1-2 --image-dpi 300 --title 'A/B'\n", encoding="utf-8")
    ctx = RunContext(entry=e, entry_point=e.manifest.entry_points[0], install_dir=inst,
                     workspace=ws, outputs_dir=tmp_path / "out", scratch=tmp_path / "s",
                     inputs={"task": task}, connection="api_key", model="", proxy_port=0,
                     proxy_token="")
    argv = list(runner.RUNNER.prepare(ctx).argv)
    assert argv[argv.index("--mode") + 1] == "skip"
    assert argv[-9:-2] == ["--pages", "1-2", "--image-dpi", "300", "--title", "A/B"][-7:] \
        or argv[argv.index("--pages"):argv.index("A/B") + 1] == [
            "--pages", "1-2", "--image-dpi", "300", "--title", "A/B"]
    assert argv[-2] == str(ws / "page.png")
    for line, why in (("mode: sometimes", "no mode"),
                      ("ocrmypdf: --sidecar x.txt", "Haskap sets"),
                      ("ocrmypdf: --plugin evil.py", "Haskap sets")):
        task.write_text(line + "\n", encoding="utf-8")
        with pytest.raises(ValueError, match=why):
            runner.RUNNER.prepare(ctx)


# A PDF that already has text: refused by its default mode, redone with "mode: force".
@pytest.mark.skipif(not _ready(), reason="OCRmyPDF or bubblewrap is missing")
def test_the_jail_redoes_a_pdf_with_text_when_the_task_says_force(tmp_path):
    from harness.entries import run as entry_run
    from harness.runtime import proxy

    first = tmp_path / "first"
    first.mkdir()
    _scan(first / "scan.pdf")
    ws = tmp_path / "ws"
    ws.mkdir()

    def run(where: Path, workspace: Path, task: str | None):
        inputs = {}
        if task is not None:
            (where / "task.md").write_text(task, encoding="utf-8")
            inputs["task"] = where / "task.md"
        ptmp = Path(tempfile.mkdtemp(prefix="hxo-", dir="/tmp"))
        b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp,
                          writable=[tmp_path]).start()
        try:
            return entry_run.run_entry(
                "ocrmypdf", "ocr", proxy_state=proxy.ProxyState({}, generations={}),
                proxy_port=0, provider="", workspace=workspace, outputs_dir=where / "out",
                scratch=where / "scratch", inputs=inputs, connection="api_key", model="",
                checker=_Checker(), broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
        finally:
            b.stop()
            shutil.rmtree(ptmp, ignore_errors=True)

    assert run(first, first, None).status == "completed"
    shutil.copy(first / "out" / "searchable.pdf", ws / "has-text.pdf")
    again = tmp_path / "again"
    again.mkdir()
    refused = run(again, ws, None)
    assert refused.status == "failed" and "mode: force" in refused.detail
    forced = tmp_path / "forced"
    forced.mkdir()
    done = run(forced, ws, "mode: force\n")
    assert done.status == "completed", done
    assert "HASKAP" in (forced / "out" / "text.txt").read_text(encoding="utf-8").upper()


# Returns: (the outcome, its outputs folder) of its ocr entry point run in the real broker and
#   jail on workspace ``ws``, with ``task`` as the task's text (none when None).
def _go(tmp_path: Path, ws: Path, task: str | None):
    from harness.entries import run as entry_run
    from harness.runtime import proxy

    inputs = {}
    if task is not None:
        (tmp_path / "task.md").write_text(task, encoding="utf-8")
        inputs["task"] = tmp_path / "task.md"
    out = tmp_path / "out"
    ptmp = Path(tempfile.mkdtemp(prefix="hxo-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    try:
        outcome = entry_run.run_entry(
            "ocrmypdf", "ocr", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=0, provider="", workspace=ws, outputs_dir=out,
            scratch=tmp_path / "scratch", inputs=inputs, connection="api_key", model="",
            checker=_Checker(), broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        shutil.rmtree(ptmp, ignore_errors=True)
    return outcome, out


# Returns: The (filter, colour space) of every image the PDF at ``path`` draws.
def _images(path: Path) -> list[tuple[str, str]]:
    from pypdf import PdfReader

    found = []
    for page in PdfReader(str(path)).pages:
        for obj in page["/Resources"]["/XObject"].values():
            image = obj.get_object()
            cs = image.get("/ColorSpace")
            cs = cs.get_object() if cs is not None else None
            found.append((str(image.get("/Filter")),
                          str(cs[0] if isinstance(cs, list) else cs)))
    return found


# Its optional steps' helper programs, the pinned ones from tools/: unpaper cleans each page
# (--clean, --clean-final: the run fails if it cannot), jbig2 re-encodes a black-and-white
# page as JBIG2 and pngquant a colour one to a palette (--optimize 3; without them it would
# leave both as they were).
@pytest.mark.skipif(not _ready(), reason="OCRmyPDF or bubblewrap is missing")
def test_the_jail_cleans_with_unpaper_and_optimises_with_jbig2_and_pngquant(tmp_path):
    from PIL import Image, ImageDraw, ImageFont

    ws = tmp_path / "ws"
    ws.mkdir()
    font = ImageFont.load_default(size=90)
    mono = Image.new("1", (1700, 2200), 1)
    ImageDraw.Draw(mono).text((150, 300), "HASKAP BERRIES", fill=0, font=font)
    mono.save(ws / "mono.png", dpi=(200, 200))
    colour = Image.new("RGB", (1700, 2200), (255, 255, 255))
    draw = ImageDraw.Draw(colour)
    draw.rectangle((150, 900, 1500, 1400), fill=(40, 90, 200))
    draw.text((150, 300), "HASKAP BERRIES", fill=(160, 20, 30), font=font)
    colour.save(ws / "colour.png", dpi=(200, 200))
    outcome, out = _go(tmp_path, ws, "ocrmypdf: --clean --clean-final --optimize 3\n")
    assert outcome.status == "completed", outcome
    assert "2 of 2" in outcome.detail
    for stem in ("mono", "colour"):
        assert "HASKAP" in (out / "text" / f"{stem}.txt").read_text(encoding="utf-8").upper()
    assert any("JBIG2Decode" in f for f, _cs in _images(out / "searchable" / "mono.pdf"))
    assert any("Indexed" in cs for _f, cs in _images(out / "searchable" / "colour.pdf"))


# Ghostscript (the pinned one, its resources, fonts and CMaps from tools/): PDF/A made by it
# when the task names one of its options (a colour page turned grey, which only it does; its
# internal backend refuses), its text layer kept (its CMap found), and pages drawn by it with
# --rasterizer ghostscript.
@pytest.mark.skipif(not _ready(), reason="OCRmyPDF or bubblewrap is missing")
def test_the_jail_makes_pdfa_and_draws_pages_with_ghostscript(tmp_path):
    from PIL import Image, ImageDraw, ImageFont
    from pypdf import PdfReader

    ws = tmp_path / "ws"
    ws.mkdir()
    colour = Image.new("RGB", (1700, 2200), (255, 255, 255))
    draw = ImageDraw.Draw(colour)
    draw.rectangle((150, 900, 1500, 1400), fill=(40, 90, 200))
    draw.text((150, 300), "HASKAP BERRIES", fill=(160, 20, 30),
              font=ImageFont.load_default(size=90))
    colour.save(ws / "scan.pdf", "PDF", resolution=200.0)
    outcome, out = _go(tmp_path, ws, "output: pdfa-2\nocrmypdf: --color-conversion-strategy "
                                     "Gray --rasterizer ghostscript\n")
    assert outcome.status == "completed", outcome
    reader = PdfReader(str(out / "searchable.pdf"))
    xmp = reader.trailer["/Root"]["/Metadata"].get_object().get_data().decode("utf-8", "replace")
    assert re.search(r"pdfaid:part(>|=\")2", xmp), xmp[:2000]
    assert all("Gray" in cs for _f, cs in _images(out / "searchable.pdf")), \
        _images(out / "searchable.pdf")
    assert "HASKAP" in reader.pages[0].extract_text().upper()
    assert "HASKAP" in (out / "text.txt").read_text(encoding="utf-8").upper()


# Returns: Whether optional data set ``name`` is here, or its hosts may be reached to fetch it
#   (the suite reaches only the hosts HASKAP_NETWORK_ALLOW names, tests/conftest.py).
def _fetchable(name: str, *hosts: str) -> bool:
    if install.optional_ready(_entry(), name) is not None:
        return True
    return all(h in os.environ.get("HASKAP_NETWORK_ALLOW", "") for h in hosts)


# A language not installed: its tessdata_fast file fetched once (or already here), linked in
# beside the installed ones, and read.
@pytest.mark.skipif(not _ready() or not _fetchable("tessdata-ell", "github.com",
                                                          "raw.githubusercontent.com"),
                    reason="OCRmyPDF, bubblewrap or Greek's data (github.com) is missing")
def test_the_jail_reads_a_language_fetched_on_request(tmp_path):
    from PIL import Image, ImageDraw, ImageFont

    font = Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")
    if not font.is_file():
        pytest.skip("no DejaVu Sans to draw Greek letters with")
    ws = tmp_path / "ws"
    ws.mkdir()
    page = Image.new("L", (1700, 2200), 255)
    ImageDraw.Draw(page).text((150, 300), "Καλημέρα κόσμε", fill=0,
                              font=ImageFont.truetype(str(font), 90))
    page.save(ws / "scan.pdf", "PDF", resolution=200.0)
    outcome, out = _go(tmp_path, ws, "language: ell\n")
    assert outcome.status == "completed", outcome
    text = (out / "text.txt").read_text(encoding="utf-8")
    assert "Καλημέρα" in text and "κόσμε" in text, text
    assert install.optional_ready(_entry(), "tessdata-ell") is not None


# Its RapidOCR engine: its bundled models and the pinned orientation model, in the jail with
# no network.
@pytest.mark.skipif(not _ready() or not _fetchable("rapidocr-orientation", "huggingface.co",
                                                          "cdn.hf.co"),
                    reason="OCRmyPDF, bubblewrap or RapidOCR's orientation model is missing")
def test_the_jail_reads_a_page_with_rapidocr(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    _scan(ws / "scan.pdf")
    outcome, out = _go(tmp_path, ws, "engine: rapidocr\n")
    assert outcome.status == "completed", outcome
    text = (out / "text.txt").read_text(encoding="utf-8").upper()
    assert "HASKAP" in text and "BERRIES" in text, text



# A language its bundled RapidOCR model does not read: Korean, by the recognition model the
# run fetched once (or found here) and linked into its model folder.
@pytest.mark.skipif(not _ready() or not _fetchable("rapidocr-korean", "www.modelscope.cn")
                    or not _fetchable("rapidocr-orientation", "huggingface.co", "cdn.hf.co"),
                    reason="OCRmyPDF, bubblewrap or RapidOCR's Korean model is missing")
def test_the_jail_reads_korean_with_rapidocr(tmp_path):
    from PIL import Image, ImageDraw, ImageFont

    font = Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc")
    if not font.is_file():
        pytest.skip("no Noto Sans CJK to draw Korean with")
    ws = tmp_path / "ws"
    ws.mkdir()
    page = Image.new("L", (1700, 2200), 255)
    ImageDraw.Draw(page).text((150, 300), "안녕하세요 세계", fill=0,
                              font=ImageFont.truetype(str(font), 90))
    page.save(ws / "scan.pdf", "PDF", resolution=200.0)
    outcome, out = _go(tmp_path, ws, "engine: rapidocr\nlanguage: kor\n")
    assert outcome.status == "completed", outcome
    text = (out / "text.txt").read_text(encoding="utf-8")
    assert "안녕하세요" in text, text
    models = tmp_path / "scratch" / "rapidocr-models"
    assert (models / "korean_PP-OCRv5_rec_mobile.onnx").is_symlink()

# A HEIC photo (its heic extra, pillow-heif, opens it), made by the installation's own Python.
@pytest.mark.skipif(not _ready(), reason="OCRmyPDF or bubblewrap is missing")
def test_the_jail_reads_a_heic_photo(tmp_path):
    import subprocess

    ws = tmp_path / "ws"
    ws.mkdir()
    python = install.installed(_entry()) / "venv" / "bin" / "python"
    subprocess.run([str(python), "-I", "-c", (
        "import sys, pillow_heif\n"
        "from PIL import Image, ImageDraw, ImageFont\n"
        "pillow_heif.register_heif_opener()\n"
        "im = Image.new('RGB', (1700, 2200), 'white')\n"
        "ImageDraw.Draw(im).text((150, 300), 'HASKAP BERRIES', fill='black',\n"
        "                        font=ImageFont.load_default(size=90))\n"
        "im.save(sys.argv[1], quality=90)\n"), str(ws / "photo.heic")], check=True)
    outcome, out = _go(tmp_path, ws, "ocrmypdf: --image-dpi 200\n")
    assert outcome.status == "completed", outcome
    assert "HASKAP" in (out / "text.txt").read_text(encoding="utf-8").upper()
    assert (out / "searchable.pdf").read_bytes().startswith(b"%PDF")


# "output: none": its text alone, no PDF written (its output the null device).
@pytest.mark.skipif(not _ready(), reason="OCRmyPDF or bubblewrap is missing")
def test_the_jail_reads_the_text_alone_when_asked_for_no_pdf(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    _scan(ws / "scan.pdf")
    outcome, out = _go(tmp_path, ws, "output: none\n")
    assert outcome.status == "completed", outcome
    assert "HASKAP" in (out / "text.txt").read_text(encoding="utf-8").upper()
    assert not (out / "searchable.pdf").exists()
