# adapters/shellcheck_adapter/runner.py
# Purpose: How Haskap starts ShellCheck (its project's own pinned release build, unmodified)
#   and reads how it ended. Everything is set through its documented options: every shell
#   script of the working copy as ShellCheck itself tells a shell's (its shellFromFilename and
#   shellForExecutable: a *.sh, *.bash, *.bats, *.dash or *.ksh file, or a file with no
#   extension whose first line is a sh, bash, bats, dash, ash, ksh, ksh88, ksh93, oksh or
#   busybox sh shebang: Bats test files, read as Bash with their @test blocks, among them)
#   checked, every severity, its JSON
#   (json1) format written to the scratch through the shell's redirection and written as SARIF
#   2.1.0 by this adapter ("check"); or its own fixes applied to a copy of the working copy
#   ("fix": the unified diff its --format=diff writes, applied by git apply; on Windows, which
#   has no /bin/sh, the jail's trusted interpreter runs the two, FIX_PY). In a person's own
#   run the project's own .shellcheckrc is read as ShellCheck reads it, and the task's
#   "shellcheck:" lines give its other options (-x, -P SCRIPTDIR, --enable=all, -o, --severity,
#   --shell, --exclude...); acting as a check (RunContext.as_check) it runs with --norc, so a
#   scanned repository cannot disable checks. Its `# shellcheck disable=` comments are
#   honoured: it has no option to ignore them.
#   The task's "formats:" line adds its other reports beside the SARIF findings, in reports/:
#   checkstyle and gcc (what CI annotators read) and tty (its terminal output). ShellCheck
#   writes one format a run to its standard output, so the check runs once for the json1
#   findings and once for each report (adapters/_shared/injail/each_format.py).
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import json
import re
import shutil
import sys
from pathlib import Path

from adapters._shared import lint, said, scanner
from adapters._shared import outputs as collect_outputs
from adapters._shared.injail import plain_file
from adapters.gitleaks_adapter.runner import SHIM, asked_formats, each_format

RAW = "shellcheck.json"
# Its other reports a formats: line may ask for (its -f), in the outputs' reports/ folder:
# {name: the file's extension}; each is one its own run writes to its standard output. Its
# json1 report is the findings' (made into SARIF below); json is left out as redundant, and
# diff is the fix entry point's.
REPORTS = "reports"
FORMATS = {"checkstyle": "checkstyle.xml", "gcc": "gcc.txt", "tty": "tty.txt"}
# The extensions and interpreters ShellCheck reads as a shell's (src/ShellCheck/Checker.hs:
# shellFromFilename, with .sh; Data.hs: shellForExecutable), Bats' (.bats, #!/usr/bin/env bats)
# among them.
SUFFIXES = (".sh", ".bash", ".bats", ".dash", ".ksh")
SHEBANG = re.compile(rb"#![ \t]*(?:/\S*/)?(?:env[ \t]+(?:-\S+[ \t]+)*)?"
                     rb"(?:sh|bash|bats|dash|ash|ksh|ksh88|ksh93|oksh|busybox[ \t]+(?:sh|ash))\b")
# The most scripts one run checks (they are named on its command line), and the largest it reads.
MAX_FILES = 3000
MAX_BYTES = 4 * 1024 * 1024
# Its own exit codes: 0 no findings, 1 findings (the check ran either way); 2 a file it could
# not process; 3 a syntax error in the call; 4 an unsupported option.
RAN = frozenset({0, 1})
# What its jail says of its steps, for its graph (adapters/_shared/said.py; its manifest's
# signals): ShellCheck itself says nothing of them.
FINDS = "ShellCheck is given your scripts"
CHECKED = ("ShellCheck parsed each script", "ShellCheck ran its checks on each script",
           "ShellCheck wrote its findings")
