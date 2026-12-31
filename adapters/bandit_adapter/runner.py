# adapters/bandit_adapter/runner.py
# Purpose: How Haskap starts Bandit (unmodified, from its pinned source with its locked
#   dependencies) and reads how it ended. Everything is set through its documented options:
#   every Python file of the working copy (read-only) checked with all its plugins, its
#   findings written as SARIF 2.1.0 by its own SARIF formatter. In a person's own run the
#   project's own .bandit file and `# nosec` comments are read as Bandit reads them, and the
#   task's "bandit:" lines give its other options (-t, -s, -p, --severity-level,
#   --confidence-level, -a, -n, -c pyproject.toml, -b baseline.json...), files they name read
#   from the working copy. The person's own `-x`/`--exclude` and the `.bandit` file's `exclude`
#   are kept too: Bandit lets a command-line --exclude replace the one in the .bandit, so this
#   adapter merges the person's, the project's and Haskap's own into the one --exclude it
#   passes. When the project's .bandit names `targets`, or the bandit: line gives paths, the
#   scan is limited to those (inside the working copy) instead of the whole copy, and the
#   .bandit is named with --ini so its skips, tests and profile are read either way.
#   Acting as a check (RunContext.as_check) the scanned repository
#   cannot hide code from it: its `# nosec` comments are not honoured (--ignore-nosec), and a
#   .bandit file it holds is not read (Haskap's own, empty one is given instead); its
#   pyproject settings are read only when named, and never are.
#   The task's "formats:" line adds its other reports beside the SARIF findings, in reports/:
#   csv, custom (with its --msg-template from the bandit: line), html, json, screen (what it
#   prints), txt, xml and yaml (its -f; one format a run, so it runs once for each:
#   adapters/_shared/injail/each_format.py).
#   Its baseline (-b/--baseline on a bandit: line, or the project's .bandit baseline, a JSON
#   report of an earlier run, a file of the working copy) leaves out the issues it already
#   lists, as Bandit's own baseline matching does. Bandit refuses a baseline with its SARIF
#   formatter (only its json, txt, html, screen and custom formatters take one), so the
#   findings are then its own SARIF of every issue, run without the baseline, keeping only
#   the issues its json report with the baseline still gives (_baseline_findings); its
#   reports are each written with the baseline, by a formatter that takes one.
#   Its "baseline" entry point is Bandit's own bandit-baseline (its baseline extra, GitPython):
#   the working copy's last commit compared with its parent, as upstream does, on a clone of
#   the working copy in the scratch (shim/haskap_bandit_baseline.py), with Haskap's git and a
#   bandit command of the run's own on its PATH; its reports (json always, txt and html as a
#   formats: line asks) in reports/, and the findings Bandit's own SARIF of the last commit
#   kept to the issues its json report gives, by the working copy's paths. Its other options
#   come from bandit: lines, passed on to Bandit as bandit-baseline does; the project's own
#   .bandit and nosec comments are read (it is a person's own run: it cannot act as a check).
# Used by: harness.entries.run (loaded from this file as RUNNER).
#
# Bandit finds its plugins, formatters and blacklists through its package's entry points.
# It runs from its source, which is not installed, so its runner writes those entry points
# into a metadata folder in its scratch, copied from its own setup.cfg, and puts that folder
# on its path: the same declarations an installed Bandit would have
# (adapters/_shared/source_metadata.py).

from __future__ import annotations

import configparser
import json
import os
from pathlib import Path
from urllib.parse import unquote, urlparse
from urllib.request import url2pathname

from adapters._shared import lint, said, scanner, source_metadata
from adapters._shared import outputs as collect_outputs
from adapters._shared.injail import plain_file
from adapters.gitleaks_adapter.runner import SHIM, asked_formats, each_format
from harness.entries.contract import LaunchPlan

# Folders that are not the project's own code: environments, installed packages, version
# control and caches, at any depth of the working copy; and, at its top level only, an
# environment named env and the build tools' output (build, dist), whose names a package
# of the project's own may also have deeper down.
# Bandit drops a file when an --exclude pattern matches its whole path (fnmatch) OR is a
# substring of it (bandit/core/manager.py, _is_file_included): a bare name such as "env"
# would drop envelope.py, and the whole scan when the working copy's own path holds it. So
# each pattern is a glob anchored on the working copy's path and matching whole folder
# names only (excluded()).
ANYWHERE = (".venv", "venv", "site-packages", "node_modules", ".tox", ".nox", ".eggs", ".git",
            ".hg", ".svn", "__pycache__")
TOP_LEVEL = ("env", "build", "dist")


