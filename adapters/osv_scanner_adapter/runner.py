# adapters/osv_scanner_adapter/runner.py
# Purpose: How Haskap starts OSV-Scanner as a catalog entry (its project's own pinned release
#   build, unmodified) and reads how it ended. Everything is set through its documented
#   options: `osv-scanner scan source` over the working copy in its default online mode
#   (vulnerabilities matched by osv.dev's live API, a manifest's unpinned dependencies
#   resolved by deps.dev), reaching exactly the manifest's network.hosts through the jail's
#   one way out (the broker sets HTTPS_PROXY to it), findings as SARIF. Its findings reflect
#   osv.dev at the time of the run. Its call analysis is upstream's: Go's on by default (the
#   pinned Go of its installation, install.extra, first on its PATH: govulncheck's package
#   loading over each go.mod, its modules from Go's proxy and checksum database), Rust's and
#   Java's when an "osv-scanner:" line asks (--call-analysis rust, jar or all; --no-call-analysis
#   to turn one off). Rust's runs `cargo build --release` in each Cargo.lock's folder, so it
#   builds a copy of the working copy (and of the Library files, when given) in the run's
#   scratch with the pinned Rust (install.optional_data, fetched the first time a run asks),
#   each copy's paths written back as the working copy's in its outputs
#   (shim/haskap_osv_reports.py --rewrite); never as a check, since it runs the project's
#   build scripts.
#   Its "image" entry point scans a container image archive from the person's Library
#   (`scan image --archive`); its "fix" entry point is its guided remediation (`osv-scanner
#   fix`) on a copy of the working copy: the manifest or lockfile it names ("manifest:",
#   "lockfile:" lines; else the working copy's package.json, package-lock.json or pom.xml)
#   changed to versions without the vulnerabilities (its in-place strategy on a lockfile,
#   relax on a manifest, or the "osv-scanner:" line's --strategy), the change its result.
#   In a person's own run the repository's own osv-scanner.toml is read as osv-scanner
#   reads it, and the task's "osv-scanner:" lines give its other options (--licenses,
#   --all-packages, --all-vulns, --lockfile, --sbom, --no-ignore, --experimental-exclude,
#   --upgrade-config, --min-severity, --ignore-dev...), and its "formats:" line adds its
#   other reports beside the findings, in reports/ (table, html, vertical, json, markdown,
#   gh-annotations, cyclonedx-1-4 to 1-7, spdx-2-3: each its own run of the same scan, as it
#   writes one format a run: shim/haskap_osv_reports.py); acting as a check
#   (RunContext.as_check) this adapter's own configuration is given in place of any the
#   repository holds.
#   Private registries are the person's own accounts (registries.py): their Maven repository,
#   their Go modules and git dependencies on their code hosts, their Go module proxy, their npm
#   registry (its fix), their Cargo registry (its Rust call analysis), and hosts a "hosts:" line
#   names; its --data-source native reads each ecosystem's own registry.
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import contextlib
import dataclasses
import os
from pathlib import Path

from adapters._shared import said, scanner
from adapters.osv_scanner_adapter import registries
from harness.runtime import anchored, plain_copy

CONFIG = Path(__file__).resolve().parent / "osv-scanner.toml"
SHIM = Path(__file__).resolve().parent / "shim" / "haskap_osv_reports.py"
# The system's python3, which runs the shim (standard library only).
PYTHON = "/usr/bin/python3"
# Its other reports a formats: line may ask for, in the outputs' reports/ folder
# ({its --format: the file's extension}; its sarif is the findings).
REPORTS = "reports"
FORMATS = {"table": "table.txt", "html": "html", "vertical": "vertical.txt", "json": "json",
           "markdown": "md", "gh-annotations": "gh-annotations.txt",
           "cyclonedx-1-4": "cdx-1.4.json", "cyclonedx-1-5": "cdx-1.5.json",
           "cyclonedx-1-6": "cdx-1.6.json", "cyclonedx-1-7": "cdx-1.7.json",
           "spdx-2-3": "spdx.json"}

# OSV-Scanner's own exit codes: 0 nothing found, 1 vulnerabilities found (the scan ran
# either way); 127 an error (osv.dev not reachable is one), 128 no packages found (not an
# error with --allow-no-lockfiles).
RAN = frozenset({0, 1})
# What its jail says of its steps, for its graph (adapters/_shared/said.py; its manifest's
# signals), beside the lines it prints itself.
FINDS = "OSV-Scanner finds your lockfiles"
CHECKED = ("OSV-Scanner looked each package up", "OSV-Scanner wrote its findings")
FAILED = {127: "it could not finish the scan (osv.dev or deps.dev not reachable through "
               "the entry's allow-list is one cause)",
          128: "it found no packages"}


