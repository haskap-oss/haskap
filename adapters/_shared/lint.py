# adapters/_shared/lint.py
# Purpose: What the adapters of the plain linters share (ruff, shellcheck, typos), on top of
#   adapters/_shared/scanner.py: a program whose findings go to its standard output made to
#   write them to a file of the run's scratch, a SARIF 2.1.0 log built from a linter's own
#   JSON, paths in a log made relative to the working copy, and how a lint run ends (the exit
#   codes that mean "it ran", its findings written as SARIF, checked and counted).
# Used by: adapters/ruff_adapter, adapters/shellcheck_adapter and adapters/typos_adapter
#   (runner.py).

from __future__ import annotations

import json
from collections.abc import Callable, Iterable
from pathlib import Path

from adapters._shared import outputs as collect_outputs
from adapters._shared import scanner
from harness.entries.contract import Outcome, RunContext

# Folders that are not the project's own work, left out when an adapter looks for files.
SKIPPED = frozenset({".git", "node_modules", ".venv", "venv", "site-packages", ".tox",
                     "__pycache__"})


# Returns: ``argv`` run so that its standard output is written to ``dest`` (the program is
#   started by exec, so its exit status is the program's own).
def to_file(dest: Path, argv: Iterable[object]) -> list[str]:
    return ["/bin/sh", "-c", 'out=$1; shift; exec "$@" > "$out"', "sh", str(dest),
            *(str(a) for a in argv)]


# Returns: A SARIF 2.1.0 log of one run of a tool (``driver``: its name, rules and so on)
#   with ``results``.
def sarif_log(driver: dict, results: list[dict]) -> dict:
    return {"version": scanner.SARIF_VERSION,
            "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
            "runs": [{"tool": {"driver": driver}, "results": results}]}


# Returns: ``uri`` as a path relative to ``workspace`` (a file:// address, an absolute path or
#   a ./ path made so); other addresses unchanged.
def relative(uri: str, workspace: Path) -> str:
    from urllib.parse import unquote

    root = str(Path(workspace).resolve()).rstrip("/") + "/"
    # A file:// URI is percent-encoded (a space is %20); a bare path is taken as it is.
    if uri.startswith("file://"):
        uri = unquote(uri.removeprefix("file://"))
    uri = uri.removeprefix(root)
    return uri.removeprefix("./")


# Makes every artifact location in SARIF file ``path`` relative to ``workspace`` (in place).
# Errors: ValueError when the file is not JSON.
def make_relative(path: Path, workspace: Path) -> None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"{path.name} cannot be read as JSON ({exc})") from exc

    def walk(node: object) -> None:
        if isinstance(node, dict):
            loc = node.get("artifactLocation")
            if isinstance(loc, dict) and isinstance(loc.get("uri"), str):
                loc["uri"] = relative(loc["uri"], workspace)
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(data)
    path.write_text(json.dumps(data, indent=1), encoding="utf-8")


# Returns: How a lint run ended. When it exited with one of ``ran`` (findings or not),
#   ``write`` (given ``ctx``) first makes its findings SARIF in the outputs folder, from the
#   linter's own report; then as scanner.interpret: completed when every output is valid and
#   the findings are a SARIF log (counted as ``noun``), failed otherwise.
def finish(ctx: RunContext, returncode: int, outputs: tuple, problems: tuple[str, ...], *,
           name: str, noun: str, ran: frozenset[int], failed_why: dict[int, str],
           write: Callable[[RunContext], None]) -> Outcome:
    if returncode in ran:
        try:
            write(ctx)
        except (OSError, ValueError) as exc:
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail=f"{name} ran but its report is not usable: {exc}")
        outputs, problems = collect_outputs.collect(ctx)
    return scanner.interpret(ctx, returncode, outputs, problems, name=name, noun=noun,
                             ran=ran, failed_why=failed_why)