# Returns: Bandit's --exclude patterns for a scan of ``workspace``: the folders above, and the
#   run's own outputs and scratch if they are inside it; each matches only the paths below
#   that folder.
def excluded(workspace, *own) -> list[str]:
    import glob
    from pathlib import Path

    # Bandit splits its --exclude on commas; "?" stands for one in a path.
    def esc(p) -> str:
        return glob.escape(str(p).rstrip("/")).replace(",", "?")

    ws = esc(workspace)
    out = [f"{ws}/{name}/*" for name in (*ANYWHERE, *TOP_LEVEL)]
    out += [f"{ws}/*/{name}/*" for name in ANYWHERE]
    for d in own:
        if Path(d).resolve().is_relative_to(Path(workspace).resolve()):
            out.append(f"{esc(d)}/*")
    return out

# Bandit's own exit codes: 0 no findings, 1 findings (the scan ran either way); 2 an error.
RAN = frozenset({0, 1})
# What its jail says of its steps, for its graph (adapters/_shared/said.py; its manifest's
# signals): Bandit itself says nothing of them.
FINDS = "Bandit finds your .py files"
CHECKED = ("Bandit parsed each file", "Bandit ran its tests on each file",
           "Bandit wrote its findings")
FAILED = {2: "it could not run (a bad option, target or configuration)"}
# Its options the task may not give: the run's report; and, acting as a check, what would read
# the project's configuration or leave tests, files or findings out.
REFUSED = ("--format", "-f", "--output", "-o")
# Its other reports a formats: line may ask for (its -f), in the outputs' reports/ folder:
# {name: the file's extension}; its sarif is the findings.
REPORTS = "reports"
FORMATS = {"csv": "csv", "custom": "custom.txt", "html": "html", "json": "json",
           "screen": "screen.txt", "txt": "txt", "xml": "xml", "yaml": "yaml"}
# Its formatters that take a baseline (bandit/formatters: @accepts_baseline).
BASELINE_FORMATS = ("custom", "html", "json", "screen", "txt")
# With a baseline: its SARIF of every issue, and its json report of those the baseline does
# not list, in the scratch, from which the findings are made.
ALL_SARIF = "bandit-all.sarif.json"
NEW_JSON = "bandit-new.json"
# Its baseline entry point: its shim, the clone it runs on (in the scratch), and the formats
# bandit-baseline writes (bandit/cli/baseline.py: valid_baseline_formats), json always.
BASELINE_SHIM = Path(__file__).resolve().parent / "shim" / "haskap_bandit_baseline.py"
CLONE = "repo"
BASELINE_REPORTS = {"json": "json", "txt": "txt", "html": "html"}
CHECK_REFUSED = ("-c", "--configfile", "--ini", "-s", "--skip", "-t", "--tests", "-p",
                 "--profile", "-x", "--exclude", "-b", "--baseline", "-l", "-i",
                 "--severity-level", "--confidence-level", "--level", "--confidence")



# Returns: (``options`` without its ``flags`` option, that option's value or None): given as
#   "-b x", "--baseline x", "--baseline=x" or "-bx".
# Errors: ValueError when it is given without a value.
def take(options: list[str], *flags: str) -> tuple[list[str], str | None]:
    out: list[str] = []
    value = None
    i = 0
    while i < len(options):
        a = options[i]
        flag = a.split("=", 1)[0]
        if a in flags:
            if i + 1 >= len(options):
                raise ValueError(f"the task's bandit: line gives {a} without a value")
            value, i = options[i + 1], i + 2
            continue
        if flag in flags and flag.startswith("--"):
            value = a.split("=", 1)[1]
        elif any(len(f) == 2 and a.startswith(f) and len(a) > 2 and not a.startswith("--")
                 for f in flags):
            value = a[2:]
        else:
            out.append(a)
        i += 1
    return out, value


# Returns: (the baseline the project's one .bandit file names, its [bandit] options without
#   it written to ``scratch``) as Bandit finds that file (the only .bandit under the working
#   copy); (None, None) when it names none.
def project_baseline(workspace: Path, scratch: Path) -> tuple[str | None, Path | None]:
    found = [p for p in Path(workspace).rglob(".bandit") if p.is_file()]
    if len(found) != 1:
        return None, None
    config = configparser.ConfigParser()
    try:
        config.read_string(plain_file.read_text(found[0], within=workspace))
        baseline = config.get("bandit", "baseline", fallback=None)
    except (OSError, configparser.Error, UnicodeDecodeError):
        return None, None
    if not baseline:
        return None, None
    config.remove_option("bandit", "baseline")
    copy = Path(scratch) / "project.bandit"
    with copy.open("w", encoding="utf-8") as f:
        config.write(f)
    return baseline, copy


