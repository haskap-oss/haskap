# adapters/graphviz_adapter/runner.py
# Purpose: How Haskap starts Graphviz as a catalog entry (its pinned build, unmodified: the
#   project's own on Linux x64 and macOS, Debian's packages of the same release on Linux
#   arm64) and reads how it ended. The sources are the *.dot and *.gv files of the
#   ``sources`` folder (else of the workspace), the GraphML, GML, GXL and Matrix Market files
#   there (Graphviz's own converters turn each into DOT first), or when there are none the
#   ```dot (```graphviz, ```gv) blocks of the task. dot writes one format per run, so a small
#   program of the adapter's (shim/haskap_graphviz_render.py, on the system's python3) runs
#   it once per source and format, each held to the entry's memory and a time limit, and
#   writes a summary. Everything dot is given is its documented command line: the format,
#   the output file and the source; it reads no environment of the person's (no
#   GVBINDIR, GV_FILE_PATH or font settings), so a graph's look is what its source says.
#   (Debian's arm64 build is given its own libraries and plugins by the shim, and the project's
#   x64 build the libraries put beside it: --libs.) On a
#   Mac its build loads Homebrew's libraries (HOMEBREW), and a run where one is missing does
#   not start: what to install is named instead. On Windows the project's own build carries
#   every library it loads beside its programs.
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

from adapters._shared import scanner
from harness.entries.contract import Outcome

HERE = Path(__file__).resolve().parent
SHIM = HERE / "shim" / "haskap_graphviz_render.py"
# The system's python3, which runs the shim (standard library only); the broker allows a
# command from the system's binaries.
PYTHON = "/usr/bin/python3"
SUMMARY = "render.json"
# A library that is in lib/ only where the entry puts what Graphviz loads beside it (Linux x64).
BESIDE = "libcairo.so.2"
FORMATS = ("svg", "png", "pdf")
# Every format its build writes that a formats: line may ask for (its -T, as dot -T? lists it,
# less x11/xlib, which open a window rather than write a file). A format may name a renderer
# (png:cairo against png:gd); the base before the colon is one of these.
ALL_FORMATS = ("svg", "svg_inline", "svgz", "png", "pdf", "ps", "ps2", "eps", "json", "json0",
               "dot", "dot_json", "xdot", "xdot1.2", "xdot1.4", "xdot_json", "gv", "canon",
               "plain", "plain-ext", "ascii", "jpg", "jpe", "jpeg", "gif", "webp", "bmp", "ico",
               "tga", "wbmp", "tif", "tiff", "gd", "gd2", "cmap", "cmapx", "cmapx_np", "imap",
               "imap_np", "ismap", "fig", "pic", "pov", "vrml", "tk", "kitty", "kittyz", "vt",
               "vt-24bit", "vt-4up", "vt-6up", "vt-8up", "vt-8up2")
# Its options a "graphviz:" line may not give: its output and format (its formats: line), and
# what would read or write files outside its sources.
REFUSED = ("-o", "-O", "-T", "-l", "-v", "-V", "-?")
# Graphviz's own graph tools a task may pipe each source through before dot draws it ("pipe:"
# lines, in order: "pipe: unflatten -l 3", "pipe: tred", "pipe: gvpr -f prog.gvpr"), each of
# its pinned build, reading the graph on its standard input and writing it to its output.
TOOLS = ("tred", "unflatten", "acyclic", "ccomps", "bcomps", "sccmap", "gvpack", "nop",
         "gvcolor", "edgepaint", "gvpr", "dijkstra", "cluster", "prune")
# What a pipe: line may not give a tool: where it writes (its standard output is the pipe's) or
# a file to run from outside the working copy.
TOOL_REFUSED = ("-o", "-O", "-v", "-V", "-?")


# Returns: [[tool, args...]] of the task's "pipe:" lines, each tool one of TOOLS with its own
#   options; a gvpr program file (-f) taken from the working copy.
# Errors: ValueError for another tool, a refused option, or a gvpr file outside the working
#   copy.
def pipe_of(ctx, text: str) -> list[list[str]]:
    import re
    import shlex

    out = []
    for line in re.findall(r"^\s*pipe:\s*(.+?)\s*$", text, re.MULTILINE | re.IGNORECASE):
        try:
            words = shlex.split(line)
        except ValueError as exc:
            raise ValueError(f"a pipe: line could not be read ({exc})") from None
        if not words or words[0] not in TOOLS:
            raise ValueError(f"pipe: runs one of Graphviz's tools ({', '.join(TOOLS)})")
        if any(w in TOOL_REFUSED or w.startswith(("-o", "-O")) for w in words[1:]):
            raise ValueError("a pipe: tool writes to the pipe: it is given no -o")
        if words[0] == "gvpr" and "-f" in words:
            i = words.index("-f")
            path = (ctx.workspace / words[i + 1]).resolve() if i + 1 < len(words) else None
            if path is None or not path.is_relative_to(ctx.workspace.resolve()) \
                    or not path.is_file():
                raise ValueError("gvpr -f names a program file of the working copy")
            words[i + 1] = str(path)
        out.append(words)
    return out


