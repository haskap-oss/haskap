# adapters/pandoc_adapter/runner.py
# Purpose: How Haskap starts pandoc as a catalog entry (its project's own pinned release
#   build, unmodified) and reads how it ended. Everything is set through its documented
#   options, as the task's lines give them:
#   * "file: docs/guide.md" (any file pandoc reads, of the working copy or the documents
#     given; without it, every Markdown file of the working copy, README.md first), or
#     "url: https://..." (a page or document pandoc fetches itself);
#   * "from: <reader>" (any of pandoc's readers, with its extensions: "markdown+smart",
#     "docx", "latex", "rst"; without it, pandoc's own choice by the file's extension);
#   * "to: <writer or extension>" for the convert entry point (any of pandoc's writers:
#     "pptx", "odt", "latex", "beamer", "revealjs", "typst", "man", "jats"..., or "pdf",
#     made as pandoc makes it: through LaTeX with pdflatex unless a pandoc: line names
#     another --pdf-engine, xelatex, lualatex, latexmk (TinyTeX, pinned beside it) or typst
#     (Typst, pinned beside it)); docx, html and epub as their own entry points;
#   * "title: My report", and "pandoc: <its options>" lines for every other option of its
#     command line (--toc, --number-sections, --citeproc --bibliography refs.bib, --csl,
#     --template, --reference-doc, --css, --lua-filter, --filter, --defaults, -V, -M,
#     --slide-level, --track-changes, --highlight-style...), each as pandoc takes it, the files
#     they name read from the working copy; its output and log are the run's (refused).
#   It reads the documents' own images and resources (--resource-path: the document's folder
#   and the working copy) and fetches remote ones (its way out reaches public web pages); every
#   program it starts (a JSON filter, a Lua filter's os.execute, its PDF engine and what that
#   starts, rsvg-convert for an SVG picture in a LaTeX PDF on Linux) is checked at the kernel
#   first (on Windows by the jail's launcher, before each program runs). Its
#   own JSON log of warnings is written to the outputs folder. HOME is an empty folder in the
#   scratch, so no data directory of the person's is read; what TeX makes as it runs (its font
#   caches, fonts drawn at a size) goes there too, never the read-only installation.
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import json
import os
import re
import shlex
from pathlib import Path

from adapters._shared import said, scanner
from adapters._shared.injail import plain_file
from harness.entries.contract import Outcome

LOG = "pandoc-log.json"
CONVERTED = "converted"
# The output format and extension of each entry point, and what each adds.
FORMATS = {"docx": ("docx", "docx", ()),
           "html": ("html5", "html", ("--standalone", "--embed-resources",
                                      "--math-method=mathml")),
           "epub": ("epub3", "epub", ())}
# The writers' file extensions where they differ from the writer's name (pandoc's own
# defaults by output extension, reversed), for the convert entry point.
EXTENSIONS = {"html5": "html", "html4": "html", "html": "html", "epub3": "epub",
              "epub2": "epub", "epub": "epub", "markdown": "md", "gfm": "md",
              "commonmark": "md", "commonmark_x": "md", "markdown_strict": "md",
              "markdown_mmd": "md", "markdown_phpextra": "md", "latex": "tex", "beamer": "tex",
              "context": "tex", "plain": "txt", "asciidoc": "adoc", "asciidoctor": "adoc",
              "revealjs": "html", "slidy": "html", "slideous": "html", "dzslides": "html",
              "s5": "html", "chunkedhtml": "zip", "native": "native", "json": "json",
              "man": "1", "ms": "ms", "texinfo": "texi", "jats": "xml",
              "jats_archiving": "xml", "jats_articleauthoring": "xml",
              "jats_publishing": "xml", "docbook": "xml", "docbook4": "xml",
              "docbook5": "xml", "tei": "xml", "opml": "opml", "icml": "icml",
              "mediawiki": "wiki", "dokuwiki": "txt", "zimwiki": "txt", "jira": "txt",
              "xwiki": "txt", "haddock": "txt", "org": "org", "rst": "rst", "rtf": "rtf",
              "typst": "typ", "fb2": "fb2", "ipynb": "ipynb", "bibtex": "bib",
              "biblatex": "bib", "csljson": "json", "ansi": "txt", "djot": "dj",
              "markua": "md", "textile": "textile", "muse": "muse", "vimdoc": "txt",
              "xml": "xml", "pptx": "pptx", "odt": "odt", "docx": "docx", "pdf": "pdf",
              "bbcode": "txt"}
