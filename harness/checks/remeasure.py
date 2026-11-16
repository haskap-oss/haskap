# harness/checks/remeasure.py
# Purpose: Re-measuring a result that claims a number (AIDE's best validation score, any
#   "improve this metric" task): the evaluator the person named is run again, unchanged, on
#   a fresh copy of the candidate in the sandbox, and what it measures is compared with what
#   the result claims, within the tolerance the workflow states.
# Used by: harness.host.graph (a check node's measure),
#   tests/host/test_general_checks.py, tests/host/test_result_checks.py.
#
# The evaluator is read from the person's repository at the run's base commit (never from
# the candidate, which may have changed it) and must have the sha256 the workflow names; it
# is written into the fresh copy at its own path, over whatever the candidate holds there.
# The command runs as Haskap's checks run a test suite (harness.runtime.untrusted, the TESTS
# confinement), in its own copy, so nothing it does reaches the run's working copy. Its
# measurement is the last line it prints: a number, or a JSON object with a "metric". The
# claim is a number the workflow gives, or read from the result: a JSON output's value at a
# dotted key, or the first group of a pattern in an output's text or in the step's own
# account of how it ended (its detail). Anything that cannot be read fails the check.

from __future__ import annotations

import hashlib
import json
import math
import re
import shutil
from pathlib import Path

TIMEOUT = 1800
OUTPUT_CHARS = 4000


class MeasureError(RuntimeError):
    pass


# Returns: The evaluator's bytes from the person's repository ``repo`` at commit ``base``
#   (its path ``rel``), checked to have sha256 ``want``.
# Errors: MeasureError when it cannot be read there or its sha256 is another.
def evaluator(repo: Path | None, base: str, rel: str, want: str) -> bytes:
    from harness.runtime import host_git

    if repo is None or not base:
        raise MeasureError("the evaluator is read from the run's Git repository at its base "
                           "commit, and this run has none")
    if not rel or rel.startswith(("/", "-")) or ".." in Path(rel).parts:
        raise MeasureError(f"the evaluator's path {rel!r} is not a path in the repository")
    proc = host_git.run_confined_bytes(repo, "show", f"{base}:{rel}")
    if proc.returncode != 0:
        raise MeasureError(f"the evaluator {rel} is not in the repository at {base[:12]}")
    got = hashlib.sha256(proc.stdout).hexdigest()
    if got != want.lower():
        raise MeasureError(f"the evaluator {rel} has sha256 {got}, not the {want} the "
                           "workflow names: it is not the one you named")
    return proc.stdout


# Returns: The number a measurement's output says: its last non-empty line, a number alone
#   or a JSON object with a numeric "metric".
# Errors: MeasureError when it says none.
def measured(output: str) -> float:
    lines = [ln.strip() for ln in (output or "").splitlines() if ln.strip()]
    if not lines:
        raise MeasureError("the evaluator printed nothing")
    last = lines[-1]
    try:
        doc = json.loads(last)
    except ValueError:
        doc = None
    value = doc.get("metric") if isinstance(doc, dict) else doc
    if isinstance(value, bool) or not isinstance(value, int | float):
        try:
            value = float(last.split()[-1])
        except ValueError:
            raise MeasureError(f"the evaluator's last line is not a number: {last[:200]!r}") \
                from None
    if not math.isfinite(float(value)):
        raise MeasureError(f"the evaluator measured {value}")
    return float(value)


