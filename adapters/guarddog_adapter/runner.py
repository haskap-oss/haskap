# adapters/guarddog_adapter/runner.py
# Purpose: How Haskap starts GuardDog (unmodified, from its pinned source with its locked
#   dependencies) and reads how it ended. It runs offline only: GuardDog's own local scan (its
#   source-code rules) over each package present in the working copy (read-only), through its
#   own Python API in one process (shim/haskap_guarddog_scan.py), with its own kernel-level
#   sandbox on. The packages are found here:
#   * each npm package folder in a node_modules folder (one with a package.json);
#   * each Python package an installed environment's site-packages holds (the folders its
#     .dist-info RECORD lists);
#   * each package archive (.whl, .tar.gz, .zip and .tgz, .gem, .crate).
#   And GuardDog's `verify` of each dependency file it reads (requirements.txt and
#   requirements-dev.txt, package.json, go.mod, Cargo.lock, Gemfile.lock, GitHub workflow
#   files): each dependency downloaded from its registry and checked with all its rules,
#   through the jail's one way out to the hosts its manifest names. Other lockfiles (which
#   its verify does not read) are listed in its report as not checked.
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import csv
import json
import shutil
from pathlib import Path

from adapters._shared import outputs as collect_outputs
from adapters._shared import scanner
from harness.entries.contract import LaunchPlan, Outcome

SHIM = Path(__file__).resolve().parent / "shim"
REPORT = "guarddog.json"
ARCHIVES = {".whl": "pypi", ".tar.gz": "pypi", ".zip": "pypi", ".tgz": "npm",
            ".gem": "rubygems", ".crate": "crates"}
# The dependency files GuardDog's verify reads, by ecosystem (its project scanners'
# find_requirements), and the lockfiles it does not read.
VERIFIED = {"requirements.txt": "pypi", "requirements-dev.txt": "pypi",
            "package.json": "npm", "go.mod": "go", "Cargo.lock": "crates",
            "Gemfile.lock": "rubygems"}
LOCKFILES = ("requirements.lock", "poetry.lock", "uv.lock", "Pipfile.lock", "pdm.lock",
             "package-lock.json", "yarn.lock", "pnpm-lock.yaml", "go.sum")
SKIPPED = {".git", "__pycache__"}
# The most packages one scan takes.
MAX_TARGETS = 2000


def _archive_kind(p: Path) -> str:
    name = p.name.lower()
    return next((eco for suffix, eco in ARCHIVES.items() if name.endswith(suffix)), "")


# Returns: (the packages in ``ws`` to scan: [{"ecosystem", "path", "uri"}], the lockfiles in
#   it its verify does not read: [path relative to ws]).
# Errors: ValueError past MAX_TARGETS.
def targets(ws: Path) -> tuple[list[dict], list[str]]:
    found, locks, seen = [], [], set()

    def add(eco: str, p: Path) -> None:
        if p in seen or p.is_symlink():
            return
        seen.add(p)
        found.append({"ecosystem": eco, "path": str(p), "uri": p.relative_to(ws).as_posix()})

    for p in sorted(ws.rglob("*")):
        rel = p.relative_to(ws)
        if SKIPPED.intersection(rel.parts) or p.is_symlink():
            continue
        if p.is_file():
            if p.name in LOCKFILES and "node_modules" not in rel.parts:
                locks.append(rel.as_posix())
            elif _archive_kind(p) and "site-packages" not in rel.parts:
                add(_archive_kind(p), p)
        elif p.is_dir() and (p / "package.json").is_file() and (
                p.parent.name == "node_modules" or (p.parent.parent.name == "node_modules"
                                                    and p.parent.name.startswith("@"))):
            add("npm", p)
        elif p.is_dir() and p.name.endswith(".dist-info") and p.parent.name == "site-packages":
            record = p / "RECORD"
            rows = csv.reader(record.read_text(errors="replace").splitlines()) \
                if record.is_file() else ()
            tops = sorted({r[0].split("/", 1)[0] for r in rows if r and "/" in r[0]})
            for top in tops:
                d = p.parent / top
                if d.is_dir() and not top.endswith((".dist-info", ".data")) \
                        and top not in ("..", "__pycache__", "bin"):
                    add("pypi", d)
        if len(found) > MAX_TARGETS:
            raise ValueError(f"the working copy holds over {MAX_TARGETS} packages")
    return found, locks