# Its options the task may not give: the run's report and the offline database's location
# (Haskap keeps it in the entry's home); and, acting as a check, what would read the
# repository's configuration or leave vulnerabilities out.
REFUSED = ("--format", "-f", "--output-file", "--output", "--serve", "--port",
           "--local-db-path")
CHECK_REFUSED = ("--config", "--no-ignore", "--experimental-exclude", "--ignore-vulns",
                 "--min-severity", "--ignore-dev", "--offline", "--offline-vulnerabilities",
                 "--download-offline-databases")
# Its offline-mode options (cmd/osv-scanner/internal/helper/flags.go): with any of them it uses
# a local vulnerability database instead of osv.dev's live API (--offline turns on the others).
# Haskap keeps that database in the entry's home so it is downloaded once and reused.
OFFLINE = ("--offline", "--offline-vulnerabilities", "--download-offline-databases")
OFFLINE_DB = "offline-db"
DOWNLOADS = "--download-offline-databases"
# Haskap's note in the home that its offline database was made since no project's build can change it.
DB_OWN = "haskap-offline-db"
# What its fix remediates, at the top of the working copy, by its strategy.
LOCKFILES = ("package-lock.json",)
MANIFESTS = ("package.json", "pom.xml")
# Those of them npm reads its registries' settings beside (.npmrc).
NPM_FILES = ("package.json", "package-lock.json")
IMAGE_SUFFIXES = (".tar", ".tar.gz", ".tgz")
# The pinned Go's programs in its installation (install.extra, Linux), first on its PATH.
GO_BIN = "go/bin"
# The pinned Rust (install.optional_data) by platform, and its programs in that set.
RUST = {"linux-x64": "rust-linux-x64", "linux-arm64": "rust-linux-arm64"}
RUST_BIN = "rust/bin"
# Upstream's call analysis by language when no option names it
# (cmd/osv-scanner/internal/helper/callanalysis_parser.go: stableCallAnalysisStates).
CALL_ANALYSIS = {"go": True, "rust": False, "jar": False}
# Where the copies its Rust call analysis builds are made, in the run's scratch.
BUILDS = "call-analysis"


# Returns: The text of the run's task ("" when it has none).
def _task(ctx) -> str:
    task = (getattr(ctx, "inputs", None) or {}).get("task")
    return Path(task).read_text(encoding="utf-8") if task is not None else ""


# Returns: The task's "<key>:" line's value, or "".
def _line(ctx, key: str) -> str:
    import re

    m = re.search(rf"^\s*{key}:\s*(\S+)\s*$", _task(ctx), re.MULTILINE | re.IGNORECASE)
    return m.group(1) if m else ""


# Returns: (its manifest, its lockfile) for its fix, each a file of the working copy or "".
# Errors: ValueError when it has neither, or one named is not a file of the working copy.
def fix_files(ctx) -> tuple[str, str]:
    root = Path(ctx.workspace).resolve()
    found = []
    for key, names in (("manifest", MANIFESTS), ("lockfile", LOCKFILES)):
        named = _line(ctx, key)
        if named:
            path = (root / named).resolve()
            if not path.is_relative_to(root) or not path.is_file():
                raise ValueError(f"{named!r} is not a file of the working copy")
            found.append(str(path))
        else:
            found.append(next((str(root / n) for n in names if (root / n).is_file()), ""))
    if not any(found):
        raise ValueError("its fix needs a manifest (package.json, pom.xml) or a lockfile "
                         "(package-lock.json): name one with a manifest: or lockfile: line")
    return found[0], found[1]


# Returns: The reports the task's "formats:" line asks for, as (its format, its file) in the
#   outputs' reports/ folder; [] for none.
# Errors: ValueError for a format OSV-Scanner does not write.
def reports(ctx) -> list[tuple[str, Path]]:
    line = _formats_line(ctx)
    names = [f.strip().lower() for f in line.split(",") if f.strip()]
    bad = [n for n in names if n not in FORMATS and n != "sarif"]
    if bad:
        raise ValueError(f"OSV-Scanner writes no report {', '.join(bad)} ("
                         + ", ".join(sorted(FORMATS)) + ")")
    out = [(n, ctx.outputs_dir / REPORTS / f"osv-scanner.{FORMATS[n]}")
           for n in dict.fromkeys(names) if n != "sarif"]
    if out:
        (ctx.outputs_dir / REPORTS).mkdir(parents=True, exist_ok=True)
    return out


