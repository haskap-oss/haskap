# adapters/mutmut_adapter/shim/haskap_mutmut.py
# Purpose: Runs mutmut's own commands, in one process inside the entry's jail, in the copy of
#   the project its adapter made, its results of the last run on this working copy given back
#   first (its mutants/ folder, kept in its home), so it re-tests only what changed: `mutmut
#   run` (the mutants the task chose, or all; two test workers unless the task says; its
#   progress goes to the run's log), then `mutmut export-cicd-stats`, `mutmut badge`, `mutmut
#   results --all true`, and `mutmut show` and `mutmut tests-for-mutant` for each mutant the
#   tests did not catch; and writes what they said: mutation.json (its counts, the score its
#   own badge command computes, each mutant's status), mutation-badge.json (its badge) and
#   mutation-report.md (the score, each surviving mutant's diff and the tests that cover it).
#   Its results are kept again afterwards. With "apply_to" (the apply entry point): `mutmut
#   apply <mutant>` in the copy, then each source file it changed copied into the working copy.
#   With "browse" (the browse entry point): the pinned ttyd serving `mutmut browse` (its own
#   command, in the copy) as a terminal on the jail's loopback until the run is stopped; then
#   its results (its retests') kept again and each source file a mutant it applied changed
#   copied into the working copy.
# Used by: adapters/mutmut_adapter/runner.py (argv: python -m haskap_mutmut).
#
#   python -m haskap_mutmut PROJECT OUT_DIR

from __future__ import annotations

import contextlib
import filecmp
import io
import json
import os
import shutil
import sys
from pathlib import Path

# The most surviving mutants whose diffs the report shows.
MAX_SHOWN = 50


def _cli(*args: str) -> tuple[int, str]:
    from mutmut.__main__ import cli

    buf = io.StringIO()
    code = 0
    with contextlib.redirect_stdout(buf):
        try:
            cli.main(list(args), prog_name="mutmut", standalone_mode=False)
        except SystemExit as exc:
            code = exc.code if isinstance(exc.code, int) else 1
    return code, buf.getvalue()


# Effect: Its results kept for this working copy (``cache``/mutants) put into the copy's
#   mutants/ folder, with their times, as its own run left them.
def _restore(project: Path, cache: Path) -> None:
    kept = cache / "mutants"
    if kept.is_dir() and not (project / "mutants").exists():
        shutil.copytree(kept, project / "mutants", symlinks=True)


# Effect: Its results (the copy's mutants/) kept for the next run, in place of the last.
def _keep(project: Path, cache: Path) -> None:
    if not (project / "mutants").is_dir():
        return
    fresh = cache / "mutants.new"
    shutil.rmtree(fresh, ignore_errors=True)
    shutil.copytree(project / "mutants", fresh, symlinks=True)
    shutil.rmtree(cache / "mutants", ignore_errors=True)
    fresh.rename(cache / "mutants")


# Returns: The copy's source files (outside its mutants/), by path, with their bytes.
def _sources(project: Path) -> dict[Path, bytes]:
    return {p.relative_to(project): p.read_bytes() for p in project.rglob("*.py")
            if "mutants" not in p.relative_to(project).parts and p.is_file()}


# Returns: The source files that changed in the copy since ``before``, each copied into
#   ``workspace`` (where it is a plain file there).
def _copy_back(project: Path, workspace: Path, before: dict[Path, bytes]) -> list[Path]:
    changed = [rel for rel, data in before.items()
               if (project / rel).is_file() and (project / rel).read_bytes() != data]
    for rel in changed:
        dest = workspace / rel
        if dest.is_file() and not dest.is_symlink() and not filecmp.cmp(
                dest, project / rel, shallow=False):
            shutil.copyfile(project / rel, dest)
    return changed


# Returns: 0 when ``mutant`` was applied in the copy and each source file it changed copied
#   into ``workspace``; mutmut's status otherwise.
def _apply(project: Path, workspace: Path, mutant: str) -> int:
    before = _sources(project)
    code, said = _cli("apply", mutant)
    print(said.strip())
    if code != 0:
        return code
    changed = _copy_back(project, workspace, before)
    print(f"applied {mutant}: " + (", ".join(str(r) for r in changed) or "nothing changed"))
    return 0 if changed else 1


# Returns: When each of its results' files (mutants/*.meta: each mutant's status) last changed.
def _results_times(project: Path) -> dict[str, int]:
    root = project / "mutants"
    return {str(p): p.stat().st_mtime_ns for p in root.rglob("*.meta")} if root.is_dir() else {}


