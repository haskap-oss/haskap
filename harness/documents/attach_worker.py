# harness/documents/attach_worker.py
# Purpose: Confined worker process that reads one attached file (PDF, text or picture) into page text and writes it as JSON.
# Used by: run as a subprocess (`python -m harness.documents.attach_worker ...`) by
#   harness.documents.attachments.extract; IMAGE_EDGE is read by harness.documents.attachments' comments only.
# Usage: python -m harness.documents.attach_worker IN OUT KIND MAX_PAGES MEMORY_MB OCR, where KIND
# is pdf, image or anything else (read as UTF-8 text) and OCR is 1 to allow OCR of PDF pages
# without a text layer. Started through harness.runtime.untrusted (kind ATTACHMENTS, no
# network), so it runs under Landlock with only its own directory writable, in its own
# process group, killed at the caller's time limit. It sets its own address-space limit
# before opening the file, so a hostile PDF that makes a parser allocate without bound
# raises MemoryError here instead of exhausting the machine. OUT lists every page with its
# text, how it was obtained (text layer or ocr) and, for a page that yielded nothing, why;
# no page is dropped. A picture is decoded here and nowhere else, with a pixel limit, and
# written beside OUT as normalised.png (flattened onto white, upright by its orientation
# tag, long edge at most IMAGE_EDGE pixels, no metadata): the only form of it a model is sent.

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


# Sets this process's address-space limit (RLIMIT_AS) to `mb` megabytes.
def _limit_memory(mb: int) -> None:
    if sys.platform == "win32":
        # Windows has no rlimits: a jail's job object holds its memory and processes
        # (windows_sandbox.Limits); CPU time and file size are not limited there.
        return
    import resource

    cap = mb * 1024 * 1024
    resource.setrlimit(resource.RLIMIT_AS, (cap, cap))


# Returns: A context manager giving a new folder in ``parent``, removed afterwards: tempfile's,
#   except on Windows, where CPython (3.12.4 on) makes it with a protected access list of its
#   own, which a program in an AppContainer may not make (tempfile then tries name after name);
#   there a folder of a fresh name that inherits ``parent``'s list, this jail's own.
def _scratch(parent: Path):
    if sys.platform != "win32":
        return tempfile.TemporaryDirectory(dir=parent)
    import contextlib
    import os
    import secrets

    @contextlib.contextmanager
    def made():
        work = Path(parent) / f".work-{secrets.token_hex(8)}"
        os.mkdir(work)
        try:
            yield str(work)
        finally:
            shutil.rmtree(work, ignore_errors=True)
    return made()


# Returns: The confined environment with credentials stripped (harness.runtime.run_env) and
#   one OCR thread.
def subprocess_env_for_ocr() -> dict[str, str]:
    from harness.runtime.run_env import subprocess_env
    return {**subprocess_env(), "OMP_THREAD_LIMIT": "1"}


# Renders page n (1-based) with pdftoppm at 200 dpi and reads it with tesseract.
# Returns: (text, note); text "" with a note when rendering or OCR failed.
# Side effects: Writes and removes a PNG in `work`.
# Errors: subprocess.TimeoutExpired past 120 s (render) or 180 s (OCR).
def _ocr_page(pdf: Path, n: int, work: Path) -> tuple[str, str]:
    stem = work / f"p{n}"
    r = subprocess.run(["pdftoppm", "-f", str(n), "-l", str(n), "-r", "200", "-png",
                        "-singlefile", str(pdf), str(stem)], capture_output=True, timeout=120,
                       check=False, env=subprocess_env_for_ocr())
    png = stem.with_suffix(".png")
    if r.returncode != 0 or not png.exists():
        return "", "no text extracted: the page could not be rendered for OCR"
    t = subprocess.run(["tesseract", str(png), "stdout"], capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=180, check=False, env=subprocess_env_for_ocr())
    png.unlink(missing_ok=True)
    if t.returncode != 0:
        return "", "no text extracted: OCR failed on this page"
    return t.stdout, ""


