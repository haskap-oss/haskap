# adapters/graphviz_adapter/shim/haskap_graphviz_render.py
# Purpose: Runs inside Graphviz's jail (with the system's python3, standard library only):
#   draws each DOT source it is given with the pinned dot program, unmodified, once per
#   output format (dot writes one format per run), and writes a summary of what was drawn.
#   The sources are the *.dot and *.gv files of a folder (and the GraphML, GML, GXL and Matrix
#   Market files it turns into DOT first with Graphviz's own converters), or else the ```dot
#   (```graphviz, ```gv) blocks of the task. Each dot is held to an address-space limit (on
#   Linux: macOS does not hold a process to one) and a time limit (on Windows, which has no
#   such limit for one process, to the time limit alone, its jail's job holding them all to the
#   entry's memory). A source dot could not draw leaves no file (a partial one is removed) and
#   is named, with dot's own words, in the summary.
#   With --libs, each program finds the libraries of the build's own folder through
#   LD_LIBRARY_PATH (the x64 build with all it loads beside it; Debian's arm64 packages, whose
#   programs carry no run path). Where the build's plugins have no configuration (Debian's),
#   dot -c writes it into a folder of this run's own first, as Debian's own installer does.
# Used by: adapters/graphviz_adapter/runner.py (the launch it prepares).
#
#   python3 -I haskap_graphviz_render.py --dot PROGRAM --out DIR [--sources DIR | --task
#       FILE --work DIR] [--formats svg,png,pdf] [--timeout SECONDS] [--memory-mb MB]
#       [--libs DIR]
#
# Exit codes: 0 every source drawn; 2 some; 3 none; 4 nothing to draw.

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

if sys.platform != "win32":
    import resource

SUMMARY = "render.json"
GRAPHS = "graphs"
# The graph files dot draws from directly (DOT), and those Graphviz's own converters (beside
# dot) turn into DOT first: GraphML, GML, GXL and Matrix Market.
CONVERTERS = {".graphml": "graphml2gv", ".gml": "gml2gv", ".gxl": "gxl2gv", ".mtx": "mm2gv"}
SUFFIXES = (".dot", ".gv", *CONVERTERS)
# A fenced DOT block in Markdown: ```dot, ```graphviz or ```gv on a line of its own, up to
# the closing fence.
FENCE = re.compile(r"^[ \t]*```[ \t]*(?:dot|graphviz|gv)[ \t]*\n(.*?)^[ \t]*```[ \t]*$",
                   re.MULTILINE | re.DOTALL)
SOME, NONE, NOTHING = 2, 3, 4


# Says ``words`` of the step it is at, for the run's live graph (the manifest's signals).
def _say(words: str) -> None:
    print("Haskap: " + words, flush=True)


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
    return "; ".join(errs).replace(str(root) + os.sep, "").replace(str(root) + "/", "")[:2000]


# Returns: subprocess.run's arguments limiting the process it starts (before dot starts) to
#   ``memory_mb`` of address space (not on macOS, which cannot lower it: setrlimit refuses, and
#   its kernel would not hold a process to it) and ``seconds`` of processor time; none on
#   Windows, which starts no function in a new process (its jail's job holds every process to
#   the entry's memory, and the run's time limit holds each).
def _limits(memory_mb: int, seconds: int) -> dict:
    if sys.platform == "win32":
        return {}

    def apply() -> None:
        if memory_mb > 0 and sys.platform != "darwin":
            size = memory_mb << 20
            resource.setrlimit(resource.RLIMIT_AS, (size, size))
        resource.setrlimit(resource.RLIMIT_CPU, (seconds, seconds + 5))
    return {"preexec_fn": apply}