# Its readers' names (pandoc --list-input-formats, 3.14), and its writers' (pandoc
# --list-output-formats), each optionally followed by +/- extensions.
READERS = frozenset({
    "asciidoc", "bibtex", "biblatex", "bits", "commonmark", "commonmark_x", "creole",
    "csljson", "csv", "djot", "docbook", "docx", "dokuwiki", "endnotexml", "epub", "fb2",
    "gfm", "haddock", "html", "ipynb", "jats", "jira", "json", "latex", "markdown",
    "markdown_github", "markdown_mmd", "markdown_phpextra", "markdown_strict", "mdoc",
    "mediawiki", "man", "muse", "native", "odt", "opml", "org", "pod", "pptx", "ris", "rtf",
    "rst", "t2t", "textile", "tikiwiki", "tsv", "twiki", "typst", "vimwiki", "xlsx", "xml"})
WRITERS = frozenset(EXTENSIONS) - {"pdf"}
# Pandoc's options a "pandoc:" line may not give: the run's output and log.
REFUSED = frozenset({"-o", "--output", "--log", "--version", "-v", "--help", "-h",
                     "--list-input-formats", "--list-output-formats", "--list-extensions",
                     "--list-highlight-languages", "--list-highlight-styles",
                     "--print-default-template", "-D", "--print-default-data-file",
                     "--print-highlight-style", "--bash-completion"})
# GitHub-flavoured Markdown with footnotes and a YAML title block: the reader for the
# working copy's Markdown files when the task names no file and no reader.
READER = "gfm+footnotes+yaml_metadata_block"
MARKDOWN = frozenset({".md", ".markdown"})
# Pandoc options that name a file of the working copy and that pandoc opens relative to its
# working directory, not through --resource-path (unlike --template, -H, --css, --bibliography
# and --csl, which the resource path finds). For a PDF pandoc runs in its scratch, so a relative
# one of these would be looked for there and not found; they are resolved against the working
# copy here, so they work wherever pandoc runs.
FILE_OPTIONS = frozenset({"--lua-filter", "--filter", "-F", "--defaults", "-d",
                          "--metadata-file"})
# The option that writes the media a document embeds or links (--extract-media=DIR); pandoc
# creates DIR relative to its working directory, so a convert run that uses it starts in the
# outputs folder (below), where the media lands beside the converted document and is collected.
EXTRACT_MEDIA = "--extract-media"
# Folders whose Markdown is not the working copy's own.
SKIP = frozenset({"node_modules", "vendor", "site-packages"})
# Its PDF engines' folders in its installation (install.extra), first on its PATH, so
# pandoc finds each by its name as it would without Haskap: TinyTeX's programs (pdflatex,
# xelatex, lualatex, latexmk and the helpers they start), rsvg-convert (conda-forge's librsvg,
# for the SVG pictures of a LaTeX PDF; Linux only) and Typst. TinyTeX's folder is named for its
# platform (x86_64-linux, aarch64-linux, universal-darwin, windows).
TEX_BIN = Path("tex") / "bin"
RSVG = Path("rsvg") / "bin"
TYPST = Path("typst")
# The packages pandoc's default LaTeX template uses that TinyTeX lacks, and a document's babel
# languages (install.extra), in a TeX tree of their own beside TinyTeX's (TEXMFHOME).
TEXMF_EXTRA = "texmf-extra"
# Pandoc's documented exit codes (its manual, "Exit codes"), for those worth naming.
FAILED = {1: "an input could not be read or the output could not be written",
          3: "its PDF engine failed", 4: "an option was not one it takes",
          5: "its options could not be read", 6: "its options name no output format",
          21: "its input format is not one it reads", 22: "its output format is not one it "
          "writes", 23: "its PDF engine is not one it knows", 24: "its options do not fit "
          "together", 43: "its PDF engine failed", 47: "its PDF engine is not installed",
          63: "the output could not be produced", 64: "its input could not be parsed",
          65: "its input could not be parsed", 83: "a filter failed",
          92: "its input is not UTF-8 text", 97: "a data file it needs was not found",
          99: "a resource it needs was not found"}