# Returns: The task's "formats:" line's value (its list), or "".
def _formats_line(ctx) -> str:
    import re

    m = re.search(r"^\s*formats?:[ \t]*(\S.*?)[ \t]*$", _task(ctx), re.MULTILINE | re.IGNORECASE)
    return m.group(1) if m else ""


# Returns: ``argv`` (whose "--format sarif --output-file <findings>" are its last four before
#   its targets, at ``at``) as it is, when no report is asked for and no path is to be written
#   back; else the shim around it, which runs it once for the findings and once for each
#   report, and in each of their files writes each ``rewrite`` ("COPY=REAL": a copy its Rust
#   call analysis built in) back as the folder it stands for.
def with_reports(ctx, argv: list, at: int,
                 rewrite: list[str] = ()) -> tuple[list, tuple[Path, ...]]:
    each = reports(ctx)
    if not each and not rewrite:
        return argv, ()
    command = [str(a) for a in argv]
    command[at:at + 4] = ["--format", "{format}", "--output-file", "{out}"]
    findings = str(ctx.outputs_dir / scanner.FINDINGS)
    return ([PYTHON, "-I", str(SHIM), "--ran", ",".join(str(c) for c in sorted(RAN)),
             *(a for r in rewrite for a in ("--rewrite", r)),
             "--each", f"sarif={findings}",
             *(a for fmt, path in each for a in ("--each", f"{fmt}={path}")),
             "--", *command], (SHIM,))


# Returns: Which languages its call analysis runs for, as osv-scanner works it out from its
#   --call-analysis and --no-call-analysis options (each given alone or as =value, a value
#   a comma-separated list; "all" every language): those named on, those named off, the rest
#   upstream's defaults (CALL_ANALYSIS), "all" off turning every language off.
def call_analysis(options: list[str]) -> dict[str, bool]:
    on, off = [], []
    i = 0
    while i < len(options):
        a = options[i]
        for flag, into in (("--call-analysis", on), ("--no-call-analysis", off)):
            for prefix in (flag, "-" + flag[2:]):
                if a == prefix and i + 1 < len(options):
                    into.extend(options[i + 1].split(","))
                    i += 1
                elif a.startswith(prefix + "="):
                    into.extend(a.split("=", 1)[1].split(","))
        i += 1
    states = {lang.strip(): True for lang in on if lang.strip()}
    states.update({lang.strip(): False for lang in off if lang.strip()})
    every = states.pop("all", None)
    for lang, stable in CALL_ANALYSIS.items():
        if lang not in states:
            states[lang] = stable or bool(every)
        if every is False:
            states[lang] = False
    return states


# Returns: Whether ``root`` holds a file named ``name`` (in any folder but a .git one).
def _holds(root: Path, name: str) -> bool:
    import os

    for _here, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d != ".git"]
        if name in files:
            return True
    return False


# Returns: A copy of ``root`` at ``dest`` (links kept as links) for its Rust call analysis to
#   build in, without the build folder (target/) beside each Cargo.toml, which it makes anew.
def _build_copy(root: Path, dest: Path) -> Path:
    import shutil

    if dest.exists():
        shutil.rmtree(dest)
    plain_copy.copy_tree(Path(root).resolve(), dest, beside=[("Cargo.toml", "target")])
    return dest


# Returns: The pinned Rust's folder (install.optional_data, fetched the first time a run asks).
# Errors: ValueError on a platform Haskap carries no Rust for, or when it cannot be fetched.
def rust_dir(ctx) -> Path:
    from harness.entries import install

    name = RUST.get(install.platform_key())
    if name is None or name not in ctx.entry.manifest.install.optional_data:
        raise ValueError("its Rust call analysis builds the project with Rust, which Haskap "
                         "carries for Linux")
    try:
        return install.optional_ready(ctx.entry, name) or install.fetch_optional(ctx.entry,
                                                                                 name)
    except install.InstallError as exc:
        raise ValueError(f"Rust could not be fetched for its call analysis: {exc}") from None


