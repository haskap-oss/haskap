# harness/memory/harvest.py
# Purpose: Reads what Haskap itself verified, and what the person decided, from a finished host
#   run's own records, and keeps it as facts of the run's project: the test command that
#   passed (Haskap's run of the tests in the sandbox), how the project builds (the build files
#   Haskap found in the run's copy at its base commit), the protected paths it held the change
#   to, which of Haskap's checks passed or failed and why (in the checks' own words), and the
#   person's decisions (approve, reject, ask for changes, with the reason they gave). Every
#   fact names the run, the commit the run started from and the files it refers to, each with
#   its sha256 at that commit (the run's baseline), so it is marked out of date when they
#   change.
# Used by: harness.memory.sync, tests/memory.
#
# Read here, and only here: host/run.json (the run's project, base commit, test command and
# protected paths, as Haskap was given them), host/baseline.json (every file's sha256 at the
# start), host/candidates/<id>/checks.json and base/ (Haskap's checks of a change and the
# files at the base), the audit log's host_result_check and host_step events (Haskap's own
# records of its checks and of the person's decisions) and the window's decisions.jsonl (the
# reason the person typed, harness.ui.host_runs.decide). Never read: anything an entry or an
# agent wrote or said (its outputs, its closing message, a reviewer's reasoning, an adapter's
# detail), so no agent's claim about itself or its work becomes a fact.

from __future__ import annotations

import json
import re
from pathlib import Path

from harness.memory.store import Fact, MemoryStore
from harness.runtime import file_lock

# Build files Haskap recognises, and what they say about how the project builds.
BUILD_FILES = ("pyproject.toml", "setup.py", "setup.cfg", "package.json", "Cargo.toml",
               "go.mod", "Makefile", "CMakeLists.txt", "meson.build", "build.gradle",
               "build.gradle.kts", "pom.xml", "Gemfile", "composer.json", "mix.exs",
               "project.godot")
# Files that say how tests are run, tied to a test command fact beside the paths it names.
TEST_FILES = ("pyproject.toml", "setup.cfg", "pytest.ini", "tox.ini", "conftest.py",
              "package.json", "Cargo.toml", "go.mod", "Makefile", "jest.config.js",
              "vitest.config.ts", "vitest.config.js")
# Haskap's checks of a change named in a checks fact (the rest only when they fail), in words.
CHECK_WORDS = {
    "required_check:tests": "tests", "required_check:fail_to_pass": "fail-to-pass",
    "required_check:efficacy": "the change's own tests", "required_check:secrets_scan":
    "secrets", "required_check:dependency_scan": "dependencies", "protected_files":
    "protected paths", "reviewer_consensus": "review by another model family",
    "denylist_paths": "paths that may not change", "max_diff_files": "size (files)",
    "max_diff_lines": "size (lines)", "verdict_freshness": "the review saw this change",
    "reviewer_coverage": "every reviewer answered", "test_change_analysis":
    "changes to existing tests"}
NAMED_CHECKS = ("required_check:tests", "required_check:fail_to_pass",
                "required_check:secrets_scan", "required_check:dependency_scan",
                "protected_files", "reviewer_consensus")
# A result check (host_result_check) in words; the review's own reasoning is never kept.
RESULT_CHECK_WORDS = {"review": "review by another model family", "quotes": "quotations",
                      "findings": "scanner findings", "measure": "measured again",
                      "files": "the file is what it says"}
DECISION_WORDS = {"approve": "approved", "revise": "asked for changes", "reject": "rejected"}
MAX_READ = 262144


def _json(path: Path):
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 8 * MAX_READ:
            return None
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return None


# Appends the person's decision on a host run and the reason they typed to ``path`` (the run
#   window's decisions.jsonl, which harvest pairs with the host's own record of the decision):
#   a new file 0600, never through a link. Memory only: a write that fails is left out.
def record_decision(path: Path, decision: str, note: str) -> None:
    import datetime
    import os

    ts = datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | file_lock.NOFOLLOW | file_lock.CLOEXEC,
                     0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"ts": ts, "decision": decision, "note": note, "node": ""})
                     + "\n")
    except OSError:
        pass


def _jsonl(path: Path) -> list[dict]:
    out = []
    try:
        if path.is_symlink() or not path.is_file():
            return []
        with path.open(encoding="utf-8", errors="replace") as fh:
            for line in fh:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if isinstance(r, dict):
                    out.append(r)
    except OSError:
        return []
    return out


# Returns: The mark a run's records are read at (its status file's time and size), or "" for a
#   run that is still running or has no records.
def mark_of(run_dir: Path) -> str:
    host = Path(run_dir) / "host"
    st = host / "status.json"
    if (host / "live.json").exists() or not st.is_file():
        return ""
    doc = _json(st) or {}
    if doc.get("status") in ("running", "", None):
        return ""
    s = st.stat()
    return f"{s.st_mtime_ns}:{s.st_size}"


