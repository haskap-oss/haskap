# adapters/vale_adapter/runner.py
# Purpose: How Haskap starts Vale (its project's own pinned release build, unmodified) and
#   reads how it ended. Everything is set through its documented options: the working copy's
#   Markdown and text files checked against Vale's own rules and the pinned styles the task
#   picks (Microsoft by default; Google, write-good, proselint, Readability and alex too),
#   by Haskap's configuration alone (--config; its global configuration is not read), every
#   alert reported (suggestions too), as Vale's JSON. Its alerts are also written as SARIF
#   2.1.0 (error, warning and suggestion as error, warning and note), so it can act as a check
#   (harness.checks.findings).
#   The checked project cannot switch its rules off: its prose files are copied into the
#   scratch (and only they), so a .vale.ini or styles of its own are not read, and its inline
#   `<!-- vale off -->` comments are made inert in the copy (the same lines, so every alert's
#   line is the file's own).
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

from adapters._shared import outputs as collect_outputs
from adapters._shared import scanner
from harness.entries.contract import Outcome

REPORT = "vale.json"
SUFFIXES = (".md", ".markdown", ".txt")
# Folders that are not the project's own writing.
SKIPPED = {".git", "node_modules", ".venv", "venv", "site-packages", ".tox", "dist", "build"}
MAX_BYTES = 64 * 1024 * 1024
# Its inline switches (`<!-- vale off -->`, `<!-- vale Microsoft.We = NO -->`), made inert.
SWITCH = re.compile(r"<!--(\s*)vale\b", re.IGNORECASE)
LEVELS = {"error": "error", "warning": "warning", "suggestion": "note"}
# The style packages installed with it; the task may pick any of them.
STYLES = ("Microsoft", "Google", "write-good", "proselint", "Readability", "alex")
DEFAULT_STYLES = ("Microsoft",)
# Its own exit codes with --no-exit: 0 it ran (alerts or none); anything else, it failed.
FAILED = {1: "it could not run (a bad option, configuration or file)",
          2: "it could not run (a bad option, configuration or file)"}


# Copies the prose files of ``workspace`` (no links, nothing in SKIPPED) into ``dest`` at the
#   same paths, each inline switch made inert.
# Returns: How many it copied.
# Errors: ValueError past MAX_BYTES.
def copy_prose(workspace: Path, dest: Path) -> int:
    n = size = 0
    for p in sorted(workspace.rglob("*")):
        rel = p.relative_to(workspace)
        if (p.suffix.lower() not in SUFFIXES or p.is_symlink() or not p.is_file()
                or SKIPPED.intersection(rel.parts[:-1])):
            continue
        size += p.stat().st_size
        if size > MAX_BYTES:
            raise ValueError(f"the working copy's prose is over {MAX_BYTES >> 20} MB")
        (dest / rel).parent.mkdir(parents=True, exist_ok=True)
        text = p.read_text(encoding="utf-8", errors="replace")
        (dest / rel).write_text(SWITCH.sub(r"<!--\1haskap-ignored", text), encoding="utf-8")
        n += 1
    return n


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


class _Runner:

    def prepare(self, ctx):
        inst = ctx.install_dir
        prose = ctx.scratch / "prose"
        if prose.exists():
            shutil.rmtree(prose)
        prose.mkdir(parents=True)
        copy_prose(ctx.workspace, prose)
        ini = ctx.scratch / "haskap-vale.ini"
        ini.write_text(f"StylesPath = {inst / 'styles'}\nMinAlertLevel = suggestion\n\n"
                       "[*.{md,markdown,txt}]\nBasedOnStyles = "
                       + ", ".join(("Vale", *styles(ctx))) + "\n",
                       encoding="utf-8")
        inner = [str(scanner.program(ctx)), "--config", str(ini), "--no-global", "--no-exit",
                 "--no-wrap", "--output", "JSON", "."]
        # A shell started as `exec`, the arguments passed as arguments: its JSON kept whole.
        argv = ["/bin/sh", "-c", 'exec "$@" > "$HASKAP_VALE_JSON"', "sh", *inner]
        env = scanner.env(ctx, HASKAP_VALE_JSON=str(ctx.outputs_dir / REPORT))
        return scanner.plan(ctx, argv, env, chdir=prose)

    def interpret(self, ctx, returncode, outputs, problems):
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
                       detail=f"Vale found {n} prose alerts" + ("." if n else " (none)."))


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
