# adapters/markdownlint_cli2_adapter/runner.py
# Purpose: How Haskap starts markdownlint-cli2 (its pinned npm release, unmodified, on the
#   pinned Node) and reads how it ended. Everything is set through its documented options, its
#   findings written as SARIF 2.1.0 by its own SARIF formatter. In a person's own run it runs
#   in the working copy itself (read-only), started as its own bin starts it
#   (shim/haskap_markdownlint_run.mjs), so it reads the project's configuration as it reads
#   it: its .markdownlint-cli2.{jsonc,yaml,cjs,mjs} and .markdownlint.{jsonc,json,yaml,yml,
#   cjs,mjs} files in every folder, their extends, ignores, globs, gitignore and inline
#   comments, its custom rules, markdown-it plugins and output formatters (a report file one
#   writes goes into the run's outputs, reports/), Haskap's SARIF formatter added beside them
#   (its optionsOverride, with no fix). Its "fix" entry point runs its --fix on a copy of the
#   working copy itself, the change its result. Acting as a check (RunContext.as_check) the
#   checked project cannot switch its rules off or run its code: its Markdown files (and only
#   they) are copied into the scratch and linted by Haskap's own configuration, markdownlint's
#   default rules, the only one, so its .markdownlint* and .markdownlint-cli2* files (a .cjs or
#   .mjs one included) and .gitignore are not read, its custom rules, plugins and formatters
#   are not loaded, and its inline `<!-- markdownlint-disable -->` comments are not honoured
#   (noInlineConfig).
#   In a person's own run the custom rules, markdown-it plugins and output formatters its
#   options files name are loaded as it loads them: a relative path from the project itself
#   (read-only), a package name from the project's own node_modules, or, where the project
#   has not installed one a .jsonc or .yaml options file names, from npm's registry:
#   installed at run time (its lockfile's version, else its package.json's, else the latest)
#   by the pinned npm, scripts never run, through the jail's one way out into the run's
#   scratch, where Node finds it (NODE_PATH). A .cjs or .mjs options or configuration file is
#   code, so what it needs is learnt by running it in the jail first
#   (shim/haskap_markdownlint_needs.mjs: each package it requires or imports that cannot be
#   found recorded by a module hook, then each customRules, markdownItPlugins and
#   outputFormatters name of the options it exports that does not resolve), those packages
#   installed the same way before markdownlint-cli2 starts.
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import json
import os
import re
import shutil
import sys
from pathlib import Path

from adapters._shared import scanner

# Its pinned Node (install.extra; Windows' build is node.exe at the top of its folder).
NODE = "node/node.exe" if sys.platform == "win32" else "node/bin/node"
# Its pinned npm (install.data).
NPM = "npm/bin/npm-cli.js"
CLI = "node_modules/markdownlint-cli2/markdownlint-cli2-bin.mjs"
# Its main() (what its bin starts), its default formatter and markdownlint's module resolver.
MAIN = "node_modules/markdownlint-cli2/markdownlint-cli2.mjs"
DEFAULT = ("node_modules/markdownlint-cli2-formatter-default/"
           "markdownlint-cli2-formatter-default.js")
RESOLVE = "node_modules/markdownlint/lib/resolve-module.cjs"
SARIF = "node_modules/markdownlint-cli2-formatter-sarif/markdownlint-cli2-formatter-sarif.js"
# Starts it in a person's own run.
SHIM = Path(__file__).resolve().parent / "shim" / "haskap_markdownlint_run.mjs"
# Learns, in the jail, the packages a project's code options files need, and installs them;
# the stand-in it gives that code for a package not installed yet.
NEEDS = SHIM.parent / "haskap_markdownlint_needs.mjs"
STUB = SHIM.parent / "haskap_markdownlint_stub.cjs"
# Lets its ES module code import the packages installed for it (NODE_PATH, which Node's ES
# module resolution does not read).
PATHS = SHIM.parent / "haskap_markdownlint_paths.mjs"
# On Windows, where no POSIX shell starts in the jail, what runs the packages' install and then
#   markdownlint-cli2 (as with_packages' shell script does elsewhere).
THEN = SHIM.parent / "haskap_markdownlint_then.mjs"
# What its runs read of this adapter: the shims and, on Windows, the adapter's package.json, the
#   one Node finds first above them (a file the sandbox may not read stops Node outright; a
#   Linux jail has none there).
SHIMS = (SHIM.parent, *((SHIM.parent.parent / "package.json",) if sys.platform == "win32"
                        else ()))
