# adapters/vale_adapter/runner.py
# Purpose: How Haskap starts Vale (its project's own pinned release build, unmodified) and
#   reads how it ended. Everything is set through its documented options: the working copy's
#   files of every format it reads (FORMATS) checked against Vale's own rules and the pinned styles the task
#   picks (Microsoft by default; Google, write-good, proselint, Readability and alex too),
#   by Haskap's configuration alone (--config; its global configuration is not read), every
#   alert reported (suggestions too), as Vale's JSON. Its alerts are also written as SARIF
#   2.1.0 (error, warning and suggestion as error, warning and note), so it can act as a check
#   (harness.checks.findings).
#   In a person's own run a project with a .vale.ini of its own is checked by it, as Vale
#   checks it (its styles, vocabularies and globs, its inline comments honoured), in the
#   working copy itself; a "vale: --config <file of the working copy>" line names that
#   configuration where it is not at the top (docs/.vale.ini), treated as the project's own
#   (its packages synced the same way), and the person's Library files are checked beside the
#   working copy's. The task's "vale:" lines give its other options (--minAlertLevel,
#   --filter, --glob, --ext...). Acting as a check (RunContext.as_check), and for a project
#   with no configuration of its own, its prose files are copied into the scratch (and only
#   they), so a .vale.ini or styles of its own are not read, and acting as a check its inline
#   `<!-- vale off -->` comments are made inert in the copy (the same lines, so every alert's
#   line is the file's own).
#   A project whose configuration names packages (its .vale.ini's Packages) is copied into the
#   scratch, and Vale's own `vale sync` fetches them from their publishers (its package
#   library on GitHub, or the URL each names) through the jail's one way out into the copy's
#   StylesPath before it runs there, as its documentation has a project run it; acting as a
#   check nothing is fetched. Its other commands are entry points of their own: `fix`
#   (`vale fix --apply`: every alert with one unambiguous fix fixed in the working copy, its
#   report of what it applied and skipped kept), `metrics` (`vale ls-metrics`: each file's
#   words, sentences, paragraphs and markup counts, as its JSON) and `test` (`vale test`: the
#   test cases a person keeps beside their own Vale rules run and reported as JSON, with
#   --coverage where asked).
#   Every format Vale reads is read (FORMATS): those it parses itself (Markdown, MDX, MyST,
#   Quarto, QDoc, Org, HTML, notebooks, text, and source code's comments by the pinned
#   tree-sitter grammars), and those it reads through another program, each pinned in its
#   installation and found on its PATH as Vale looks for it (READERS: Docutils' rst2html,
#   Asciidoctor on Ruby, the DITA Open Toolkit on Java, xsltproc, typst2vast). Haskap's own
#   configuration checks every one of them but XML, which Vale reads only through the XSLT
#   transform a project's own configuration names; a project's own configuration reads them
#   all, XML too. A project with DITA files is checked in a copy of it in the scratch, since
#   Vale writes its DITA map beside them.
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import dataclasses
import json
import os
import re
import shutil
import sys
from pathlib import Path

from adapters._shared import outputs as collect_outputs
from adapters._shared import said, scanner
from harness.entries.contract import Outcome

# What its jail says of its steps, for its graph (adapters/_shared/said.py; its manifest's
# signals): Vale itself says nothing of them.
READS = "Vale reads your text files"
CHECKED = ("Vale applied its styles", "Vale wrote its findings")