# Returns: (its targets, the environment, the folders it adds read-only, the copies it builds
#   in as (copy, the folder it stands for)) for a source scan of ``targets`` with
#   ``options``: the pinned Go first on its PATH (joined as the system joins it); and, when its Rust call analysis is on and a
#   target holds a Cargo.lock, the pinned Rust before it and each target holding one copied
#   into the scratch, scanned in its place.
# Errors: ValueError for its Rust call analysis acting as a check (it runs the project's
#   build scripts), or Rust not to be had here.
def call_analysis_plan(ctx, targets: list[str], options: list[str]):
    states = call_analysis(options)
    env = scanner.env(ctx)
    path = []
    go = Path(ctx.install_dir) / GO_BIN
    if go.is_dir():
        path.append(str(go))
    ro, copies, out = [], [], list(targets)
    root = Path(ctx.workspace)
    places = [(root / t if t == "." else Path(t)) for t in targets]
    if states.get("rust"):
        if not scanner.honours_project(ctx):
            raise ValueError("its Rust call analysis (--call-analysis rust or all) builds the "
                             "project, running its build scripts, so it is not run as a check")
        holding = [i for i, p in enumerate(places) if _holds(p, "Cargo.lock")]
        if holding:
            rust = rust_dir(ctx)
            path.insert(0, str(rust / RUST_BIN))
            ro.append(rust)
            for i in holding:
                name = "workspace" if targets[i] == "." else "library"
                copy = _build_copy(places[i], ctx.scratch / BUILDS / name)
                copies.append((copy, places[i].resolve()))
                out[i] = str(copy)
    if path:
        env["PATH"] = os.pathsep.join([*path, env["PATH"]])
    return out, env, tuple(ro), copies


# Returns: (its --local-db-path option, the plan with that folder bound for ``plan``) when the task asks for offline
#   mode (OFFLINE), else ([], the plan as it is). The database is kept in the entry's home across runs (sandbox.home),
#   downloaded once from osv-vulnerabilities.storage.googleapis.com and reused, so a later --offline run reaches no
#   host. Every project's scans and checks read it, so a run that ``builds`` the project, whose build scripts run beside
#   the scan, is given it read-only, or, where it downloads, a copy of its own.
def offline_db(ctx, options: list[str], builds: bool = False):
    if not _offline(options):
        return [], lambda plan: plan
    from harness.entries import homes

    home = homes.home(ctx.entry.id)
    downloads = any(a.split("=", 1)[0] == DOWNLOADS for a in options)
    _old_db(home, downloads and not builds)
    db = anchored.folder(home, OFFLINE_DB)
    # (It makes this one itself where it is not there: not in a folder it may only read.)
    anchored.folder(home, f"{OFFLINE_DB}/osv-scalibr")
    if builds and not downloads:
        return ["--local-db-path", str(db)], lambda plan: dataclasses.replace(plan, ro=(*plan.ro, db))
    if builds:
        own = ctx.scratch / OFFLINE_DB
        plain_copy.copy_tree(db, own, links=False, over=True)
        db = own
    return ["--local-db-path", str(db)], lambda plan: dataclasses.replace(plan, rw=(*plan.rw, db))


def _offline(options: list[str]) -> bool:
    return any(a.split("=", 1)[0] in OFFLINE for a in options)


# Deletes the offline database earlier versions kept in home ``home``, which a project's build could change, where this
#   run downloads it ``anew``; without one there, notes that what comes is not theirs (DB_OWN).
def _old_db(home: Path, anew: bool) -> None:
    if anchored.read_bytes(home, DB_OWN) is None and (
            anew or not (set(anchored.names_in(home, OFFLINE_DB)) - {"osv-scalibr"}
                         or anchored.names_in(home, f"{OFFLINE_DB}/osv-scalibr"))):
        anchored.remove(home, OFFLINE_DB)
        anchored.put_bytes(home, DB_OWN, b"")


# Returns: What the person is told (sayings) of a scan that read an offline database an earlier version kept.
def _told(ctx) -> tuple[dict, ...]:
    from harness.entries import homes
    from harness.ui.words import saying

    if not _offline(scanner.task_options(ctx, "osv-scanner")) \
            or anchored.read_bytes(homes.home(ctx.entry.id), DB_OWN) is not None:
        return ()
    return (saying("The offline database is from an earlier version of Haskap, in which a project "
                   "built for Rust call analysis could "
                   "change it. To get it anew, scan once with --download-offline-databases and without Rust call analysis."),)


