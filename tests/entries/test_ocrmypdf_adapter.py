# tests/entries/test_ocrmypdf_adapter.py
# Purpose: Checks the OCRmyPDF entry ("Make a scanned PDF searchable"): its manifest and pins
#   (MPL-2.0; Tesseract and its libraries, and its helper programs unpaper, jbig2enc, pngquant
#   and Ghostscript, pinned by sha256 with every library they load; English, orientation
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
#   RapidOCR engine. On Windows: MSYS2's unpaper (with FFmpeg and every DLL it loads), jbig2enc
#   and pngquant pinned side by side, each package once, every DLL one of them imports pinned
#   beside it or Windows' own, their folder on OCRmyPDF's PATH and read-only in the sandbox,
#   and a scanned PDF's specks cleaned away by unpaper there.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import importlib.util
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.entries import broker, install, registry, support
from harness.entries.contract import RunContext
from tests.entries.test_pr_agent_adapter import OPEN
from tests.support.sources import assert_source


def _entry() -> registry.Entry:
    e = registry.get("ocrmypdf")
    assert e is not None, "ocrmypdf is not listed in adapters/index.yaml"
    return e


# Returns: A font that draws the letters a test needs: ``linux`` where it is there, else on
#   Windows its own font ``windows`` (in %WINDIR%\Fonts), else None.
def _font(linux: str, windows: str) -> Path | None:
    if Path(linux).is_file():
        return Path(linux)
    found = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts" / windows
    return found if sys.platform == "win32" and found.is_file() else None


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
    assert m.upstream.licence == "MPL-2.0"
    assert_source(e)
    assert m.models.protocol == "none" and m.controls["risky_commands"] == "no-commands"
    assert "/conda-forge/linux-64/tesseract-5.5.6-" in m.install.release["linux-x64"].url
    assert {Path(d.to).name for d in m.install.data} == {
        f"{lang}.traineddata" for lang in (
            "eng", "osd", "deu", "fra", "spa", "ita", "por", "nld", "pol", "rus", "ukr", "tur",
            "jpn", "chi_sim", "chi_tra", "kor", "ara", "hin")}
    assert support.refusal(m, "api_key") == ""
    assert m.compute.machine is True
    # Its helper programs: conda-forge's packages, each with every library it loads beside it in
    # tools/, so they need none of the system's but glibc (any x86-64 Linux); and unpaper, built
    # from its release for glibc 2.28 and newer.
    x64 = [m.install.release["linux-x64"], *m.install.extra["linux-x64"]]
    tools = {d.url.rsplit("/", 1)[1].rsplit("-", 2)[0]: d for d in x64 if d.to == "tools"}
    assert {"tesseract", "jbig2enc", "pngquant", "ghostscript", "ffmpeg", "leptonica",
            "libstdcxx", "libgcc"} <= set(tools)
    assert all("/conda-forge/linux-64/" in d.url and len(d.sha256) == 64 and d.member and d.size
               and d.only for d in tools.values())
    placed = [o for d in tools.values() for o in d.only]
    assert len(placed) == len(set(placed)), "a file is unpacked from two packages"
    assert {"bin/tesseract", "bin/gs", "bin/jbig2", "bin/pngquant"} <= set(placed)
    assert m.install.programs["linux-x64"] == "tools/bin/tesseract"
    [unpaper] = m.install.builds["linux-x64"]
    assert unpaper.makes == ("tools/bin/unpaper",) and unpaper.toolchains == ("zig",)
    assert "x86_64-linux-gnu.2.28" in unpaper.steps[2]
    # Tesseract's own output settings beside the language data, as on every platform.
    configs = next(d for d in x64 if d.strip and "tesseract-5.5.6" in d.url)
    assert configs.to == "tesseract/usr/share/tesseract-ocr/5"
    assert "share/tessdata/configs" in configs.only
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
    # On Windows x64: the Tesseract project's own Windows installer and Artifex's Ghostscript
    # installer, each unpacked by the pinned 7-Zip in Windows' sandbox, never run; Tesseract's
    # files where the language data lands.
    win = m.install.release["windows-x64"]
    assert win.unpack == "nsis" and win.url.startswith(
        "https://github.com/tesseract-ocr/tesseract/releases/download/5.5.0/")
    assert win.to == "tesseract/usr/share/tesseract-ocr/5" and win.size
    assert m.install.programs["windows-x64"] == win.to + "/tesseract.exe"
    [gs, *msys2] = m.install.extra["windows-x64"]
    assert (gs.unpack, gs.to) == ("nsis", "tools/gs")
    assert gs.url.startswith("https://github.com/ArtifexSoftware/ghostpdl-downloads/")
    # And MSYS2's jbig2enc and pngquant with the libraries they load: only their DLLs and the
    # two programs, side by side in tools/msys2, each package's licence files kept, from its
    # permanent package addresses.
    assert all(d.unpack == "tar.zst" and d.to == "tools/msys2" and d.strip == 2 and d.size
               and len(d.sha256) == 64 and d.url.startswith("https://repo.msys2.org/mingw/ucrt64/")
               and d.only and all((o.startswith("ucrt64/bin/") and o.endswith((".dll", ".exe")))
                                  or o.startswith("ucrt64/share/licenses/") for o in d.only)
               for d in msys2)
    programs = {o for d in msys2 for o in d.only if o.endswith(".exe")}
    assert programs == {"ucrt64/bin/jbig2.exe", "ucrt64/bin/pngquant.exe",
                        "ucrt64/bin/unpaper.exe"}
    assert m.platforms == ("linux-x64", "linux-arm64", "windows-x64")