SHIM = Path(__file__).resolve().parent / "shim" / "haskap_vale_run.py"
REPORT = "vale.json"
# The reports of its other commands: `fix --apply`, `ls-metrics` and `test`.
FIX_REPORT = "vale-fix.json"
METRICS = "vale-metrics.json"
TEST_REPORT = "vale-test.json"
# The names its configuration search looks for at the top of a project, in its order
# (internal/core/config.go: configNames, then nestedConfigNames).
CONFIG_NAMES = (".vale", "_vale", "vale.ini", ".vale.ini", "_vale.ini", ".config/vale.ini")
# The folders Vale itself never walks (internal/core/util.go), left out of the run's copy of
# a project it syncs packages for.
NOT_WALKED = {"node_modules", ".git"}
# The most a project copied for its packages may hold.
MAX_PROJECT_BYTES = 1024 * 1024 * 1024
# Each format Haskap's own configuration checks, by Vale's own patterns of a file's extension
#   (internal/core/format.go: FormatByExtension, matched against "." and the extension, case
#   and all), and the program of READERS Vale reads it through (None: Vale parses it itself).
#   XML (.xml, .xsd) is left out: Vale reads it only through the XSLT transform a project's
#   own configuration names (Transform); its data formats (YAML, JSON, TOML) too, which Vale
#   reads as prose only by a project's own [formats] or views.
FORMATS = (
    # Markup and text.
    (r"\.(?:md|mdown|markdown|markdn|[Rr]md)$", None),
    (r"\.(?:mdx)$", None),
    (r"\.(?:myst)$", None),
    (r"\.(?:qdoc|qdocinc)$", None),
    (r"\.(?:qmd)$", None),
    (r"\.(?:org)$", None),
    (r"\.(?:html|htm|shtml|xhtml)$", None),
    (r"\.(?:ipynb)$", None),
    (r"\.(?:txt)$", None),
    (r"\.(?:adoc|asciidoc|asc)$", "asciidoctor"),
    (r"\.(?:rst|rest)$", "rst2html"),
    (r"\.(?:dita)$", "dita"),
    (r"\.(?:typ)$", "typst2vast"),
    # Source code: its comments (and docstrings), by its tree-sitter grammar.
    (r"\.(?:[rc]?py[3w]?|[Ss][Cc]onstruct)$", None),
    (r"\.(?:clj|cljs|cljc|cljd)$", None),
    (r"\.(?:cpp|cc|c|cp|cxx|c\+\+|h|hpp|h\+\+)$", None),
    (r"\.(?:css)$", None),
    (r"\.(?:cs|csx)$", None),
    (r"\.(?:ex|exs)$", None),
    (r"\.(?:go)$", None),
    (r"\.(?:hs)$", None),
    (r"\.(?:java|bsh)$", None),
    (r"\.(?:jl)$", None),
    (r"\.(?:kt|kts)$", None),
    (r"\.(?:js|jsx|mjs|cjs)$", None),
    (r"\.(?:lua)$", None),
    (r"\.(?:qml)$", None),
    (r"\.(?:php)$", None),
    (r"\.(?:pl|pm|pod)$", None),
    (r"\.(?:proto)$", None),
    (r"\.(?:ps1|psm1|psd1)$", None),
    (r"\.(?:rb|Gemfile|Rakefile|Brewfile|gemspec)$", None),
    (r"\.(?:rs)$", None),
    (r"\.(?:r|R)$", None),
    (r"\.(?:sass|scss|less)$", None),
    (r"\.(?:scala|sbt)$", None),
    (r"\.(?:swift)$", None),
    (r"\.(?:ts|tsx|mts|cts)$", None),
)
# The programs Vale reads other formats through, each by the names it looks for on its PATH
#   (internal/lint: rst.go rstExe, adoc.go, dita.go, xml.go, typst.go): the files of the
#   installation it needs (all of them there, else the format is not read here), and the
#   installation's folders put on Vale's PATH for it. rst2html and xsltproc are started
#   through a launcher of the run's own (launchers).
READERS = {
    "rst2html": (("venv/bin/python",), ()),
    "asciidoctor": (("ruby/bin/ruby", "asciidoctor/bin/asciidoctor"),
                    ("ruby/bin", "asciidoctor/bin")),
    "dita": (("jre/bin/java", "dita-ot/bin/dita"), ("jre/bin", "dita-ot/bin")),
    "xsltproc": (("xslt/bin/xsltproc",), ()),
    "typst2vast": (("typst2vast/typst2vast",), ("typst2vast",)),
}
# Where the tree-sitter grammars are in the installation (its styles' config/grammars, where
# `vale sync` puts them), named to Vale for a project's own StylesPath too
# (VALE_GRAMMARS_PATH, internal/lint/code_ts.go: grammarLoader).
GRAMMARS = "styles/config/grammars"
# Folders that are not the project's own writing.
SKIPPED = {".git", "node_modules", ".venv", "venv", "site-packages", ".tox", "dist", "build"}
MAX_BYTES = 256 * 1024 * 1024
# Its inline switches (`<!-- vale off -->`, `<!-- vale Microsoft.We = NO -->`), made inert.
SWITCH = re.compile(r"<!--(\s*)vale\b", re.IGNORECASE)
LEVELS = {"error": "error", "warning": "warning", "suggestion": "note"}
# The style packages installed with it; the task may pick any of them.
STYLES = ("Microsoft", "Google", "write-good", "proselint", "Readability", "alex")
DEFAULT_STYLES = ("Microsoft",)
# Its own exit codes with --no-exit: 0 it ran (alerts or none); anything else, it failed.
FAILED = {1: "it could not run (a bad option, configuration or file)",
          2: "it could not run (a bad option, configuration or file)"}
