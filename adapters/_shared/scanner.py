# adapters/_shared/scanner.py
# Purpose: What every adapter of a tool that calls no model and scans the run's working copy
#   shares (gitleaks, opengrep, osv-scanner, lychee): the launch plan (its pinned program from its
#   installation, the working copy read-only, its findings written to the outputs folder,
#   a home and temporary folder of its own in the scratch, nothing of the person's), and how
#   its exit is read (the exit codes that mean "the scan ran", and its findings checked as
#   SARIF 2.1.0 and counted).
# Used by: adapters/gitleaks_adapter, adapters/opengrep_adapter,
#   adapters/osv_scanner_adapter and adapters/lychee_adapter (runner.py).
#
# A scanner is given no model, no grant token and no risk socket: the environment holds
# only its own folders, so nothing reaches it that a model client could use.

from __future__ import annotations

import json
from collections.abc import Iterable
from pathlib import Path

from harness.entries.contract import LaunchPlan, Outcome, OutputFile, RunContext

# The file every scanner writes its findings to, in the outputs folder (its manifest's
# ``findings`` output names the same file).
FINDINGS = "findings.sarif.json"
SARIF_VERSION = "2.1.0"


# Returns: The pinned program of ``ctx``'s installation (harness.entries.install.program).
# Errors: ValueError when it is not there (nothing has started).
def program(ctx: RunContext) -> Path:
    from harness.entries import install

    p = install.program(ctx.entry, ctx.install_dir)
    if not p.is_file():
        raise ValueError(f"{ctx.entry.manifest.name}'s program is not in its installation")
    return p


# Returns: The environment a scanner runs with: its home, cache and temporary folder in
#   its scratch, plain output, and ``extra``; nothing else (no key, no token).
def env(ctx: RunContext, **extra: str) -> dict[str, str]:
    home = ctx.scratch / "home"
    cache = ctx.scratch / "cache"
    for d in (home, cache):
        d.mkdir(parents=True, exist_ok=True)
    return {"HOME": str(home), "XDG_CACHE_HOME": str(cache), "XDG_CONFIG_HOME": str(home),
            "TMPDIR": str(ctx.scratch), "LANG": "C.UTF-8", "NO_COLOR": "1",
            "PATH": "/usr/bin:/bin", **extra}


# Returns: The launch plan for ``argv`` (whose first item is the pinned program), the
#   working copy bound read-only and its working directory (or ``chdir``: the scratch, for
#   a program that reads its configuration from where it starts), ``ro`` added read-only
#   (its rules or configuration), the outputs folder and scratch writable.
def plan(ctx: RunContext, argv: Iterable[str], environment: dict[str, str], *,
         ro: Iterable[Path] = (), chdir: Path | None = None) -> LaunchPlan:
    return LaunchPlan(argv=tuple(str(a) for a in argv), env=environment,
                      chdir=chdir or ctx.workspace,
                      ro=(ctx.install_dir, ctx.workspace, *ro),
                      rw=(ctx.outputs_dir, ctx.scratch))


# Returns: (the number of results in SARIF file ``path``, "") or (0, why it is not SARIF
#   2.1.0 with a list of runs).
def count_sarif(path: Path) -> tuple[int, str]:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return 0, f"{Path(path).name} cannot be read as JSON ({exc})"
    if not isinstance(data, dict) or data.get("version") != SARIF_VERSION \
            or not isinstance(data.get("runs"), list):
        return 0, f"{Path(path).name} is not a SARIF {SARIF_VERSION} log"
    n = 0
    for run in data["runs"]:
        results = run.get("results") if isinstance(run, dict) else None
        if results is not None and not isinstance(results, list):
            return 0, f"{Path(path).name} has a run whose results are not a list"
        n += len(results or [])
    return n, ""


# Returns: How a scan ended: completed when it exited with one of ``ran`` (the codes that
#   mean the scan ran, findings or not), every required output is present and valid, and
#   its findings are a SARIF log (the detail counts them as ``noun``); failed otherwise,
#   with ``failed_why`` (the scanner's own words for a known code) when given.
def interpret(ctx: RunContext, returncode: int, outputs: tuple[OutputFile, ...],
              problems: tuple[str, ...], *, name: str, noun: str,
              ran: frozenset[int] = frozenset({0}),
              failed_why: dict[int, str] | None = None) -> Outcome:
    if returncode not in ran:
        why = (failed_why or {}).get(returncode, "")
        return Outcome(status="failed", outputs=outputs, problems=problems,
                       detail=f"{name} exited with status {returncode}"
                       + (f": {why}" if why else "."))
    found = [o for o in outputs if o.path.name == FINDINGS]
    sarif_problems = list(problems)
    count = 0
    for o in found:
        n, why = count_sarif(o.path)
        count += n
        if why:
            sarif_problems.append(f"{o.name}: {why}")
    if sarif_problems or not found:
        return Outcome(status="failed", outputs=outputs,
                       problems=tuple(sarif_problems or [f"{FINDINGS}: not produced"]),
                       detail=f"{name} ran but its findings are not usable.")
    return Outcome(status="completed", outputs=outputs,
                   detail=f"{name} found {count} {noun}" + ("." if count else " (none)."))