# On Linux arm64 every program is Debian 13's, with every library it loads beside it (so a Mac's
# Linux VM, which has few of its own, can run it): one library folder, each file from one package
# only, at the snapshot service's permanent addresses, and the same fonts and CMaps as on x86-64.
def test_linux_arm64_has_its_programs_and_every_library_they_load():
    m = _entry().manifest
    tesseract, extra = m.install.release["linux-arm64"], m.install.extra["linux-arm64"]
    assert tesseract.url.endswith("/tesseract-ocr_5.5.0-1+b1_arm64.deb")
    assert tesseract.to == "tesseract" and "linux-arm64" not in m.install.programs
    debian = [d for d in extra if "debian" in d.url]
    assert all(d.url.startswith("https://snapshot.debian.org/archive/debian/2026")
               and d.unpack == "deb" and d.to == "tools" and d.size and len(d.sha256) == 64
               and d.only for d in [*debian]) and "amd64" not in "".join(d.url for d in extra)
    files = [o for d in debian for o in d.only if o.startswith(("usr/bin/", "usr/lib/"))]
    assert len(files) == len(set(files)), "a file is unpacked from two packages"
    assert {o for o in files if o.startswith("usr/bin/")} == {
        f"usr/bin/{p}" for p in ("gs", "jbig2", "pngquant", "unpaper")}
    libs = {o.rsplit("/", 1)[1] for o in files if o.startswith("usr/lib/aarch64-linux-gnu/")}
    assert {"libtesseract.so.5", "libgs.so.10", "libavcodec.so.61", "libpango-1.0.so.0",
            "libarchive.so.13", "libpng16.so.16"} <= libs
    # glibc and GCC's runtime stay the computer's.
    assert not {"libc.so.6", "libm.so.6", "libstdc++.so.6", "libgcc_s.so.1"} & libs
    assert {d.url.rsplit("/", 1)[1].split("_")[0] for d in extra if "debian" not in d.url} == {
        "fonts-urw-base35", "poppler-data"}


# Returns: {package name: its download} of the manifest's MSYS2 packages, by their file names
#   (mingw-w64-ucrt-x86_64-<name>-<version>-<release>-any.pkg.tar.zst).
def _msys2_packages() -> dict:
    found = {}
    for d in _entry().manifest.install.extra["windows-x64"]:
        got = re.fullmatch(r"https://repo\.msys2\.org/mingw/ucrt64/mingw-w64-ucrt-x86_64-"
                           r"(.+)-([^-]+)-(\d+)-any\.pkg\.tar\.zst", d.url)
        if got:
            assert got.group(1) not in found, f"{got.group(1)} is pinned twice"
            found[got.group(1)] = d
    return found