# Returns: The task's lines: {"file", "url", "title", "from", "to"} (each only when given) and
#   "options" (the "pandoc:" lines' arguments, in order).
# Errors: ValueError for a pandoc: line it cannot read, or one that gives a refused option.
def read_task(ctx) -> dict:
    task = ctx.inputs.get("task")
    text = Path(task).read_text(encoding="utf-8") if task is not None else ""
    found: dict = {}
    for key in ("file", "url", "title", "from", "to"):
        m = re.search(rf"^\s*{key}:[ \t]*(.+?)[ \t]*$", text, re.MULTILINE | re.IGNORECASE)
        if m:
            found[key] = m.group(1).strip().strip("\"'")
    options: list[str] = []
    for m in re.finditer(r"^\s*pandoc:[ \t]*(.+?)[ \t]*$", text, re.MULTILINE | re.IGNORECASE):
        try:
            args = shlex.split(m.group(1))
        except ValueError as exc:
            raise ValueError(f"the task's pandoc: line cannot be read: {exc}") from None
        for a in args:
            flag = a.split("=", 1)[0]
            if flag in REFUSED or (flag.startswith("-o") and not flag.startswith("--")):
                raise ValueError(f"the task's pandoc: line gives {flag}: its output and log "
                                 "are the run's")
        options += args
    found["options"] = options
    return found


# Returns: ``value`` made absolute against ``root`` when it is a relative path to a file of the
#   working copy; unchanged otherwise (already absolute, or not a file there, which pandoc then
#   reports itself).
def _against(value: str, root: Path) -> str:
    if Path(value).is_absolute():
        return value
    cand = (root / value).resolve()
    if cand.is_file() and cand.is_relative_to(Path(root).resolve()):
        return str(cand)
    return value


# Returns: ``options`` with each FILE_OPTIONS value made absolute against ``root`` (the working
#   copy), so pandoc finds it wherever it runs; every other option unchanged.
def resolve_file_options(options: list[str], root: Path) -> list[str]:
    out: list[str] = []
    i = 0
    while i < len(options):
        a = options[i]
        flag, sep, value = a.partition("=")
        if sep and flag in FILE_OPTIONS:
            out.append(f"{flag}={_against(value, root)}")
        elif a in FILE_OPTIONS and i + 1 < len(options):
            out += [a, _against(options[i + 1], root)]
            i += 1
        else:
            out.append(a)
        i += 1
    return out


# Returns: Whether the task's options ask pandoc to extract a document's media (--extract-media).
def extracts_media(options: list[str]) -> bool:
    return any(a == EXTRACT_MEDIA or a.startswith(EXTRACT_MEDIA + "=") for a in options)


# Returns: ``name`` (a reader or writer with its +/- extensions) when its base is in ``names``.
# Errors: ValueError naming what it is not.
def _format(name: str, names: frozenset, what: str) -> str:
    base = re.split(r"[+-]", name, maxsplit=1)[0].lower()
    if base not in names:
        raise ValueError(f"{name!r} is not one of pandoc's {what}")
    return name


