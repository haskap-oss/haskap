# adapters/mermaid_cli_adapter/shim/haskap_mermaid_render.py
# Purpose: Runs inside Mermaid's jail (with the system's python3, standard library only):
#   draws each Mermaid source it is given with the pinned Mermaid CLI (mmdc, on the pinned
#   Node, drawing in the pinned Chrome Headless Shell), unmodified, once per output format
#   (mmdc writes one file per run), and writes a summary of what was drawn. The sources are
#   the *.mmd and *.mermaid files of a folder, or else the ```mermaid blocks of the task. A
#   source mmdc could not draw leaves no file (a partial one is removed) and is named, with
#   mmdc's own words, in the summary.
# Used by: adapters/mermaid_cli_adapter/runner.py (the launch it prepares).
#
#   python3 -I haskap_mermaid_render.py --node NODE --mmdc CLI_JS --puppeteer CONFIG
#       --out DIR [--sources DIR | --task FILE --work DIR] [--formats svg,png,pdf]
#       [--timeout SECONDS]
#
# Exit codes: 0 every source drawn; 2 some; 3 none; 4 nothing to draw.

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import signal
import subprocess
import sys
from pathlib import Path

SUMMARY = "render.json"
DIAGRAMS = "diagrams"
SUFFIXES = (".mmd", ".mermaid")
# A fenced Mermaid block in Markdown: ```mermaid on a line of its own, up to the closing
# fence.
FENCE = re.compile(r"^[ \t]*```[ \t]*mermaid[ \t]*\n(.*?)^[ \t]*```[ \t]*$",
                   re.MULTILINE | re.DOTALL)
SOME, NONE, NOTHING = 2, 3, 4


# Says ``words`` of the step it is at, for the run's live graph (the manifest's signals).
def _say(words: str) -> None:
    print("Haskap: " + words, flush=True)


# Returns: The Mermaid sources under ``folder`` (no hidden folder, no link), relative,
#   sorted.
def sources_in(folder: Path) -> list[str]:
    out = []
    for p in folder.rglob("*"):
        rel = p.relative_to(folder)
        if p.suffix.lower() in SUFFIXES and p.is_file() and not p.is_symlink() \
                and not any(part.startswith(".") for part in rel.parts):
            out.append(rel.as_posix())
    return sorted(out)


# Returns: The ```mermaid blocks of Markdown ``text``, in order, each ending with a newline.
def blocks_in(text: str) -> list[str]:
    return [b if b.endswith("\n") else b + "\n" for b in FENCE.findall(text) if b.strip()]


# Writes each ```mermaid block of the task at ``task`` to ``work`` as diagram-<n>.mmd.
# Returns: ``work``.
def from_task(task: Path, work: Path) -> Path:
    work.mkdir(parents=True, exist_ok=True)
    for n, block in enumerate(blocks_in(task.read_text(encoding="utf-8", errors="replace")), 1):
        (work / f"diagram-{n}.mmd").write_text(block, encoding="utf-8")
    return work


# Returns: mmdc's own error lines from its output ``text`` (Mermaid's parse error with the
#   line it points at, or the last lines), the sources folder ``root`` shortened away, at
#   most 2000 characters.
def mmdc_words(text: str, root: Path) -> str:
    lines = [ln.rstrip() for ln in text.splitlines() if ln.strip()]
    at = next((i for i, ln in enumerate(lines) if "Error" in ln), None)
    picked = lines[at:at + 4] if at is not None else lines[-3:]
    # Node's stack trace lines say nothing a person can act on.
    picked = [ln.strip() for ln in picked if not ln.lstrip().startswith("at ")]
    return "; ".join(picked).replace(str(root) + os.sep, "").replace(str(root) + "/", "")[:2000]


# Returns: The name each source's files take under the diagrams folder: its path without
#   its suffix, or with it when another source has the same path without one (a.mmd and
#   a.mermaid).
def names_for(rels: list[str]) -> dict[str, str]:
    bare = [Path(r).with_suffix("").as_posix() for r in rels]
    return {r: b if bare.count(b) == 1 else r for r, b in zip(rels, bare)}


# Runs ``argv`` in ``cwd`` in a process group of its own, which is ended when it exits or
# after ``timeout`` seconds (the browser it started goes with it). On Windows, which has no
# process groups to signal, mmdc alone is ended after the time limit (Puppeteer closes its
# browser when mmdc ends; one left behind is ended with the run's job).
# Returns: (its exit code, None after the time limit; its output and errors).
def run_group(argv: list[str], cwd: Path, timeout: int) -> tuple[int | None, str]:
    windows = sys.platform == "win32"
    proc = subprocess.Popen(argv, cwd=str(cwd), stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, start_new_session=not windows)
    try:
        text, _ = proc.communicate(timeout=timeout)
        code: int | None = proc.returncode
    except subprocess.TimeoutExpired:
        code = None
    try:
        if windows:
            if code is None:
                proc.kill()
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    if code is None:
        text, _ = proc.communicate()
    return code, text or ""