# unpaper on Windows (--clean, --clean-final): MSYS2's package of it and of the FFmpeg it reads
# and writes pages with, each by its sha256 and size, unpacked beside jbig2 and pngquant; each
# package once, each DLL from one package only, and no FFmpeg program (ffmpeg.exe, ffplay.exe)
# or library unpaper does not load.
def test_unpaper_and_its_ffmpeg_are_pinned_for_windows():
    pkgs = _msys2_packages()
    assert pkgs["unpaper"].url.endswith("/mingw-w64-ucrt-x86_64-unpaper-7.0.0-3-any.pkg.tar.zst")
    assert pkgs["unpaper"].only == ("ucrt64/bin/unpaper.exe",)
    ffmpeg = pkgs["ffmpeg"]
    assert "-ffmpeg-9.1-" in ffmpeg.url
    assert set(ffmpeg.only) == {f"ucrt64/bin/{n}.dll" for n in (
        "avcodec-63", "avformat-63", "avutil-61", "swresample-7")}
    # Its codecs' and protocols' libraries too, and the earlier ones' kept.
    assert {"aom", "dav1d", "x265", "libx264", "gnutls", "librsvg", "glib2", "zlib", "libpng",
            "jbig2enc", "pngquant", "leptonica"} <= set(pkgs)
    files = [o.rsplit("/", 1)[1].lower() for d in pkgs.values() for o in d.only
             if o.startswith("ucrt64/bin/")]
    assert len(files) == len(set(files)), "a DLL is unpacked from two packages"
    assert not {"ffmpeg.exe", "ffplay.exe", "ffprobe.exe", "avfilter-12.dll"} & set(files)
    assert all(len(d.sha256) == 64 and d.size > 0 for d in pkgs.values())
    assert len(pkgs) == 81


# Returns: The names of the DLLs the PE image ``data`` (a program or a DLL) imports, from its
#   import table and its delay-load import table; read, never run.
def _pe_imports(data: bytes) -> set[str]:
    import struct

    pe = struct.unpack_from("<I", data, 0x3C)[0]
    assert data[pe:pe + 4] == b"PE\0\0"
    sections = struct.unpack_from("<H", data, pe + 6)[0]
    optional = pe + 24
    directories = optional + (112 if struct.unpack_from("<H", data, optional)[0] == 0x20B else 96)
    table = optional + struct.unpack_from("<H", data, pe + 20)[0]
    spans = [struct.unpack_from("<IIII", data, table + 40 * i + 8) for i in range(sections)]

    def at(rva: int) -> int:
        for size, va, raw_size, raw in spans:
            if va <= rva < va + max(size, raw_size):
                return rva - va + raw
        raise ValueError(f"RVA {rva:#x} is in no section")

    names = set()
    for index, step, name_at in ((1, 20, 12), (13, 32, 4)):
        rva = struct.unpack_from("<I", data, directories + 8 * index)[0]
        o = at(rva) if rva else None
        while o is not None and any(data[o:o + step]):
            start = at(struct.unpack_from("<I", data, o + name_at)[0])
            names.add(data[start:data.index(b"\0", start)].decode("ascii"))
            o += step
    return names


# Where it is installed on Windows: every DLL that unpaper, jbig2 or pngquant loads, and every
# DLL those load, is one pinned beside them or Windows' own (System32, or an API set), so each
# starts with nothing missing; read from their import tables, nothing run.
@pytest.mark.skipif(sys.platform != "win32" or install.installed(registry.get("ocrmypdf")) is None,
                    reason="OCRmyPDF is not installed here on Windows")
def test_every_dll_the_windows_helpers_load_is_pinned_beside_them():
    folder = install.installed(_entry()) / "tools" / "msys2"
    here = {p.name.lower(): p for p in folder.iterdir() if p.suffix.lower() in (".dll", ".exe")}
    system = Path(os.environ.get("SYSTEMROOT", r"C:\Windows")) / "System32"
    todo, seen, missing = ["unpaper.exe", "jbig2.exe", "pngquant.exe"], set(), set()
    while todo:
        name = todo.pop()
        if name in seen:
            continue
        seen.add(name)
        for dll in _pe_imports(here[name].read_bytes()):
            if dll.lower() in here:
                todo.append(dll.lower())
            elif not (dll.lower().startswith(("api-ms-win-", "ext-ms-win-"))
                      or (system / dll).is_file()):
                missing.add(dll)
    assert missing == set()
    assert {"avcodec-63.dll", "avformat-63.dll", "avutil-61.dll"} <= seen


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
    if sys.platform == "win32":
        # (A copy on Windows, where a symbolic link needs an administrator.)
        assert (farm / "eng.traineddata").read_bytes() == b"e"
    else:
        assert (farm / "eng.traineddata").resolve() == (data / "eng.traineddata").resolve()
    # (A junction on Windows, where a link needs an administrator.)
    assert (farm / "configs").is_symlink() or (farm / "configs").is_junction()


