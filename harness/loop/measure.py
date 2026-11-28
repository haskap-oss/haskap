# harness/loop/measure.py
# Purpose: Runs a protected measurement command on a fresh copy of an artifact and records it.
# Used by: harness.loop.engine.
#
# What measures a candidate is not the candidate's to change. The evaluator's
# command files, correctness tests, benchmark data, rubric, preregistration,
# frozen protocol and claims under reproduction are protected inputs: frozen at
# the start of the loop into loop/protected/<sha256> with a manifest, and every
# measurement overlays them from those copies, verified by sha256, onto a fresh
# copy of the artifact. (The engine disqualifies a candidate whose diff touches
# one before it is measured, using touches_protected.) A measurement (run):
# 1. exports the artifact (a commit byte for byte, or a tree without .git) into a
#    fresh temporary directory;
# 2. overlays the protected files from the frozen copies, checking each sha256
#    before and after the copy;
# 3. runs the command through harness.runtime.untrusted (confined, writable only
#    in the copy, the output directory and a scratch directory; network limited
#    to the package registries through Haskap's proxy, as untrusted.NETWORK gives
#    the tests kind) with HASKAP_SEED
#    and HASKAP_OUT set and a timeout (default loopspec.MEASURE_TIMEOUT_DEFAULT,
#    at most ENVELOPE["timeout_s"]);
# 4. checks the frozen store is unchanged, and keeps stdout, stderr and
#    HASKAP_OUT/* in loop/measurements/<id>/;
# 5. reads metrics.json (a flat {name: number}) and writes env.json and argv.json.
# A failed command is a recorded measurement with its exit code, never a missing
# one: a negative result is data.

from __future__ import annotations

import hashlib
import json
import platform
import shutil
import subprocess
import sys
import time
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from harness.loop import spec as loopspec
from harness.runtime.plain_copy import copy_plain

PROTECTED_DIR = Path("loop") / "protected"
MEASUREMENTS_DIR = Path("loop") / "measurements"


# Raised when Haskap could not make the measurement (a harness defect, not a result).
class MeasureError(RuntimeError):
    pass


