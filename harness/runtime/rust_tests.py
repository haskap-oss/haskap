# harness/runtime/rust_tests.py
# Purpose: Runs the tests of the Rust crates a change touches (`cargo test`) with Haskap's own
#   pinned Rust, for a project whose test command does not run them, and reads what came of them.
# Used by: harness.checks.beside (the suite of Rust), tests/host/test_rust_tests.py.
#
# The Rust is the one the catalog's Rust Anything installs (its manifest pins cargo, rustc, the
# libraries and, on Linux, a C compiler and linker); never one found on the person's PATH. With
# none installed nothing passes: the answer says so and what to do (MISSING).
#
# One run, for each crate, in the crate's state in the tree:
#   1. `cargo metadata`: the crate's test targets. No network, none of the change's code.
#   2. `cargo fetch`: the crates it names, from crates.io alone through Haskap's proxy
#      (untrusted.CRATES), each checked by Cargo against the sha256 in the lockfile or index. It
#      runs none of the change's code. What cannot be fetched is named; nothing passes then.
#   3. `cargo test --no-run`, then each target by itself (`--lib`, `--test slug`, ..., `--doc`),
#      offline, confined as untrusted.OFFLINE_TESTS: writing only the tree and the build folder.
# A target is run by itself so that what one prints cannot stand for another.
#
# What the agent's copy holds decides nothing beyond its source: Cargo runs from an empty folder
# with no .cargo above it, so no .cargo/config.toml of the project (a runner, a wrapper, a linker,
# another registry) or of the person is read; confine passes no RUSTC_WRAPPER or RUSTFLAGS on; the
# build folder and Cargo's home are Haskap's, new for each check of a change, the latter read-only
# to the change's code. They are not kept for a later check: a build script or a test may write
# in the build folder, so what one change left there must not decide about another.
# Build scripts and procedural macros run only in that sandbox. A file of the tree's Rust that
# changed while they ran makes the run count for nothing.
#
# A target passed when Cargo ended with 0 and Rust's own test runner said so at its end: a
# target of `harness = false` must end with 0 but counts no test, and one that ended without
# the runner's last line did not finish. At least one test must have passed; and each test file
# the change holds must have had one that did, so neither a Cargo.toml that leaves it out nor
# #[ignore] passes for a test.

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import tempfile
import time
import tomllib
from collections.abc import Iterable
from pathlib import Path

from harness.checks.efficacy import Suite, is_test_file
from harness.checks.runner_end import bounded
from harness.models import SuiteResults
from harness.runtime import anchored, file_lock, testing, untrusted
from harness.runtime.run_env import subprocess_env
from harness.runtime.text_words import named
from harness.ui.words import N_

ENTRY = "rust-anything"
MISSING = N_("Haskap runs the tests of Rust code with the Rust that Rust Anything installs, and it is "
             "not installed on this computer. Install Rust Anything from the catalog, then run this "
             "again.")
# As the pack's own runs have it (its manifest's env), to fit a computer's memory.
JOBS = "4"
# More arguments for `cargo fetch` and the runs after it (a test's stand-in for crates.io).
INDEX_ARGS: tuple[str, ...] = ()

_LIB = {"lib", "rlib", "dylib", "cdylib", "staticlib", "proc-macro"}
_RESULT = re.compile(r"^test result: (ok|FAILED)\. (\d+) passed; (\d+) failed; (\d+) ignored;", re.MULTILINE)
_FAILED = re.compile(r"^failures:\n((?:    \S.*\n)+)", re.MULTILINE)
_RUNNING = re.compile(r"^ +(?:Running|Doc-tests) ", re.MULTILINE)
# rustc's errors for a name that is not there: an import, a path, a function, a method.
_NO_NAME = {"E0405", "E0412", "E0425", "E0432", "E0433", "E0599"}
_PUBLIC = re.compile(r"\bpub(?:\([^)]*\))?\s+(?:(?:const|async|unsafe|extern(?:\s+\"[^\"]*\")?)\s+)*"
                     r"(?:fn|struct|enum|union|trait|type|mod|const|static(?:\s+mut)?)\s+(\w+)")
_TEST_MARK = re.compile(r"#\[[^\]]*test")
_REEXPORT = re.compile(r"\bpub(?:\([^)]*\))?\s+use\s+([^;]+);")
# The exit codes harness.checks.efficacy reads (its Suite).
_NOT_BUILT, _DID_NOT_RUN, _NOTHING = 2, 3, 5


