# adapters/gitleaks_adapter/runner.py
# Purpose: How Haskap starts gitleaks as a catalog entry (its project's own pinned release
#   build, unmodified) and reads how it ended. Everything is set through its documented
#   options: `gitleaks dir` over the working copy ("scan"), or `gitleaks git` over its git
#   history ("history": every commit's changes, so a secret deleted from the files but still
#   in a commit is found), every secret redacted in what it writes, findings as SARIF, and an
#   exit status that does not depend on whether it found anything. In a person's own run the
#   scanned project's own configuration is read as gitleaks reads it (its .gitleaks.toml, its
#   .gitleaksignore, gitleaks:allow comments), and the task's "gitleaks:" lines give its other
#   options (--max-archive-depth, --max-decode-depth, --enable-rule, --baseline-path,
#   --config <file of the working copy>, --log-opts for history...); acting as a check
#   (RunContext.as_check), its own default rules from the pinned source (config/gitleaks.toml,
#   the file its binary embeds) are used and nothing of the project's is honoured, so a scanned
#   repository cannot replace or loosen them.
#   The task's "formats:" line adds its other reports beside the findings, in reports/: json,
#   csv, junit, its own report templates (basic, leet, myspace, w98, wxp: the pinned source's
#   report_templates/, each an HTML page), and "template" with a "template:" line naming a
#   template of the person's own (a Go text/template file of the working copy; --report-
#   template). gitleaks writes one format a run, so the scan runs once for the findings and
#   once for each report (adapters/_shared/injail/each_format.py), every one redacted.
# Used by: harness.entries.run (loaded from this file as RUNNER); adapters/ruff_adapter and
#   adapters/bandit_adapter (runner.py: SHIM, asked_formats, each_format).

from __future__ import annotations

import re
from pathlib import Path

from adapters._shared import said, scanner

HERE = Path(__file__).resolve().parent
# The shim that runs a scanner once for each report format (standard library only), and the
# system's python3 that runs it.
SHIM = HERE.parent / "_shared" / "injail" / "each_format.py"
PYTHON = "/usr/bin/python3"
# Its other reports a formats: line may ask for, in the outputs' reports/ folder:
# {name: the file's extension}; its sarif is the findings.
REPORTS = "reports"
FORMATS = {"json": "json", "csv": "csv", "junit": "junit.xml"}
# Its own report templates (the pinned source's report_templates/<name>.tmpl), each an HTML page.
TEMPLATES = ("basic", "leet", "myspace", "w98", "wxp")

# What its jail says of its steps, for its graph (adapters/_shared/said.py; its manifest's
# signals): gitleaks itself says nothing of them.
CHECKED = ("gitleaks picked each file's rules by their keywords", "gitleaks matched its rules",
           "gitleaks wrote its findings")

# Its options the task may not give: the run's report, its format and its exit status; and,
# acting as a check, anything that would replace or loosen its rules.
REFUSED = ("--report-path", "-r", "--report-format", "-f", "--exit-code", "--report-template",
           "--source", "-s")
CHECK_REFUSED = ("--config", "-c", "--gitleaks-ignore-path", "-i", "--baseline-path", "-b",
                 "--enable-rule", "--max-target-megabytes", "--ignore-gitleaks-allow")



# Returns: The task's first "<key>:" line's value, or "".
def task_line(ctx, *keys: str) -> str:
    task = (getattr(ctx, "inputs", None) or {}).get("task")
    text = Path(task).read_text(encoding="utf-8", errors="replace") if task is not None else ""
    m = re.search(rf"^\s*(?:{'|'.join(map(re.escape, keys))})\s*:[ \t]*(\S.*?)[ \t]*$", text,
                  re.MULTILINE | re.IGNORECASE)
    return m.group(1) if m else ""


# Returns: The formats the task's "formats:" line names, in order, each once, lower case, its
#   findings' own (``findings``) left out; [] for none.
# Errors: ValueError for a format ``name`` does not write (``known``).
def asked_formats(ctx, known, *, name: str, findings: str = "sarif") -> list[str]:
    names = [f.strip().lower() for f in task_line(ctx, "formats", "format").split(",")
             if f.strip()]
    bad = [n for n in names if n not in known and n != findings]
    if bad:
        raise ValueError(f"{name} writes no report {', '.join(bad)} ("
                         + ", ".join(sorted(known)) + ")")
    return [n for n in dict.fromkeys(names) if n != findings]


# Returns: The shim's command that runs ``command`` (whose "{format}" and "{report}" each run
#   fills) once for each of ``runs`` ((its format, its file, its own arguments), the findings
#   first), each run's exit status one of ``ran``; a format of ``stdout`` (one that prints its
#   report rather than writing it) has its standard output written to its file.
def each_format(command, runs, ran, stdout=()) -> list[str]:
    out = [PYTHON, "-I", str(SHIM), "--ran", ",".join(str(c) for c in sorted(ran))]
    for fmt, path, extra in runs:
        out += ["--each", f"{fmt}={path}", *(a for e in extra for a in ("--with", str(e))),
                *(("--stdout", "1") if fmt in stdout else ())]
    return [*out, "--", *(str(a) for a in command)]