# Where its own formatters' report files go, in the outputs folder.
REPORTS = "reports"
SUFFIXES = (".md", ".markdown")
# Folders that are not the project's own writing.
SKIPPED = {".git", "node_modules", ".venv", "venv", "site-packages", ".tox", "dist", "build"}
# The most it copies: a project of documents, not an archive of them.
MAX_BYTES = 64 * 1024 * 1024
# Its own exit codes: 0 no findings, 1 findings (the lint ran either way); 2 a failure.
RAN = frozenset({0, 1})
FAILED = {2: "it could not run (a bad option, configuration or file)",
          3: "npm could not install the custom rules, plugins or formatters its configuration "
             "names"}
# Its options files, in the order it takes the first of in a folder (markdownlint-cli2.mjs:
#   optionsFiles); the .cjs and .mjs ones are code, which Haskap does not run to read them.
OPTION_FILES = (".markdownlint-cli2.jsonc", ".markdownlint-cli2.yaml",
                ".markdownlint-cli2.cjs", ".markdownlint-cli2.mjs")
# Its configuration files (markdownlint's own options), in the order it takes the first of in
#   a folder (markdownlint-cli2.mjs: getAndProcessDirInfo).
CONFIG_FILES = (".markdownlint.jsonc", ".markdownlint.json", ".markdownlint.yaml",
                ".markdownlint.yml", ".markdownlint.cjs", ".markdownlint.mjs")


# A package name as npm's registry takes it (lowercase, an optional @scope/).
NPM_NAME = re.compile(r"^(@[a-z0-9][a-z0-9._~-]*/)?[a-z0-9][a-z0-9._~-]*$")
# A version or range from a package.json that names a registry release (not a file:, git or
# URL dependency).
NPM_RANGE = re.compile(r"^[0-9A-Za-z.^~<>=| *+-]+$")
# Its exit status when the packages it needs could not be installed.
NPM_FAILED = 3


# Returns: The module ids the project's ``options`` load as code: each customRules string,
#   the name of each markdownItPlugins entry and, with ``formatters`` (the options file at the
#   top, the only one it takes them from), the name of each outputFormatters entry.
def module_ids(options: dict, formatters: bool = False) -> list[str]:
    def listed(key: str) -> list:
        v = options.get(key)
        return v if isinstance(v, list) else []

    return [*(r for r in listed("customRules") if isinstance(r, str)),
            *(p[0] for p in [*listed("markdownItPlugins"),
                             *(listed("outputFormatters") if formatters else [])]
              if isinstance(p, list) and p and isinstance(p[0], str))]


# Returns: The npm package module id ``mid`` names ("markdownlint-rule-x", "@scope/pkg/sub"
#   -> its package), or "" for a path, a URL or anything else.
def package_of(mid: str) -> str:
    if mid.startswith((".", "/", "~")) or "\\" in mid or ":" in mid:
        return ""
    parts = mid.split("/")
    name = "/".join(parts[:2]) if mid.startswith("@") else parts[0]
    return name if NPM_NAME.match(name) else ""


# Returns: Whether package ``name`` is installed where Node finds it from one of ``dirs``: a
#   node_modules/<name> in the folder or one above it, up to ``workspace``.
def installed(workspace: Path, name: str, dirs) -> bool:
    for d in map(Path, dirs):
        while True:
            if (d / "node_modules" / name / "package.json").is_file():
                return True
            if d == workspace or workspace not in d.parents:
                break
            d = d.parent
    return False