# RapidOCR: its bundled models, the orientation model, and the recognition model a language
# needs (Cyrillic over East Slavic when both are named, as its plugin picks), in one folder
# it is given as --rapidocr-model-dir; Tesseract's language data is not fetched for it.
def test_rapidocr_gets_a_model_folder_of_its_pinned_models(tmp_path, monkeypatch):
    r = _runner()
    site = ("Lib/site-packages" if sys.platform == "win32"
            else "lib/python3.12/site-packages")
    bundled = tmp_path / "inst" / "venv" / site / "rapidocr"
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


# A word or pattern list named by a relative path is resolved to the working copy (OCRmyPDF
# runs from the scratch), in either form; one outside the working copy is refused.
def test_a_word_or_pattern_list_is_resolved_to_the_working_copy(tmp_path):
    r = _runner()
    ws = tmp_path / "ws"
    (ws / "d").mkdir(parents=True)
    assert r.resolve_files(["--user-words", "d/words.txt", "--clean"], ws) == [
        "--user-words", str(ws / "d" / "words.txt"), "--clean"]
    assert r.resolve_files(["--user-patterns=pat.txt"], ws) == [
        f"--user-patterns={ws / 'pat.txt'}"]
    with pytest.raises(ValueError, match="in the working copy"):
        r.resolve_files(["--user-words", "../etc/words.txt"], ws)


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
    # No PDF: the text alone, its output the null device (on Windows "-", runner.NO_PDF).
    task.write_text("output: none\n", encoding="utf-8")
    argv = r.RUNNER.prepare(ctx).argv
    assert argv[-1] == ("-" if sys.platform == "win32" else os.devnull)
    assert "--pdfa-backend" not in argv


# On x86-64 Linux its programs are conda-forge's in tools/bin, which find their libraries beside
# them: no library path is set (a system program they start keeps the system's own), and
# Ghostscript looks through the system's fonts for one a PDF names but does not carry.
def test_its_linux_programs_need_no_library_path(tmp_path, monkeypatch):
    r = _runner()
    task = tmp_path / "task.md"
    task.write_text("ocrmypdf: --clean\n", encoding="utf-8")
    inst = tmp_path / "inst"
    (inst / "tools" / "bin").mkdir(parents=True)
    (inst / "tools" / "bin" / "gs").write_text("", encoding="utf-8")
    monkeypatch.setattr(r, "pdfs", lambda ctx: [(tmp_path / "scan.pdf", "scan.pdf")])
    monkeypatch.setattr(r, "language", lambda ctx, engine="tesseract": "eng")
    monkeypatch.setattr(r, "language_data", lambda ctx, lang: (tmp_path, []))
    monkeypatch.setattr(install, "interpreter_root", lambda p: None)
    monkeypatch.setattr(sys, "platform", "linux")
    ctx = SimpleNamespace(inputs={"task": task}, install_dir=inst, outputs_dir=tmp_path / "out",
                          scratch=tmp_path / "scratch", workspace=tmp_path, entry=_entry())
    env = r.RUNNER.prepare(ctx).env
    assert env["PATH"] == f"{inst / 'tools' / 'bin'}:/usr/bin:/bin"
    assert "LD_LIBRARY_PATH" not in env and env["GS_FONTPATH"] == "/usr/share/fonts"
    assert "GS_LIB" not in env