# Its options the task may not give: the run's report and its apply switch (the fix entry
# point's); and, acting as a check, what would read another configuration or leave alerts or
# files out. In a person's own run `--config` names the project's configuration (own_config,
# below); acting as a check it is refused.
REFUSED = ("--output", "--no-exit", "--apply")
CHECK_REFUSED = ("--config", "--minAlertLevel", "--filter", "--glob", "--ext",
                 "--ignore-syntax", "--sources")


# Copies the prose files of ``workspace`` (no links, nothing in SKIPPED) into ``dest`` at the
#   same paths, each inline switch made inert.
# Returns: How many it copied.
# Errors: ValueError past MAX_BYTES.
def copy_prose(workspace: Path, dest: Path, inert: bool = True,
               read: frozenset[str] | None = None) -> int:
    n = size = 0
    for p in sorted(workspace.rglob("*")):
        rel = p.relative_to(workspace)
        if (not checked(p.name, read) or p.is_symlink() or not p.is_file()
                or SKIPPED.intersection(rel.parts[:-1])):
            continue
        size += p.stat().st_size
        if size > MAX_BYTES:
            raise ValueError(f"the working copy's prose is over {MAX_BYTES >> 20} MB")
        (dest / rel).parent.mkdir(parents=True, exist_ok=True)
        text = p.read_text(encoding="utf-8", errors="replace")
        (dest / rel).write_text(SWITCH.sub(r"<!--\1haskap-ignored", text) if inert else text,
                                encoding="utf-8")
        n += 1
    return n


# Returns: Whether Haskap's own configuration checks a file named ``name``: its extension is
#   one of FORMATS (as Vale reads extensions: from the last dot), read by Vale itself or by a
#   program in ``read`` (all of READERS when None).
def checked(name: str, read: frozenset[str] | None = None) -> bool:
    dot = name.rfind(".")
    if dot < 0:
        return False
    ext = name[dot:]
    for pattern, reader in FORMATS:
        if re.search(pattern, ext):
            return reader is None or read is None or reader in read
    return False


# Returns: The programs of READERS installation ``inst`` holds (on a Mac, xsltproc is the
#   computer's own /usr/bin/xsltproc).
def readers(inst: Path) -> frozenset[str]:
    found = {name for name, (files, _path) in READERS.items()
             if all((inst / f).is_file() for f in files)}
    if Path("/usr/bin/xsltproc").is_file() and sys.platform == "darwin":
        found.add("xsltproc")
    return frozenset(found)


# Writes the run's launchers into folder ``bin`` (first on Vale's PATH) for the programs of
#   ``read`` that need one, as their own installers would write them: rst2html, Docutils'
#   own command (its console script, as pip writes it), its first line naming the
#   installation's Python, which Vale reads to keep one Python reading every document
#   (internal/lint/rst.go: rstInterpreter); xsltproc, Ubuntu's build, with its libraries'
#   folder named (its build names none of its own).
# Returns: ``bin``.
def launchers(inst: Path, bin: Path, read: frozenset[str]) -> Path:
    import shlex

    bin.mkdir(parents=True, exist_ok=True)
    made = {}
    if "rst2html" in read:
        made["rst2html"] = (f"#!{inst / 'venv' / 'bin' / 'python'}\n"
                            "import sys\nfrom docutils.core import rst2html\n"
                            "if __name__ == '__main__':\n    sys.exit(rst2html())\n")
    if "xsltproc" in read and (inst / "xslt" / "bin" / "xsltproc").is_file():
        made["xsltproc"] = ("#!/bin/sh\nLD_LIBRARY_PATH="
                            f"{shlex.quote(str(inst / 'xslt' / 'lib'))} exec "
                            f"{shlex.quote(str(inst / 'xslt' / 'bin' / 'xsltproc'))} \"$@\"\n")
    for name, text in made.items():
        (bin / name).write_text(text, encoding="utf-8")
        (bin / name).chmod(0o755)
    return bin