# Returns: 0 once ttyd (serving `mutmut browse` in the copy as a terminal) has ended, the run
#   stopped (SIGTERM, SIGHUP or SIGINT, passed on to it). While it runs, each source file a
#   mutant it applied changed is copied into ``workspace`` and its results (its retests') are
#   kept again (``cache``) as soon as they change, so neither waits for an end the jail's stop
#   may not give it time for.
def _browse(project: Path, workspace: Path, cache: Path | None, browse: dict,
            show_killed: bool) -> int:
    import signal
    import subprocess
    import threading

    seen = _sources(project)
    times = _results_times(project)
    lock = threading.Lock()

    def sync() -> None:
        nonlocal times
        with lock:
            for rel in _copy_back(project, workspace, seen):
                seen[rel] = (project / rel).read_bytes()
                print(f"mutmut browse applied a mutant to {rel}", flush=True)
            now = _results_times(project)
            if cache is not None and now != times:
                _keep(project, cache)
                times = now

    argv = [browse["ttyd"], "--interface", "127.0.0.1", "--port", str(browse["port"]),
            # Its keys reach mutmut; one browser tab at a time.
            "--writable", "--max-clients", "1",
            "--client-option", "titleFixed=mutmut browse",
            "--client-option", "disableLeaveAlert=true",
            # Its own command, as `mutmut browse` runs (python -m mutmut: its retests run it
            # again by the same arguments).
            sys.executable, "-m", "mutmut", "browse", *(["--show-killed"] if show_killed else [])]
    ttyd = subprocess.Popen(argv, cwd=project, stdin=subprocess.DEVNULL)

    def stop(_sig, _frame):
        if ttyd.poll() is None:
            ttyd.terminate()

    for sig in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
        signal.signal(sig, stop)
    done = threading.Event()

    def watch() -> None:
        while not done.wait(0.5):
            try:
                sync()
            except OSError:
                pass

    threading.Thread(target=watch, daemon=True).start()
    try:
        ttyd.wait()
    finally:
        done.set()
        sync()
    return 0


def main(argv: list[str]) -> int:
    project, out = Path(argv[0]), Path(argv[1])
    settings = json.loads(os.environ.get("HASKAP_MUTMUT") or "{}")
    cache = Path(settings["cache"]) if settings.get("cache") else None
    os.chdir(project)
    if cache is not None:
        _restore(project, cache)
    if settings.get("browse"):
        return _browse(project, Path(settings["apply_to"]), cache, settings["browse"],
                       bool(settings.get("show_killed")))
    if settings.get("apply_to"):
        return _apply(project, Path(settings["apply_to"]), settings["mutant"])
    workers = str(settings.get("workers") or 2)
    # Its progress is printed as it runs (to the run's log), not captured here.
    code, _ran = _cli("run", "--max-children", workers, *(settings.get("mutants") or ()))
    if cache is not None:
        _keep(project, cache)
    if code != 0:
        return code
    _cli("export-cicd-stats")
    _cli("badge", "--output", str(out / "mutation-badge.json"))
    stats = json.loads((project / "mutants" / "mutmut-cicd-stats.json").read_text())
    _code, listed = _cli("results", "--all", "true")
    mutants = {}
    for line in listed.splitlines():
        name, sep, status = line.strip().rpartition(": ")
        if sep and name:
            mutants[name] = status
    tested = int(stats.get("total", 0)) - int(stats.get("skipped", 0))
    score = None if tested <= 0 else round(
        (int(stats.get("killed", 0)) + int(stats.get("timeout", 0))) / tested * 100, 1)
    (out / "mutation.json").write_text(json.dumps(
        {"score_percent": score, "stats": stats, "mutants": mutants}, indent=1),
        encoding="utf-8")
    survived = [n for n, s in sorted(mutants.items()) if s in ("survived", "no tests")]
    lines = ["# Mutation testing (mutmut)", "",
             f"**Score: {score}%** of {tested} mutants caught by the tests"
             if score is not None else "**No mutant was tested.**", "",
             (f"Killed {stats.get('killed', 0)}, survived {stats.get('survived', 0)}, "
              f"no tests {stats.get('no_tests', 0)}, timeout {stats.get('timeout', 0)}, "
              f"suspicious {stats.get('suspicious', 0)}, skipped {stats.get('skipped', 0)}."),
             ""]
    if survived:
        lines += ["## Mutants the tests did not catch", "",
                  ("Each is a small change to the code that every test still passed with: a "
                   "test that fails on it is a test worth writing."), ""]
        for name in survived[:MAX_SHOWN]:
            _c, shown = _cli("show", name)
            _c, tests = _cli("tests-for-mutant", name)
            covering = [t.strip() for t in tests.splitlines() if t.strip()
                        and not t.startswith("Failed to load")]
            lines += [f"### {name} ({mutants[name]})", "", "```diff", shown.strip(), "```", "",
                      ("The tests that run this code: " + ", ".join(f"`{t}`" for t in covering)
                       if covering else "No test runs this code."), ""]
        if len(survived) > MAX_SHOWN:
            lines.append(f"And {len(survived) - MAX_SHOWN} more, in mutation.json.")
    (out / "mutation-report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
