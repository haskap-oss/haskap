# adapters/d2_adapter/shim/haskap_d2_render.py
# Purpose: Runs inside D2's jail (with the system's python3, standard library only): draws
#   each D2 source it is given with the pinned d2 program, unmodified, once per picture
#   format (d2 draws one file per run), and writes a summary of what was drawn. The sources
#   are the *.d2 files of a folder, or else the ```d2 blocks of the task. A source d2 could
#   not draw leaves no picture (its partial render is removed) and is named, with d2's own
#   words, in the summary.
# Used by: adapters/d2_adapter/runner.py (the launch it prepares).
#
#   python3 -I haskap_d2_render.py --d2 PROGRAM --out DIR [--sources DIR | --task FILE
#       --work DIR] [--formats svg,png] [--timeout SECONDS]
#
# Exit codes: 0 every source drawn; 2 some; 3 none; 4 nothing to draw.

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

SUMMARY = "render.json"
DIAGRAMS = "diagrams"
# A fenced D2 block in Markdown: ```d2 on a line of its own, up to the closing fence.
FENCE = re.compile(r"^[ \t]*```[ \t]*d2[ \t]*\n(.*?)^[ \t]*```[ \t]*$", re.MULTILINE | re.DOTALL)
SOME, NONE, NOTHING = 2, 3, 4


# Says ``words`` of the step it is at, for the run's live graph (the manifest's signals).
def _say(words: str) -> None:
    print("Haskap: " + words, flush=True)


# Returns: The D2 sources under ``folder`` (no hidden folder, no link), relative, sorted.
def sources_in(folder: Path) -> list[str]:
    out = []
    for p in folder.rglob("*.d2"):
        rel = p.relative_to(folder)
        if p.is_file() and not p.is_symlink() \
                and not any(part.startswith(".") for part in rel.parts):
            out.append(rel.as_posix())
    return sorted(out)


# Returns: The ```d2 blocks of Markdown ``text``, in order, each ending with a newline.
def blocks_in(text: str) -> list[str]:
    return [b if b.endswith("\n") else b + "\n" for b in FENCE.findall(text) if b.strip()]


# Writes each ```d2 block of the task at ``task`` to ``work`` as diagram-<n>.d2.
# Returns: ``work``.
def from_task(task: Path, work: Path) -> Path:
    work.mkdir(parents=True, exist_ok=True)
    for n, block in enumerate(blocks_in(task.read_text(encoding="utf-8", errors="replace")), 1):
        (work / f"diagram-{n}.d2").write_text(block, encoding="utf-8")
    return work


# Returns: d2's own error lines from its output ``text``, the sources folder ``root``
#   shortened away, at most 2000 characters.
def d2_words(text: str, root: Path) -> str:
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    errs = [ln[4:].strip() for ln in lines if ln.startswith("err:")] or lines[-3:]
    return "; ".join(errs).replace(str(root) + "/", "")[:2000]


# Returns: The pictures d2 wrote for ``target`` (its one file, or for a source with layers,
#   scenarios or steps the folder of one picture per board it writes instead), relative
#   to ``out``, sorted.
def pictures(target: Path, out: Path) -> list[str]:
    if target.is_file():
        return [target.relative_to(out).as_posix()]
    boards = target.with_suffix("")
    if not boards.is_dir():
        return []
    return sorted(p.relative_to(out).as_posix() for p in boards.rglob(f"*{target.suffix}")
                  if p.is_file())


# Draws source ``rel`` (under ``root``) to each of ``formats`` under ``out``. Each picture
# is drawn into a staging folder of its own and then moved into place: for a source with
# boards d2 replaces the whole folder it writes, which would remove the other format's.
# Returns: Its summary row: source, status ("rendered" or "failed"), outputs (paths under
#   ``out``), error (d2's words, "" when drawn).
def draw(d2: str, root: Path, rel: str, out: Path, formats: list[str], timeout: int,
         options: list[str] = ()) -> dict:
    src = root / rel
    stem = Path(DIAGRAMS) / Path(rel).with_suffix("")
    made: list[str] = []
    for fmt in formats:
        stage = out / f".stage-{fmt}"
        target = stage / stem.with_suffix(f".{fmt}")
        target.parent.mkdir(parents=True, exist_ok=True)
        if fmt == formats[0]:
            _say(f"D2 compiles {rel}")
        try:
            done = subprocess.run([d2, f"--timeout={timeout}", *options, str(src),
                                   str(target)],
                                  cwd=str(src.parent), capture_output=True, text=True,
                                  timeout=timeout + 30, check=False)
            drawn = pictures(target, stage) if done.returncode == 0 else []
            words = d2_words(done.stderr + done.stdout, root)
        except subprocess.TimeoutExpired:
            drawn, words = [], f"d2 did not finish within {timeout} s"
        for p in drawn:
            (out / p).parent.mkdir(parents=True, exist_ok=True)
            (stage / p).replace(out / p)
        # A partial render (d2 writes one when an image cannot be bundled) is not kept.
        shutil.rmtree(stage, ignore_errors=True)
        if not drawn:
            for p in made:
                (out / p).unlink(missing_ok=True)
            return {"source": rel, "status": "failed", "outputs": [],
                    "error": words or f"d2 drew no {fmt}"}
        made += drawn
        if fmt == formats[0]:
            _say(f"D2 laid out {rel}")
        _say(f"D2 drew {rel} as {fmt}")
    return {"source": rel, "status": "rendered", "outputs": made, "error": ""}


# Draws every source and writes the summary.
# Returns: The exit code (module header).
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--d2", required=True)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--sources", type=Path)
    ap.add_argument("--task", type=Path)
    ap.add_argument("--work", type=Path)
    ap.add_argument("--formats", default="svg,png")
    # Its own options (the task's), each passed to every picture.
    ap.add_argument("--opt", action="append", default=[])
    ap.add_argument("--timeout", type=int, default=120)
    args = ap.parse_args(argv)
    if args.sources is not None:
        root = args.sources
    elif args.task is not None and args.work is not None:
        root = from_task(args.task, args.work)
    else:
        ap.error("give --sources, or --task with --work")
    formats = [f for f in args.formats.split(",") if f]
    rels = sources_in(root)
    _say(f"D2 sources to draw: {len(rels)}")
    rows = [draw(args.d2, root, rel, args.out, formats, args.timeout, args.opt) for rel in rels]
    drawn = sum(r["status"] == "rendered" for r in rows)
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / SUMMARY).write_text(json.dumps(
        {"renderer": "d2", "formats": formats, "sources": len(rows), "rendered": drawn,
         "diagrams": rows}, indent=2) + "\n", encoding="utf-8")
    for r in rows:
        print(f"{r['source']}: {r['status']}" + (f" ({r['error']})" if r["error"] else ""))
    if not rows:
        return NOTHING
    return 0 if drawn == len(rows) else SOME if drawn else NONE


if __name__ == "__main__":
    sys.exit(main())