# Returns: The folder of Haskap's pinned Rust installation on this computer, or None.
def toolchain() -> Path | None:
    from harness.entries import install, registry

    entry = registry.get(ENTRY)
    home = install.own_installed(entry) if entry is not None else None
    return home if home is not None and (home / "rust" / "bin" / "cargo").is_file() else None


# A run that ended before its tests could answer: code (as Suite has them) and why.
class _Ended(Exception):

    def __init__(self, code: int, why: str) -> None:
        super().__init__(why)
        self.code, self.why = code, why


# Returns: The first error in Cargo's output ``text``, in at most ``lines`` lines.
def _error(text: str, lines: int = 12) -> str:
    rows = text.strip().splitlines()
    at = next((k for k, row in enumerate(rows) if row.startswith("error")), max(0, len(rows) - lines))
    return "\n".join(rows[at:at + lines])


# Returns: An empty folder's parent with no Cargo configuration in it or above it, so none is read.
# Errors: _Ended when every temporary folder has one.
def _clear_of_config() -> str:
    for base in dict.fromkeys((tempfile.gettempdir(), *(("/tmp", "/var/tmp") if os.name == "posix" else ()))):
        folder = Path(base).resolve()
        if folder.is_dir() and not any((up / ".cargo" / name).exists() for up in (folder, *folder.parents)
                                       for name in ("config", "config.toml")):
            return str(folder)
    raise _Ended(_DID_NOT_RUN, "every temporary folder of this computer is under a folder with a Cargo "
                               "configuration (.cargo/config.toml), which would decide how the tests are built")


# The names ``source`` (Rust) gives others: what it declares or passes on as public.
def _public_names(source: bytes) -> set[str]:
    text = source.decode("utf-8", "replace")
    out = set(_PUBLIC.findall(text))
    for used in _REEXPORT.findall(text):
        out |= {m for m in re.findall(r"(\w+)\s*(?=[,}]|$)", used.strip())}
    return out