# Returns the sha256 hex digest of a file's bytes.
def _sha(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


# The protected loop inputs: repository path -> sha256 of the frozen copy.
@dataclass
class Manifest:
    files: dict[str, str] = field(default_factory=dict)

    # Returns the manifest's identity: the sha256 of its files map as sorted JSON.
    @property
    def sha256(self) -> str:
        return hashlib.sha256(json.dumps(self.files, sort_keys=True).encode()).hexdigest()

    # Returns the protected repository paths, sorted.
    @property
    def paths(self) -> list[str]:
        return sorted(self.files)

    # Returns the manifest as recorded in the run state ({files, manifest_sha256}).
    def record(self) -> dict[str, Any]:
        return {"files": dict(self.files), "manifest_sha256": self.sha256}

    # Returns the manifest a recorded record() describes (empty for None).
    @classmethod
    def from_record(cls, rec: Mapping | None) -> Manifest:
        return cls(dict((rec or {}).get("files") or {}))


# Copies each protected path (a file, or every file under a folder) from tree into
# loop/protected/<sha256> and adds it to the manifest. A path already in the manifest keeps
# its first copy.
# Returns: a new Manifest (manifest itself is not changed).
# Errors: MeasureError for a path that is not in the tree (a protected input Haskap cannot
#   read protects nothing) or a symlink.
# Side effects: writes the frozen copies.
def freeze(run_dir: Path, tree: Path, paths: Iterable[str], manifest: Manifest | None = None
           ) -> Manifest:
    m = Manifest(dict(manifest.files) if manifest else {})
    store = Path(run_dir) / PROTECTED_DIR
    store.mkdir(parents=True, exist_ok=True)
    for raw in paths:
        rel = raw.strip().strip("/")
        if not rel:
            continue
        src = Path(tree) / rel
        files = [src] if src.is_file() else sorted(p for p in src.rglob("*") if p.is_file()) \
            if src.is_dir() else []
        if not files:
            raise MeasureError(f"protected input {rel!r} is not in the repository")
        for f in files:
            if f.is_symlink():
                raise MeasureError(f"protected input {f.relative_to(tree)} is a symlink")
            key = str(f.relative_to(tree))
            if key in m.files:
                continue
            sha = _sha(f)
            dest = store / sha
            if not dest.exists():
                shutil.copyfile(f, dest)
            m.files[key] = sha
    return m


# Returns the changed paths that are protected inputs, sorted.
def touches_protected(changed: Iterable[str], manifest: Manifest) -> list[str]:
    protected = set(manifest.files)
    return sorted(f for f in changed if f.strip("/") in protected)


# Writes the protected files into dest from the frozen copies.
# Errors: MeasureError when a frozen copy is missing or changed, the target in the artifact
#   is a symlink or a directory, or the written file does not match its sha256.
def overlay(run_dir: Path, dest: Path, manifest: Manifest) -> None:
    store = Path(run_dir) / PROTECTED_DIR
    for rel, sha in manifest.files.items():
        src = store / sha
        if not src.is_file() or _sha(src) != sha:
            raise MeasureError(f"the frozen copy of {rel} is missing or changed")
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.is_symlink() or target.is_dir():
            raise MeasureError(f"{rel} in the artifact is not a plain file")
        shutil.copyfile(src, target)
        if _sha(target) != sha:
            raise MeasureError(f"{rel} did not match its frozen sha256 after the overlay")


# Returns what the measurement ran on: Python, platform, CPU model, the run environment's
# package-set digest (run_python.identity; "" when it cannot be read), the commit and the
# interpreter.
def environment(commit: str = "") -> dict[str, Any]:
    cpu = ""
    try:
        for line in Path("/proc/cpuinfo").read_text().splitlines():
            if line.startswith("model name"):
                cpu = line.split(":", 1)[1].strip()
                break
    except OSError:
        pass
    lock = ""
    try:
        from harness.runtime import run_python

        # The run's Python environment's package-set digest (run_python.identity).
        lock = str(run_python.identity().get("packages") or "")
    except Exception:  # noqa: BLE001 - identity is best known, never a reason to fail
        lock = ""
    return {"python": platform.python_version(), "platform": platform.platform(), "cpu": cpu,
            "run_env_lock_sha256": lock, "commit": commit, "executable": sys.executable}


# Returns the environment's identity: sha256 over Python, platform, CPU and package-set
# digest.
def env_sha256(env: Mapping) -> str:
    keep = {k: env.get(k) for k in ("python", "platform", "cpu", "run_env_lock_sha256")}
    return hashlib.sha256(json.dumps(keep, sort_keys=True).encode()).hexdigest()


# Reads a flat {name: number} metrics file; booleans and non-numbers are dropped.
# Returns: the metrics, or {} for a missing, unreadable or non-object file.
def parse_metrics(path: Path) -> dict[str, float]:
    try:
        raw = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    return {str(k): float(v) for k, v in raw.items()
            if isinstance(v, int | float) and not isinstance(v, bool)}


# One measurement's record (record() is what the run state keeps).
@dataclass
class Result:
    measurement_id: str
    purpose: str
    commit: str
    candidate_id: str
    command_id: str
    protected_sha256: str
    seed: int | None
    env_sha256: str
    metrics: dict[str, float]
    exit_code: int
    seconds: float
    raw_ref: str
    exploratory: bool = False
    rerun_of: str = ""
    stderr_tail: str = ""

    # Returns the measurement as a dict for the run state.
    def record(self) -> dict[str, Any]:
        return {k: getattr(self, k) for k in (
            "measurement_id", "purpose", "commit", "candidate_id", "command_id",
            "protected_sha256", "seed", "env_sha256", "metrics", "exit_code", "seconds",
            "raw_ref", "exploratory", "rerun_of", "stderr_tail")}


# Puts the artifact's files in dest: the commit exported from repo, or a copy of tree
# without .git, __pycache__ and .pyc files.
# Errors: MeasureError when there is neither a commit (with repo) nor a tree; through
#   git_ops.export_tree.
def export(run_dir: Path, *, repo: Path | None, commit: str, tree: Path | None, dest: Path) -> None:
    if commit and repo is not None:
        from harness.runtime import git_ops

        git_dir = Path(repo) / ".git" if (Path(repo) / ".git").exists() else Path(repo)
        git_ops.export_tree(git_dir, commit, dest)
        return
    if tree is None:
        raise MeasureError("nothing to measure: no commit and no tree")
    shutil.copytree(tree, dest, symlinks=True,
                    ignore=shutil.ignore_patterns(".git", "__pycache__", "*.pyc"))


# Replaces ${NAME} and $NAME in one argument with the given values, longest names first.
def _expand(arg: str, values: dict[str, str]) -> str:
    for k in sorted(values, key=len, reverse=True):
        arg = arg.replace("${" + k + "}", values[k]).replace("$" + k, values[k])
    return arg


# Makes one measurement as the module comment describes, kept under
# loop/measurements/<measurement_id>/ (replaced if it exists).
# Inputs: timeout is clamped between 1 s and ENVELOPE["timeout_s"]; extra_env adds
#   variables; the purpose is never passed to the command, so a candidate cannot tell a
#   scoring run from its verification.
# Returns: the Result; a timed-out command is recorded with exit code 124.
# Errors: MeasureError only for what is Haskap's to get right (an unknown purpose, the
#   export, the overlay, a frozen copy changed during the run); ConfinementRefused and
#   ProtectionUnavailable through harness.runtime.untrusted.
# Side effects: runs an untrusted subprocess; writes the measurement directory.
def run(run_dir: Path, *, measurement_id: str, purpose: str, argv: Sequence[str],
        manifest: Manifest, repo: Path | None = None, commit: str = "",
        tree: Path | None = None, candidate_id: str = "", command_id: str = "",
        seed: int | None = None, timeout: int = loopspec.MEASURE_TIMEOUT_DEFAULT,
        exploratory: bool = False, rerun_of: str = "",
        extra_env: Mapping[str, str] | None = None) -> Result:
    if purpose not in loopspec.MEASURE_PURPOSES:
        raise MeasureError(f"unknown measurement purpose {purpose!r}")
    timeout = max(1, min(int(timeout), int(loopspec.ENVELOPE["timeout_s"])))
    keep = Path(run_dir) / MEASUREMENTS_DIR / measurement_id
    if keep.exists():
        shutil.rmtree(keep)
    keep.mkdir(parents=True)
    from harness.runtime import protected_fs, untrusted

    with protected_fs.temporary_tree("haskap-measure-") as tmp:
        copy, out = tmp / "artifact", tmp / "out"
        out.mkdir()
        export(run_dir, repo=repo, commit=commit, tree=tree, dest=copy)
        overlay(run_dir, copy, manifest)
        # Never the purpose: a candidate must not be able to tell a scoring
        # run from its verification.
        env = [f"HASKAP_SEED={'' if seed is None else seed}", f"HASKAP_OUT={out}",
               *(f"{k}={v}" for k, v in (extra_env or {}).items())]
        # $HASKAP_OUT, $HASKAP_SEED (and the extra variables) in an argument
        # are what they name: no shell expands them for a plain argv.
        values = dict(e.split("=", 1) for e in env)
        argv = [_expand(a, values) for a in argv]
        full = ["/usr/bin/env", *env, *argv]
        (keep / "argv.json").write_text(json.dumps({"argv": list(argv), "env": env,
                                                    "timeout_s": timeout}, indent=1))
        started = time.monotonic()
        try:
            proc = untrusted.run(full, kind=untrusted.TESTS, cwd=copy, writable=[out],
                                 timeout=timeout)
            code, stdout, stderr = proc.returncode, proc.stdout, proc.stderr
        except subprocess.TimeoutExpired as exc:
            code = 124
            stdout = (exc.stdout or b"").decode("utf-8", "replace") if isinstance(
                exc.stdout, bytes) else (exc.stdout or "")
            stderr = f"timed out after {timeout}s"
        seconds = round(time.monotonic() - started, 4)
        # Checked again after the run: the command could not change the copies
        # it was given (they are in its writable copy, so it could change those
        # files there, which is why the next measurement starts from the frozen
        # copies again); the frozen store itself must be unchanged.
        for rel, sha in manifest.files.items():
            if _sha(Path(run_dir) / PROTECTED_DIR / sha) != sha:
                raise MeasureError(f"the frozen copy of {rel} changed during a measurement")
        (keep / "stdout.txt").write_text(stdout or "")
        (keep / "stderr.txt").write_text(stderr or "")
        outdir = keep / "out"
        copy_plain(out, outdir, dirs_exist_ok=True)
    metrics = parse_metrics(keep / "out" / "metrics.json")
    env_rec = environment(commit)
    (keep / "env.json").write_text(json.dumps(env_rec, indent=1, sort_keys=True))
    (keep / "metrics.json").write_text(json.dumps(metrics, indent=1, sort_keys=True))
    return Result(measurement_id=measurement_id, purpose=purpose, commit=commit,
                  candidate_id=candidate_id, command_id=command_id or " ".join(argv)[:120],
                  protected_sha256=manifest.sha256, seed=seed, env_sha256=env_sha256(env_rec),
                  metrics=metrics, exit_code=int(code), seconds=seconds,
                  raw_ref=str(MEASUREMENTS_DIR / measurement_id) + "/",
                  exploratory=exploratory, rerun_of=rerun_of,
                  stderr_tail="\n".join((stderr or "").strip().splitlines()[-8:]))


# ------------------------------------------------------------ noise

# Returns max minus min of values; 0.0 for none.
def spread(values: Sequence[float]) -> float:
    return (max(values) - min(values)) if values else 0.0


# Returns the median of values; NaN for none.
def median(values: Sequence[float]) -> float:
    s = sorted(values)
    if not s:
        return float("nan")
    n = len(s)
    return s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2


# Returns the margin an improvement must exceed: max(min_delta, 2 x the baseline's spread).
def margin(baseline: Sequence[float], min_delta: float = 0.0) -> float:
    return max(float(min_delta or 0.0), 2 * spread(baseline))


# Tells whether a is better than b by more than by in direction ("min" or "max").
def better(a: float, b: float, direction: str, by: float = 0.0) -> bool:
    return (b - a > by) if direction == "min" else (a - b > by)