# Returns: The project a run worked on (its repository, resolved), or "".
def project_of(run_dir: Path) -> str:
    rec = _json(Path(run_dir) / "host" / "run.json") or {}
    repo = str(rec.get("repo") or "")
    if not repo:
        return ""
    try:
        return str(Path(repo).resolve())
    except OSError:
        return ""


# Returns: The window's record of how run ``run_dir`` was started (started.json), or {}.
def started_of(run_dir: Path) -> dict:
    run_dir = Path(run_dir)
    return _json(run_dir.parent / ".ui" / run_dir.name / "started.json") or {}


# Returns: The latest candidate of the run: (its folder, its checks.json), or (None, {}).
def _candidate(host: Path) -> tuple[Path | None, dict]:
    best: tuple[float, Path, dict] | None = None
    for f in sorted((host / "candidates").glob("*/checks.json")):
        doc = _json(f)
        if not isinstance(doc, dict):
            continue
        key = float(doc.get("checked_at") or 0) + f.stat().st_mtime / 1e12
        if best is None or key >= best[0]:
            best = (key, f.parent, doc)
    return (best[1], best[2]) if best else (None, {})


# Returns: [{"path", "sha256"}] for each of ``paths`` from the run's baseline ("" for a path
#   that was not there).
def _files(paths, baseline: dict) -> list[dict]:
    return [{"path": p, "sha256": str(baseline.get(p) or "")} for p in dict.fromkeys(paths) if p]


# Returns: The text of build file ``rel`` as it was at the run's base: from the candidate's
#   copy of the base, else the project's own file when it still has the base's sha256.
def _base_text(rel: str, cand: Path | None, project: Path, baseline: dict) -> str:
    import hashlib

    for p in ([cand / "base" / rel] if cand is not None else []) + [project / rel]:
        try:
            if p.is_symlink() or not p.is_file() or p.stat().st_size > MAX_READ:
                continue
            raw = p.read_bytes()
        except OSError:
            continue
        if p.is_relative_to(project) and hashlib.sha256(raw).hexdigest() != baseline.get(rel):
            continue
        return raw.decode("utf-8", errors="replace")
    return ""


# Returns: One line saying how the project builds by build file ``rel`` (its text ``text``).
def build_words(rel: str, text: str) -> str:
    if rel == "pyproject.toml":
        m = re.search(r'build-backend\s*=\s*"([^"]+)"', text)
        return "pyproject.toml" + (f" (build backend {m.group(1)})" if m else "")
    if rel == "package.json":
        try:
            scripts = (json.loads(text).get("scripts") or {})
        except (ValueError, AttributeError):
            scripts = {}
        named = [k for k in ("build", "test", "start") if isinstance(scripts, dict) and k in scripts]
        return "package.json" + (" (scripts: " + ", ".join(
            f"{k}: {str(scripts[k])[:80]}" for k in named) + ")" if named else "")
    if rel == "Makefile":
        targets = [t for t in re.findall(r"^([A-Za-z][\w.-]*)\s*:(?!=)", text, re.MULTILINE)
                   if not t.startswith(".")][:8]
        return "Makefile" + (" (targets: " + ", ".join(targets) + ")" if targets else "")
    return rel