FAILED = {2: "a file could not be read", 3: "a bad call", 4: "an option it does not support"}
LEVELS = {"error": "error", "warning": "warning", "info": "note", "style": "note"}
NOOP = "#!/bin/sh\n:\n"
# Its options the task may not give: the run's report format; and, acting as a check, what
# would read the project's configuration or switch checks off.
REFUSED = ("--format", "-f", "--color", "-C")
CHECK_REFUSED = ("--rcfile", "--exclude", "-e", "--severity", "-S", "--include", "-i")
# What "fix" runs on Windows: ShellCheck (argv[3:]) with its diff written to argv[1], then, when
# it ran and has fixes, git (argv[2]) applying them. ShellCheck there writes each line end as
# "\r\n" (a "\r\n" of the script's own as "\r\r\n"), which is undone exactly; git applies the
# diff as it is, whatever line ends Git for Windows' own settings would make; and git looks for
# a repository in the working folder alone (GIT_CEILING_DIRECTORIES, its leading empty entry
# so the folder above is not resolved either, written as git writes the working folder, with
# "/"): a jail may not look at C:\Users above it.
FIX_PY = ("import os, subprocess, sys\n"
          "diff, git, cmd = sys.argv[1], sys.argv[2], sys.argv[3:]\n"
          "got = subprocess.run(cmd, stdout=subprocess.PIPE)\n"
          "with open(diff, 'wb') as f:\n"
          "    f.write(got.stdout.replace(b'\\r\\n', b'\\n'))\n"
          "if got.returncode > 1 or not got.stdout:\n"
          "    sys.exit(got.returncode if got.returncode > 1 else 0)\n"
          "up = os.path.dirname(os.path.abspath(os.curdir)).replace(os.sep, '/')\n"
          "env = {**os.environ, 'GIT_CEILING_DIRECTORIES': os.pathsep + up}\n"
          "sys.exit(subprocess.call([git, '-c', 'core.autocrlf=false', 'apply',\n"
          "                          '--whitespace=nowarn', diff], env=env))\n")


# Returns: The shell scripts of ``workspace`` as paths relative to it, in order (no links,
#   nothing in lint.SKIPPED).
# Errors: ValueError past MAX_FILES.
def find_scripts(workspace: Path) -> list[str]:
    found: list[str] = []
    for p in sorted(workspace.rglob("*")):
        rel = p.relative_to(workspace)
        if (p.is_symlink() or not p.is_file() or lint.SKIPPED.intersection(rel.parts[:-1])
                or p.stat().st_size > MAX_BYTES):
            continue
        ok = p.suffix.lower() in SUFFIXES
        if not ok and not p.suffix:
            try:
                ok = bool(SHEBANG.match(plain_file.read_bytes(p, within=workspace, most=256)))
            except OSError:
                ok = False
        if ok:
            found.append(rel.as_posix())
            if len(found) > MAX_FILES:
                raise ValueError(f"the working copy holds more than {MAX_FILES} shell scripts")
    return found


# Returns: ShellCheck's json1 report ``data`` as a SARIF 2.1.0 log: each comment a result of
#   the rule SC<code>, at its place in its file; an error is an error, a warning a warning, and
#   info and style are notes.
# Errors: ValueError when ``data`` is not a json1 report.
def sarif(data: object) -> dict:
    comments = data.get("comments") if isinstance(data, dict) else None
    if not isinstance(comments, list):
        raise ValueError("not ShellCheck's json1 report")
    rules: dict[str, dict] = {}
    results = []
    for c in comments:
        if not isinstance(c, dict) or not isinstance(c.get("code"), int):
            raise ValueError("a comment of its report has no code")
        rule = f"SC{c['code']}"
        level = LEVELS.get(str(c.get("level")), "warning")
        rules.setdefault(rule, {"id": rule, "helpUri": f"https://www.shellcheck.net/wiki/{rule}",
                                "defaultConfiguration": {"level": level}})
        region = {"startLine": c.get("line"), "startColumn": c.get("column"),
                  "endLine": c.get("endLine"), "endColumn": c.get("endColumn")}
        results.append({
            "ruleId": rule, "level": level, "message": {"text": str(c.get("message") or "")},
            "locations": [{"physicalLocation": {
                "artifactLocation": {"uri": str(c.get("file") or "")},
                "region": {k: v for k, v in region.items() if isinstance(v, int)}}}]})
    return lint.sarif_log({"name": "ShellCheck", "informationUri": "https://www.shellcheck.net",
                           "rules": list(rules.values())}, results)


def _write(ctx) -> None:
    raw = ctx.scratch / RAW
    try:
        data = json.loads(raw.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"{RAW} cannot be read as JSON ({exc})") from exc
    collect_outputs.put(ctx, scanner.FINDINGS, json.dumps(sarif(data), indent=1))


