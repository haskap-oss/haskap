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
#   On Windows, which has no fork() and which mutmut 3.8.1 refuses at import (its issue 397),
#   mutmut is run unmodified with three things in its place (windows_mutmut): its mutants are
#   made in this process one file after another (its multiprocessing Pool's fork has no Windows
#   form), the resource module it imports for its CPU limit is a stand-in that sets none, and
#   each mutant is tested by its own pytest runner in a fresh Python started for it (spawn,
#   SpawnRunner, as `python -m haskap_mutmut --worker SPEC`), its test time limited by the wall
#   clock its own fork runner gives each mutant (killed past it, a timeout), counted from when
#   its tests start (a fork starts at once; a fresh Python first imports pytest), as many at
#   once as its workers. Its clean run, its stats and its forced fail run in this process, as its fork
#   runner runs them.
# Used by: adapters/mutmut_adapter/runner.py (argv: python -m haskap_mutmut).
#
#   python -m haskap_mutmut PROJECT OUT_DIR
#   python -m haskap_mutmut --worker SPEC        (Windows: one mutant's tests, SPEC its JSON)
#   python haskap_mutmut.py --cli COMMAND ...    (Windows: mutmut's own COMMAND, for its browse)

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
# mutmut's exit code for a mutant whose tests ran out of time (its stats' "timeout").
TIMEOUT_EXIT = 36
# The longest a spawned mutant's Python may take to start its tests (Windows: SpawnRunner).
SPAWN_START_S = 120


# Stands in for multiprocessing.Pool in mutmut's mutant generation on Windows: each file in turn,
# in this process.
class _SerialPool:

    def __init__(self, processes=None) -> None:
        self.processes = processes

    def __enter__(self):
        return self

    def __exit__(self, *_exc) -> bool:
        return False

    def imap_unordered(self, fn, items):
        return map(fn, items)


# Makes mutmut 3.8.1 importable and runnable on Windows (see the top of this file); nothing
# elsewhere. Returns: its __main__ module.
def windows_mutmut():
    import multiprocessing
    import platform
    import types

    if "resource" not in sys.modules:
        stand_in = types.ModuleType("resource")
        stand_in.RLIMIT_CPU = 0
        stand_in.setrlimit = lambda *_args: None
        sys.modules["resource"] = stand_in
    if multiprocessing.get_start_method(allow_none=True) is None:
        # (Its own module would otherwise ask for fork, which Windows has not.)
        multiprocessing.set_start_method("spawn")
    if "mutmut.__main__" not in sys.modules:
        real = platform.system
        # Its import-time refusal of Windows alone.
        platform.system = lambda: "Windows-in-Haskap"
        try:
            import mutmut.__main__  # noqa: F401 - imported for its module
        finally:
            platform.system = real
    main_module = sys.modules["mutmut.__main__"]
    main_module.Pool = _SerialPool
    main_module.get_mutant_runner = _spawn_runner
    return main_module


# Returns: mutmut's runner on Windows: SpawnRunner over its pytest runner, ready for its clean
#   run (as its own get_mutant_runner makes its fork runner).
def _spawn_runner(max_workers: int = 1):
    from mutmut.configuration import config
    from mutmut.runners.harness import PytestRunner
    from mutmut.workers import isolation

    if max_workers < 1:
        raise ValueError("max_workers must be at least 1")

    class SpawnRunner(isolation.ForkRunner):
        # Each mutant's tests in a fresh Python of its own (Windows has no fork).

        def __init__(self, workers: int, test_runner, debug: bool = False) -> None:
            super().__init__(workers, test_runner, debug)
            self._procs: dict = {}

        def startup(self) -> None:
            pass

        def submit(self, mutant_name, tests, cpu_time_limit, estimated_time) -> None:
            import subprocess
            import tempfile
            import time
            from datetime import datetime

            from mutmut.state import state

            if not tests:
                self._no_tests_results.append(isolation.MutantResult(
                    mutant_name=mutant_name, exit_code=33, duration=0.0))
                return
            ordered = sorted(tests, key=lambda t: state().duration_by_test[t])
            fd, spec = tempfile.mkstemp(prefix="mutant-", suffix=".json", dir="mutants")
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump({"mutant": mutant_name, "tests": ordered, "debug": self.debug}, fh)
            cfg = config()
            limit = (estimated_time + cfg.timeout_constant) * cfg.timeout_multiplier
            quiet = None if self.debug else subprocess.DEVNULL
            proc = subprocess.Popen(
                [sys.executable, "-m", "haskap_mutmut", "--worker", spec],
                env={**os.environ, "MUTANT_UNDER_TEST": mutant_name},
                stdin=subprocess.DEVNULL, stdout=quiet, stderr=quiet)
            self._procs[proc.pid] = (proc, spec, limit, time.monotonic())
            self._running[proc.pid] = isolation.RunningWorker(mutant_name, datetime.now(),
                                                              estimated_time)

        def wait_for_result(self, timeout=None):
            import time
            from datetime import datetime

            if self._no_tests_results:
                return self._no_tests_results.pop(0)
            if not self._procs:
                raise ChildProcessError("no mutant is being tested")
            while True:
                for pid, (proc, spec, limit, began) in list(self._procs.items()):
                    code = proc.poll()
                    # Its time counts from when its tests start (the worker says so).
                    started = Path(spec + ".started")
                    deadline = (started.stat().st_mtime - time.time() + time.monotonic()
                                + limit) if started.exists() else began + SPAWN_START_S + limit
                    if code is None and time.monotonic() > deadline:
                        proc.kill()
                        proc.wait()
                        code = TIMEOUT_EXIT
                    if code is None:
                        continue
                    del self._procs[pid]
                    for done in (spec, spec + ".started"):
                        with contextlib.suppress(OSError):
                            os.unlink(done)
                    worker = self._running.pop(pid)
                    return isolation.MutantResult(
                        mutant_name=worker.mutant_name, exit_code=code,
                        duration=(datetime.now() - worker.start_time).total_seconds())
                time.sleep(0.05)

        def stop_all_workers(self) -> None:
            for proc, *_rest in self._procs.values():
                if proc.poll() is None:
                    proc.kill()

        def shutdown(self) -> None:
            while self._procs:
                try:
                    self.wait_for_result()
                except ChildProcessError:
                    break

    runner = PytestRunner()
    runner.prepare_main_test_run()
    return SpawnRunner(max_workers, runner, debug=config().debug)