# Returns: The files of ``workspace`` the task asks for, as absolute paths: the one ``named``
#   (inside the working copy), else every Markdown file outside hidden and dependency folders,
#   README.md first, then by path.
# Errors: ValueError when the named file is not a file inside the working copy, or the working
#   copy holds no Markdown when none is named.
def sources(workspace: Path, named: str | None) -> list[Path]:
    root = Path(workspace).resolve()
    if named:
        path = (root / named).resolve()
        if not path.is_relative_to(root) or not path.is_file():
            raise ValueError(f"{named!r} is not a file of its documents")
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
        raise ValueError("its documents hold no Markdown file (.md or .markdown); name one "
                         "with a file: line")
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


# Returns: (pandoc's writer, the output's extension, what it adds) for ``ctx``'s entry point
#   and the task's "to:" line.
# Errors: ValueError for the convert entry point without one, or a writer it does not have.
def writer(ctx, task: dict) -> tuple[str, str, tuple[str, ...]]:
    point = ctx.entry_point.id
    if point in FORMATS:
        return FORMATS[point]
    to = task.get("to")
    if not to:
        raise ValueError("the convert entry point needs a to: line (a pandoc writer, or pdf)")
    if to.lower() == "pdf":
        return "pdf", "pdf", ()
    # An extension given for a writer (to: md, to: tex) names the writer pandoc picks for it.
    by_ext = {"md": "markdown", "tex": "latex", "txt": "plain", "typ": "typst",
              "adoc": "asciidoc", "htm": "html5", "wiki": "mediawiki", "xml": "docbook5"}
    to = by_ext.get(to.lower(), to)
    _format(to, WRITERS, "writers")
    base = re.split(r"[+-]", to, maxsplit=1)[0].lower()
    return to, EXTENSIONS.get(base, base), ()


# Returns: The --pdf-engine the task's pandoc: options give (the last, as pandoc takes it),
#   or None.
def pdf_engine(options: list[str]) -> str | None:
    engine = None
    for i, a in enumerate(options):
        if a == "--pdf-engine" and i + 1 < len(options):
            engine = options[i + 1]
        elif a.startswith("--pdf-engine="):
            engine = a.split("=", 1)[1]
    return engine


# Returns: The folders of ``install_dir`` that hold its PDF engines, those it has, in the order
#   they go first on its PATH.
def engine_dirs(install_dir: Path) -> list[Path]:
    tex = sorted(p for p in (install_dir / TEX_BIN).glob("*") if p.is_dir())
    return [*tex[:1], *(d for d in (install_dir / RSVG, install_dir / TYPST) if d.is_dir())]


# Returns: The environment pandoc runs with (scanner.env: its home, cache and temporary folder
#   in its scratch), its PDF engines first on its PATH, and TeX's own folders: the added
#   packages' tree (TEXMFHOME), and what TeX writes as it runs in its home (TEXMFVAR,
#   TEXMFCONFIG: TinyTeX's own configuration names its read-only installation for them, on
#   Windows too, where its texmf.cnf sets them the same way).
def environment(ctx) -> dict[str, str]:
    env = scanner.env(ctx)
    env["PATH"] = os.pathsep.join([*map(str, engine_dirs(ctx.install_dir)), env["PATH"]])
    if (ctx.install_dir / TEX_BIN).is_dir():
        home = Path(env["HOME"])
        env.update({"TEXMFHOME": str(ctx.install_dir / TEXMF_EXTRA),
                    "TEXMFVAR": str(home / ".texlive2026" / "texmf-var"),
                    "TEXMFCONFIG": str(home / ".texlive2026" / "texmf-config")})
    if (ctx.install_dir / RSVG).is_dir():
        # rsvg-convert finds the system's fonts through the system's own font settings (the
        # place built into it is a folder only its builder had).
        env["FONTCONFIG_FILE"] = "/etc/fonts/fonts.conf"
    return env