# Returns: (the reports the task's "formats:" and "template:" lines ask for, as (its
#   --report-format, its file in reports/ ("{tag}" in it for a run of each target), its own
#   arguments), the folders they read): [] for none.
# Errors: ValueError for a format gitleaks does not write, a template that is not a file of
#   the working copy, or "template" without one.
def reports(ctx) -> tuple[list[tuple[str, str, list[str]]], tuple[Path, ...]]:
    names = asked_formats(ctx, (*FORMATS, *TEMPLATES, "template"), name="gitleaks")
    folder = ctx.outputs_dir / REPORTS
    out: list[tuple[str, str, list[str]]] = []
    ro: list[Path] = []
    for n in names:
        if n in FORMATS:
            out.append((n, str(folder / f"gitleaks{{tag}}.{FORMATS[n]}"), []))
        elif n in TEMPLATES:
            bundled = (ctx.entry.source_dir / "report_templates" / f"{n}.tmpl"
                       if ctx.entry.source_dir is not None else None)
            if bundled is None or not bundled.is_file():
                raise ValueError(f"gitleaks's {n} template is missing from its pinned source")
            out.append(("template", str(folder / f"gitleaks{{tag}}.{n}.html"),
                        ["--report-template", str(bundled)]))
            ro.append(bundled.parent)
    own = task_line(ctx, "template")
    if own or "template" in names:
        if not own:
            raise ValueError("name your report template with a template: line (a file of the "
                             "working copy)")
        ws = Path(ctx.workspace).resolve()
        path = (ws / own).resolve()
        if not path.is_relative_to(ws) or not path.is_file():
            raise ValueError(f"the template {own!r} is not a file of the working copy")
        stem = path.name.removesuffix(".tmpl").removesuffix(".tpl")
        ext = stem.rsplit(".", 1)[1] if "." in stem else "txt"
        out.append(("template", str(folder / f"gitleaks{{tag}}-template.{ext}"),
                    ["--report-template", str(path)]))
    if out:
        folder.mkdir(parents=True, exist_ok=True)
    return out, tuple(dict.fromkeys(ro))


class _Runner:

    def prepare(self, ctx):
        if ctx.entry.source_dir is None:
            raise ValueError("gitleaks's pinned source (its default rules) is missing")
        rules = ctx.entry.source_dir / "config" / "gitleaks.toml"
        if not rules.is_file():
            raise ValueError(f"{rules} is missing from gitleaks's pinned source")
        own = scanner.honours_project(ctx)
        options = scanner.task_options(ctx, "gitleaks",
                                       REFUSED + (() if own else CHECK_REFUSED))
        history = ctx.entry_point.id == "history"
        if history and not (ctx.workspace / ".git").exists():
            raise ValueError("the working copy is not a git repository: its history cannot be "
                             "scanned")
        controls: list[str] = []
        ro: tuple = (rules.parent,)
        if not own:
            # An empty folder: no .gitleaksignore, whatever the working copy holds.
            no_ignores = ctx.scratch / "no-ignores"
            no_ignores.mkdir(parents=True, exist_ok=True)
            controls = ["--config", str(rules), "--gitleaks-ignore-path", str(no_ignores),
                        "--ignore-gitleaks-allow"]
        each, templates = reports(ctx)
        ro += templates
        fmt, path = ("{format}", "{report}") if each else ("sarif", "{out}")
        common = [*controls, "--redact", "--no-banner", "--no-color", "--log-level", "warn",
                  "--exit-code", "0", *options, "--report-format", fmt]

        # Returns: ``command`` (its report ``path``) as it is with no report asked for; else
        #   the shim around it, its findings first into ``sarif`` and then each report.
        def wrap(command: list, sarif: str, tag: str | None = None) -> list:
            if not each:
                return [str(a).replace("{out}", sarif) for a in command]
            runs = [("sarif", sarif, []), *((f, p if tag is None else p.replace("{tag}", tag),
                                             x) for f, p, x in each)]
            return each_format(command, runs, frozenset({0}))

        if history:
            # Its git history: gitleaks reads it with git (git log -p), the working copy's
            # repository read-only.
            argv = wrap([scanner.program(ctx), "git", str(ctx.workspace), *common,
                         "--report-path", path], str(ctx.outputs_dir / scanner.FINDINGS), "")
            return said.plan(scanner.plan(ctx, argv, scanner.env(ctx),
                                          ro=(*ro, *((SHIM,) if each else ()))),
                             ["gitleaks reads your git history"], CHECKED)
        # The working copy by its absolute path: gitleaks always reads a .gitleaksignore at
        # the top of what it scans, whose entries name findings by path, and a repository
        # cannot know the run's own folder to name its files by it.
        # And the person's Library files when given (one target a run of its: each scanned in
        # turn, their SARIF runs in one log).
        argv, more = scanner.each_target(ctx, wrap([
            scanner.program(ctx), "dir", "{target}", *common, "--report-path", path], "{out}"),
            sarif=ctx.outputs_dir / scanner.FINDINGS)
        return said.plan(scanner.plan(ctx, argv, scanner.env(ctx),
                                      ro=(*ro, *more, *((SHIM,) if each else ()))),
                         ["gitleaks reads your files"], CHECKED)

    def interpret(self, ctx, returncode, outputs, problems):
        return scanner.interpret(ctx, returncode, outputs, problems, name="gitleaks",
                                 noun="possible secrets")


RUNNER = _Runner()