# On Windows its helper programs are found on its PATH: Tesseract's folder, Ghostscript's, then
# the one folder of MSYS2's unpaper, jbig2 and pngquant (their DLLs beside them), then Windows'
# own; that folder is in the installation, which the sandbox may only read.
def test_its_windows_path_finds_unpaper_jbig2_and_pngquant(tmp_path, monkeypatch):
    r = _runner()
    task = tmp_path / "task.md"
    task.write_text("ocrmypdf: --clean --clean-final\n", encoding="utf-8")
    inst = tmp_path / "inst"
    monkeypatch.setattr(r, "pdfs", lambda ctx: [(tmp_path / "scan.pdf", "scan.pdf")])
    monkeypatch.setattr(r, "language", lambda ctx, engine="tesseract": "eng")
    monkeypatch.setattr(r, "language_data", lambda ctx, lang: (tmp_path, []))
    monkeypatch.setattr(install, "interpreter_root", lambda p: None)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setenv("SYSTEMROOT", "C:\\Windows")
    ctx = SimpleNamespace(inputs={"task": task}, install_dir=inst, outputs_dir=tmp_path / "out",
                          scratch=tmp_path / "scratch", workspace=tmp_path, entry=_entry())
    plan = r.RUNNER.prepare(ctx)
    tools = inst / "tools"
    assert plan.env["PATH"] == os.pathsep.join([
        str(r.tessdata(inst).parent), str(tools / "gs" / "bin"), str(tools / "msys2"),
        os.path.join("C:\\Windows", "System32")])
    assert "LD_LIBRARY_PATH" not in plan.env
    assert inst in plan.ro and not any(inst.is_relative_to(w) for w in plan.rw)
    i = plan.argv.index("--clean")
    assert plan.argv[i:i + 2] == ("--clean", "--clean-final")


@pytest.mark.skipif(install.installed(registry.get("ocrmypdf")) is None,
                    reason="OCRmyPDF is not installed here")
def test_every_installed_package_is_open_source():
    site = install.venv_site_packages(install.installed(_entry()) / "venv")[0]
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
    assert scan.stat().st_size > 0
    assert_source(_entry())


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
    font = _font("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "arial.ttf")
    if font is None:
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


# OCRmyPDF straightens pages by default, but strip mode removes the text layer without
# rasterizing and refuses --rotate-pages/--deskew, and the task may set its own: so neither is
# forced then (a bug before: strip mode always failed, and the person could not turn them off).
def test_strip_mode_and_a_persons_own_rotation_drop_the_forced_straightening(tmp_path):
    from adapters.ocrmypdf_adapter import runner

    e = _entry()
    inst = install.installed(e)
    if inst is None:
        pytest.skip("OCRmyPDF is not installed here")
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "scan.pdf").write_bytes(b"%PDF-1.4")

    def argv_for(task_text):
        task = tmp_path / "task.md"
        task.write_text(task_text)
        ctx = RunContext(entry=e, entry_point=e.manifest.entry_points[0], install_dir=inst,
                         workspace=ws, outputs_dir=tmp_path / "out", scratch=tmp_path / "s",
                         inputs={"task": task}, connection="api_key", model="", proxy_port=0,
                         proxy_token="")
        return list(runner.RUNNER.prepare(ctx).argv)

    # By default it straightens.
    base = argv_for("")
    assert "--rotate-pages" in base and "--deskew" in base
    # strip mode: neither is forced (OCRmyPDF would refuse them), and the mode still reaches it.
    strip = argv_for("mode: strip\n")
    assert "--rotate-pages" not in strip and "--deskew" not in strip
    assert strip[strip.index("--mode") + 1] == "strip"
    # The task's own rotation wins, not forced twice.
    own = argv_for("ocrmypdf: --rotate-pages --rotate-pages-threshold 8\n")
    assert own.count("--rotate-pages") == 1 and "--deskew" not in own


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
# leave both as they were). On Windows all three are MSYS2's.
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


# Returns: The one picture PDF page ``page`` draws, as a Pillow image. A Flate stream with PNG
#   predictors (as OCRmyPDF writes a cleaned black-and-white page) is a PNG's own image data, so
#   it is read as one: pypdf reads a 1-bit one of those wrongly.
def _page_image(page):
    import io
    import struct
    import zlib

    from PIL import Image

    [xobject] = [o.get_object() for o in page["/Resources"]["/XObject"].values()
                 if o.get_object()["/Subtype"] == "/Image"]
    parms = xobject.get("/DecodeParms") or {}
    if xobject.get("/Filter") != "/FlateDecode" or parms.get("/Predictor", 1) < 10 \
            or xobject["/ColorSpace"] != "/DeviceGray":
        return next(iter(page.images)).image

    def chunk(kind: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data)))

    header = struct.pack(">IIBBBBB", xobject["/Width"], xobject["/Height"],
                         xobject["/BitsPerComponent"], 0, 0, 0, 0)
    png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", xobject._data)
           + chunk(b"IEND", b""))
    return Image.open(io.BytesIO(png))