# The languages TinyTeX itself holds hyphenation patterns for (English, as "en" or "english";
# French): the only ones a Mac's or a Windows PC's TeX has, as Haskap configures the others
# (install.builds) on Linux alone.
TINYTEX_LANGS = frozenset({"en", "english", "usenglish", "american", "british", "fr",
                           "french", "francais", "acadian", "canadien"})
# Cyrillic and Greek letters, the scripts whose pdflatex fonts are the Type 1 ones (cm-super,
# cbfonts) Haskap adds on Linux alone.
NON_LATIN = re.compile("[\u0370-\u03ff\u1f00-\u1fff\u0400-\u052f]")
LANG_LINE = re.compile(r"^\s*(?:lang|mainlang|babel-lang)\s*:\s*[\"']?([A-Za-z-]+)",
                       re.MULTILINE)


# Returns: The languages a document names: the task's pandoc: options (-V/-M lang=xx,
#   --variable, --metadata) and its files' YAML lang: lines, lower-cased, region and script
#   left off.
def document_langs(options: list[str], texts: list[str]) -> set[str]:
    found: set[str] = set()
    flags = ("-V", "-M", "--variable", "--metadata")
    for i, a in enumerate(options):
        value = ""
        if a in flags and i + 1 < len(options):
            value = options[i + 1]
        elif a.split("=", 1)[0] in flags and "=" in a:
            value = a.split("=", 1)[1]
        key, _, v = value.partition("=")
        if key in ("lang", "mainlang", "babel-lang") and v:
            found.add(v)
    for t in texts:
        found.update(m.group(1) for m in LANG_LINE.finditer(t[:65536]))
    return {f.lower().split("-")[0] for f in found if f}


# Where TinyTeX's formats are used as it ships them (no install.builds), by the platform key's
# start: what a sentence about it calls the computer.
SHIPPED_TEX = {"darwin": "on a Mac", "windows": "on Windows"}


# Returns: What a Mac's or a Windows PC's TeX cannot do for this PDF, in a sentence ("" when
#   nothing applies): its TinyTeX is the project's own build, with hyphenation patterns for
#   English and French only and no Type 1 fonts for Cyrillic and Greek, both of which Haskap's
#   install adds and configures on Linux alone (a build of them, which these installs do not
#   run), so a PDF through LaTeX of another language's text is not hyphenated, and its
#   Cyrillic or Greek is not set in outline fonts there. A PDF through Typst is not affected.
def tex_note(platform: str, engine: str | None, options: list[str],
             texts: list[str]) -> str:
    where = SHIPPED_TEX.get(platform.split("-", 1)[0])
    if where is None or Path(engine or "").stem == "typst":
        return ""
    others = sorted(d for d in document_langs(options, texts) if d not in TINYTEX_LANGS)
    script = any(NON_LATIN.search(t) for t in texts)
    if not others and not script:
        return ""
    parts = []
    if others:
        parts.append("hyphenation patterns exist only for English and French, so the "
                     f"{', '.join(others)} text is not hyphenated")
    if script:
        parts.append("it has no Type 1 fonts for Cyrillic and Greek, which Haskap adds on "
                     "Linux only")
    return (f"{where} the LaTeX PDF is made with TinyTeX's own build, where "
            + "; ".join(parts) + " (a Typst PDF is not affected)")


