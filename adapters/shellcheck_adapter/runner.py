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
#   ("fix": the unified diff its --format=diff writes, applied by git apply). In a person's own
#   run the project's own .shellcheckrc is read as ShellCheck reads it, and the task's
#   "shellcheck:" lines give its other options (-x, -P SCRIPTDIR, --enable=all, -o, --severity,
#   --shell, --exclude...); acting as a check (RunContext.as_check) it runs with --norc, so a
#   scanned repository cannot disable checks. Its `# shellcheck disable=` comments are
#   honoured: it has no option to ignore them.
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import json
import re
from pathlib import Path

from adapters._shared import lint, scanner

RAW = "shellcheck.json"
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
FAILED = {2: "a file could not be read", 3: "a bad call", 4: "an option it does not support"}
LEVELS = {"error": "error", "warning": "warning", "info": "note", "style": "note"}
NOOP = "#!/bin/sh\n:\n"
# Its options the task may not give: the run's report format; and, acting as a check, what
# would read the project's configuration or switch checks off.
REFUSED = ("--format", "-f", "--color", "-C")
CHECK_REFUSED = ("--rcfile", "--exclude", "-e", "--severity", "-S", "--include", "-i")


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
                with p.open("rb") as f:
                    ok = bool(SHEBANG.match(f.read(256)))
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
    (ctx.outputs_dir / scanner.FINDINGS).write_text(json.dumps(sarif(data), indent=1),
                                                    encoding="utf-8")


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
            empty.write_text(NOOP, encoding="utf-8")
            files = [str(empty)]
        own = scanner.honours_project(ctx)
        options = scanner.task_options(ctx, "shellcheck",
                                       REFUSED + (() if own else CHECK_REFUSED))
        controls = [] if own else ["--norc"]
        if getattr(getattr(ctx, "entry_point", None), "id", "") == "fix":
            # Its own fixes, as the unified diff its --format=diff writes, applied to the working
            # copy by git apply (only where it has one: an empty diff changes nothing).
            files = find_scripts(ctx.workspace)
            diff = ctx.scratch / "shellcheck.diff"
            script = ('"$@" > "$0"; code=$?; [ "$code" -le 1 ] || exit "$code"; '
                      '[ -s "$0" ] || exit 0; exec git apply --whitespace=nowarn "$0"')
            argv = ["/bin/sh", "-c", script, str(diff), str(scanner.program(ctx)), *controls,
                    *options, "--format=diff", "--", *(files or ["/dev/null"])]
            return scanner.plan(ctx, argv, scanner.env(ctx), writes=True)
        argv = lint.to_file(ctx.scratch / RAW, [scanner.program(ctx), *controls, *options,
                                                "--format=json1", "--", *files])
        return scanner.plan(ctx, argv, scanner.env(ctx))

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