# Returns: What tells the libraries put beside the x64 build (``libs``) where they find the
#   rest: this computer's own font settings (they are built for another place of theirs), and
#   the picture formats GDK writes (bmp, ico, tiff), listed by its own program into ``folder``.
def beside_env(libs: Path, folder: Path, timeout: int) -> dict:
    env = {"FONTCONFIG_FILE": "/etc/fonts/fonts.conf"}
    lister = libs / "gdk-pixbuf-query-loaders"
    if not lister.is_file():
        return env
    loaders = sorted(str(p) for p in (libs / "gdk-pixbuf-2.0").rglob("libpixbufloader-*.so"))
    try:
        done = subprocess.run([str(lister), *loaders], capture_output=True, text=True,
                              timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return env
    if done.returncode == 0 and done.stdout.strip():
        listed = folder / "loaders.cache"
        listed.write_text(done.stdout, encoding="utf-8")
        env["GDK_PIXBUF_MODULE_FILE"] = str(listed)
    return env


# Returns: None (every program runs with this environment) when ``libs`` is None; else the
#   environment each program runs with: this one, LD_LIBRARY_PATH at ``libs`` (and beside_env's
#   where the build has its plugins' configuration, the x64 one). A build laid out as Debian's
#   packages are (no run path, no plugin configuration) gets its graphviz/ folder of plugins
#   too, and GVBINDIR at a new folder holding a link to each plugin and the configuration
#   ``dot`` -c wrote there (the plugins that load on this computer), as Debian's installer
#   writes it beside them.
# Errors: RuntimeError with dot's own words when it wrote no configuration.
def runtime_env(dot: str, libs: Path | None, timeout: int, memory_mb: int) -> dict | None:
    if libs is None:
        return None
    import tempfile

    plugins = Path(tempfile.mkdtemp(prefix="haskap-gvplugins-"))
    if (libs / "graphviz" / "config8").is_file():
        return {**os.environ, "LD_LIBRARY_PATH": str(libs), **beside_env(libs, plugins, timeout)}
    for p in sorted((libs / "graphviz").glob("libgvplugin_*.so.8")):
        (plugins / p.name).symlink_to(p)
    env = {**os.environ, "LD_LIBRARY_PATH": f"{libs}:{libs / 'graphviz'}",
           "GVBINDIR": str(plugins)}
    try:
        done = subprocess.run([dot, "-c"], env=env, capture_output=True, text=True,
                              timeout=timeout + 30, check=False,
                              **_limits(memory_mb, timeout))
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(f"dot -c could not run: {exc}") from None
    if done.returncode != 0 or not (plugins / "config8").is_file():
        raise RuntimeError("dot -c wrote no plugin configuration: " + (
            dot_words(done.stderr + done.stdout, plugins) or f"exit status {done.returncode}"))
    return env


# Returns: The name each source's files take under the graphs folder: its path without its
#   suffix, or with it when another source has the same path without one (a.dot and a.gv).
def names_for(rels: list[str]) -> dict[str, str]:
    bare = [Path(r).with_suffix("").as_posix() for r in rels]
    return {r: b if bare.count(b) == 1 else r for r, b in zip(rels, bare)}


# Draws source ``rel`` (under ``root``) to each of ``formats`` under ``out`` as ``name``,
# each into a staging file first, moved into place only when dot succeeded and wrote
# something.
# ``env``: runtime_env's (None: this one).
# Returns: Its summary row: source, status ("rendered" or "failed"), outputs (paths under
#   ``out``), warnings (dot's, "" when none), error (dot's words, "" when drawn).
def draw(dot: str, root: Path, rel: str, name: str, out: Path, formats: list[str],
         timeout: int, memory_mb: int, options: list[str] = (), env: dict | None = None
         ) -> dict:
    src = root / rel
    stem = Path(GRAPHS) / name
    made: list[str] = []
    warnings: list[str] = []
    for fmt in formats:
        # A format may name a renderer (png:cairo); the file keeps the format's own extension.
        ext = fmt.split(":", 1)[0]
        final = stem.with_name(stem.name + f".{ext}")
        stage = out / f".stage-{ext}" / final
        stage.parent.mkdir(parents=True, exist_ok=True)
        if fmt == formats[0]:
            _say(f"dot lays out {rel}")
        try:
            done = subprocess.run([dot, *options, f"-T{fmt}", "-o", str(stage), str(src)],
                                  cwd=str(src.parent), capture_output=True, text=True,
                                  timeout=timeout + 30, check=False, env=env,
                                  **_limits(memory_mb, timeout))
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
        shutil.rmtree(out / f".stage-{ext}", ignore_errors=True)
        if not ok:
            for p in made:
                (out / p).unlink(missing_ok=True)
            return {"source": rel, "status": "failed", "outputs": [], "warnings": "",
                    "error": words or f"dot drew no {fmt}"}
        made.append(final.as_posix())
        _say(f"dot drew {rel} as {ext}")
    return {"source": rel, "status": "rendered", "outputs": made,
            "warnings": "; ".join(warnings), "error": ""}


# Returns: (the graph ``src`` became through ``pipe``'s tools in order, "") or (None, why not):
#   each tool of the folder ``tools`` (beside dot) reading the last one's output, with ``env``
#   (runtime_env's; None: this one).
def piped(tools: Path, src: Path, pipe: list[list[str]], timeout: int, memory_mb: int,
          env: dict | None = None):
    data = src.read_text(encoding="utf-8", errors="replace")
    for tool, *args in pipe:
        try:
            done = subprocess.run([str(tools / tool), *args], input=data, cwd=str(src.parent),
                                  capture_output=True, text=True, timeout=timeout + 30,
                                  check=False, env=env,
                                  **_limits(memory_mb, timeout))
        except subprocess.TimeoutExpired:
            return None, f"{tool} did not finish within {timeout} s"
        except OSError as exc:
            return None, f"{tool} could not start: {exc}"
        # (tred, acyclic and some others exit 1 when they changed the graph, as documented.)
        if done.returncode not in (0, 1) or not done.stdout.strip():
            return None, f"{tool}: " + (done.stderr.strip().splitlines() or
                                        [f"exit status {done.returncode}"])[-1][:300]
        data = done.stdout
    return data, ""


# Returns: A new, empty folder of this run's own in the temporary folder, named from ``prefix``.
#   (Not tempfile.mkdtemp on Windows: from Python 3.12.4 it makes the folder with an access list
#   for its owner alone, which Windows' sandbox, an AppContainer, cannot set; mkdtemp reads
#   that refusal as a name already taken and tries its next name, ten thousand times.)
def new_folder(prefix: str) -> Path:
    import tempfile

    if sys.platform != "win32":
        return Path(tempfile.mkdtemp(prefix=prefix))
    import secrets

    for _ in range(100):
        path = Path(tempfile.gettempdir()) / f"{prefix}{secrets.token_hex(6)}"
        try:
            path.mkdir()
        except FileExistsError:
            continue
        return path
    raise FileExistsError(f"no free name for a {prefix}* folder")


# Returns: (the DOT that converter ``converter`` (beside dot) makes from source ``src``, "") or
#   (None, why not): the converter reads the graph file (GraphML, GML, GXL or Matrix Market) and
#   writes DOT to its standard output, with ``env`` (runtime_env's; None: this one).
def convert(tools: Path, src: Path, converter: str, timeout: int, memory_mb: int,
            env: dict | None = None):
    program = converter + (".exe" if sys.platform == "win32" else "")
    try:
        done = subprocess.run([str(tools / program), str(src)], cwd=str(src.parent),
                              capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=timeout + 30, check=False, env=env,
                              **_limits(memory_mb, timeout))
    except subprocess.TimeoutExpired:
        return None, f"{converter} did not finish within {timeout} s"
    except OSError as exc:
        return None, f"{converter} could not start: {exc}"
    if done.returncode != 0 or not done.stdout.strip():
        return None, f"{converter}: " + (done.stderr.strip().splitlines() or
                                         [f"exit status {done.returncode}"])[-1][:300]
    return done.stdout, ""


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
    # Its own options (the task's): its layout engine, graph, node and edge attributes.
    ap.add_argument("--opt", action="append", default=[])
    # Graphviz's own tools each source is piped through first (JSON: [[tool, args...]]),
    # each one beside dot in its pinned build.
    ap.add_argument("--pipe", default="")
    # Its build's libraries folder, for a build that does not find all of them by itself
    # (runtime_env).
    ap.add_argument("--libs", type=Path)
    args = ap.parse_args(argv)
    pipe = json.loads(args.pipe) if args.pipe else []
    if args.sources is not None:
        root = args.sources
    elif args.task is not None and args.work is not None:
        root = from_task(args.task, args.work)
    else:
        ap.error("give --sources, or --task with --work")
    formats = [f for f in args.formats.split(",") if f]
    rels = sources_in(root)
    names = names_for(rels)
    _say(f"DOT sources to draw: {len(rels)}")
    env, setup = None, ""
    try:
        env = runtime_env(args.dot, args.libs, args.timeout, args.memory_mb) if rels else None
    except RuntimeError as exc:
        setup = str(exc)
    tools = Path(args.dot).parent
    # A source that is not DOT is turned into DOT first by its converter (graphml2gv and the
    # rest), into a folder of this run's; a DOT source is drawn where it is, so a graph's own
    # relative references (an image= attribute) still resolve. The tools pipe (if any) and the
    # kept piped graph go in another.
    source_root = new_folder("haskap-gvin-")
    piped_root = new_folder("haskap-piped-")
    rows = []
    for rel in rels:
        if setup:
            # Its plugins could not be set up: no source can be drawn, each says why.
            rows.append({"source": rel, "status": "failed", "outputs": [], "warnings": "",
                         "error": setup})
            continue
        src_root = root
        converter = CONVERTERS.get(Path(rel).suffix.lower())
        if converter is not None:
            got, why = convert(tools, root / rel, converter, args.timeout, args.memory_mb, env)
            if got is None:
                rows.append({"source": rel, "status": "failed", "outputs": [], "warnings": "",
                             "error": why})
                continue
            dest = source_root / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(got, encoding="utf-8")
            src_root = source_root
        if pipe:
            # The source through the tools in order (its result kept as graphs/<name>.piped.gv),
            # then drawn from what they made.
            got, why = piped(tools, src_root / rel, pipe, args.timeout, args.memory_mb, env)
            if got is None:
                rows.append({"source": rel, "status": "failed", "outputs": [], "warnings": "",
                             "error": why})
                continue
            dest = piped_root / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(got, encoding="utf-8")
            kept = args.out / GRAPHS / f"{names[rel]}.piped.gv"
            kept.parent.mkdir(parents=True, exist_ok=True)
            kept.write_text(got, encoding="utf-8")
            row = draw(args.dot, piped_root, rel, names[rel], args.out, formats, args.timeout,
                       args.memory_mb, args.opt, env)
            if row["status"] == "rendered":
                row["outputs"].append(kept.relative_to(args.out).as_posix())
            rows.append(row)
        else:
            rows.append(draw(args.dot, src_root, rel, names[rel], args.out, formats,
                             args.timeout, args.memory_mb, args.opt, env))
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