class _Runner:

    def prepare(self, ctx):
        task = read_task(ctx)
        to, ext, extra = writer(ctx, task)
        if task.get("from"):
            _format(task["from"], READERS, "readers")
        # A folder of documents given (its "documents" input, or the person's Library files as
        # them: harness.entries.run), else the working copy.
        documents = ctx.inputs.get("documents")
        root = Path(documents) if documents is not None else ctx.workspace
        url = task.get("url")
        files = [] if url and not task.get("file") else sources(root, task.get("file"))
        name = stem(task.get("file") or (url.rstrip("/").rsplit("/", 1)[-1] if url else None))
        reader = task.get("from")
        if reader:
            _format(reader, READERS, "readers")
        elif not task.get("file") and not url:
            reader = READER
        title = task.get("title")
        meta: list[str] = []
        first = plain_file.read_text(files[0], errors="replace", within=root) if files and \
            files[0].suffix.lower() in MARKDOWN else ""
        if title:
            meta += ["--metadata", f"title={title}"]
        elif files and files[0].suffix.lower() in MARKDOWN and not has_title(first):
            # EPUB needs a title, and a standalone page's <title> is its pagetitle.
            meta += ["--metadata", f"{'title' if to == 'epub3' else 'pagetitle'}={name}"]
        resources = list(dict.fromkeys([*(str(f.parent) for f in files), str(root)]))
        pdf = to == "pdf"
        # The convert entry point's document in a folder of its own (any extension).
        out = ctx.outputs_dir / CONVERTED if ctx.entry_point.id not in FORMATS else ctx.outputs_dir
        out.mkdir(parents=True, exist_ok=True)
        # The files a pandoc: line names (a Lua filter, a defaults or metadata file) made the
        # working copy's, so pandoc finds them wherever it runs.
        options = resolve_file_options(task["options"], root)
        argv = [scanner.program(ctx), *(("--from", reader) if reader else ()),
                # A PDF as pandoc makes one (its default, pdflatex, or the --pdf-engine a
                # pandoc: line names, found on its PATH). Typst reads the pictures pandoc
                # extracts by their absolute paths: its root is the jail's /.
                "--to", to,
                *(("--pdf-engine-opt=--root=/",) if pdf and Path(
                    pdf_engine(task["options"]) or "").stem == "typst" else ()),
                # (Its search path's folders are separated as the platform's PATH is: ";"
                # on Windows, ":" elsewhere.)
                "--wrap=none", *extra, *meta, "--resource-path", os.pathsep.join(resources),
                *options,
                "--log", str(ctx.outputs_dir / LOG),
                "--output", str(out / f"{name}.{ext}"),
                *(map(str, files) if files else (url,))]
        # A home and data folder of its own, empty: no user data directory, templates or
        # defaults of the person's are read.
        # Where it starts: a PDF in its scratch, where it writes its PDF engine's intermediate
        # file; a convert that extracts media in the outputs folder, so a relative
        # --extract-media path lands beside the document (collected, read as a relative link);
        # otherwise the working copy (the files its options name are the working copy's).
        chdir = ctx.scratch if pdf else (out if extracts_media(options) else root)
        plan = scanner.plan(ctx, argv, environment(ctx), chdir=chdir,
                            ro=(Path(documents),) if documents is not None else ())
        return said.plan(plan, ["pandoc reads your document"], [
            "pandoc wrote the new document",
            *(["pandoc put its styles inside the page"] if ctx.entry_point.id == "html" else []),
            "pandoc kept what it warned about"])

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
        detail += "."
        if document is not None and document.path.suffix.lower() == ".pdf":
            detail += self._tex_note(ctx)
        return Outcome(status="completed", outputs=outputs, detail=detail)

    # Returns: " Note: ..." for what a Mac's or a Windows PC's TeX cannot do for this task's PDF
    #   (tex_note).
    def _tex_note(self, ctx) -> str:
        from harness.entries import install

        try:
            task = read_task(ctx)
            documents = ctx.inputs.get("documents")
            root = Path(documents) if documents is not None else ctx.workspace
            files = [] if task.get("url") and not task.get("file") \
                else sources(root, task.get("file"))
            texts = [plain_file.read_text(f, errors="replace", within=root)[:262144]
                     for f in files[:50]]
            why = tex_note(install.platform_key(), pdf_engine(task["options"]),
                           task["options"], texts)
        except (OSError, ValueError):
            return ""
        return f" Note: {why}." if why else ""


RUNNER = _Runner()
