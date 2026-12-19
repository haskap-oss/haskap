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

from adapters._shared.jail_path import jail_path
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
#   its scratch, plain output, the system's programs and git on its PATH, and ``extra``;
#   nothing else (no key, no token).
def env(ctx: RunContext, **extra: str) -> dict[str, str]:
    home = ctx.scratch / "home"
    cache = ctx.scratch / "cache"
    for d in (home, cache):
        d.mkdir(parents=True, exist_ok=True)
    return {"HOME": str(home), "XDG_CACHE_HOME": str(cache), "XDG_CONFIG_HOME": str(home),
            "TMPDIR": str(ctx.scratch), "LANG": "C.UTF-8", "NO_COLOR": "1",
            "PATH": jail_path(git=True), **extra}


# Returns: Whether the run may read the scanned project's own configuration (its rules,
#   ignore files, inline ignores), as the tool would without Haskap: in a person's own run,
#   yes; acting as a check of a result or the run's working copy (RunContext.as_check), no, so
#   what it checks cannot loosen its rules.
def honours_project(ctx: RunContext) -> bool:
    return not getattr(ctx, "as_check", False)


# Returns: The tool's own options the task's "<name>:" lines give ("ruff: --select E,F
#   --line-length 100"), in order, each line read as a shell would split it.
# Errors: ValueError for a line it cannot read, or an option in ``refused`` (what Haskap sets
#   for the run: its output, its report format, its config when acting as a check...), given
#   alone, as --opt=value, or attached to its short form (-ovalue).
def task_options(ctx: RunContext, name: str, refused: Iterable[str] = ()) -> list[str]:
    import re
    import shlex

    inputs = getattr(ctx, "inputs", None) or {}
    # (Its task, or an entry's that names it otherwise: Codex Security's "target".)
    task = inputs.get("task") or inputs.get("target")
    if task is None:
        return []
    text = Path(task).read_text(encoding="utf-8", errors="replace")
    refused = frozenset(refused)
    shorts = tuple(r for r in refused if len(r) == 2 and r[0] == "-" and r[1] != "-")
    out: list[str] = []
    for m in re.finditer(rf"^\s*{re.escape(name)}\s*:[ \t]*(.+?)[ \t]*$", text,
                         re.MULTILINE | re.IGNORECASE):
        try:
            args = shlex.split(m.group(1))
        except ValueError as exc:
            raise ValueError(f"the task's {name}: line cannot be read: {exc}") from None
        for a in args:
            flag = a.split("=", 1)[0]
            if flag in refused or (a.startswith(shorts) and not a.startswith("--")
                                   and shorts):
                raise ValueError(f"the task's {name}: line gives {flag}, which Haskap sets for "
                                 "the run")
        out += args
    return out


# Returns: The launch plan for ``argv`` (whose first item is the pinned program), the
#   working copy bound read-only and its working directory (or ``chdir``: the scratch, for
#   a program that reads its configuration from where it starts), ``ro`` added read-only
#   (its rules or configuration), the outputs folder and scratch writable.
# Returns: What a scanner that takes several paths checks: its working copy (``here``: its
#   own name for it, "." where it runs there), and the person's Library files when the run was
#   given them (its "library" input, bound read-only by harness.entries.run).
def targets(ctx: RunContext, here: str = ".") -> list[str]:
    library = (getattr(ctx, "inputs", None) or {}).get("library")
    return [here, *((str(library),) if library is not None else ())]


# Returns: (argv, ro) of a scanner that takes one target a run, on the working copy and, when
#   the run is given files from the person's Library, those too: ``command`` with "{target}"
#   (the target's path), "{name}" ("workspace" or "library"), "{out}" (its own SARIF file, when
#   ``sarif`` names the merged one) and "{tag}" ("" for the working copy, "-library" for the
#   Library), run once a target by
#   injail/each_target.py with SARIF runs merged into ``sarif``; with no Library, ``command``
#   itself on the working copy (``sarif`` its own file). ``ro`` is what it adds read-only.
def each_target(ctx: RunContext, command: Iterable[str], *,
                sarif: Path | None = None) -> tuple[list[str], tuple[Path, ...]]:
    library = (getattr(ctx, "inputs", None) or {}).get("library")
    command = [str(a) for a in command]
    if library is None:
        return ([a.replace("{target}", str(ctx.workspace)).replace("{tag}", "")
                 .replace("{name}", "workspace").replace("{out}", str(sarif or ""))
                 for a in command], ())
    each = Path(__file__).resolve().parent / "injail" / "each_target.py"
    return (["/usr/bin/python3", "-I", str(each),
             *(("--sarif", str(sarif)) if sarif is not None else ()),
             "--target", f"workspace={ctx.workspace}", "--target", f"library={library}",
             "--", *command], (each, Path(library)))


def plan(ctx: RunContext, argv: Iterable[str], environment: dict[str, str], *,
         ro: Iterable[Path] = (), chdir: Path | None = None,
         writes: bool = False) -> LaunchPlan:
    # ``writes``: a fix or format entry point, whose change to the working copy is its result
    # (its manifest's workspace rw), the working copy bound writable.
    return LaunchPlan(argv=tuple(str(a) for a in argv), env=environment,
                      chdir=chdir or ctx.workspace,
                      ro=(ctx.install_dir, *(() if writes else (ctx.workspace,)), *ro),
                      rw=(*((ctx.workspace,) if writes else ()), ctx.outputs_dir, ctx.scratch))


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