# Returns: The npm specs ("name@version") to install for the packages ``ids`` name that the
#   project has not installed itself (installed()): each id a module id, found from
#   ``workspace``, or (the folders it is found from, the module id); the version its
#   package-lock.json locks, else the range its package.json gives, else the name alone.
def npm_specs(workspace: Path, ids: list) -> list[str]:
    wanted: dict[str, list[Path]] = {}
    for item in ids:
        dirs, mid = item if isinstance(item, tuple) else ((workspace,), item)
        if package_of(mid):
            wanted.setdefault(package_of(mid), []).extend(dirs)
    known = versions(workspace)
    return [f"{name}@{known[name]}" if name in known else name
            for name, dirs in wanted.items() if not installed(workspace, name, dirs)]


# Returns: {package: the version ``workspace``'s package-lock.json locks it at, else the range
#   its package.json gives} for each registry package they name.
def versions(workspace: Path) -> dict[str, str]:
    def read(name: str) -> dict:
        p = workspace / name
        try:
            doc = json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}
        except (OSError, ValueError):
            doc = {}
        return doc if isinstance(doc, dict) else {}

    lock, pkg = read("package-lock.json"), read("package.json")
    out: dict[str, str] = {}
    for deps in (pkg.get("devDependencies"), pkg.get("dependencies")):
        for name, r in (deps.items() if isinstance(deps, dict) else ()):
            if isinstance(r, str) and NPM_RANGE.match(r) and package_of(name) == name:
                out[name] = r.strip()
    locked = lock.get("packages") if isinstance(lock.get("packages"), dict) else {}
    for key, row in locked.items():
        name = key.removeprefix("node_modules/") if key.startswith("node_modules/") else ""
        version = row.get("version") if isinstance(row, dict) else None
        if package_of(name) == name and isinstance(version, str) and NPM_RANGE.match(version):
            out[name] = version.strip()
    return out


# Returns: (``argv`` started after its pinned npm (install.data, on its own Node) installs
#   ``specs`` into the run's scratch (scripts never run, from npm's registry through its way
#   out; a failed install ends it with NPM_FAILED), the environment Node finds them by). With
#   ``code`` (code_files: the project's .cjs and .mjs options and configuration files), those
#   are run first in the jail (NEEDS), and what they need is installed with ``specs``.
def with_packages(ctx, argv: list, specs: list[str],
                  code: list | None = None) -> tuple[list, dict[str, str]]:
    import shlex

    if not specs and not code:
        return argv, {}
    prefix, cache = ctx.scratch / "npm", ctx.scratch / "npm-cache"
    for d in (prefix, cache):
        d.mkdir(parents=True, exist_ok=True)
    # Its settings files, empty (npm refuses one file as both).
    empty, empty_global = ctx.scratch / "npmrc", ctx.scratch / "npmrc-global"
    for f in (empty, empty_global):
        f.write_text("", encoding="utf-8")
    npm = [str(ctx.install_dir / NODE), str(ctx.install_dir / NPM), "install",
           "--prefix", str(prefix), "--ignore-scripts", "--no-audit", "--no-fund",
           "--no-save", "--no-package-lock", "--loglevel=warn",
           "--registry=https://registry.npmjs.org/", "--", *specs]
    if code or sys.platform == "win32":
        # (On Windows the static specs alone are installed the same way: NEEDS, given no
        # files, installs them and says when npm could not.)
        needs = ctx.scratch / "markdownlint-needs.json"
        needs.write_text(json.dumps({
            "files": [[str(d), str(f), opts, top] for d, f, opts, top in code or ()],
            "versions": versions(ctx.workspace), "static": specs,
            "resolve": str(ctx.install_dir / RESOLVE), "stub": str(STUB),
            "npm": npm[:-len(specs) or None]}), encoding="utf-8")
        first = [str(ctx.install_dir / NODE), str(NEEDS), str(needs)]
        script = " ".join(shlex.quote(a) for a in first) + ' || exit $?\nexec "$@"'
    else:
        script = (" ".join(shlex.quote(a) for a in npm)
                  + f" >&2 || {{ echo 'npm could not install {' '.join(specs)}' >&2; "
                  f"exit {NPM_FAILED}; }}\nexec \"$@\"")
    env = {"NODE_PATH": str(prefix / "node_modules"), "npm_config_cache": str(cache),
           "npm_config_userconfig": str(empty), "npm_config_globalconfig": str(empty_global),
           "npm_config_update_notifier": "false"}
    started = [str(argv[0]), "--import", PATHS.as_uri(), *map(str, argv[1:])]
    if sys.platform == "win32":
        return [str(argv[0]), str(THEN), *first, "--", *started], env
    return ["/bin/sh", "-c", script, "sh", *started], env