# Reads every page's text from its text layer or, when `ocr` is set and pdftoppm and tesseract
#   are installed, by OCR.
# Returns: {"page_count", "pages", "ocr_available"}; {"error"} for an unreadable or encrypted
#   file or one over max_pages (with page_count).
# Side effects: OCR work files go in a temporary folder beside `path`.
def read_pdf(path: Path, max_pages: int, ocr: bool) -> dict:
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError

    try:
        reader = PdfReader(str(path))
        if reader.is_encrypted and not reader.decrypt(""):
            return {"error": "the PDF is encrypted with a password"}
        count = len(reader.pages)
    except (PdfReadError, ValueError, OSError, KeyError) as exc:
        return {"error": f"the file is not a readable PDF ({type(exc).__name__})"}
    if count > max_pages:
        return {"error": f"the PDF has {count} pages; the limit is {max_pages}",
                "page_count": count}
    can_ocr = ocr and bool(shutil.which("pdftoppm")) and bool(shutil.which("tesseract"))
    pages = []
    with _scratch(path.parent) as work:
        for i, page in enumerate(reader.pages, start=1):
            try:
                text = page.extract_text() or ""
            except Exception as exc:  # noqa: BLE001 - a page, not the file
                text, note = "", f"no text extracted: the text layer could not be read ({type(exc).__name__})"
            else:
                note = ""
            if text.strip():
                pages.append({"n": i, "text": text, "method": "text", "state": "read"})
                continue
            if can_ocr:
                t, why = _ocr_page(path, i, Path(work))
                if t.strip():
                    pages.append({"n": i, "text": t, "method": "ocr", "state": "read"})
                    continue
                # Not proof the page is blank: OCR found nothing it could read.
                note = why or "no text extracted: no text layer, and OCR found none"
            elif not note:
                note = "no text extracted: no text layer, and OCR is not available here"
            pages.append({"n": i, "text": "", "method": "", "state": "unreadable", "note": note})
    return {"page_count": count, "pages": pages, "ocr_available": can_ocr}


# Returns: The file as one page of UTF-8 text, or {"error"} for binary or non-UTF-8 content.
def read_text(path: Path) -> dict:
    data = path.read_bytes()
    if b"\x00" in data:
        return {"error": "the file contains binary data, not text"}
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return {"error": "the file is not UTF-8 text"}
    return {"page_count": 1, "pages": [{"n": 1, "text": text, "method": "text", "state": "read"}],
            "ocr_available": False}


IMAGE_EDGE = 1568
# A decoded picture is width x height x 4 bytes: this and the address-space
# limit keep one upload from taking the machine.
MAX_PIXELS = 40_000_000


# Decodes the picture and writes the normalized PNG to `norm`.
# Returns: {"page_count": 1, "pages": [], "ocr_available": False, "image": {format, width,
#   height, frames, sent_width, sent_height}}, or {"error"} when it is over MAX_PIXELS,
#   unreadable, or Pillow is missing.
def read_image(path: Path, norm: Path) -> dict:
    try:
        from PIL import Image, ImageOps, UnidentifiedImageError
    except ImportError:
        return {"error": "pictures cannot be read here: Pillow is not installed"}
    Image.MAX_IMAGE_PIXELS = MAX_PIXELS
    try:
        with Image.open(path) as im:
            fmt = (im.format or "").lower()
            width, height = im.size
            frames = int(getattr(im, "n_frames", 1) or 1)
            if width * height > MAX_PIXELS:
                return {"error": f"the picture is {width} by {height} pixels; the limit is "
                                 f"{MAX_PIXELS // 1_000_000} million pixels"}
            im.load()
            upright = ImageOps.exif_transpose(im)
            rgba = upright.convert("RGBA")
        flat = Image.new("RGB", rgba.size, (255, 255, 255))
        flat.paste(rgba, mask=rgba.getchannel("A"))
        sent = flat
        if max(flat.size) > IMAGE_EDGE:
            k = IMAGE_EDGE / max(flat.size)
            sent = flat.resize((max(1, round(flat.width * k)), max(1, round(flat.height * k))),
                               Image.LANCZOS)
        sent.save(norm, format="PNG")
    except Image.DecompressionBombError:
        return {"error": f"the picture has more than {MAX_PIXELS // 1_000_000} million pixels"}
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError) as exc:
        return {"error": f"the file is not a readable picture ({type(exc).__name__})"}
    return {"page_count": 1, "pages": [], "ocr_available": False,
            "image": {"format": fmt, "width": width, "height": height, "frames": frames,
                      "sent_width": sent.width, "sent_height": sent.height}}


# Sets the memory limit, reads the file by KIND and writes the result JSON to OUT.
# Returns: 0; an unreadable file or a MemoryError is reported in OUT's "error".
# Errors: Any other exception propagates and no OUT is written.
def main(argv: list[str]) -> int:
    src, out, kind, max_pages, memory_mb, ocr = argv
    _limit_memory(int(memory_mb))
    try:
        result = (read_pdf(Path(src), int(max_pages), ocr == "1") if kind == "pdf"
                  else read_image(Path(src), Path(out).with_name("normalised.png"))
                  if kind == "image" else read_text(Path(src)))
    except MemoryError:
        result = {"error": f"reading the file needed more than {memory_mb} MB"}
    Path(out).write_text(json.dumps(result), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
