# adapters/pandoc_adapter/runner.py
# Purpose: How Haskap starts pandoc as a catalog entry (its project's own pinned release
#   build, unmodified) and reads how it ended. Everything is set through its documented
#   options: GitHub-flavoured Markdown in; a Word document, a standalone HTML page with its
#   styles embedded (--embed-resources, math as MathML) or an EPUB 3 book out; and --sandbox,
#   which limits its reading to the files named on its command line, so nothing is fetched (a
#   remote or local image is left out with a warning), no include or data file is read, and
#   no Lua filter runs (the runner passes none; a filter, reference document, defaults file or
#   data directory in the working copy is never named, and HOME is an empty folder in the
#   scratch). Its own JSON log of warnings is written to the outputs folder. The input is the
#   Markdown file the task names ("file: docs/guide.md"), else every Markdown file of the
#   working copy, README.md first.
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import json
import re
from pathlib import Path

from adapters._shared import scanner
from harness.entries.contract import Outcome

LOG = "pandoc-log.json"
# The output format and extension of each entry point, and what each adds.
FORMATS = {"docx": ("docx", "docx", ()),
           "html": ("html5", "html", ("--standalone", "--embed-resources",
                                      "--math-method=mathml")),
           "epub": ("epub3", "epub", ())}
# GitHub-flavoured Markdown with footnotes and a YAML title block.
READER = "gfm+footnotes+yaml_metadata_block"
MARKDOWN = frozenset({".md", ".markdown"})
# Folders whose Markdown is not the working copy's own.
SKIP = frozenset({"node_modules", "vendor", "site-packages"})
# Pandoc's documented exit codes (its manual, "Exit codes"), for those worth naming.
FAILED = {1: "an input could not be read or the output could not be written",
          63: "the output could not be produced", 64: "its input could not be parsed",
          65: "its input could not be parsed", 92: "its input is not UTF-8 text",
          97: "a data file it needs was not found", 99: "a resource it needs was not found"}


# Returns: The task's ``file:`` and ``title:`` lines as {"file": ..., "title": ...} (each only
#   when given).
def read_task(ctx) -> dict[str, str]:
    task = ctx.inputs.get("task")
    text = Path(task).read_text(encoding="utf-8") if task is not None else ""
    found: dict[str, str] = {}
    for key in ("file", "title"):
        m = re.search(rf"^\s*{key}:[ \t]*(.+?)[ \t]*$", text, re.MULTILINE)
        if m:
            found[key] = m.group(1).strip().strip("\"'")
    return found


# Returns: The Markdown files of ``workspace`` the task asks for, as absolute paths: the one
#   ``named`` (inside the working copy), else every Markdown file outside hidden and
#   dependency folders, README.md first, then by path.
# Errors: ValueError when the named file is not a Markdown file inside the working copy, or
#   the working copy holds no Markdown.
def sources(workspace: Path, named: str | None) -> list[Path]:
    root = Path(workspace).resolve()
    if named:
        path = (root / named).resolve()
        if not path.is_relative_to(root) or not path.is_file():
            raise ValueError(f"{named!r} is not a file of the working copy")
        if path.suffix.lower() not in MARKDOWN:
            raise ValueError(f"{named!r} is not a Markdown file (.md or .markdown)")
        return [path]
    found = []
    for p in root.rglob("*"):
        rel = p.relative_to(root)
        if p.suffix.lower() not in MARKDOWN or p.is_symlink() or not p.is_file():
            continue
        if any(part.startswith(".") or part in SKIP for part in rel.parts[:-1]):
            continue
        found.append(p)
    if not found:
        raise ValueError("the working copy holds no Markdown file (.md or .markdown)")
    return sorted(found, key=lambda p: (p.relative_to(root).as_posix().lower() != "readme.md",
                                        p.relative_to(root).as_posix()))


# Returns: Whether ``text`` opens with a YAML metadata block that gives a title.
def has_title(text: str) -> bool:
    m = re.match(r"---[ \t]*\n(.*?\n)(?:---|\.\.\.)[ \t]*(?:\n|$)", text, re.DOTALL)
    return bool(m and re.search(r"^title\s*:", m.group(1), re.MULTILINE))


# Returns: The name the output files take: the named file's stem, else "document".
def stem(named: str | None) -> str:
    if not named:
        return "document"
    return re.sub(r"[^A-Za-z0-9._-]+", "-", Path(named).stem).strip("-") or "document"


# Returns: (the number of warnings pandoc logged, the messages of the first few) from its
#   JSON log ``path``; (0, ()) when it holds none.
def warnings_of(path: Path) -> tuple[int, tuple[str, ...]]:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 0, ()
    items = [m for m in data if isinstance(m, dict) and m.get("verbosity") == "WARNING"] \
        if isinstance(data, list) else []
    return len(items), tuple(str(m.get("pretty") or m.get("type") or "") for m in items[:3])


class _Runner:

    def prepare(self, ctx):
        to, ext, extra = FORMATS[ctx.entry_point.id]
        task = read_task(ctx)
        files = sources(ctx.workspace, task.get("file"))
        name = stem(task.get("file"))
        first = files[0].read_text(encoding="utf-8", errors="replace")
        title = task.get("title")
        meta: list[str] = []
        if title:
            meta += ["--metadata", f"title={title}"]
        elif not has_title(first):
            # EPUB needs a title, and a standalone page's <title> is its pagetitle.
            meta += ["--metadata", f"{'title' if to == 'epub3' else 'pagetitle'}={name}"]
        argv = [scanner.program(ctx), "--sandbox", "--from", READER, "--to", to,
                "--wrap=none", *extra, *meta,
                "--log", str(ctx.outputs_dir / LOG),
                "--output", str(ctx.outputs_dir / f"{name}.{ext}"), *map(str, files)]
        # A home and data folder of its own, empty: no user data directory, templates or
        # defaults of the person's are read.
        return scanner.plan(ctx, argv, scanner.env(ctx), chdir=ctx.scratch)

    def interpret(self, ctx, returncode, outputs, problems):
        if returncode != 0:
            why = FAILED.get(returncode, "")
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail=f"pandoc exited with status {returncode}"
                           + (f": {why}" if why else "."))
        if problems:
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail="pandoc ran but its outputs are not usable.")
        document = next((o for o in outputs if o.path.name != LOG), None)
        count, first = warnings_of(ctx.outputs_dir / LOG)
        detail = f"pandoc wrote {document.path.name if document else 'its document'}"
        if count:
            detail += f" with {count} warning{'s' if count != 1 else ''} ({'; '.join(first)})"
        return Outcome(status="completed", outputs=outputs, detail=detail + ".")


RUNNER = _Runner()