# --clean-final on a scanned PDF: unpaper (on Windows MSYS2's, with its FFmpeg, in the
# sandbox) cleans the page, its noise filter taking away specks of dirt, and that cleaned page
# is the one the PDF keeps, its words still read.
@pytest.mark.skipif(not _ready(), reason="OCRmyPDF or its sandbox is missing")
def test_the_jail_cleans_a_scanned_pdf_with_unpaper(tmp_path):
    from PIL import Image, ImageDraw, ImageFont
    from pypdf import PdfReader

    ws = tmp_path / "ws"
    ws.mkdir()
    # (Black and white, kept losslessly: no JPEG blur around a speck.)
    page = Image.new("1", (1700, 2200), 1)
    draw = ImageDraw.Draw(page)
    draw.text((150, 300), "HASKAP BERRIES", fill=0, font=ImageFont.load_default(size=90))
    # Specks of dirt, each a 2 by 2 dot (unpaper's noise filter takes clusters of up to 4 dark
    # pixels), well away from the words.
    specks = [(200 + 60 * i, 1200 + 45 * (i % 7)) for i in range(20)]
    for x, y in specks:
        draw.rectangle((x, y, x + 1, y + 1), fill=0)
    page.save(ws / "scan.pdf", "PDF", resolution=200.0)

    # Returns: How many dark pixels the PDF at ``path`` has where the specks were drawn.
    def dirt(path: Path) -> int:
        image = _page_image(PdfReader(str(path)).pages[0]).convert("L")
        scale = image.width / 1700
        box = [round(v * scale) for v in (180, 1180, 1460, 1520)]
        return sum(1 for v in image.crop(box).tobytes() if v < 128)

    assert dirt(ws / "scan.pdf") >= 4 * len(specks)
    # (--optimize 0: the cleaned page kept as it is, not made JBIG2, which pypdf cannot read.)
    outcome, out = _go(tmp_path, ws, "ocrmypdf: --clean --clean-final --optimize 0\n")
    assert outcome.status == "completed", outcome
    assert dirt(out / "searchable.pdf") < len(specks)
    assert "HASKAP" in (out / "text.txt").read_text(encoding="utf-8").upper()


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

    font = _font("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "arial.ttf")
    if font is None:
        pytest.skip("no DejaVu Sans to draw Greek letters with")
    ws = tmp_path / "ws"
    ws.mkdir()
    page = Image.new("L", (1700, 2200), 255)
    ImageDraw.Draw(page).text((150, 300), "Καλημέρα κόσμε", fill=0,
                              font=ImageFont.truetype(str(font), 90))
    page.save(ws / "scan.pdf", "PDF", resolution=200.0)
    outcome, out = _go(tmp_path, ws, "language: ell\n")
    assert outcome.status == "completed", outcome
    # (Compared as compatibility-equal letters: drawn in Windows' Arial, its μ is read as the
    # micro sign µ, the same letter.)
    import unicodedata

    text = unicodedata.normalize("NFKC", (out / "text.txt").read_text(encoding="utf-8"))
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

    font = _font("/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc", "malgun.ttf")
    if font is None:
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
    # (A copy on Windows, where a link needs an administrator.)
    assert (models / "korean_PP-OCRv5_rec_mobile.onnx").is_symlink() or (
        sys.platform == "win32" and (models / "korean_PP-OCRv5_rec_mobile.onnx").is_file())

# A HEIC photo (its heic extra, pillow-heif, opens it), made by the installation's own Python.
@pytest.mark.skipif(not _ready(), reason="OCRmyPDF or bubblewrap is missing")
def test_the_jail_reads_a_heic_photo(tmp_path):
    import subprocess

    ws = tmp_path / "ws"
    ws.mkdir()
    python = install.venv_python(install.installed(_entry()) / "venv")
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