# The tests of the crates a change touches, as harness.checks.efficacy checks a suite. ``tree`` is
#   an export of the change kept for them alone; ``work`` holds what is built and fetched.
class Tests(Suite):

    def __init__(self, *, packages: tuple[str, ...], files: tuple[str, ...], tree: Path,
                 work: Path) -> None:
        super().__init__("cargo test in " + ", ".join(p or "the project's folder" for p in packages))
        self.packages, self.files = packages, files
        self.tree, self.work = Path(tree).resolve(), Path(work).resolve()
        self.last: testing.Ran | None = None
        self.last_code = 0
        # What rustc said of a build that failed: [(file, code, name)], a file "" where it named none.
        self.errors: list[tuple[str, str, str]] = []

    # -------------------------------------------------------- what harness.checks.efficacy asks

    # Runs them as Suite.run does.
    def run(self, worktree: Path, timeout: int) -> tuple[int, str]:
        ran = self.once(self.command, worktree, timeout)
        return self.last_code, ran.output

    def nothing(self, code: int, output: str) -> bool:
        return code == _NOTHING

    def failing(self, output: str) -> frozenset[str]:
        return frozenset(self.last.failing) if self.last else frozenset()

    def cannot_run(self, code: int, other: str) -> str:
        return (self.last.error if self.last else "") or other

    # Returns: Whether ``path`` is a test file of one of the crates (its tests/ folder, *_test.rs).
    def is_test(self, path: str) -> bool:
        return path.endswith(".rs") and is_test_file(path) and any(
            not p or path.startswith(f"{p}/") for p in self.packages)

    # The rule a Python suite has for tests that cannot be collected, for ones that cannot be
    # built: every error of the build must be in a test file the change holds, about a name that a
    # reverted file declares with the change and none declares without it. A test that no longer
    # fits a function's arguments or types does not count, as an error of any other kind there.
    def added_names(self, *, code: int, worktree: Path, base_ref: str, git_dir: Path | None,
                    tests: list[str], reverted: list[str], saved: dict[str, bytes | None],
                    **_ran) -> list[tuple[str, str]] | None:
        from harness.runtime import host_git

        if code != _NOT_BUILT or not self.errors:
            return None
        after: dict[str, set[str]] = {}
        before: set[str] = set()
        for rel in (f for f in reverted if f.endswith(".rs")):
            after[rel] = _public_names(saved.get(rel) or b"")
            blob = host_git.run(git_dir or worktree, "show", f"{base_ref}:{rel}", binary=True)
            if blob.returncode != 0:
                return None
            before |= _public_names(blob.stdout)
        found = []
        for file, kind, name in self.errors:
            source = next((rel for rel, names in after.items() if name in names), "")
            if file not in tests or kind not in _NO_NAME or not source or name in before:
                return None
            found.append((file, (f"{file} uses {name}, which this change adds to {source} (absent at "
                                 "the base commit)")))
        return list(dict.fromkeys(found))

    # ----------------------------------------------------------------------------- the runs

    # Returns: The results on the change itself, a failure run once more as any suite's is
    #   (harness.runtime.testing.run_tests).
    def results(self, timeout: int) -> SuiteResults:
        return testing.run_tests(command=self.command, cwd=self.tree, timeout=timeout,
                                 once=lambda c, cwd, t: self.once(c, cwd, t, held=True))

    # Runs the tests once in ``tree`` within ``timeout`` seconds. ``held``: each test file of the
    #   change must have had a test that passed (asked of the change, not of it reverted).
    # Returns: a testing.Ran; its code is kept as last_code, and rustc's errors as errors.
    # Side effects: Writes the build and the crates to work; Cargo.lock in the tree; network to
    #   crates.io.
    def once(self, command: str, tree: Path, timeout: int, *, held: bool = False) -> testing.Ran:
        from harness.record.check_provenance import LOG_CHARS

        said: list[str] = []
        self.errors = []
        counts = {"passed": 0, "failed": 0, "skipped": 0}
        failing: list[str] = []
        error = ""
        self._end = time.monotonic() + timeout
        try:
            code = self._all(Path(tree).resolve(), said, counts, failing, held)
        except subprocess.TimeoutExpired:
            code, error = -1, f"the Rust tests did not finish within {timeout}s"
        except _Ended as exc:
            code, error = exc.code, exc.why
        if error:
            said.append(error)
        text = "\n".join(s.strip("\n") for s in said if s.strip())
        self.last_code = code
        self.last = testing.Ran(
            code == 0, "\n".join(text.splitlines()[-testing.SUMMARY_LINES:]),
            tuple(dict.fromkeys(failing)), code == _NOTHING, error,
            exit_code=None if code < 0 else code, counted=counts,
            output=error if code < 0 else bounded(text, LOG_CHARS)[0])
        return self.last

    # Runs every crate's targets in ``tree``, adding to ``said``, ``counts`` and ``failing``.
    # Returns: 0, 1 or _NOTHING. Errors: _Ended; subprocess.TimeoutExpired.
    def _all(self, tree: Path, said: list[str], counts: dict, failing: list[str], held: bool) -> int:
        home = toolchain()
        if home is None:
            raise _Ended(_DID_NOT_RUN, MISSING)
        # (Before the change a crate may not have been there.)
        here = [p for p in self.packages if (tree / p / "Cargo.toml").is_file()]
        before = self._sources(tree, here)
        crates: dict[str, dict] = {}
        for p in here:
            crates.update(self._crates(home, tree, p))
        passed_in: dict[str, int] = {}
        own_runner: set[str] = set()
        ended_early = ""
        for manifest, crate in crates.items():
            where = os.path.relpath(manifest, tree)
            for t in self._targets(tree, where, crate):
                p = self._cargo(home, tree, manifest, "test", *t["args"])
                own = _RESULT.findall(p.stdout)
                own = own if t["args"] == ["--doc"] else own[-1:]
                m = list(_RUNNING.finditer(p.stderr))
                said.append((p.stderr[m[-1].start():] if m else p.stderr) + "\n" + p.stdout)
                if t["counted"]:
                    done = sum(int(r[1]) for r in own)
                    counts["passed"] += done
                    counts["failed"] += sum(int(r[2]) for r in own)
                    counts["skipped"] += sum(int(r[3]) for r in own)
                    passed_in[t["file"]] = passed_in.get(t["file"], 0) + done
                else:
                    own_runner.add(t["file"])
                if p.returncode and t["counted"] and any(r[0] == "FAILED" for r in own):
                    names = [n.strip() for block in _FAILED.findall(p.stdout)[-1:] for n in block.splitlines()]
                    # (A documentation test is named by its line, which moves with the code.)
                    failing += [f"{t['file']}::{re.sub(r' [(]line [0-9]+[)]', '', n)}" for n in names]
                elif p.returncode or (t["counted"] and not own):
                    ended_early = ended_early or (
                        f"the tests of {t['file']} ended before they had finished (Cargo's exit code "
                        f"{p.returncode}, without the result Rust's test runner prints at its end)")
        if (changed := self._changed(tree, before)):
            raise _Ended(_DID_NOT_RUN, f"{named(changed)} was changed while the crate was built and tested (by a build "
                                       "script or a test), so what passed is not what the change holds")
        if failing:
            return 1
        if ended_early:
            raise _Ended(_DID_NOT_RUN, ended_early)
        if not counts["passed"]:
            said.append(f"no Rust test ran and passed ({counts['skipped']} ignored)")
            return _NOTHING
        if held and (idle := self._idle(tree, here, passed_in, own_runner)):
            raise _Ended(_DID_NOT_RUN, (
                f"no test of {', '.join(idle)} ran and passed: its crate's Cargo.toml leaves it out or gives it a "
                "test runner of its own (harness = false), or its tests are ignored"))
        return 0

    # ---------------------------------------------------------------------- one crate's steps

    # Fetches and builds what the crate in folder ``p`` of ``tree`` needs for its tests.
    # Returns: {manifest path: its package in `cargo metadata`}: the crate, or for a workspace's
    #   manifest without a package each member.
    # Errors: _Ended when it cannot be read, fetched or built.
    def _crates(self, home: Path, tree: Path, p: str) -> dict[str, dict]:
        manifest = str((tree / p / "Cargo.toml").resolve())
        name = f"{p}/Cargo.toml" if p else "Cargo.toml"
        got = self._cargo(home, tree, manifest, "metadata", "--no-deps", "--format-version", "1", "--offline")
        try:
            doc = json.loads(got.stdout) if got.returncode == 0 else {}
            found = {str(x["manifest_path"]): x for x in doc.get("packages") or ()}
        except (ValueError, KeyError, TypeError):
            found = {}
        crates = {manifest: found[manifest]} if manifest in found else {
            m: x for m, x in found.items() if Path(m).is_relative_to(tree.resolve())}
        if not crates:
            raise _Ended(_NOT_BUILT, f"Cargo cannot read {name}: {_error(got.stderr)}")
        got = self._cargo(home, tree, manifest, "fetch", kind=untrusted.CRATES)
        if got.returncode:
            raise _Ended(_DID_NOT_RUN, f"the crates that {name} names could not be fetched from crates.io: "
                                       + _error(got.stderr))
        for m in crates:
            built = self._cargo(home, tree, m, "test", "--no-run", "--message-format=json")
            if built.returncode:
                raise _Ended(_NOT_BUILT, "the Rust tests could not be built: "
                             + self._diagnosed(tree, doc.get("workspace_root") or "", built))
        return crates

    # Keeps what rustc said of the failed build ``built`` in errors. Returns: its first errors.
    def _diagnosed(self, tree: Path, root: str, built: subprocess.CompletedProcess) -> str:
        shown: list[str] = []
        for line in built.stdout.splitlines():
            try:
                m = json.loads(line)["message"]
                if m["level"] != "error" or not (m["spans"] or m["code"]):
                    continue
                spans = [s for s in m["spans"] if s["is_primary"]]
                for s in spans or [{"file_name": "", "text": []}]:
                    text = "".join(t["text"][t["highlight_start"] - 1:t["highlight_end"] - 1] for t in s["text"])
                    name = re.search(r"(\w+)\W*$", text)
                    self.errors.append((os.path.relpath(os.path.join(root, s["file_name"]), tree.resolve())
                                        if s["file_name"] else "", (m["code"] or {}).get("code") or "",
                                        name.group(1) if name else ""))
                shown.append(str(m["rendered"]).strip())
            except (ValueError, KeyError, TypeError):
                continue
        return "\n".join(list(dict.fromkeys(shown))[:3])[:3000] or _error(built.stderr)

    # Returns: What `cargo test` runs of ``crate`` (manifest ``where`` in the tree): [{"args",
    #   "file" (its source in the tree), "counted" (Rust's own test runner runs it)}], as its
    #   Cargo.toml has it; one whose features are not on by default is left out, as Cargo does.
    def _targets(self, tree: Path, where: str, crate: dict) -> list[dict]:
        try:
            doc = tomllib.loads((anchored.read_bytes(tree, where) or b"").decode("utf-8", "replace"))
        except ValueError as exc:
            raise _Ended(_NOT_BUILT, f"{where} cannot be read: {exc}") from None
        # (By kind and name; a library has none of its own here.)
        own_runner = {(kind, t.get("name")) for kind in ("test", "bin", "example", "bench")
                      for t in doc.get(kind) or () if t.get("harness") is False}
        own_lib = (doc.get("lib") or {}).get("harness") is False
        features, more = set(), ["default"]
        while more:
            f = more.pop()
            if f not in features:
                features.add(f)
                more += (crate.get("features") or {}).get(f) or ()
        out = []
        for t in crate["targets"]:
            lib = bool(_LIB & set(t["kind"]))
            file = os.path.relpath(t["src_path"], tree.resolve())
            kind = "lib" if lib else t["kind"][0]
            if not set(t.get("required-features") or ()) <= features:
                continue
            if t["test"] and kind != "custom-build":
                out.append({"args": ["--lib"] if lib else [f"--{kind}", t["name"]], "file": file,
                            "counted": not (own_lib if lib else (kind, t["name"]) in own_runner)})
            if lib and t.get("doctest"):
                out.append({"args": ["--doc"], "file": file, "counted": True})
        return out

    # Runs one Cargo command on ``manifest``, confined, from an empty folder.
    # Returns: subprocess.CompletedProcess. Errors: _Ended; subprocess.TimeoutExpired once the
    #   run's time is over; as untrusted.run.
    def _cargo(self, home: Path, tree: Path, manifest: str, command: str, *args: str,
               kind: str = untrusted.OFFLINE_TESTS) -> subprocess.CompletedProcess:
        target, crates = self.work / "target", self.work / "cargo"
        for folder in (target, crates):
            folder.mkdir(parents=True, exist_ok=True)
        path = [str(d) for d in (home / "rust" / "bin", home / "shims", home / "venv" / "bin") if d.is_dir()]
        env = {"PATH": os.pathsep.join([*path, subprocess_env()["PATH"]]), "CARGO_HOME": str(crates),
               "CARGO_TERM_COLOR": "never", "CARGO_BUILD_JOBS": JOBS, "CARGO_INCREMENTAL": "0"}
        fetching = kind == untrusted.CRATES
        if command == "test":
            args = ("--frozen", "--target-dir", str(target), *args)
        with file_lock.temporary_folder(prefix="haskap-cargo-", dir=_clear_of_config()) as empty:
            return untrusted.run(
                ["/usr/bin/env", *(f"{k}={v}" for k, v in env.items()), str(home / "rust" / "bin" / "cargo"),
                 *INDEX_ARGS, command, "--manifest-path", manifest, *args],
                kind=kind, cwd=Path(empty), cwd_writable=False, readable=[crates],
                writable=[tree, crates if fetching else target],
                timeout=max(1.0, self._end - time.monotonic()))

    # --------------------------------------------------------------------- the tree's own files

    # Returns: The Rust of the crates in folders ``packages`` of ``tree``: {path: its sha256}.
    def _sources(self, tree: Path, packages: Iterable[str]) -> dict[str, str]:
        out = {}
        for p in packages:
            for at, dirs, names in os.walk(tree / p):
                dirs[:] = [d for d in dirs if d not in ("target", ".git", "node_modules")]
                for n in names:
                    rel = os.path.relpath(os.path.join(at, n), tree)
                    if (n.endswith(".rs") or n == "Cargo.toml") and not os.path.islink(os.path.join(at, n)):
                        out[rel] = hashlib.sha256(anchored.read_bytes(tree, rel) or b"").hexdigest()
        return out

    # Returns: The first file of ``before`` (_sources) that is not as it was, "" for none.
    def _changed(self, tree: Path, before: dict[str, str]) -> str:
        for rel, sha in before.items():
            try:
                now = hashlib.sha256(anchored.read_bytes(tree, rel) or b"").hexdigest()
            except OSError:
                now = ""
            if now != sha:
                return rel
        return ""

    # Returns: The test files of the change no test of which passed (``passed_in``: {file: how
    #   many}): those Cargo runs when nothing says otherwise (tests/<name>.rs, tests/<name>/main.rs)
    #   of the crates in ``packages`` that hold tests, or have a runner of their own
    #   (``own_runner``). One that only helps others (tests/common.rs) holds none.
    def _idle(self, tree: Path, packages: list[str], passed_in: dict[str, int],
              own_runner: set[str]) -> list[str]:
        roots = tuple(f"{p}/tests/" if p else "tests/" for p in packages)
        out = []
        for f in self.files:
            if passed_in.get(f) or not any(f.startswith(r) and re.fullmatch(r"[^/]+\.rs|[^/]+/main\.rs", f[len(r):])
                                           for r in roots):
                continue
            text = anchored.read_bytes(tree, f)
            if text is not None and (f in own_runner or _TEST_MARK.search(text.decode("utf-8", "replace"))):
                out.append(f)
        return out


__all__ = ("ENTRY", "MISSING", "Tests", "toolchain")