# Returns: The number the result claims, read as ``claim`` says (a number, or {"output",
#   "key", "pattern"}), from ``outputs`` ({name: path}) or ``detail`` (the step's own words).
# Errors: MeasureError when it cannot be read.
def claimed(claim, outputs: dict[str, Path], detail: str) -> float:
    if isinstance(claim, int | float) and not isinstance(claim, bool):
        return float(claim)
    c = claim if isinstance(claim, dict) else {}
    name, key, pattern = str(c.get("output") or ""), str(c.get("key") or ""), \
        str(c.get("pattern") or "")
    if name:
        p = outputs.get(name)
        if p is None or not Path(p).is_file():
            raise MeasureError(f"the result has no output {name!r} to read its claim from")
        text = Path(p).read_text(encoding="utf-8", errors="replace")
    else:
        text = detail or ""
    if key:
        try:
            value = json.loads(text)
        except ValueError:
            raise MeasureError(f"{name or 'its detail'} is not JSON") from None
        for part in key.split("."):
            if isinstance(value, dict) and part in value:
                value = value[part]
            elif isinstance(value, list) and part.isdigit() and int(part) < len(value):
                value = value[int(part)]
            else:
                raise MeasureError(f"{name or 'its detail'} has no {key}")
    elif pattern:
        m = re.search(pattern, text)
        if m is None or not m.groups():
            raise MeasureError(f"the pattern {pattern!r} finds no number in "
                               f"{name or 'how the step ended'}")
        value = m.group(1)
    else:
        raise MeasureError("the claim names neither a key nor a pattern")
    try:
        out = float(value)
    except (TypeError, ValueError):
        raise MeasureError(f"the claimed value {str(value)[:80]!r} is not a number") from None
    if not math.isfinite(out):
        raise MeasureError(f"the claimed value is {out}")
    return out


# Returns: Whether measured is within tolerance of claimed (relative: a share of the
#   claim), and the difference.
def within(measured_v: float, claimed_v: float, tolerance: float,
           relative: bool = False) -> tuple[bool, float]:
    diff = abs(measured_v - claimed_v)
    allowed = tolerance * abs(claimed_v) if relative else tolerance
    return diff <= allowed + 1e-12, diff


# Re-measures: copies ``candidate`` (a folder, leaving out .git) to ``dest``/tree, writes
# the evaluator's bytes at ``rel`` in it, runs ``command`` there in the sandbox
# (harness.runtime.untrusted, the TESTS confinement) and reads its measurement. With
# ``python`` (an entry's pinned Python, harness.entries.evaluators), the command's leading
# ``python`` is that one.
# Returns: {"measured", "exit_code", "output" (its last OUTPUT_CHARS characters), "tree"}.
# Errors: MeasureError when it does not run, fails, or measures nothing.
def run(candidate: Path, dest: Path, rel: str, script: bytes, command: str,
        timeout: int = TIMEOUT, python: Path | None = None) -> dict:
    import shlex
    import subprocess

    from harness.runtime import run_python, untrusted

    tree = Path(dest) / "tree"
    if tree.exists():
        shutil.rmtree(tree)
    shutil.copytree(candidate, tree, symlinks=True, ignore=shutil.ignore_patterns(".git"))
    target = tree / rel
    if target.is_symlink() or target.is_dir():
        raise MeasureError(f"the candidate holds {rel} as a link or a folder")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(script)
    if python is not None:
        head, _, rest = command.strip().partition(" ")
        if head not in ("python", "python3"):
            raise MeasureError("a measure on an entry's Python runs a command that starts "
                               "with python")
        command = f"{shlex.quote(str(python))} {rest}"
    else:
        command = run_python.for_test_command(command)
    try:
        proc = untrusted.run(command, kind=untrusted.TESTS,
                             cwd=tree, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise MeasureError(f"the evaluator did not finish within {timeout}s") from None
    except Exception as exc:  # noqa: BLE001 - not started (refused confinement): no measure
        raise MeasureError(f"the evaluator could not be started: {exc}") from None
    said = (proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")
    if proc.returncode != 0:
        raise MeasureError(f"the evaluator exited with status {proc.returncode}: "
                           + said.strip()[-600:])
    return {"measured": measured(proc.stdout or ""), "exit_code": proc.returncode,
            "output": said[-OUTPUT_CHARS:], "tree": str(tree)}