# Draws source ``rel`` (under ``root``) to each of ``formats`` under ``out`` as ``name``,
# each into a staging file first, moved into place only when mmdc succeeded and wrote
# something.
# Returns: Its summary row: source, status ("rendered" or "failed"), outputs (paths under
#   ``out``), error (mmdc's words, "" when drawn).
def draw(node: str, mmdc: str, puppeteer: str, root: Path, rel: str, name: str, out: Path,
         formats: list[str], timeout: int, options: list[str] = ()) -> dict:
    src = root / rel
    stem = Path(DIAGRAMS) / name
    made: list[str] = []
    for fmt in formats:
        final = stem.with_name(stem.name + f".{fmt}")
        stage = out / f".stage-{fmt}" / final
        stage.parent.mkdir(parents=True, exist_ok=True)
        if fmt == formats[0]:
            _say(f"mmdc draws {rel}")
        code, text = run_group([node, mmdc, "--input", str(src), "--output", str(stage),
                                "--puppeteerConfigFile", puppeteer, "--quiet", *options],
                               src.parent, timeout)
        ok = code == 0 and stage.is_file() and stage.stat().st_size > 0
        words = ("" if ok else f"mmdc did not finish within {timeout} s" if code is None
                 else mmdc_words(text, root))
        if ok:
            (out / final).parent.mkdir(parents=True, exist_ok=True)
            stage.replace(out / final)
        shutil.rmtree(out / f".stage-{fmt}", ignore_errors=True)
        if not ok:
            for p in made:
                (out / p).unlink(missing_ok=True)
            return {"source": rel, "status": "failed", "outputs": [],
                    "error": words or f"mmdc drew no {fmt}"}
        made.append(final.as_posix())
        _say(f"mmdc saved {rel} as {fmt}")
    return {"source": rel, "status": "rendered", "outputs": made, "error": ""}


# Returns: The Markdown files under ``folder`` that hold a ```mermaid block (no hidden folder,
#   no link), relative, sorted.
def markdown_in(folder: Path) -> list[str]:
    out = []
    for p in folder.rglob("*.md"):
        rel = p.relative_to(folder)
        if p.is_file() and not p.is_symlink() and not any(s.startswith(".") for s in rel.parts) \
                and blocks_in(p.read_text(encoding="utf-8", errors="replace")):
            out.append(rel.as_posix())
    return sorted(out)


# Draws one Markdown file with mmdc's own Markdown mode: its copy in ``out``/markdown/ with
# each ```mermaid block replaced by a picture of it (``fmt``: svg or png), the pictures beside
# it (mmdc names them <file>-<n>.<fmt>).
# Returns: Its summary row (as ``draw``'s).
def draw_markdown(node: str, mmdc: str, puppeteer: str, root: Path, rel: str, out: Path,
                  fmt: str, timeout: int, options: list[str] = ()) -> dict:
    dest = out / "markdown" / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    before = {p for p in dest.parent.iterdir()}
    _say(f"mmdc draws {rel}")
    code, text = run_group([node, mmdc, "--input", str(root / rel), "--output", str(dest),
                            "--outputFormat", fmt, "--puppeteerConfigFile", puppeteer,
                            "--quiet", *options], (root / rel).parent, timeout)
    made = sorted(p.relative_to(out).as_posix() for p in dest.parent.iterdir()
                  if p not in before and p.is_file())
    if code != 0 or not dest.is_file():
        for p in made:
            (out / p).unlink(missing_ok=True)
        return {"source": rel, "status": "failed", "outputs": [],
                "error": f"mmdc did not finish within {timeout} s" if code is None
                else mmdc_words(text, root) or "mmdc wrote no Markdown"}
    _say(f"mmdc saved the diagrams of {rel} as {fmt}")
    return {"source": rel, "status": "rendered", "outputs": made, "error": ""}


# Draws every source and writes the summary.
# Returns: The exit code (module header).
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--node", required=True)
    ap.add_argument("--mmdc", required=True)
    ap.add_argument("--puppeteer", required=True)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--sources", type=Path)
    ap.add_argument("--task", type=Path)
    ap.add_argument("--work", type=Path)
    ap.add_argument("--formats", default="svg,png,pdf")
    ap.add_argument("--timeout", type=int, default=120)
    # Its own options (the task's), each passed to every picture.
    ap.add_argument("--opt", action="append", default=[])
    # Its Markdown mode: each Markdown file of the sources with its diagrams drawn in place.
    ap.add_argument("--markdown", action="store_true")
    args = ap.parse_args(argv)
    if args.sources is not None:
        root = args.sources
    elif args.task is not None and args.work is not None:
        root = from_task(args.task, args.work)
    else:
        ap.error("give --sources, or --task with --work")
    formats = [f for f in args.formats.split(",") if f]
    found = markdown_in(root) if args.markdown else sources_in(root)
    _say(f"Mermaid sources to draw: {len(found)}")
    if args.markdown:
        fmt = next((f for f in formats if f in ("svg", "png")), "svg")
        rows = [draw_markdown(args.node, args.mmdc, args.puppeteer, root, rel, args.out, fmt,
                              args.timeout, args.opt) for rel in found]
    else:
        names = names_for(found)
        rows = [draw(args.node, args.mmdc, args.puppeteer, root, rel, names[rel], args.out,
                     formats, args.timeout, args.opt) for rel in found]
    drawn = sum(r["status"] == "rendered" for r in rows)
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / SUMMARY).write_text(json.dumps(
        {"renderer": "mermaid-cli", "formats": formats, "sources": len(rows),
         "rendered": drawn, "diagrams": rows}, indent=2) + "\n", encoding="utf-8")
    for r in rows:
        print(f"{r['source']}: {r['status']}" + (f" ({r['error']})" if r["error"] else ""))
    if not rows:
        return NOTHING
    return 0 if drawn == len(rows) else SOME if drawn else NONE


if __name__ == "__main__":
    sys.exit(main())