# The Homebrew libraries the project's macOS build links by their place under
# /opt/homebrew/opt (its programs' and plugins' load commands), by formula: libtool's libltdl
# for every program and plugin (dot does not start without it); gts, glib and gettext for its
# neato_layout plugin (neato, fdp, sfdp, circo, twopi, osage, patchwork) and the cluster,
# edgepaint and gvpack tools; pango, cairo and harfbuzz for its cairo renderer (dot's PNG and
# PDF, which it prefers to Quartz's). Its other plugins load more of Homebrew's only when a
# formats: line asks for theirs: gd (gd), webp (webp), librsvg and gdk-pixbuf (rsvg), devil
# (devil), libx11 and libxrender (xlib); without them dot names the one it could not load.
HOMEBREW = {
    "libtool": ("libltdl.7.dylib",),
    "gts": ("libgts-0.7.5.dylib",),
    "glib": ("libglib-2.0.0.dylib", "libgobject-2.0.0.dylib", "libgmodule-2.0.0.dylib",
             "libgthread-2.0.0.dylib"),
    "gettext": ("libintl.8.dylib",),
    "pango": ("libpango-1.0.0.dylib", "libpangocairo-1.0.0.dylib"),
    "cairo": ("libcairo.2.dylib",),
    "harfbuzz": ("libharfbuzz.0.dylib",),
}
HOMEBREW_OPT = Path("/opt/homebrew/opt")


# Returns: The Homebrew formulae (HOMEBREW) whose libraries are not under ``opt``, in order.
def homebrew_missing(opt: Path = HOMEBREW_OPT) -> list[str]:
    return [f for f, libs in HOMEBREW.items()
            if not all((opt / f / "lib" / lib).is_file() for lib in libs)]


# The graph files it draws: DOT (*.dot, *.gv) and the formats its converters turn into DOT
# first (GraphML, GML, GXL, Matrix Market); the shim runs the converter beside dot.
SUFFIXES = (".dot", ".gv", ".graphml", ".gml", ".gxl", ".mtx")
# The longest one picture may take (the shim's time limit for each dot).
PICTURE_TIMEOUT = 120
# The shim's exit codes: 0 every source drawn, 2 some, 3 none, 4 nothing to draw.
SOME, NONE, NOTHING = 2, 3, 4
# A DOT block in Markdown (the same rule as the shim's).
FENCE = re.compile(r"^[ \t]*```[ \t]*(?:dot|graphviz|gv)[ \t]*\n(.*?)^[ \t]*```[ \t]*$",
                   re.MULTILINE | re.DOTALL)


# Returns: The DOT sources under ``folder`` (no hidden folder, no link), relative, sorted.
def sources_in(folder: Path) -> list[str]:
    return sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*")
                  if p.suffix.lower() in SUFFIXES and p.is_file() and not p.is_symlink()
                  and not any(s.startswith(".") for s in p.relative_to(folder).parts))


# Returns: Whether the task at ``task`` holds a DOT block with something in it.
def task_has_dot(task: Path | None) -> bool:
    if task is None or not Path(task).is_file():
        return False
    text = Path(task).read_text(encoding="utf-8", errors="replace")
    return any(b.strip() for b in FENCE.findall(text))


# Returns: The shim's arguments naming what to draw: ("--sources", folder) for the
#   ``sources`` input or the workspace when it holds DOT files, else ("--task", file,
#   "--work", folder in the scratch) when the task holds DOT blocks.
# Errors: ValueError when there is nothing to draw, or ``sources`` is not a folder.
def what_to_draw(ctx) -> tuple[str, ...]:
    given = ctx.inputs.get("sources")
    folder = Path(given) if given is not None else ctx.workspace
    if given is not None and not folder.is_dir():
        raise ValueError(f"its sources must be a folder: {folder}")
    if folder.is_dir() and sources_in(folder):
        return ("--sources", str(folder))
    task = ctx.inputs.get("task")
    if task_has_dot(task):
        return ("--task", str(task), "--work", str(ctx.scratch / "task-graphs"))
    raise ValueError(f"there is nothing to draw: no DOT file (*.dot, *.gv) in {folder}, and "
                     "no ```dot block in the task")


# Returns: The summary the shim wrote among ``outputs``, or None when there is none usable.
def _summary(outputs) -> dict | None:
    found = [o for o in outputs if o.path.name == SUMMARY]
    try:
        data = json.loads(found[0].path.read_text(encoding="utf-8")) if found else None
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and isinstance(data.get("graphs"), list) else None