# Returns: The dependency files in ``ws`` GuardDog's verify reads: [{"ecosystem", "path",
#   "uri"}] (none inside node_modules or an environment).
def dependency_files(ws: Path) -> list[dict]:
    found = []
    for p in sorted(ws.rglob("*")):
        rel = p.relative_to(ws)
        if (not p.is_file() or p.is_symlink() or SKIPPED.intersection(rel.parts)
                or {"node_modules", "site-packages", ".venv", "venv"}.intersection(rel.parts)):
            continue
        eco = VERIFIED.get(p.name) or VERIFIED.get(p.name.lower())
        if eco is None and rel.parts[:2] == (".github", "workflows") and p.suffix in (
                ".yml", ".yaml"):
            eco = "github-action"
        if eco:
            found.append({"ecosystem": eco, "path": str(p), "uri": rel.as_posix()})
    return found


class _Runner:

    def prepare(self, ctx):
        found, locks = targets(ctx.workspace)
        listed = ctx.scratch / "targets.json"
        listed.write_text(json.dumps(found, indent=1), encoding="utf-8")
        (ctx.scratch / "lockfiles.json").write_text(json.dumps(locks), encoding="utf-8")
        verify = ctx.scratch / "verify.json"
        verify.write_text(json.dumps(dependency_files(ctx.workspace), indent=1),
                          encoding="utf-8")
        tmp = ctx.scratch / "unpacked"
        tmp.mkdir(parents=True, exist_ok=True)
        # Its lists of popular packages (its typosquatting rules) are refreshed into a folder
        # of the run's (its documented GUARDDOG_TOP_PACKAGES_CACHE_LOCATION), seeded with the
        # ones its release ships; its pinned source stays read-only.
        cache = ctx.scratch / "guarddog-cache"
        cache.mkdir(parents=True, exist_ok=True)
        for f in (ctx.entry.source_dir / "guarddog/analyzer/metadata/resources").glob("*"):
            if f.is_file() and not f.is_symlink():
                shutil.copyfile(f, cache / f.name)
        python = ctx.install_dir / "venv" / "bin" / "python"
        argv = [str(python), "-m", "haskap_guarddog_scan", str(listed), str(ctx.outputs_dir),
                str(tmp), str(verify)]
        env = scanner.env(ctx, PYTHONPATH=f"{SHIM}:{ctx.entry.source_dir}",
                          PYTHONDONTWRITEBYTECODE="1",
                          GUARDDOG_TOP_PACKAGES_CACHE_LOCATION=str(cache))
        from harness.entries import install

        root = install.interpreter_root(ctx.install_dir)
        return LaunchPlan(argv=tuple(argv), env=env, chdir=ctx.scratch,
                          ro=(ctx.install_dir, ctx.workspace, ctx.entry.source_dir, SHIM,
                              *((root,) if root else ())),
                          rw=(ctx.outputs_dir, ctx.scratch))

    def interpret(self, ctx, returncode, outputs, problems):
        if returncode != 0:
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail=f"GuardDog exited with status {returncode}.")
        try:
            data = json.loads((ctx.outputs_dir / REPORT).read_text(encoding="utf-8"))
            locks = json.loads((ctx.scratch / "lockfiles.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data, locks = None, []
        if not isinstance(data, dict) or not isinstance(data.get("packages"), list):
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail="GuardDog ran but its report is not usable.")
        # Its report also says which lockfiles were not checked, and why.
        data["lockfiles_not_checked"] = {
            "files": locks, "why": "GuardDog's verify does not read this kind of lockfile"}
        (ctx.outputs_dir / REPORT).write_text(json.dumps(data, indent=1), encoding="utf-8")
        outputs, more = collect_outputs.collect(ctx)
        done = scanner.interpret(ctx, 0, outputs, (*problems, *more), name="GuardDog",
                                 noun="findings")
        n = len(data["packages"])
        files = data.get("dependency_files") or []
        deps = sum(len(f.get("dependencies") or []) for f in files)
        if done.status != "completed":
            return done
        return Outcome(status="completed", outputs=done.outputs,
                       detail=f"GuardDog checked {deps} dependencies of {len(files)} "
                       f"dependency files and {n} packages in the working copy: "
                       + done.detail.removeprefix("GuardDog found ")
                       + (f" {len(locks)} lockfiles it cannot read were not checked."
                          if locks else ""))


RUNNER = _Runner()