# Returns: the exit code of mutmut's pytest runner on one mutant's tests (``spec``: its name,
#   its tests in the order to run them), in this fresh process on Windows (SpawnRunner).
def _worker(spec: Path) -> int:
    windows_mutmut()
    import pytest  # noqa: F401 - imported before its time starts
    from mutmut.mutation.trampoline import set_mutant_under_test
    from mutmut.runners.harness import PytestRunner
    from mutmut.utils.file_utils import setup_source_paths

    work = json.loads(spec.read_text(encoding="utf-8"))
    setup_source_paths()
    set_mutant_under_test(work["mutant"])
    spec.with_name(spec.name + ".started").touch()
    if not work.get("debug"):
        sys.stdout = sys.stderr = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115
    return PytestRunner().run_tests(mutant_name=work["mutant"], tests=work["tests"])


# Effect: Each phase of its run said on a line of its own as it starts (its graph: its manifest's
#   signals). mutmut prints a phase's title in place, again and again, so its line would only end
#   with the phase.
def _say_phases() -> None:
    from mutmut import __main__ as own

    start = own.CatchOutput.start
    if getattr(start, "says", False):
        return

    def said(self) -> None:
        if self.spinner_title:
            print(f"Haskap: {self.spinner_title.strip()}", file=sys.__stdout__, flush=True)
        start(self)

    said.says = True
    own.CatchOutput.start = said


def _cli(*args: str) -> tuple[int, str]:
    if sys.platform == "win32":
        windows_mutmut()
    from mutmut.__main__ import cli

    if args[:1] == ("run",):
        _say_phases()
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
            # again by the same arguments.
            # On Windows the program its runner wrote for it, which runs it as --cli does.)
            *([browse["command"]] if browse.get("command") else
              [sys.executable, "-m", "mutmut", "browse",
               *(["--show-killed"] if show_killed else [])])]
    ttyd = subprocess.Popen(argv, cwd=project, stdin=subprocess.DEVNULL)

    def stop(_sig, _frame):
        if ttyd.poll() is None:
            ttyd.terminate()

    for name in ("SIGTERM", "SIGHUP", "SIGINT"):     # (Windows has no SIGHUP.)
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), stop)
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
    if argv[:1] == ["--worker"]:
        return _worker(Path(argv[1]))
    if argv[:1] == ["--cli"]:
        # mutmut's own command line in this process (it exits with its own code), in which
        # sys.argv up to its command is what its browse runs its retests by.
        return windows_mutmut().cli(args=argv[1:], prog_name="mutmut")
    project, out = Path(argv[0]), Path(argv[1])
    settings = json.loads(os.environ.get("HASKAP_MUTMUT") or "{}")
    cache = Path(settings["cache"]) if settings.get("cache") else None
    os.chdir(project)
    if cache is not None:
        _restore(project, cache)
    if settings.get("browse"):
        print("Haskap: mutmut browse opens", flush=True)
        return _browse(project, Path(settings["apply_to"]), cache, settings["browse"],
                       bool(settings.get("show_killed")))
    if settings.get("apply_to"):
        print("Haskap: mutmut applies the mutant", flush=True)
        return _apply(project, Path(settings["apply_to"]), settings["mutant"])
    workers = str(settings.get("workers") or 2)
    # Its progress is printed as it runs (to the run's log), not captured here.
    code, _ran = _cli("run", "--max-children", workers, *(settings.get("mutants") or ()))
    if cache is not None:
        _keep(project, cache)
    if code != 0:
        return code
    print("Haskap: working out the score", flush=True)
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