# Returns: The markdownlint-cli2 options its .jsonc or .yaml options file ``path`` holds, {}
#   when they cannot be read (it says why itself when it runs).
def read_options(path: Path) -> dict:
    import yaml

    try:
        text = path.read_text(encoding="utf-8", errors="replace")
        if path.name.endswith(".yaml"):
            doc = yaml.safe_load(text)
        else:
            # JSONC: its comments and trailing commas left out.
            text = re.sub(r'("(?:\\.|[^"\\])*")|//[^\n]*|/\*.*?\*/',
                          lambda m: m.group(1) or "", text, flags=re.DOTALL)
            doc = json.loads(re.sub(r",(\s*[}\]])", r"\1", text))
    except (OSError, ValueError, yaml.YAMLError):
        return {}
    return doc if isinstance(doc, dict) else {}


# Returns: (folder, its options) for each folder of ``workspace`` (no link, nothing in
#   SKIPPED) whose options file, the first of OPTION_FILES there as it takes them, is a
#   .jsonc or .yaml one.
def option_files(workspace: Path) -> list[tuple[Path, dict]]:
    out = []
    for root, dirs, files in os.walk(workspace):
        dirs[:] = sorted(d for d in dirs if d not in SKIPPED)
        name = next((n for n in OPTION_FILES if n in files), None)
        path = Path(root) / (name or "")
        if name and not name.endswith((".cjs", ".mjs")) and path.is_file() \
                and not path.is_symlink():
            out.append((Path(root), read_options(path)))
    return out


# Returns: (folder, file, whether it is an options file, whether the folder is the top) for each
#   folder of ``workspace`` (no link, nothing in SKIPPED) whose options file or configuration
#   file, the first of OPTION_FILES or CONFIG_FILES there as it takes them, is a .cjs or .mjs
#   one (code, run to learn what it needs: NEEDS).
def code_files(workspace: Path) -> list[tuple[Path, Path, bool, bool]]:
    out = []
    for root, dirs, files in os.walk(workspace):
        dirs[:] = sorted(d for d in dirs if d not in SKIPPED)
        for names, is_options in ((OPTION_FILES, True), (CONFIG_FILES, False)):
            name = next((n for n in names if n in files), None)
            path = Path(root) / (name or "")
            if name and name.endswith((".cjs", ".mjs")) and path.is_file() \
                    and not path.is_symlink():
                out.append((Path(root), path, is_options, Path(root) == workspace))
    return out


# Returns: Each module (the folders it is found from, its id) the project's .jsonc and .yaml
#   options files in ``workspace`` load: a folder's custom rules and plugins from that folder
#   and its own modulePaths; its output formatters (the top one's: it takes no other) from
#   the top and its modulePaths.
def project_modules(workspace: Path) -> list[tuple[tuple[Path, ...], str]]:
    out = []
    for d, opts in option_files(workspace):
        paths = opts.get("modulePaths") if isinstance(opts.get("modulePaths"), list) else []
        dirs = (d, *(Path(os.path.normpath(d / m)) for m in paths
                     if isinstance(m, str) and not m.startswith("~")))
        out += [(dirs, mid) for mid in module_ids(opts, formatters=d == workspace)]
    return out


# Returns: ``path`` as a glob of its (fast-glob) that matches it literally: a character it
#   keeps a backslash before escaped by one, a brace by a class.
def glob_literal(path: str) -> str:
    escaped = re.sub(r"([$()*+?\[\]^])", r"\\\1", path)
    return re.sub(r"[{}]", lambda m: f"[{m.group(0)}]", escaped)