# Returns: (Vale's environment's PATH, JAVA_HOME and VALE_GRAMMARS_PATH for installation
#   ``inst`` with the programs ``read``, their launchers in ``bin``; what its jail must read
#   besides the installation: the Python its rst2html runs on).
def reading_env(inst: Path, bin: Path, read: frozenset[str]) -> tuple[dict[str, str],
                                                                     tuple[Path, ...]]:
    from harness.entries import install

    path = [str(launchers(inst, bin, read))]
    path += [str(inst / d) for name in sorted(read) for d in READERS[name][1]]
    # (Joined as this system joins PATH: a Windows folder holds a colon.)
    env = {"PATH": os.pathsep.join([*dict.fromkeys(path), "/usr/bin", "/bin"]),
           "VALE_GRAMMARS_PATH": str(inst / GRAMMARS)}
    if "dita" in read:
        env["JAVA_HOME"] = str(inst / "jre")
    interpreter = install.interpreter_root(inst) if "rst2html" in read else None
    return env, (interpreter,) if interpreter else ()


# Returns: Whether ``workspace`` holds a DITA file Vale would read (not in NOT_WALKED).
def has_dita(workspace: Path) -> bool:
    return any(p.is_file() and not p.is_symlink()
               and not NOT_WALKED.intersection(p.relative_to(workspace).parts)
               for p in workspace.rglob("*.dita"))


# Returns: The styles the task picks ("styles: Google, write-good"), else DEFAULT_STYLES.
# Errors: ValueError naming a style that is not installed.
def styles(ctx) -> tuple[str, ...]:
    task = ctx.inputs.get("task")
    text = Path(task).read_text(encoding="utf-8") if task is not None else ""
    m = re.search(r"^\s*styles?:\s*(.+?)\s*$", text, re.MULTILINE | re.IGNORECASE)
    if not m:
        return DEFAULT_STYLES
    known = {s.lower(): s for s in STYLES}
    picked = [s.strip() for s in m.group(1).split(",") if s.strip()]
    unknown = [s for s in picked if s.lower() not in known]
    if unknown or not picked:
        raise ValueError(f"no Vale style {', '.join(unknown) or '(none named)'} is installed "
                         f"(installed: {', '.join(STYLES)})")
    return tuple(dict.fromkeys(known[s.lower()] for s in picked))


# Returns: (``options`` without its --config, the file it named or None): given as
#   "--config x" or "--config=x".
def take_config(options: list[str]) -> tuple[list[str], str | None]:
    out: list[str] = []
    value = None
    i = 0
    while i < len(options):
        a = options[i]
        if a == "--config" and i + 1 < len(options):
            value, i = options[i + 1], i + 2
            continue
        if a.startswith("--config="):
            value = a.split("=", 1)[1]
        else:
            out.append(a)
        i += 1
    return out, value


# Returns: The configuration file the vale: --config line names, by its absolute path, as Vale
#   reads a --config path from where it starts (the working copy).
# Errors: ValueError when it is not a file of the working copy.
def config_file(workspace: Path, named: str) -> Path:
    ws = Path(workspace).resolve()
    path = (ws / named).resolve()
    if not path.is_relative_to(ws) or not path.is_file():
        raise ValueError(f"the Vale config {named!r} is not a file of the working copy")
    return path


# Returns: The project's own configuration file at the top of ``workspace`` (the first of
#   CONFIG_NAMES that is a regular file), or None.
def project_config(workspace: Path) -> Path | None:
    for name in CONFIG_NAMES:
        p = workspace / name
        if p.is_file() and not p.is_symlink():
            return p
    return None


