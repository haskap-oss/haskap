# adapters/graphviz_adapter/shim/haskap_graphviz_render.py
# Purpose: Runs inside Graphviz's jail (with the system's python3, standard library only):
#   draws each DOT source it is given with the pinned dot program, unmodified, once per
#   output format (dot writes one format per run), and writes a summary of what was drawn.
#   The sources are the *.dot and *.gv files of a folder, or else the ```dot (```graphviz,
#   ```gv) blocks of the task. Each dot is held to an address-space limit and a time
#   limit. A source dot could not draw leaves no file (a partial one is removed) and is
#   named, with dot's own words, in the summary.
# Used by: adapters/graphviz_adapter/runner.py (the launch it prepares).
#
#   python3 -I haskap_graphviz_render.py --dot PROGRAM --out DIR [--sources DIR | --task
#       FILE --work DIR] [--formats svg,png,pdf] [--timeout SECONDS] [--memory-mb MB]
#
# Exit codes: 0 every source drawn; 2 some; 3 none; 4 nothing to draw.

from __future__ import annotations

import argparse
import json
import re
import resource
import shutil
import subprocess
import sys
from pathlib import Path

SUMMARY = "render.json"
GRAPHS = "graphs"
SUFFIXES = (".dot", ".gv")
# A fenced DOT block in Markdown: ```dot, ```graphviz or ```gv on a line of its own, up to
# the closing fence.
FENCE = re.compile(r"^[ \t]*```[ \t]*(?:dot|graphviz|gv)[ \t]*\n(.*?)^[ \t]*```[ \t]*$",
                   re.MULTILINE | re.DOTALL)
SOME, NONE, NOTHING = 2, 3, 4


# Returns: The DOT sources under ``folder`` (no hidden folder, no link), relative, sorted.
def sources_in(folder: Path) -> list[str]:
    out = []
    for p in folder.rglob("*"):
        rel = p.relative_to(folder)
        if p.suffix.lower() in SUFFIXES and p.is_file() and not p.is_symlink() \
                and not any(part.startswith(".") for part in rel.parts):
            out.append(rel.as_posix())
    return sorted(out)


# Returns: The DOT blocks of Markdown ``text``, in order, each ending with a newline.
def blocks_in(text: str) -> list[str]:
    return [b if b.endswith("\n") else b + "\n" for b in FENCE.findall(text) if b.strip()]


# Writes each DOT block of the task at ``task`` to ``work`` as graph-<n>.dot.
# Returns: ``work``.
def from_task(task: Path, work: Path) -> Path:
    work.mkdir(parents=True, exist_ok=True)
    for n, block in enumerate(blocks_in(task.read_text(encoding="utf-8", errors="replace")), 1):
        (work / f"graph-{n}.dot").write_text(block, encoding="utf-8")
    return work


# Returns: dot's own error lines from its output ``text`` (its warnings when it gave no
#   error), the sources folder ``root`` shortened away, at most 2000 characters.
def dot_words(text: str, root: Path) -> str:
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    errs = [ln for ln in lines if ln.lower().startswith("error")] or lines[-3:]
    return "; ".join(errs).replace(str(root) + "/", "")[:2000]


# Returns: A function limiting the process it runs in (before dot starts) to ``memory_mb``
#   of address space and ``seconds`` of processor time.
def _limits(memory_mb: int, seconds: int):
    def apply() -> None:
        if memory_mb > 0:
            size = memory_mb << 20
            resource.setrlimit(resource.RLIMIT_AS, (size, size))
        resource.setrlimit(resource.RLIMIT_CPU, (seconds, seconds + 5))
    return apply


# Returns: The name each source's files take under the graphs folder: its path without its
#   suffix, or with it when another source has the same path without one (a.dot and a.gv).
def names_for(rels: list[str]) -> dict[str, str]:
    bare = [Path(r).with_suffix("").as_posix() for r in rels]
    return {r: b if bare.count(b) == 1 else r for r, b in zip(rels, bare)}


# Draws source ``rel`` (under ``root``) to each of ``formats`` under ``out`` as ``name``,
# each into a staging file first, moved into place only when dot succeeded and wrote
# something.
# Returns: Its summary row: source, status ("rendered" or "failed"), outputs (paths under
#   ``out``), warnings (dot's, "" when none), error (dot's words, "" when drawn).
def draw(dot: str, root: Path, rel: str, name: str, out: Path, formats: list[str],
         timeout: int, memory_mb: int) -> dict:
    src = root / rel
    stem = Path(GRAPHS) / name
    made: list[str] = []
    warnings: list[str] = []
    for fmt in formats:
        final = stem.with_name(stem.name + f".{fmt}")
        stage = out / f".stage-{fmt}" / final
        stage.parent.mkdir(parents=True, exist_ok=True)
        try:
            done = subprocess.run([dot, f"-T{fmt}", "-o", str(stage), str(src)],
                                  cwd=str(src.parent), capture_output=True, text=True,
                                  timeout=timeout + 30, check=False,
                                  preexec_fn=_limits(memory_mb, timeout))
            ok = done.returncode == 0 and stage.is_file() and stage.stat().st_size > 0
            words = dot_words(done.stderr + done.stdout, root)
            if ok and words and fmt == formats[0]:
                warnings.append(words)
            if done.returncode < 0 and not words:
                words = f"dot was stopped (signal {-done.returncode}): over its limits"
        except subprocess.TimeoutExpired:
            ok, words = False, f"dot did not finish within {timeout} s"
        if ok:
            (out / final).parent.mkdir(parents=True, exist_ok=True)
            stage.replace(out / final)
        shutil.rmtree(out / f".stage-{fmt}", ignore_errors=True)
        if not ok:
            for p in made:
                (out / p).unlink(missing_ok=True)
            return {"source": rel, "status": "failed", "outputs": [], "warnings": "",
                    "error": words or f"dot drew no {fmt}"}
        made.append(final.as_posix())
    return {"source": rel, "status": "rendered", "outputs": made,
            "warnings": "; ".join(warnings), "error": ""}


# Draws every source and writes the summary.
# Returns: The exit code (module header).
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dot", required=True)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--sources", type=Path)
    ap.add_argument("--task", type=Path)
    ap.add_argument("--work", type=Path)
    ap.add_argument("--formats", default="svg,png,pdf")
    ap.add_argument("--timeout", type=int, default=120)
    ap.add_argument("--memory-mb", type=int, default=1024)
    args = ap.parse_args(argv)
    if args.sources is not None:
        root = args.sources
    elif args.task is not None and args.work is not None:
        root = from_task(args.task, args.work)
    else:
        ap.error("give --sources, or --task with --work")
    formats = [f for f in args.formats.split(",") if f]
    rels = sources_in(root)
    names = names_for(rels)
    rows = [draw(args.dot, root, rel, names[rel], args.out, formats, args.timeout,
                 args.memory_mb) for rel in rels]
    drawn = sum(r["status"] == "rendered" for r in rows)
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / SUMMARY).write_text(json.dumps(
        {"renderer": "graphviz", "formats": formats, "sources": len(rows), "rendered": drawn,
         "graphs": rows}, indent=2) + "\n", encoding="utf-8")
    for r in rows:
        print(f"{r['source']}: {r['status']}" + (f" ({r['error']})" if r["error"] else ""))
    if not rows:
        return NOTHING
    return 0 if drawn == len(rows) else SOME if drawn else NONE


if __name__ == "__main__":
    sys.exit(main())