# Copies the Markdown files of ``workspace`` (no links, nothing in SKIPPED) into ``dest``,
#   at the same paths.
# Returns: How many it copied.
# Errors: ValueError past MAX_BYTES.
def copy_markdown(workspace: Path, dest: Path) -> int:
    n = size = 0
    for p in sorted(workspace.rglob("*")):
        rel = p.relative_to(workspace)
        if (p.suffix.lower() not in SUFFIXES or p.is_symlink() or not p.is_file()
                or SKIPPED.intersection(rel.parts[:-1])):
            continue
        size += p.stat().st_size
        if size > MAX_BYTES:
            raise ValueError(f"the working copy's Markdown is over {MAX_BYTES >> 20} MB")
        (dest / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(p, dest / rel)
        n += 1
    return n


# The globs it lints: the Markdown of the folder, nothing in SKIPPED (as a check copies it).
GLOBS = ("**/*.{md,markdown}", *(f"#**/{d}" for d in sorted(SKIPPED)))
# Its negation globs alone, when the project's own options limit what is linted with a
# top-level `globs` of its own (which markdownlint-cli2 appends to the command line's): Haskap's
# own positive glob is then left off so only the project's apply.
GLOB_EXCLUDES = GLOBS[1:]
# What a markdownlint-cli2: line may not give (Haskap sets them): its fix (the fix entry point),
# its stdin formatting mode and its help. The person may give --config, --configPointer and
# --no-globs (markdownlint_options allow-lists exactly those).
REFUSED = ("--fix", "--format", "--help")


# Returns: The file a markdownlint-cli2: --config names, by its absolute path, as
#   markdownlint-cli2 resolves it against the working copy it starts in.
# Errors: ValueError when it is not a file of the working copy.
def config_file(workspace: Path, named: str) -> Path:
    ws = Path(workspace).resolve()
    path = (ws / named).resolve()
    if not path.is_relative_to(ws) or not path.is_file():
        raise ValueError(f"the markdownlint-cli2 config {named!r} is not a file of the working "
                         "copy")
    return path


# Returns: (the markdownlint-cli2 options the task's "markdownlint-cli2:" line gives, the file
#   a --config names or None): exactly --config <file of the working copy>, --configPointer
#   <pointer> and --no-globs, as markdownlint-cli2 takes them (each on its own, space-separated).
# Errors: ValueError for any other argument, or a --config/--configPointer with no value.
def markdownlint_options(ctx) -> tuple[list[str], Path | None]:
    raw = scanner.task_options(ctx, "markdownlint-cli2", REFUSED)
    out: list[str] = []
    config_path: Path | None = None
    i = 0
    while i < len(raw):
        a = raw[i]
        if a == "--config":
            if i + 1 >= len(raw):
                raise ValueError("the task's markdownlint-cli2: --config needs a file")
            config_path = config_file(ctx.workspace, raw[i + 1])
            out += ["--config", str(config_path)]
            i += 2
        elif a == "--configPointer":
            if i + 1 >= len(raw):
                raise ValueError("the task's markdownlint-cli2: --configPointer needs a pointer")
            out += ["--configPointer", raw[i + 1]]
            i += 2
        elif a == "--no-globs":
            out.append("--no-globs")
            i += 1
        else:
            raise ValueError(f"the task's markdownlint-cli2: line does not take {a!r} (only "
                             "--config <file>, --configPointer <pointer> and --no-globs)")
    return out, config_path


# Returns: Whether the base options markdownlint-cli2 would read set a non-empty top-level
#   `globs` (the project limits what is linted, so Haskap's own positive glob must be left off):
#   from the --config file ``config_path`` when it is a JSON(C) or YAML one, else the project's
#   own top-level options file.
def project_globs(workspace: Path, config_path: Path | None) -> bool:
    opts: dict | None = None
    if config_path is not None:
        suffix = config_path.suffix.lower()
        if suffix in (".jsonc", ".json"):
            opts = read_options(config_path)
        elif suffix in (".yaml", ".yml"):
            import yaml

            try:
                doc = yaml.safe_load(config_path.read_text(encoding="utf-8", errors="replace"))
            except (OSError, yaml.YAMLError):
                doc = None
            opts = doc if isinstance(doc, dict) else {}
    else:
        opts = next((o for d, o in option_files(workspace) if d == Path(workspace)), None)
    return bool(opts and isinstance(opts.get("globs"), list) and opts["globs"])


class _Runner:

    def prepare(self, ctx):
        inst = ctx.install_dir
        ws = ctx.workspace
        if getattr(getattr(ctx, "entry_point", None), "id", "") == "fix":
            # Its --fix in the working copy itself, by the project's own configuration, with
            # the packages it loads that the project has not installed.
            argv = [inst / NODE, inst / CLI, "--fix", "**/*.{md,markdown}", "#node_modules"]
            argv, more = with_packages(ctx, argv, npm_specs(ws, project_modules(ws)),
                                       code_files(ws))
            return scanner.plan(ctx, argv, scanner.env(ctx, **more), writes=True,
                                ro=SHIMS)
        library = (getattr(ctx, "inputs", None) or {}).get("library")
        findings = str(ctx.outputs_dir / scanner.FINDINGS)
        if scanner.honours_project(ctx):
            # In the working copy itself, every configuration of the project read as it reads
            # it, the person's Library files beside it (named library/ in the findings).
            spec = {"cli": str(inst / MAIN), "sarif": str(inst / SARIF),
                    "default": str(inst / DEFAULT), "resolve": str(inst / RESOLVE),
                    "findings": findings, "reports": str(ctx.outputs_dir / REPORTS),
                    "keep": [str(ctx.outputs_dir), str(ctx.scratch)],
                    "library": str(Path(library).resolve()) if library is not None else None}
            started = ctx.scratch / "markdownlint-run.json"
            started.write_text(json.dumps(spec), encoding="utf-8")
            # The task's markdownlint-cli2: line (its --config, --configPointer, --no-globs);
            # and, where the project's own options file limits what is linted with a top-level
            # `globs`, only Haskap's exclusions are passed so the project's globs alone apply.
            options, config_path = markdownlint_options(ctx)
            honour = project_globs(ws, config_path) and "--no-globs" not in options
            base = list(GLOB_EXCLUDES if honour else GLOBS)
            globs = [*base, *((glob_literal(Path(spec["library"]).as_posix())
                                + "/**/*.{md,markdown}",)
                              if library is not None else ())]
            argv, more = with_packages(ctx, [inst / NODE, SHIM, started, *options, *globs],
                                       npm_specs(ws, project_modules(ws)), code_files(ws))
            return scanner.plan(ctx, argv, scanner.env(ctx, **more),
                                ro=(*SHIMS, *((Path(library),) if library else ())))
        # A check: a copy of its Markdown, by Haskap's own configuration alone.
        docs = ctx.scratch / "markdown"
        if docs.exists():
            shutil.rmtree(docs)
        docs.mkdir(parents=True)
        copy_markdown(ws, docs)
        if library is not None:
            # The person's Library files too, beside the working copy's (library/).
            copy_markdown(Path(library), docs / "library")
        options = {"config": {"default": True}, "noInlineConfig": True, "gitignore": False,
                   "noProgress": False,
                   "outputFormatters": [[str(inst / SARIF), {"name": findings}]]}
        (docs / ".markdownlint-cli2.jsonc").write_text(json.dumps(options, indent=1),
                                                      encoding="utf-8")
        return scanner.plan(ctx, [inst / NODE, inst / CLI, "**/*.{md,markdown}"],
                            scanner.env(ctx), chdir=docs)

    def interpret(self, ctx, returncode, outputs, problems):
        if getattr(getattr(ctx, "entry_point", None), "id", "") == "fix":
            from harness.entries.contract import Outcome

            # (It exits 1 when findings it cannot fix remain.)
            if returncode in RAN and not problems:
                return Outcome(status="completed", outputs=outputs,
                               detail="markdownlint-cli2 fixed what it could in the Markdown"
                                      + (" (some findings remain)." if returncode else "."))
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail=f"markdownlint-cli2 exited with status {returncode}.")
        return scanner.interpret(ctx, returncode, outputs, problems, name="markdownlint-cli2",
                                 noun="Markdown findings", ran=RAN, failed_why=FAILED)


RUNNER = _Runner()