class _Runner:

    def prepare(self, ctx):
        files = find_scripts(ctx.workspace)
        library = (getattr(ctx, "inputs", None) or {}).get("library")
        if library is not None:
            # The person's Library files too (bound read-only by harness.entries.run).
            files += find_scripts(Path(library))
        if not files:
            # Nothing to check: ShellCheck is run on a script that holds nothing to report,
            # so it still ends as itself and writes a report with no findings.
            empty = ctx.scratch / "empty.sh"
            empty.write_bytes(NOOP.encode())  # its own line ends, on Windows too
            files = [str(empty)]
        own = scanner.honours_project(ctx)
        options = scanner.task_options(ctx, "shellcheck",
                                       REFUSED + (() if own else CHECK_REFUSED))
        controls = [] if own else ["--norc"]
        asked = asked_formats(ctx, FORMATS, name="ShellCheck")
        if asked and getattr(getattr(ctx, "entry_point", None), "id", "") == "fix":
            raise ValueError("ShellCheck's other reports (formats:) are its check's")
        if getattr(getattr(ctx, "entry_point", None), "id", "") == "fix":
            # Its own fixes, as the unified diff its --format=diff writes, applied to the working
            # copy by git apply (only where it has one: an empty diff changes nothing).
            files = find_scripts(ctx.workspace)
            diff = ctx.scratch / "shellcheck.diff"
            script = ('"$@" > "$0"; code=$?; [ "$code" -le 1 ] || exit "$code"; '
                      '[ -s "$0" ] || exit 0; exec git apply --whitespace=nowarn "$0"')
            command = [str(scanner.program(ctx)), *controls, *options, "--format=diff", "--"]
            if sys.platform == "win32":
                from harness.platform.windows import windows_sandbox

                git = shutil.which("git")
                if git is None:
                    raise ValueError("ShellCheck's fixes are applied with git, which is not "
                                     "installed here")
                # Git for Windows' own folder (its cmd\git.exe starts the git beside it): one
                # every jail may read (Program Files), as /usr/bin's git is in a Linux jail.
                root = Path(git).resolve().parent.parent
                if not windows_sandbox.readable_by_every_container(str(root)):
                    raise ValueError(f"ShellCheck's fixes are applied with git, and the git at "
                                     f"{git} is not where a sandboxed program may run it "
                                     "(install Git for Windows in Program Files)")
                if not files:
                    empty = ctx.scratch / "empty.sh"
                    empty.write_bytes(NOOP.encode())
                    files = [str(empty)]
                argv = [lint.SYSTEM_PYTHON, "-I", "-c", FIX_PY, str(diff), git, *command,
                        *files]
                return said.plan(scanner.plan(ctx, argv, scanner.env(ctx), writes=True),
                                 [FINDS], CHECKED[:2])
            argv = ["/bin/sh", "-c", script, str(diff), *command, *(files or ["/dev/null"])]
            return said.plan(scanner.plan(ctx, argv, scanner.env(ctx), writes=True), [FINDS],
                             CHECKED[:2])
        if not asked:
            argv = lint.to_file(ctx.scratch / RAW, [scanner.program(ctx), *controls, *options,
                                                    "--format=json1", "--", *files])
            return said.plan(scanner.plan(ctx, argv, scanner.env(ctx)), [FINDS], CHECKED, RAN)
        # Its other reports, as the task's formats: line asks, in reports/: each its own run,
        # the json1 findings first, every one written to its standard output (ShellCheck has
        # no output-file option), through the shim that runs a program once for each format.
        folder = ctx.outputs_dir / REPORTS
        folder.mkdir(parents=True, exist_ok=True)
        command = [scanner.program(ctx), *controls, *options, "-f", "{format}", "--", *files]
        runs = [("json1", str(ctx.scratch / RAW), []),
                *((n, str(folder / f"shellcheck.{FORMATS[n]}"), []) for n in asked)]
        argv = each_format(command, runs, RAN, stdout=("json1", *asked))
        return said.plan(scanner.plan(ctx, argv, scanner.env(ctx), ro=(SHIM,)), [FINDS],
                         CHECKED, RAN)

    def interpret(self, ctx, returncode, outputs, problems):
        if getattr(getattr(ctx, "entry_point", None), "id", "") == "fix":
            from harness.entries.contract import Outcome

            if returncode == 0 and not problems:
                return Outcome(status="completed", outputs=outputs,
                               detail="ShellCheck's fixes were applied to the working copy.")
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail=f"ShellCheck's fixes could not be applied (status "
                                  f"{returncode}).")
        return lint.finish(ctx, returncode, outputs, problems, name="ShellCheck",
                           noun="shell findings", ran=RAN, failed_why=FAILED, write=_write)


RUNNER = _Runner()
