# harness/writing/latex.py
# Purpose: Compiles local LaTeX sources offline with SyncTeX and checks figure and numeric provenance.
# Used by: harness.loop.engine's declared latex check and Author acceptance tests.

from __future__ import annotations

import gzip
import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from harness.runtime.run_env import subprocess_env
from harness.writing import runtime


class RenderError(ValueError):
    pass


_NUMBER = re.compile(r"(?<![A-Za-z\\])(?:\d+\.\d+|\d+)(?![A-Za-z])")
_FIGURE = re.compile(r"\\includegraphics(?:\[[^]]*\])?\{([^}]+)\}")
_SECTION = re.compile(r"\\(section|subsection|caption)\*?\{([^}]+)\}")
_IGNORE_NUMBERS = ("documentclass", "usepackage", "includegraphics", "bibliography", "citation")


def _values(recorded) -> set[float]:
    out = set()
    if isinstance(recorded, dict):
        for value in recorded.values():
            out |= _values(value)
    elif isinstance(recorded, list | tuple):
        for value in recorded:
            out |= _values(value)
    elif isinstance(recorded, int | float) and not isinstance(recorded, bool):
        out.add(float(recorded))
    return out


def provenance_problems(tex: str, recorded) -> list[str]:
    values = _values(recorded)
    problems = []
    for number, line in enumerate(tex.splitlines(), 1):
        code = line.split("%", 1)[0]
        if any(word in code for word in _IGNORE_NUMBERS):
            continue
        for match in _NUMBER.finditer(code):
            raw = match.group(0)
            value = float(raw)
            if not any(abs(value - known) <= max(1e-9, abs(known) * 1e-9) for known in values):
                problems.append(f"line {number}: {raw} is not present in the recorded run values")
    return problems


def figure_problems(tex: str, source: Path) -> list[str]:
    return [f"referenced figure does not exist: {match}"
            for match in _FIGURE.findall(tex) if not (source / match).is_file()]


def element_map(tex: str, synctex: bytes) -> list[dict]:
    inputs = re.findall(rb"Input:\d+:(.+)", synctex)
    elements = []
    for line, match in enumerate(tex.splitlines(), 1):
        found = _SECTION.search(match)
        if not found:
            continue
        kind, label = found.groups()
        elements.append({"id": f"source-{len(elements) + 1}", "kind": kind, "label": label,
                         "source_line": line, "box": {"x": 0.04, "y": min(0.95, 0.04 + line / 100),
                                                    "width": 0.92, "height": 0.06},
                         "synctex": bool(inputs)})
    return elements


_CLASS = re.compile(r"^[^%\n]*\\documentclass(?:\[[^]]*\])?\{([^}]+)\}", re.MULTILINE)


# Returns the template registry row whose document class the entry uses, else None.
def template_of(tex: str) -> dict | None:
    found = _CLASS.search(tex)
    cls = found.group(1).strip() if found else ""
    return next((row for row in runtime.templates() if cls and row.get("class") == cls), None)


# Returns the local templates for an Author's brief.
def templates_words() -> str:
    return "\n".join(f"- {r.get('id')}: {r.get('venue')} (\\documentclass{{{r.get('class')}}}, "
                     f"{r.get('columns')} column(s), {r.get('citation_style')} citations)"
                     for r in runtime.templates())


# Files at least this big are linked from the installed cache rather than copied.
_LINK_FROM = 256 * 1024


# Makes one compile's own cache at dst from the installed one at src: the same folders, the
# large files (the bundle's data, the format) linked read-only, the small ones (Tectonic's lock
# and hash files, fontconfig's caches) copied, so Tectonic can take its locks and fontconfig
# can write without touching the pinned toolchain, which stays read-only.
# Returns: dst.
def _run_cache(src: Path, dst: Path) -> Path:
    for path in sorted(src.rglob("*")):
        rel = path.relative_to(src)
        if path.is_dir() and not path.is_symlink():
            (dst / rel).mkdir(parents=True, exist_ok=True)
        elif path.is_file():
            (dst / rel).parent.mkdir(parents=True, exist_ok=True)
            if path.stat().st_size >= _LINK_FROM:
                (dst / rel).symlink_to(path)
            else:
                shutil.copy2(path, dst / rel)
    dst.mkdir(parents=True, exist_ok=True)
    return dst


# Compiles source/entry offline. A required template is identified by the entry's document
# class, never substituted for the entry. Provenance records the detected template id.
def compile_document(source: Path, *, entry: str = "main.tex", template: str = "", recorded=None,
                     out_dir: Path | None = None) -> dict:
    source = Path(source)
    if not source.is_dir():
        raise RenderError(f"LaTeX source directory does not exist: {source}")
    required = runtime.template(template) if template else None
    if template and required is None:
        raise RenderError(f"unknown LaTeX template {template!r}")
    entry_path = source / entry
    if not entry_path.is_file():
        raise RenderError(f"LaTeX entry does not exist: {entry}")
    tex = entry_path.read_text(encoding="utf-8")
    used = template_of(tex)
    if template and (used is None or used.get("id") != template):
        raise RenderError(f"the paper must use the {template} template "
                          f"(\\documentclass{{{required.get('class')}}})")
    engine = runtime.tool("tectonic")
    if engine is None:
        raise RenderError("the pinned offline Tectonic engine and template cache are not installed")
    with tempfile.TemporaryDirectory(prefix="haskap-latex-") as tmp:
        work = Path(tmp) / "work"
        shutil.copytree(source, work, ignore=shutil.ignore_patterns(".git"))
        tex = (work / entry).read_text(encoding="utf-8")
        problems = figure_problems(tex, work) + provenance_problems(tex, recorded)
        if problems:
            raise RenderError("; ".join(problems[:12]))
        out = Path(out_dir) if out_dir is not None else Path(tmp) / "out"
        out.mkdir(parents=True, exist_ok=True)
        cache = _run_cache(runtime.home_dir() / "cache", Path(tmp) / "cache")
        done = subprocess.run([str(engine), "--only-cached", "--untrusted", "--synctex",
                               "--outdir", str(out), entry], cwd=work, capture_output=True,
                              text=True, timeout=300, check=False,
                              env=subprocess_env({"HOME": str(work), "XDG_CACHE_HOME": str(cache)},
                                                 harness_tools=False))
        pdf = out / (Path(entry).stem + ".pdf")
        if done.returncode != 0 or not pdf.is_file():
            # Not Rust's closing hint ("note: run with `RUST_BACKTRACE=1` ..."): when Tectonic
            # panics, the line before it says why.
            detail = [ln for ln in (done.stderr or done.stdout).strip().splitlines()
                      if not (ln.startswith("note: run with") and "RUST_BACKTRACE" in ln)]
            raise RenderError("offline LaTeX compile failed: " + (" / ".join(x.strip() for x in detail[-4:]) if detail else "no output"))
        sync = out / (Path(entry).stem + ".synctex.gz")
        if not sync.is_file():
            raise RenderError("offline LaTeX compile produced no SyncTeX record")
        elements = element_map(tex, gzip.decompress(sync.read_bytes()))
        return {"pdf": pdf, "synctex": sync, "elements": elements,
                "provenance": {"entry": entry, "template": used.get("id") if used else "",
                               "values_sha256": hash_values(recorded)}}


def hash_values(recorded) -> str:
    import hashlib

    return hashlib.sha256(json.dumps(recorded, sort_keys=True, default=str).encode()).hexdigest()