class _Runner:

    # Returns: The launch plan: the pinned osv-scanner over the working copy, read-only,
    #   online through the jail's way out, SARIF findings into the outputs folder.
    def prepare(self, ctx):
        point = getattr(getattr(ctx, "entry_point", None), "id", "scan")
        own = scanner.honours_project(ctx)
        options = scanner.task_options(ctx, "osv-scanner",
                                       REFUSED + (() if own else CHECK_REFUSED))
        config = [] if own else ["--config", str(CONFIG)]
        own_hosts = None
        if point != "image":
            npm = [Path(f).parent for f in (fix_files(ctx) if point == "fix" else ())
                   if Path(f).name in NPM_FILES]
            own_hosts = registries.plan(ctx, _task(ctx), Path(ctx.workspace),
                                        Path(scanner.env(ctx)["HOME"]), options, npm=npm,
                                        rust=point == "scan" and call_analysis(options)["rust"])
            options = [*(own_hosts.options if own_hosts else ()), *options]
        if point == "fix":
            manifest, lockfile = fix_files(ctx)
            given = any(a.split("=", 1)[0] == "--strategy" for a in options)
            strategy = [] if given else ["--strategy", "in-place" if lockfile else "relax"]
            argv = [scanner.program(ctx), "fix", *(["-M", manifest] if manifest else []),
                    *(["-L", lockfile] if lockfile else []), *strategy, *options,
                    "--format", "json"]
            argv = ["/bin/sh", "-c", 'exec "$@" > "$HASKAP_OSV_FIX"', "sh", *argv]
            env = scanner.env(ctx, HASKAP_OSV_FIX=str(ctx.outputs_dir / "fix.json"))
            argv = [*(own_hosts.before if own_hosts else ()), *argv]
            plan = said.plan(scanner.plan(ctx, argv, env, writes=True), [FINDS], CHECKED[:1])
            return own_hosts.on(plan) if own_hosts else plan
        if point == "image":
            from adapters.trivy_adapter.runner import library_file

            image = library_file(ctx, IMAGE_SUFFIXES, "image archive (docker save)")
            db_opt, with_db = offline_db(ctx, options)
            argv = [scanner.program(ctx), "scan", "image", "--archive", *config, *db_opt,
                    *options, "--format", "sarif",
                    "--output-file", str(ctx.outputs_dir / scanner.FINDINGS),
                    "--verbosity", "warn", str(image)]
            argv, shim = with_reports(ctx, argv, len(argv) - 7)
            plan = said.plan(scanner.plan(ctx, argv, scanner.env(ctx),
                                          ro=(CONFIG, image.parent, *shim)),
                             ["OSV-Scanner reads the image"], CHECKED, RAN)
            return with_db(plan)
        # It names each file it read, which shows whether it works out what a requirements.txt or
        # a pom.xml pulls in (its graph's step), so only where it does.
        resolves = not any(o.lstrip("-").split("=", 1)[0] == "no-resolve" or o in OFFLINE
                           for o in options)
        targets, env, more, copies = call_analysis_plan(ctx, scanner.targets(ctx), options)
        db_opt, with_db = offline_db(ctx, options, builds=bool(copies))
        argv = [scanner.program(ctx), "scan", "source", *config, *db_opt,
                "--allow-no-lockfiles", "--recursive", *options,
                "--format", "sarif",
                "--output-file", str(ctx.outputs_dir / scanner.FINDINGS),
                "--verbosity", "info" if resolves else "warn", *targets]
        rewrite = [f"{copy}={real}" for copy, real in copies]
        argv, shim = with_reports(ctx, argv, len(argv) - len(targets) - 6, rewrite)
        argv = [*(own_hosts.before if own_hosts else ()), *argv]
        # In the working copy's copy, when it is built: an option's relative path is then the
        # copy's, as it would be the working copy's.
        here = next((c for c, real in copies if real == Path(ctx.workspace).resolve()), None)
        plan = said.plan(scanner.plan(ctx, argv, env, ro=(CONFIG, *more, *shim), chdir=here),
                         [FINDS], CHECKED, RAN)
        if own_hosts is not None:
            plan = own_hosts.on(plan)
        return with_db(plan)

    # Returns: Completed when the scan ran (findings or none) and wrote a SARIF log;
    #   failed otherwise (adapters._shared.scanner.interpret).
    def interpret(self, ctx, returncode, outputs, problems):
        if getattr(getattr(ctx, "entry_point", None), "id", "scan") == "fix":
            from harness.entries.contract import Outcome

            if returncode in RAN and not problems:
                return Outcome(status="completed", outputs=outputs,
                               detail="OSV-Scanner's fix changed the dependencies to versions "
                                      "without the vulnerabilities it could fix (fix.json says "
                                      "which).")
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail=f"OSV-Scanner's fix exited with status {returncode}.")
        # (Its own copy of the database is of no more use.)
        with contextlib.suppress(OSError):
            anchored.remove(ctx.scratch, OFFLINE_DB)
        got = scanner.interpret(ctx, returncode, outputs, problems, name="OSV-Scanner",
                                noun="known vulnerabilities", ran=RAN, failed_why=FAILED)
        return dataclasses.replace(got, told=_told(ctx))


RUNNER = _Runner()