# Returns: (the packages configuration file ``ini`` names in its Packages, as Vale reads them
#   (internal/core/config.go: GetPackages: its core section's Packages, comma-separated),
#   its StylesPath as written, or "").
def packages(ini: Path) -> tuple[list[str], str]:
    found, path, section = [], "", ""
    for line in ini.read_text(encoding="utf-8", errors="replace").splitlines():
        s = line.strip()
        if s.startswith("["):
            section = s
            continue
        if section or "=" not in s or s.startswith((";", "#")):
            continue
        key, _, value = s.partition("=")
        if key.strip() == "Packages":
            found = [p.strip() for p in value.split(",") if p.strip()]
        elif key.strip() == "StylesPath" and not path:
            path = value.strip()
    return found, path


# Returns: The hosts the packages ``names`` fetch from beyond its manifest's own (each one a
#   URL names: Vale fetches it as given).
# Errors: ValueError for a URL that is not https (its way out is 443 only).
def package_hosts(names: list[str]) -> tuple[str, ...]:
    from urllib.parse import urlsplit

    hosts = []
    for name in names:
        if "://" not in name:
            continue
        u = urlsplit(name)
        if u.scheme != "https" or not u.hostname:
            raise ValueError(f"Vale's package {name!r} is fetched over https only here")
        hosts.append(u.hostname.lower())
    return tuple(dict.fromkeys(hosts))