# Bandit's options that take a value (so the token after them is not a scan target); -x,
# --exclude, -b, --baseline and --msg-template are already taken out before this is used.
VALUE_FLAGS = frozenset({"-c", "--configfile", "-p", "--profile", "-a", "--aggregate", "-n",
                         "--number", "-t", "--tests", "-s", "--skip", "--severity-level",
                         "--confidence-level", "--ini"})


# Returns: ``csv`` as its comma-separated items (Bandit splits --exclude on commas), without
#   the empty ones; [] for None or "".
def split_csv(csv: str | None) -> list[str]:
    return [p.strip() for p in (csv or "").split(",") if p.strip()]


# Returns: (the exclude patterns, the targets) the project's one .bandit file names in its
#   [bandit] section (its `exclude` and `targets`, comma-separated, as Bandit reads them);
#   ([], []) when there is no single .bandit file or it names neither.
def project_scope(workspace: Path) -> tuple[list[str], list[str]]:
    found = [p for p in Path(workspace).rglob(".bandit") if p.is_file()]
    if len(found) != 1:
        return [], []
    config = configparser.ConfigParser()
    try:
        config.read_string(plain_file.read_text(found[0], within=workspace))
        exclude = config.get("bandit", "exclude", fallback="")
        targets = config.get("bandit", "targets", fallback="")
    except (OSError, configparser.Error, UnicodeDecodeError):
        return [], []
    return split_csv(exclude), split_csv(targets)


# Returns: The scan targets the bandit: line's ``options`` name (its bare, non-option
#   arguments, the token after a value-taking flag left out), in order; [] for none.
def positional_targets(options: list[str]) -> list[str]:
    out: list[str] = []
    skip = False
    for a in options:
        if skip:
            skip = False
            continue
        if a.startswith("-"):
            if a.split("=", 1)[0] in VALUE_FLAGS and "=" not in a:
                skip = True
            continue
        out.append(a)
    return out


# Returns: The baseline file ``named`` (as Bandit opens it, from the working copy where it
#   starts), by its absolute path.
# Errors: ValueError when it is not a file of the working copy.
def baseline_file(workspace: Path, named: str) -> Path:
    ws = Path(workspace).resolve()
    path = (ws / named).resolve()
    if not path.is_relative_to(ws) or not path.is_file():
        raise ValueError(f"the baseline {named!r} is not a file of the working copy")
    return path


# Writes: The findings with a baseline: its SARIF of every issue (ALL_SARIF), keeping only the
#   issues its json report with the baseline gives (NEW_JSON), each matched by its test, file,
#   line and column.
# Errors: ValueError when either cannot be read.
def _baseline_findings(ctx, new_json: Path | None = None) -> None:
    try:
        log = json.loads((ctx.scratch / ALL_SARIF).read_text(encoding="utf-8"))
        new = json.loads((new_json or ctx.scratch / NEW_JSON).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"its reports with the baseline cannot be read ({exc})") from exc
    # Each file as one path whichever way a report names it: relative to where Bandit ran or
    # whole, a file: URI (on Windows /C:/... and any case) or a plain one.
    ran_in = ctx.workspace if scanner.honours_project(ctx) else ctx.scratch

    def same(path: str) -> str:
        return os.path.normcase(os.path.abspath(os.path.join(str(ran_in), path)))

    keep = {(r.get("test_id"), same(str(r.get("filename"))), r.get("line_number"),
             r.get("col_offset")) for r in new.get("results") or []}

    def key(result: dict) -> tuple:
        loc = (result.get("locations") or [{}])[0].get("physicalLocation") or {}
        uri = str((loc.get("artifactLocation") or {}).get("uri") or "")
        path = url2pathname(urlparse(uri).path) if uri.startswith("file:") else unquote(uri)
        region = loc.get("region") or {}
        return (result.get("ruleId"), same(path), region.get("startLine"),
                (region.get("startColumn") or 1) - 1)

    for run in log.get("runs") or []:
        run["results"] = [r for r in run.get("results") or [] if key(r) in keep]
    text = json.dumps(log, indent=2)
    if new_json is not None:
        # bandit-baseline's clone: each file by its place in the working copy, as Bandit's
        # other runs name it.
        clone = (Path(ctx.scratch) / CLONE).resolve().as_uri()
        text = text.replace(json.dumps(clone)[1:-1], json.dumps(
            Path(ctx.workspace).resolve().as_uri())[1:-1])
    collect_outputs.put(ctx, scanner.FINDINGS, text)


