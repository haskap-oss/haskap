# adapters/lychee_adapter/runner.py
# Purpose: How Haskap starts lychee as a catalog entry (its project's own pinned release
#   build, unmodified) and reads how it ended. Everything is set through its documented
#   options: offline (only links to the working copy's own files are checked; nothing is
#   fetched), or for its check-web entry point its web links too, through the run's
#   public-web way out (its proxy variables; at most 8 at a time); links to headings
#   checked too, no cache, its JSON summary written to the outputs folder. It starts in its scratch, so a lychee.toml or .lycheeignore the
#   repository holds (which can exclude links) is not read. Its broken links are also
#   written as SARIF 2.1.0 (each an error, by the file it is in), so it can act as a check
#   (harness.checks.findings).
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import json

from adapters._shared import outputs as collect_outputs
from adapters._shared import scanner
from harness.entries.contract import Outcome

REPORT = "links.json"
# lychee's own exit codes: 0 every link works, 2 some are broken (the check ran either way);
# 1 an unexpected error, 3 its configuration could not be read.
RAN = frozenset({0, 2})
FAILED = {1: "an unexpected error", 3: "its configuration could not be read"}


class _Runner:

    def prepare(self, ctx):
        # Its web links too (check-web), through the run's public-web way out (the broker
        # sets its proxy variables); else offline.
        web = ctx.entry_point.id == "check-web"
        argv = [scanner.program(ctx), *(() if web else ("--offline",)), "--include-fragments",
                "--no-progress", "--cache=false", "--max-concurrency", "8", "--format", "json",
                "--output", str(ctx.outputs_dir / REPORT), str(ctx.workspace)]
        return scanner.plan(ctx, argv, scanner.env(ctx), chdir=ctx.scratch)

    def interpret(self, ctx, returncode, outputs, problems):
        if returncode not in RAN:
            why = FAILED.get(returncode, "")
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail=f"lychee exited with status {returncode}"
                           + (f": {why}" if why else "."))
        # Its findings as SARIF are written below, from its summary.
        problems = tuple(p for p in problems if p != "findings: not produced")
        report = [o for o in outputs if o.path.name == REPORT]
        try:
            data = json.loads(report[0].path.read_text(encoding="utf-8")) if report else None
        except (OSError, ValueError):
            data = None
        if problems or not isinstance(data, dict) or not isinstance(data.get("errors"), int):
            return Outcome(status="failed", outputs=outputs,
                           problems=problems or (f"{REPORT}: not lychee's JSON summary",),
                           detail="lychee ran but its report is not usable.")
        broken, total = data["errors"], data.get("total", 0)
        (ctx.outputs_dir / scanner.FINDINGS).write_text(
            json.dumps(sarif(data, ctx.workspace), indent=1), encoding="utf-8")
        outputs, problems = collect_outputs.collect(ctx)
        if problems:
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail="lychee ran but its findings could not be written.")
        return Outcome(status="completed", outputs=outputs,
                       detail=f"lychee checked {total} links: {broken} broken.")


# Returns: lychee's JSON summary ``data`` as a SARIF 2.1.0 log: each broken link of its
#   error_map a result of level error, located in the file it is in (relative to
#   ``workspace`` when inside it) at its line when lychee gives one.
def sarif(data: dict, workspace) -> dict:
    from pathlib import Path

    root = str(Path(workspace).resolve()).rstrip("/") + "/"
    results = []
    for where, links in sorted((data.get("error_map") or {}).items()):
        uri = str(where)
        uri = uri.removeprefix(root)
        for link in links if isinstance(links, list) else ():
            if not isinstance(link, dict):
                continue
            status = link.get("status")
            why = (status.get("text") or status.get("details") if isinstance(status, dict)
                   else status) or "broken"
            loc = {"artifactLocation": {"uri": uri}}
            span = link.get("span")
            if isinstance(span, dict) and isinstance(span.get("line"), int):
                loc["region"] = {"startLine": span["line"]}
            # A link into the working copy, by its path in it (not the run's own folder).
            url = str(link.get("url") or "").removeprefix("file://").removeprefix(root)
            results.append({"ruleId": "broken-link", "level": "error",
                            "message": {"text": f"{url}: {why}"},
                            "locations": [{"physicalLocation": loc}]})
    return {"version": scanner.SARIF_VERSION,
            "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
            "runs": [{"tool": {"driver": {"name": "lychee", "rules": [
                {"id": "broken-link", "shortDescription": {"text": "A link that is broken"},
                 "defaultConfiguration": {"level": "error"}}]}},
                      "results": results}]}


RUNNER = _Runner()