# Copies ``workspace`` (no links, not NOT_WALKED) into ``dest``, at the same paths.
# Errors: ValueError past MAX_PROJECT_BYTES.
def copy_project(workspace: Path, dest: Path) -> None:
    size = 0
    for p in sorted(workspace.rglob("*")):
        rel = p.relative_to(workspace)
        if NOT_WALKED.intersection(rel.parts) or p.is_symlink() or not p.is_file():
            continue
        size += p.stat().st_size
        if size > MAX_PROJECT_BYTES:
            raise ValueError(f"the project is over {MAX_PROJECT_BYTES >> 20} MB to copy for "
                             "its Vale packages")
        (dest / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(p, dest / rel)


# Returns: The prose files of ``workspace`` copy_prose would copy, as paths relative to it.
def prose_files(workspace: Path, read: frozenset[str] | None = None) -> list[str]:
    return [p.relative_to(workspace).as_posix() for p in sorted(workspace.rglob("*"))
            if checked(p.name, read) and not p.is_symlink() and p.is_file()
            and not SKIPPED.intersection(p.relative_to(workspace).parts[:-1])]


# Why a reader's files are not checked where its program is not in the installation (readers):
#   said to the person, not left as files that silently have no alerts.
UNREAD_WHY = {
    "typst2vast": ("Typst files (.typ) were not checked: Vale reads them through typst2vast, "
                   "which its project publishes only as a crate to build from source, and "
                   "Haskap builds it on Linux only (it builds nothing from source on a Mac or "
                   "Windows), so there is no typst2vast on this computer; run the check on "
                   "Linux to read them"),
}


# Returns: A sentence for each reader of READERS whose program ``read`` lacks and whose files
#   (counted in ``workspace`` and, when given, the Library's ``library``) Vale would have
#   checked: how many were left out and why ("" in the list for none).
def unread_words(workspace: Path, read: frozenset[str], library: Path | None = None) -> list[str]:
    counts: dict[str, int] = {}
    for root in (workspace, library):
        if root is None or not Path(root).is_dir():
            continue
        for p in Path(root).rglob("*"):
            if (p.is_symlink() or not p.is_file()
                    or SKIPPED.intersection(p.relative_to(root).parts[:-1])):
                continue
            if checked(p.name) and not checked(p.name, read):
                reader = next((r for pat, r in FORMATS
                               if re.search(pat, p.name[p.name.rfind("."):])), "")
                counts[reader] = counts.get(reader, 0) + 1
    return [f"{n} " + UNREAD_WHY.get(r, f"files that need {r} were not checked: it is not "
                                         "installed on this computer")
            for r, n in sorted(counts.items())]


# Returns: ``detail`` followed by what the installation could not read (unread_words) for
#   this run's working copy and Library files.
def with_unread(ctx, detail: str) -> str:
    try:
        words = unread_words(Path(ctx.workspace), readers(ctx.install_dir),
                             Path(ctx.inputs["library"]) if (ctx.inputs or {}).get("library")
                             is not None else None)
    except (OSError, AttributeError, KeyError, TypeError):
        return detail
    return detail + "".join(f" Note: {w}." for w in words)


# Returns: Vale's command for entry point ``point`` ("fix": `fix --apply`; otherwise its lint,
#   every alert reported as JSON, its status 0 whatever it finds) on ``targets``, after
#   ``config`` (its --config, or none) and the task's ``options``.
def command(vale: str, point: str, config: list[str], options: list[str],
            targets: list[str]) -> list[str]:
    if point == "fix":
        return [vale, *config, "--no-global", *options, "--output", "JSON", "fix", "--apply",
                *targets]
    return [vale, *config, "--no-global", "--no-exit", "--no-wrap", *options, "--output",
            "JSON", *targets]


class _Runner:

    def prepare(self, ctx):
        inst = ctx.install_dir
        point = getattr(getattr(ctx, "entry_point", None), "id", "lint")
        own = scanner.honours_project(ctx)
        options = scanner.task_options(ctx, "vale", REFUSED + (() if own else CHECK_REFUSED))
        # A person's own --config names the project's configuration (treated as project_config
        # below), wherever in the working copy it is; acting as a check it is refused above.
        own_config = None
        if own:
            options, named = take_config(options)
            if named is not None:
                own_config = config_file(ctx.workspace, named)
        vale = str(scanner.program(ctx))
        out = ctx.outputs_dir / {"fix": FIX_REPORT, "metrics": METRICS,
                                 "test": TEST_REPORT}.get(point, REPORT)
        # A shell started as `exec`, the arguments passed as arguments: its JSON kept whole.
        run = ["/bin/sh", "-c", 'exec "$@" > "$HASKAP_VALE_JSON"', "sh"]
        # The programs it reads other formats through, on its PATH (and their launchers).
        read = readers(inst)
        reading, more = reading_env(inst, ctx.scratch / "readers", read)
        env = scanner.env(ctx, HASKAP_VALE_JSON=str(out), **reading)
        if point == "metrics":
            # Its ls-metrics reads no configuration (cmd/vale/command.go: printMetrics), only
            # its --glob and --normalize; the working copy itself, or the Library's files
            # given (a folder, else the file's).
            given = ctx.inputs.get("library")
            where = Path(given) if given is not None else None
            if where is not None and where.is_file():
                where = where.parent
            argv = [*run, vale, *options, "ls-metrics", str(where) if where else "."]
            return said.plan(scanner.plan(ctx, argv, env,
                                          ro=[*more, *([where] if where else [])]),
                             [READS], ["Vale counted each file"])
        if point == "test":
            # Its `vale test`: the test cases kept beside a style's rules (its tests: list or a
            # .test.yml file) run and reported as JSON, with --coverage where the task asks.
            # The working copy's rule folders, or the Library's, read-only.
            given = ctx.inputs.get("library")
            where = Path(given) if given is not None else None
            if where is not None and where.is_file():
                where = where.parent
            argv = [*run, vale, "--no-global", "--output", "JSON", *options, "test",
                    str(where) if where else "."]
            return said.plan(scanner.plan(ctx, argv, env,
                                          ro=[*more, *([where] if where else [])]),
                             ["Vale runs the styles' test cases"],
                             ["Vale compared the alerts with what they expect"], (0, 1))
        writes = point == "fix"
        checked = CHECKED[:1] if writes else CHECKED
        config = own_config or (project_config(ctx.workspace) if own else None)
        library = (getattr(ctx, "inputs", None) or {}).get("library")
        if config is not None:
            names, styles_path = packages(config)
            # A --config the person named is passed as its path; a top-level .vale.ini Vale
            # finds itself (chdir). The person's Library files are a second target besides ".".
            flag = ["--config", str(own_config)] if own_config is not None else []
            lib_target = [str(Path(library).resolve())] if library is not None else []
            if not names and not has_dita(ctx.workspace):
                # The project's own configuration, in the working copy itself.
                argv = [*run, *command(vale, point, flag, options, [".", *lib_target])]
                return said.plan(scanner.plan(
                    ctx, argv, env, ro=(*more, *([Path(library)] if library is not None else [])),
                    writes=writes), [READS], checked)
            # Its packages, synced by Vale into its StylesPath in a copy of the project (the
            # working copy stays as it is), then its command there; a fix's change written
            # back to the working copy. A project with DITA files is checked in the copy too:
            # Vale writes the map it reads them by (and a copy of one its ignore patterns
            # change) beside them (internal/lint/dita.go: prepareDITA).
            project = ctx.scratch / "project"
            if project.exists():
                shutil.rmtree(project)
            project.mkdir(parents=True)
            copy_project(ctx.workspace, project)
            sync = ["--sync"] if names else []
            if styles_path and not Path(styles_path).is_absolute():
                sync += ["--styles", str(project / config.parent.relative_to(ctx.workspace)
                                         / styles_path)]
            back = ["--back", str(ctx.workspace)] if writes else []
            # A named --config in the copy is at the same path as in the working copy; the
            # Library's files are a second target, read-only.
            copy_flag = (["--config", str(project / own_config.relative_to(ctx.workspace))]
                         if own_config is not None else [])
            # Its helper syncs, then runs its command (and writes a fix back).
            argv = ["/usr/bin/python3", "-I", str(SHIM), "--out", str(out), *sync, *back, "--",
                    *command(vale, point, copy_flag, options, [".", *lib_target])]
            plan = scanner.plan(ctx, argv, env, ro=(SHIM, *more, *([Path(library)] if library
                                                                   is not None else [])),
                                chdir=project, writes=writes)
            return dataclasses.replace(plan, hosts=package_hosts(names)) if names else plan
        # Haskap's own configuration: every file it copies (or fixes) is one of FORMATS whose
        # reader is here, so one section reads them all.
        ini = ctx.scratch / "haskap-vale.ini"
        ini.write_text(f"StylesPath = {inst / 'styles'}\nMinAlertLevel = suggestion\n\n"
                       "[*]\nBasedOnStyles = " + ", ".join(("Vale", *styles(ctx))) + "\n",
                       encoding="utf-8")
        mine = ["--config", str(ini)]
        if writes:
            # Its fixes in the working copy itself, to its prose files (those a lint checks;
            # with none, an empty folder, so no other file is read).
            none = ctx.scratch / "no-prose"
            none.mkdir(parents=True, exist_ok=True)
            argv = [*run, *command(vale, point, mine, options,
                                   prose_files(ctx.workspace, read) or [str(none)])]
            return said.plan(scanner.plan(ctx, argv, env, ro=more, writes=True), [READS],
                             checked)
        prose = ctx.scratch / "prose"
        if prose.exists():
            shutil.rmtree(prose)
        prose.mkdir(parents=True)
        copy_prose(ctx.workspace, prose, inert=not own, read=read)
        library = (getattr(ctx, "inputs", None) or {}).get("library")
        if library is not None:
            # The person's Library files too, beside the working copy's (library/).
            copy_prose(Path(library), prose / "library", inert=not own, read=read)
        argv = [*run, *command(vale, point, mine, options, ["."])]
        return said.plan(scanner.plan(ctx, argv, env, ro=more, chdir=prose), [READS], checked)

    def interpret(self, ctx, returncode, outputs, problems):
        point = getattr(getattr(ctx, "entry_point", None), "id", "lint")
        if point in ("fix", "metrics", "test"):
            return self._other(ctx, point, returncode, outputs, problems)
        if returncode != 0:
            why = FAILED.get(returncode, "")
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail=f"Vale exited with status {returncode}"
                           + (f": {why}" if why else "."))
        # Its findings as SARIF are written below, from its JSON.
        problems = tuple(p for p in problems if p != "findings: not produced")
        report = ctx.outputs_dir / REPORT
        try:
            data = json.loads(report.read_text(encoding="utf-8") or "{}")
        except (OSError, ValueError):
            data = None
        if problems or not isinstance(data, dict):
            return Outcome(status="failed", outputs=outputs,
                           problems=problems or (f"{REPORT}: not Vale's JSON",),
                           detail="Vale ran but its report is not usable.")
        (ctx.outputs_dir / scanner.FINDINGS).write_text(json.dumps(sarif(data), indent=1),
                                                        encoding="utf-8")
        outputs, problems = collect_outputs.collect(ctx)
        if problems:
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail="Vale ran but its findings could not be written.")
        n = sum(len(v) for v in data.values() if isinstance(v, list))
        return Outcome(status="completed", outputs=outputs,
                       detail=with_unread(ctx, f"Vale found {n} prose alerts"
                                          + ("." if n else " (none)." )))

    # Returns: How its `fix --apply`, `ls-metrics` or `test` run ended, from its status and JSON.
    def _other(self, ctx, point, returncode, outputs, problems):
        name = {"fix": FIX_REPORT, "metrics": METRICS, "test": TEST_REPORT}[point]
        try:
            text = (ctx.outputs_dir / name).read_text(encoding="utf-8").strip()
            # (Its fix prints null when no file had an alert to fix.)
            data = json.loads(text) if text else None
            usable = data is not None or point == "fix"
        except (OSError, ValueError):
            data, usable = None, False
        if point == "test":
            # `vale test` exits 1 when cases fail (they ran and reported) and 2 when a case
            # could not run (a broken configuration); its report is a JSON object.
            if returncode in (0, 1) and isinstance(data, dict):
                passed, failed = int(data.get("passed") or 0), int(data.get("failed") or 0)
                uncovered = data.get("uncovered") or []
                return Outcome(status="completed", outputs=outputs, problems=problems,
                               detail=f"Vale ran its test cases: {passed} passed, {failed} "
                                      "failed" + (f"; {len(uncovered)} rules uncovered."
                                                  if uncovered else "."))
            why = FAILED.get(returncode, "its report is not usable")
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail=f"Vale test exited with status {returncode}: {why}.")
        if returncode != 0 or not usable:
            why = FAILED.get(returncode, "")
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail=f"Vale exited with status {returncode}"
                           + (f": {why}" if why else "") + ("." if returncode else
                                                            ", its report not usable."))
        if point == "metrics":
            return Outcome(status="completed", outputs=outputs, problems=problems,
                           detail="Vale counted the words, sentences and markup of the "
                                  "working copy's files.")
        rows = data if isinstance(data, list) else []
        applied = sum(int(r.get("Applied") or 0) for r in rows if isinstance(r, dict))
        skipped = sum(len(r.get("Skipped") or []) for r in rows if isinstance(r, dict))
        return Outcome(status="completed", outputs=outputs, problems=problems,
                       detail=with_unread(ctx, f"Vale applied {applied} fixes"
                                          + (f"; {skipped} alerts had no single fix and were "
                                             "left." if skipped else ".")))