# Returns: The launch plan of its baseline entry point (bandit-baseline on a clone of the
#   working copy: shim/haskap_bandit_baseline.py).
# Errors: ValueError for a report bandit-baseline does not write, an option it sets itself
#   (-b), or a run acting as a check.
def baseline_plan(ctx, python: Path, options: list[str], env: dict, ro: tuple) -> LaunchPlan:
    from harness.runtime import host_git, own_git

    if not scanner.honours_project(ctx):
        raise ValueError("bandit-baseline compares two commits; it does not act as a check")
    if not (Path(ctx.workspace) / ".git").exists():
        raise ValueError("the working copy is not a git repository: bandit-baseline compares "
                         "its last commit with its parent")
    _rest, given = take(options, "-b", "--baseline")
    if given is not None:
        raise ValueError("bandit-baseline makes its own baseline (the parent commit's); a -b "
                         "baseline is the scan entry point's")
    asked = asked_formats(ctx, BASELINE_REPORTS, name="bandit-baseline")
    folder = ctx.outputs_dir / REPORTS
    folder.mkdir(parents=True, exist_ok=True)
    reports = [(n, folder / f"bandit-baseline.{BASELINE_REPORTS[n]}")
               for n in dict.fromkeys(["json", *asked])]
    git = host_git.git_binary()
    clone = ctx.scratch / CLONE
    argv = ["/usr/bin/python3", "-I", str(BASELINE_SHIM), "--workspace", str(ctx.workspace),
            "--clone", str(clone), "--python", str(python), "--bin", str(ctx.scratch / "bin"),
            "--git", git, *(a for n, path in reports for a in ("--report", f"{n}={path}")),
            "--sarif", str(ctx.scratch / ALL_SARIF), "--",
            "--recursive", "--quiet", *options, "--exclude", ",".join(excluded(clone)),
            str(clone)]
    return LaunchPlan(argv=tuple(argv), env=env, chdir=ctx.scratch,
                      ro=(*ro, BASELINE_SHIM, *(Path(r) for r in own_git.read_roots())),
                      rw=(ctx.outputs_dir, ctx.scratch))