# Reads run ``run_dir``'s records into facts of its project ``project`` in ``store``, for the
#   kinds in ``kinds``.
# Returns: The facts kept (put), in the order found.
def harvest(store: MemoryStore, run_dir: Path, project: str, kinds: tuple[str, ...]) -> list:
    run_dir = Path(run_dir)
    host = run_dir / "host"
    rec = _json(host / "run.json") or {}
    run_id = str(rec.get("run_id") or run_dir.name)
    base = str(rec.get("base") or "")
    baseline = _json(host / "baseline.json") or {}
    baseline = baseline if isinstance(baseline, dict) else {}
    src = {"type": "run", "run_id": run_id}
    proj = Path(project)
    cand, checks = _candidate(host)
    changed = [str(p) for p in checks.get("files_changed") or [] if isinstance(p, str)]
    out: list = []

    def put(kind: str, key: str, text: str, files: list, data: dict) -> None:
        if kind not in kinds:
            return
        got = store.put(Fact(project=project, kind=kind, key=key, text=text, source=src,
                             code_version=base, files=files, data=data))
        if got is not None:
            out.append(got)

    # The tests, as Haskap ran them on the change in the sandbox.
    tests = checks.get("tests") if isinstance(checks.get("tests"), dict) else {}
    command = str(tests.get("command") or "").strip()
    if command and tests.get("passed") is True:
        counts = tests.get("counts") if isinstance(tests.get("counts"), dict) else {}
        named = [t.split("::", 1)[0] for t in command.split() if "/" in t or t.endswith(".py")]
        cfg = [f for f in TEST_FILES if f in baseline]
        n = counts.get("passed")
        put("test_command", f"test_command:{command}",
            f"The tests pass with: {command}"
            + (f" ({n} passed when Haskap ran them on run {run_id}'s change)"
               if isinstance(n, int) else f" (Haskap ran them on run {run_id}'s change)"),
            _files([*named, *cfg], baseline), {"command": command, "counts": counts})
    # How the project builds: the build files at the run's base.
    found = [f for f in BUILD_FILES if f in baseline]
    if found:
        parts = [build_words(f, _base_text(f, cand, proj, baseline)) for f in found]
        put("build", "build", "Build files Haskap found in the project: " + "; ".join(parts) + ".",
            _files(found, baseline), {"files": found})
    # Protected paths the change was held to.
    protected = [str(p) for p in (checks.get("protected") or rec.get("protected") or [])
                 if isinstance(p, str) and p.strip()]
    if protected:
        put("protected_paths", "protected_paths",
            "Protected paths (a change there does not pass Haskap's checks): "
            + ", ".join(protected) + ".", [], {"paths": protected})
    # Haskap's checks of the change, in the checks' own words for what did not pass.
    findings = [f for f in checks.get("findings") or [] if isinstance(f, dict)
                and f.get("check") != "human_approval"]
    if findings:
        ok = [CHECK_WORDS.get(f["check"], f["check"]) for f in findings
              if f.get("passed") is True and f.get("check") in NAMED_CHECKS]
        bad = [f"{CHECK_WORDS.get(f['check'], f['check'])} ({str(f.get('detail') or '')[:240]})"
               for f in findings if f.get("passed") is False]
        text = (f"Haskap's checks of run {run_id}'s change"
                + (f": passed: {', '.join(ok)}" if ok else "")
                + (f"; did not pass: {'; '.join(bad)}" if bad else "; nothing failed") + ".")
        put("checks", f"checks:{run_id}", text, _files(changed, baseline),
            {"passed": [f["check"] for f in findings if f.get("passed") is True],
             "failed": [f["check"] for f in findings if f.get("passed") is False],
             "candidate": str(checks.get("commit") or "")})
    audit = _jsonl(run_dir / "audit.jsonl")
    # Haskap's general checks of other results (the latest of each), never the reviewer's words.
    latest: dict[str, dict] = {}
    for e in audit:
        if e.get("event") == "host_result_check":
            latest[f"{e.get('node')}:{e.get('check')}"] = e
    if latest:
        rows = []
        for e in latest.values():
            c = str(e.get("check") or "")
            words = RESULT_CHECK_WORDS.get(c, c)
            status = "passed" if e.get("status") == "passed" else (
                "not reviewed" if e.get("status") == "not_reviewed" else "did not pass")
            why = "" if c == "review" or status == "passed" else str(e.get("detail") or "")[:240]
            rows.append(f"{words}: {status}" + (f" ({why})" if why else ""))
        put("checks", f"checks:{run_id}:results",
            f"Haskap's checks of what run {run_id} made: " + "; ".join(rows) + ".", [],
            {"checks": [str(e.get("check")) for e in latest.values()]})
    # The person's decisions, with the reason they typed (the window's own record of it).
    typed = _jsonl(run_dir.parent / ".ui" / run_dir.name / "decisions.jsonl")
    for e in audit:
        if e.get("event") != "host_step" or e.get("node_type") != "person":
            continue
        detail = str(e.get("detail") or "")
        if not detail.startswith("the person chose "):
            continue                    # an approval mode's decision is not the person's
        chose = detail.split()[3].rstrip(";,.") if len(detail.split()) > 3 else ""
        word = DECISION_WORDS.get(chose, "")
        if not word:
            continue
        note = ""
        ts = str(e.get("ts") or "")
        for t in typed:
            if t.get("decision") == chose and str(t.get("ts") or "") <= ts \
                    and t.get("node") in ("", None, e.get("node")):
                note = str(t.get("note") or "").strip()
        visit = int(e.get("visit") or 1)
        put("decision", f"decision:{run_id}:{e.get('node')}:{visit}",
            f"You {word} run {run_id}'s result"
            + (f": \"{note[:600]}\"" if note else " (no reason given)") + ".",
            _files(changed, baseline),
            {"decision": chose, "note": note, "node": str(e.get("node") or ""), "visit": visit})
    return out


__all__ = ("BUILD_FILES", "harvest", "mark_of", "project_of", "started_of")