# Returns: Vale's JSON ``data`` ({file: [alert, ...]}) as a SARIF 2.1.0 log: each alert a
#   result of its check, at its file (relative to the working copy), line and columns.
def sarif(data: dict) -> dict:
    results, rules = [], {}
    for where, alerts in sorted(data.items()):
        for a in alerts if isinstance(alerts, list) else ():
            if not isinstance(a, dict):
                continue
            check = str(a.get("Check") or "Vale")
            rules.setdefault(check, {"id": check, "shortDescription": {"text": check},
                                     **({"helpUri": a["Link"]} if a.get("Link") else {})})
            region = {}
            if isinstance(a.get("Line"), int):
                region["startLine"] = a["Line"]
            span = a.get("Span")
            if isinstance(span, list) and len(span) == 2 and all(isinstance(s, int)
                                                                   for s in span):
                region["startColumn"], region["endColumn"] = span[0], span[1] + 1
            loc = {"artifactLocation": {"uri": str(where).removeprefix("./")}}
            if region:
                loc["region"] = region
            results.append({"ruleId": check,
                            "level": LEVELS.get(str(a.get("Severity")), "warning"),
                            "message": {"text": str(a.get("Message") or check)},
                            "locations": [{"physicalLocation": loc}]})
    return {"version": scanner.SARIF_VERSION,
            "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
            "runs": [{"tool": {"driver": {"name": "Vale", "rules": list(rules.values())}},
                      "results": results}]}


RUNNER = _Runner()