class _Runner:

    def prepare(self, ctx):
        m = ctx.entry.manifest
        source = ctx.entry.source_dir
        meta = source_metadata.dist_info(
            ctx.scratch, "bandit", m.upstream.tag,
            source_metadata.setup_cfg_entry_points(source / "setup.cfg"))
        own = scanner.honours_project(ctx)
        options = scanner.task_options(ctx, "bandit", REFUSED + (() if own else CHECK_REFUSED))
        from harness.entries import install

        python = install.venv_python(ctx.install_dir / "venv")
        if getattr(getattr(ctx, "entry_point", None), "id", "scan") == "baseline":
            root = install.interpreter_root(ctx.install_dir)
            (ctx.scratch / ALL_SARIF).unlink(missing_ok=True)
            env = scanner.env(ctx, PYTHONPATH=os.pathsep.join([str(source), str(meta)]), PYTHONDONTWRITEBYTECODE="1",
                              PYTHONSAFEPATH="1")
            return baseline_plan(ctx, python, options, env, (
                ctx.install_dir, ctx.workspace, source, *((root,) if root else ())))
        options, baseline = take(options, "-b", "--baseline")
        options, template = take(options, "--msg-template")
        # The person's own -x/--exclude (own run only; a check refuses it): merged below with
        # the project's and Haskap's, since Bandit would let it replace, not add to, the rest.
        person_excludes: list[str] = []
        proj_excludes, proj_targets, positionals = [], [], []
        if own:
            options, person_x = take(options, "-x", "--exclude")
            person_excludes = split_csv(person_x)
            proj_excludes, proj_targets = project_scope(ctx.workspace)
            positionals = positional_targets(options)
        asked = asked_formats(ctx, FORMATS, name="Bandit")
        if template is not None and "custom" not in asked:
            raise ValueError("--msg-template is its custom report's (formats: custom)")
        ini = ctx.scratch / "haskap.bandit"
        ini.write_text("[bandit]\n", encoding="utf-8")
        controls = [] if own else ["--ignore-nosec", "--ini", str(ini)]
        for stale in (ALL_SARIF, NEW_JSON):
            (ctx.scratch / stale).unlink(missing_ok=True)
        if own and baseline is None:
            # The project's .bandit names one: its other options are given as they are (--ini,
            # a copy without it), its baseline as -b.
            baseline, copy = project_baseline(ctx.workspace, ctx.scratch)
            if copy is not None:
                controls = ["--ini", str(copy)]
        if baseline is not None:
            baseline = str(baseline_file(ctx.workspace, baseline))
            bad = [n for n in asked if n not in BASELINE_FORMATS]
            if bad:
                raise ValueError(f"Bandit writes no {', '.join(bad)} report with a baseline "
                                 f"(only {', '.join(BASELINE_FORMATS)})")
        # The scan's targets: the project's .bandit targets, or the bandit: line's paths,
        # inside the working copy, else the whole working copy (and the Library's files). When
        # the scan is limited, name the .bandit with --ini so its skips, tests and profile are
        # read even though Bandit would not find it by walking a subfolder.
        if own and proj_targets and not positionals:
            scan = [str(Path(ctx.workspace) / t) for t in proj_targets]
        elif own and positionals:
            scan = []  # the paths are already in options, which Bandit scans
        else:
            scan = list(scanner.targets(ctx, str(ctx.workspace)))
        if own and (proj_targets or positionals) and not any(c == "--ini" for c in controls):
            single = [p for p in Path(ctx.workspace).rglob(".bandit") if p.is_file()]
            if len(single) == 1:
                controls = ["--ini", str(single[0])]
        excludes = excluded(ctx.workspace, ctx.outputs_dir, ctx.scratch) + person_excludes \
            + proj_excludes
        reports = bool(asked) or baseline is not None
        findings = str(ctx.outputs_dir / scanner.FINDINGS)
        argv = [str(python), "-m", "bandit", "--recursive", *controls, "--quiet", *options,
                "--exclude", ",".join(excludes),
                "--format", "{format}" if reports else "sarif",
                "--output", "{report}" if reports else findings, *scan]
        if reports:
            folder = ctx.outputs_dir / REPORTS
            if asked:
                folder.mkdir(parents=True, exist_ok=True)
            with_baseline = ["-b", baseline] if baseline is not None else []
            runs = [("sarif", str(ctx.scratch / ALL_SARIF), [])] if baseline else [
                ("sarif", findings, [])]
            if baseline is not None and "json" not in asked:
                runs.append(("json", str(ctx.scratch / NEW_JSON), with_baseline))
            for n in asked:
                runs.append((n, str(folder / f"bandit.{FORMATS[n]}"), [
                    *with_baseline,
                    *(["--msg-template", template] if n == "custom" and template else [])]))
            # (Its screen formatter prints its report, whatever -o names.)
            argv = each_format(argv, runs, RAN, stdout=("screen",))
        env = scanner.env(ctx, PYTHONPATH=os.pathsep.join([str(source), str(meta)]), PYTHONDONTWRITEBYTECODE="1",
                          PYTHONSAFEPATH="1")
        from harness.entries import install

        root = install.interpreter_root(ctx.install_dir)
        # In a person's own run it starts in the working copy, where the files its options name
        # (a pyproject.toml, a baseline) are.
        plan = LaunchPlan(argv=tuple(argv), env=env, chdir=ctx.workspace if own else ctx.scratch,
                          ro=(ctx.install_dir, ctx.workspace, source,
                              *((root,) if root else ()), *((SHIM,) if reports else ())),
                          rw=(ctx.outputs_dir, ctx.scratch))
        return said.plan(plan, [FINDS], CHECKED, RAN)

    def interpret(self, ctx, returncode, outputs, problems):
        if getattr(getattr(ctx, "entry_point", None), "id", "scan") == "baseline":
            report = ctx.outputs_dir / REPORTS / "bandit-baseline.json"
            return lint.finish(ctx, returncode, outputs, problems, name="bandit-baseline",
                               noun="new security findings (not in the parent commit)",
                               ran=RAN, failed_why=FAILED,
                               write=lambda c: _baseline_findings(c, report))
        if (ctx.scratch / ALL_SARIF).is_file():
            # With a baseline: its findings made from its two reports.
            if (ctx.outputs_dir / REPORTS / "bandit.json").is_file() \
                    and not (ctx.scratch / NEW_JSON).is_file():
                import contextlib

                from harness.runtime import anchored

                # (A link out of the outputs its jail left there is no report of its.)
                with contextlib.suppress(anchored.UnsafePath):
                    anchored.put_file(ctx.outputs_dir, f"{REPORTS}/bandit.json",
                                      ctx.scratch, NEW_JSON)
            return lint.finish(ctx, returncode, outputs, problems, name="Bandit",
                               noun="security findings", ran=RAN, failed_why=FAILED,
                               write=_baseline_findings)
        return scanner.interpret(ctx, returncode, outputs, problems, name="Bandit",
                                 noun="security findings", ran=RAN, failed_why=FAILED)


RUNNER = _Runner()