class _Runner:

    # Returns: The launch of the shim over what to draw, the pinned dot its program.
    # Errors: ValueError when there is nothing to draw, dot or a pipe: tool is not in its
    #   installation, or (on a Mac) a Homebrew library its build loads is missing.
    def prepare(self, ctx):
        what = what_to_draw(ctx)
        import re

        task = ctx.inputs.get("task")
        text = Path(task).read_text(encoding="utf-8") if task is not None else ""
        m = re.search(r"^\s*formats?:\s*(.+?)\s*$", text, re.MULTILINE | re.IGNORECASE)
        formats = [f.strip().lower() for f in m.group(1).split(",") if f.strip()] if m \
            else list(FORMATS)
        # A format may name a renderer or formatter (png:cairo, png:cairo:gd); the base before
        # the first colon is the output format dot must know.
        bad = [f for f in formats if f.split(":", 1)[0] not in ALL_FORMATS]
        if bad:
            raise ValueError(f"dot writes no {', '.join(bad)} ({', '.join(ALL_FORMATS)})")
        options = scanner.task_options(ctx, "graphviz", REFUSED)
        import json

        pipe = pipe_of(ctx, text)
        dot = scanner.program(ctx)
        # (Each named as dot is: with .exe on Windows.)
        absent = [w[0] for w in pipe if not (dot.parent / (w[0] + dot.suffix)).is_file()]
        if absent:
            names = list(dict.fromkeys(absent))
            raise ValueError(f"{', '.join(names)} {'is' if len(names) == 1 else 'are'} not in "
                             "Graphviz's build for this computer")
        if sys.platform == "darwin":
            missing = homebrew_missing(HOMEBREW_OPT)
            if missing:
                raise ValueError(
                    "Graphviz's macOS build loads Homebrew's libraries from "
                    f"{HOMEBREW_OPT}, and this Mac lacks those of {', '.join(missing)}: "
                    f"install them with `brew install {' '.join(missing)}`")
        # A build with no plugin configuration of its own (Debian's), or with the libraries it
        # loads put beside it (x64's, cairo among them): the shim gives each program its
        # libraries, and Debian's a configuration written for the run. (The Windows build keeps
        # its plugins and their configuration beside dot, in bin/.)
        lib = dot.parent.parent / "lib"
        whole = ((lib / "graphviz" / "config8").is_file() and not (lib / BESIDE).exists()) \
            or (dot.parent / "config8").is_file()
        libs = () if whole else ("--libs", str(lib))
        argv = [PYTHON, "-I", str(SHIM), "--dot", str(dot), *libs,
                *(("--pipe", json.dumps(pipe)) if pipe else ()),
                "--out", str(ctx.outputs_dir), *what, "--formats", ",".join(formats),
                *(f"--opt={o}" for o in options),
                "--timeout", str(PICTURE_TIMEOUT),
                "--memory-mb", str(ctx.entry.manifest.compute.memory_mb)]
        given = Path(what[1])
        ro = [SHIM.parent, ctx.workspace, *((given,) if given != ctx.workspace else ())]
        return scanner.plan(ctx, argv, scanner.env(ctx), ro=ro, chdir=ctx.scratch)

    # Returns: Completed when every source was drawn (or some, the rest named as problems
    #   with dot's own words) and the summary says so; failed when none could be, or it
    #   exited otherwise.
    def interpret(self, ctx, returncode, outputs, problems):
        summary = _summary(outputs)
        if returncode not in (0, SOME) or summary is None:
            why = {NONE: "Graphviz could not draw any of the sources",
                   NOTHING: "there was nothing for Graphviz to draw"}.get(
                       returncode, f"Graphviz exited with status {returncode}")
            failed = tuple(f"{r.get('source')}: {r.get('error')}"
                           for r in (summary or {}).get("graphs", [])
                           if r.get("status") != "rendered")
            return Outcome(status="failed", outputs=outputs,
                           problems=problems + failed or ((f"{SUMMARY}: not usable",)
                                                          if summary is None else ()),
                           detail=why + ".")
        failed = tuple(f"{r.get('source')}: not drawn ({r.get('error')})"
                       for r in summary["graphs"] if r.get("status") != "rendered")
        if problems:
            return Outcome(status="failed", outputs=outputs, problems=problems + failed,
                           detail="Graphviz ran but its pictures are not usable.")
        n, total = summary.get("rendered", 0), summary.get("sources", 0)
        return Outcome(status="completed", outputs=outputs, problems=failed,
                       detail=f"Graphviz drew {n} of {total} graphs as SVG, PNG and PDF.")


RUNNER = _Runner()
